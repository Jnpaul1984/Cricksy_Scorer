"""Minimal immutable completion evidence committed with the organization Game.

Trial eligibility and premium calculations deliberately run only after this commit.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid

from backend.sql_app import models
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def completion_time(db: AsyncSession) -> dt.datetime:
    if db.get_bind().dialect.name == "postgresql":
        return await db.scalar(select(func.clock_timestamp()))
    return dt.datetime.now(dt.UTC)


def completion_scopes(game: models.Game) -> list[dict[str, str]]:
    scopes = set()
    for side in (game.team_a, game.team_b):
        source = side.get("school_source") if isinstance(side, dict) else None
        if isinstance(source, dict):
            org, team = source.get("organization_id"), source.get("team_id")
            if isinstance(org, str) and org and isinstance(team, str) and team:
                scopes.add((org, team))
    return [{"organization_id": org, "team_id": team} for org, team in sorted(scopes)]


def attribution_digest(game: models.Game) -> str:
    payload = json.dumps([game.team_a, game.team_b], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


async def capture_game_completion(db: AsyncSession, game: models.Game) -> None:
    """Mandatory core evidence: an error must roll back the completion transaction.

    Lock the persisted Game before inspecting its prior state. Never backfill a
    Game that is already completed, and never replace first-completion evidence.
    """
    if game.status != models.GameStatus.completed or game.match_purpose != "official":
        return
    scopes = completion_scopes(game)
    if not scopes:
        return
    with db.no_autoflush:
        prior = await db.scalar(
            select(models.Game.status)
            .where(
                models.Game.id == game.id,
            )
            .with_for_update()
        )
        if prior is None or prior == models.GameStatus.completed:
            return
        existing = await db.scalar(
            select(models.GameCompletionEvidence.id).where(
                models.GameCompletionEvidence.game_id == game.id,
            )
        )
        if existing is not None:
            return
        # Serialize core evidence with activation/availability controls and other
        # completions in the same organization. Locks order work, never IDs as chronology.
        organizations = (
            await db.execute(
                select(
                    models.Organization.id,
                    models.Organization.status,
                )
                .where(models.Organization.id.in_({scope["organization_id"] for scope in scopes}))
                .order_by(models.Organization.id)
                .with_for_update()
            )
        ).all()
        teams = (
            await db.execute(
                select(
                    models.Team.id,
                    models.Team.organization_id,
                    models.Team.status,
                )
                .where(models.Team.id.in_({scope["team_id"] for scope in scopes}))
                .order_by(models.Team.id)
                .with_for_update()
            )
        ).all()
        org_states = {row.id: row.status for row in organizations}
        team_states = {(row.organization_id, row.id): row.status for row in teams}
        scope_status = [
            {
                **scope,
                "organization_status": org_states.get(scope["organization_id"]),
                "team_status": team_states.get((scope["organization_id"], scope["team_id"])),
            }
            for scope in scopes
        ]
        occurred_at = await completion_time(db)
    payload = json.dumps(game.deliveries, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(payload).hexdigest() if len(payload) <= 5 * 1024 * 1024 else None
    evidence_id = str(uuid.uuid4())
    db.add(
        models.GameCompletionEvidence(
            id=evidence_id,
            game_id=game.id,
            occurred_at=occurred_at,
            scopes=scopes,
            evidence={
                "played_date": game.actual_played_date.isoformat()
                if game.actual_played_date
                else None,
                "played_date_trust_state": game.played_date_trust_state,
                "metadata_revision": game.team_performance_metadata_revision,
                "ledger_digest": digest,
                "attribution_digest": attribution_digest(game),
                "scope_status": scope_status,
                "status": "completed",
                "original_overs_limit": game.original_overs_limit,
            },
        )
    )
    await db.flush()
    db.add(models.GameCompletionDispatch(evidence_id=evidence_id, state="pending", attempts=0))


def completion_scope_clause(organization_id: str, team_id: str):
    from sqlalchemy import and_, or_

    scopes = models.GameCompletionEvidence.scopes
    # At most two distinct frozen sides are recorded by capture_game_completion.
    return or_(
        *(
            and_(
                scopes[index]["organization_id"].as_string() == organization_id,
                scopes[index]["team_id"].as_string() == team_id,
            )
            for index in (0, 1)
        )
    )
