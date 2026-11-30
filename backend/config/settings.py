from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import SettingsConfigDict

from backend.services.recovery_service_client import WorkerSettings

# Resolve relative to backend/ directory
_ROOT = Path(__file__).resolve().parent

_DEFAULT_CORS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "https://cricksy-ai.web.app",
    "https://cricksy-ai-web.app",
    "https://api.cricksy-ai.com",
    "https://cricksy-ai.com",
    "https://www.cricksy-ai.com",
    "https://dev.cricksy-ai.com",
]


class Settings(WorkerSettings):
    """Runtime configuration sourced from environment/Secrets Manager."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    API_TITLE: str = Field(default="Cricksy Scorer API", alias="CRICKSY_API_TITLE")
    DATABASE_URL: str = Field(..., alias="DATABASE_URL")
    APP_SECRET_KEY: str = Field(..., alias="APP_SECRET_KEY")
    BACKEND_CORS_ORIGINS: str = Field(
        default=",".join(_DEFAULT_CORS),
        alias="BACKEND_CORS_ORIGINS",
    )
    IN_MEMORY_DB: bool = Field(default=False, alias="CRICKSY_IN_MEMORY_DB")
    RECOVERY_SERVICE_AUTH_ENABLED: bool = False
    RECOVERY_SERVICE_MUTATIONS_ENABLED: bool = False
    RECOVERY_SERVICE_TOKEN_SECONDS: int = Field(default=300, ge=30, le=300)
    # OR-4 records/worker and delivery are independent, default-off gates.
    OPERATIONAL_INCIDENTS_ENABLED: bool = False
    INCIDENT_WORKER_ENABLED: bool = False
    INCIDENT_DELIVERY_ENABLED: bool = False
    INCIDENT_PENDING_SECONDS: int = Field(default=120, ge=120, le=86400)
    INCIDENT_HEARTBEAT_SECONDS: int = Field(default=180, ge=120, le=86400)
    INCIDENT_ACK_SECONDS: int = Field(default=300, ge=30, le=86400)
    INCIDENT_ESCALATION_SECONDS: int = Field(default=900, ge=60, le=86400)
    INCIDENT_POLL_SECONDS: int = Field(default=60, ge=1, le=300)
    INCIDENT_SCAN_LIMIT: int = Field(default=250, ge=1, le=250)
    INCIDENT_DELIVERY_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=5)
    INCIDENT_DELIVERY_LEASE_SECONDS: int = Field(default=30, ge=5, le=30)
    INCIDENT_NOTIFICATION_CHANNELS: tuple[str, ...] = ("email", "mobile")
    # Internal OR-1 primitives only: no route, worker or scheduler enables them.
    RECOVERY_MAX_SELECTED: int = Field(default=50, ge=1, le=50)
    RECOVERY_MAX_RETRIES: int = Field(default=5, ge=1, le=5)
    RECOVERY_RETRY_DELAYS_SECONDS: tuple[int, ...] = (60, 120, 300, 900, 1800)
    RECOVERY_PENDING_GRACE_SECONDS: int = Field(default=120, ge=120)
    RECOVERY_ITEM_SECONDS: float = Field(default=30, gt=0, le=30)
    RECOVERY_RUN_SECONDS: float = Field(default=120, gt=0, le=120)

    @model_validator(mode="after")
    def validate_recovery_limits(self):
        if (
            self.INCIDENT_WORKER_ENABLED or self.INCIDENT_DELIVERY_ENABLED
        ) and not self.OPERATIONAL_INCIDENTS_ENABLED:
            raise ValueError("Incident worker/delivery requires incident management")
        if (
            not self.INCIDENT_NOTIFICATION_CHANNELS
            or len(set(self.INCIDENT_NOTIFICATION_CHANNELS))
            != len(self.INCIDENT_NOTIFICATION_CHANNELS)
            or not set(self.INCIDENT_NOTIFICATION_CHANNELS) <= {"email", "mobile"}
        ):
            raise ValueError("Incident channels must be unique email/mobile values")
        if self.RECOVERY_SERVICE_MUTATIONS_ENABLED and not self.RECOVERY_SERVICE_AUTH_ENABLED:
            raise ValueError("Recovery service mutations require service authentication")
        delays = self.RECOVERY_RETRY_DELAYS_SECONDS
        if (
            len(delays) != self.RECOVERY_MAX_RETRIES
            or any(delay < 1 for delay in delays)
            or tuple(sorted(delays)) != delays
        ):
            raise ValueError("Recovery requires one positive progressive delay per retry")
        if self.RECOVERY_ITEM_SECONDS > self.RECOVERY_RUN_SECONDS:
            raise ValueError("Recovery item deadline exceeds run deadline")
        return self

    STATIC_ROOT: Path = Field(default=_ROOT / "static", alias="CRICKSY_STATIC_ROOT")
    SPONSORS_DIR: Path = Field(default=_ROOT / "static" / "sponsors", alias="CRICKSY_SPONSORS_DIR")
    SPONSOR_PLACEMENTS_ENABLED: bool = Field(
        default=False, alias="CRICKSY_SPONSOR_PLACEMENTS_ENABLED"
    )
    # Reporting is a separate, default-off pilot gate.  It never enables display.
    SPONSOR_AGGREGATE_REPORTING_ENABLED: bool = Field(
        default=False, alias="CRICKSY_SPONSOR_AGGREGATE_REPORTING_ENABLED"
    )
    # Owner-approved Block 4C categories. The global publication switch remains
    # disabled until a separate release authorization.
    SPONSOR_ALLOWED_CATEGORIES: str = Field(
        default="sports-equipment,education,ordinary-food-businesses,local-services",
        alias="CRICKSY_SPONSOR_ALLOWED_CATEGORIES",
    )
    SIO_CORS_ALLOWED_ORIGINS: str | list[str] = Field(
        default="*",
        alias="CRICKSY_SIO_CORS_ORIGINS",
    )
    LOG_LEVEL: str = Field(default="INFO", alias="CRICKSY_LOG_LEVEL")
    ENV: str = Field(default="development", alias="CRICKSY_ENV")
    ORGANIZATION_LOGO_ALLOWED_HOSTS: str = Field(
        default=(
            "cdn.example.com,cricksy-ai.com,www.cricksy-ai.com,"
            "cricksy-ai.web.app,cricksy-ai-web.app"
        ),
        alias="CRICKSY_ORGANIZATION_LOGO_ALLOWED_HOSTS",
    )
    COACH_REPORT_LLM_ENABLED: bool = Field(default=False, alias="CRICKSY_COACH_REPORT_LLM_ENABLED")
    COACH_REPORT_LLM_MODEL: str = Field(default="gpt-4", alias="CRICKSY_COACH_REPORT_LLM_MODEL")
    AWS_REGION: str = Field(default="us-east-1", alias="AWS_REGION")
    S3_COACH_VIDEOS_BUCKET: str = Field(default="", alias="S3_COACH_VIDEOS_BUCKET")
    COACH_PLUS_S3_PREFIX: str = Field(default="coach_plus", alias="COACH_PLUS_S3_PREFIX")
    S3_UPLOAD_URL_EXPIRES_SECONDS: int = Field(default=3600, alias="S3_UPLOAD_URL_EXPIRES_SECONDS")
    S3_STREAM_URL_EXPIRES_SECONDS: int = Field(default=300, alias="S3_STREAM_URL_EXPIRES_SECONDS")
    SQS_VIDEO_ANALYSIS_QUEUE_URL: str = Field(default="", alias="SQS_VIDEO_ANALYSIS_QUEUE_URL")

    # Coach Pro Plus analysis worker (DB-backed queue)
    COACH_PLUS_ANALYSIS_POLL_SECONDS: float = Field(
        default=1.0, alias="COACH_PLUS_ANALYSIS_POLL_SECONDS"
    )
    COACH_PLUS_DEEP_ANALYSIS_ENABLED: bool = Field(
        default=True, alias="COACH_PLUS_DEEP_ANALYSIS_ENABLED"
    )
    COACH_PLUS_REPETITION_SEGMENTATION_ENABLED: bool = Field(
        default=True, alias="COACH_PLUS_REPETITION_SEGMENTATION_ENABLED"
    )
    COACH_PLUS_PHASE_RECOGNITION_ENABLED: bool = Field(
        default=True, alias="COACH_PLUS_PHASE_RECOGNITION_ENABLED"
    )
    COACH_PLUS_QUICK_MAX_SECONDS: int = Field(default=30, alias="COACH_PLUS_QUICK_MAX_SECONDS")
    COACH_PLUS_STALE_JOB_THRESHOLD_SECONDS: int = Field(
        default=1800, alias="COACH_PLUS_STALE_JOB_THRESHOLD_SECONDS"
    )

    @field_validator("STATIC_ROOT", mode="before")
    @classmethod
    def _resolve_static_root(cls, value: Path | str | None) -> Path:
        if isinstance(value, Path):
            return value
        if value is None:
            return _ROOT / "static"
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return _ROOT / "static"
            return Path(stripped)
        return Path(value)

    @field_validator("SPONSORS_DIR", mode="before")
    @classmethod
    def _resolve_sponsors_dir(cls, value: Path | str | None) -> Path:
        if isinstance(value, Path):
            return value
        if value is None:
            return _ROOT / "static" / "sponsors"
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return _ROOT / "static" / "sponsors"
            return Path(stripped)
        return Path(value)

    @property
    def database_url(self) -> str:
        return self.DATABASE_URL

    @property
    def app_secret_key(self) -> str:
        return self.APP_SECRET_KEY

    @property
    def backend_cors_origins(self) -> str:
        return self.BACKEND_CORS_ORIGINS

    @property
    def organization_logo_allowed_hosts(self) -> frozenset[str]:
        return frozenset(
            host.strip().rstrip(".").lower()
            for host in self.ORGANIZATION_LOGO_ALLOWED_HOSTS.split(",")
            if host.strip()
        )

    @property
    def aws_region(self) -> str:
        return self.AWS_REGION

    @property
    def s3_coach_videos_bucket(self) -> str:
        return self.S3_COACH_VIDEOS_BUCKET

    @property
    def s3_upload_url_expires_seconds(self) -> int:
        return self.S3_UPLOAD_URL_EXPIRES_SECONDS

    @property
    def coach_plus_s3_prefix(self) -> str:
        return self.COACH_PLUS_S3_PREFIX

    @property
    def s3_stream_url_expires_seconds(self) -> int:
        return self.S3_STREAM_URL_EXPIRES_SECONDS

    @property
    def sqs_video_analysis_queue_url(self) -> str:
        return self.SQS_VIDEO_ANALYSIS_QUEUE_URL

    @property
    def coach_plus_analysis_poll_seconds(self) -> float:
        return self.COACH_PLUS_ANALYSIS_POLL_SECONDS

    @property
    def coach_plus_deep_analysis_enabled(self) -> bool:
        return self.COACH_PLUS_DEEP_ANALYSIS_ENABLED

    @property
    def coach_plus_repetition_segmentation_enabled(self) -> bool:
        return self.COACH_PLUS_REPETITION_SEGMENTATION_ENABLED

    @property
    def coach_plus_phase_recognition_enabled(self) -> bool:
        return self.COACH_PLUS_PHASE_RECOGNITION_ENABLED

    @property
    def coach_plus_quick_max_seconds(self) -> int:
        return self.COACH_PLUS_QUICK_MAX_SECONDS

    @property
    def coach_plus_stale_job_threshold_seconds(self) -> int:
        return self.COACH_PLUS_STALE_JOB_THRESHOLD_SECONDS


settings = Settings()
