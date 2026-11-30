"""Closed request contracts; no arbitrary commands, evidence or notification URLs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

Identifier = str


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    principal_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    credential: SecretStr
    nonce: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    purpose: Literal["completion-recovery"]
    audience: Literal["cricksy-recovery-api"]
    scopes: list[str] = Field(min_length=1, max_length=8)


class OperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class RunRequest(OperationRequest):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class CreateRunRequest(RunRequest):
    limit: int = Field(default=50, ge=1, le=50, strict=True)


class ExecuteRequest(RunRequest):
    attempt_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ReportRequest(OperationRequest):
    run_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    code: Literal["alive", "dispatch_failed", "pending_aging", "review_required", "worker_error"]
