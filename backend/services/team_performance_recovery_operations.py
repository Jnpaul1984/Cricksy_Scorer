"""Internal, PostgreSQL-only recovery foundation. Nothing schedules or exposes it.

Transactions are owned here: callers must supply an idle AsyncSession. Every
automatic mutation first locks the singleton control, serializing run ownership.
Reservation then locks candidate dispatches before their proof coordination rows;
execution locks proof coordination, dispatch, then sorted trial rows. The shared
control prevents these two automatic lock orders running concurrently. Immediate/
manual paths retain dispatch -> trial locks and never acquire control/proof-state
locks. History checks after trial locking are reads, never reverse dispatch locks.

Accounting: never-dispatched pending proof gets one initial reservation (ordinal
0), after the pending grace. All subsequent scheduled executions are retries
1..5. Existing immediate/manual failures start at retry 1. Each reservation is
committed before execution, never refunded, and starts the NEXT retry cooldown.
The first retry after an existing dispatch waits delay[0] from its last attempt.
An interrupted initial reservation therefore cannot be repeated as "initial".

The singleton lease bounds one logical run, including across multiple callers.
Fences and deadlines are checked under its lock through the protected commit.
OR-2 must add service authorization before any automatic API can call this code.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
import sys
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from backend.config import settings
from backend.sql_app import models
from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession


class RecoveryDeferred(Exception):
    """No automatic mutation may bypass this history or operational condition."""


class RecoveryBusy(RecoveryDeferred):
    pass


class StaleRecoveryLease(RecoveryDeferred):
    pass


@dataclass(frozen=True)
class Reservation:
    id: str
    run_id: str
    owner: str
    evidence_id: str
    fence: int


_automatic: ContextVar[Reservation | None] = ContextVar(
    "completion_recovery_reservation", default=None
)

# Only the OR-2 dispatcher delegates a transaction, after locking/authorizing its
# principal. Internal OR-1 callers retain the idle-session requirement.
_delegated: ContextVar[Any] = ContextVar("recovery_service_transaction", default=None)
_service_actor: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "recovery_service_actor", default=None
)
_service_grants: ContextVar[frozenset[tuple[str, str]] | None] = ContextVar(
    "recovery_service_grants", default=None
)
_service_completion_audit: ContextVar[str | None] = ContextVar(
    "recovery_service_completion_audit", default=None
)


def automatic_reservation() -> Reservation | None:
    return _automatic.get()


def guard_trial_mutation(proof_id: str | None) -> None:
    """An older proof may be read/no-op, but cannot receive an unreserved retry."""
    current = _automatic.get()
    if current is not None and proof_id != current.evidence_id:
        raise RecoveryDeferred("Earlier proof requires its own automatic reservation")


async def _clock(db: AsyncSession) -> dt.datetime:
    return await db.scalar(select(func.clock_timestamp()))


def _utc(value: dt.datetime) -> dt.datetime:
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


class _transaction:
    """Own the transaction without rewriting existing frozen authorization errors."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def __aenter__(self):
        db = self.db
        delegated = _delegated.get()
        if delegated is not None:
            if delegated.db is not db or not db.in_transaction():
                raise RuntimeError("Invalid delegated recovery transaction")
            self.joined = True
            return delegated
        self.joined = False
        if db.get_bind().dialect.name != "postgresql":
            raise RuntimeError("Durable recovery requires migrated PostgreSQL")
        if db.in_transaction():
            raise RuntimeError("Recovery operations require an idle session")
        self.timeout = asyncio.timeout(settings.RECOVERY_ITEM_SECONDS)
        await self.timeout.__aenter__()
        self.transaction = db.begin()
        try:
            await self.transaction.__aenter__()
            milliseconds = str(max(1, math.ceil(settings.RECOVERY_ITEM_SECONDS * 1000)))
            await db.execute(select(func.set_config("statement_timeout", milliseconds, True)))
            await db.execute(select(func.set_config("lock_timeout", milliseconds, True)))
        except BaseException:
            await self.__aexit__(*sys.exc_info())
            raise
        return self

    def tighten(self, seconds: float) -> None:
        current = self.timeout.when()
        deadline = asyncio.get_running_loop().time() + seconds
        self.timeout.reschedule(min(current, deadline) if current is not None else deadline)

    async def __aexit__(self, exc_type, exc, traceback):
        if self.joined:
            return False
        try:
            return await self.transaction.__aexit__(exc_type, exc, traceback)
        finally:
            await self.timeout.__aexit__(exc_type, exc, traceback)


