"""OR-3 HTTP fault tests and migrated PostgreSQL integration, never live trials."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from backend.services.recovery_service_client import (
    API,
    SCOPES,
    Intent,
    Journal,
    RecoveryServiceClient,
    RecoveryWorker,
    UncertainResult,
    WorkerSettings,
    WorkerStopped,
    request_id,
)

SYNTHETIC_CREDENTIAL = "synthetic_or2_credential_0000000000000000000000000000"
ROTATED_CREDENTIAL = "synthetic_or2_rotation_11111111111111111111111111111"
TOKEN = "crs_" + "t" * 43


@pytest.fixture(scope="session")
async def _setup_db():
    # Rebuild under pytest so asyncpg uses NullPool across API/fixture loops.
    from backend.sql_app.database import Base, get_engine, reset_engine

    reset_engine()
    engine = get_engine()
    if os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1":
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    else:
        assert engine.dialect.name == "postgresql"
    yield engine
    await engine.dispose()


@pytest.fixture
def config(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    credential = directory / "credential"
    credential.write_text(SYNTHETIC_CREDENTIAL)
    credential.chmod(0o600)
    return WorkerSettings(
        WORKER_ENABLED=True,
        WORKER_API_URL="http://127.0.0.1",
        WORKER_PRINCIPAL_ID="synthetic-service",
        WORKER_CREDENTIAL_FILE=credential,
        WORKER_STATE_FILE=directory / "state.json",
    )


class FakeAPI:
    """Isolated HTTP contract; all real policy assertions use PostgreSQL below."""

    def __init__(self, now=None):
        self.now = now or dt.datetime.now(dt.UTC)
        self.requests = []
        self.run = None
        self.receipts = {}
        self.pending = 0
        self.complete = True
        self.drop = {}

    def handle(self, request):
        payload = json.loads(request.content)
        path = request.url.path
        self.requests.append((path, payload))
        if path == "/api/service-auth/token":
            return httpx.Response(
                200,
                json={
                    "access_token": TOKEN,
                    "token_type": "bearer",
                    "scopes": SCOPES,
                    "expires_at": (self.now + dt.timedelta(seconds=300)).isoformat(),
                },
            )
        assert request.headers["authorization"] == "Bearer " + TOKEN
        operation = path.rsplit("/", 1)[-1]
        key = payload["request_id"]
        if key in self.receipts:
            result = self.receipts[key]
        elif operation in {"heartbeat", "incidents"}:
            result = {"recorded": True, "code": payload["code"]}
        elif operation == "monitor":
            result = {"counts": {}, "scan_limit": 250, "complete": self.complete}
        elif operation == "runs":
            if self.run is None:
                self.run = {
                    "run_id": payload["run_id"],
                    "state": "running",
                    "selected": 0,
                    "limit": payload["limit"],
                    "outcomes": {},
                }
            result = dict(self.run, outcomes=dict(self.run["outcomes"]))
        elif operation == "reserve":
            if self.pending:
                self.pending -= 1
                self.run["selected"] += 1
                self.run["outcomes"]["reserved"] = self.run["outcomes"].get("reserved", 0) + 1
                result = {"reservation": {"id": uuid.uuid4().hex, "run_id": self.run["run_id"]}}
            else:
                result = {"reservation": None}
        elif operation == "execute":
            self.run["outcomes"]["reserved"] -= 1
            self.run["outcomes"]["processed"] = self.run["outcomes"].get("processed", 0) + 1
            result = {"outcome": "processed"}
        elif operation == "status":
            if self.run is None:
                return httpx.Response(409, json={"detail": "Recovery operation deferred"})
            result = dict(self.run, outcomes=dict(self.run["outcomes"]))
        elif operation == "finish":
            if self.run["outcomes"].get("reserved", 0):
                return httpx.Response(409, json={"detail": "Recovery operation deferred"})
            self.run["state"] = "finished"
            result = dict(self.run, outcomes=dict(self.run["outcomes"]))
        else:
            raise AssertionError(operation)
        self.receipts[key] = result
        if self.drop.get(operation, 0):
            self.drop[operation] -= 1
            raise httpx.ReadError("synthetic response loss " + SYNTHETIC_CREDENTIAL)
        return httpx.Response(200, json=result)


def isolated(config, fake):
    client = RecoveryServiceClient(
        config, transport=httpx.MockTransport(fake.handle), clock=lambda: fake.now
    )
    worker = RecoveryWorker(config, client, clock=lambda: fake.now)
    return worker, client


def test_default_off_standalone_import_without_database_configuration():
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DATABASE_URL", "APP_SECRET_KEY", "CRICKSY_RECOVERY_WORKER_ENABLED"}
    }
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    result = subprocess.run(  # noqa: S603 -- fixed interpreter/module, no shell or user command
        [sys.executable, "-m", "backend.scripts.run_team_performance_recovery_worker", "--once"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "worker_disabled" in result.stderr
    assert WorkerSettings(_env_file=None).WORKER_ENABLED is False


@pytest.mark.parametrize(
    "invalid",
    [
        {"WORKER_MAX_ITEMS": 51},
        {"WORKER_ITEM_SECONDS": 31},
        {"WORKER_RUN_SECONDS": 121},
        {"WORKER_POLL_SECONDS": 0},
        {"WORKER_POLL_SECONDS": 5, "WORKER_JITTER_SECONDS": 5},
        {"WORKER_ITEM_SECONDS": 20, "WORKER_RUN_SECONDS": 10},
        {"WORKER_API_URL": "http://api.example.test"},
        {"WORKER_API_URL": "https://secret@example.test"},
        {"WORKER_API_URL": "https://api.example.test?credential=secret"},
        {"WORKER_API_URL": "https://api.example.test:invalid"},
        {"WORKER_STATE_FILE": "relative"},
    ],
)
def test_settings_reject_unsafe_limits_and_origins(config, invalid):
    with pytest.raises(ValidationError):
        WorkerSettings(**{**config.model_dump(), **invalid})


def test_polling_jitter_bounds_and_nominal_defaults(config):
    worker, _ = isolated(config, FakeAPI())
    assert config.WORKER_POLL_SECONDS == 60
    assert config.WORKER_JITTER_SECONDS == 5
    assert all(55 <= worker.poll_delay() <= 65 for _ in range(100))


async def test_idle_polling_uses_api_and_closes_run(config):
    fake = FakeAPI()
    worker, client = isolated(config, fake)
    try:
        assert await worker.run_forever(once=True) == "finished"
        assert fake.run["state"] == "finished"
        assert not config.WORKER_STATE_FILE.exists()
        assert any(path.endswith("heartbeat") for path, _ in fake.requests)
    finally:
        await client.aclose()


@pytest.mark.parametrize("phase", ["runs", "reserve", "execute", "finish"])
async def test_lost_responses_replay_exact_intent_without_new_reservations(config, phase):
    fake = FakeAPI()
    fake.pending, fake.drop = 1, {phase: 1}
    worker, client = isolated(config, fake)
    try:
        assert await worker.run_forever(once=True) == "finished"
        assert fake.run["selected"] == 1
        assert fake.run["outcomes"]["processed"] == 1
        requests = [body for path, body in fake.requests if path.endswith("/" + phase)]
        assert requests[0] == requests[1]
    finally:
        await client.aclose()


async def test_uncertain_result_survives_worker_restart(config):
    fake = FakeAPI()
    fake.pending, fake.drop = 1, {"execute": 2}
    worker, client = isolated(config, fake)
    try:
        assert await worker.run_forever(once=True) == "uncertain"
    finally:
        await client.aclose()
    intent = json.loads(config.WORKER_STATE_FILE.read_text())
    assert intent["phase"] == "execute"
    assert SYNTHETIC_CREDENTIAL not in json.dumps(intent) and TOKEN not in json.dumps(intent)
    worker, client = isolated(config, fake)
    try:
        assert await worker.run_forever(once=True) == "finished"
        assert fake.run["selected"] == 1
        assert fake.run["outcomes"]["processed"] == 1
        status_ids = [
            body["request_id"] for path, body in fake.requests if path.endswith("/status")
        ]
        assert len(status_ids) == len(set(status_ids))
    finally:
        await client.aclose()


async def test_maximum_fifty_and_no_monitor_count_dependency(config):
    fake = FakeAPI()
    fake.pending = 60
    worker, client = isolated(config, fake)
    try:
        assert await worker.run_forever(once=True) == "finished"
        assert fake.run["selected"] == 50
        assert fake.pending == 10
    finally:
        await client.aclose()


async def test_incomplete_monitor_is_never_silent_or_reported_as_empty(config, caplog):
    fake = FakeAPI()
    fake.complete, fake.pending = False, 1
    worker, client = isolated(config, fake)
    caplog.set_level("INFO", logger="cricksy.recovery_worker")
    try:
        assert await worker.run_forever(once=True) == "finished"
        assert "monitor_scan_incomplete_backlog_unknown" in caplog.text
        assert any(
            path.endswith("/incidents") and body["code"] == "worker_error"
            for path, body in fake.requests
        )
        assert fake.run["outcomes"]["processed"] == 1
    finally:
        await client.aclose()


@pytest.mark.parametrize("status", [401, 403, 503, 302, 404, 422])
async def test_auth_disabled_and_protocol_failures_stop_without_retry(config, status, caplog):
    caplog.set_level("INFO")
    seen = []

    def fail(request):
        seen.append(request)
        return httpx.Response(
            status,
            headers={"location": "https://example.test/secret"},
            json={"detail": SYNTHETIC_CREDENTIAL, "private_report": "private-match-evidence"},
        )

    client = RecoveryServiceClient(config, transport=httpx.MockTransport(fail))
    worker = RecoveryWorker(config, client)
    try:
        with pytest.raises(WorkerStopped):
            await worker.run_forever(once=True)
        assert len(seen) == 1
        assert SYNTHETIC_CREDENTIAL not in caplog.text
        assert "private-match-evidence" not in caplog.text
    finally:
        await client.aclose()


@pytest.mark.parametrize("mode", ["world_readable", "symlink", "corrupt", "binding", "lock"])
def test_private_journal_and_credential_fail_closed(config, mode):
    fake = FakeAPI()
    worker, _ = isolated(config, fake)
    with worker.journal:
        if mode == "lock":
            with (
                pytest.raises(WorkerStopped),
                Journal(config.WORKER_STATE_FILE, worker.journal.binding),
            ):
                pass
            return
        if mode == "symlink":
            config.WORKER_STATE_FILE.symlink_to(config.WORKER_CREDENTIAL_FILE)
        elif mode == "world_readable":
            config.WORKER_STATE_FILE.write_text("{}")
            config.WORKER_STATE_FILE.chmod(0o644)
        elif mode == "corrupt":
            config.WORKER_STATE_FILE.write_text("not-json")
            config.WORKER_STATE_FILE.chmod(0o600)
        else:
            worker.journal.save(
                Intent(
                    binding="wrong",
                    run_id="run",
                    limit=1,
                    deadline=fake.now + dt.timedelta(seconds=120),
                )
            )
        with pytest.raises(WorkerStopped):
            worker.journal.load()
        assert config.WORKER_STATE_FILE.exists()


async def test_credential_permission_failure_never_sends_secret(config):
    fake = FakeAPI()
    config.WORKER_CREDENTIAL_FILE.chmod(0o644)
    worker, client = isolated(config, fake)
    try:
        with pytest.raises(WorkerStopped):
            await worker.run_forever(once=True)
        assert fake.requests == []
    finally:
        await client.aclose()


async def test_shutdown_after_reservation_preserves_consumed_intent(config):
    fake = FakeAPI()
    fake.pending = 1
    worker, client = isolated(config, fake)
    original = fake.handle

    def stop_after_reserve(request):
        response = original(request)
        if request.url.path.endswith("/reserve"):
            worker.stop.set()
        return response

    client.http = httpx.AsyncClient(
        base_url=config.WORKER_API_URL, transport=httpx.MockTransport(stop_after_reserve)
    )
    try:
        assert await worker.run_forever(once=True) == "stopped"
        state = json.loads(config.WORKER_STATE_FILE.read_text())
        assert state["phase"] == "execute"
        assert fake.run["selected"] == 1
        assert fake.run["outcomes"] == {"reserved": 1}
        assert not any(path.endswith("/execute") for path, _ in fake.requests)
    finally:
        await client.aclose()


async def test_expired_local_run_never_selects_work_and_recovers_fresh_status(config):
    fake = FakeAPI()
    worker, client = isolated(config, fake)
    try:
        with worker.journal:
            worker.journal.save(
                Intent(
                    binding=worker.journal.binding,
                    run_id="expired",
                    limit=1,
                    deadline=fake.now - dt.timedelta(seconds=1),
                )
            )
        assert await worker.run_forever(once=True) == "not_started"
        assert not any(
            path.endswith("/runs") or path.endswith("/reserve") for path, _ in fake.requests
        )
    finally:
        await client.aclose()


async def test_monotonic_item_budget_survives_wall_clock_rollback(config):
    fake = FakeAPI()
    fake.pending = 1
    elapsed = {"now": 0.0}
    original = fake.handle

    def reserve_slowly(request):
        response = original(request)
        if request.url.path.endswith("/reserve"):
            elapsed["now"] += 31
            fake.now -= dt.timedelta(seconds=60)
        return response

    client = RecoveryServiceClient(
        config, transport=httpx.MockTransport(reserve_slowly), clock=lambda: fake.now
    )
    worker = RecoveryWorker(
        config, client, clock=lambda: fake.now, monotonic=lambda: elapsed["now"]
    )
    try:
        assert await worker.run_forever(once=True) == "uncertain"
        assert fake.run["selected"] == 1
        assert not any(path.endswith("/execute") for path, _ in fake.requests)
        assert json.loads(config.WORKER_STATE_FILE.read_text())["phase"] == "finish"
    finally:
        await client.aclose()


async def test_run_budget_stops_new_reservations_even_with_frozen_wall_clock(config):
    fake = FakeAPI()
    fake.pending = 3
    elapsed = {"now": 0.0}
    original = fake.handle

    def execute_slowly(request):
        response = original(request)
        if request.url.path.endswith("/execute"):
            elapsed["now"] += 121
        return response

    client = RecoveryServiceClient(
        config, transport=httpx.MockTransport(execute_slowly), clock=lambda: fake.now
    )
    worker = RecoveryWorker(
        config, client, clock=lambda: fake.now, monotonic=lambda: elapsed["now"]
    )
    try:
        assert await worker.run_forever(once=True) == "finished"
        assert fake.run["selected"] == 1 and fake.pending == 2
    finally:
        await client.aclose()


async def test_intent_is_fsynced_before_every_recovery_write(config):
    fake = FakeAPI()
    fake.pending = 1
    original = fake.handle
    phases = {"runs": "begin", "reserve": "reserve", "execute": "execute", "finish": "finish"}

    def check_intent(request):
        operation = request.url.path.rsplit("/", 1)[-1]
        if operation in phases:
            state = Intent.model_validate_json(config.WORKER_STATE_FILE.read_text())
            body = json.loads(request.content)
            assert state.phase == phases[operation]
            assert body["request_id"] == request_id(
                state.run_id,
                state.phase,
                state.sequence if state.phase in {"reserve", "execute"} else 0,
            )
            assert config.WORKER_STATE_FILE.stat().st_mode & 0o077 == 0
        return original(request)

    client = RecoveryServiceClient(
        config, transport=httpx.MockTransport(check_intent), clock=lambda: fake.now
    )
    worker = RecoveryWorker(config, client, clock=lambda: fake.now)
    try:
        assert await worker.run_forever(once=True) == "finished"
    finally:
        await client.aclose()


async def test_journal_write_failure_prevents_any_recovery_write(config, monkeypatch):
    fake = FakeAPI()
    worker, client = isolated(config, fake)

    def fail(_intent):
        raise WorkerStopped("journal_write_failed")

    monkeypatch.setattr(worker.journal, "save", fail)
    try:
        with pytest.raises(WorkerStopped):
            await worker.run_forever(once=True)
        assert not any(
            path in {API + "/runs", API + "/reserve", API + "/execute"} for path, _ in fake.requests
        )
    finally:
        await client.aclose()


async def test_http_timeout_is_total_and_bounded(config):
    config = WorkerSettings(**{**config.model_dump(), "WORKER_ITEM_SECONDS": 0.03})
    fake = FakeAPI()

    async def timeout(request):
        if request.url.path != "/api/service-auth/token":
            await asyncio.sleep(0.2)
        return fake.handle(request)

    client = RecoveryServiceClient(
        config, transport=httpx.MockTransport(timeout), clock=lambda: fake.now
    )
    try:
        start = asyncio.get_running_loop().time()
        with pytest.raises(UncertainResult):
            await client.operation(
                "heartbeat", {"request_id": "bounded", "code": "alive"}, timeout=0.03
            )
        assert asyncio.get_running_loop().time() - start < 0.5
        assert not any(path.endswith("/heartbeat") for path, _ in fake.requests)
    finally:
        await client.aclose()


async def test_lost_token_issuance_uses_fresh_nonce_and_redacts_secrets(config, caplog):
    fake = FakeAPI()
    lost = {"yes": True}
    original = fake.handle

    def lose(request):
        result = original(request)
        if request.url.path == "/api/service-auth/token" and lost["yes"]:
            lost["yes"] = False
            raise httpx.ReadError(SYNTHETIC_CREDENTIAL + TOKEN)
        return result

    client = RecoveryServiceClient(
        config, transport=httpx.MockTransport(lose), clock=lambda: fake.now
    )
    worker = RecoveryWorker(config, client, clock=lambda: fake.now)
    caplog.set_level("INFO")
    try:
        assert await worker.run_forever(once=True) == "finished"
        nonces = [body["nonce"] for path, body in fake.requests if path.endswith("/token")]
        assert len(nonces) == 2 and nonces[0] != nonces[1]
        assert SYNTHETIC_CREDENTIAL not in caplog.text and TOKEN not in caplog.text
    finally:
        await client.aclose()


@pytest.fixture
async def pgcase(config, monkeypatch):
    if os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1":
        pytest.skip("OR-3 integration requires disposable migrated PostgreSQL")
    from sqlalchemy import text
    from backend.main import fastapi_app
    from backend.sql_app.database import SessionLocal
    from backend.tests import test_recovery_service_authorization as cases

    async def clean():
        async with SessionLocal() as db:
            await db.execute(
                text(
                    "TRUNCATE recovery_service_principals, completion_recovery_control, completion_recovery_runs CASCADE"
                )
            )
            await db.commit()

    await clean()
    identity = await cases.identity.__wrapped__(monkeypatch)
    transport = httpx.ASGITransport(app=fastapi_app)
    client = RecoveryServiceClient(
        config, transport=transport, clock=lambda: identity["clock"]["now"]
    )
    worker = RecoveryWorker(config, client, clock=lambda: identity["clock"]["now"])
    yield identity, worker, client, cases
    await client.aclose()
    await clean()


async def test_pg_normal_processing_and_service_attribution(pgcase):
    from sqlalchemy import select
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal

    identity, worker, _, cases = pgcase
    proof = await cases.proof(identity)
    assert await worker.run_forever(once=True) == "finished"
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, proof)
        assert dispatch.state == "processed" and dispatch.attempts == 1
        attempts = (await db.scalars(select(models.CompletionRecoveryAttempt))).all()
        assert len(attempts) == 1 and attempts[0].ordinal == 0
        audit = await db.scalar(
            select(models.RecoveryServiceAudit).where(
                models.RecoveryServiceAudit.operation == "execute"
            )
        )
        assert audit.actor_user_id is None and audit.principal_id == identity["principal"]
        assert audit.completion_audit_id is not None


@pytest.mark.parametrize("condition", ["paused", "exhausted", "review_required"])
async def test_pg_server_controls_pause_retry_budget_and_review(pgcase, condition):
    from backend.services import team_performance_recovery_operations as ops
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal

    identity, worker, _, cases = pgcase
    proof = await cases.proof(
        identity, state="review_required" if condition == "review_required" else "pending"
    )
    if condition == "paused":
        await cases.call(
            ops.set_pause,
            paused=True,
            operator_user_id=identity["operator"],
            reason="Synthetic worker pause",
        )
    elif condition == "exhausted":
        async with SessionLocal() as db:
            db.add(
                models.CompletionRecoveryProofState(
                    evidence_id=proof, initial_reserved=True, retries_reserved=5, paused=False
                )
            )
            await db.commit()
    assert await worker.run_forever(once=True) == (
        "deferred" if condition == "paused" else "finished"
    )
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, proof)
        assert dispatch.attempts == 0
        if condition == "review_required":
            assert dispatch.state == "review_required"


async def test_pg_oversized_growing_backlog_does_not_hide_later_team(pgcase, caplog):
    from sqlalchemy import select
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal
    from backend import security_service

    identity, worker, _, cases = pgcase
    caplog.set_level("INFO", logger="cricksy.recovery_worker")
    async with SessionLocal() as db:
        blocked_team = models.Team(
            name="Synthetic blocked independent Team",
            organization_id=identity["scopes"][0]["organization_id"],
            status="active",
        )
        db.add(blocked_team)
        await db.flush()
        blocked_scope = {
            "organization_id": blocked_team.organization_id,
            "team_id": blocked_team.id,
        }
        for index in range(300):
            evidence = models.GameCompletionEvidence(
                game_id=uuid.uuid4().hex,
                occurred_at=identity["clock"]["now"] - dt.timedelta(hours=2, seconds=300 - index),
                scopes=[blocked_scope],
                evidence={"synthetic": True},
            )
            db.add(evidence)
            await db.flush()
            db.add(
                models.GameCompletionDispatch(evidence_id=evidence.id, state="pending", attempts=0)
            )
            db.add(
                models.CompletionRecoveryProofState(
                    evidence_id=evidence.id, initial_reserved=False, retries_reserved=0, paused=True
                )
            )
        await db.commit()
    await cases.call(
        security_service.change_identity,
        operator_user_id=identity["operator"],
        principal_id=identity["principal"],
        operation="rotate",
        credential=SYNTHETIC_CREDENTIAL,
        expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
        capabilities=SCOPES,
        team_scopes=identity["scopes"] + [blocked_scope],
    )
    late = await cases.proof(identity)
    assert await worker.run_forever(once=True) == "finished"
    async with SessionLocal() as db:
        assert (await db.get(models.GameCompletionDispatch, late)).state == "pending"
    # First bounded reservation scanned 250 paused predecessors and advanced
    # the durable cursor. New arrivals must not keep the late Team invisible.
    later = await cases.proof(identity)
    async with SessionLocal() as db:
        for index in range(275):
            evidence = models.GameCompletionEvidence(
                game_id=uuid.uuid4().hex,
                occurred_at=identity["clock"]["now"]
                - dt.timedelta(minutes=20, seconds=275 - index),
                scopes=[blocked_scope],
                evidence={"synthetic": True},
            )
            db.add(evidence)
            await db.flush()
            db.add(
                models.GameCompletionDispatch(evidence_id=evidence.id, state="pending", attempts=0)
            )
            db.add(
                models.CompletionRecoveryProofState(
                    evidence_id=evidence.id, initial_reserved=False, retries_reserved=0, paused=True
                )
            )
        await db.commit()
    assert await worker.run_forever(once=True) == "finished"
    async with SessionLocal() as db:
        assert (await db.get(models.GameCompletionDispatch, late)).state == "processed"
        assert (await db.get(models.GameCompletionDispatch, later)).state == "processed"
        reports = (
            await db.scalars(
                select(models.RecoveryServiceAudit).where(
                    models.RecoveryServiceAudit.operation == "incident:report"
                )
            )
        ).all()
        assert len(reports) == 2
        assert all(row.response["code"] == "worker_error" for row in reports)
    assert "monitor_scan_incomplete_backlog_unknown" in caplog.text


class FaultTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner, *, drop=None, before=None, after=None):
        self.inner, self.drop, self.before, self.after = inner, drop or {}, before, after
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append((request.url.path, json.loads(request.content)))
        if self.before:
            await self.before(request)
        response = await self.inner.handle_async_request(request)
        await response.aread()
        if self.after:
            await self.after(request, response)
        operation = request.url.path.rsplit("/", 1)[-1]
        if self.drop.get(operation, 0):
            self.drop[operation] -= 1
            await response.aclose()
            raise httpx.ReadError("Synthetic committed response loss")
        return response

    async def aclose(self):
        await self.inner.aclose()


@pytest.mark.parametrize("operation", ["runs", "reserve", "execute", "finish"])
async def test_pg_committed_response_loss_and_restart(pgcase, operation):
    from sqlalchemy import func, select
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal
    from backend.main import fastapi_app

    identity, original_worker, _, cases = pgcase
    proof = await cases.proof(identity)
    transport = FaultTransport(httpx.ASGITransport(app=fastapi_app), drop={operation: 2})
    config = original_worker.config
    client = RecoveryServiceClient(
        config, transport=transport, clock=lambda: identity["clock"]["now"]
    )
    worker = RecoveryWorker(config, client, clock=lambda: identity["clock"]["now"])
    try:
        assert await worker.run_forever(once=True) == "uncertain"
    finally:
        await client.aclose()
    saved = json.loads(config.WORKER_STATE_FILE.read_text())
    client = RecoveryServiceClient(
        config,
        transport=httpx.ASGITransport(app=fastapi_app),
        clock=lambda: identity["clock"]["now"],
    )
    restarted = RecoveryWorker(config, client, clock=lambda: identity["clock"]["now"])
    try:
        assert await restarted.run_forever(once=True) in {"finished", "reconciled"}
    finally:
        await client.aclose()
    async with SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(models.CompletionRecoveryRun)) == 1
        assert (
            await db.scalar(select(func.count()).select_from(models.CompletionRecoveryAttempt)) == 1
        )
        assert (await db.get(models.GameCompletionDispatch, proof)).attempts == 1
        assert (await db.get(models.CompletionRecoveryRun, saved["run_id"])).state == "finished"
    requests = [payload for path, payload in transport.requests if path.endswith("/" + operation)]
    assert requests[0] == requests[1]


async def test_pg_concurrent_workers_share_server_lease(pgcase, tmp_path):
    from backend.main import fastapi_app
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal

    identity, original_worker, _, cases = pgcase
    proof = await cases.proof(identity)
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(request, response):
        if request.url.path.endswith("/runs") and response.status_code == 200:
            started.set()
            await release.wait()

    transport = FaultTransport(httpx.ASGITransport(app=fastapi_app), after=hold)
    config = original_worker.config
    first_client = RecoveryServiceClient(
        config, transport=transport, clock=lambda: identity["clock"]["now"]
    )
    first_worker = RecoveryWorker(config, first_client, clock=lambda: identity["clock"]["now"])
    second_config = WorkerSettings(
        **{
            **config.model_dump(),
            "WORKER_STATE_FILE": config.WORKER_STATE_FILE.parent / "second.json",
        }
    )
    second_client = RecoveryServiceClient(
        second_config,
        transport=httpx.ASGITransport(app=fastapi_app),
        clock=lambda: identity["clock"]["now"],
    )
    second_worker = RecoveryWorker(
        second_config, second_client, clock=lambda: identity["clock"]["now"]
    )
    first = asyncio.create_task(first_worker.run_forever(once=True))
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert await second_worker.run_forever(once=True) == "deferred"
        release.set()
        assert await first == "finished"
    finally:
        release.set()
        await first_client.aclose()
        await second_client.aclose()
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, proof)
        assert dispatch.state == "processed" and dispatch.attempts == 1


@pytest.mark.parametrize("failure", ["revoked", "disabled"])
async def test_pg_access_change_after_reserve_stops_and_retains_budget(
    pgcase, monkeypatch, failure
):
    from backend.main import fastapi_app
    from backend.config import settings
    from backend import security_service
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal

    identity, original_worker, _, cases = pgcase
    proof = await cases.proof(identity)

    async def deny(request):
        if request.url.path.endswith("/execute"):
            if failure == "revoked":
                await cases.call(
                    security_service.change_identity,
                    operator_user_id=identity["operator"],
                    principal_id=identity["principal"],
                    operation="revoke",
                )
            else:
                monkeypatch.setattr(settings, "RECOVERY_SERVICE_MUTATIONS_ENABLED", False)

    client = RecoveryServiceClient(
        original_worker.config,
        transport=FaultTransport(httpx.ASGITransport(app=fastapi_app), before=deny),
        clock=lambda: identity["clock"]["now"],
    )
    worker = RecoveryWorker(original_worker.config, client, clock=lambda: identity["clock"]["now"])
    try:
        with pytest.raises(WorkerStopped):
            await worker.run_forever(once=True)
    finally:
        await client.aclose()
    saved = json.loads(worker.config.WORKER_STATE_FILE.read_text())
    assert saved["phase"] == "execute"
    async with SessionLocal() as db:
        assert (await db.get(models.CompletionRecoveryProofState, proof)).initial_reserved is True
        assert (
            await db.get(models.CompletionRecoveryAttempt, saved["attempt_id"])
        ).outcome == "reserved"
        assert (await db.get(models.GameCompletionDispatch, proof)).attempts == 0


async def test_pg_expiry_renewal_and_credential_file_rotation(pgcase):
    from sqlalchemy import func, select
    from backend import security_service
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal

    identity, worker, _, cases = pgcase
    assert await worker.run_forever(once=True) == "finished"
    identity["clock"]["now"] += dt.timedelta(seconds=301)
    assert await worker.run_forever(once=True) == "finished"
    await cases.call(
        security_service.change_identity,
        operator_user_id=identity["operator"],
        principal_id=identity["principal"],
        operation="rotate",
        credential=ROTATED_CREDENTIAL,
        expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
        capabilities=SCOPES,
        team_scopes=identity["scopes"],
    )
    path = worker.config.WORKER_CREDENTIAL_FILE
    temporary = path.with_suffix(".replacement")
    temporary.write_text(ROTATED_CREDENTIAL)
    temporary.chmod(0o600)
    temporary.replace(path)
    proof = await cases.proof(identity)
    assert await worker.run_forever(once=True) == "finished"
    async with SessionLocal() as db:
        assert (
            await db.scalar(select(func.count()).select_from(models.RecoveryServiceToken)) >= 4
        )  # fixture token plus worker renewals
        assert (await db.get(models.GameCompletionDispatch, proof)).state == "processed"


async def test_pg_crash_after_committed_reservation_never_refunds(pgcase):
    from backend.main import fastapi_app
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal

    identity, original_worker, _, cases = pgcase
    proof = await cases.proof(identity)

    class SimulatedCrash(BaseException):
        pass

    async def crash(request, response):
        if request.url.path.endswith("/reserve") and response.status_code == 200:
            raise SimulatedCrash

    client = RecoveryServiceClient(
        original_worker.config,
        transport=FaultTransport(httpx.ASGITransport(app=fastapi_app), after=crash),
        clock=lambda: identity["clock"]["now"],
    )
    worker = RecoveryWorker(original_worker.config, client, clock=lambda: identity["clock"]["now"])
    try:
        with pytest.raises(SimulatedCrash):
            await worker.run_forever(once=True)
    finally:
        await client.aclose()
    assert json.loads(worker.config.WORKER_STATE_FILE.read_text())["phase"] == "reserve"
    identity["clock"]["now"] += dt.timedelta(seconds=121)
    assert await original_worker.run_forever(once=True) == "finished"
    async with SessionLocal() as db:
        state = await db.get(models.CompletionRecoveryProofState, proof)
        assert state.initial_reserved is True and state.retries_reserved == 0
        assert (await db.get(models.GameCompletionDispatch, proof)).attempts == 0


@pytest.mark.parametrize("terminate", [False, True])
async def test_pg_cli_over_real_http_without_database_credentials(pgcase, monkeypatch, terminate):
    import socket
    import threading
    import uvicorn
    from backend.main import fastapi_app
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal
    from backend.services import organization_team_performance_trial_service as trials

    identity, worker, _, cases = pgcase
    proof = await cases.proof(identity)
    entered, release = threading.Event(), threading.Event()
    original_dispatch = trials._dispatch_completion

    async def hold_dispatch(*args, **kwargs):
        entered.set()
        await asyncio.to_thread(release.wait, 10)
        return await original_dispatch(*args, **kwargs)

    if terminate:
        monkeypatch.setattr(trials, "_dispatch_completion", hold_dispatch)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    server = uvicorn.Server(
        uvicorn.Config(fastapi_app, lifespan="off", access_log=False, log_level="critical")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(0.01)
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"DATABASE_URL", "APP_SECRET_KEY", "CRICKSY_IN_MEMORY_DB"}
        }
        env.update(
            {
                "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
                "CRICKSY_RECOVERY_WORKER_ENABLED": "true",
                "CRICKSY_RECOVERY_WORKER_API_URL": f"http://127.0.0.1:{sock.getsockname()[1]}",
                "CRICKSY_RECOVERY_WORKER_PRINCIPAL_ID": identity["principal"],
                "CRICKSY_RECOVERY_WORKER_CREDENTIAL_FILE": str(
                    worker.config.WORKER_CREDENTIAL_FILE
                ),
                "CRICKSY_RECOVERY_WORKER_STATE_FILE": str(worker.config.WORKER_STATE_FILE),
            }
        )
        command = [
            sys.executable,
            "-m",
            "backend.scripts.run_team_performance_recovery_worker",
        ]
        if terminate:
            process = subprocess.Popen(  # noqa: S603 -- fixed module, synthetic loopback environment
                command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            try:
                assert await asyncio.to_thread(entered.wait, 10)
                process.terminate()  # SIGTERM: complete in-flight request, select no further item.
                await asyncio.sleep(0.05)
                release.set()
                stdout, stderr = await asyncio.to_thread(process.communicate, timeout=10)
                assert process.returncode == 0, stderr
                saved = json.loads(worker.config.WORKER_STATE_FILE.read_text())
                assert saved["sequence"] == 1 and saved["phase"] == "reserve"
            finally:
                release.set()
                if process.poll() is None:
                    process.kill()
                    await asyncio.to_thread(process.wait)
        else:
            result = await asyncio.to_thread(
                subprocess.run,
                [*command, "--once"],
                env=env,
                capture_output=True,
                text=True,
                timeout=35,
            )
            assert result.returncode == 0, result.stderr
            stdout, stderr = result.stdout, result.stderr
        assert SYNTHETIC_CREDENTIAL not in stdout + stderr
        assert proof not in stdout + stderr
        async with SessionLocal() as db:
            assert (await db.get(models.GameCompletionDispatch, proof)).state == "processed"
    finally:
        release.set()
        server.should_exit = True
        await asyncio.to_thread(thread.join, 5)
        sock.close()


@pytest.mark.parametrize("kind", ["school", "club"])
async def test_pg_worker_preserves_real_trial_chronology_and_independent_team_progress(
    pgcase, school_client, monkeypatch, kind
):
    from sqlalchemy import select
    from backend import security_service
    from backend.services import organization_team_performance_trial_service as trials
    from backend.services import team_performance_recovery_operations as ops
    from backend.sql_app import models
    from backend.sql_app.database import SessionLocal
    from backend.tests import test_organization_team_performance_completion_recovery as completion
    from backend.tests.test_organization_team_performance_trial import _make_game

    identity, worker, _, cases = pgcase
    builder = completion.case.__wrapped__(school_client, monkeypatch)
    owner, operator, _, org, team, base, clock = await asyncio.to_thread(builder, kind)
    drained = school_client.post(
        "/api/admin/team-performance/completion-recovery/reconcile",
        headers=operator.headers,
        json={"reason": "Drain synthetic pre-activation prerequisite dispatches", "limit": 100},
    )
    assert drained.status_code == 200, drained.text
    assert drained.json()["failed"] == 0
    original = trials.record_completion_events

    def fail(*_args, **_kwargs):
        raise RuntimeError("Synthetic projection outage before worker recovery")

    monkeypatch.setattr(trials, "record_completion_events", fail)

    async def complete_with_active_sides(day):
        clock["now"] = dt.datetime(2026, 11, 28, 17, tzinfo=dt.UTC) + dt.timedelta(days=day - 1)
        _, game = await _make_game(
            school_client, org["id"], owner.id, clock["now"].date(), team, complete=False
        )
        # The historical analytics helper deliberately archives its opponent.
        # OR-2 correctly requires EVERY frozen Team to be active. Establish
        # legitimate active sides before first completion; never rewrite proof.
        async with SessionLocal() as db:
            saved = await db.get(models.Game, game.id)
            for side in (saved.team_a, saved.team_b):
                source = side["school_source"]
                active_team = await db.get(models.Team, source["team_id"])
                active_team.status = "active"
            await db.commit()
        response = school_client.post(
            f"/games/{game.id}/results",
            headers=owner.headers,
            json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
        )
        return game, response

    older, first = await complete_with_active_sides(1)
    later, second = await complete_with_active_sides(2)
    assert first.status_code == second.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", original)
    async with SessionLocal() as db:
        older_proof = await db.scalar(
            select(models.GameCompletionEvidence).where(
                models.GameCompletionEvidence.game_id == older.id
            )
        )
        later_proof = await db.scalar(
            select(models.GameCompletionEvidence).where(
                models.GameCompletionEvidence.game_id == later.id
            )
        )
        old_id, later_id = older_proof.id, later_proof.id
        scopes = {
            tuple(sorted(scope.items()))
            for scope in identity["scopes"] + older_proof.scopes + later_proof.scopes
        }
    await cases.call(
        security_service.change_identity,
        operator_user_id=identity["operator"],
        principal_id=identity["principal"],
        operation="rotate",
        credential=SYNTHETIC_CREDENTIAL,
        expires_at=identity["clock"]["now"] + dt.timedelta(days=1),
        capabilities=SCOPES,
        team_scopes=[dict(scope) for scope in scopes],
    )
    await cases.call(
        ops.set_pause,
        paused=True,
        operator_user_id=operator.id,
        evidence_id=old_id,
        reason="Synthetic predecessor hold",
    )
    independent = await cases.proof(identity)
    assert await worker.run_forever(once=True) == "finished"
    async with SessionLocal() as db:
        assert (await db.get(models.GameCompletionDispatch, independent)).state == "processed"
        assert (await db.get(models.GameCompletionDispatch, old_id)).attempts == 1
        assert (await db.get(models.GameCompletionDispatch, later_id)).attempts == 1
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0
    await cases.call(
        ops.set_pause,
        paused=False,
        operator_user_id=operator.id,
        evidence_id=old_id,
        reason="Release synthetic predecessor hold",
    )
    async with SessionLocal() as db:
        principal = await db.get(models.RecoveryServicePrincipal, identity["principal"])
        old_proof = await db.get(models.GameCompletionEvidence, old_id)
        assert await security_service.proof_allowed(
            db, old_proof, security_service._grants(principal.team_scopes)
        )
        assert await ops._history_ready(db, old_proof)
    assert await worker.run_forever(once=True) == "finished"
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 2
    async with SessionLocal() as db:
        for proof_id in (old_id, later_id):
            assert (await db.get(models.GameCompletionDispatch, proof_id)).state == "processed"
