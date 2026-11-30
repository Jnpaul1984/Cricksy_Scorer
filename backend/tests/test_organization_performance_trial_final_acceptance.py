"""Post-merge #644 acceptance; live mode never substitutes intercepted responses."""

from __future__ import annotations

import asyncio
import datetime as dt
import os

import pytest

from backend.sql_app import models
from backend.tests.team_performance_trial_acceptance_fixture import (
    PilotAcceptance,
    require_disposable_database,
)
from backend.tests.test_organization_team_performance_trial import _make_game
from backend.tests.test_school_match_setup import _payload

if os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") == "1":
    require_disposable_database()

pytestmark = pytest.mark.skipif(
    os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1",
    reason="Final acceptance requires disposable migrated PostgreSQL",
)


def natural_match(case, date):
    """151 actual legal deliveries; no result or status write in the fixture."""
    created = case.request(
        "POST",
        f'/api/organizations/{case.organization["id"]}/matches',
        json={**_payload(case.team, case.opponent), "overs_limit": 25},
    )
    assert created.status_code == 201, created.text
    game = created.json()["game_id"]
    metadata = case.request("GET", f"/games/{game}/team-performance-metadata")
    assert metadata.status_code == 200
    confirmed = case.request(
        "PATCH",
        f"/games/{game}/team-performance-metadata",
        json={
            "expected_revision": metadata.json()["metadata_revision"],
            "actual_played_date": date,
            "reason": "Synthetic staff date confirmation",
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    for inning, balls in ((1, 150), (2, 1)):
        bat = case.team.profile_ids if inning == 1 else case.opponent.profile_ids
        bowl = case.opponent.profile_ids if inning == 1 else case.team.profile_ids
        started = case.request(
            "POST",
            f"/games/{game}/innings/start",
            json={"striker_id": bat[0], "non_striker_id": bat[1], "opening_bowler_id": bowl[0]},
        )
        assert started.status_code == 200, started.text
        for ball in range(balls):
            if ball and ball % 6 == 0:
                over = case.request(
                    "POST",
                    f"/games/{game}/overs/start",
                    json={"bowler_id": bowl[(ball // 6) % 5]},
                )
                assert over.status_code == 200, over.text
            snap = case.request("GET", f"/games/{game}/snapshot").json()
            scored = case.request(
                "POST",
                f"/games/{game}/deliveries",
                json={
                    "striker_id": snap["current_striker_id"],
                    "non_striker_id": snap["current_non_striker_id"],
                    "bowler_id": snap["current_bowler_id"],
                    "runs_scored": (1 if ball == 0 else 0) if inning == 1 else 4,
                    "is_wicket": False,
                },
            )
            assert scored.status_code == 200, scored.text
    case.checkpoint(game)
    assert case.request("GET", f"/games/{game}/results").status_code == 200
    return game


@pytest.mark.parametrize("kind", ["school", "club"])
def test_natural_completion_process_restart_operator_recovery_and_rollback_guard(
    school_client, monkeypatch, kind
):
    case = PilotAcceptance(school_client, monkeypatch, kind)
    try:

        async def fifth():
            async with school_client.session_maker() as db:
                team = await db.get(models.Team, case.team.id)
            _, game = await _make_game(
                school_client,
                case.organization["id"],
                case.users["owner"].id,
                dt.date(2026, 11, 22),
                team,
            )
            return game.id

        case.game_ids.append(asyncio.run(fifth()))
        case.update(now="2026-11-23T12:00:00+00:00")
        case.start()
        assert case.request("GET", case.base).status_code == 403
        assert (
            case.request(
                "PUT", case.availability, json={"enabled": True, "reason": "Not an operator"}
            ).status_code
            == 403
        )
        assert (
            case.request(
                "PUT",
                case.availability,
                actor="operator",
                json={"enabled": True, "reason": "Isolated final acceptance"},
            ).status_code
            == 200
        )
        activation = {"venue_timezone": "America/Barbados", "reason": "Synthetic admin activation"}
        for actor in ("coach", "scorer", "viewer"):
            assert (
                case.request(
                    "POST", case.base + "/activate", actor=actor, json=activation
                ).status_code
                == 403
            )
        assert case.request("POST", case.base + "/activate", json=activation).status_code == 200
        assert case.request("GET", case.base, actor="foreign").status_code == 404
        assert case.request("GET", case.base, actor="viewer").status_code == 403

        case.update(now="2026-11-24T17:00:00+00:00", fault="capture")
        game = natural_match(case, "2026-11-24")
        assert case.request("GET", case.base).json()["games_used"] == 0
        monitor = "/api/admin/team-performance/completion-recovery"
        assert case.request("GET", monitor).status_code == 403
        failed = case.request("GET", monitor, actor="operator").json()
        assert failed["counts"]["failed"] == 1 and failed["oldest_pending_at"]
        before = case.evidence()["proofs"]
        case.update(now="2026-11-24T17:15:00+00:00", fault="none")
        assert case.restart()["restarts"] == 1
        assert case.evidence()["proofs"] == before
        assert case.request("GET", case.base).json()["games_used"] == 0
        recovered = case.request(
            "POST",
            monitor + "/reconcile",
            actor="operator",
            json={"reason": "Reconcile after actual API process restart", "limit": 50},
        )
        assert recovered.status_code == 200 and recovered.json()["failed"] == 0
        assert case.request("GET", case.base).json()["games_used"] == 1
        evidence = case.evidence()
        assert evidence["trial"]["claims"] == [game]
        assert evidence["trial"]["snapshots"][0]["sources"] == case.game_ids[1:6]
        for _ in range(2):
            assert case.request("POST", f"/games/{game}/finalize").status_code == 200
        assert case.evidence()["trial"]["claims"] == [game]

        case.update(now="2027-02-22T12:00:01+00:00")
        expired = case.request("GET", case.base).json()
        assert expired["state"] == "expired" and expired["games_used"] == 1
        assert case.request("GET", case.base + "/report").status_code == 403
        free_created = case.request(
            "POST",
            f'/api/organizations/{case.organization["id"]}/matches',
            json={**_payload(case.team, case.opponent), "overs_limit": 25},
        )
        assert free_created.status_code == 201
        free = free_created.json()["game_id"]
        assert (
            case.request(
                "POST",
                f"/games/{free}/innings/start",
                json={
                    "striker_id": case.team.profile_ids[0],
                    "non_striker_id": case.team.profile_ids[1],
                    "opening_bowler_id": case.opponent.profile_ids[0],
                },
            ).status_code
            == 200
        )
        assert (
            case.request(
                "POST",
                f"/games/{free}/deliveries",
                json={
                    "striker_id": case.team.profile_ids[0],
                    "non_striker_id": case.team.profile_ids[1],
                    "bowler_id": case.opponent.profile_ids[0],
                    "runs_scored": 0,
                    "is_wicket": False,
                },
            ).status_code
            == 200
        )
        assert case.request("GET", case.base).json()["games_used"] == 1
        assert (
            case.request(
                "PUT",
                case.availability,
                actor="operator",
                json={"enabled": False, "reason": "Rollback rehearsal; synthetic trial disabled"},
            ).status_code
            == 200
        )
        assert (
            case.request("GET", f'/api/organizations/{case.organization["id"]}/teams').status_code
            == 200
        )
        assert case.downgrade_refused() == {"downgrade_refused": True, "history_preserved": True}
        assert case.evidence()["trial"]["claims"] == [game]
    finally:
        case.close()


@pytest.mark.parametrize("kind", ["school", "club"])
@pytest.mark.parametrize("change_consumed_source", [False, True])
def test_game_two_snapshot_fault_vs_changed_consumed_evidence(
    school_client, monkeypatch, kind, change_consumed_source
):
    """A broken serializer retries; changed trusted evidence must remain in review."""
    case = PilotAcceptance(school_client, monkeypatch, kind)
    try:
        case.start()
        natural_match(case, "2026-11-22")
        case.update(now="2026-11-23T12:00:00+00:00")
        assert (
            case.request(
                "PUT",
                case.availability,
                actor="operator",
                json={"enabled": True, "reason": "Synthetic classification rehearsal"},
            ).status_code
            == 200
        )
        assert (
            case.request(
                "POST",
                case.base + "/activate",
                json={"venue_timezone": "America/Barbados", "reason": "Synthetic classification"},
            ).status_code
            == 200
        )
        case.update(now="2026-11-24T17:00:00+00:00")
        first = natural_match(case, "2026-11-24")
        assert case.request("GET", case.base).json()["games_used"] == 1
        original_proofs = case.evidence()["proofs"]
        if change_consumed_source:
            metadata = case.request("GET", f"/games/{first}/team-performance-metadata").json()
            assert (
                case.request(
                    "PATCH",
                    f"/games/{first}/team-performance-metadata",
                    json={
                        "expected_revision": metadata["metadata_revision"],
                        "actual_played_date": "2026-11-25",
                        "reason": "Reproduce stale browser Game response updating consumed evidence",
                    },
                ).status_code
                == 200
            )
        case.update(now="2026-11-25T17:00:00+00:00", fault="snapshot")
        second = natural_match(case, "2026-11-25")
        monitor = "/api/admin/team-performance/completion-recovery"
        counts = case.request("GET", monitor, actor="operator").json()["counts"]
        diagnostics = case.diagnostics()
        if change_consumed_source:
            assert any(
                row["reason"] == "Previously verified Game evidence changed"
                for row in diagnostics["reviews"]
            )
        expected = "review_required" if change_consumed_source else "failed"
        assert counts[expected] == 1
        assert counts["failed" if change_consumed_source else "review_required"] == 0
        assert case.evidence()["proofs"][: len(original_proofs)] == original_proofs
        case.update(fault="none")
        recovered = case.request(
            "POST",
            monitor + "/reconcile",
            actor="operator",
            json={"reason": "Classify and retry without bypassing source review", "limit": 50},
        )
        assert recovered.status_code == 200
        evidence = case.evidence()
        if change_consumed_source:
            assert evidence["trial"]["state"] == "review_required"
            assert evidence["trial"]["claims"] == [first]
            assert case.request("GET", case.base + "/report").status_code == 403
        else:
            assert evidence["trial"]["state"] == "active"
            assert evidence["trial"]["claims"] == [first, second]
            assert len(evidence["trial"]["snapshots"]) == 2
    finally:
        case.close()


@pytest.mark.parametrize("kind", ["school", "club"])
@pytest.mark.skipif(
    os.getenv("ISSUE644_FINAL_BROWSER") != "1", reason="Opt-in real browser rehearsal"
)
def test_full_live_browser_activation_natural_scoring_recovery_and_retention(
    school_client, monkeypatch, kind
):
    case = PilotAcceptance(school_client, monkeypatch, kind)
    try:
        case.start()
        case.start_controller()
        case.run_browser()
    finally:
        case.close()
