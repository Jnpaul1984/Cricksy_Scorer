"""OR-1 durability/concurrency on disposable, Alembic-migrated PostgreSQL only."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import subprocess
import sys
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from backend.config import Settings
from backend.services import organization_team_performance_trial_service as trials
from backend.services import team_performance_recovery_operations as ops
from backend.sql_app import models
from backend.sql_app.database import SessionLocal, get_engine, reset_engine
from backend.tests import test_organization_team_performance_completion_recovery as completion_cases
from backend.tests.test_organization_team_performance_completion_recovery import complete
from backend.tests.test_organization_team_performance_trial import _make_game

pytestmark = pytest.mark.skipif(
    os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1",
    reason="OR-1 requires disposable migrated PostgreSQL",
)


@pytest.fixture
def case(school_client, monkeypatch):
    return completion_cases.case.__wrapped__(school_client, monkeypatch)


async def call(function, *args, **kwargs):
    async with SessionLocal() as db:
        return await function(db, *args, **kwargs)


@pytest.fixture(scope="session")
async def _setup_db():
    # Collection can import the app before PYTEST_CURRENT_TEST exists. Rebuild
    # the lazy engine under pytest so asyncpg uses NullPool across fixture loops.
    reset_engine()
    engine = get_engine()
    assert engine.dialect.name == "postgresql"
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_operations(reset_db):
    async def clean():
        async with SessionLocal() as db:
            await db.execute(
                text(
                    "TRUNCATE completion_recovery_operation_audit, completion_recovery_attempts, "
                    "completion_recovery_proof_state, completion_recovery_runs, "
                    "completion_recovery_control CASCADE"
                )
            )
            await db.commit()

    await clean()
    yield
    await clean()


@pytest.fixture
async def harness(monkeypatch):
    clock = {"now": dt.datetime(2030, 1, 1, 12, tzinfo=dt.UTC)}

    async def now(_db):
        return clock["now"]

    monkeypatch.setattr(ops, "_clock", now)
    monkeypatch.setattr(trials, "_now", lambda: clock["now"])
    async with SessionLocal() as db:
        operator = models.User(
            email="or1-operator@example.com",
            hashed_password="synthetic",
            is_active=True,
            is_superuser=True,
        )
        db.add(operator)
        await db.commit()
        operator_id = operator.id
    await call(
        ops.set_pause, paused=False, operator_user_id=operator_id, reason="Synthetic test only"
    )
    return clock, operator_id


async def seed(clock, *, age=3600, state="pending", scopes=None):
    async with SessionLocal() as db:
        proof = models.GameCompletionEvidence(
            game_id=str(uuid.uuid4()),
            occurred_at=clock["now"] - dt.timedelta(seconds=age),
            scopes=scopes or [],
            evidence={"synthetic": True},
        )
        db.add(proof)
        await db.flush()
        dispatch = models.GameCompletionDispatch(
            evidence_id=proof.id,
            state=state,
            attempts=0 if state == "pending" else 1,
            last_attempt_at=None if state == "pending" else clock["now"] - dt.timedelta(hours=1),
        )
        db.add(dispatch)
        await db.commit()
        return proof.id


async def begin(name=None, **kwargs):
    name = name or str(uuid.uuid4())
    return await call(ops.begin_run, run_id=name, owner="synthetic-internal-caller", **kwargs)


async def reserve(run):
    return await call(ops.reserve_next, run_id=run["run_id"], owner="synthetic-internal-caller")


async def finish(run):
    return await call(ops.finish_run, run_id=run["run_id"], owner="synthetic-internal-caller")


def fail_projection(*args, **kwargs):
    raise RuntimeError("Synthetic retryable projection failure")


async def proof_state(proof_id):
    async with SessionLocal() as db:
        return await db.get(models.CompletionRecoveryProofState, proof_id)


async def test_initial_pending_then_exactly_five_durable_retries(harness, monkeypatch):
    clock, _ = harness
    proof_id = await seed(clock)
    monkeypatch.setattr(trials, "record_completion_events", fail_projection)
    run = await begin()
    initial = await reserve(run)
    assert initial.evidence_id == proof_id
    assert await call(ops.execute_reserved, initial) == "failed"
    assert (await proof_state(proof_id)).retries_reserved == 0
    assert (await proof_state(proof_id)).initial_reserved is True
    await finish(run)
    for ordinal, delay in enumerate((60, 120, 300, 900, 1800), 1):
        clock["now"] += dt.timedelta(seconds=delay - 1)
        early = await begin()
        assert await reserve(early) is None
        await finish(early)
        clock["now"] += dt.timedelta(seconds=1)
        retry = await begin()
        reservation = await reserve(retry)
        assert reservation is not None
        assert (await proof_state(proof_id)).retries_reserved == ordinal
        assert await call(ops.execute_reserved, reservation) == "failed"
        # Lost response: repeated execution returns the result without another dispatch.
        assert await call(ops.execute_reserved, reservation) == "failed"
        await finish(retry)
    clock["now"] += dt.timedelta(days=1)
    exhausted = await begin()
    assert await reserve(exhausted) is None
    await finish(exhausted)
    async with SessionLocal() as db:
        attempts = (
            await db.scalars(
                select(models.CompletionRecoveryAttempt).order_by(
                    models.CompletionRecoveryAttempt.ordinal
                )
            )
        ).all()
        assert [item.ordinal for item in attempts] == [0, 1, 2, 3, 4, 5]
        dispatch = await db.get(models.GameCompletionDispatch, proof_id)
        assert dispatch.attempts == 6 and dispatch.state == "failed"


async def test_existing_immediate_failure_starts_at_retry_one(harness):
    clock, _ = harness
    proof_id = await seed(clock, state="failed")
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, proof_id)
        dispatch.last_attempt_at = clock["now"]
        await db.commit()
    run = await begin()
    assert await reserve(run) is None
    await finish(run)
    clock["now"] += dt.timedelta(seconds=60)
    retry = await begin()
    reservation = await reserve(retry)
    assert reservation is not None
    state = await proof_state(proof_id)
    assert state.initial_reserved is False and state.retries_reserved == 1
    assert await call(ops.execute_reserved, reservation) == "processed"
    await finish(retry)


async def test_pending_grace_and_crash_before_reservation(harness):
    clock, _ = harness
    proof_id = await seed(clock, age=119)
    run = await begin()
    assert await reserve(run) is None
    await finish(run)
    state = await proof_state(proof_id)
    assert not state.initial_reserved and state.retries_reserved == 0
    clock["now"] += dt.timedelta(seconds=1)
    run = await begin()
    reservation = await reserve(run)
    assert reservation is not None
    assert await call(ops.execute_reserved, reservation) == "processed"
    await finish(run)


async def test_crash_after_reservation_survives_interpreter_restart(harness):
    clock, _ = harness
    proof_id = await seed(clock)
    run = await begin("crashed-initial")
    stale = await reserve(run)
    # Read in a genuinely new interpreter, without the test clock or process state.
    script = """import asyncio,json
