"""OR-4 adversarial acceptance against disposable migrated PostgreSQL."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from backend import security
from backend.api.schemas.operational_incidents import IncidentAction
from backend.config import Settings, settings
from backend.services import operational_incident_service as service
from backend.services import team_performance_recovery_operations as ops
from backend.sql_app import models as m
from backend.sql_app.database import Base, SessionLocal, get_engine, reset_engine

PG = os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") == "1"


@pytest.fixture(scope="session")
async def _setup_db():
    # Select the existing test-only NullPool after pytest's loop context exists.
    reset_engine()
    engine = get_engine()
    if not PG:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    else:
        assert engine.dialect.name == "postgresql"
    yield engine
    await engine.dispose()


async def call(fn, **kwargs):
    async with SessionLocal() as db:
        return await fn(db, **kwargs)


@pytest.fixture
async def incident_case(reset_db, monkeypatch):
    if not PG:
        pytest.skip("OR-4 integration requires disposable migrated PostgreSQL")

    async def cleanup():
        async with SessionLocal() as db:
            await db.execute(
                text(
                    "TRUNCATE operational_incidents, operational_incident_control, operational_monitor_state, recovery_service_principals CASCADE"
                )
            )
            await db.commit()

    await cleanup()
    clock = {"now": dt.datetime.now(dt.UTC)}

    async def now(_db):
        return clock["now"]

    monkeypatch.setattr(ops, "_clock", now)
    monkeypatch.setattr(settings, "OPERATIONAL_INCIDENTS_ENABLED", True)
    async with SessionLocal() as db:
        admin = m.User(
            email="or4-admin@example.test",
            hashed_password="synthetic",
            is_active=True,
            is_superuser=True,
        )
        outsider = m.User(
            email="or4-staff@example.test",
            hashed_password="synthetic",
            is_active=True,
            is_superuser=False,
            role="org_pro",
        )
        db.add_all([admin, outsider])
        await db.flush()
        ids = {"admin": admin.id, "outsider": outsider.id, "clock": clock}
        await db.commit()
    yield ids
    await cleanup()


async def detected(case, *, code="worker_error", source="synthetic", kind="service"):
    async with SessionLocal() as db, ops._transaction(db):
        await service.control(db)
        row = await service.observe(
            db, source_kind=kind, source_id=source, code=code, now=case["clock"]["now"]
        )
        return service.snapshot(row)


def action(version, kind="acknowledge", reason="investigating", request=None):
    return IncidentAction(
        request_id=request or str(uuid.uuid4()),
        expected_version=version,
        action=kind,
        reason_code=reason,
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"INCIDENT_SCAN_LIMIT": 251},
        {"INCIDENT_PENDING_SECONDS": 119},
        {"INCIDENT_ACK_SECONDS": 0},
        {"INCIDENT_DELIVERY_MAX_ATTEMPTS": 6},
        {"INCIDENT_NOTIFICATION_CHANNELS": ("sms-provider",)},
        {"INCIDENT_NOTIFICATION_CHANNELS": ("email", "email")},
        {"INCIDENT_WORKER_ENABLED": True},
        {"INCIDENT_DELIVERY_ENABLED": True},
    ],
)
def test_invalid_settings_fail_closed(bad):
    with pytest.raises(ValidationError):
        Settings(
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            APP_SECRET_KEY="synthetic",
            _env_file=None,
            **bad,
        )


def test_default_off_and_closed_action_schema():
    config = Settings(
        DATABASE_URL="sqlite+aiosqlite:///:memory:", APP_SECRET_KEY="synthetic", _env_file=None
    )
    assert (
        not config.OPERATIONAL_INCIDENTS_ENABLED
        and not config.INCIDENT_WORKER_ENABLED
        and not config.INCIDENT_DELIVERY_ENABLED
    )
    assert config.INCIDENT_ACK_SECONDS == 300 and config.INCIDENT_ESCALATION_SECONDS == 900
    with pytest.raises(ValidationError):
        IncidentAction(**action(1).model_dump(), evidence={"raw": "forbidden"})


async def test_dedup_deadlines_history_and_no_outbox_amplification(incident_case):
    first = await detected(incident_case)
    incident_case["clock"]["now"] += dt.timedelta(seconds=20)
    second = await detected(incident_case)
    assert first["id"] == second["id"] and second["occurrences"] == 2
    assert (
        first["acknowledge_by"] == second["acknowledge_by"]
        and first["escalate_at"] == second["escalate_at"]
    )
    async with SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(m.OperationalIncidentEvent)) == 2
        assert await db.scalar(select(func.count()).select_from(m.OperationalNotification)) == 2


@pytest.mark.parametrize("code,severity", list(service.CODES.items()))
async def test_severity_is_typed(incident_case, code, severity):
    row = await detected(incident_case, code=code)
    assert row["severity"] == severity


async def test_ack_idempotency_conflict_and_optimistic_concurrency(incident_case):
    row = await detected(incident_case)
    body = action(1)
    kwargs = {"incident_id": row["id"], "user_id": incident_case["admin"], "action": body}
    first = await call(service.act, **kwargs)
    assert first["state"] == "acknowledged"
    assert await call(service.act, **kwargs) == first
    for next_body in [
        action(1),
        action(2, kind="resolve", reason="verified_recovered", request=body.request_id),
    ]:
        with pytest.raises(HTTPException) as error:
            await call(service.act, **{**kwargs, "action": next_body})
        assert error.value.status_code == 409


async def test_due_acknowledged_incidents_keep_escalating_to_backup(incident_case):
    row = await detected(incident_case)
    await call(service.act, incident_id=row["id"], user_id=incident_case["admin"], action=action(1))
    incident_case["clock"]["now"] += dt.timedelta(seconds=300)
    result = await call(service.scan)
    assert result["escalated"] == 1
    async with SessionLocal() as db:
        targets = (await db.scalars(select(m.OperationalNotification.target))).all()
        assert targets.count("primary") == 2 and targets.count("backup") == 2
    incident_case["clock"]["now"] += dt.timedelta(seconds=900)
    assert (await call(service.scan))["escalated"] == 1
    assert (await call(service.detail, user_id=incident_case["admin"], incident_id=row["id"]))[
        "incident"
    ]["escalation"] == 2


async def test_concurrent_detections_are_serialized(incident_case):
    results = await asyncio.gather(*(detected(incident_case) for _ in range(4)))
    assert len({row["id"] for row in results}) == 1
    assert (
        await call(service.detail, user_id=incident_case["admin"], incident_id=results[0]["id"])
    )["incident"]["occurrences"] == 4


async def test_private_routes_roles_and_service_tokens(incident_case, school_client):
    root = "/api/admin/operational-incidents"
    row = await detected(incident_case)
    for user in [incident_case["outsider"], "different-tenant-user"]:
        token = security.create_access_token({"sub": user})
        for suffix in ["", "/" + row["id"], "/" + row["id"] + "/deliveries"]:
            result = school_client.get(root + suffix, headers={"Authorization": "Bearer " + token})
            assert result.status_code in {401, 403} and row["id"] not in result.text
    for token in [
        "crs_" + "x" * 43,
        security.create_access_token(
            {"sub": incident_case["admin"], "purpose": "completion-recovery"}
        ),
    ]:
        assert (
            school_client.get(root, headers={"Authorization": "Bearer " + token}).status_code == 401
        )
    headers = {
        "Authorization": "Bearer " + security.create_access_token({"sub": incident_case["admin"]})
    }
    response = school_client.get(root, headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["monitoring"]["coverage"] == "unknown"
    assert response.json()["delivery"]["provider_configured"] is False
    assert "source_id" not in response.text
    assert (
        school_client.post(
            root + "/" + row["id"] + "/actions", headers=headers, json=action(1).model_dump()
        ).status_code
        == 200
    )


async def test_human_privilege_revocation_rechecked_in_transaction(incident_case):
    row = await detected(incident_case)
    async with SessionLocal() as db:
        admin = await db.get(m.User, incident_case["admin"])
        admin.is_superuser = False
        await db.commit()
    for fn, extra in [
        (service.listing, {}),
        (service.detail, {"incident_id": row["id"]}),
        (service.act, {"incident_id": row["id"], "action": action(1)}),
    ]:
        with pytest.raises(HTTPException) as error:
            await call(fn, user_id=incident_case["admin"], **extra)
        assert error.value.status_code == 403


async def test_pause_resume_atomic_human_audit_and_no_gate_activation(incident_case):
    row = await detected(incident_case)
    for version, kind, reason in [(1, "pause", "safety_hold"), (2, "resume", "approved_resume")]:
        await call(
            service.act,
            incident_id=row["id"],
            user_id=incident_case["admin"],
            action=action(version, kind, reason),
        )
    async with SessionLocal() as db:
        ctl = await db.get(m.CompletionRecoveryControl, "global")
        assert ctl.paused is False
        audits = (
            await db.scalars(
                select(m.CompletionRecoveryOperationAudit).where(
                    m.CompletionRecoveryOperationAudit.actor_user_id == incident_case["admin"]
                )
            )
        ).all()
        assert {e.event for e in audits} == {"pause", "resume"}
        assert all(e.service_principal_id is None for e in audits)
    assert (
        settings.RECOVERY_SERVICE_AUTH_ENABLED is False
        and settings.RECOVERY_SERVICE_MUTATIONS_ENABLED is False
    )
    assert settings.WORKER_ENABLED is False
    assert (await call(service.listing, user_id=incident_case["admin"]))["recovery"][
        "paused"
    ] is False


async def test_review_required_never_auto_resolved_or_repaired(incident_case):
    now = incident_case["clock"]["now"]
    async with SessionLocal() as db:
        proof = m.GameCompletionEvidence(
            id="review-proof",
            game_id="review-game",
            occurred_at=now,
            scopes=[],
            evidence={"immutable": "private report scores"},
        )
        db.add(proof)
        await db.flush()
        db.add(m.GameCompletionDispatch(evidence_id=proof.id, state="review_required", attempts=3))
        await db.commit()
    await call(service.scan)
    async with SessionLocal() as db:
        row = await db.scalar(
            select(m.OperationalIncident).where(m.OperationalIncident.code == "review_required")
        )
        incident_id = row.id
    with pytest.raises(HTTPException, match="409"):
        await call(
            service.act,
            incident_id=incident_id,
            user_id=incident_case["admin"],
            action=action(1, "resolve", "verified_recovered"),
        )
    await call(
        service.act,
        incident_id=incident_id,
        user_id=incident_case["admin"],
        action=action(1, "disposition", "awaiting_review"),
    )
    await call(service.scan)
    async with SessionLocal() as db:
        proof = await db.get(m.GameCompletionEvidence, "review-proof")
        dispatch = await db.get(m.GameCompletionDispatch, "review-proof")
        assert (
            proof.evidence == {"immutable": "private report scores"}
            and dispatch.state == "review_required"
            and dispatch.attempts == 3
        )
        assert (await db.get(m.OperationalIncident, incident_id)).state == "acknowledged"


async def test_large_growing_backlogs_circular_detection_not_healthy(incident_case, monkeypatch):
    monkeypatch.setattr(settings, "INCIDENT_SCAN_LIMIT", 250)
    async with SessionLocal() as db:
        for index in range(301):
            db.add(
                m.GameCompletionEvidence(
                    id=f"proof-{index:04}",
                    game_id=f"game-{index}",
                    occurred_at=incident_case["clock"]["now"],
                    scopes=[],
                    evidence={},
                )
            )
        await db.flush()
        for index in range(301):
            db.add(
                m.GameCompletionDispatch(
                    evidence_id=f"proof-{index:04}",
                    state="processed" if index < 300 else "failed",
                    attempts=1,
                )
            )
        await db.commit()
    await call(service.scan)
    async with SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(m.OperationalIncident)) == 0
        for index in range(301, 576):
            db.add(
                m.GameCompletionEvidence(
                    id=f"proof-{index:04}",
                    game_id=f"game-{index}",
                    occurred_at=incident_case["clock"]["now"],
                    scopes=[],
                    evidence={},
                )
            )
        await db.flush()
        for index in range(301, 576):
            db.add(
                m.GameCompletionDispatch(
                    evidence_id=f"proof-{index:04}", state="processed", attempts=1
                )
            )
        await db.commit()
    await call(service.scan)
    rows = await call(service.listing, user_id=incident_case["admin"])
    assert rows["total"] == 1 and rows["items"][0]["code"] == "dispatch_failed"
    assert rows["monitoring"]["coverage"] == "unknown"
    await call(service.scan)
    await call(service.scan)
    async with SessionLocal() as db:
        assert (await db.get(m.OperationalIncidentControl, "global")).proof_cursor == "proof-0249"


async def test_terminal_disposition_reopens_on_repeated_signal(incident_case):
    row = await detected(incident_case)
    await call(
        service.act,
        incident_id=row["id"],
        user_id=incident_case["admin"],
        action=action(1, "disposition", "false_positive"),
    )
    again = await detected(incident_case)
    assert again["id"] == row["id"] and again["state"] == "open" and again["version"] == 3


async def test_event_pagination_retains_all_history(incident_case):
    row = None
    for _ in range(102):
        row = await detected(incident_case)
    first = await call(service.detail, user_id=incident_case["admin"], incident_id=row["id"])
    assert len(first["events"]) == 100 and not first["events_complete"]
    rest = await call(
        service.detail,
        user_id=incident_case["admin"],
        incident_id=row["id"],
        before_sequence=first["events"][-1]["sequence"],
    )
    assert len(rest["events"]) == 2 and rest["events_complete"]


async def test_append_only_and_populated_downgrade_refusal(incident_case):
    await detected(incident_case)
    for sql in [
        "UPDATE operational_incident_events SET kind='forged'",
        "DELETE FROM operational_incident_events",
    ]:
        async with SessionLocal() as db:
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text(sql))
            await db.rollback()
    from backend.tests.test_recovery_service_authorization import migration

    result = await migration("downgrade", "20261130020000")
    assert result.returncode != 0 and "Cannot downgrade populated operational" in result.stderr
    async with SessionLocal() as db:
        assert await db.scalar(text("SELECT version_num FROM alembic_version")) == "20261130030000"


async def test_default_off_worker_does_nothing(incident_case, monkeypatch):
    from backend.scripts.run_incident_notification_worker import run

    monkeypatch.setattr(settings, "INCIDENT_WORKER_ENABLED", False)
    assert await run(once=True) == 0
    async with SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(m.OperationalIncidentControl)) == 0


async def test_real_or2_reports_atomic_idempotent_and_incomplete_scans(incident_case, monkeypatch):
    from backend.tests.test_recovery_service_authorization import identity as fixture, invoke

    identity = await fixture.__wrapped__(monkeypatch)
    # OR-2 fixture supplies its clock; no production principal/credential exists.
    async with SessionLocal() as db:
        for index in range(250):
            db.add(
                m.GameCompletionEvidence(
                    id=f"monitor-{index}",
                    game_id=f"monitor-game-{index}",
                    occurred_at=identity["clock"]["now"],
                    scopes=[],
                    evidence={"private": True},
                )
            )
        await db.flush()
        for index in range(250):
            db.add(
                m.GameCompletionDispatch(
                    evidence_id=f"monitor-{index}", state="pending", attempts=0
                )
            )
        await db.commit()
    response = await invoke(identity, "monitor", request_id="first-monitor")
    assert response["complete"] is False
    assert await invoke(identity, "monitor", request_id="first-monitor") == response
    await invoke(identity, "monitor", request_id="second-monitor")
    await invoke(identity, "heartbeat", code="alive", request_id="heartbeat")
    await invoke(identity, "incident:report", code="review_required", request_id="review")
    async with SessionLocal() as db:
        incomplete = await db.scalar(
            select(m.OperationalIncident).where(m.OperationalIncident.code == "monitor_incomplete")
        )
        assert incomplete.occurrences == 2 and incomplete.state == "open"
        events = (
            await db.scalars(
                select(m.OperationalIncidentEvent).where(
                    m.OperationalIncidentEvent.incident_id == incomplete.id
                )
            )
        ).all()
        assert len(events) == 2 and all(
            e.actor_kind == "service" and e.actor_user_id is None and e.source_audit_id
            for e in events
        )
        assert (await db.get(m.OperationalMonitorState, identity["principal"])).last_heartbeat_at
        assert not (await db.get(m.RecoveryServicePrincipal, identity["principal"])).__dict__.get(
            "is_superuser"
        )
    with pytest.raises(HTTPException, match="409"):
        await call(
            service.act,
            incident_id=incomplete.id,
            user_id=identity["operator"],
            action=action(2, "resolve", "verified_recovered"),
        )

    # Roll back receipt and incident together when ingestion fails.
    async def broken(*args, **kwargs):
        raise RuntimeError("synthetic ingestion failure")

    monkeypatch.setattr(service, "ingest_service", broken)
    with pytest.raises(RuntimeError):
        await invoke(identity, "incident:report", code="worker_error", request_id="must-rollback")
    async with SessionLocal() as db:
        assert not await db.scalar(
            select(m.RecoveryServiceAudit).where(
                m.RecoveryServiceAudit.request_id == "must-rollback"
            )
        )
        assert not await db.scalar(
            select(m.OperationalIncident).where(m.OperationalIncident.code == "worker_error")
        )


async def test_heartbeat_absence_unknown_monitor_and_successful_human_resolution(
    incident_case, monkeypatch
):
    from backend.tests.test_recovery_service_authorization import identity as fixture, invoke

    identity = await fixture.__wrapped__(monkeypatch)
    identity["clock"]["now"] += dt.timedelta(seconds=181)
    await call(service.scan)
    async with SessionLocal() as db:
        codes = {row.code: row for row in (await db.scalars(select(m.OperationalIncident))).all()}
    assert set(codes) == {"heartbeat_missing", "monitor_incomplete"}
    await invoke(identity, "heartbeat", code="alive")
    await invoke(identity, "monitor")
    for row in codes.values():
        result = await call(
            service.act,
            incident_id=row.id,
            user_id=identity["operator"],
            action=action(row.version, "resolve", "verified_recovered"),
        )
        assert result["state"] == "resolved"


async def test_empty_migration_roundtrip_preserves_completion_evidence(incident_case):
    from backend.tests.test_recovery_service_authorization import migration

    async with SessionLocal() as db:
        db.add(
            m.GameCompletionEvidence(
                id="roundtrip-proof",
                game_id="roundtrip-game",
                occurred_at=incident_case["clock"]["now"],
                scopes=[],
                evidence={"preserve": True},
            )
        )
        await db.commit()
    for operation, target in [("downgrade", "20261130020000"), ("upgrade", "head")]:
        result = await migration(operation, target)
        assert result.returncode == 0, result.stderr
    async with SessionLocal() as db:
        assert (await db.get(m.GameCompletionEvidence, "roundtrip-proof")).evidence == {
            "preserve": True
        }


async def test_gate_change_during_ingestion_rolls_back_receipt_and_incident(
    incident_case, monkeypatch
):
    from backend.tests.test_recovery_service_authorization import identity as fixture, invoke

    identity = await fixture.__wrapped__(monkeypatch)
    original = service.ingest_service

    async def pause_gate(*args, **kwargs):
        await original(*args, **kwargs)
        monkeypatch.setattr(settings, "RECOVERY_SERVICE_MUTATIONS_ENABLED", False)

    monkeypatch.setattr(service, "ingest_service", pause_gate)
    with pytest.raises(HTTPException) as error:
        await invoke(identity, "incident:report", code="worker_error", request_id="gate-boundary")
    assert error.value.status_code == 503
    async with SessionLocal() as db:
        assert not await db.scalar(
            select(m.RecoveryServiceAudit).where(
                m.RecoveryServiceAudit.request_id == "gate-boundary"
            )
        )
        assert not await db.scalar(select(m.OperationalIncident))


async def test_heartbeat_capability_cannot_be_promoted_to_incident_reporting(
    incident_case, monkeypatch
):
    from backend.tests.test_recovery_service_authorization import identity as fixture, invoke, mint

    identity = await fixture.__wrapped__(monkeypatch)
    token = await mint(scopes=["heartbeat"])
    limited = {**identity, "token": token["access_token"]}
    with pytest.raises(HTTPException) as error:
        await invoke(limited, "incident:report", code="worker_error")
    assert error.value.status_code == 403
    # OR-2's shared report schema permits this code, but heartbeat authority
    # must not grant the separate incident:report capability indirectly.
    await invoke(limited, "heartbeat", code="worker_error")
    await invoke(limited, "heartbeat", code="alive")
    async with SessionLocal() as db:
        assert not await db.scalar(select(m.OperationalIncident))
        assert (await db.get(m.OperationalMonitorState, identity["principal"])).last_heartbeat_at
