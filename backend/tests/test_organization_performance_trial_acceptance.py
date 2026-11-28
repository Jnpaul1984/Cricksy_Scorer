"""Nonproduction rehearsal: real PostgreSQL, HTTP routes and committed scoring."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import subprocess
import shutil
import tempfile
import threading
from pathlib import Path

import pytest
import uvicorn
from sqlalchemy import select

from backend.services import organization_team_performance_trial_service as trials
from backend.sql_app import models
from backend.tests.school_test_helpers import (
    add_membership,
    create_club,
    create_school,
    register_user,
)
from backend.tests.test_organization_team_performance_trial import _make_game


def _live_browser(owner, org_id, kind):
    """Opt-in browser uses the same synthetic HTTP server, with no API stubs."""
    from backend.main import fastapi_app

    server = uvicorn.Server(
        uvicorn.Config(fastapi_app, host="127.0.0.1", port=8014, lifespan="off", log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    import time

    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise AssertionError("Synthetic browser API did not start")
        time.sleep(0.05)
    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "CYPRESS_trialLive": json.dumps(
            {"token": owner.token, "organization": org_id, "kind": kind}
        ),
    }
    try:
        result = subprocess.run(  # noqa: S603 - fixed synthetic-test command; no shell interpolation
            [
                shutil.which("docker") or "/usr/bin/docker",
                "run",
                "--rm",
                "--network",
                "host",
                "--entrypoint",
                "bash",
                "-e",
                "CYPRESS_trialLive",
                "-v",
                "/workspace:/workspace",
                "-w",
                str(root / "frontend"),
                "cypress/included:15.8.1",
                "-lc",
                "npm run preview -- --host 127.0.0.1 --port 3000 >/tmp/issue644-preview.log 2>&1 & "
                "preview_pid=$!; sleep 3; npx cypress run --config-file cypress.config.mjs "
                "--spec cypress/e2e/school_club_team_performance.cy.ts; "
                "browser_result=$?; kill $preview_pid; exit $browser_result",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )
        evidence_dir = Path(tempfile.mkdtemp(prefix="issue644-browser-"))
        (evidence_dir / f"{kind}.log").write_text(result.stdout + result.stderr)
        print(f"Synthetic browser evidence directory: {evidence_dir}")
        assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-1000:]
    finally:
        server.should_exit = True
        thread.join(timeout=15)


pytestmark = pytest.mark.skipif(
    os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") != "1",
    reason="Acceptance requires disposable Alembic-migrated PostgreSQL",
)


@pytest.mark.parametrize("kind", ["school", "club"])
@pytest.mark.parametrize("fault", ["none", "snapshot", "capture"])
def test_committed_scoring_trial_journey(school_client, monkeypatch, kind, fault):
    owner = register_user(school_client, f"adult-{kind}-{fault}@example.com")
    operator = register_user(school_client, f"operator-{kind}-{fault}@example.com")
    coach = register_user(school_client, f"coach-{kind}-{fault}@example.com")
    viewer = register_user(school_client, f"viewer-{kind}-{fault}@example.com")
    outsider = register_user(school_client, f"outsider-{kind}-{fault}@example.com")
    org = (create_school if kind == "school" else create_club)(
        school_client, owner, "Synthetic adult XI"
    )
    org_id = org["id"]
    add_membership(school_client, owner, org_id, coach.id, "coach")
    add_membership(school_client, owner, org_id, viewer.id, "viewer")
    clock = {"now": dt.datetime(2026, 11, 28, 12, tzinfo=dt.UTC)}
    monkeypatch.setattr(trials, "_now", lambda: clock["now"])

    async def seed():
        team = None
        games = []
        for day in range(18, 22):
            team, game = await _make_game(
                school_client, org_id, owner.id, dt.date(2026, 11, day), team
            )
            games.append(game.id)
        async with school_client.session_maker() as db:
            actor = await db.get(models.User, operator.id)
            actor.is_superuser = True
            await db.commit()
        return team, games

    team, games = asyncio.run(seed())
    base = f"/api/organizations/{org_id}/team-performance/teams/{team.id}/trial"
    availability = f"/api/organizations/{org_id}/team-performance/trial-availability"
    command = {"venue_timezone": "America/Barbados", "reason": "Synthetic acceptance only"}
    assert school_client.get(base, headers=owner.headers).status_code == 403
    assert (
        school_client.put(
            availability, headers=owner.headers, json={"enabled": True, "reason": "denied"}
        ).status_code
        == 403
    )
    assert (
        school_client.put(
            availability,
            headers=operator.headers,
            json={"enabled": True, "reason": "isolated synthetic rehearsal"},
        ).status_code
        == 200
    )
    assert (
        school_client.post(base + "/activate", headers=owner.headers, json=command).status_code
        == 409
    )
    _, fifth = asyncio.run(_make_game(school_client, org_id, owner.id, dt.date(2026, 11, 22), team))
    games.append(fifth.id)
    assert (
        school_client.post(base + "/activate", headers=coach.headers, json=command).status_code
        == 403
    )
    assert (
        school_client.post(base + "/activate", headers=owner.headers, json=command).status_code
        == 200
    )
    assert school_client.get(base, headers=viewer.headers).status_code == 403
    assert school_client.get(base, headers=outsider.headers).status_code == 404
    # Trial availability never creates the independent pilot grant.
    assert (
        school_client.get(
            base.removesuffix("/trial") + "/coach-report?as_of_date=2026-12-01",
            headers=owner.headers,
        ).status_code
        == 403
    )

    original_capture = trials.record_completion_events
    from backend.services import school_team_report_service

    original_snapshot = school_team_report_service.safe_coach_report_response

    for ordinal, day in enumerate((28, 29, 30), 1):
        clock["now"] = dt.datetime(2026, 11, day, 17, tzinfo=dt.UTC)

        async def prepare():
            _, game = await _make_game(school_client, org_id, owner.id, clock["now"].date(), team)
            async with school_client.session_maker() as db:
                saved = await db.get(models.Game, game.id)
                saved.status = models.GameStatus.started
                saved.deliveries = [row for row in saved.deliveries if not row.get("is_wicket")]
                saved.team_a = {**saved.team_a, "name": "Synthetic adult A"}
                saved.team_b = {**saved.team_b, "name": "Synthetic adult B"}
                saved.current_inning = 2
                saved.batting_team_name = saved.team_b["name"]
                saved.bowling_team_name = saved.team_a["name"]
                await db.commit()
            return game

        game = asyncio.run(prepare())
        games.append(game.id)
        if ordinal == 1 and fault != "none":

            def fail_snapshot(*args, **kwargs):
                raise RuntimeError("Synthetic snapshot failure")

            async def fail_capture(*args, **kwargs):
                raise RuntimeError("Synthetic completion capture outage")

            if fault == "snapshot":
                monkeypatch.setattr(
                    school_team_report_service, "safe_coach_report_response", fail_snapshot
                )
            else:
                monkeypatch.setattr(trials, "record_completion_events", fail_capture)

        async def scoring_ids(game_id):
            async with school_client.session_maker() as db:
                saved = await db.get(models.Game, game_id)
                return saved.team_b["playing_xi"], saved.team_a["playing_xi"]

        batters, bowlers = asyncio.run(scoring_ids(game.id))
        scored = school_client.post(
            f"/games/{game.id}/deliveries",
            headers=owner.headers,
            json={
                "striker_id": batters[0],
                "non_striker_id": batters[1],
                "bowler_id": bowlers[0],
                "runs_scored": 0,
                "is_wicket": False,
            },
        )
        assert scored.status_code == 200, scored.text
        response = school_client.post(
            f"/games/{game.id}/results",
            headers=owner.headers,
            json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
        )
        assert response.status_code == 201, response.text
        assert (
            school_client.get(f"/games/{game.id}/results", headers=owner.headers).status_code == 200
        )
        if ordinal == 1 and fault != "none":
            monkeypatch.setattr(trials, "record_completion_events", original_capture)
            monkeypatch.setattr(
                school_team_report_service, "safe_coach_report_response", original_snapshot
            )
            assert school_client.get(base, headers=owner.headers).json()["games_used"] == 0
            recovered = school_client.post(
                base + f"/verify?game_id={game.id}", headers=owner.headers
            )
            assert recovered.status_code == 200, recovered.text
            if fault == "capture":
                assert recovered.json() == {"verified": False}
                assert (
                    school_client.get(base, headers=owner.headers).json()["state"]
                    == "review_required"
                )
                return  # Observed recovery gap: no trusted event can be reconstructed.
            assert recovered.json() == {"verified": True}
        status = school_client.get(base, headers=owner.headers).json()
        assert status["games_used"] == ordinal, status
        # Repeating the actual completion API must not charge again.
        assert (
            school_client.post(
                f"/games/{game.id}/results",
                headers=owner.headers,
                json={"match_id": game.id, "team_a_score": 20, "team_b_score": 10},
            ).status_code
            == 201
        )
        assert school_client.get(base, headers=owner.headers).json()["games_used"] == ordinal
        report = school_client.get(base + "/report", headers=coach.headers)
        assert report.status_code == 200, report.text
        assert report.json()["sample_size"] == 5

        async def inspect(ordinal):
            trial = None
            async with school_client.session_maker() as db:
                trial = await db.scalar(
                    select(models.TeamPerformanceTrial).where(
                        models.TeamPerformanceTrial.team_id == team.id
                    )
                )
                snapshot = await db.scalar(
                    select(models.TeamPerformanceTrialSnapshot).where(
                        models.TeamPerformanceTrialSnapshot.trial_id == trial.id,
                        models.TeamPerformanceTrialSnapshot.ordinal == ordinal,
                    )
                )
                assert [source["game_id"] for source in snapshot.sources] == games[
                    ordinal : ordinal + 5
                ]

        asyncio.run(inspect(ordinal))
    assert school_client.get(base, headers=owner.headers).json()["state"] == "exhausted"
    if fault == "none" and os.getenv("ISSUE644_BROWSER") == "1":
        _live_browser(owner, org_id, kind)
    # A fourth Game and Free statistics remain usable after exhaustion/revocation.
    clock["now"] += dt.timedelta(days=14)
    assert school_client.get(base + "/report", headers=owner.headers).status_code == 403
    assert (
        school_client.get(f"/api/organizations/{org_id}/teams", headers=owner.headers).status_code
        == 200
    )
    assert (
        school_client.put(
            availability,
            headers=operator.headers,
            json={"enabled": False, "reason": "rehearsal closed"},
        ).status_code
        == 200
    )
    assert school_client.get(base, headers=owner.headers).status_code == 403

    clock["now"] += dt.timedelta(days=91)
    extra = asyncio.run(prepare())
    free_result = school_client.post(
        f"/games/{extra.id}/results",
        headers=owner.headers,
        json={"match_id": extra.id, "team_a_score": 20, "team_b_score": 10},
    )
    assert free_result.status_code == 201, free_result.text
    assert school_client.get(f"/games/{extra.id}/results", headers=owner.headers).status_code == 200
    assert (
        school_client.get(
            f"/api/organizations/{org_id}/statistics/teams", headers=owner.headers
        ).status_code
        == 200
    )
