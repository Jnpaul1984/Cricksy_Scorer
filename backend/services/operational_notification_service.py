"""Durable provider-neutral delivery. No provider is installed by OR-4.

Adapters must support stable idempotency keys and definitive status lookup.
An ambiguous send is NEVER blindly resent. A lookup may permit retry only when
the adapter can prove non-delivery. A receipt represents provider confirmation,
not proof a human read a message. No network transport exists in this module.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import re
import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from backend.config import settings
from backend.services import team_performance_recovery_operations as ops
from backend.sql_app import models as m
from backend.sql_app.database import SessionLocal
from sqlalchemy import select


@dataclass(frozen=True)
class NotificationEnvelope:
    reference: str
    severity: str
    channel: str
    target: str
    message: str = "Cricksy operational incident requires authorized administrator review."


@dataclass(frozen=True)
class DeliveryResult:
    outcome: Literal["delivered", "retryable", "unknown", "permanent"]
    receipt: str | None = None


class NotificationProvider(Protocol):
    async def send(self, key: str, envelope: NotificationEnvelope) -> DeliveryResult:
        """Retryable means definitive non-delivery, never an ambiguous timeout."""
        ...

    async def status(self, key: str) -> DeliveryResult:
        """Lookup by stable key; unknown must remain unknown."""
        ...


async def enqueue(db, incident, event, now):
    targets = (
        ("primary",)
        if incident.escalation == 0
        else ("backup",)
        if incident.escalation == 1
        else ("primary", "backup")
    )
    for channel in settings.INCIDENT_NOTIFICATION_CHANNELS:
        for target in targets:
            db.add(
                m.OperationalNotification(
                    id=str(uuid.uuid4()),
                    incident_id=incident.id,
                    event_id=event.id,
                    channel=channel,
                    target=target,
                    state="pending",
                    send_count=0,
                    sequence=0,
                    next_attempt_at=now,
                    created_at=now,
                )
            )
    await db.flush()


def receipt(db, attempt, result, now):
    proof = result.receipt if result.outcome == "delivered" else None
    if result.outcome not in {"delivered", "retryable", "unknown", "permanent"} or (
        result.outcome == "delivered"
        and (not isinstance(proof, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", proof))
    ):
        result = DeliveryResult("unknown")
        proof = None
    db.add(
        m.OperationalNotificationReceipt(
            id=str(uuid.uuid4()),
            attempt_id=attempt.id,
            outcome=result.outcome,
            receipt_digest=hashlib.sha256(proof.encode()).hexdigest() if proof else None,
            recorded_at=now,
        )
    )
    return result


async def reserve(db):
    """Immutable reservation committed before any adapter call; SKIP LOCKED fairness."""
    if not settings.OPERATIONAL_INCIDENTS_ENABLED or not settings.INCIDENT_DELIVERY_ENABLED:
        return None
    async with ops._transaction(db):
        now = await ops._clock(db)
        row = await db.scalar(
            select(m.OperationalNotification)
            .where(
                m.OperationalNotification.state.in_(("pending", "leased", "unknown")),
                m.OperationalNotification.next_attempt_at <= now,
            )
            .order_by(m.OperationalNotification.next_attempt_at, m.OperationalNotification.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        if row.state == "leased":
            if row.lease_until is not None and ops._utc(row.lease_until) > now:
                return None
            old = await db.get(m.OperationalNotificationAttempt, row.lease_id)
            if old is None:
                raise RuntimeError("Invalid notification reservation")
            receipt(db, old, DeliveryResult("unknown"), now)
            row.state = "unknown"
        kind = "reconcile" if row.state == "unknown" else "send"
        if kind == "send" and row.send_count >= settings.INCIDENT_DELIVERY_MAX_ATTEMPTS:
            row.state = "failed"
            row.lease_id = None
            row.lease_until = None
            return None
        row.sequence += 1
        if kind == "send":
            row.send_count += 1
        attempt = m.OperationalNotificationAttempt(
            id=str(uuid.uuid4()),
            notification_id=row.id,
            sequence=row.sequence,
            kind=kind,
            started_at=now,
            deadline_at=now + dt.timedelta(seconds=settings.INCIDENT_DELIVERY_LEASE_SECONDS),
        )
        db.add(attempt)
        row.state = "leased"
        row.lease_id = attempt.id
        row.lease_until = attempt.deadline_at
        row.next_attempt_at = attempt.deadline_at
        incident = await db.get(m.OperationalIncident, row.incident_id)
        envelope = NotificationEnvelope(
            reference=row.id, severity=incident.severity, channel=row.channel, target=row.target
        )
        await db.flush()
        return row.id, attempt.id, kind, envelope


async def complete(db, *, notification_id, attempt_id, result):
    async with ops._transaction(db):
        now = await ops._clock(db)
        row = await db.get(m.OperationalNotification, notification_id, with_for_update=True)
        if row is None or row.state != "leased" or row.lease_id != attempt_id:
            return "stale"
        attempt = await db.get(m.OperationalNotificationAttempt, attempt_id)
        # Even a confirmed late response cannot bypass the lease fence.
        if ops._utc(attempt.deadline_at) <= now:
            result = DeliveryResult("unknown")
        result = receipt(db, attempt, result, now)
        row.lease_id = None
        row.lease_until = None
        if result.outcome == "delivered":
            row.state = "delivered"
        elif result.outcome == "permanent" or (
            result.outcome == "retryable"
            and row.send_count >= settings.INCIDENT_DELIVERY_MAX_ATTEMPTS
        ):
            row.state = "failed"
        elif result.outcome == "unknown":
            row.state = "unknown"
        else:
            row.state = "pending"
        row.next_attempt_at = now + dt.timedelta(
            seconds=60
            if row.state == "unknown"
            else min(1800, 60 * 2 ** max(0, row.send_count - 1))
        )
        return row.state


async def deliver_once(provider: NotificationProvider | None, *, session_factory=SessionLocal):
    if provider is None:
        return "provider_unavailable"
    async with session_factory() as db:
        reservation = await reserve(db)
    if reservation is None:
        return "idle"
    notification_id, attempt_id, kind, envelope = reservation
    try:
        async with asyncio.timeout(settings.INCIDENT_DELIVERY_LEASE_SECONDS):
            result = (
                await provider.send(notification_id, envelope)
                if kind == "send"
                else await provider.status(notification_id)
            )
    except asyncio.CancelledError:
        # Durable lease becomes unknown; cancellation never restores send budget.
        raise
    except Exception:
        # Deliberately discard provider text, bodies, recipients and credentials.
        result = DeliveryResult("unknown")
    async with session_factory() as db:
        return await complete(
            db, notification_id=notification_id, attempt_id=attempt_id, result=result
        )


async def history(
    db, *, user_id, incident_id, limit=50, offset=0, notification_id=None, before_sequence=None
):
    from backend.services.operational_incident_service import enabled, operator

    enabled()
    async with ops._transaction(db):
        await operator(db, user_id)
        query = select(m.OperationalNotification).where(
            m.OperationalNotification.incident_id == incident_id
        )
        if notification_id is not None:
            query = query.where(m.OperationalNotification.id == notification_id)
        rows = (
            await db.scalars(
                query.order_by(
                    m.OperationalNotification.created_at.desc(), m.OperationalNotification.id
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        items = []
        for row in rows:
            attempt_query = (
                select(m.OperationalNotificationAttempt, m.OperationalNotificationReceipt)
                .outerjoin(
                    m.OperationalNotificationReceipt,
                    m.OperationalNotificationReceipt.attempt_id
                    == m.OperationalNotificationAttempt.id,
                )
                .where(m.OperationalNotificationAttempt.notification_id == row.id)
            )
            if before_sequence is not None:
                attempt_query = attempt_query.where(
                    m.OperationalNotificationAttempt.sequence < before_sequence
                )
            attempts = (
                await db.execute(
                    attempt_query.order_by(m.OperationalNotificationAttempt.sequence.desc()).limit(
                        50
                    )
                )
            ).all()
            items.append(
                {
                    "id": row.id,
                    "state": row.state,
                    "channel": row.channel,
                    "target": row.target,
                    "send_count": row.send_count,
                    "attempts": [
                        {
                            "sequence": a.sequence,
                            "kind": a.kind,
                            "outcome": r.outcome if r else "pending",
                            "confirmed": bool(r and r.outcome == "delivered" and r.receipt_digest),
                            "recorded_at": ops._utc(a.started_at).isoformat(),
                        }
                        for a, r in attempts
                    ],
                    "attempts_complete": len(attempts) < 50,
                }
            )
        return {"items": items, "limit": limit, "offset": offset, "provider_configured": False}
