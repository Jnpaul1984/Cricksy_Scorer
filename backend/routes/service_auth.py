"""Default-off service issuance; never shares the human login protocol."""

from typing import Annotated

from backend.api.schemas.completion_recovery_service import TokenRequest
from backend.security_service import issue_token
from backend.sql_app.database import get_db
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession


class CredentialRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def sanitized(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # The application's general validation logger includes raw
                # inputs. Never send credential-body errors to that handler.
                raise HTTPException(422, "Invalid recovery service request") from None

        return sanitized


router = APIRouter(
    prefix="/api/service-auth", tags=["recovery-service"], route_class=CredentialRoute
)


@router.post("/token")
async def token(
    request: TokenRequest, response: Response, db: Annotated[AsyncSession, Depends(get_db)]
):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return await issue_token(
        db,
        **request.model_dump(exclude={"credential"}),
        credential=request.credential.get_secret_value(),
    )
