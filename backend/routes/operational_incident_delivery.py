"""Private delivery evidence, distinct from restricted recovery reporting."""

from typing import Annotated

from backend.routes.admin_incidents import Admin, Database
from backend.services.operational_notification_service import history
from fastapi import APIRouter, Query, Response

router = APIRouter(prefix="/api/admin/operational-incidents", tags=["operational-incidents"])


@router.get("/{incident_id}/deliveries")
async def deliveries(
    incident_id: str,
    response: Response,
    admin: Admin,
    db: Database,
    limit: Annotated[int, Query(ge=1, le=50)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    notification_id: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    before_sequence: Annotated[int | None, Query(ge=1)] = None,
):
    response.headers["Cache-Control"] = "no-store"
    return await history(
        db,
        user_id=admin.id,
        incident_id=incident_id,
        limit=limit,
        offset=offset,
        notification_id=notification_id,
        before_sequence=before_sequence,
    )
