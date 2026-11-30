"""OR-2 security/commit ordering against disposable Alembic-migrated PostgreSQL."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import subprocess
import sys
import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from backend.config import Settings, settings
from backend import security_service as service
from backend.services import team_performance_recovery_operations as ops
from backend.sql_app import models
from backend.sql_app.database import SessionLocal, get_engine, reset_engine

pytestmark = pytest.mark.skipif(
    os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1",
    reason="OR-2 requires disposable migrated PostgreSQL",
)
API = "/api/service/completion-recovery"
SECRET = "synthetic_or2_credential_0000000000000000000000000000"
OTHER_SECRET = "synthetic_or2_rotation_11111111111111111111111111111"


@pytest.fixture(scope="session")
async def _setup_db():
    reset_engine()
    engine = get_engine()
    assert engine.dialect.name == "postgresql"
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_service(reset_db):
    async def clean():
        async with SessionLocal() as db:
            await db.execute(
                text(
                    "TRUNCATE recovery_service_principals, recovery_service_tokens, recovery_service_audit, "
                    "completion_recovery_operation_audit, completion_recovery_attempts, "
                    "completion_recovery_proof_state, completion_recovery_runs, completion_recovery_control CASCADE"
                )
            )
            await db.commit()

    await clean()
    yield
    await clean()


async def call(function, *args, **kwargs):
    async with SessionLocal() as db:
        return await function(db, *args, **kwargs)


@pytest.fixture
async def identity(monkeypatch):
    clock = {"now": dt.datetime.now(dt.UTC)}

    async def now(_db):
        return clock["now"]

    monkeypatch.setattr(ops, "_clock", now)
    monkeypatch.setattr(settings, "RECOVERY_SERVICE_AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "RECOVERY_SERVICE_MUTATIONS_ENABLED", True)
    async with SessionLocal() as db:
        operator = models.User(
            email="or2-human@example.com",
            hashed_password="synthetic",
            is_active=True,
            is_superuser=True,
        )
        db.add(operator)
        org = models.Organization(
            name="Synthetic School", organization_type="school", status="active"
        )
        db.add(org)
        await db.flush()
        team = models.Team(name="Synthetic Free Team", organization_id=org.id, status="active")
        db.add(team)
        await db.commit()
        user_id, org_id, team_id = operator.id, org.id, team.id
    scopes = [{"organization_id": org_id, "team_id": team_id}]
    await call(
        service.change_identity,
        operator_user_id=user_id,
        principal_id="synthetic-service",
        operation="enroll",
        credential=SECRET,
        expires_at=clock["now"] + dt.timedelta(days=1),
        capabilities=sorted(service.CAPABILITIES),
        team_scopes=scopes,
    )
    # Synthetic fixture activation only; enrollment has no activation API.
    async with SessionLocal() as db:
        principal = await db.get(models.RecoveryServicePrincipal, "synthetic-service")
        assert principal.active is False
        principal.active = True
        await db.commit()
    await call(ops.set_pause, paused=False, operator_user_id=user_id, reason="Synthetic OR-2 test")
    token = await mint()
    return {
        "clock": clock,
        "operator": user_id,
        "scopes": scopes,
        "token": token["access_token"],
        "principal": "synthetic-service",
    }


async def mint(*, nonce=None, scopes=None, credential=SECRET, principal="synthetic-service"):
    return await call(
        service.issue_token,
        principal_id=principal,
        credential=credential,
        nonce=nonce or str(uuid.uuid4()),
        purpose=service.PURPOSE,
        audience=service.AUDIENCE,
        scopes=scopes or sorted(service.CAPABILITIES),
    )


async def invoke(identity, capability, *, request_id=None, raw=None, **payload):
    return await call(
        service.invoke,
        raw=raw or identity["token"],
        capability=capability,
        request_id=request_id or str(uuid.uuid4()),
        payload=payload,
    )


async def proof(identity, *, scopes=None, state="pending"):
    async with SessionLocal() as db:
        evidence = models.GameCompletionEvidence(
            game_id=str(uuid.uuid4()),
            occurred_at=identity["clock"]["now"] - dt.timedelta(hours=1),
            scopes=identity["scopes"] if scopes is None else scopes,
            evidence={"synthetic": True},
        )
        db.add(evidence)
        await db.flush()
        db.add(models.GameCompletionDispatch(evidence_id=evidence.id, state=state, attempts=0))
        await db.commit()
        return evidence.id


async def count(model):
    async with SessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(model))


async def begin(identity, run="synthetic-run"):
    return await invoke(identity, "run:create", run_id=run, limit=2)


def test_validated_configuration_is_default_off():
    config = Settings(
        _env_file=None,
        DATABASE_URL="postgresql+asyncpg://test:test@localhost/synthetic",
        APP_SECRET_KEY="synthetic",
    )
    assert config.RECOVERY_SERVICE_AUTH_ENABLED is False
    assert config.RECOVERY_SERVICE_MUTATIONS_ENABLED is False
    assert config.RECOVERY_SERVICE_TOKEN_SECONDS == 300
    for kwargs in (
        {"RECOVERY_SERVICE_TOKEN_SECONDS": 301},
        {"RECOVERY_SERVICE_TOKEN_SECONDS": 0},
        {"RECOVERY_SERVICE_MUTATIONS_ENABLED": True},
    ):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                DATABASE_URL="postgresql+asyncpg://test:test@localhost/synthetic",
                APP_SECRET_KEY="synthetic",
                **kwargs,
            )


async def test_http_issuance_no_store_hash_only_and_no_user(identity, school_client):
    users = await count(models.User)
    response = school_client.post(
        "/api/service-auth/token",
        json={
            "principal_id": identity["principal"],
            "credential": SECRET,
            "nonce": "http-issuance",
            "purpose": service.PURPOSE,
            "audience": service.AUDIENCE,
            "scopes": ["monitor"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    raw = response.json()["access_token"]
    async with SessionLocal() as db:
        tokens = (await db.scalars(select(models.RecoveryServiceToken))).all()
        assert any(token.digest == service.digest(raw) for token in tokens)
        assert all(token.digest != raw for token in tokens)
        principal = await db.get(models.RecoveryServicePrincipal, identity["principal"])
        assert principal.credential_digest == service.digest(SECRET)
        audit = (await db.scalars(select(models.RecoveryServiceAudit))).all()
        assert SECRET not in repr([row.response for row in audit])
        assert raw not in repr([row.response for row in audit])
    assert await count(models.User) == users


async def test_allowed_http_matrix_and_linked_attribution(identity, school_client):
    evidence_id = await proof(identity)
    headers = {"Authorization": "Bearer " + identity["token"]}

    def post(path, **payload):
        result = school_client.post(
            API + path, headers=headers, json={"request_id": str(uuid.uuid4()), **payload}
        )
        assert result.status_code == 200, result.text
        return result.json()

    assert post("/monitor")["counts"] == {"pending": 1}
    assert post("/runs", run_id="http-run", limit=2)["selected"] == 0
    reservation = post("/reserve", run_id="http-run")["reservation"]
    assert reservation["evidence_id"] == evidence_id
    result = post("/execute", run_id="http-run", attempt_id=reservation["id"])
    assert result == {"outcome": "processed"}
    assert post("/status", run_id="http-run")["outcomes"] == {"processed": 1}
    assert post("/heartbeat", run_id="http-run", code="alive")["recorded"] is True
    assert post("/incidents", run_id="http-run", code="dispatch_failed")["recorded"] is True
    assert post("/finish", run_id="http-run")["state"] == "finished"
    async with SessionLocal() as db:
        rows = (
            await db.scalars(
                select(models.CompletionRecoveryOperationAudit).where(
                    models.CompletionRecoveryOperationAudit.run_id == "http-run"
                )
            )
        ).all()
        assert {row.event for row in rows} == {
            "run_started",
            "reserved",
            "processed",
            "run_finished",
        }
        for row in rows:
            assert row.actor_user_id is None
            assert row.service_principal_id == identity["principal"]
            token = await db.get(models.RecoveryServiceToken, row.service_token_id)
            audit = await db.get(models.RecoveryServiceAudit, row.service_audit_id)
            assert token.principal_id == audit.principal_id == row.service_principal_id
            assert audit.token_id == token.id
        core = await db.scalar(
            select(models.GameCompletionRecoveryAudit).where(
                models.GameCompletionRecoveryAudit.evidence_id == evidence_id
            )
        )
        assert core.actor_user_id is None
        assert core.reason == "Scheduled recovery run http-run"
        execution = await db.scalar(
            select(models.RecoveryServiceAudit).where(
                models.RecoveryServiceAudit.operation == "execute"
            )
        )
        assert execution.completion_audit_id == core.id


@pytest.mark.parametrize(
    "path,payload,capability",
    [
        ("/monitor", {}, "monitor"),
        ("/runs", {"run_id": "denied", "limit": 1}, "run:create"),
        ("/reserve", {"run_id": "denied"}, "reserve"),
        ("/execute", {"run_id": "denied", "attempt_id": "missing"}, "execute"),
        ("/status", {"run_id": "denied"}, "status"),
        ("/finish", {"run_id": "denied"}, "finish"),
        ("/heartbeat", {"code": "alive"}, "heartbeat"),
        ("/incidents", {"code": "worker_error"}, "incident:report"),
    ],
)
async def test_each_operation_checks_its_own_permission(
    identity, school_client, path, payload, capability
):
    other = "status" if capability != "status" else "monitor"
    token = (await mint(scopes=[other]))["access_token"]
    before = await count(models.RecoveryServiceAudit)
    response = school_client.post(
        API + path,
        headers={"Authorization": "Bearer " + token},
        json={"request_id": str(uuid.uuid4()), **payload},
    )
    assert response.status_code == 403, response.text
    assert await count(models.RecoveryServiceAudit) == before


@pytest.mark.parametrize(
    "path",
    [
        "/auth/me",
        "/api/admin/team-performance/completion-recovery",
        "/api/admin/operational-incidents",
        "/api/admin/operational-incidents/private/deliveries",
    ],
)
async def test_service_token_rejected_by_human_routes(identity, school_client, path):
    response = school_client.get(path, headers={"Authorization": "Bearer " + identity["token"]})
    assert response.status_code == 401, response.text


@pytest.mark.parametrize("bad", ["", "crs_short", "human.jwt.token", "crs_" + "x" * 43])
async def test_malformed_unknown_tokens_fail_closed(identity, bad):
    with pytest.raises(HTTPException) as caught:
        await call(service.invoke, raw=bad, capability="monitor", request_id="bad", payload={})
    assert caught.value.status_code == 401


async def test_default_off_and_independent_mutation_gate(identity, monkeypatch):
    monkeypatch.setattr(settings, "RECOVERY_SERVICE_MUTATIONS_ENABLED", False)
    assert (await invoke(identity, "monitor"))["counts"] == {}
    with pytest.raises(HTTPException) as caught:
        await begin(identity)
    assert caught.value.status_code == 503
    monkeypatch.setattr(settings, "RECOVERY_SERVICE_AUTH_ENABLED", False)
    with pytest.raises(HTTPException) as caught:
        await mint()
    assert caught.value.status_code == 503
    with pytest.raises(HTTPException):
        await invoke(identity, "monitor")


@pytest.mark.parametrize(
    "change", ["purpose", "audience", "credential", "scope", "inactive", "credential_expired"]
)
async def test_issuance_denies_unapproved_credentials_and_claims(identity, change):
    kwargs = {
        "principal_id": identity["principal"],
        "credential": SECRET,
        "nonce": "invalid",
        "purpose": service.PURPOSE,
        "audience": service.AUDIENCE,
        "scopes": ["monitor"],
    }
    if change in {"purpose", "audience", "credential"}:
        kwargs[change] = "invalid"
    elif change == "scope":
        kwargs["scopes"] = ["admin"]
    else:
        async with SessionLocal() as db:
            principal = await db.get(models.RecoveryServicePrincipal, identity["principal"])
            if change == "inactive":
                principal.active = False
            else:
                principal.credential_expires_at = identity["clock"]["now"] - dt.timedelta(seconds=1)
            await db.commit()
    with pytest.raises(HTTPException):
        await call(service.issue_token, **kwargs)


async def test_issuance_nonce_and_mutation_replay(identity):
    await mint(nonce="single-use")
    with pytest.raises(HTTPException) as caught:
        await mint(nonce="single-use")
    assert caught.value.status_code == 409
    evidence_id = await proof(identity)
    first = await invoke(identity, "run:create", request_id="create", run_id="replay", limit=2)
    assert (
        await invoke(identity, "run:create", request_id="create", run_id="replay", limit=2) == first
    )
    assert await invoke(identity, "run:create", run_id="replay", limit=2) == first
    with pytest.raises(HTTPException) as caught:
        await invoke(identity, "run:create", request_id="create", run_id="replay", limit=1)
    assert caught.value.status_code == 409
    reserved = await invoke(identity, "reserve", request_id="reserve", run_id="replay")
    assert reserved["reservation"]["evidence_id"] == evidence_id
    assert await invoke(identity, "reserve", request_id="reserve", run_id="replay") == reserved
    attempt_id = reserved["reservation"]["id"]
    result = await invoke(
        identity, "execute", request_id="execute", run_id="replay", attempt_id=attempt_id
    )
    assert (
        await invoke(
            identity, "execute", request_id="execute", run_id="replay", attempt_id=attempt_id
        )
        == result
    )
    assert await count(models.CompletionRecoveryAttempt) == 1
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, evidence_id)
        assert dispatch.attempts == 1


async def test_concurrent_replay_does_not_double_reserve(identity):
    await proof(identity)
    await begin(identity)
    results = await asyncio.gather(
        *(invoke(identity, "reserve", request_id="same", run_id="synthetic-run") for _ in range(3))
    )
    assert results[0] == results[1] == results[2]
    assert await count(models.CompletionRecoveryAttempt) == 1


@pytest.mark.parametrize("capability", ["reserve", "execute"])
async def test_replayed_proof_receipt_revalidates_current_grants(identity, capability):
    await proof(identity)
    await begin(identity)
    reserved = await invoke(
        identity, "reserve", request_id="durable-reservation", run_id="synthetic-run"
    )
    attempt_id = reserved["reservation"]["id"]
    if capability == "execute":
        await invoke(
            identity,
            "execute",
            request_id="durable-execution",
            run_id="synthetic-run",
            attempt_id=attempt_id,
        )
    await call(
        service.change_identity,
        operator_user_id=identity["operator"],
        principal_id=identity["principal"],
        operation="rotate",
        credential=OTHER_SECRET,
        expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
        capabilities=sorted(service.CAPABILITIES),
        team_scopes=[{"organization_id": "other", "team_id": "other"}],
    )
    raw = (await mint(credential=OTHER_SECRET))["access_token"]
    payload = {"attempt_id": attempt_id} if capability == "execute" else {}
    with pytest.raises(HTTPException) as caught:
        await invoke(
            identity,
            capability,
            raw=raw,
            request_id="durable-execution" if capability == "execute" else "durable-reservation",
            run_id="synthetic-run",
            **payload,
        )
    assert caught.value.status_code == 403
    assert await count(models.CompletionRecoveryAttempt) == 1


async def test_expiry_and_rotation_invalidate_old_tokens(identity):
    await call(
        service.change_identity,
        operator_user_id=identity["operator"],
        principal_id=identity["principal"],
        operation="rotate",
        credential=OTHER_SECRET,
        expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
        capabilities=sorted(service.CAPABILITIES),
        team_scopes=identity["scopes"],
    )
    with pytest.raises(HTTPException):
        await invoke(identity, "monitor")
    with pytest.raises(HTTPException):
        await mint()
    new = await mint(credential=OTHER_SECRET)
    assert (await invoke(identity, "monitor", raw=new["access_token"]))["counts"] == {}
    identity["clock"]["now"] += dt.timedelta(seconds=301)
    with pytest.raises(HTTPException):
        await invoke(identity, "monitor", raw=new["access_token"])


async def test_expiry_mid_transaction_rolls_back(identity, monkeypatch):
    original = service._perform

    async def expire(*args):
        result = await original(*args)
        identity["clock"]["now"] += dt.timedelta(seconds=301)
        return result

    monkeypatch.setattr(service, "_perform", expire)
    with pytest.raises(HTTPException):
        await begin(identity)
    assert await count(models.CompletionRecoveryRun) == 0
    assert await count(models.CompletionRecoveryOperationAudit) == 1  # human resume only


async def test_revocation_waits_for_protected_commit(identity, monkeypatch):
    original = service._perform
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold(*args):
        result = await original(*args)
        entered.set()
        await release.wait()
        return result

    monkeypatch.setattr(service, "_perform", hold)
    protected = asyncio.create_task(begin(identity))
    await asyncio.wait_for(entered.wait(), 3)
    revoke = asyncio.create_task(
        call(
            service.change_identity,
            operator_user_id=identity["operator"],
            principal_id=identity["principal"],
            operation="revoke",
        )
    )
    await asyncio.sleep(0.1)
    assert not revoke.done()
    release.set()
    assert (await asyncio.wait_for(protected, 3))["state"] == "running"
    await asyncio.wait_for(revoke, 3)
    with pytest.raises(HTTPException):
        await invoke(identity, "status", run_id="synthetic-run")


async def test_revocation_committing_first_prevents_mutation(identity, monkeypatch):
    original = service._principal
    locked, release = asyncio.Event(), asyncio.Event()

    async def hold(db, principal_id):
        principal = await original(db, principal_id)
        if asyncio.current_task().get_name() == "revoker":
            locked.set()
            await release.wait()
        return principal

    monkeypatch.setattr(service, "_principal", hold)
    revoke = asyncio.create_task(
        call(
            service.change_identity,
            operator_user_id=identity["operator"],
            principal_id=identity["principal"],
            operation="revoke",
        ),
        name="revoker",
    )
    await asyncio.wait_for(locked.wait(), 3)
    protected = asyncio.create_task(begin(identity))
    await asyncio.sleep(0.1)
    assert not protected.done()
    release.set()
    await asyncio.wait_for(revoke, 3)
    with pytest.raises(HTTPException):
        await asyncio.wait_for(protected, 3)
    assert await count(models.CompletionRecoveryRun) == 0


async def test_cancellation_rolls_back_and_releases_barrier(identity, monkeypatch):
    entered = asyncio.Event()
    original = service._perform

    async def hold(*args):
        await original(*args)
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(service, "_perform", hold)
    task = asyncio.create_task(begin(identity))
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await count(models.CompletionRecoveryRun) == 0
    await asyncio.wait_for(
        call(
            service.change_identity,
            operator_user_id=identity["operator"],
            principal_id=identity["principal"],
            operation="revoke",
        ),
        3,
    )


@pytest.mark.parametrize("scope", ["foreign", "mixed", "empty", "archived", "suspended", "moved"])
async def test_scope_and_live_tenant_revalidation(identity, scope):
    scopes = identity["scopes"]
    if scope == "foreign":
        scopes = [{"organization_id": "other", "team_id": "other"}]
    elif scope == "mixed":
        scopes = [*scopes, {"organization_id": "other", "team_id": "other"}]
    elif scope == "empty":
        scopes = []
    else:
        async with SessionLocal() as db:
            if scope == "suspended":
                org = await db.get(models.Organization, scopes[0]["organization_id"])
                org.status = "suspended"
            else:
                team = await db.get(models.Team, scopes[0]["team_id"])
                if scope == "moved":
                    team.organization_id = None
                else:
                    team.status = "archived"
            await db.commit()
    await proof(identity, scopes=scopes)
    assert (await invoke(identity, "monitor"))["counts"] == {}
    await begin(identity)
    assert await invoke(identity, "reserve", run_id="synthetic-run") == {"reservation": None}
    assert await count(models.CompletionRecoveryAttempt) == 0


async def test_execute_revalidates_team_after_reservation(identity):
    await proof(identity)
    await begin(identity)
    reserved = await invoke(identity, "reserve", run_id="synthetic-run")
    async with SessionLocal() as db:
        team = await db.get(models.Team, identity["scopes"][0]["team_id"])
        team.status = "archived"
        await db.commit()
    with pytest.raises(HTTPException) as caught:
        await invoke(
            identity, "execute", run_id="synthetic-run", attempt_id=reserved["reservation"]["id"]
        )
    assert caught.value.status_code == 403
    async with SessionLocal() as db:
        attempt = await db.get(models.CompletionRecoveryAttempt, reserved["reservation"]["id"])
        assert attempt.outcome == "reserved"  # budget is never refunded


async def test_other_principal_cannot_use_run_or_attempt(identity):
    await proof(identity)
    await begin(identity)
    attempt = (await invoke(identity, "reserve", run_id="synthetic-run"))["reservation"]["id"]
    async with SessionLocal() as db:
        principal = models.RecoveryServicePrincipal(
            id="other-service",
            active=True,
            epoch=1,
            credential_digest=service.digest(OTHER_SECRET),
            credential_expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
            capabilities=sorted(service.CAPABILITIES),
            team_scopes=identity["scopes"],
            created_at=identity["clock"]["now"],
        )
        db.add(principal)
        await db.commit()
    raw = (await mint(principal="other-service", credential=OTHER_SECRET))["access_token"]
    for capability, payload in (
        ("run:create", {"limit": 2}),
        ("status", {}),
        ("finish", {}),
        ("reserve", {}),
        ("execute", {"attempt_id": attempt}),
    ):
        with pytest.raises(ops.RecoveryDeferred):
            await invoke(identity, capability, raw=raw, run_id="synthetic-run", **payload)


async def test_partial_execution_rollback_keeps_reservation_budget(identity, monkeypatch):
    from backend.services import organization_team_performance_trial_service as trials

    evidence_id = await proof(identity)
    await begin(identity)
    attempt = (await invoke(identity, "reserve", run_id="synthetic-run"))["reservation"]["id"]

    async def partial(db, dispatch, **kwargs):
        dispatch.attempts = 100
        dispatch.state = "processed"
        await db.flush()
        raise ops.RecoveryDeferred("Synthetic earlier-proof block")

    monkeypatch.setattr(trials, "_dispatch_completion", partial)
    result = await invoke(identity, "execute", run_id="synthetic-run", attempt_id=attempt)
    assert result == {"outcome": "deferred"}
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, evidence_id)
        assert dispatch.attempts == 0 and dispatch.state == "pending"
        state = await db.get(models.CompletionRecoveryProofState, evidence_id)
        assert state.initial_reserved is True and state.retries_reserved == 0
        rows = (
            await db.scalars(
                select(models.CompletionRecoveryOperationAudit).where(
                    models.CompletionRecoveryOperationAudit.attempt_id == attempt
                )
            )
        ).all()
        assert {row.event for row in rows} == {"reserved", "deferred"}
        assert all(row.service_audit_id for row in rows)


async def test_immutable_history_and_populated_downgrade_refusal(identity):
    for statement in (
        "UPDATE recovery_service_audit SET operation='forged'",
        "DELETE FROM recovery_service_audit",
        "UPDATE recovery_service_tokens SET purpose='forged'",
        "DELETE FROM recovery_service_tokens",
    ):
        async with SessionLocal() as db:
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text(statement))
            await db.rollback()
    result = await migration("downgrade", "20261130010000")
    assert result.returncode != 0
    assert "Cannot downgrade with recovery service identity or history" in result.stderr
    async with SessionLocal() as db:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        assert (
            await db.scalar(text("SELECT version_num FROM alembic_version"))
            == ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
        )


async def migration(action, target):
    return await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", action, target],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=30,
    )


async def test_empty_service_migration_roundtrip_preserves_core_evidence():
    now = dt.datetime.now(dt.UTC)
    async with SessionLocal() as db:
        evidence = models.GameCompletionEvidence(
            game_id=str(uuid.uuid4()), occurred_at=now, scopes=[], evidence={"unchanged": True}
        )
        db.add(evidence)
        await db.commit()
        before = await db.scalar(
            text("SELECT row_to_json(e) FROM game_completion_evidence e WHERE id=:id"),
            {"id": evidence.id},
        )
        evidence_id = evidence.id
    for action, target in (("downgrade", "20261130010000"), ("upgrade", "head")):
        result = await migration(action, target)
        assert result.returncode == 0, result.stderr
    async with SessionLocal() as db:
        after = await db.scalar(
            text("SELECT row_to_json(e) FROM game_completion_evidence e WHERE id=:id"),
            {"id": evidence_id},
        )
        assert after == before
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(text("DELETE FROM game_completion_evidence"))
        await db.rollback()


@pytest.mark.parametrize("operation", ["enroll", "rotate", "revoke"])
async def test_identity_lifecycle_requires_actual_human_operator(identity, operation):
    with pytest.raises(Exception) as caught:
        await call(
            service.change_identity,
            operator_user_id=identity["principal"],
            principal_id="missing",
            operation=operation,
            credential=SECRET,
            expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
            capabilities=["monitor"],
            team_scopes=identity["scopes"],
        )
    assert getattr(caught.value, "status_code", None) == 403


async def test_human_pause_remains_authoritative(identity):
    await call(
        ops.set_pause, paused=True, operator_user_id=identity["operator"], reason="Human hold"
    )
    with pytest.raises(ops.RecoveryDeferred, match="paused"):
        await begin(identity)
    for capability in ("pause", "trial:activate", "billing", "evidence:delete", "incident:ack"):
        with pytest.raises(HTTPException) as caught:
            await invoke(identity, capability)
        assert caught.value.status_code == 403


async def test_unknown_fields_and_notification_payloads_rejected(identity, school_client):
    response = school_client.post(
        API + "/incidents",
        headers={"Authorization": "Bearer " + identity["token"]},
        json={"request_id": "bad-report", "code": "worker_error", "url": "https://example.com"},
    )
    assert response.status_code == 422


async def test_invalid_credential_body_is_not_echoed_or_logged(identity, school_client, caplog):
    response = school_client.post(
        "/api/service-auth/token",
        json={
            "principal_id": identity["principal"],
            "credential": SECRET,
            "nonce": "invalid-body",
            "purpose": service.PURPOSE,
            "audience": service.AUDIENCE,
            "scopes": ["monitor"],
            "unexpected_credential_copy": SECRET,
        },
    )
    assert response.status_code == 422
    assert SECRET not in response.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("mode", ["mixed_actor", "wrong_token_principal", "wrong_operation_token"])
async def test_database_rejects_false_service_attribution(identity, mode):
    async with SessionLocal() as db:
        token = await db.scalar(select(models.RecoveryServiceToken))
        if mode == "mixed_actor":
            db.add(
                models.RecoveryServiceAudit(
                    id=str(uuid.uuid4()),
                    principal_id=identity["principal"],
                    token_id=token.id,
                    actor_kind="service",
                    actor_user_id=identity["operator"],
                    operation="heartbeat",
                    request_id="false-actor",
                    request_hash="a" * 64,
                    response={},
                    recorded_at=identity["clock"]["now"],
                )
            )
        elif mode == "wrong_token_principal":
            db.add(
                models.RecoveryServicePrincipal(
                    id="unrelated",
                    active=False,
                    epoch=1,
                    credential_digest="b" * 64,
                    credential_expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
                    capabilities=["monitor"],
                    team_scopes=identity["scopes"],
                    created_at=identity["clock"]["now"],
                )
            )
            await db.flush()
            db.add(
                models.RecoveryServiceAudit(
                    id=str(uuid.uuid4()),
                    principal_id="unrelated",
                    token_id=token.id,
                    actor_kind="service",
                    operation="heartbeat",
                    request_id="wrong-principal",
                    request_hash="c" * 64,
                    response={},
                    recorded_at=identity["clock"]["now"],
                )
            )
        else:
            other = await mint(scopes=["monitor"])
            other_token = await db.scalar(
                select(models.RecoveryServiceToken).where(
                    models.RecoveryServiceToken.digest == service.digest(other["access_token"])
                )
            )
            audit = await db.scalar(
                select(models.RecoveryServiceAudit).where(
                    models.RecoveryServiceAudit.token_id == token.id
                )
            )
            db.add(
                models.CompletionRecoveryOperationAudit(
                    service_principal_id=identity["principal"],
                    service_token_id=other_token.id,
                    service_audit_id=audit.id,
                    event="false",
                    reason="false",
                    recorded_at=identity["clock"]["now"],
                )
            )
        with pytest.raises(DBAPIError):
            await db.commit()
        await db.rollback()


async def test_expiry_after_trial_work_rolls_back_and_preserves_budget(identity, monkeypatch):
    from backend.services import organization_team_performance_trial_service as trials

    evidence_id = await proof(identity)
    await begin(identity)
    attempt_id = (await invoke(identity, "reserve", run_id="synthetic-run"))["reservation"]["id"]
    original = trials._dispatch_completion

    async def expire(*args, **kwargs):
        outcome = await original(*args, **kwargs)
        identity["clock"]["now"] += dt.timedelta(seconds=301)
        return outcome

    monkeypatch.setattr(trials, "_dispatch_completion", expire)
    with pytest.raises(ops.StaleRecoveryLease):
        await invoke(identity, "execute", run_id="synthetic-run", attempt_id=attempt_id)
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, evidence_id)
        attempt = await db.get(models.CompletionRecoveryAttempt, attempt_id)
        assert dispatch.attempts == 0 and dispatch.state == "pending"
        assert attempt.outcome == "reserved"
    assert await count(models.GameCompletionRecoveryAudit) == 0


async def test_old_application_column_contract_survives_additive_schema(identity):
    # The OR-1 audit INSERT/SELECT column contract is retained. This exercises
    # the old SQL contract, rather than claiming a full old-application rollout.
    async with SessionLocal() as db:
        await db.execute(
            text(
                "INSERT INTO completion_recovery_operation_audit "
                "(id, actor_user_id, event, reason, recorded_at) VALUES "
                "(:id, :actor, 'pause', 'Synthetic application rollback', clock_timestamp())"
            ),
            {"id": str(uuid.uuid4()), "actor": identity["operator"]},
        )
        await db.commit()
        row = (
            await db.execute(
                text(
                    "SELECT actor_user_id, event, reason FROM completion_recovery_operation_audit "
                    "WHERE reason='Synthetic application rollback'"
                )
            )
        ).one()
        assert row.actor_user_id == identity["operator"] and row.event == "pause"
        assert (
            await db.scalar(select(func.count()).select_from(models.RecoveryServicePrincipal)) == 1
        )