from backend.sql_app.database import SessionLocal
from backend.services.team_performance_recovery_operations import get_run
async def main():
 async with SessionLocal() as db:
  print(json.dumps(await get_run(db,run_id='crashed-initial',owner='synthetic-internal-caller')))
asyncio.run(main())
"""
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env=os.environ.copy(),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1])["outcomes"] == {"reserved": 1}
    clock["now"] += dt.timedelta(seconds=121)
    resumed = await begin("after-restart")
    with pytest.raises(ops.StaleRecoveryLease):
        await call(ops.execute_reserved, stale)
    reservation = await reserve(resumed)
    assert reservation.evidence_id == proof_id
    state = await proof_state(proof_id)
    assert state.initial_reserved and state.retries_reserved == 1
    assert await call(ops.execute_reserved, reservation) == "processed"
    await finish(resumed)
    old = await call(ops.get_run, run_id=run["run_id"], owner="synthetic-internal-caller")
    assert old["state"] == "interrupted" and old["outcomes"] == {"interrupted": 1}


async def test_idempotency_partial_results_and_selection_limit(harness):
    clock, _ = harness
    await seed(clock)
    await seed(clock)
    run = await begin("bounded-batch", limit=1)
    reservation = await reserve(run)
    assert await call(ops.execute_reserved, reservation) == "processed"
    assert await reserve(run) is None
    assert await begin("bounded-batch", limit=1) == {
        **run,
        "selected": 1,
        "outcomes": {"processed": 1},
    }
    with pytest.raises(ops.RecoveryDeferred):
        await begin("bounded-batch", limit=2)
    finished = await finish(run)
    assert await begin("bounded-batch", limit=1) == finished
    next_run = await begin()
    assert await reserve(next_run) is not None
    # Current reservation was never executed; earlier completed item stays durable.
    clock["now"] += dt.timedelta(seconds=121)
    timed_out = await finish(next_run)
    assert timed_out["state"] == "timed_out"
    async with SessionLocal() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(models.GameCompletionDispatch)
                .where(models.GameCompletionDispatch.state == "processed")
            )
            == 1
        )


async def test_concurrent_run_and_reservation_are_not_duplicated(harness):
    clock, _ = harness
    await seed(clock)
    starts = await asyncio.gather(begin("one"), begin("two"), return_exceptions=True)
    runs = [item for item in starts if isinstance(item, dict)]
    assert len(runs) == 1
    assert sum(isinstance(item, ops.RecoveryBusy) for item in starts) == 1
    a, b = await asyncio.gather(reserve(runs[0]), reserve(runs[0]))
    assert sum(item is not None for item in (a, b)) == 1
    reservation = a or b
    assert await asyncio.gather(
        call(ops.execute_reserved, reservation), call(ops.execute_reserved, reservation)
    ) == ["processed", "processed"]
    assert (await finish(runs[0]))["selected"] == 1


async def test_global_and_proof_pause_are_authorized_and_audited(harness):
    clock, operator = harness
    proof_id = await seed(clock)
    await call(
        ops.set_pause,
        paused=True,
        evidence_id=proof_id,
        operator_user_id=operator,
        reason="Hold evidence",
    )
    run = await begin()
    assert await reserve(run) is None
    await finish(run)
    await call(
        ops.set_pause,
        paused=False,
        evidence_id=proof_id,
        operator_user_id=operator,
        reason="Verified hold released",
    )
    run = await begin()
    reservation = await reserve(run)
    await call(ops.set_pause, paused=True, operator_user_id=operator, reason="Global incident")
    assert await call(ops.execute_reserved, reservation) == "deferred"
    await finish(run)
    with pytest.raises(ops.RecoveryDeferred):
        await begin()
    async with SessionLocal() as db:
        actor = await db.get(models.User, operator)
        actor.is_superuser = False
        await db.commit()
    with pytest.raises(trials.TeamPerformanceAccessError):
        await call(ops.set_pause, paused=False, operator_user_id=operator, reason="No authority")
    async with SessionLocal() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(models.CompletionRecoveryOperationAudit)
                .where(models.CompletionRecoveryOperationAudit.event == "pause")
            )
            == 2
        )


async def test_review_is_never_automatically_selected(harness):
    clock, _ = harness
    await seed(clock, state="review_required")
    run = await begin()
    assert await reserve(run) is None
    assert (await finish(run))["selected"] == 0


async def test_deadline_rolls_back_current_item_preserves_prior_commit(harness, monkeypatch):
    clock, _ = harness
    await seed(clock, age=4000)
    second = await seed(clock)
    run = await begin()
    first = await reserve(run)
    assert await call(ops.execute_reserved, first) == "processed"
    reservation = await reserve(run)
    assert reservation.evidence_id == second
    monkeypatch.setattr(ops.settings, "RECOVERY_ITEM_SECONDS", 1)
    original = trials._dispatch_completion

    async def slow(db, dispatch, **kwargs):
        outcome = await original(db, dispatch, **kwargs)
        await asyncio.sleep(2)
        return outcome

    monkeypatch.setattr(trials, "_dispatch_completion", slow)
    assert await call(ops.execute_reserved, reservation) == "deadline"
    result = await finish(run)
    assert result["outcomes"] == {"processed": 1, "deadline": 1}
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, second)
        assert dispatch.state == "pending" and dispatch.attempts == 0
        assert (await db.get(models.CompletionRecoveryProofState, second)).initial_reserved


async def test_manual_overlap_supersedes_reserved_work_without_budget_refund(harness):
    clock, operator = harness
    proof_id = await seed(clock, state="failed")
    run = await begin()
    reservation = await reserve(run)
    manual = await call(
        trials.reconcile_completions,
        operator_user_id=operator,
        reason="Manual authorized overlap",
        limit=1,
    )
    assert manual["processed"] == 1
    assert await call(ops.execute_reserved, reservation) == "superseded"
    assert (await proof_state(proof_id)).retries_reserved == 1
    await finish(run)
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, proof_id)
        assert dispatch.attempts == 2  # original + manual; automatic was a no-op


@pytest.mark.parametrize("original_state", ["pending", "failed"])
async def test_manual_failure_after_reservation_cannot_receive_an_immediate_hidden_retry(
    harness, monkeypatch, original_state
):
    clock, operator = harness
    proof_id = await seed(clock, state=original_state)
    run = await begin()
    reservation = await reserve(run)
    monkeypatch.setattr(trials, "record_completion_events", fail_projection)
    result = await call(
        trials.reconcile_completions,
        operator_user_id=operator,
        reason="Manual attempt fails while automatic work is reserved",
        limit=1,
    )
    assert result["failed"] == 1
    assert await call(ops.execute_reserved, reservation) == "superseded"
    await finish(run)
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, proof_id)
        assert dispatch.state == "failed"
        assert dispatch.attempts == (1 if original_state == "pending" else 2)


async def test_immutable_operational_history_and_downgrade_refusal(harness):
    clock, _ = harness
    proof_id = await seed(clock)
    run = await begin()
    reservation = await reserve(run)
    assert await call(ops.execute_reserved, reservation) == "processed"
    await finish(run)
    for statement in (
        "UPDATE completion_recovery_operation_audit SET reason='changed'",
        "DELETE FROM completion_recovery_operation_audit",
        "UPDATE game_completion_evidence SET evidence='{}'",
        "DELETE FROM game_completion_recovery_audit",
    ):
        async with SessionLocal() as db:
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text(statement))
            await db.rollback()
    command = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "downgrade", "20261018040000"],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        capture_output=True,
        text=True,
        timeout=30,
        env=os.environ.copy(),
    )
    assert command.returncode != 0
    assert "Cannot downgrade with recovery operational history" in command.stderr
    from alembic.script import ScriptDirectory

    expected_head = ScriptDirectory(
        os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic")
    ).get_current_head()
    async with SessionLocal() as db:
        assert (
            await db.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar() == expected_head
        assert await db.get(models.GameCompletionEvidence, proof_id) is not None


def test_config_limits_are_validated():
    supplied = {"DATABASE_URL": "postgresql+asyncpg://synthetic", "APP_SECRET_KEY": "synthetic"}
    defaults = Settings(_env_file=None, **supplied)
    assert defaults.RECOVERY_RETRY_DELAYS_SECONDS == (60, 120, 300, 900, 1800)
    for invalid in (
        {"RECOVERY_MAX_SELECTED": 51},
        {"RECOVERY_MAX_RETRIES": 6},
        {"RECOVERY_RETRY_DELAYS_SECONDS": (60, 0, 300, 900, 1800)},
        {"RECOVERY_RETRY_DELAYS_SECONDS": (60, 300, 120, 900, 1800)},
        {"RECOVERY_ITEM_SECONDS": 31},
        {"RECOVERY_RUN_SECONDS": 121},
        {"RECOVERY_PENDING_GRACE_SECONDS": 119},
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **supplied, **invalid)


async def test_active_application_settings_load_and_reject_invalid_environment():
    script = """import json
