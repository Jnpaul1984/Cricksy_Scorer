"""Synthetic adapters only: no outbound messages, addresses or credentials."""

import asyncio
import dataclasses
import datetime as dt

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from backend.config import settings
from backend.services import operational_notification_service as service
from backend.sql_app import models as m
from backend.sql_app.database import SessionLocal
from backend.tests import test_operational_incidents as cases

_setup_db = cases._setup_db
incident_case = cases.incident_case
call = cases.call
detected = cases.detected


@pytest.fixture
async def delivery_case(incident_case, monkeypatch):
    monkeypatch.setattr(settings, "INCIDENT_DELIVERY_ENABLED", True)
    monkeypatch.setattr(settings, "INCIDENT_NOTIFICATION_CHANNELS", ("email",))
    await detected(incident_case)
    return incident_case


class Adapter:
    def __init__(self, outcomes=None, statuses=None):
        self.outcomes = list(outcomes or [service.DeliveryResult("delivered", "synthetic-receipt")])
        self.statuses = list(statuses or [service.DeliveryResult("unknown")])
        self.sent = []
        self.lookups = []

    async def send(self, key, envelope):
        self.sent.append((key, envelope))
        result = self.outcomes.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def status(self, key):
        self.lookups.append(key)
        return self.statuses.pop(0)


async def test_success_requires_receipt_and_redacted_envelope(delivery_case):
    adapter = Adapter()
    assert await service.deliver_once(adapter) == "delivered"
    assert len(adapter.sent) == 1
    payload = dataclasses.asdict(adapter.sent[0][1])
    assert set(payload) == {"reference", "severity", "channel", "target", "message"}
    assert "synthetic" not in str(payload) and "worker_error" not in str(payload)
    async with SessionLocal() as db:
        receipt = await db.scalar(select(m.OperationalNotificationReceipt))
        assert receipt.outcome == "delivered" and len(receipt.receipt_digest) == 64
        assert "synthetic-receipt" not in receipt.receipt_digest


@pytest.mark.parametrize(
    "result",
    [
        service.DeliveryResult("delivered"),
        service.DeliveryResult("delivered", "private/error@example.com"),
        service.DeliveryResult("unknown"),
        RuntimeError("private token and match evidence must never escape"),
    ],
)
async def test_uncertain_or_invalid_confirmation_never_delivered(delivery_case, result, caplog):
    adapter = Adapter([result])
    assert await service.deliver_once(adapter) == "unknown"
    assert "private token" not in caplog.text and "match evidence" not in caplog.text
    async with SessionLocal() as db:
        row = await db.scalar(select(m.OperationalNotification))
        assert row.state == "unknown" and row.send_count == 1


async def test_bounded_retry_budget_stable_key_and_immutable_attempts(delivery_case):
    adapter = Adapter([service.DeliveryResult("retryable")] * 5)
    for index in range(5):
        assert await service.deliver_once(adapter) == ("failed" if index == 4 else "pending")
        delivery_case["clock"]["now"] += dt.timedelta(seconds=1800)
    assert await service.deliver_once(adapter) == "idle"
    assert len({key for key, _ in adapter.sent}) == 1
    async with SessionLocal() as db:
        assert (
            await db.scalar(select(func.count()).select_from(m.OperationalNotificationAttempt)) == 5
        )
        assert (
            await db.scalar(select(func.count()).select_from(m.OperationalNotificationReceipt)) == 5
        )


async def test_process_restart_lost_response_reconciles_without_resend(delivery_case):
    # Server reservation committed; the process disappears after provider send.
    reservation = await call(service.reserve)
    key, attempt, _, envelope = reservation
    adapter = Adapter(statuses=[service.DeliveryResult("delivered", "restart-confirmed")])
    delivery_case["clock"]["now"] += dt.timedelta(seconds=31)
    assert await service.deliver_once(adapter) == "delivered"
    assert adapter.sent == [] and adapter.lookups == [key]
    async with SessionLocal() as db:
        attempts = (
            await db.scalars(
                select(m.OperationalNotificationAttempt).order_by(
                    m.OperationalNotificationAttempt.sequence
                )
            )
        ).all()
        assert [a.kind for a in attempts] == ["send", "reconcile"]
        assert (await db.get(m.OperationalNotification, key)).send_count == 1
    # Fenced old success cannot overwrite the newer confirmation.
    assert (
        await call(
            service.complete,
            notification_id=key,
            attempt_id=attempt,
            result=service.DeliveryResult("delivered", "late-receipt"),
        )
        == "stale"
    )


