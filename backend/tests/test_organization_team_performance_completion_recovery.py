"""Durable completion guarantees on disposable, Alembic-migrated PostgreSQL."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import subprocess
import sys

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from backend.services import game_completion_outbox as outbox
from backend.services import organization_team_performance_trial_service as trials
from backend.sql_app import models
from backend.tests.school_test_helpers import create_club, create_school, register_user
from backend.tests.test_organization_team_performance_trial import _make_game

pytestmark = pytest.mark.skipif(
    os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1",
    reason="Completion recovery requires real migrated PostgreSQL",
)
RECOVERY = "/api/admin/team-performance/completion-recovery"
DATABASE_COMPLETION_CLOCK = outbox.completion_time


@pytest.fixture
def case(school_client, monkeypatch):
    clock = {"now": dt.datetime(2026, 11, 28, 12, tzinfo=dt.UTC)}
    monkeypatch.setattr(trials, "_now", lambda: clock["now"])

    async def event_clock(_db):
        return clock["now"]

    monkeypatch.setattr(outbox, "completion_time", event_clock)

    def build(kind="school"):
        owner = register_user(school_client, f"recovery-{kind}@example.com")
        operator = register_user(school_client, f"recovery-operator-{kind}@example.com")
        foreign = register_user(school_client, f"recovery-outsider-{kind}@example.com")
        org = (create_school if kind == "school" else create_club)(
            school_client, owner, "Synthetic recovery adults"
        )

        async def ready():
            team = None
            for day in range(18, 23):
                team, _ = await _make_game(
                    school_client, org["id"], owner.id, dt.date(2026, 11, day), team
                )
            async with school_client.session_maker() as db:
                actor = await db.get(models.User, operator.id)
                actor.is_superuser = True
                await db.commit()
            return team

        team = asyncio.run(ready())
        base = f'/api/organizations/{org["id"]}/team-performance/teams/{team.id}/trial'
        assert (
            school_client.put(
                f'/api/organizations/{org["id"]}/team-performance/trial-availability',
                headers=operator.headers,
                json={"enabled": True, "reason": "Synthetic recovery rehearsal"},
            ).status_code
            == 200
        )
        assert (
            school_client.post(
                base + "/activate",
                headers=owner.headers,
                json={"venue_timezone": "Etc/UTC", "reason": "Ready"},
            ).status_code
            == 200
        )
        return owner, operator, foreign, org, team, base, clock

    return build


def complete(client, owner, org, team, clock, *, day=1):
    clock["now"] = dt.datetime(2026, 11, 28, 17, tzinfo=dt.UTC) + dt.timedelta(days=day - 1)
    _, game = asyncio.run(
        _make_game(client, org["id"], owner.id, clock["now"].date(), team, complete=False)
    )
    response = client.post(
        f"/games/{game.id}/results",
        headers=owner.headers,
        json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
    )
    return game, response


def fail_capture(*args, **kwargs):
    raise RuntimeError("Synthetic capture outage")


@pytest.mark.parametrize("kind", ["school", "club"])
def test_capture_outage_survives_process_restart_without_guessing_order(
    school_client, monkeypatch, case, kind
):
    owner, operator, foreign, org, team, base, clock = case(kind)
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_capture)
    game, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201, response.text
    assert school_client.get(f"/games/{game.id}/results", headers=owner.headers).status_code == 200
    assert school_client.get(base, headers=foreign.headers).status_code == 404
    assert school_client.get(RECOVERY, headers=owner.headers).status_code == 403
    assert (
        school_client.post(
            RECOVERY + "/reconcile", headers=owner.headers, json={"reason": "No operator authority"}
        ).status_code
        == 403
    )
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0
    monkeypatch.setattr(trials, "record_completion_events", original)
    # A genuinely fresh interpreter has no patched functions or in-memory event queue.
    script = """import asyncio, json, os
from backend.sql_app.database import SessionLocal
from backend.services.organization_team_performance_trial_service import reconcile_completions
async def run():
    async with SessionLocal() as db:
        print(json.dumps(await reconcile_completions(db, operator_user_id=os.environ['RECOVERY_TEST_OPERATOR_ID'], reason='Restart recovery rehearsal', limit=100)))
