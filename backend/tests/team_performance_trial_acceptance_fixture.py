"""Private, disposable acceptance apparatus; never imported by the application."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from backend.services import game_completion_outbox, school_team_report_service
from backend.services import organization_team_performance_trial_service as trials
from backend.sql_app import models
from backend.tests.school_test_helpers import (
    add_membership,
    create_club,
    create_school,
    register_user,
)
from backend.tests.test_organization_team_performance_trial import _make_game
from backend.tests.test_school_match_setup import _seed_team

ROOT = Path(__file__).resolve().parents[2]
API_PORT = int(os.getenv("ISSUE644_FINAL_API_PORT", "8014"))
assert API_PORT in {8014, 8015, 8024}
API = f"http://127.0.0.1:{API_PORT}"
UI_PORT = 3015 if API_PORT == 8015 else 3014
CONTROL_PORT = 8017 if API_PORT == 8015 else 8016
CONTROL = f"http://127.0.0.1:{CONTROL_PORT}"
BROWSER_DIST = ROOT / "frontend/dist" / ("club" if API_PORT == 8015 else "")
PRE_RECOVERY_REVISION = "9c05d220d8d4e2035b340cac04baafad36be52c5"


def require_disposable_database() -> None:
    url = make_url(os.environ["DATABASE_URL"])
    assert url.host in {"localhost", "127.0.0.1"} and url.username == "test"
    assert (url.database or "").startswith("issue644") or (
        os.getenv("CI") == "true" and url.database == "cricksy"
    ), "Use a named issue644 disposable database or the isolated CI service"
    assert os.getenv("PHASE7B_POSTGRES_MIGRATED_TESTS") == "1"


def install_test_controls(monkeypatch, state_file: Path) -> None:
    """Fault/clock injection only; application responses and authorization stay real."""

    def state():
        return json.loads(state_file.read_text())

    def now():
        return dt.datetime.fromisoformat(state()["now"])

    async def completion_clock(_db):
        return now()

    original_capture = trials.record_completion_events
    original_report = school_team_report_service.safe_coach_report_response

    async def capture(*args, **kwargs):
        if state()["fault"] == "capture":
            raise RuntimeError("Synthetic acceptance capture outage")
        return await original_capture(*args, **kwargs)

    def report(*args, **kwargs):
        if state()["fault"] == "snapshot":
            raise RuntimeError("Synthetic acceptance snapshot outage")
        return original_report(*args, **kwargs)

    monkeypatch.setattr(trials, "_now", now)
    monkeypatch.setattr(game_completion_outbox, "completion_time", completion_clock)
    monkeypatch.setattr(trials, "record_completion_events", capture)
    monkeypatch.setattr(school_team_report_service, "safe_coach_report_response", report)


class PilotAcceptance:
    def __init__(self, client, monkeypatch, kind):
        require_disposable_database()
        self.client = client
        self.kind = kind
        self.directory = Path(tempfile.mkdtemp(prefix=f"issue644-final-{kind}-"))
        self.directory.chmod(0o700)
        self.state_file = self.directory / "control.json"
        self.state = {"now": "2026-11-22T12:00:00+00:00", "fault": "none"}
        self.update()
        install_test_controls(monkeypatch, self.state_file)
        self.users = {
            role: register_user(client, f"final-{kind}-{role}@example.com")
            for role in ("owner", "admin", "operator", "coach", "scorer", "viewer", "foreign")
        }
        self.organization = (create_school if kind == "school" else create_club)(
            client, self.users["owner"], f"Synthetic adult {kind} final acceptance"
        )
        for role in ("admin", "coach", "scorer", "viewer"):
            add_membership(
                client, self.users["owner"], self.organization["id"], self.users[role].id, role
            )
        self.team, self.opponent, self.history = asyncio.run(self._seed())
        self.base = (
            f'/api/organizations/{self.organization["id"]}'
            f"/team-performance/teams/{self.team.id}/trial"
        )
        self.availability = (
            f'/api/organizations/{self.organization["id"]}/team-performance/trial-availability'
        )
        self.process = None
        self.log = None
        self.http = None
        self.controller = None
        self.controller_thread = None
        self.control_key = secrets.token_urlsafe(32)
        self.game_ids = list(self.history)
        self.restart_count = 0

    async def _seed(self):
        own = await _seed_team(
            self.client,
            organization_id=self.organization["id"],
            owner_user_id=self.users["owner"].id,
            name="A Synthetic adult primary XI",
        )
        other = await _seed_team(
            self.client,
            organization_id=self.organization["id"],
            owner_user_id=self.users["owner"].id,
            name="Z Synthetic adult opposition XI",
        )
        async with self.client.session_maker() as db:
            actor = await db.get(models.User, self.users["operator"].id)
            actor.is_superuser = True
            await db.commit()
            saved_team = await db.get(models.Team, own.id)
        history = []
        for day in range(18, 22):
            _, game = await _make_game(
                self.client,
                self.organization["id"],
                self.users["owner"].id,
                dt.date(2026, 11, day),
                saved_team,
            )
            history.append(game.id)
        return own, other, history

    def update(self, **changes):
        self.state.update(changes)
        temporary = self.state_file.with_suffix(".new")
        temporary.write_text(json.dumps(self.state))
        temporary.chmod(0o600)
        temporary.replace(self.state_file)
        return self.state

    def request(self, method, path, *, actor="admin", **kwargs):
        if self.http is None:
            self.http = httpx.Client(base_url=API, timeout=60)
        return self.http.request(
            method,
            path,
            headers=self.users[actor].headers,
            **kwargs,
        )

    def start(self, root=ROOT):
        assert self.process is None
        require_disposable_database()
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", API_PORT))
        env = {
            **os.environ,
            "CRICKSY_IN_MEMORY_DB": "0",
            "PYTHONPATH": str(root),
            "BACKEND_CORS_ORIGINS": f"http://127.0.0.1:{UI_PORT}",
            "CRICKSY_SIO_CORS_ORIGINS": f"http://127.0.0.1:{UI_PORT}",
        }
        if root == ROOT:
            command = [
                sys.executable,
                "-m",
                "backend.tests.team_performance_trial_acceptance_fixture",
                "--serve",
                str(self.state_file),
            ]
        else:
            command = [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(API_PORT),
                "--log-level",
                "warning",
            ]
        self.log = (self.directory / "api.log").open("ab")
        self.process = subprocess.Popen(  # noqa: S603, RUF100 - fixed isolated test server; no shell
            command, cwd=root, env=env, stdout=self.log, stderr=subprocess.STDOUT
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            assert self.process.poll() is None, f"API exited; private evidence: {self.directory}"
            try:
                if httpx.get(API + "/health", timeout=1).status_code == 200:
                    return self.process.pid
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise AssertionError(f"API startup timed out; private evidence: {self.directory}")

    def stop(self):
        if self.http is not None:
            self.http.close()
            self.http = None
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
            self.process = None
        if self.log is not None:
            self.log.close()
            self.log = None

    def restart(self):
        previous = self.process.pid
        self.stop()
        current = self.start()
        self.restart_count += 1
        assert current != previous
        return {"previous_pid": previous, "pid": current, "restarts": self.restart_count}

    def renew_sessions(self):
        """Exercise normal sign-in again; never extend or bypass production JWT expiry."""
        for role, user in self.users.items():
            response = httpx.post(
                API + "/auth/login",
                data={"username": user.email, "password": "secret123"},
                timeout=30,
            )
            assert response.status_code == 200
            self.users[role] = replace(user, token=response.json()["access_token"])
        return {"tokens": {role: user.token for role, user in self.users.items()}}

    async def _evidence(self):
        async with self.client.session_maker() as db:
            trial = await db.scalar(
                select(models.TeamPerformanceTrial).where(
                    models.TeamPerformanceTrial.organization_id == self.organization["id"],
                    models.TeamPerformanceTrial.team_id == self.team.id,
                )
            )
            proofs = (
                await db.scalars(
                    select(models.GameCompletionEvidence)
                    .where(models.GameCompletionEvidence.game_id.in_(self.game_ids))
                    .order_by(
                        models.GameCompletionEvidence.occurred_at, models.GameCompletionEvidence.id
                    )
                )
            ).all()
            result = {
                "proofs": [
                    {
                        "id": row.id,
                        "game": row.game_id,
                        "at": row.occurred_at.isoformat(),
                        "fingerprint": row.evidence["ledger_digest"],
                    }
                    for row in proofs
                ],
                "pilot_grants": await db.scalar(
                    select(func.count()).select_from(models.OrganizationTeamPerformanceGrant)
                ),
                "restarts": self.restart_count,
                "trial": None,
            }
            if trial is not None:
                claims = (
                    await db.scalars(
                        select(models.TeamPerformanceTrialConsumption)
                        .join(models.TeamPerformanceTrialCompletion)
                        .where(models.TeamPerformanceTrialConsumption.trial_id == trial.id)
                        .order_by(models.TeamPerformanceTrialCompletion.completed_at)
                    )
                ).all()
                snapshots = (
                    await db.scalars(
                        select(models.TeamPerformanceTrialSnapshot)
                        .where(models.TeamPerformanceTrialSnapshot.trial_id == trial.id)
                        .order_by(models.TeamPerformanceTrialSnapshot.ordinal)
                    )
                ).all()
                result["trial"] = {
                    "state": trial.state,
                    "activated_by_admin": trial.activated_by_user_id == self.users["admin"].id,
                    "venue_timezone": trial.venue_timezone,
                    "activation_local_date": trial.activation_local_date.isoformat(),
                    "activated_at": trial.activated_at.isoformat(),
                    "expires_at": trial.expires_at.isoformat(),
                    "report_access_until": (
                        trial.report_access_until.isoformat() if trial.report_access_until else None
                    ),
                    "prerequisites": [source["game_id"] for source in trial.prerequisite_sources],
                    "claims": [row.game_id for row in claims],
                    "snapshots": [
                        {
                            "ordinal": row.ordinal,
                            "sources": [source["game_id"] for source in row.sources],
                            "hash": hashlib.sha256(
                                json.dumps(row.report, sort_keys=True).encode()
                            ).hexdigest(),
                        }
                        for row in snapshots
                    ],
                }
            return result

    def evidence(self):
        return asyncio.run(self._evidence())

    def checkpoint(self, game_id, *, full_second=False):
        async def inspect():
            async with self.client.session_maker() as db:
                game = await db.get(models.Game, game_id)
                assert game is not None and game.status == models.GameStatus.completed
                assert game.team_a["school_source"]["team_id"] == self.team.id
                assert (
                    game.original_overs_limit == 25
                    and game.original_format_trust_state == "setup_capture"
                )
                assert (
                    game.actual_played_date is not None
                    and game.played_date_trust_state == "confirmed"
                )
                legal = {1: 0, 2: 0}
                for row in game.deliveries:
                    if row.get("extra") not in {"wd", "nb"}:
                        legal[int(row["inning"])] += 1
                assert legal == {1: 150, 2: 150 if full_second else 1}, legal
                assert game.result
                return {"legal_balls": legal, "completed": True}

        result = asyncio.run(inspect())
        if game_id not in self.game_ids:
            self.game_ids.append(game_id)
        return result

    def diagnostics(self):
        """Private, read-only synthetic evidence for browser failures."""

        async def inspect():
            async with self.client.session_maker() as db:
                games = (await db.scalars(select(models.Game))).all()
                dispatches = (await db.scalars(select(models.GameCompletionDispatch))).all()
                reviews = (
                    await db.scalars(
                        select(models.TeamPerformanceTrialEvent).where(
                            models.TeamPerformanceTrialEvent.kind == "review"
                        )
                    )
                ).all()
                return {
                    "games": [
                        {
                            "id": game.id,
                            "state": game.status.value,
                            "inning": game.current_inning,
                            "overs": game.overs_completed,
                            "balls": game.balls_this_over,
                            "date": str(game.actual_played_date),
                            "revision": game.team_performance_metadata_revision,
                            "bowler_selected": bool(game.current_bowler_id),
                        }
                        for game in games
                    ],
                    "dispatches": [
                        {
                            "proof": row.evidence_id,
                            "state": row.state,
                            "attempts": row.attempts,
                            "error": row.error_code,
                        }
                        for row in dispatches
                    ],
                    "reviews": [{"game": row.game_id, "reason": row.reason} for row in reviews],
                    "evidence": await self._evidence(),
                }

        result = asyncio.run(inspect())
        (self.directory / "diagnostics.json").write_text(json.dumps(result, default=str))
        return result

    def downgrade_refused(self):
        before = self.evidence()
        self.stop()
        result = subprocess.run(  # noqa: S603, RUF100 - fixed downgrade against guarded disposable DB
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "backend/alembic.ini",
                "downgrade",
                "20261018030000",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode != 0
        assert (
            "Cannot downgrade with completion evidence or recovery audit history"
            in result.stderr + result.stdout
        )
        assert self.evidence() == before
        self.start()
        return {"downgrade_refused": True, "history_preserved": True}

    def begin_rollback(self):
        root = Path(os.environ["ISSUE644_ROLLBACK_ROOT"]).resolve()
        assert root.is_relative_to(Path("/workspace")) and root != ROOT
        git = shutil.which("git")
        assert git is not None
        revision = subprocess.run(  # noqa: S603, RUF100 - read-only Git command in configured fixture checkout
            [git, "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        assert revision == PRE_RECOVERY_REVISION
        assert self.request("GET", self.base).status_code == 403
        before = self.evidence()
        self.stop()
        self.start(root)
        assert self.evidence() == before
        return {"revision": revision, "history_preserved": True}

    def start_controller(self):
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                if not hmac.compare_digest(
                    self.headers.get("X-Acceptance-Key", ""), case.control_key
                ):
                    self.send_error(403)
                    return
                try:
                    body = json.loads(
                        self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}"
                    )
                    actions = {
                        "/state": lambda: case.update(**body),
                        "/restart": case.restart,
                        "/sessions": case.renew_sessions,
                        "/evidence": case.evidence,
                        "/diagnostics": case.diagnostics,
                        "/checkpoint": lambda: case.checkpoint(**body),
                        "/downgrade": case.downgrade_refused,
                        "/rollback": case.begin_rollback,
                    }
                    response = actions[self.path]()
                    payload = json.dumps(response).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except Exception:
                    self.send_error(500, "Acceptance control failed; inspect private test evidence")

        self.controller = ThreadingHTTPServer(("127.0.0.1", CONTROL_PORT), Handler)
        self.controller_thread = threading.Thread(target=self.controller.serve_forever, daemon=True)
        self.controller_thread.start()

    def run_browser(self):
        assert API_PORT in {8014, 8015}, "Use a separate matching browser build for each API"
        docker = shutil.which("docker")
        assert docker and (BROWSER_DIST / "index.html").exists()
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", UI_PORT))
        env = {
            **os.environ,
            "CYPRESS_trialFinal": json.dumps(
                {
                    "kind": self.kind,
                    "diagnostics": os.getenv("ISSUE644_BROWSER_DIAGNOSTICS") == "1",
                    "api": API,
                    "organization": self.organization["id"],
                    "team": self.team.id,
                    "opponent": self.opponent.id,
                    "tokens": {role: user.token for role, user in self.users.items()},
                    "control": CONTROL,
                    "controlKey": self.control_key,
                    "history": self.history,
                }
            ),
        }
        container_name = f"issue644-final-{self.kind}-{self.directory.name.rsplit('-', 1)[1]}"
        xvfb = (
            "Xvfb :98 -screen 0 1280x720x24 -nolisten tcp "
            ">/tmp/issue644-final-xvfb.log 2>&1 & "
            "xvfb_pid=$!; export DISPLAY=:98; "
            if self.kind == "club"
            else ""
        )
        cleanup = (
            "trap 'kill $preview_pid $xvfb_pid 2>/dev/null || true' EXIT; "
            if self.kind == "club"
            else "trap 'kill $preview_pid 2>/dev/null || true' EXIT; "
        )
        command = [
            docker,
            "run",
            "--name",
            container_name,
            "--rm",
            "--network",
            "host",
            "--entrypoint",
            "bash",
            "-e",
            "CYPRESS_trialFinal",
            "-v",
            "/workspace:/workspace",
            "-w",
            str(ROOT / "frontend"),
            "cypress/included:15.8.1",
            "-lc",
            f"{xvfb}npm run preview -- --host 127.0.0.1 --port {UI_PORT} --strictPort "
            f"--outDir {shlex.quote(str(BROWSER_DIST))} >/tmp/issue644-final-preview.log 2>&1 & "
            f"preview_pid=$!; {cleanup}"
            "npx cypress run --config-file cypress.config.mjs "
            f"--config baseUrl=http://127.0.0.1:{UI_PORT},experimentalMemoryManagement=true,numTestsKeptInMemory=0 "
            "--spec cypress/e2e/school_club_trial_final_acceptance.cy.ts",
        ]
        try:
            result = subprocess.run(  # noqa: S603, RUF100 - fixed isolated Cypress runner; synthetic auth only
                command, env=env, capture_output=True, text=True, timeout=7200
            )
        finally:
            subprocess.run(  # noqa: S603, RUF100 - remove only this fixture's uniquely named container
                [docker, "rm", "--force", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        self.diagnostics()
        log = self.directory / "browser.log"
        log.write_text(result.stdout + result.stderr)
        log.chmod(0o600)
        print(f"Private {self.kind} final browser evidence: {self.directory}")
        assert result.returncode == 0, f"Live browser failed; inspect {log}"

    def close(self):
        self.stop()
        if self.controller is not None:
            self.controller.shutdown()
            self.controller.server_close()
            self.controller_thread.join(timeout=10)


def serve(state_file):
    require_disposable_database()
    from backend.main import app

    patch = pytest.MonkeyPatch()
    install_test_controls(patch, state_file)
    uvicorn.run(app, host="127.0.0.1", port=API_PORT, log_level="warning")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", required=True, type=Path)
    serve(parser.parse_args().serve)