async def test_unknown_stays_unknown_until_definitive_non_delivery(delivery_case):
    adapter = Adapter(
        [service.DeliveryResult("unknown"), service.DeliveryResult("delivered", "after-reconcile")],
        [service.DeliveryResult("unknown"), service.DeliveryResult("retryable")],
    )
    assert await service.deliver_once(adapter) == "unknown"
    for result in ["unknown", "pending", "delivered"]:
        delivery_case["clock"]["now"] += dt.timedelta(seconds=1800)
        assert await service.deliver_once(adapter) == result
    assert len(adapter.sent) == 2 and len(adapter.lookups) == 2
    assert len({key for key, _ in adapter.sent}) == 1


async def test_concurrent_dispatchers_cannot_duplicate_send(delivery_case):
    started, release = asyncio.Event(), asyncio.Event()

    class Slow(Adapter):
        async def send(self, key, envelope):
            started.set()
            await release.wait()
            return await super().send(key, envelope)

    adapter = Slow()
    task = asyncio.create_task(service.deliver_once(adapter))
    await asyncio.wait_for(started.wait(), timeout=5)
    assert await service.deliver_once(Adapter()) == "idle"
    release.set()
    assert await task == "delivered" and len(adapter.sent) == 1


async def test_cancellation_and_late_completion_preserve_consumed_send(delivery_case):
    started = asyncio.Event()

    class Hanging(Adapter):
        async def send(self, key, envelope):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(service.deliver_once(Hanging()))
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with SessionLocal() as db:
        row = await db.scalar(select(m.OperationalNotification))
        assert row.send_count == 1 and row.state == "leased"
        key, attempt = row.id, row.lease_id
    delivery_case["clock"]["now"] += dt.timedelta(seconds=31)
    assert (
        await call(
            service.complete,
            notification_id=key,
            attempt_id=attempt,
            result=service.DeliveryResult("delivered", "too-late"),
        )
        == "unknown"
    )


async def test_adapter_timeout_is_unknown(delivery_case, monkeypatch):
    monkeypatch.setattr(settings, "INCIDENT_DELIVERY_LEASE_SECONDS", 0.01)

    class Timeout(Adapter):
        async def send(self, key, envelope):
            await asyncio.Event().wait()

    assert await service.deliver_once(Timeout()) == "unknown"


async def test_default_off_and_no_provider_are_never_success(delivery_case, monkeypatch):
    assert await service.deliver_once(None) == "provider_unavailable"
    adapter = Adapter()
    monkeypatch.setattr(settings, "INCIDENT_DELIVERY_ENABLED", False)
    assert await service.deliver_once(adapter) == "idle" and not adapter.sent
    async with SessionLocal() as db:
        assert (
            await db.scalar(select(func.count()).select_from(m.OperationalNotificationAttempt)) == 0
        )


async def test_delivery_history_immutable_and_downgrade_protected(delivery_case):
    assert await service.deliver_once(Adapter()) == "delivered"
    for statement in [
        "DELETE FROM operational_notification_attempts",
        "UPDATE operational_notification_attempts SET id=id",
        "DELETE FROM operational_notification_receipts",
        "UPDATE operational_notification_receipts SET id=id",
    ]:
        async with SessionLocal() as db:
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text(statement))
            await db.rollback()
    async with SessionLocal() as db:
        row = await db.scalar(select(m.OperationalNotification))
    response = await call(
        service.history, user_id=delivery_case["admin"], incident_id=row.incident_id
    )
    assert response["items"][0]["attempts"][0]["confirmed"] is True
    assert response["provider_configured"] is False


async def test_notification_routing_facts_cannot_be_rewritten(delivery_case):
    async with SessionLocal() as db:
        with pytest.raises(DBAPIError, match="immutable"):
            await db.execute(text("UPDATE operational_notification_outbox SET target='backup'"))
        await db.rollback()


async def test_delivery_attempt_pagination_does_not_hide_unknown_history(delivery_case):
    now = delivery_case["clock"]["now"]
    async with SessionLocal() as db:
        row = await db.scalar(select(m.OperationalNotification))
        key, incident_id = row.id, row.incident_id
        for sequence in range(1, 53):
            db.add(
                m.OperationalNotificationAttempt(
                    id=f"history-attempt-{sequence}",
                    notification_id=key,
                    sequence=sequence,
                    kind="reconcile",
                    started_at=now,
                    deadline_at=now + dt.timedelta(seconds=30),
                )
            )
        await db.commit()
    first = await call(service.history, user_id=delivery_case["admin"], incident_id=incident_id)
    assert len(first["items"][0]["attempts"]) == 50 and not first["items"][0]["attempts_complete"]
    second = await call(
        service.history,
        user_id=delivery_case["admin"],
        incident_id=incident_id,
        notification_id=key,
        before_sequence=3,
    )
    assert [item["sequence"] for item in second["items"][0]["attempts"]] == [2, 1]
    assert second["items"][0]["attempts_complete"]
