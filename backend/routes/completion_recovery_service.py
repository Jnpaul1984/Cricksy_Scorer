"""Restricted machine operations. Authorization happens inside the commit boundary."""

from typing import Annotated

from backend.api.schemas.completion_recovery_service import (
    CreateRunRequest,
    ExecuteRequest,
    OperationRequest,
    ReportRequest,
    RunRequest,
)
from backend.security_service import invoke
from backend.services.team_performance_recovery_operations import RecoveryDeferred
from backend.sql_app.database import get_db
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/api/service/completion-recovery", tags=["recovery-service"])
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
Database = Annotated[AsyncSession, Depends(get_db)]


async def _call(db, credentials, capability, request, response):
    response.headers["Cache-Control"] = "no-store"
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Recovery service authorization unavailable")
    try:
        return await invoke(
            db,
            raw=credentials.credentials,
            capability=capability,
            request_id=request.request_id,
            payload=request.model_dump(exclude={"request_id"}),
        )
    except RecoveryDeferred as exc:
        raise HTTPException(409, "Recovery operation deferred") from exc
    except TimeoutError as exc:
        raise HTTPException(503, "Recovery service deadline exceeded") from exc


@router.post("/monitor")
async def monitor(
    request: OperationRequest, response: Response, db: Database, credentials: Credentials
):
    return await _call(db, credentials, "monitor", request, response)


@router.post("/runs")
async def create_run(
    request: CreateRunRequest, response: Response, db: Database, credentials: Credentials
):
    return await _call(db, credentials, "run:create", request, response)


@router.post("/reserve")
async def reserve(request: RunRequest, response: Response, db: Database, credentials: Credentials):
    return await _call(db, credentials, "reserve", request, response)


@router.post("/execute")
async def execute(
    request: ExecuteRequest, response: Response, db: Database, credentials: Credentials
):
    return await _call(db, credentials, "execute", request, response)


@router.post("/status")
async def status(request: RunRequest, response: Response, db: Database, credentials: Credentials):
    return await _call(db, credentials, "status", request, response)


@router.post("/finish")
async def finish(request: RunRequest, response: Response, db: Database, credentials: Credentials):
    return await _call(db, credentials, "finish", request, response)


@router.post("/heartbeat")
async def heartbeat(
    request: ReportRequest, response: Response, db: Database, credentials: Credentials
):
    return await _call(db, credentials, "heartbeat", request, response)


@router.post("/incidents")
async def report_incident(
    request: ReportRequest, response: Response, db: Database, credentials: Credentials
):
    return await _call(db, credentials, "incident:report", request, response)
