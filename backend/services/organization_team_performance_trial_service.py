"""Default-off, tenant-scoped three-Game trial with immutable audited consumption."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.services import game_completion_outbox
from backend.services import team_performance_recovery_operations as recovery_operations
from backend.services.organization_service import (
    OrganizationServiceError,
    get_organization_for_member,
)
from backend.services.organization_team_performance_access import TeamPerformanceAccessError
from backend.services.school_team_readiness_service import SelectedReadinessSource
from backend.sql_app import models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

READ_ROLES = frozenset({"owner", "admin", "coach"})
ACTIVATION_ROLES = frozenset({"owner", "admin"})
TRIAL_DAYS = 90
REPORT_DAYS = 14


class TrialTransitionError(ValueError):
    """Safe trial-only policy conflict; Free match completion must ignore it."""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _utc(value: dt.datetime) -> dt.datetime:
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


def _reason(reason: str) -> str:
    value = reason.strip()
    if not 1 <= len(value) <= 2000:
        raise TrialTransitionError("An audit reason of 1 to 2000 characters is required")
    return value


def _digest(deliveries: object) -> str | None:
    if not isinstance(deliveries, list):
        return None
    from backend.services.school_team_readiness_service import MAX_DELIVERY_PAYLOAD_BYTES

    payload = json.dumps(deliveries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_DELIVERY_PAYLOAD_BYTES:
        return None
    return hashlib.sha256(payload).hexdigest()


def _source_dict(source: SelectedReadinessSource) -> dict[str, object]:
    return {
        "game_id": source.game_id,
        "played_date": source.played_date.isoformat(),
        "metadata_revision": source.metadata_revision,
        "ledger_digest": source.ledger_digest,
    }


async def _operator(db: AsyncSession, user_id: str) -> models.User:
    user = await db.scalar(
        select(models.User).where(
            models.User.id == user_id,
            models.User.is_active.is_(True),
            models.User.is_superuser.is_(True),
        )
    )
    if user is None or not user.is_superuser:
        raise TeamPerformanceAccessError(403, "Trial management is unavailable")
    return user


async def _staff(
    db: AsyncSession,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
    *,
    roles: frozenset[str],
) -> models.Team:
    active = await db.scalar(
        select(models.User.id).where(
            models.User.id == actor_user_id, models.User.is_active.is_(True)
        )
    )
    if active is None:
        raise TeamPerformanceAccessError(404, "Organization not found")
    try:
        organization, membership = await get_organization_for_member(
            db, organization_id=organization_id, user_id=actor_user_id
        )
    except OrganizationServiceError as exc:
        raise TeamPerformanceAccessError(404, "Organization not found") from exc
    if organization.organization_type not in {"school", "club"} or membership.role not in roles:
        raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
    team = await db.scalar(
        select(models.Team).where(
            models.Team.id == team_id, models.Team.organization_id == organization_id
        )
    )
    if team is None:
        raise TeamPerformanceAccessError(404, "Team not found")
    if team.status != "active":
        raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
    return team


async def _availability(
    db: AsyncSession, organization_id: str
) -> models.TeamPerformanceTrialAvailability:
    available = await db.scalar(
        select(models.TeamPerformanceTrialAvailability).where(
            models.TeamPerformanceTrialAvailability.organization_id == organization_id,
            models.TeamPerformanceTrialAvailability.status == "enabled",
        )
    )
    if available is None:
        raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
    return available


async def require_trial_scope(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
    mode: Literal["trial_activation", "trial_report", "trial_system"],
) -> models.Team:
    """Separate trial authority; existing pilot grant checks remain unchanged."""
    if mode == "trial_system":
        team = await db.scalar(
            select(models.Team).where(
                models.Team.id == team_id,
                models.Team.organization_id == organization_id,
                models.Team.status == "active",
            )
        )
        if team is None:
            raise TeamPerformanceAccessError(404, "Team not found")
        await _availability(db, organization_id)
        return team
    team = await _staff(
        db,
        organization_id,
        team_id,
        actor_user_id,
        roles=ACTIVATION_ROLES if mode == "trial_activation" else READ_ROLES,
    )
    await _availability(db, organization_id)
    if mode != "trial_activation":
        trial = await db.scalar(
            select(models.TeamPerformanceTrial).where(
                models.TeamPerformanceTrial.organization_id == organization_id,
                models.TeamPerformanceTrial.team_id == team_id,
            )
        )
        now = _now()
        if trial is None or trial.state in {"revoked", "review_required"}:
            raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
        if trial.state == "active" and now >= _utc(trial.expires_at):
            raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
        if trial.state == "exhausted" and (
            trial.report_access_until is None or now >= _utc(trial.report_access_until)
        ):
            raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
        if trial.state not in {"active", "exhausted"}:
            raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
    return team


async def set_trial_availability(
    db: AsyncSession,
    *,
    organization_id: str,
    operator_user_id: str,
    enabled: bool,
    reason: str,
) -> models.TeamPerformanceTrialAvailability:
    await _operator(db, operator_user_id)
    audit_reason = _reason(reason)
    organization = await db.scalar(
        select(models.Organization)
        .where(
            models.Organization.id == organization_id,
            models.Organization.organization_type.in_({"school", "club"}),
        )
        .with_for_update()
    )
    if organization is None:
        raise TrialTransitionError("School/Club organization not found")
    row = await db.scalar(
        select(models.TeamPerformanceTrialAvailability)
        .where(models.TeamPerformanceTrialAvailability.organization_id == organization_id)
        .with_for_update()
    )
    status = "enabled" if enabled else "revoked"
    if row is not None and row.status == status:
        return row
    now = await game_completion_outbox.completion_time(db)
    if row is None:
        row = models.TeamPerformanceTrialAvailability(
            organization_id=organization_id,
            status=status,
            changed_by_user_id=operator_user_id,
            changed_at=now,
        )
        db.add(row)
    else:
        row.status = status
        row.changed_by_user_id = operator_user_id
        row.changed_at = now
    db.add(
        models.TeamPerformanceTrialAvailabilityEvent(
            organization_id=organization_id,
            status=status,
            actor_user_id=operator_user_id,
            reason=audit_reason,
            recorded_at=now,
        )
    )
    await db.flush()
    return row


async def activate_trial(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
    venue_timezone: str,
    reason: str,
) -> models.TeamPerformanceTrial:
    await require_trial_scope(
        db,
        organization_id=organization_id,
        team_id=team_id,
        actor_user_id=actor_user_id,
        mode="trial_activation",
    )
    audit_reason = _reason(reason)
    try:
        zone = ZoneInfo(venue_timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise TrialTransitionError("A valid IANA venue timezone is required") from exc
    await db.execute(
        select(models.Organization.id)
        .where(
            models.Organization.id == organization_id,
        )
        .with_for_update()
    )
    # Lock the Team row to serialize first activation before the unique constraint.
    team = await db.scalar(
        select(models.Team)
        .where(models.Team.id == team_id, models.Team.organization_id == organization_id)
        .with_for_update()
    )
    if team is None or team.status != "active":
        raise TeamPerformanceAccessError(404, "Team not found")
    now = await game_completion_outbox.completion_time(db)
    local_date = now.astimezone(zone).date()
    from backend.services.school_team_readiness_service import (
        TeamReadinessRequest,
        evaluate_team_match_readiness,
    )

    readiness = await evaluate_team_match_readiness(
        db,
        TeamReadinessRequest(
            actor_user_id,
            organization_id,
            team_id,
            local_date,
            access_mode="trial_activation",
        ),
    )
    if readiness.state != "ready" or len(readiness.selected_sources) != 5:
        raise TrialTransitionError("Five verified prior matches are required")
    existing = await db.scalar(
        select(models.TeamPerformanceTrial.id).where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
    )
    if existing is not None:
        raise TrialTransitionError("This Team has already had a trial")
    trial = models.TeamPerformanceTrial(
        organization_id=organization_id,
        team_id=team_id,
        policy_version=1,
        state="active",
        activated_by_user_id=actor_user_id,
        activated_at=now,
        venue_timezone=zone.key,
        activation_local_date=local_date,
        expires_at=now + dt.timedelta(days=TRIAL_DAYS),
        prerequisite_sources=[
            _source_dict(source) for source in reversed(readiness.selected_sources)
        ],
    )
    db.add(trial)
    await db.flush()
    db.add(
        models.TeamPerformanceTrialEvent(
            trial_id=trial.id,
            kind="activated",
            event_key="activation",
            actor_user_id=actor_user_id,
            reason=audit_reason,
            evidence={
                "timezone": zone.key,
                "local_date": local_date.isoformat(),
                "prerequisites": trial.prerequisite_sources,
            },
            recorded_at=now,
        )
    )
    await db.flush()
    return trial


async def _current_source(
    db: AsyncSession,
    trial: models.TeamPerformanceTrial,
    game_id: str,
) -> dict[str, object] | None:
    """Apply the exact conservative readiness evidence rule to one Game."""
    from backend.services.school_team_readiness_service import _source, _validate_game_ledger

    game = await db.scalar(
        select(models.Game)
        .where(models.Game.id == game_id)
        .execution_options(populate_existing=True)
    )
    if (
        game is None
        or game.status != models.GameStatus.completed
        or game.match_purpose != "official"
    ):
        return None
    proof = await db.scalar(
        select(models.GameCompletionEvidence).where(
            models.GameCompletionEvidence.game_id == game_id,
        )
    )
    if proof is not None and proof.evidence.get(
        "attribution_digest"
    ) != game_completion_outbox.attribution_digest(game):
        return None
    if game.match_type != "limited" or game.days_limit is not None or game.match_rules is not None:
        return None
    if (
        game.original_overs_limit != 25
        or game.original_format_trust_state not in {"setup_capture", "staff_corrected"}
        or game.original_format_source not in {"school_match_setup", "staff_correction"}
        or game.played_date_trust_state != "confirmed"
        or game.played_date_source != "staff_confirmed"
        or game.actual_played_date is None
    ):
        return None
    if _digest(game.deliveries) is None:
        return None
    ids = {
        team_id
        for side in (game.team_a, game.team_b)
        for org_id, team_id in [_source(side)]
        if org_id == trial.organization_id and team_id is not None
    }
    known = set(
        (
            await db.scalars(
                select(models.Team.id).where(
                    models.Team.organization_id == trial.organization_id, models.Team.id.in_(ids)
                )
            )
        ).all()
    )
    error, digest = await _validate_game_ledger(
        game,
        game.deliveries,
        organization_id=trial.organization_id,
        team_id=trial.team_id,
        existing_team_ids=known,
    )
    if error is not None or digest is None:
        return None
    return {
        "game_id": game.id,
        "played_date": game.actual_played_date.isoformat(),
        "metadata_revision": game.team_performance_metadata_revision,
        "ledger_digest": digest,
    }


async def _valid_consumptions(
    db: AsyncSession,
    trial_id: str,
) -> list[models.TeamPerformanceTrialConsumption]:
    rows = (
        await db.scalars(
            select(models.TeamPerformanceTrialConsumption)
            .join(
                models.TeamPerformanceTrialCompletion,
                models.TeamPerformanceTrialCompletion.id
                == models.TeamPerformanceTrialConsumption.completion_event_id,
            )
            .where(models.TeamPerformanceTrialConsumption.trial_id == trial_id)
            .order_by(
                models.TeamPerformanceTrialCompletion.completed_at,
                models.TeamPerformanceTrialConsumption.id,
            )
        )
    ).all()
    reversed_games = set(
        (
            await db.scalars(
                select(models.TeamPerformanceTrialEvent.game_id).where(
                    models.TeamPerformanceTrialEvent.trial_id == trial_id,
                    models.TeamPerformanceTrialEvent.kind == "reversed",
                )
            )
        ).all()
    )
    return [row for row in rows if row.game_id not in reversed_games]


async def _current_evidence_matches(
    db: AsyncSession,
    trial: models.TeamPerformanceTrial,
    source: dict[str, object],
) -> bool:
    current = await _current_source(db, trial, str(source["game_id"]))
    return current == source


async def _sources_match(
    db: AsyncSession,
    trial: models.TeamPerformanceTrial,
    sources: list[dict[str, object]],
) -> bool:
    for source in sources:
        if not await _current_evidence_matches(db, trial, source):
            return False
    return True


async def trial_status(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
) -> dict[str, object]:
    await _staff(db, organization_id, team_id, actor_user_id, roles=READ_ROLES)
    await _availability(db, organization_id)
    trial = await db.scalar(
        select(models.TeamPerformanceTrial).where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
    )
    if trial is None:
        return {
            "state": "not_started",
            "games_used": 0,
            "games_remaining": 3,
            "expires_at": None,
            "report_access_until": None,
        }
    valid = await _valid_consumptions(db, trial.id)
    state = (
        "expired"
        if trial.state in {"active", "review_required"} and _now() >= _utc(trial.expires_at)
        else trial.state
    )
    if state not in {"revoked", "expired", "review_required"}:
        sources = [
            *trial.prerequisite_sources,
            *(
                {
                    "game_id": item.game_id,
                    "played_date": item.played_date.isoformat(),
                    "metadata_revision": item.metadata_revision,
                    "ledger_digest": item.ledger_digest,
                }
                for item in valid
            ),
        ]
        if not await _sources_match(db, trial, sources):
            state = "review_required"
    return {
        "state": state,
        "games_used": len(valid),
        "games_remaining": 3 - len(valid),
        "expires_at": trial.expires_at,
        "report_access_until": trial.report_access_until,
    }


async def _deadline_at(
    db: AsyncSession,
    trial: models.TeamPerformanceTrial,
    occurred_at: dt.datetime,
) -> dt.datetime:
    # The first later extension records the deadline in force before that change.
    later = await db.scalar(
        select(models.TeamPerformanceTrialEvent)
        .where(
            models.TeamPerformanceTrialEvent.trial_id == trial.id,
            models.TeamPerformanceTrialEvent.kind == "extended",
            models.TeamPerformanceTrialEvent.recorded_at >= occurred_at,
        )
        .order_by(models.TeamPerformanceTrialEvent.recorded_at)
        .limit(1)
    )
    if later is not None:
        return _utc(dt.datetime.fromisoformat(later.evidence["old_expires_at"]))
    return _utc(trial.expires_at)


async def record_completion_events(
    db: AsyncSession,
    *,
    game_id: str,
    trial_id_filter: str | None = None,
) -> list[models.TeamPerformanceTrialCompletion]:
    """Project only atomically saved evidence; never invent a completion time."""
    proof = await db.scalar(
        select(models.GameCompletionEvidence).where(
            models.GameCompletionEvidence.game_id == game_id,
        )
    )
    if proof is None:
        return []
    if await db.scalar(select(models.Game.id).where(models.Game.id == game_id)) is None:
        return []  # Retain proof, but a removed Game can never create a claim.
    scopes = {(scope["organization_id"], scope["team_id"]) for scope in proof.scopes}
    trials = (
        await db.scalars(
            select(models.TeamPerformanceTrial)
            .where(
                models.TeamPerformanceTrial.organization_id.in_({org for org, _ in scopes}),
                models.TeamPerformanceTrial.team_id.in_({team for _, team in scopes}),
                models.TeamPerformanceTrial.state == "active",
                (models.TeamPerformanceTrial.id == trial_id_filter) if trial_id_filter else True,
                models.TeamPerformanceTrial.activated_at < proof.occurred_at,
            )
            .order_by(models.TeamPerformanceTrial.id)
            .with_for_update()
        )
    ).all()
    result = []
    for trial in trials:
        if (trial.organization_id, trial.team_id) not in scopes:
            continue
        if not any(
            scope.get("organization_id") == trial.organization_id
            and scope.get("team_id") == trial.team_id
            and scope.get("organization_status") == "active"
            and scope.get("team_status") == "active"
            for scope in proof.evidence.get("scope_status", [])
        ):
            continue
        if _utc(proof.occurred_at) >= await _deadline_at(db, trial, proof.occurred_at):
            continue
        current = await db.scalar(
            select(models.TeamPerformanceTrialAvailability.status).where(
                models.TeamPerformanceTrialAvailability.organization_id == trial.organization_id,
            )
        )
        history = (
            await db.scalars(
                select(models.TeamPerformanceTrialAvailabilityEvent)
                .where(
                    models.TeamPerformanceTrialAvailabilityEvent.organization_id
                    == trial.organization_id,
                    models.TeamPerformanceTrialAvailabilityEvent.recorded_at <= proof.occurred_at,
                )
                .order_by(models.TeamPerformanceTrialAvailabilityEvent.recorded_at.desc())
                .limit(2)
            )
        ).all()
        if current != "enabled" or not history or history[0].status != "enabled":
            continue
        if (
            len(history) == 2
            and history[0].recorded_at == history[1].recorded_at
            and history[0].status != history[1].status
        ):
            continue  # Conflicting boundary evidence cannot establish authorization.
        existing = await db.scalar(
            select(models.TeamPerformanceTrialCompletion).where(
                models.TeamPerformanceTrialCompletion.trial_id == trial.id,
                models.TeamPerformanceTrialCompletion.game_id == game_id,
            )
        )
        if existing is None:
            recovery_operations.guard_trial_mutation(proof.id)
            existing = models.TeamPerformanceTrialCompletion(
                trial_id=trial.id,
                game_id=game_id,
                completed_at=proof.occurred_at,
                evidence={**proof.evidence, "completion_evidence_id": proof.id},
            )
            db.add(existing)
        result.append(existing)
    await db.flush()
    return result


async def record_completion_event(
    db: AsyncSession,
    *,
    game_id: str,
) -> models.TeamPerformanceTrialCompletion | None:
    """Convenience for one Team; the scoring boundary processes every scoped event."""
    events = await record_completion_events(db, game_id=game_id)
    return events[0] if events else None


async def process_completion_event(
    db: AsyncSession,
    *,
    completion_event_id: str,
) -> None:
    """Serialize every Team claim; a failed transaction is retriable by verification."""
    event = await db.scalar(
        select(models.TeamPerformanceTrialCompletion).where(
            models.TeamPerformanceTrialCompletion.id == completion_event_id
        )
    )
    if event is None:
        raise TrialTransitionError("Completion evidence not found")
    trial = await db.scalar(
        select(models.TeamPerformanceTrial)
        .where(
            models.TeamPerformanceTrial.id == event.trial_id,
        )
        .with_for_update()
    )
    if trial is None:
        return
    from backend.services.game_completion_outbox import completion_scope_clause

    pending_proofs = (
        await db.scalars(
            select(models.GameCompletionEvidence)
            .where(
                completion_scope_clause(trial.organization_id, trial.team_id),
                models.GameCompletionEvidence.occurred_at > trial.activated_at,
                models.GameCompletionEvidence.occurred_at <= event.completed_at,
            )
            .order_by(models.GameCompletionEvidence.occurred_at, models.GameCompletionEvidence.id)
            .limit(251)
        )
    ).all()
    if len(pending_proofs) > 250:
        await _review(db, trial, event, "Completion evidence workload is too large")
        return
    reservation = recovery_operations.automatic_reservation()
    if reservation is not None:
        await recovery_operations.assert_history_allowed(
            db, pending_proofs, reservation.evidence_id
        )
    for proof in pending_proofs:
        await record_completion_events(db, game_id=proof.game_id, trial_id_filter=trial.id)
    earlier = (
        await db.scalars(
            select(models.TeamPerformanceTrialCompletion)
            .where(
                models.TeamPerformanceTrialCompletion.trial_id == trial.id,
                models.TeamPerformanceTrialCompletion.completed_at <= event.completed_at,
            )
            .order_by(
                models.TeamPerformanceTrialCompletion.completed_at,
                models.TeamPerformanceTrialCompletion.id,
            )
            .limit(251)
        )
    ).all()
    if len(earlier) > 250:
        await _review(db, trial, event, "Completion event workload is too large")
        return
    for candidate in earlier:
        if trial.state != "active":
            break
        await _process_for_trial(db, trial, candidate)


async def _review(
    db: AsyncSession,
    trial: models.TeamPerformanceTrial,
    event: models.TeamPerformanceTrialCompletion,
    reason: str,
) -> None:
    key = f"review:{event.id}"
    exists = await db.scalar(
        select(models.TeamPerformanceTrialEvent.id).where(
            models.TeamPerformanceTrialEvent.trial_id == trial.id,
            models.TeamPerformanceTrialEvent.event_key == key,
        )
    )
    if exists is None:
        db.add(
            models.TeamPerformanceTrialEvent(
                trial_id=trial.id,
                kind="review",
                event_key=key,
                game_id=event.game_id,
                reason=reason,
                evidence={"completion_event_id": event.id},
                recorded_at=_now(),
            )
        )
    trial.state = "review_required"
    await db.flush()


async def _process_for_trial(
    db: AsyncSession,
    trial: models.TeamPerformanceTrial,
    event: models.TeamPerformanceTrialCompletion,
) -> None:
    if trial.state != "active":
        return
    if event.completed_at is None or _utc(event.completed_at) <= _utc(trial.activated_at):
        return
    if _utc(event.completed_at) >= await _deadline_at(db, trial, event.completed_at):
        return
    available = await db.scalar(
        select(models.TeamPerformanceTrialAvailability.status).where(
            models.TeamPerformanceTrialAvailability.organization_id == trial.organization_id
        )
    )
    organization = await db.scalar(
        select(models.Organization.status).where(models.Organization.id == trial.organization_id)
    )
    team = await db.scalar(select(models.Team.status).where(models.Team.id == trial.team_id))
    if available != "enabled" or organization != "active" or team != "active":
        return
    if any(item["game_id"] == event.game_id for item in trial.prerequisite_sources):
        return
    already = await db.scalar(
        select(models.TeamPerformanceTrialConsumption.id).where(
            models.TeamPerformanceTrialConsumption.trial_id == trial.id,
            models.TeamPerformanceTrialConsumption.game_id == event.game_id,
        )
    )
    if already is not None:
        return
    game = await db.scalar(select(models.Game).where(models.Game.id == event.game_id))
    if game is None or game.match_purpose != "official" or game.match_type != "limited":
        return
    if game.days_limit is not None or game.match_rules is not None:
        return
    if (
        game.original_format_trust_state in {"setup_capture", "staff_corrected"}
        and game.original_overs_limit != 25
    ):
        return
    valid = await _valid_consumptions(db, trial.id)
    if len(valid) >= 3:
        return
    # Already-consumed/ineligible predecessors above are read-only no-ops. Any
    # renewed eligible processing below needs its own durable reservation.
    recovery_operations.guard_trial_mutation(event.evidence.get("completion_evidence_id"))
    if not await _sources_match(db, trial, trial.prerequisite_sources):
        await _review(db, trial, event, "Frozen prerequisite evidence changed")
        return
    current = await _current_source(db, trial, event.game_id)
    if current is None:
        await _review(db, trial, event, "Completion evidence is unavailable or ineligible")
        return
    if (
        current["played_date"] != event.evidence.get("played_date")
        or current["metadata_revision"] != event.evidence.get("metadata_revision")
        or current["ledger_digest"] != event.evidence.get("ledger_digest")
    ):
        await _review(db, trial, event, "Completion evidence changed after the event")
        return
    tied = (
        await db.scalars(
            select(models.GameCompletionEvidence)
            .where(
                models.GameCompletionEvidence.occurred_at == event.completed_at,
                models.GameCompletionEvidence.game_id != event.game_id,
            )
            .limit(251)
        )
    ).all()
    if len(tied) > 250 or any(
        {"organization_id": trial.organization_id, "team_id": trial.team_id} in proof.scopes
        and proof.evidence.get("original_overs_limit") == 25
        for proof in tied
    ):
        await _review(db, trial, event, "Trusted completion times are tied; order needs review")
        return
    played_date = dt.date.fromisoformat(str(current["played_date"]))
    if played_date < trial.activation_local_date:
        await _review(db, trial, event, "Historical Game cannot consume a trial credit")
        return
    if played_date > _utc(event.completed_at).astimezone(ZoneInfo(trial.venue_timezone)).date():
        await _review(db, trial, event, "Game date is later than trusted completion")
        return
    prior = [
        *trial.prerequisite_sources,
        *(
            {
                "game_id": row.game_id,
                "played_date": row.played_date.isoformat(),
                "metadata_revision": row.metadata_revision,
                "ledger_digest": row.ledger_digest,
            }
            for row in valid
        ),
    ]
    if not await _sources_match(db, trial, prior):
        await _review(db, trial, event, "Previously verified Game evidence changed")
        return
    dates = [dt.date.fromisoformat(str(source["played_date"])) for source in prior]
    if any(date > played_date for date in dates):
        await _review(db, trial, event, "Game chronology is ambiguous")
        return
    for consumption in valid:
        if consumption.played_date != played_date:
            continue
        earlier_event = await db.get(
            models.TeamPerformanceTrialCompletion, consumption.completion_event_id
        )
        if earlier_event is None or _utc(earlier_event.completed_at) >= _utc(event.completed_at):
            await _review(db, trial, event, "Same-date completion order is unverified")
            return
    from backend.services.school_team_readiness_service import TeamReadinessRequest
    from backend.services.school_team_report_service import (
        compose_team_coach_report,
        safe_coach_report_response,
    )

    if played_date == dt.date.max:
        await _review(db, trial, event, "No safe report boundary exists")
        return
    report = await compose_team_coach_report(
        db,
        TeamReadinessRequest(
            trial.activated_by_user_id,
            trial.organization_id,
            trial.team_id,
            played_date + dt.timedelta(days=1),
            access_mode="trial_system",
        ),
    )
    expected = [*prior, current][-5:]
    selected = list(reversed(report.readiness.selected_sources))
    if (
        report.readiness.state != "ready"
        or report.form is None
        or [source.game_id for source in selected] != [source["game_id"] for source in expected]
        or any(
            _source_dict(actual) != intended
            for actual, intended in zip(selected, expected, strict=True)
        )
    ):
        await _review(db, trial, event, "Rolling five-match report evidence is unavailable")
        return
    ordinal = len(valid) + 1
    now = _now()
    db.add(
        models.TeamPerformanceTrialConsumption(
            trial_id=trial.id,
            game_id=event.game_id,
            completion_event_id=event.id,
            played_date=played_date,
            metadata_revision=int(str(current["metadata_revision"])),
            ledger_digest=str(current["ledger_digest"]),
            recorded_at=now,
        )
    )
    db.add(
        models.TeamPerformanceTrialSnapshot(
            trial_id=trial.id,
            ordinal=ordinal,
            report=safe_coach_report_response(report).model_dump(mode="json"),
            sources=expected,
            created_at=now,
        )
    )
    db.add(
        models.TeamPerformanceTrialEvent(
            trial_id=trial.id,
            kind="consumed",
            event_key=f"consume:{event.id}",
            game_id=event.game_id,
            reason="Verified trusted completion event",
            evidence={"ordinal": ordinal, "source": current},
            recorded_at=now,
        )
    )
    if ordinal == 3:
        trial.state = "exhausted"
        trial.completed_at = _utc(event.completed_at)
        trial.report_access_until = _utc(event.completed_at) + dt.timedelta(days=REPORT_DAYS)
    await db.flush()


async def resolve_trial_review(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    operator_user_id: str,
    reason: str,
    reverse_game_id: str | None,
) -> models.TeamPerformanceTrial:
    await _operator(db, operator_user_id)
    audit_reason = _reason(reason)
    trial = await db.scalar(
        select(models.TeamPerformanceTrial)
        .where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
        .with_for_update()
    )
    if trial is None:
        raise TrialTransitionError("Trial not found")
    was_revoked = trial.state == "revoked"
    if trial.state != "review_required":
        currently_valid = await _valid_consumptions(db, trial.id)
        current_sources = [
            *trial.prerequisite_sources,
            *(
                {
                    "game_id": row.game_id,
                    "played_date": row.played_date.isoformat(),
                    "metadata_revision": row.metadata_revision,
                    "ledger_digest": row.ledger_digest,
                }
                for row in currently_valid
            ),
        ]
        if await _sources_match(db, trial, current_sources):
            raise TrialTransitionError("Trial is not awaiting review")
        db.add(
            models.TeamPerformanceTrialEvent(
                trial_id=trial.id,
                kind="review",
                event_key=f"review:correction:{uuid.uuid4()}",
                actor_user_id=operator_user_id,
                reason="Operator confirmed changed trial evidence",
                recorded_at=_now(),
            )
        )
        trial.state = "review_required"
    if reverse_game_id is not None:
        consumption = await db.scalar(
            select(models.TeamPerformanceTrialConsumption).where(
                models.TeamPerformanceTrialConsumption.trial_id == trial.id,
                models.TeamPerformanceTrialConsumption.game_id == reverse_game_id,
            )
        )
        if consumption is None:
            raise TrialTransitionError("Consumption not found")
        existing = await db.scalar(
            select(models.TeamPerformanceTrialEvent.id).where(
                models.TeamPerformanceTrialEvent.trial_id == trial.id,
                models.TeamPerformanceTrialEvent.event_key == f"reverse:{consumption.id}",
            )
        )
        if existing is not None:
            raise TrialTransitionError("Consumption was already reversed")
        source = {
            "game_id": consumption.game_id,
            "played_date": consumption.played_date.isoformat(),
            "metadata_revision": consumption.metadata_revision,
            "ledger_digest": consumption.ledger_digest,
        }
        if await _current_evidence_matches(db, trial, source):
            raise TrialTransitionError("Verified consumption remains valid")
        db.add(
            models.TeamPerformanceTrialEvent(
                trial_id=trial.id,
                kind="reversed",
                event_key=f"reverse:{consumption.id}",
                game_id=consumption.game_id,
                actor_user_id=operator_user_id,
                reason=audit_reason,
                evidence={"consumption_id": consumption.id},
                recorded_at=_now(),
            )
        )
        await db.flush()
    if not await _sources_match(db, trial, trial.prerequisite_sources):
        raise TrialTransitionError("Frozen prerequisite evidence remains disputed")
    valid = await _valid_consumptions(db, trial.id)
    sources = [
        {
            "game_id": row.game_id,
            "played_date": row.played_date.isoformat(),
            "metadata_revision": row.metadata_revision,
            "ledger_digest": row.ledger_digest,
        }
        for row in valid
    ]
    if not await _sources_match(db, trial, sources):
        raise TrialTransitionError("Another consumption remains disputed")
    now = _now()
    if was_revoked:
        trial.state = "revoked"
    elif now >= _utc(trial.expires_at):
        trial.state = "expired"
    elif len(valid) == 3:
        trial.state = "exhausted"
    else:
        trial.state = "active"
        trial.completed_at = None
        trial.report_access_until = None
    db.add(
        models.TeamPerformanceTrialEvent(
            trial_id=trial.id,
            kind="resolved",
            event_key=f"resolve:{uuid.uuid4()}",
            actor_user_id=operator_user_id,
            reason=audit_reason,
            evidence={"reversed_game_id": reverse_game_id, "valid_games": len(valid)},
            recorded_at=now,
        )
    )
    await db.flush()
    return trial


async def extend_trial_for_system_fault(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    operator_user_id: str,
    new_expires_at: dt.datetime,
    reason: str,
) -> models.TeamPerformanceTrial:
    await _operator(db, operator_user_id)
    audit_reason = _reason(reason)
    if new_expires_at.tzinfo is None:
        raise TrialTransitionError("Extension timestamp requires a timezone")
    await db.execute(
        select(models.Organization.id)
        .where(
            models.Organization.id == organization_id,
        )
        .with_for_update()
    )
    now = await game_completion_outbox.completion_time(db)
    trial = await db.scalar(
        select(models.TeamPerformanceTrial)
        .where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
        .with_for_update()
    )
    if trial is None or trial.state == "revoked":
        raise TrialTransitionError("Trial cannot be extended")
    previous = _utc(trial.expires_at)
    if _utc(new_expires_at) <= max(previous, now):
        raise TrialTransitionError("Extension must move the deadline into the future")
    trial.expires_at = _utc(new_expires_at)
    if trial.state == "expired":
        trial.state = "active"
    db.add(
        models.TeamPerformanceTrialEvent(
            trial_id=trial.id,
            kind="extended",
            event_key=f"extend:{uuid.uuid4()}",
            actor_user_id=operator_user_id,
            reason=audit_reason,
            evidence={
                "old_expires_at": previous.isoformat(),
                "new_expires_at": _utc(new_expires_at).isoformat(),
                "verified_system_fault": True,
            },
            recorded_at=now,
        )
    )
    await db.flush()
    return trial


async def request_trial_verification(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
    game_id: str,
) -> bool:
    await require_trial_scope(
        db,
        organization_id=organization_id,
        team_id=team_id,
        actor_user_id=actor_user_id,
        mode="trial_activation",
    )
    game = await db.scalar(select(models.Game).where(models.Game.id == game_id))
    from backend.services.school_team_readiness_service import _source

    if game is None or (organization_id, team_id) not in {
        _source(game.team_a),
        _source(game.team_b),
    }:
        raise TeamPerformanceAccessError(404, "Game not found")
    scoped_trial_id = await db.scalar(
        select(models.TeamPerformanceTrial.id).where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
    )
    if scoped_trial_id is None:
        raise TrialTransitionError("Trial not found")
    await record_completion_events(db, game_id=game_id, trial_id_filter=scoped_trial_id)
    event = await db.scalar(
        select(models.TeamPerformanceTrialCompletion).where(
            models.TeamPerformanceTrialCompletion.trial_id
            == select(models.TeamPerformanceTrial.id)
            .where(
                models.TeamPerformanceTrial.organization_id == organization_id,
                models.TeamPerformanceTrial.team_id == team_id,
            )
            .scalar_subquery(),
            models.TeamPerformanceTrialCompletion.game_id == game_id,
        )
    )
    if event is None:
        await request_trial_review(
            db,
            organization_id=organization_id,
            team_id=team_id,
            actor_user_id=actor_user_id,
            game_id=game_id,
            reason="Trusted completion event unavailable; review requested",
        )
        return False
    await process_completion_event(db, completion_event_id=event.id)
    return True


async def request_trial_review(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
    game_id: str,
    reason: str,
) -> None:
    await require_trial_scope(
        db,
        organization_id=organization_id,
        team_id=team_id,
        actor_user_id=actor_user_id,
        mode="trial_activation",
    )
    audit_reason = _reason(reason)
    game = await db.scalar(select(models.Game).where(models.Game.id == game_id))
    from backend.services.school_team_readiness_service import _source

    if game is None or (organization_id, team_id) not in {
        _source(game.team_a),
        _source(game.team_b),
    }:
        raise TeamPerformanceAccessError(404, "Game not found")
    trial = await db.scalar(
        select(models.TeamPerformanceTrial)
        .where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
        .with_for_update()
    )
    if trial is None or trial.state in {"revoked", "expired"}:
        raise TrialTransitionError("Trial review is unavailable")
    trial.state = "review_required"
    db.add(
        models.TeamPerformanceTrialEvent(
            trial_id=trial.id,
            kind="review_requested",
            event_key=f"review_request:{uuid.uuid4()}",
            game_id=game_id,
            actor_user_id=actor_user_id,
            reason=audit_reason,
            recorded_at=_now(),
        )
    )
    await db.flush()


async def retained_trial_report(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    actor_user_id: str,
) -> dict[str, object]:
    await require_trial_scope(
        db,
        organization_id=organization_id,
        team_id=team_id,
        actor_user_id=actor_user_id,
        mode="trial_report",
    )
    trial = await db.scalar(
        select(models.TeamPerformanceTrial).where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
    )
    if trial is None:
        raise TeamPerformanceAccessError(403, "Team Performance trial is unavailable")
    effective_status = await trial_status(
        db,
        organization_id=organization_id,
        team_id=team_id,
        actor_user_id=actor_user_id,
    )
    if effective_status["state"] == "review_required":
        raise TrialTransitionError("Verified report evidence changed; review is required")
    valid = await _valid_consumptions(db, trial.id)
    if not valid:
        raise TrialTransitionError("No verified trial report is available")
    snapshots = (
        await db.scalars(
            select(models.TeamPerformanceTrialSnapshot)
            .where(
                models.TeamPerformanceTrialSnapshot.trial_id == trial.id,
                models.TeamPerformanceTrialSnapshot.ordinal == len(valid),
            )
            .order_by(models.TeamPerformanceTrialSnapshot.created_at.desc())
        )
    ).all()
    snapshot = next(
        (item for item in snapshots if item.sources[-1]["game_id"] == valid[-1].game_id), None
    )
    if snapshot is None:
        raise TrialTransitionError("Verified report snapshot is unavailable")
    if not await _sources_match(db, trial, snapshot.sources):
        raise TrialTransitionError("Verified report evidence changed; review is required")
    return snapshot.report


async def _dispatch_completion(
    db: AsyncSession,
    dispatch: models.GameCompletionDispatch,
    *,
    operator_user_id: str | None,
    reason: str,
) -> str:
    proof = await db.get(models.GameCompletionEvidence, dispatch.evidence_id)
    if proof is None:
        raise TrialTransitionError("Completion evidence unavailable")
    outcome, error_code = "processed", None
    try:
        async with db.begin_nested():
            events = await record_completion_events(db, game_id=proof.game_id)
            if not events:
                for scope in proof.scopes:
                    blocked = await db.scalar(
                        select(models.TeamPerformanceTrial.id).where(
                            models.TeamPerformanceTrial.organization_id == scope["organization_id"],
                            models.TeamPerformanceTrial.team_id == scope["team_id"],
                            models.TeamPerformanceTrial.activated_at < proof.occurred_at,
                            models.TeamPerformanceTrial.state.in_(
                                {"review_required", "revoked", "expired"}
                            ),
                        )
                    )
                    if blocked is not None:
                        outcome = "review_required"
            for event in events:
                await process_completion_event(db, completion_event_id=event.id)
                trial = await db.get(models.TeamPerformanceTrial, event.trial_id)
                if trial is not None and trial.state == "review_required":
                    outcome = "review_required"
    except recovery_operations.RecoveryDeferred:
        # Operational deferral is not a failed trial dispatch and must roll back
        # any earlier projection in this savepoint, without automatic review resolution.
        raise
    except Exception as exc:
        # Roll back trial mutations, retaining the outer dispatch lock and core proof.
        outcome, error_code = "failed", type(exc).__name__[:80]
        import logging

        logging.getLogger(__name__).exception("Trial completion dispatch failed")
    dispatch.state = outcome
    dispatch.attempts += 1
    dispatch.last_attempt_at = _now()
    dispatch.error_code = error_code
    db.add(
        models.GameCompletionRecoveryAudit(
            evidence_id=proof.id,
            actor_user_id=operator_user_id,
            reason=reason,
            outcome=outcome,
            error_code=error_code,
            recorded_at=_now(),
        )
    )
    await db.flush()
    return outcome


async def completion_recovery_status(db: AsyncSession, *, operator_user_id: str) -> dict:
    from sqlalchemy import func

    await _operator(db, operator_user_id)
    observed = dict(
        (
            await db.execute(
                select(
                    models.GameCompletionDispatch.state,
                    func.count(),
                ).group_by(models.GameCompletionDispatch.state)
            )
        ).all()
    )
    counts = {
        state: observed.get(state, 0)
        for state in ("pending", "processed", "failed", "review_required")
    }
    oldest = await db.scalar(
        select(func.min(models.GameCompletionEvidence.occurred_at))
        .join(
            models.GameCompletionDispatch,
            models.GameCompletionDispatch.evidence_id == models.GameCompletionEvidence.id,
        )
        .where(models.GameCompletionDispatch.state.in_({"pending", "failed"}))
    )
    return {"counts": counts, "oldest_pending_at": oldest}


async def reconcile_completions(
    db: AsyncSession,
    *,
    operator_user_id: str,
    reason: str,
    limit: int,
) -> dict[str, int]:
    await _operator(db, operator_user_id)
    audit_reason = _reason(reason)
    if not 1 <= limit <= 100:
        raise TrialTransitionError("Recovery batch must contain 1 to 100 events")
    await db.commit()
    results = {"processed": 0, "failed": 0, "review_required": 0}
    seen: list[str] = []
    for _ in range(limit):
        await _operator(db, operator_user_id)
        dispatch = await db.scalar(
            select(models.GameCompletionDispatch)
            .join(
                models.GameCompletionEvidence,
                models.GameCompletionEvidence.id == models.GameCompletionDispatch.evidence_id,
            )
            .where(
                models.GameCompletionDispatch.state.in_({"pending", "failed", "review_required"}),
                models.GameCompletionDispatch.evidence_id.not_in(seen),
            )
            # Retry fairness is separate from verified Game chronology. The trial
            # processor still projects earlier proof before considering a claim.
            .order_by(
                models.GameCompletionDispatch.attempts,
                models.GameCompletionDispatch.last_attempt_at.asc().nulls_first(),
                models.GameCompletionEvidence.occurred_at,
                models.GameCompletionEvidence.id,
            )
            .limit(1)
            .with_for_update(skip_locked=True, of=models.GameCompletionDispatch)
        )
        if dispatch is None:
            await db.commit()
            break
        seen.append(dispatch.evidence_id)
        outcome = await _dispatch_completion(
            db, dispatch, operator_user_id=operator_user_id, reason=audit_reason
        )
        await db.commit()
        results[outcome] += 1
    return results


async def handle_completed_game_after_free_commit(db: AsyncSession, game_id: str) -> None:
    """Best-effort trial work in a separate session; never expire the scoring ORM row."""
    if not isinstance(db, AsyncSession):
        return
    import logging

    try:
        async with AsyncSession(bind=db.bind, expire_on_commit=False) as recovery:
            dispatch = await recovery.scalar(
                select(models.GameCompletionDispatch)
                .join(
                    models.GameCompletionEvidence,
                    models.GameCompletionEvidence.id == models.GameCompletionDispatch.evidence_id,
                )
                .where(
                    models.GameCompletionEvidence.game_id == game_id,
                    models.GameCompletionDispatch.state != "processed",
                )
                .with_for_update(skip_locked=True, of=models.GameCompletionDispatch)
            )
            if dispatch is not None:
                await _dispatch_completion(
                    recovery,
                    dispatch,
                    operator_user_id=None,
                    reason="Automatic committed completion dispatch",
                )
                await recovery.commit()
    except Exception:
        logging.getLogger(__name__).exception(
            "Trial completion recovery deferred; durable evidence retained"
        )


async def revoke_trial(
    db: AsyncSession,
    *,
    organization_id: str,
    team_id: str,
    operator_user_id: str,
    reason: str,
) -> models.TeamPerformanceTrial:
    await _operator(db, operator_user_id)
    audit_reason = _reason(reason)
    trial = await db.scalar(
        select(models.TeamPerformanceTrial)
        .where(
            models.TeamPerformanceTrial.organization_id == organization_id,
            models.TeamPerformanceTrial.team_id == team_id,
        )
        .with_for_update()
    )
    if trial is None:
        raise TrialTransitionError("Trial not found")
    if trial.state == "revoked":
        return trial
    trial.state = "revoked"
    db.add(
        models.TeamPerformanceTrialEvent(
            trial_id=trial.id,
            kind="revoked",
            event_key="revocation",
            actor_user_id=operator_user_id,
            reason=audit_reason,
            recorded_at=_now(),
        )
    )
    await db.flush()
    return trial