asyncio.run(run())
"""
    result = subprocess.run(  # noqa: S603, RUF100 - fixed test command; no shell or production inputs
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=90,
        env={**os.environ, "RECOVERY_TEST_OPERATOR_ID": operator.id},
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1])["failed"] == 0
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 1
    retried = school_client.post(
        RECOVERY + "/reconcile",
        headers=operator.headers,
        json={"reason": "Duplicate recovery", "limit": 100},
    )
    assert retried.status_code == 200 and retried.json()["processed"] == 0
    assert (
        school_client.post(
            f"/games/{game.id}/results",
            headers=owner.headers,
            json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
        ).status_code
        == 201
    )

    async def inspect():
        async with school_client.session_maker() as db:
            proof = await db.scalar(
                select(models.GameCompletionEvidence).where(
                    models.GameCompletionEvidence.game_id == game.id
                )
            )
            claim = await db.scalar(
                select(models.TeamPerformanceTrialConsumption).where(
                    models.TeamPerformanceTrialConsumption.game_id == game.id
                )
            )
            event = await db.get(models.TeamPerformanceTrialCompletion, claim.completion_event_id)
            assert trials._utc(proof.occurred_at) == clock["now"]
            assert event.completed_at == proof.occurred_at
            assert event.evidence["completion_evidence_id"] == proof.id
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(models.GameCompletionEvidence)
                    .where(models.GameCompletionEvidence.game_id == game.id)
                )
                == 1
            )
            audit = (
                await db.scalars(
                    select(models.GameCompletionRecoveryAudit).where(
                        models.GameCompletionRecoveryAudit.evidence_id == proof.id
                    )
                )
            ).all()
            assert any(
                row.actor_user_id == operator.id and row.outcome == "processed" for row in audit
            )

    asyncio.run(inspect())


@pytest.mark.parametrize("broken_log_handler", [False, True])
def test_mandatory_evidence_failure_rolls_back_game_and_allows_retry(
    school_client, monkeypatch, case, caplog, broken_log_handler
):
    owner, operator, _, org, team, base, clock = case()
    original = outbox.capture_game_completion
    failure = RuntimeError("Synthetic capture outage")

    def fail_mandatory_capture(*args, **kwargs):
        raise failure

    def fail_logging(*args, **kwargs):
        raise RuntimeError("Synthetic log handler failure")

    monkeypatch.setattr(outbox, "capture_game_completion", fail_mandatory_capture)
    if broken_log_handler:
        monkeypatch.setattr(logging.getLogger("backend.sql_app.crud"), "critical", fail_logging)
    clock["now"] += dt.timedelta(hours=5)
    _, game = asyncio.run(
        _make_game(school_client, org["id"], owner.id, clock["now"].date(), team, complete=False)
    )
    with pytest.raises(RuntimeError, match="Synthetic capture outage") as raised:
        school_client.post(
            f"/games/{game.id}/results",
            headers=owner.headers,
            json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
        )
    assert raised.value is failure
    telemetry = [
        record
        for record in caplog.records
        if getattr(record, "event_code", None) == "completion_proof_persistence_failed"
    ]
    if broken_log_handler:
        assert telemetry == []
    else:
        assert len(telemetry) == 1
        assert telemetry[0].levelname == "CRITICAL"
        assert telemetry[0].exc_info is None
        assert "Synthetic capture outage" not in telemetry[0].getMessage()
        assert game.id not in telemetry[0].getMessage()

    async def check():
        async with school_client.session_maker() as db:
            persisted = await db.get(models.Game, game.id)
            assert persisted.status == models.GameStatus.started
            assert (
                await db.scalar(
                    select(models.GameCompletionEvidence.id).where(
                        models.GameCompletionEvidence.game_id == game.id
                    )
                )
                is None
            )

    asyncio.run(check())
    monkeypatch.setattr(outbox, "capture_game_completion", original)
    assert (
        school_client.post(
            f"/games/{game.id}/results",
            headers=owner.headers,
            json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
        ).status_code
        == 201
    )
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 1


def test_two_recovery_workers_consume_exactly_first_three_events(school_client, monkeypatch, case):
    owner, operator, _, org, team, base, clock = case()
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_capture)
    games = []
    for day in range(1, 5):
        game, response = complete(school_client, owner, org, team, clock, day=day)
        assert response.status_code == 201, response.text
        games.append(game)
    monkeypatch.setattr(trials, "record_completion_events", original)

    async def reconcile():
        async def worker():
            async with school_client.session_maker() as db:
                return await trials.reconcile_completions(
                    db, operator_user_id=operator.id, reason="Concurrent recovery", limit=100
                )

        results = await asyncio.gather(worker(), worker())
        assert sum(result["failed"] for result in results) == 0
        async with school_client.session_maker() as db:
            claims = (await db.scalars(select(models.TeamPerformanceTrialConsumption))).all()
            assert {row.game_id for row in claims} == {game.id for game in games[:3]}
            assert len(claims) == 3

    asyncio.run(reconcile())
    assert school_client.get(base, headers=owner.headers).json()["state"] == "exhausted"
    assert school_client.get(base + "/report", headers=owner.headers).status_code == 200


@pytest.mark.parametrize("correction", ["metadata", "attribution"])
def test_corrected_pending_evidence_is_not_presented_as_verified(
    school_client, monkeypatch, case, correction
):
    owner, operator, _, org, team, base, clock = case()
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_capture)
    game, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", original)

    async def correct():
        async with school_client.session_maker() as db:
            saved = await db.get(models.Game, game.id)
            if correction == "metadata":
                saved.team_performance_metadata_revision += 1
            else:
                saved.team_a = {**saved.team_a, "name": "Corrected frozen attribution"}
            await db.commit()

    asyncio.run(correct())
    result = school_client.post(
        RECOVERY + "/reconcile",
        headers=operator.headers,
        json={"reason": "Revalidate corrected evidence", "limit": 100},
    )
    assert result.status_code == 200
    assert result.json()["review_required"] >= 1
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0
    assert school_client.get(base + "/report", headers=owner.headers).status_code == 403


def test_database_protects_immutable_proof_and_recovery_audit(school_client, case):
    owner, operator, _, org, team, base, clock = case()
    game, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201

    async def inspect():
        async with school_client.session_maker() as db:
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text("UPDATE game_completion_evidence SET occurred_at=now()"))
            await db.rollback()
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text("DELETE FROM game_completion_recovery_audit"))
            await db.rollback()

    asyncio.run(inspect())
    status = school_client.get(RECOVERY, headers=operator.headers)
    assert status.status_code == 200
    assert set(status.json()) == {"counts", "oldest_pending_at"}
    assert game.id not in status.text and owner.id not in status.text


@pytest.mark.parametrize("kind", ["school", "club"])
def test_winning_delivery_survives_trial_failure_and_recovers(
    school_client, monkeypatch, case, kind
):
    owner, operator, _, org, team, base, clock = case(kind)
    clock["now"] += dt.timedelta(hours=5)

    async def prepare():
        _, game = await _make_game(
            school_client, org["id"], owner.id, clock["now"].date(), team, complete=False
        )
        async with school_client.session_maker() as db:
            saved = await db.get(models.Game, game.id)
            saved.deliveries = [row for row in saved.deliveries if not row.get("is_wicket")]
            saved.team_a = {**saved.team_a, "name": "Synthetic adult A"}
            saved.team_b = {**saved.team_b, "name": "Synthetic adult B"}
            saved.current_inning = 2
            saved.batting_team_name = saved.team_b["name"]
            saved.bowling_team_name = saved.team_a["name"]
            await db.commit()
            return game, saved.team_b["playing_xi"], saved.team_a["playing_xi"]

    game, batters, bowlers = asyncio.run(prepare())
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_capture)
    for _ in range(3):
        scored = school_client.post(
            f"/games/{game.id}/deliveries",
            headers=owner.headers,
            json={
                "striker_id": batters[0],
                "non_striker_id": batters[1],
                "bowler_id": bowlers[0],
                "runs_scored": 6,
                "is_wicket": False,
            },
        )
        assert scored.status_code == 200, scored.text

        async def finished():
            async with school_client.session_maker() as db:
                saved = await db.get(models.Game, game.id)
                return saved.status == models.GameStatus.completed

        if asyncio.run(finished()):
            break
    else:
        pytest.fail("Winning deliveries did not finalize the synthetic chase")
    monkeypatch.setattr(trials, "record_completion_events", original)
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0
    result = school_client.post(
        RECOVERY + "/reconcile",
        headers=operator.headers,
        json={"reason": "Recover actual winning delivery", "limit": 100},
    )
    assert result.status_code == 200 and result.json()["failed"] == 0
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 1
    assert school_client.get(base + "/report", headers=owner.headers).status_code == 200


def test_preexisting_completed_game_without_proof_is_never_backfilled(school_client, case):
    owner, operator, _, org, team, base, clock = case()
    clock["now"] += dt.timedelta(hours=5)

    async def legacy():
        _, game = await _make_game(
            school_client, org["id"], owner.id, clock["now"].date(), team, complete=False
        )
        async with school_client.session_maker() as db:
            saved = await db.get(models.Game, game.id)
            saved.status = models.GameStatus.completed
            await db.commit()  # Emulate a row written before evidence tracking existed.
        return game

    game = asyncio.run(legacy())
    verified = school_client.post(base + f"/verify?game_id={game.id}", headers=owner.headers)
    assert verified.status_code == 200 and verified.json() == {"verified": False}
    assert school_client.get(base, headers=owner.headers).json()["state"] == "review_required"
    assert (
        school_client.post(
            RECOVERY + "/reconcile",
            headers=operator.headers,
            json={"reason": "No chronology may be invented", "limit": 100},
        ).status_code
        == 200
    )
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0


def test_extension_cannot_consume_completion_during_expired_gap(school_client, case):
    owner, operator, _, org, team, base, clock = case()
    started = clock["now"]
    clock["now"] += dt.timedelta(days=90)

    async def expired():
        _, game = await _make_game(
            school_client, org["id"], owner.id, clock["now"].date(), team, complete=False
        )
        return game

    game = asyncio.run(expired())
    assert (
        school_client.post(
            f"/games/{game.id}/results",
            headers=owner.headers,
            json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
        ).status_code
        == 201
    )
    clock["now"] += dt.timedelta(days=1)
    assert (
        school_client.post(
            base + "/extend",
            headers=operator.headers,
            json={
                "reason": "Verified synthetic fault",
                "new_expires_at": (started + dt.timedelta(days=120)).isoformat(),
            },
        ).status_code
        == 200
    )
    assert (
        school_client.post(
            RECOVERY + "/reconcile",
            headers=operator.headers,
            json={"reason": "Preserve expiry boundary", "limit": 100},
        ).status_code
        == 200
    )
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0

    async def inspect():
        async with school_client.session_maker() as db:
            assert (
                await db.scalar(
                    select(models.GameCompletionEvidence.id).where(
                        models.GameCompletionEvidence.game_id == game.id
                    )
                )
                is not None
            )
            assert (
                await db.scalar(
                    select(models.TeamPerformanceTrialConsumption.id).where(
                        models.TeamPerformanceTrialConsumption.game_id == game.id
                    )
                )
                is None
            )

    asyncio.run(inspect())


def test_identical_trusted_times_require_review_instead_of_id_order(
    school_client, monkeypatch, case
):
    owner, operator, _, org, team, base, clock = case()
    original = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_capture)
    for _ in range(2):
        _, response = complete(school_client, owner, org, team, clock)
        assert response.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", original)
    response = school_client.post(
        RECOVERY + "/reconcile",
        headers=operator.headers,
        json={"reason": "Do not infer chronology from IDs", "limit": 100},
    )
    assert response.status_code == 200 and response.json()["review_required"] >= 1
    status = school_client.get(base, headers=owner.headers).json()
    assert status["state"] == "review_required" and status["games_used"] == 0


def test_core_timestamp_comes_from_database_not_played_date_or_application_clock(
    school_client, monkeypatch, case
):
    owner, operator, _, org, team, base, clock = case()
    monkeypatch.setattr(outbox, "completion_time", DATABASE_COMPLETION_CLOCK)
    clock["now"] = dt.datetime(2100, 1, 1, tzinfo=dt.UTC)

    async def prepare():
        _, game = await _make_game(
            school_client, org["id"], owner.id, dt.date(1900, 1, 1), team, complete=False
        )
        async with school_client.session_maker() as db:
            before = await db.scalar(select(func.clock_timestamp()))
        return game, before

    game, before = asyncio.run(prepare())
    response = school_client.post(
        f"/games/{game.id}/results",
        headers=owner.headers,
        json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
    )
    assert response.status_code == 201

    async def inspect():
        async with school_client.session_maker() as db:
            proof = await db.scalar(
                select(models.GameCompletionEvidence).where(
                    models.GameCompletionEvidence.game_id == game.id
                )
            )
            after = await db.scalar(select(func.clock_timestamp()))
            assert before <= proof.occurred_at <= after
            assert proof.evidence["played_date"] == "1900-01-01"
            assert proof.occurred_at.year != 2100

    asyncio.run(inspect())


def test_delayed_snapshot_recovery_preserves_third_game_retention_deadline(
    school_client, monkeypatch, case
):
    from backend.services import school_team_report_service

    owner, operator, _, org, team, base, clock = case()
    for day in (1, 2):
        _, response = complete(school_client, owner, org, team, clock, day=day)
        assert response.status_code == 201
    original = school_team_report_service.safe_coach_report_response
    monkeypatch.setattr(school_team_report_service, "safe_coach_report_response", fail_capture)
    third, response = complete(school_client, owner, org, team, clock, day=3)
    assert response.status_code == 201
    finished_at = clock["now"]
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 2
    monkeypatch.setattr(school_team_report_service, "safe_coach_report_response", original)
    clock["now"] = finished_at + dt.timedelta(days=13)
    response = school_client.post(
        RECOVERY + "/reconcile",
        headers=operator.headers,
        json={"reason": "Repair third snapshot without resetting retention", "limit": 100},
    )
    assert response.status_code == 200 and response.json()["failed"] == 0
    status = school_client.get(base, headers=owner.headers).json()
    assert status["state"] == "exhausted" and status["games_used"] == 3
    assert dt.datetime.fromisoformat(status["report_access_until"]) == finished_at + dt.timedelta(
        days=14
    )
    assert school_client.get(base + "/report", headers=owner.headers).status_code == 200

    async def inspect():
        async with school_client.session_maker() as db:
            trial = await db.scalar(
                select(models.TeamPerformanceTrial).where(
                    models.TeamPerformanceTrial.team_id == team.id
                )
            )
            snapshot = await db.scalar(
                select(models.TeamPerformanceTrialSnapshot).where(
                    models.TeamPerformanceTrialSnapshot.trial_id == trial.id,
                    models.TeamPerformanceTrialSnapshot.ordinal == 3,
                )
            )
            assert snapshot.sources[-1]["game_id"] == third.id
            assert trial.completed_at == finished_at

    asyncio.run(inspect())
    clock["now"] = finished_at + dt.timedelta(days=14)
    assert school_client.get(base + "/report", headers=owner.headers).status_code == 403


def test_operator_permission_revocation_is_rechecked_with_cached_identity(school_client, case):
    from backend.services.organization_team_performance_access import TeamPerformanceAccessError

    _, operator, _, _, _, _, _ = case()

    async def revoke():
        async with school_client.session_maker() as db:
            cached = await trials._operator(db, operator.id)
            assert cached.is_superuser
            async with school_client.session_maker() as other:
                actor = await other.get(models.User, operator.id)
                actor.is_superuser = False
                await other.commit()
            with pytest.raises(TeamPerformanceAccessError):
                await trials.completion_recovery_status(db, operator_user_id=operator.id)

    asyncio.run(revoke())
    assert school_client.get(RECOVERY, headers=operator.headers).status_code == 403


def test_reactivation_cannot_retroactively_charge_game_completed_while_team_archived(
    school_client, case
):
    owner, operator, _, org, team, base, clock = case()
    clock["now"] += dt.timedelta(hours=5)

    async def prepare():
        _, game = await _make_game(
            school_client, org["id"], owner.id, clock["now"].date(), team, complete=False
        )
        async with school_client.session_maker() as db:
            saved_team = await db.get(models.Team, team.id)
            saved_team.status = "archived"
            await db.commit()
        return game

    game = asyncio.run(prepare())
    response = school_client.post(
        f"/games/{game.id}/results",
        headers=owner.headers,
        json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
    )
    assert response.status_code == 201, response.text

    async def reactivate():
        async with school_client.session_maker() as db:
            saved_team = await db.get(models.Team, team.id)
            saved_team.status = "active"
            await db.commit()

    asyncio.run(reactivate())
    verified = school_client.post(base + f"/verify?game_id={game.id}", headers=owner.headers)
    assert verified.status_code == 200 and verified.json() == {"verified": False}
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0


@pytest.mark.parametrize("blocked_state", ["failed", "review_required"])
def test_bounded_recovery_does_not_starve_pending_games_behind_blocked_work(
    school_client, monkeypatch, case, blocked_state
):
    owner, operator, _, org, team, base, clock = case()

    def reconcile(limit):
        response = school_client.post(
            RECOVERY + "/reconcile",
            headers=operator.headers,
            json={"reason": "Bounded recovery fairness rehearsal", "limit": limit},
        )
        assert response.status_code == 200, response.text
        return response.json()

    reconcile(100)
    assert (
        school_client.post(
            base + "/revoke", headers=operator.headers, json={"reason": "Synthetic revocation"}
        ).status_code
        == 200
    )
    clock["now"] += dt.timedelta(hours=5)
    _, blocked_game = asyncio.run(
        _make_game(school_client, org["id"], owner.id, clock["now"].date(), team, complete=False)
    )
    original_recorder = trials.record_completion_events
    if blocked_state == "failed":

        async def fail_blocked_game(db, *, game_id, trial_id_filter=None):
            if game_id == blocked_game.id:
                raise RuntimeError("Persistent synthetic capture fault")
            return await original_recorder(db, game_id=game_id, trial_id_filter=trial_id_filter)

        monkeypatch.setattr(trials, "record_completion_events", fail_blocked_game)
    assert (
        school_client.post(
            f"/games/{blocked_game.id}/results",
            headers=owner.headers,
            json={"match_id": blocked_game.id, "team_a_score": 20, "team_b_score": 10},
        ).status_code
        == 201
    )

    async def another_ready_team():
        another = None
        for day in range(18, 23):
            another, _ = await _make_game(
                school_client, org["id"], owner.id, dt.date(2026, 11, day), another
            )
        return another

    another = asyncio.run(another_ready_team())
    clock["now"] += dt.timedelta(hours=1)
    another_base = f'/api/organizations/{org["id"]}/team-performance/teams/{another.id}/trial'
    assert (
        school_client.post(
            another_base + "/activate",
            headers=owner.headers,
            json={"venue_timezone": "Etc/UTC", "reason": "Independent synthetic Team"},
        ).status_code
        == 200
    )
    reconcile(100)

    async def defer_dispatch(*_args, **_kwargs):
        return None

    monkeypatch.setattr(trials, "handle_completed_game_after_free_commit", defer_dispatch)
    game, response = complete(school_client, owner, org, another, clock, day=2)
    assert response.status_code == 201, response.text
    assert reconcile(1) == {"processed": 1, "failed": 0, "review_required": 0}
    assert school_client.get(another_base, headers=owner.headers).json()["games_used"] == 1
    assert reconcile(1)[blocked_state] == 1
    assert school_client.get(another_base, headers=owner.headers).json()["games_used"] == 1

    async def inspect():
        async with school_client.session_maker() as db:
            claims = (await db.scalars(select(models.TeamPerformanceTrialConsumption))).all()
            assert [claim.game_id for claim in claims] == [game.id]

    asyncio.run(inspect())


def test_retry_priority_preserves_original_completion_order(school_client, monkeypatch, case):
    owner, operator, _, org, team, base, clock = case()

    def reconcile(limit):
        response = school_client.post(
            RECOVERY + "/reconcile",
            headers=operator.headers,
            json={"reason": "Recover original chronology despite retry priority", "limit": limit},
        )
        assert response.status_code == 200, response.text
        return response.json()

    reconcile(100)
    original_recorder = trials.record_completion_events
    monkeypatch.setattr(trials, "record_completion_events", fail_capture)
    earlier, response = complete(school_client, owner, org, team, clock)
    assert response.status_code == 201
    monkeypatch.setattr(trials, "record_completion_events", original_recorder)

    async def defer_dispatch(*_args, **_kwargs):
        return None

    monkeypatch.setattr(trials, "handle_completed_game_after_free_commit", defer_dispatch)
    later, response = complete(school_client, owner, org, team, clock, day=2)
    assert response.status_code == 201
    assert reconcile(1) == {"processed": 1, "failed": 0, "review_required": 0}
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 2

    async def inspect():
        async with school_client.session_maker() as db:
            claims = (
                await db.scalars(
                    select(models.TeamPerformanceTrialConsumption)
                    .join(models.TeamPerformanceTrialCompletion)
                    .order_by(models.TeamPerformanceTrialCompletion.completed_at)
                )
            ).all()
            assert [claim.game_id for claim in claims] == [earlier.id, later.id]

    asyncio.run(inspect())
    assert reconcile(1) == {"processed": 1, "failed": 0, "review_required": 0}
    assert school_client.get(base, headers=owner.headers).json()["games_used"] == 2
