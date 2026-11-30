"""OR-2 code-only credential protocol; no enrollment/activation API or provider.

Opaque, high-entropy credentials and tokens are hashed at rest. A principal row
is locked exclusively BEFORE control/dispatch/trial locks, through each commit.
This deliberately serializes that principal's requests (including issuance and
revocation), providing both the revocation barrier and durable request replay.
No HTTP dependency authorizes a mutation outside its actual transaction.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import uuid
from dataclasses import asdict
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.services import team_performance_recovery_operations as ops
from backend.sql_app import models

PURPOSE = "completion-recovery"
AUDIENCE = "cricksy-recovery-api"
CAPABILITIES = frozenset(
    {
        "monitor",
        "run:create",
        "reserve",
        "execute",
        "status",
        "finish",
        "heartbeat",
        "incident:report",
    }
)
MUTATIONS = CAPABILITIES - {"monitor", "status"}
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
BEARER = re.compile(r"crs_[A-Za-z0-9_-]{43}\Z")
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{43,128}\Z")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def denied(code: int = 401) -> HTTPException:
    return HTTPException(code, "Recovery service authorization unavailable")


def _enabled(*, mutation: bool = False) -> None:
    if not settings.RECOVERY_SERVICE_AUTH_ENABLED or (
        mutation and not settings.RECOVERY_SERVICE_MUTATIONS_ENABLED
    ):
        raise HTTPException(503, "Recovery service is disabled")


def _capabilities(value: Any) -> frozenset[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) for item in value)
        or len(value) != len(set(value))
    ):
        raise denied(403)
    result = frozenset(value)
    if not result <= CAPABILITIES:
        raise denied(403)
    return result


def _grants(value: Any) -> frozenset[tuple[str, str]]:
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise denied(403)
    grants = set()
    for scope in value:
        if not isinstance(scope, dict) or set(scope) != {"organization_id", "team_id"}:
            raise denied(403)
        org, team = scope["organization_id"], scope["team_id"]
        if not isinstance(org, str) or not isinstance(team, str) or not org or not team:
            raise denied(403)
        grants.add((org, team))
    return frozenset(grants)


async def _principal(db: AsyncSession, principal_id: str) -> models.RecoveryServicePrincipal:
    principal = await db.scalar(
        select(models.RecoveryServicePrincipal)
        .where(models.RecoveryServicePrincipal.id == principal_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if principal is None:
        raise denied()
    return principal


async def _live(
    db: AsyncSession, principal: models.RecoveryServicePrincipal, now: dt.datetime | None = None
) -> dt.datetime:
    now = await ops._clock(db) if now is None else now
    if not principal.active or ops._utc(principal.credential_expires_at) <= now:
        raise denied()
    _capabilities(principal.capabilities)
    _grants(principal.team_scopes)
    return now


async def issue_token(
    db: AsyncSession,
    *,
    principal_id: str,
    credential: str,
    nonce: str,
    purpose: str,
    audience: str,
    scopes: list[str],
) -> dict:
    _enabled()
    if (
        not IDENTIFIER.fullmatch(principal_id)
        or not IDENTIFIER.fullmatch(nonce)
        or not CREDENTIAL.fullmatch(credential)
        or purpose != PURPOSE
        or audience != AUDIENCE
    ):
        raise denied()
    requested = _capabilities(scopes)
    async with ops._transaction(db) as transaction:
        principal = await _principal(db, principal_id)
        now = await _live(db, principal)
        if not hmac.compare_digest(principal.credential_digest, digest(credential)):
            raise denied()
        if not requested <= _capabilities(principal.capabilities):
            raise denied(403)
        existing = await db.scalar(
            select(models.RecoveryServiceToken.id).where(
                models.RecoveryServiceToken.principal_id == principal.id,
                models.RecoveryServiceToken.nonce == nonce,
            )
        )
        if existing:
            raise HTTPException(409, "Token issuance nonce already used")
        raw = "crs_" + secrets.token_urlsafe(32)
        expiry = min(
            ops._utc(principal.credential_expires_at),
            now + dt.timedelta(seconds=settings.RECOVERY_SERVICE_TOKEN_SECONDS),
        )
        token = models.RecoveryServiceToken(
            id=str(uuid.uuid4()),
            principal_id=principal.id,
            digest=digest(raw),
            epoch=principal.epoch,
            purpose=PURPOSE,
            audience=AUDIENCE,
            scopes=sorted(requested),
            nonce=nonce,
            issued_at=now,
            expires_at=expiry,
        )
        db.add(token)
        await db.flush()
        db.add(
            models.RecoveryServiceAudit(
                id=str(uuid.uuid4()),
                principal_id=principal.id,
                token_id=token.id,
                actor_kind="service",
                operation="token:issue",
                request_id="issue-" + token.id,
                request_hash=digest(nonce),
                response={"expires_at": expiry.isoformat()},
                recorded_at=now,
            )
        )
        await _live(db, principal)
        transaction.tighten((expiry - await ops._clock(db)).total_seconds())
    return {
        "access_token": raw,
        "token_type": "bearer",
        "expires_at": expiry.isoformat(),
        "scopes": sorted(requested),
    }


async def change_identity(
    db: AsyncSession,
    *,
    operator_user_id: str,
    principal_id: str,
    operation: str,
    credential: str | None = None,
    expires_at: dt.datetime | None = None,
    capabilities: list[str] | None = None,
    team_scopes: list[dict[str, str]] | None = None,
) -> None:
    """Human-only internal enrollment/rotation/revocation. Never activates identity.

    Caller supplies an already-custodied high-entropy credential; no production
    secret is generated here. Revoke is terminal until a separately reviewed
    activation procedure exists. Rotation preserves active state, never re-enables.
    """
    from backend.services.organization_team_performance_trial_service import _operator

    if not IDENTIFIER.fullmatch(principal_id) or operation not in {"enroll", "rotate", "revoke"}:
        raise ValueError("Invalid identity operation")
    if operation != "revoke":
        if credential is None or not CREDENTIAL.fullmatch(credential) or expires_at is None:
            raise ValueError("Custodied credential and expiry required")
        _capabilities(capabilities)
        _grants(team_scopes)
    async with ops._transaction(db):
        await _operator(db, operator_user_id)
        now = await ops._clock(db)
        if operation == "enroll":
            principal = models.RecoveryServicePrincipal(
                id=principal_id, active=False, epoch=1, created_at=now
            )
            db.add(principal)
        else:
            principal = await _principal(db, principal_id)
            principal.epoch += 1
        if operation == "revoke":
            principal.active = False
        else:
            if expires_at is None or credential is None:
                raise ValueError("Credential and expiry required")
            if not now < ops._utc(expires_at) <= now + dt.timedelta(days=30):
                raise ValueError("Credential lifetime must be positive and at most 30 days")
            principal.credential_digest = digest(credential)
            principal.credential_expires_at = expires_at
            principal.capabilities = capabilities
            principal.team_scopes = team_scopes
        await db.flush()
        db.add(
            models.RecoveryServiceAudit(
                id=str(uuid.uuid4()),
                principal_id=principal_id,
                actor_kind="human",
                actor_user_id=operator_user_id,
                operation=operation,
                response={
                    "epoch": principal.epoch,
                    "active": principal.active,
                    "capabilities": principal.capabilities,
                    "team_scopes": principal.team_scopes,
                    "credential_expires_at": ops._utc(principal.credential_expires_at).isoformat(),
                },
                recorded_at=now,
            )
        )


async def _authorize(
    db: AsyncSession, raw: str, capability: str
) -> tuple[models.RecoveryServicePrincipal, models.RecoveryServiceToken]:
    _enabled(mutation=capability in MUTATIONS)
    if not BEARER.fullmatch(raw):
        raise denied()
    # Token facts are immutable. Read ID first, then lock the mutable authority;
    # never acquire a token row lock before the principal.
    token = await db.scalar(
        select(models.RecoveryServiceToken).where(models.RecoveryServiceToken.digest == digest(raw))
    )
    if token is None:
        raise denied()
    principal = await _principal(db, token.principal_id)
    now = await _live(db, principal)
    if (
        token.epoch != principal.epoch
        or token.purpose != PURPOSE
        or token.audience != AUDIENCE
        or ops._utc(token.expires_at) <= now
        or ops._utc(token.issued_at) > now
        or ops._utc(token.expires_at) - ops._utc(token.issued_at) > dt.timedelta(seconds=300)
    ):
        raise denied()
    if capability not in _capabilities(token.scopes) & _capabilities(principal.capabilities):
        raise denied(403)
    return principal, token


async def proof_allowed(
    db: AsyncSession,
    proof: models.GameCompletionEvidence,
    grants: frozenset[tuple[str, str]] | None,
) -> bool:
    if grants is None or not isinstance(proof.scopes, list) or not proof.scopes:
        return False
    for scope in proof.scopes:
        if not isinstance(scope, dict):
            return False
        pair = (scope.get("organization_id"), scope.get("team_id"))
        if pair not in grants:
            return False
        active = await db.scalar(
            select(models.Team.id)
            .join(models.Organization)
            .where(
                models.Team.id == pair[1],
                models.Team.organization_id == pair[0],
                models.Team.status == "active",
                models.Organization.status == "active",
                models.Organization.organization_type.in_({"school", "club"}),
            )
        )
        if active is None:
            return False
    return True


async def require_proof(
    db: AsyncSession, evidence_id: str, grants: frozenset[tuple[str, str]] | None
) -> None:
    proof = await db.get(models.GameCompletionEvidence, evidence_id)
    if proof is None or not await proof_allowed(db, proof, grants):
        raise denied(403)


async def _perform(
    db: AsyncSession,
    principal: models.RecoveryServicePrincipal,
    capability: str,
    payload: dict[str, Any],
) -> dict:
    owner = "service:" + principal.id
    candidate = payload.get("run_id")
    run_id = candidate if isinstance(candidate, str) else ""
    if capability == "run:create":
        return await ops.begin_run(db, run_id=run_id, owner=owner, limit=payload["limit"])
    if capability in {"status", "finish"}:
        function = ops.get_run if capability == "status" else ops.finish_run
        return await function(db, run_id=run_id, owner=owner)
    if capability == "reserve":
        reservation = await ops.reserve_next(db, run_id=run_id, owner=owner)
        return {"reservation": asdict(reservation) if reservation else None}
    if capability == "execute":
        attempt = await db.get(models.CompletionRecoveryAttempt, payload["attempt_id"])
        if attempt is None or attempt.run_id != run_id:
            raise denied(403)
        reservation = ops.Reservation(attempt.id, run_id, owner, attempt.evidence_id, attempt.fence)
        return {"outcome": await ops.execute_reserved(db, reservation)}
    if capability == "monitor":
        # Bounded, tenant-filtered metadata only; no private evidence or raw errors.
        rows = (
            await db.execute(
                select(models.GameCompletionDispatch, models.GameCompletionEvidence)
                .join(
                    models.GameCompletionEvidence,
                    models.GameCompletionEvidence.id == models.GameCompletionDispatch.evidence_id,
                )
                .order_by(
                    models.GameCompletionEvidence.occurred_at, models.GameCompletionEvidence.id
                )
                .limit(250)
            )
        ).all()
        counts: dict[str, int] = {}
        grants = _grants(principal.team_scopes)
        for dispatch, proof in rows:
            if await proof_allowed(db, proof, grants):
                counts[dispatch.state] = counts.get(dispatch.state, 0) + 1
        return {"counts": counts, "scan_limit": 250, "complete": len(rows) < 250}
    if capability in {"heartbeat", "incident:report"}:
        # Typed bounded reports only: no lease renewal, ack, or delivery claims.
        if run_id:
            await ops.get_run(db, run_id=run_id, owner=owner)
        return {"recorded": True, "code": payload.get("code", "alive")}
    raise denied(403)


async def invoke(
    db: AsyncSession, *, raw: str, capability: str, request_id: str, payload: dict
) -> dict:
    if capability not in CAPABILITIES or not IDENTIFIER.fullmatch(request_id):
        raise denied(403)
    fingerprint = digest(json.dumps([capability, payload], sort_keys=True, separators=(",", ":")))
    aborted = None
    # A failed execution rolls back ALL trial work, then records only an OR-1
    # aborted outcome in a NEW authorized transaction. Revocation blocks that too.
    while True:
        try:
            async with ops._transaction(db) as transaction:
                principal, token = await _authorize(db, raw, capability)
                transaction.tighten(
                    (ops._utc(token.expires_at) - await ops._clock(db)).total_seconds()
                )
                existing = await db.scalar(
                    select(models.RecoveryServiceAudit).where(
                        models.RecoveryServiceAudit.principal_id == principal.id,
                        models.RecoveryServiceAudit.request_id == request_id,
                    )
                )
                if existing:
                    if existing.request_hash != fingerprint or existing.operation != capability:
                        raise HTTPException(409, "Recovery request idempotency conflict")
                    # A receipt is not a grant. Rotation may have removed its
                    # Team even though this principal still has the capability.
                    if capability == "reserve" and existing.response.get("reservation"):
                        await require_proof(
                            db,
                            existing.response["reservation"]["evidence_id"],
                            _grants(principal.team_scopes),
                        )
                    elif capability == "execute":
                        previous_attempt = await db.get(
                            models.CompletionRecoveryAttempt, payload["attempt_id"]
                        )
                        if previous_attempt is None:
                            raise denied(403)
                        await require_proof(
                            db, previous_attempt.evidence_id, _grants(principal.team_scopes)
                        )
                    await _authorize(db, raw, capability)
                    return existing.response
                audit_id = str(uuid.uuid4())
                delegation = ops._delegated.set(transaction)
                actor = ops._service_actor.set((principal.id, token.id, audit_id))
                grants = ops._service_grants.set(_grants(principal.team_scopes))
                completion_audit = ops._service_completion_audit.set(None)
                try:
                    if aborted:
                        attempt = await db.get(
                            models.CompletionRecoveryAttempt, payload["attempt_id"]
                        )
                        run = await db.get(models.CompletionRecoveryRun, payload["run_id"])
                        if (
                            attempt is None
                            or run is None
                            or run.owner != "service:" + principal.id
                            or attempt.run_id != run.id
                        ):
                            raise denied(403)
                        await require_proof(db, attempt.evidence_id, _grants(principal.team_scopes))
                        result = {
                            "outcome": await ops._record_aborted(
                                db,
                                ops.Reservation(
                                    attempt.id,
                                    run.id,
                                    run.owner,
                                    attempt.evidence_id,
                                    attempt.fence,
                                ),
                                aborted,
                            )
                        }
                    else:
                        result = await _perform(db, principal, capability, payload)
                    await _authorize(db, raw, capability)
                    db.add(
                        models.RecoveryServiceAudit(
                            id=audit_id,
                            principal_id=principal.id,
                            token_id=token.id,
                            actor_kind="service",
                            operation=capability,
                            request_id=request_id,
                            request_hash=fingerprint,
                            response=result,
                            run_id=payload.get("run_id"),
                            attempt_id=payload.get("attempt_id"),
                            completion_audit_id=ops._service_completion_audit.get(),
                            recorded_at=await ops._clock(db),
                        )
                    )
                    await db.flush()
                    # OR-4 ingestion shares this authorization/receipt commit.
                    # A replay returns above and cannot duplicate incident events.
                    from backend.services.operational_incident_service import ingest_service

                    await ingest_service(
                        db,
                        principal_id=principal.id,
                        capability=capability,
                        payload=payload,
                        result=result,
                        audit_id=audit_id,
                        now=await ops._clock(db),
                    )
                    # Preserve OR-2's final authorization barrier after the
                    # additional OR-4 database work as well.
                    await _authorize(db, raw, capability)
                finally:
                    ops._service_completion_audit.reset(completion_audit)
                    ops._service_grants.reset(grants)
                    ops._service_actor.reset(actor)
                    ops._delegated.reset(delegation)
            return result
        except ops.StaleRecoveryLease:
            raise
        except (TimeoutError, ops.RecoveryDeferred) as exc:
            if capability != "execute" or aborted:
                raise
            aborted = "deadline" if isinstance(exc, TimeoutError) else "deferred"
