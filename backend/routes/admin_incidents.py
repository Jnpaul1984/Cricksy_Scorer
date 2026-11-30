"""Human-only operational administration. Never accepts service authorization."""

from typing import Annotated, Literal

from backend.api.schemas.operational_incidents import IncidentAction
from backend.routes.admin import get_current_superadmin
from backend.services import operational_incident_service as incidents
from backend.sql_app import models
from backend.sql_app.database import get_db
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/api/admin/operational-incidents", tags=["operational-incidents"])
Admin = Annotated[models.User, Depends(get_current_superadmin)]


async def operational_db():
    # Separate from the authentication read transaction. Authority is checked
    # again under a user-row lock within each actual operation's transaction.
    async for db in get_db():
        yield db


Database = Annotated[AsyncSession, Depends(operational_db)]


@router.get("")
async def list_incidents(
    response: Response,
    admin: Admin,
    db: Database,
    limit: Annotated[int, Query(ge=1, le=50)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    state: Literal["open", "acknowledged", "resolved", "disposed"] | None = None,
):
    response.headers["Cache-Control"] = "no-store"
    return await incidents.listing(db, user_id=admin.id, limit=limit, offset=offset, state=state)


@router.get("/{incident_id}")
async def get_incident(
    incident_id: str,
    response: Response,
    admin: Admin,
    db: Database,
    before_sequence: Annotated[int | None, Query(ge=1)] = None,
):
    response.headers["Cache-Control"] = "no-store"
    return await incidents.detail(
        db, user_id=admin.id, incident_id=incident_id, before_sequence=before_sequence
    )


@router.post("/{incident_id}/actions")
async def act(
    incident_id: str, body: IncidentAction, response: Response, admin: Admin, db: Database
):
    response.headers["Cache-Control"] = "no-store"
    return await incidents.act(db, incident_id=incident_id, user_id=admin.id, action=body)
