"""Closed operational contracts: no arbitrary evidence, recipients or error text."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class IncidentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    expected_version: int = Field(ge=1, strict=True)
    action: Literal["acknowledge", "disposition", "resolve", "pause", "resume"]
    reason_code: Literal[
        "investigating",
        "awaiting_review",
        "verified_recovered",
        "false_positive",
        "duplicate",
        "safety_hold",
        "approved_resume",
    ]