async def _control(db: AsyncSession) -> models.CompletionRecoveryControl:
    await db.execute(
        insert(models.CompletionRecoveryControl)
        .values(id="global", paused=True, fence=0)
        .on_conflict_do_nothing()
    )
    return await db.scalar(
        select(models.CompletionRecoveryControl)
        .where(models.CompletionRecoveryControl.id == "global")
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _state(db: AsyncSession, evidence_id: str) -> models.CompletionRecoveryProofState:
    await db.execute(
        insert(models.CompletionRecoveryProofState)
        .values(evidence_id=evidence_id, initial_reserved=False, retries_reserved=0, paused=False)
        .on_conflict_do_nothing()
    )
    return await db.scalar(
        select(models.CompletionRecoveryProofState)
        .where(models.CompletionRecoveryProofState.evidence_id == evidence_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _audit(
    db, now, event, *, run_id=None, evidence_id=None, attempt_id=None, actor=None, reason=""
):
    service = _service_actor.get()
    db.add(
        models.CompletionRecoveryOperationAudit(
            run_id=run_id,
            evidence_id=evidence_id,
            attempt_id=attempt_id,
            actor_user_id=actor,
            service_principal_id=service[0] if service else None,
            service_token_id=service[1] if service else None,
            service_audit_id=service[2] if service else None,
            event=event,
            reason=reason or event,
            recorded_at=now,
        )
    )


async def set_pause(
    db: AsyncSession,
    *,
    paused: bool,
    operator_user_id: str,
    reason: str,
    evidence_id: str | None = None,
) -> None:
    """Internal human operation, using unchanged platform operator authorization."""
    from backend.services import organization_team_performance_trial_service as trials

    async with _transaction(db):
        control = await _control(db)
        await trials._operator(db, operator_user_id)
        reason = trials._reason(reason)
        if evidence_id is None:
            control.paused = paused
        else:
            proof_state = await _state(db, evidence_id)
            proof_state.paused = paused
        _audit(
            db,
            await _clock(db),
            "pause" if paused else "resume",
            evidence_id=evidence_id,
            actor=operator_user_id,
            reason=reason,
        )


async def _snapshot(db: AsyncSession, run: models.CompletionRecoveryRun) -> dict:
    await db.flush()
    outcomes = Counter(
        (
            await db.scalars(
                select(models.CompletionRecoveryAttempt.outcome).where(
                    models.CompletionRecoveryAttempt.run_id == run.id
                )
            )
        ).all()
    )
    return {
        "run_id": run.id,
        "state": run.state,
        "selected": run.selected,
        "limit": run.selection_limit,
        "outcomes": dict(outcomes),
    }


async def get_run(db: AsyncSession, *, run_id: str, owner: str) -> dict:
    async with _transaction(db):
        run = await db.get(models.CompletionRecoveryRun, run_id, populate_existing=True)
        if run is None or run.owner != owner:
            raise RecoveryDeferred("Recovery run unavailable")
        return await _snapshot(db, run)


async def _interrupt(db, control, now):
    old = await db.get(models.CompletionRecoveryRun, control.owner_run_id)
    if old is None or old.state != "running":
        return
    attempts = (
        await db.scalars(
            select(models.CompletionRecoveryAttempt).where(
                models.CompletionRecoveryAttempt.run_id == old.id,
                models.CompletionRecoveryAttempt.outcome == "reserved",
            )
        )
    ).all()
    for attempt in attempts:
        attempt.outcome, attempt.finished_at = "interrupted", now
        state = await _state(db, attempt.evidence_id)
        if state.lease_run_id == old.id and state.lease_fence == old.fence:
            state.lease_until = None
        _audit(
            db,
            now,
            "interrupted",
            run_id=old.id,
            evidence_id=attempt.evidence_id,
            attempt_id=attempt.id,
        )
    old.state = "interrupted"
    _audit(db, now, "run_interrupted", run_id=old.id)


async def begin_run(db: AsyncSession, *, run_id: str, owner: str, limit: int | None = None) -> dict:
    """Idempotency keys are global; replay never creates a new run or refunds work."""
    limit = settings.RECOVERY_MAX_SELECTED if limit is None else limit
    if not run_id or len(run_id) > 128 or not owner or len(owner) > 128:
        raise ValueError("Recovery run and owner identifiers must contain 1 to 128 characters")
    if not 1 <= limit <= settings.RECOVERY_MAX_SELECTED:
        raise ValueError("Recovery selection exceeds configured bound")
    async with _transaction(db):
        control, now = await _control(db), await _clock(db)
        existing = await db.get(models.CompletionRecoveryRun, run_id, populate_existing=True)
        if existing is not None:
            if existing.owner != owner or existing.selection_limit != limit:
                raise RecoveryDeferred("Recovery idempotency key conflicts")
            if (
                control.owner_run_id == run_id
                and control.lease_until is not None
                and _utc(control.lease_until) <= now
            ):
                await _interrupt(db, control, now)
            return await _snapshot(db, existing)
        if control.paused:
            raise RecoveryDeferred("Automatic recovery is paused")
        if control.owner_run_id is not None:
            if control.lease_until is not None and _utc(control.lease_until) > now:
                raise RecoveryBusy("Another recovery run owns the lease")
            await _interrupt(db, control, now)
        control.fence += 1
        deadline = now + dt.timedelta(seconds=settings.RECOVERY_RUN_SECONDS)
        control.owner_run_id, control.lease_until = run_id, deadline
        run = models.CompletionRecoveryRun(
            id=run_id,
            owner=owner,
            fence=control.fence,
            state="running",
            selected=0,
            selection_limit=limit,
            created_at=now,
            deadline_at=deadline,
        )
        db.add(run)
        await db.flush()
        _audit(db, now, "run_started", run_id=run_id)
        return await _snapshot(db, run)


async def _owned(db, control, run_id, owner, now):
    run = await db.get(models.CompletionRecoveryRun, run_id, populate_existing=True)
    if (
        run is None
        or run.owner != owner
        or run.state != "running"
        or control.owner_run_id != run_id
        or control.fence != run.fence
        or control.lease_until is None
        or _utc(control.lease_until) <= now
        or _utc(run.deadline_at) <= now
    ):
        raise StaleRecoveryLease("Recovery run lease is stale")
    if control.paused:
        raise RecoveryDeferred("Automatic recovery is paused")
    return run


async def assert_history_allowed(db: AsyncSession, proofs, target_id: str) -> None:
    """Read under trial serialization; never lock earlier dispatches in reverse order."""
    ids = [proof.id for proof in proofs if proof.id != target_id]
    if not ids:
        return
    rows = (
        await db.execute(
            select(
                models.GameCompletionDispatch.evidence_id,
                models.GameCompletionDispatch.state,
                models.CompletionRecoveryProofState.paused,
            )
            .outerjoin(
                models.CompletionRecoveryProofState,
                models.CompletionRecoveryProofState.evidence_id
                == models.GameCompletionDispatch.evidence_id,
            )
            .where(models.GameCompletionDispatch.evidence_id.in_(ids))
        )
    ).all()
    if len(rows) != len(ids) or any(state != "processed" or paused for _, state, paused in rows):
        raise RecoveryDeferred("Earlier proof is unresolved or paused")


async def _history_ready(db: AsyncSession, proof: models.GameCompletionEvidence) -> bool:
    from backend.services.game_completion_outbox import completion_scope_clause

    scopes = {(scope["organization_id"], scope["team_id"]) for scope in proof.scopes}
    if not scopes:
        return True
    trials = (
        await db.scalars(
            select(models.TeamPerformanceTrial)
            .where(
                models.TeamPerformanceTrial.organization_id.in_({org for org, _ in scopes}),
                models.TeamPerformanceTrial.team_id.in_({team for _, team in scopes}),
                models.TeamPerformanceTrial.activated_at < proof.occurred_at,
                models.TeamPerformanceTrial.state.in_({"active", "review_required"}),
            )
            .order_by(models.TeamPerformanceTrial.id)
            .limit(251)
        )
    ).all()
    if len(trials) > 250:
        return False
    for trial in trials:
        if (trial.organization_id, trial.team_id) not in scopes:
            continue
        if trial.state == "review_required":
            return False
        earlier = (
            await db.scalars(
                select(models.GameCompletionEvidence)
                .where(
                    completion_scope_clause(trial.organization_id, trial.team_id),
                    models.GameCompletionEvidence.occurred_at > trial.activated_at,
                    models.GameCompletionEvidence.occurred_at <= proof.occurred_at,
                )
                .order_by(
                    models.GameCompletionEvidence.occurred_at, models.GameCompletionEvidence.id
                )
                .limit(251)
            )
        ).all()
        if len(earlier) > 250:
            return False
        try:
            await assert_history_allowed(db, earlier, proof.id)
        except RecoveryDeferred:
            return False
    return True


def _eligible(state, dispatch, proof, now):
    if state.paused or state.retries_reserved >= settings.RECOVERY_MAX_RETRIES:
        return False
    if state.lease_until is not None and _utc(state.lease_until) > now:
        return False
    if now < _utc(proof.occurred_at) + dt.timedelta(
        seconds=settings.RECOVERY_PENDING_GRACE_SECONDS
    ):
        return False
    if state.next_eligible_at is not None and now < _utc(state.next_eligible_at):
        return False
    return dispatch.last_attempt_at is None or now >= _utc(dispatch.last_attempt_at) + dt.timedelta(
        seconds=settings.RECOVERY_RETRY_DELAYS_SECONDS[0]
    )


async def reserve_next(db: AsyncSession, *, run_id: str, owner: str) -> Reservation | None:
    """Bounded scan with a durable circular cursor prevents blocked-scope starvation."""
    async with _transaction(db):
        control, now = await _control(db), await _clock(db)
        run = await _owned(db, control, run_id, owner, now)
        if run.selected >= run.selection_limit:
            return None
        ordering = []
        if control.cursor_at is not None:
            after = or_(
                models.GameCompletionEvidence.occurred_at > control.cursor_at,
                and_(
                    models.GameCompletionEvidence.occurred_at == control.cursor_at,
                    models.GameCompletionEvidence.id > control.cursor_id,
                ),
            )
            ordering.append(case((after, 0), else_=1))
        candidates = (
            await db.execute(
                select(models.GameCompletionDispatch, models.GameCompletionEvidence)
                .join(
                    models.GameCompletionEvidence,
                    models.GameCompletionEvidence.id == models.GameCompletionDispatch.evidence_id,
                )
                .where(
                    models.GameCompletionDispatch.state.in_({"pending", "failed"}),
                    ~exists().where(
                        and_(
                            models.CompletionRecoveryAttempt.run_id == run_id,
                            models.CompletionRecoveryAttempt.evidence_id
                            == models.GameCompletionDispatch.evidence_id,
                        )
                    ),
                )
                .order_by(
                    *ordering,
                    models.GameCompletionEvidence.occurred_at,
                    models.GameCompletionEvidence.id,
                )
                .limit(250)
                .with_for_update(skip_locked=True, of=models.GameCompletionDispatch)
            )
        ).all()
        for dispatch, proof in candidates:
            control.cursor_at, control.cursor_id = proof.occurred_at, proof.id
            if _service_grants.get() is not None:
                from backend.security_service import proof_allowed

                if not await proof_allowed(db, proof, _service_grants.get()):
                    continue
            state = await _state(db, proof.id)
            if not _eligible(state, dispatch, proof, now) or not await _history_ready(db, proof):
                continue
            now = await _clock(db)
            await _owned(db, control, run_id, owner, now)
            initial = (
                dispatch.attempts == 0
                and not state.initial_reserved
                and state.retries_reserved == 0
            )
            ordinal = 0 if initial else state.retries_reserved + 1
            if initial:
                state.initial_reserved = True
            else:
                state.retries_reserved = ordinal
            # Reserve even if the process dies before its first execution instruction.
            deadline = min(
                _utc(run.deadline_at), now + dt.timedelta(seconds=settings.RECOVERY_ITEM_SECONDS)
            )
            # Unknown/crashed execution cools from its deadline. A known result
            # replaces this with its actual finish time, never the start time.
            state.next_eligible_at = (
                deadline + dt.timedelta(seconds=settings.RECOVERY_RETRY_DELAYS_SECONDS[ordinal])
                if ordinal < settings.RECOVERY_MAX_RETRIES
                else None
            )
            state.lease_run_id, state.lease_fence, state.lease_until = run.id, run.fence, deadline
            attempt = models.CompletionRecoveryAttempt(
                run_id=run.id,
                evidence_id=proof.id,
                ordinal=ordinal,
                dispatch_attempts=dispatch.attempts,
                fence=run.fence,
                reserved_at=now,
                deadline_at=deadline,
                outcome="reserved",
            )
            db.add(attempt)
            run.selected += 1
            await db.flush()
            _audit(
                db,
                now,
                "reserved",
                run_id=run.id,
                evidence_id=proof.id,
                attempt_id=attempt.id,
                reason="initial" if initial else f"retry_{ordinal}",
            )
            return Reservation(attempt.id, run.id, owner, proof.id, run.fence)
        await _owned(db, control, run_id, owner, await _clock(db))
        return None


async def _attempt(db, reservation):
    attempt = await db.get(models.CompletionRecoveryAttempt, reservation.id, populate_existing=True)
    if (
        attempt is None
        or attempt.run_id != reservation.run_id
        or attempt.evidence_id != reservation.evidence_id
        or attempt.fence != reservation.fence
    ):
        raise StaleRecoveryLease("Reservation does not match durable attempt")
    return attempt


def _complete(db, attempt, state, now, outcome):
    attempt.outcome, attempt.finished_at = outcome, now
    state.lease_until = None
    state.next_eligible_at = (
        now + dt.timedelta(seconds=settings.RECOVERY_RETRY_DELAYS_SECONDS[attempt.ordinal])
        if attempt.ordinal < settings.RECOVERY_MAX_RETRIES
        else None
    )
    _audit(
        db,
        now,
        outcome,
        run_id=attempt.run_id,
        evidence_id=attempt.evidence_id,
        attempt_id=attempt.id,
    )


async def _record_aborted(db, reservation, outcome):
    # A newer fence owns the result after takeover; stale callers cannot overwrite it.
    async with _transaction(db):
        control = await _control(db)
        if control.owner_run_id != reservation.run_id or control.fence != reservation.fence:
            raise StaleRecoveryLease("Cannot finalize a superseded reservation")
        attempt = await _attempt(db, reservation)
        if attempt.outcome == "reserved":
            state = await _state(db, reservation.evidence_id)
            _complete(db, attempt, state, await _clock(db), outcome)
        return attempt.outcome


async def execute_reserved(db: AsyncSession, reservation: Reservation) -> str:
    """Trial mutation, dispatch outcome and result commit atomically after reservation."""
    from backend.services import organization_team_performance_trial_service as trials

    try:
        async with _transaction(db) as transaction:
            control, now = await _control(db), await _clock(db)
            await _owned(db, control, reservation.run_id, reservation.owner, now)
            attempt = await _attempt(db, reservation)
            if _service_grants.get() is not None:
                from backend.security_service import require_proof

                await require_proof(db, reservation.evidence_id, _service_grants.get())
            if attempt.outcome != "reserved":
                return attempt.outcome
            state = await _state(db, reservation.evidence_id)
            if (
                state.lease_run_id != reservation.run_id
                or state.lease_fence != reservation.fence
                or state.lease_until is None
                or _utc(state.lease_until) <= now
                or _utc(attempt.deadline_at) <= now
            ):
                raise StaleRecoveryLease("Item lease is stale")
            if state.paused:
                raise RecoveryDeferred("Proof recovery is paused")
            seconds = min(
                settings.RECOVERY_ITEM_SECONDS, (_utc(attempt.deadline_at) - now).total_seconds()
            )
            transaction.tighten(seconds)
            async with asyncio.timeout(seconds):
                await db.execute(
                    select(
                        func.set_config(
                            "statement_timeout", str(max(1, math.ceil(seconds * 1000))), True
                        )
                    )
                )
                dispatch = await db.scalar(
                    select(models.GameCompletionDispatch)
                    .where(models.GameCompletionDispatch.evidence_id == reservation.evidence_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if dispatch is None:
                    raise RecoveryDeferred("Dispatch unavailable")
                if dispatch.state == "processed":
                    outcome = "superseded"
                elif dispatch.state == "review_required":
                    raise RecoveryDeferred("Review requires a human operator")
                elif dispatch.attempts != attempt.dispatch_attempts:
                    # A manual/immediate failure after reservation changes both
                    # retry timing and initial-vs-retry classification. Do not
                    # turn that reservation into an uncooled hidden retry.
                    outcome = "superseded"
                else:
                    token = _automatic.set(reservation)
                    try:
                        outcome = await trials._dispatch_completion(
                            db,
                            dispatch,
                            operator_user_id=None,
                            reason=f"Scheduled recovery run {reservation.run_id}",
                        )
                        if _service_actor.get() is not None:
                            _service_completion_audit.set(
                                await db.scalar(
                                    select(models.GameCompletionRecoveryAudit.id)
                                    .where(
                                        models.GameCompletionRecoveryAudit.evidence_id
                                        == reservation.evidence_id,
                                        models.GameCompletionRecoveryAudit.reason
                                        == f"Scheduled recovery run {reservation.run_id}",
                                        models.GameCompletionRecoveryAudit.actor_user_id.is_(None),
                                    )
                                    .order_by(models.GameCompletionRecoveryAudit.recorded_at.desc())
                                    .limit(1)
                                )
                            )
                    finally:
                        _automatic.reset(token)
                now = await _clock(db)
                await _owned(db, control, reservation.run_id, reservation.owner, now)
                if _utc(attempt.deadline_at) <= now:
                    raise TimeoutError("Recovery item deadline exceeded")
                _complete(db, attempt, state, now, outcome)
        return outcome
    except StaleRecoveryLease:
        raise
    except TimeoutError:
        if _delegated.get() is not None:
            raise
        return await _record_aborted(db, reservation, "deadline")
    except RecoveryDeferred:
        if _delegated.get() is not None:
            raise
        return await _record_aborted(db, reservation, "deferred")


async def finish_run(db: AsyncSession, *, run_id: str, owner: str) -> dict:
    async with _transaction(db):
        control, now = await _control(db), await _clock(db)
        run = await db.get(models.CompletionRecoveryRun, run_id, populate_existing=True)
        if run is None or run.owner != owner:
            raise StaleRecoveryLease("Recovery run unavailable")
        if run.state != "running":
            return await _snapshot(db, run)
        if control.owner_run_id != run_id or control.fence != run.fence:
            raise StaleRecoveryLease("Recovery run was superseded")
        outstanding = await db.scalar(
            select(models.CompletionRecoveryAttempt.id)
            .where(
                models.CompletionRecoveryAttempt.run_id == run_id,
                models.CompletionRecoveryAttempt.outcome == "reserved",
            )
            .limit(1)
        )
        if outstanding is not None:
            if _utc(run.deadline_at) > now:
                raise RecoveryBusy("Recovery has outstanding reservations")
            await _interrupt(db, control, now)
        run.state = "timed_out" if _utc(run.deadline_at) <= now else "finished"
        control.owner_run_id, control.lease_until = None, None
        _audit(db, now, "run_finished", run_id=run.id, reason=run.state)
        return await _snapshot(db, run)