from backend.main import fastapi_app
from backend.config import settings
from backend.services import team_performance_recovery_operations as operations
assert operations.settings is settings
print(json.dumps({k:v for k,v in settings.model_dump().items() if k.startswith('RECOVERY_')}))
"""
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env=os.environ.copy(),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == {
        "RECOVERY_SERVICE_AUTH_ENABLED": False,
        "RECOVERY_SERVICE_MUTATIONS_ENABLED": False,
        "RECOVERY_SERVICE_TOKEN_SECONDS": 300,
        "RECOVERY_MAX_SELECTED": 50,
        "RECOVERY_MAX_RETRIES": 5,
        "RECOVERY_RETRY_DELAYS_SECONDS": [60, 120, 300, 900, 1800],
        "RECOVERY_PENDING_GRACE_SECONDS": 120,
        "RECOVERY_ITEM_SECONDS": 30,
        "RECOVERY_RUN_SECONDS": 120,
    }
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "RECOVERY_MAX_SELECTED": "51"},
    )
    assert result.returncode != 0 and "RECOVERY_MAX_SELECTED" in result.stderr


async def test_default_pause_and_maximum_fifty_reservations(harness):
    clock, operator = harness
    await call(ops.set_pause, paused=True, operator_user_id=operator, reason="Startup gate")
    with pytest.raises(ops.RecoveryDeferred, match="paused"):
        await begin()
    await call(ops.set_pause, paused=False, operator_user_id=operator, reason="Synthetic test")
    async with SessionLocal() as db:
        proofs = [
            models.GameCompletionEvidence(
                game_id=str(uuid.uuid4()),
                occurred_at=clock["now"] - dt.timedelta(hours=1),
                scopes=[],
                evidence={},
            )
            for _ in range(51)
        ]
        db.add_all(proofs)
        await db.flush()
        db.add_all(
            [
                models.GameCompletionDispatch(evidence_id=proof.id, state="pending", attempts=0)
                for proof in proofs
            ]
        )
        await db.commit()
    run = await begin()
    selected = [await reserve(run) for _ in range(50)]
    assert len({item.id for item in selected}) == 50
    assert await reserve(run) is None
    clock["now"] += dt.timedelta(seconds=121)
    result = await finish(run)
    assert result["selected"] == 50 and result["outcomes"] == {"interrupted": 50}


async def test_expired_item_cannot_execute_under_still_live_run(harness):
    clock, _ = harness
    await seed(clock)
    run = await begin()
    reservation = await reserve(run)
    clock["now"] += dt.timedelta(seconds=31)
    with pytest.raises(ops.StaleRecoveryLease):
        await call(ops.execute_reserved, reservation)
    assert (await call(ops.get_run, run_id=run["run_id"], owner=reservation.owner))["outcomes"] == {
        "reserved": 1
    }
    clock["now"] += dt.timedelta(seconds=90)
    assert (await finish(run))["outcomes"] == {"interrupted": 1}


async def test_automatic_recovery_starts_paused():
    with pytest.raises(ops.RecoveryDeferred, match="paused"):
        await begin()
    async with SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(models.CompletionRecoveryRun)) == 0


async def test_run_deadline_during_execution_rolls_back_only_current_item(harness, monkeypatch):
    clock, _ = harness
    await seed(clock, age=4000)
    second = await seed(clock)
    run = await begin()
    first = await reserve(run)
    assert await call(ops.execute_reserved, first) == "processed"
    reservation = await reserve(run)
    original = trials._dispatch_completion

    async def cross_deadline(db, dispatch, **kwargs):
        result = await original(db, dispatch, **kwargs)
        clock["now"] += dt.timedelta(seconds=121)
        return result

    monkeypatch.setattr(trials, "_dispatch_completion", cross_deadline)
    with pytest.raises(ops.StaleRecoveryLease):
        await call(ops.execute_reserved, reservation)
    assert (await finish(run))["outcomes"] == {"processed": 1, "interrupted": 1}
    async with SessionLocal() as db:
        dispatch = await db.get(models.GameCompletionDispatch, second)
        assert dispatch.attempts == 0 and dispatch.state == "pending"


async def test_reservation_cannot_commit_after_run_expires_during_scan(harness, monkeypatch):
    clock, _ = harness
    proof_id = await seed(clock)
    run = await begin()

    async def slow_history(_db, _proof):
        clock["now"] += dt.timedelta(seconds=121)
        return True

    monkeypatch.setattr(ops, "_history_ready", slow_history)
    with pytest.raises(ops.StaleRecoveryLease):
        await reserve(run)
    assert await proof_state(proof_id) is None
    assert (await finish(run))["selected"] == 0


async def test_populated_core_history_upgrade_preserves_proof_and_protection():
    clock = {"now": dt.datetime(2030, 1, 1, tzinfo=dt.UTC)}
    proof_id = await seed(clock)
    async with SessionLocal() as db:
        before = (
            await db.execute(
                text("SELECT row_to_json(e) FROM game_completion_evidence e WHERE id=:id"),
                {"id": proof_id},
            )
        ).scalar()
    for action, target in (("downgrade", "20261018040000"), ("upgrade", "head")):
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", action, target],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            capture_output=True,
            text=True,
            timeout=30,
            env=os.environ.copy(),
        )
        assert result.returncode == 0, result.stderr
    async with SessionLocal() as db:
        after = (
            await db.execute(
                text("SELECT row_to_json(e) FROM game_completion_evidence e WHERE id=:id"),
                {"id": proof_id},
            )
        ).scalar()
        assert after == before
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(
                text("DELETE FROM game_completion_evidence WHERE id=:id"), {"id": proof_id}
            )
        await db.rollback()


async def test_live_manual_reconciliation_does_not_deadlock_automatic_execution(
    harness, monkeypatch
):
    clock, operator = harness
    proof_id = await seed(clock, state="failed")
    run = await begin()
    reservation = await reserve(run)
    manual_entered, release_manual, automatic_entered = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    dispatch_original, control_original = trials._dispatch_completion, ops._control

    async def gated_dispatch(db, dispatch, **kwargs):
        if kwargs["operator_user_id"] is not None:
            manual_entered.set()
            await release_manual.wait()
        return await dispatch_original(db, dispatch, **kwargs)

    async def observed_control(db):
        value = await control_original(db)
        automatic_entered.set()
        return value

    monkeypatch.setattr(trials, "_dispatch_completion", gated_dispatch)
    monkeypatch.setattr(ops, "_control", observed_control)
    async with asyncio.timeout(10):
        manual = asyncio.create_task(
            call(
                trials.reconcile_completions,
                operator_user_id=operator,
                reason="Concurrent human recovery",
                limit=1,
            )
        )
        await manual_entered.wait()
        automatic = asyncio.create_task(call(ops.execute_reserved, reservation))
        await automatic_entered.wait()
        release_manual.set()
        assert (await manual)["processed"] == 1
        assert await automatic == "superseded"
    assert (await proof_state(proof_id)).retries_reserved == 1
    await finish(run)


@pytest.mark.parametrize("kind", ["school", "club"])
@pytest.mark.parametrize("block", ["paused", "cooling", "exhausted", "review"])
def test_blocked_predecessor_does_not_indirectly_retry_or_starve_other_team(
    school_client, monkeypatch, case, kind, block
):
    owner, operator, _, org, team, base, clock = case(kind)
    assert (
        school_client.post(
            "/api/admin/team-performance/completion-recovery/reconcile",
            headers=operator.headers,
            json={"reason": "Drain pre-activation prerequisite dispatches", "limit": 100},
        ).status_code
        == 200
    )
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_projection)
    older, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201
    later, response = complete(school_client, owner, org, team, clock, day=2)
    assert response.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", original)

    async def scenario():
        async def now(_db):
            return clock["now"]

        monkeypatch.setattr(ops, "_clock", now)
        await call(
            ops.set_pause, paused=False, operator_user_id=operator.id, reason="Synthetic rehearsal"
        )
        async with SessionLocal() as db:
            old = await db.scalar(
                select(models.GameCompletionEvidence).where(
                    models.GameCompletionEvidence.game_id == older.id
                )
            )
            new = await db.scalar(
                select(models.GameCompletionEvidence).where(
                    models.GameCompletionEvidence.game_id == later.id
                )
            )
            state = models.CompletionRecoveryProofState(
                evidence_id=old.id,
                initial_reserved=False,
                retries_reserved=5 if block == "exhausted" else 0,
                paused=block == "paused",
                next_eligible_at=clock["now"] + dt.timedelta(hours=1)
                if block == "cooling"
                else None,
            )
            db.add(state)
            if block == "review":
                dispatch = await db.get(models.GameCompletionDispatch, old.id)
                dispatch.state = "review_required"
            await db.commit()
            old_id, new_id = old.id, new.id
        clock["now"] += dt.timedelta(seconds=121)
        unrelated = await seed(clock)  # no shared Team scope
        run = await begin()
        reservation = await reserve(run)
        assert reservation.evidence_id == unrelated
        assert await call(ops.execute_reserved, reservation) == "processed"
        assert await reserve(run) is None
        await finish(run)
        async with SessionLocal() as db:
            assert (await db.get(models.GameCompletionDispatch, old_id)).attempts == 1
            assert (await db.get(models.GameCompletionDispatch, new_id)).attempts == 1
            assert (
                await db.scalar(
                    select(func.count()).select_from(models.TeamPerformanceTrialConsumption)
                )
                == 0
            )

    asyncio.run(scenario())
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0


@pytest.mark.parametrize("kind", ["school", "club"])
def test_scheduled_recovery_consumes_in_order_and_never_a_fourth_game(
    school_client, monkeypatch, case, kind
):
    owner, operator, _, org, team, base, clock = case(kind)
    assert (
        school_client.post(
            "/api/admin/team-performance/completion-recovery/reconcile",
            headers=operator.headers,
            json={"reason": "Drain pre-activation prerequisite dispatches", "limit": 100},
        ).status_code
        == 200
    )
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_projection)
    completed_game_ids = []
    for day in range(1, 5):
        game, response = complete(school_client, owner, org, team, clock, day=day)
        assert response.status_code == 201
        completed_game_ids.append(game.id)
    monkeypatch.setattr(trials, "record_completion_events", original)

    async def scenario():
        clock["now"] += dt.timedelta(seconds=121)

        async def now(_db):
            return clock["now"]

        monkeypatch.setattr(ops, "_clock", now)
        await call(
            ops.set_pause, paused=False, operator_user_id=operator.id, reason="Synthetic recovery"
        )
        run = await begin()
        seen = []
        while reservation := await reserve(run):
            seen.append(reservation.evidence_id)
            assert await call(ops.execute_reserved, reservation) == "processed"
        result = await finish(run)
        assert result["outcomes"] == {"processed": 4}
        async with SessionLocal() as db:
            proofs = (
                await db.scalars(
                    select(models.GameCompletionEvidence)
                    .join(models.GameCompletionDispatch)
                    .where(models.GameCompletionEvidence.game_id.in_(completed_game_ids))
                    .order_by(models.GameCompletionEvidence.occurred_at)
                )
            ).all()
            assert seen == [proof.id for proof in proofs]
            assert (
                await db.scalar(
                    select(func.count()).select_from(models.TeamPerformanceTrialConsumption)
                )
                == 3
            )

    asyncio.run(scenario())
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 3


@pytest.mark.parametrize("kind", ["school", "club"])
def test_execution_guard_refuses_unreserved_earlier_mutation(
    school_client, monkeypatch, case, kind
):
    owner, operator, _, org, team, base, clock = case(kind)
    assert (
        school_client.post(
            "/api/admin/team-performance/completion-recovery/reconcile",
            headers=operator.headers,
            json={"reason": "Drain prerequisites", "limit": 100},
        ).status_code
        == 200
    )
    recorder = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_projection)
    old, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201
    later, response = complete(school_client, owner, org, team, clock, day=2)
    assert response.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", recorder)

    async def scenario():
        clock["now"] += dt.timedelta(seconds=121)

        async def now(_db):
            return clock["now"]

        monkeypatch.setattr(ops, "_clock", now)
        async with SessionLocal() as db:
            old_proof = await db.scalar(
                select(models.GameCompletionEvidence).where(
                    models.GameCompletionEvidence.game_id == old.id
                )
            )
            # A successful legacy dispatch can have no trial projection. It must
            # never receive a hidden new attempt through a later dispatch.
            dispatch = await db.get(models.GameCompletionDispatch, old_proof.id)
            dispatch.state = "processed"
            await db.commit()
        await call(
            ops.set_pause, paused=False, operator_user_id=operator.id, reason="Synthetic test"
        )
        run = await begin()
        reservation = await reserve(run)
        assert reservation is not None
        async with SessionLocal() as db:
            proof = await db.get(models.GameCompletionEvidence, reservation.evidence_id)
            assert proof.game_id == later.id
        assert await call(ops.execute_reserved, reservation) == "deferred"
        assert (await finish(run))["outcomes"] == {"deferred": 1}
        async with SessionLocal() as db:
            assert (
                await db.scalar(
                    select(func.count()).select_from(models.TeamPerformanceTrialConsumption)
                )
                == 0
            )
            assert (
                await db.scalar(
                    select(func.count()).select_from(models.TeamPerformanceTrialCompletion)
                )
                == 0
            )

    asyncio.run(scenario())
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0


@pytest.mark.parametrize("kind", ["school", "club"])
def test_another_active_team_consumes_while_first_team_is_paused(
    school_client, monkeypatch, case, kind
):
    owner, operator, _, org, team, base, clock = case(kind)

    async def prepare_other_team():
        other = None
        for day in range(18, 23):
            other, _ = await _make_game(
                school_client, org["id"], owner.id, dt.date(2026, 11, day), other
            )
        return other

    other = asyncio.run(prepare_other_team())
    clock["now"] += dt.timedelta(hours=1)
    other_base = f'/api/organizations/{org["id"]}/team-performance/teams/{other.id}/trial'
    response = school_client.post(
        other_base + "/activate",
        headers=owner.headers,
        json={"venue_timezone": "Etc/UTC", "reason": "Independent synthetic Team"},
    )
    assert response.status_code == 200, response.text
    assert (
        school_client.post(
            "/api/admin/team-performance/completion-recovery/reconcile",
            headers=operator.headers,
            json={"reason": "Drain prerequisites", "limit": 100},
        ).status_code
        == 200
    )
    recorder = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_projection)
    blocked, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201
    progressing, response = complete(school_client, owner, org, other, clock)
    assert response.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", recorder)

    async def recover():
        clock["now"] += dt.timedelta(seconds=121)

        async def now(_db):
            return clock["now"]

        monkeypatch.setattr(ops, "_clock", now)
        async with SessionLocal() as db:
            blocked_id = await db.scalar(
                select(models.GameCompletionEvidence.id).where(
                    models.GameCompletionEvidence.game_id == blocked.id
                )
            )
        await call(
            ops.set_pause, paused=False, operator_user_id=operator.id, reason="Synthetic run"
        )
        await call(
            ops.set_pause,
            evidence_id=blocked_id,
            paused=True,
            operator_user_id=operator.id,
            reason="First Team held",
        )
        run = await begin()
        reservation = await reserve(run)
        async with SessionLocal() as db:
            proof = await db.get(models.GameCompletionEvidence, reservation.evidence_id)
            assert proof.game_id == progressing.id
        assert await call(ops.execute_reserved, reservation) == "processed"
        assert await reserve(run) is None
        assert (await finish(run))["outcomes"] == {"processed": 1}

    asyncio.run(recover())
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0
    assert school_client.get(other_base, headers=owner.headers).json()["games_used"] == 1
