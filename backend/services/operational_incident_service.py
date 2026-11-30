"""Private OR-4 projections; all evidence and recovery decisions remain elsewhere.

Lock ordering: recovery control (pause only), incident control, human user,
incident, outbox. Service ingestion already holds its OR-2 principal lock and
never acquires recovery control or user locks. Detection never locks principals.
All operations have OR-1's bounded PostgreSQL transaction envelope.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid

from backend.config import settings
from backend.services import team_performance_recovery_operations as ops
from backend.sql_app import models as m
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

CODES = {
    "dispatch_failed": "critical",
    "review_required": "critical",
    "pending_aging": "warning",
    "worker_error": "critical",
    "monitor_incomplete": "warning",
    "heartbeat_missing": "critical",
}
ACTIVE = ("open", "acknowledged")


def enabled():
    if not settings.OPERATIONAL_INCIDENTS_ENABLED:
        raise HTTPException(503, "Operational incidents are disabled")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def control(db):
    await db.execute(
        insert(m.OperationalIncidentControl).values(id="global").on_conflict_do_nothing()
    )
    return await db.scalar(
        select(m.OperationalIncidentControl)
        .where(m.OperationalIncidentControl.id == "global")
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def operator(db, user_id):
    user = await db.scalar(
        select(m.User)
        .where(m.User.id == user_id, m.User.is_active.is_(True), m.User.is_superuser.is_(True))
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise HTTPException(403, "Operational administrator required")
    return user


def snapshot(row):
    return {
        "id": row.id,
        "code": row.code,
        "severity": row.severity,
        "state": row.state,
        "version": row.version,
        "occurrences": row.occurrences,
        "escalation": row.escalation,
        "first_seen_at": ops._utc(row.first_seen_at).isoformat(),
        "last_seen_at": ops._utc(row.last_seen_at).isoformat(),
        "acknowledge_by": ops._utc(row.acknowledge_by).isoformat(),
        "escalate_at": ops._utc(row.escalate_at).isoformat(),
    }


async def event(
    db,
    row,
    now,
    kind,
    *,
    actor="system",
    user_id=None,
    principal_id=None,
    audit_id=None,
    request_key=None,
    request_hash=None,
    reason="investigating",
    notify=False,
):
    ev = m.OperationalIncidentEvent(
        id=str(uuid.uuid4()),
        incident_id=row.id,
        sequence=row.version,
        kind=kind,
        actor_kind=actor,
        actor_user_id=user_id,
        principal_id=principal_id,
        source_audit_id=audit_id,
        request_key=request_key,
        request_hash=request_hash,
        reason_code=reason,
        result=snapshot(row),
        recorded_at=now,
    )
    db.add(ev)
    await db.flush()
    if notify:
        from backend.services.operational_notification_service import enqueue

        await enqueue(db, row, ev, now)
    return ev


async def observe(db, *, source_kind, source_id, code, now, principal_id=None, audit_id=None):
    """Caller owns incident control. Repetition never postpones response deadlines."""
    key = digest([source_kind, source_id, code])
    row = await db.scalar(
        select(m.OperationalIncident)
        .where(m.OperationalIncident.dedup_key == key)
        .with_for_update()
    )
    fresh = row is None
    reopened = row is not None and row.state not in ACTIVE
    if fresh:
        row = m.OperationalIncident(
            id=str(uuid.uuid4()),
            dedup_key=key,
            source_kind=source_kind,
            source_id=source_id,
            code=code,
            severity=CODES[code],
            state="open",
            version=1,
            occurrences=1,
            escalation=0,
            first_seen_at=now,
            last_seen_at=now,
            acknowledge_by=now + dt.timedelta(seconds=settings.INCIDENT_ACK_SECONDS),
            escalate_at=now + dt.timedelta(seconds=settings.INCIDENT_ACK_SECONDS),
        )
        db.add(row)
        await db.flush()
    else:
        row.version += 1
        row.occurrences += 1
        row.last_seen_at = now
        if reopened:
            row.state = "open"
            row.escalation = 0
            row.acknowledge_by = now + dt.timedelta(seconds=settings.INCIDENT_ACK_SECONDS)
            row.escalate_at = row.acknowledge_by
    await event(
        db,
        row,
        now,
        "detected" if fresh else "reopened" if reopened else "observed",
        actor="service" if principal_id else "system",
        principal_id=principal_id,
        audit_id=audit_id,
        notify=fresh or reopened,
    )
    return row


async def ingest_service(db, *, principal_id, capability, payload, result, audit_id, now):
    """Same commit as OR-2 authorization/receipt. No new service privileges."""
    if not settings.OPERATIONAL_INCIDENTS_ENABLED or capability not in {
        "monitor",
        "heartbeat",
        "incident:report",
    }:
        return
    await control(db)
    state = await db.get(m.OperationalMonitorState, principal_id)
    if state is None:
        state = m.OperationalMonitorState(principal_id=principal_id)
        db.add(state)
    code = None
    if capability == "monitor":
        state.last_scan_at = now
        state.complete = result.get("complete") is True
        if not state.complete:
            code = "monitor_incomplete"
    elif capability == "heartbeat" and payload.get("code") == "alive":
        state.last_heartbeat_at = now
    elif capability == "incident:report":
        code = payload.get("code")
    if code in CODES:
        await observe(
            db,
            source_kind="service",
            source_id=principal_id,
            code=code,
            now=now,
            principal_id=principal_id,
            audit_id=audit_id,
        )
    await db.flush()


async def scan(db):
    """Bounded circular scans, no earliest-250 starvation and no healthy claim.

    The dashboard always labels bounded detection as unknown. Its scan timestamp
    is freshness, not a declaration of exhaustive coverage or backlog size.
    """
    enabled()
    async with ops._transaction(db):
        ctl = await control(db)
        now = await ops._clock(db)
        limit = settings.INCIDENT_SCAN_LIMIT
        query = select(m.GameCompletionDispatch, m.GameCompletionEvidence).join(
            m.GameCompletionEvidence,
            m.GameCompletionEvidence.id == m.GameCompletionDispatch.evidence_id,
        )
        if ctl.proof_cursor:
            query = query.where(m.GameCompletionEvidence.id > ctl.proof_cursor)
        rows = (await db.execute(query.order_by(m.GameCompletionEvidence.id).limit(limit))).all()
        ctl.proof_cursor = rows[-1][1].id if len(rows) == limit else None
        for dispatch, proof in rows:
            code = {"failed": "dispatch_failed", "review_required": "review_required"}.get(
                dispatch.state
            )
            if (
                dispatch.state == "pending"
                and (now - ops._utc(proof.occurred_at)).total_seconds()
                >= settings.INCIDENT_PENDING_SECONDS
            ):
                code = "pending_aging"
            if code:
                await observe(db, source_kind="dispatch", source_id=proof.id, code=code, now=now)
        principals = select(m.RecoveryServicePrincipal).where(
            m.RecoveryServicePrincipal.active.is_(True)
        )
        if ctl.principal_cursor:
            principals = principals.where(m.RecoveryServicePrincipal.id > ctl.principal_cursor)
        actors = (
            await db.scalars(principals.order_by(m.RecoveryServicePrincipal.id).limit(limit))
        ).all()
        ctl.principal_cursor = actors[-1].id if len(actors) == limit else None
        for principal in actors:
            state = await db.get(m.OperationalMonitorState, principal.id)
            heartbeat = (
                state.last_heartbeat_at
                if state and state.last_heartbeat_at
                else principal.created_at
            )
            if (now - ops._utc(heartbeat)).total_seconds() >= settings.INCIDENT_HEARTBEAT_SECONDS:
                await observe(
                    db,
                    source_kind="service",
                    source_id=principal.id,
                    code="heartbeat_missing",
                    now=now,
                )
            if (
                state is None
                or state.last_scan_at is None
                or (now - ops._utc(state.last_scan_at)).total_seconds()
                >= settings.INCIDENT_HEARTBEAT_SECONDS
            ):
                await observe(
                    db,
                    source_kind="service",
                    source_id=principal.id,
                    code="monitor_incomplete",
                    now=now,
                )
        due = (
            await db.scalars(
                select(m.OperationalIncident)
                .where(
                    m.OperationalIncident.state.in_(ACTIVE),
                    m.OperationalIncident.escalate_at <= now,
                )
                .order_by(m.OperationalIncident.escalate_at, m.OperationalIncident.id)
                .limit(50)
                .with_for_update()
            )
        ).all()
        for row in due:
            row.version += 1
            row.escalation += 1
            row.escalate_at = now + dt.timedelta(seconds=settings.INCIDENT_ESCALATION_SECONDS)
            await event(db, row, now, "escalated", notify=True)
        ctl.scanned_at = now
        return {
            "scanned": len(rows),
            "principals_scanned": len(actors),
            "escalated": len(due),
            "coverage": "unknown",
        }


async def act(db, *, incident_id, user_id, action):
    enabled()
    async with ops._transaction(db) as transaction:
        # Same ordering as OR-1: recovery control before operator authorization.
        if action.action in {"pause", "resume"}:
            await ops._control(db)
        await control(db)
        await operator(db, user_id)
        row = await db.get(m.OperationalIncident, incident_id, with_for_update=True)
        if row is None:
            raise HTTPException(404, "Incident not found")
        key = digest([user_id, action.request_id])
        fingerprint = digest([incident_id, action.model_dump()])
        previous = await db.scalar(
            select(m.OperationalIncidentEvent).where(m.OperationalIncidentEvent.request_key == key)
        )
        if previous:
            if previous.request_hash != fingerprint:
                raise HTTPException(409, "Incident request conflict")
            return previous.result
        if row.version != action.expected_version:
            raise HTTPException(409, "Incident changed; refresh before acting")
        if row.state not in ACTIVE:
            raise HTTPException(409, "Incident is terminal; new detection may reopen it")
        now = await ops._clock(db)
        if action.action == "acknowledge":
            if row.state != "open" or action.reason_code != "investigating":
                raise HTTPException(409, "Invalid acknowledgement")
            row.state = "acknowledged"
            # Acknowledgement does not postpone an already due escalation.
        elif action.action == "disposition":
            if action.reason_code not in {
                "investigating",
                "awaiting_review",
                "false_positive",
                "duplicate",
            }:
                raise HTTPException(409, "Invalid disposition")
            row.state = (
                "disposed"
                if action.reason_code in {"false_positive", "duplicate"}
                else "acknowledged"
            )
        elif action.action == "resolve":
            if action.reason_code != "verified_recovered":
                raise HTTPException(409, "Recovery verification required")
            if row.source_kind == "dispatch":
                dispatch = await db.get(m.GameCompletionDispatch, row.source_id)
                if dispatch is None or dispatch.state != "processed":
                    raise HTTPException(409, "Dispatch requires separate authorized recovery")
            elif row.code in {"monitor_incomplete", "heartbeat_missing"}:
                state = await db.get(m.OperationalMonitorState, row.source_id)
                observed = (
                    state.last_scan_at
                    if state and row.code == "monitor_incomplete"
                    else state.last_heartbeat_at
                    if state
                    else None
                )
                if (
                    observed is None
                    or (now - ops._utc(observed)).total_seconds()
                    >= settings.INCIDENT_HEARTBEAT_SECONDS
                    or (row.code == "monitor_incomplete" and not state.complete)
                ):
                    raise HTTPException(409, "Operational condition remains unknown")
            row.state = "resolved"
        else:
            paused = action.action == "pause"
            if action.reason_code != ("safety_hold" if paused else "approved_resume"):
                raise HTTPException(409, "Explicit recovery decision required")
            delegation = ops._delegated.set(transaction)
            try:
                await ops.set_pause(
                    db,
                    paused=paused,
                    operator_user_id=user_id,
                    reason="OR-4 human incident decision " + row.id,
                )
            finally:
                ops._delegated.reset(delegation)
        row.version += 1
        await event(
            db,
            row,
            now,
            action.action,
            actor="human",
            user_id=user_id,
            request_key=key,
            request_hash=fingerprint,
            reason=action.reason_code,
        )
        return snapshot(row)


async def listing(db, *, user_id, limit=50, offset=0, state=None):
    enabled()
    async with ops._transaction(db):
        await operator(db, user_id)
        query = select(m.OperationalIncident)
        count = select(func.count()).select_from(m.OperationalIncident)
        if state:
            query = query.where(m.OperationalIncident.state == state)
            count = count.where(m.OperationalIncident.state == state)
        items = (
            await db.scalars(
                query.order_by(m.OperationalIncident.first_seen_at.desc(), m.OperationalIncident.id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        ctl = await db.get(m.OperationalIncidentControl, "global")
        recovery = await db.get(m.CompletionRecoveryControl, "global")
        delivery = (
            await db.execute(
                select(m.OperationalNotification.state, func.count()).group_by(
                    m.OperationalNotification.state
                )
            )
        ).all()
        return {
            "recovery": {"paused": recovery.paused if recovery else True},
            "items": [snapshot(row) for row in items],
            "total": await db.scalar(count),
            "limit": limit,
            "offset": offset,
            "monitoring": {
                "coverage": "unknown",
                "reason": "bounded_scans_not_exhaustive",
                "last_detection_at": ops._utc(ctl.scanned_at).isoformat()
                if ctl and ctl.scanned_at
                else None,
            },
            "delivery": {
                "enabled": settings.INCIDENT_DELIVERY_ENABLED,
                "provider_configured": False,
                "counts": dict(delivery),
            },
        }


async def detail(db, *, user_id, incident_id, before_sequence=None):
    enabled()
    async with ops._transaction(db):
        await operator(db, user_id)
        row = await db.get(m.OperationalIncident, incident_id, with_for_update={"read": True})
        if row is None:
            raise HTTPException(404, "Incident not found")
        query = select(m.OperationalIncidentEvent).where(
            m.OperationalIncidentEvent.incident_id == row.id
        )
        if before_sequence is not None:
            query = query.where(m.OperationalIncidentEvent.sequence < before_sequence)
        events = (
            await db.scalars(query.order_by(m.OperationalIncidentEvent.sequence.desc()).limit(100))
        ).all()
        return {
            "incident": snapshot(row),
            "source": {"kind": row.source_kind, "reference": row.source_id},
            "events": [
                {
                    "id": e.id,
                    "sequence": e.sequence,
                    "kind": e.kind,
                    "actor_kind": e.actor_kind,
                    "actor_reference": e.actor_user_id or e.principal_id or "system",
                    "source_audit_id": e.source_audit_id,
                    "reason_code": e.reason_code,
                    "recorded_at": ops._utc(e.recorded_at).isoformat(),
                }
                for e in events
            ],
            "events_complete": len(events) < 100,
        }
