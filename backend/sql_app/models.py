from __future__ import annotations

import datetime as dt
import enum
import uuid
from typing import Any, TypedDict

from pydantic import BaseModel
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.services.player_development_state import (
    normalize_player_development_plan_governance,
)

# Import security logging models for DB discovery (import module to register models)
from backend.sql_app import models_security  # noqa: F401

from .database import Base


class ArrayOrJSON(TypeDecorator):
    """Handle both ARRAY and JSON column types for backward compatibility.

    For PostgreSQL: Uses JSONB (works with current migrations)
    For SQLite: Uses JSON (SQLite doesn't support ARRAY)
    """

    impl = JSON  # Default to JSON for SQLite compatibility in tests
    cache_ok = True

    def load_dialect_impl(self, dialect):
        """Use JSONB for PostgreSQL, JSON for SQLite/others."""
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.JSONB())
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value, dialect):
        """Convert Python list to appropriate format for database."""
        if value is None:
            return None
        # Return list directly - dialect-specific handling will take care of it
        if isinstance(value, list):
            return value
        return value

    def process_result_value(self, value, dialect):
        """Convert DB value (ARRAY or JSON) to Python list when reading."""
        if value is None:
            return []
        # Already a list from PostgreSQL ARRAY or JSON
        if isinstance(value, list):
            return value
        # Handle JSON strings
        if isinstance(value, str):
            import json

            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                try:
                    import ast

                    return ast.literal_eval(value)
                except (ValueError, SyntaxError):
                    return [value] if value else []
        return value if isinstance(value, list) else []


UTC = getattr(dt, "UTC", dt.UTC)


# -----------------------------
# Enums (align with Snapshot)
# -----------------------------


class GameStatus(str, enum.Enum):
    not_started = "not_started"
    started = "started"  # <-- add
    in_progress = "in_progress"
    innings_break = "innings_break"  # <-- add
    live = "live"  # <-- add (your code checks for this)
    completed = "completed"
    abandoned = "abandoned"


# Keep existing contributor roles
class GameContributorRoleEnum(str, enum.Enum):
    scorer = "scorer"
    commentary = "commentary"
    analytics = "analytics"


class RoleEnum(str, enum.Enum):
    free = "free"
    player_pro = "player_pro"
    coach_pro = "coach_pro"
    coach_pro_plus = "coach_pro_plus"
    analyst_pro = "analyst_pro"
    org_pro = "org_pro"
    venue_admin = "venue_admin"  # NEW: Ground/facility administrators


class PlayerCoachingNoteVisibility(str, enum.Enum):
    private_to_coach = "private_to_coach"
    org_only = "org_only"


class FanFavoriteType(str, enum.Enum):
    player = "player"
    team = "team"


class PlayerDevelopmentPlanStatus(str, enum.Enum):
    draft = "draft"
    active = "active"
    paused = "paused"
    completed = "completed"
    archived = "archived"


class PlayerDevelopmentSourceType(str, enum.Enum):
    match_data = "match_data"
    video_analysis = "video_analysis"
    coach_note = "coach_note"
    ai_insight = "ai_insight"
    manual = "manual"


class PlayerDevelopmentSeverity(str, enum.Enum):
    low = "low"
    medium = "medium"
    high = "high"


class PlayerDevelopmentApprovalState(str, enum.Enum):
    not_required = "not_required"
    pending_review = "pending_review"
    approved = "approved"
    rejected = "rejected"
    changes_requested = "changes_requested"


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    email: Mapped[str] = mapped_column(String, nullable=False, unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    role: Mapped[RoleEnum] = mapped_column(
        SAEnum(RoleEnum, name="user_role"),
        default=RoleEnum.free,
        server_default=RoleEnum.free.value,
        nullable=False,
    )
    subscription_plan: Mapped[RoleEnum | None] = mapped_column(
        SAEnum(RoleEnum, name="user_role", create_type=False),
        nullable=True,
    )
    org_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    beta_tag: Mapped[str | None] = mapped_column(String, nullable=True)
    requires_password_change: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    password_changed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    fan_matches: Mapped[list[Game]] = relationship(back_populates="created_by_user")
    fan_favorites: Mapped[list[FanFavorite]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    public_entity_favorites: Mapped[list[PublicEntityFavorite]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    coach_assignments: Mapped[list[CoachPlayerAssignment]] = relationship(
        back_populates="coach_user", cascade="all, delete-orphan"
    )
    coaching_sessions: Mapped[list[CoachingSession]] = relationship(
        back_populates="coach_user", cascade="all, delete-orphan"
    )
    player_development_plans: Mapped[list[PlayerDevelopmentPlan]] = relationship(
        back_populates="coach_user", cascade="all, delete-orphan"
    )
    player_development_interventions: Mapped[list[PlayerDevelopmentIntervention]] = relationship(
        back_populates="coach_user", cascade="all, delete-orphan"
    )
    player_drill_assignments: Mapped[list[PlayerDrillAssignment]] = relationship(
        back_populates="coach_user", cascade="all, delete-orphan"
    )
    player_progress_checkpoints: Mapped[list[PlayerProgressCheckpoint]] = relationship(
        back_populates="coach_user", cascade="all, delete-orphan"
    )


class Organization(Base):
    """Authoritative tenant record for a school organization."""

    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint(
            "organization_type IN ('school', 'club')",
            name="ck_organizations_type",
        ),
        CheckConstraint(
            "status IN ('active', 'suspended', 'archived')",
            name="ck_organizations_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    organization_type: Mapped[str] = mapped_column(
        String(32), default="school", server_default="school", nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    memberships: Mapped[list[OrganizationMembership]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    entitlements: Mapped[list[OrganizationEntitlement]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    public_settings: Mapped[OrganizationPublicSettings | None] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )


class OrganizationPublicSettings(Base):
    """Default-private publication contract for an organization's public identity."""

    __tablename__ = "organization_public_settings"
    __table_args__ = (
        CheckConstraint(
            "publication_state IN ('unpublished', 'published')",
            name="ck_organization_public_settings_state",
        ),
        CheckConstraint(
            "publication_version >= 1",
            name="ck_organization_public_settings_version",
        ),
        CheckConstraint(
            "branding_version >= 1",
            name="ck_organization_public_settings_branding_version",
        ),
        CheckConstraint(
            "logo_url IS NULL OR (length(logo_url) <= 2048 AND "
            "logo_url LIKE 'https://%' AND logo_url NOT LIKE '%<%' AND "
            "logo_url NOT LIKE '%>%')",
            name="ck_organization_public_settings_logo_url",
        ),
        CheckConstraint(
            "logo_alt_text IS NULL OR (length(logo_alt_text) <= 120 AND "
            "logo_alt_text NOT LIKE '%<%' AND logo_alt_text NOT LIKE '%>%')",
            name="ck_organization_public_settings_logo_alt_text",
        ),
        CheckConstraint(
            "(logo_url IS NULL AND logo_alt_text IS NULL) OR "
            "(logo_url IS NOT NULL AND logo_alt_text IS NOT NULL)",
            name="ck_organization_public_settings_logo_pair",
        ),
        Index(
            "ix_organization_public_settings_public_lookup",
            "public_identifier",
            "publication_state",
        ),
    )

    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True, nullable=False
    )
    public_identifier: Mapped[str] = mapped_column(String(28), unique=True, nullable=False)
    publication_state: Mapped[str] = mapped_column(
        String(16), default="unpublished", server_default="unpublished", nullable=False
    )
    publication_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    unpublished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    published_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    unpublished_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    logo_url: Mapped[str | None] = mapped_column(String(2048))
    logo_alt_text: Mapped[str | None] = mapped_column(String(120))
    branding_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    branding_updated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    branding_updated_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    organization: Mapped[Organization] = relationship(back_populates="public_settings")


class OrganizationCompetitionPublication(Base):
    """Explicit default-private publication state for one organization competition."""

    __tablename__ = "organization_competition_publications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["competition_id", "organization_id"],
            ["tournaments.id", "tournaments.organization_id"],
            ondelete="CASCADE",
            name="fk_org_comp_publication_tournament_org",
        ),
        CheckConstraint(
            "publication_state IN ('unpublished', 'published')",
            name="ck_organization_competition_publications_state",
        ),
        CheckConstraint(
            "publication_version >= 1",
            name="ck_organization_competition_publications_version",
        ),
        Index(
            "ix_organization_competition_publications_public_lookup",
            "organization_id",
            "publication_state",
        ),
    )

    competition_id: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    public_key: Mapped[str] = mapped_column(
        String(28), unique=True, default=lambda: f"cmp_{uuid.uuid4().hex[:24]}", nullable=False
    )
    publication_state: Mapped[str] = mapped_column(
        String(16), default="unpublished", server_default="unpublished", nullable=False
    )
    publication_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    unpublished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    published_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    unpublished_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PublicEntityFavorite(Base):
    """A staff user's private reference to a currently-public entity only."""

    __tablename__ = "public_entity_favorites"
    __table_args__ = (
        CheckConstraint(
            "subject_kind IN ('organization', 'team', 'competition')",
            name="ck_public_entity_favorites_subject_kind",
        ),
        UniqueConstraint(
            "user_id",
            "subject_kind",
            "subject_public_key",
            name="uq_public_entity_favorites_user_subject",
        ),
        Index("ix_public_entity_favorites_user_created", "user_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_public_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    user: Mapped[User] = relationship(back_populates="public_entity_favorites")


class OrganizationMembership(Base):
    """A user's scoped role within one organization."""

    __tablename__ = "organization_memberships"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "user_id",
            name="uq_organization_memberships_organization_user",
        ),
        CheckConstraint(
            "role IN ('owner', 'admin', 'coach', 'scorer', 'viewer')",
            name="ck_organization_memberships_role",
        ),
        CheckConstraint(
            "status IN ('active', 'disabled')",
            name="ck_organization_memberships_status",
        ),
        Index(
            "ix_organization_memberships_user_status",
            "user_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    organization: Mapped[Organization] = relationship(back_populates="memberships")


class OrganizationEntitlement(Base):
    """An organization-owned plan grant, separate from personal user plans."""

    __tablename__ = "organization_entitlements"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "plan_key",
            name="uq_organization_entitlements_organization_plan",
        ),
        CheckConstraint(
            "plan_key IN ('school_free', 'club_free')",
            name="ck_organization_entitlements_plan_key",
        ),
        CheckConstraint(
            "status IN ('active', 'disabled')",
            name="ck_organization_entitlements_status",
        ),
        CheckConstraint(
            "source IN ('system', 'admin', 'billing')",
            name="ck_organization_entitlements_source",
        ),
        Index(
            "ix_organization_entitlements_organization_status",
            "organization_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    plan_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    effective_from: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    effective_until: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    organization: Mapped[Organization] = relationship(back_populates="entitlements")


class OrganizationTeamPerformanceGrant(Base):
    """Default-off, auditable operator grant for the private Team Performance pilot."""

    __tablename__ = "organization_team_performance_grants"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'expired', 'revoked')",
            name="ck_org_team_performance_grant_status",
        ),
        CheckConstraint(
            "length(trim(grant_reason)) > 0",
            name="ck_org_team_performance_grant_reason",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until > effective_from",
            name="ck_org_team_performance_grant_validity",
        ),
        CheckConstraint(
            "(status = 'revoked' AND revoked_by_user_id IS NOT NULL "
            "AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL "
            "AND length(trim(revocation_reason)) > 0) "
            "OR (status != 'revoked' AND revoked_by_user_id IS NULL "
            "AND revoked_at IS NULL AND revocation_reason IS NULL)",
            name="ck_org_team_performance_grant_revocation_audit",
        ),
        Index(
            "ix_org_team_performance_grant_org_status",
            "organization_id",
            "status",
        ),
        Index(
            "uq_org_team_performance_one_active_grant",
            "organization_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    effective_from: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    effective_until: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    granted_by_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    grant_reason: Mapped[str] = mapped_column(Text, nullable=False)
    granted_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class TeamPerformanceTrialAvailability(Base):
    """Independent, default-off Cricksy-controlled trial availability."""

    __tablename__ = "team_performance_trial_availability"
    __table_args__ = (
        CheckConstraint(
            "status IN ('enabled', 'revoked')", name="ck_team_trial_availability_status"
        ),
    )

    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    changed_by_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    changed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TeamPerformanceTrialAvailabilityEvent(Base):
    """Append-only record of platform availability decisions."""

    __tablename__ = "team_performance_trial_availability_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TeamPerformanceTrial(Base):
    """One lifetime trial identity per organization-owned Team."""

    __tablename__ = "team_performance_trials"
    __table_args__ = (
        UniqueConstraint("organization_id", "team_id", name="uq_team_trial_organization_team"),
        CheckConstraint(
            "state IN ('active', 'exhausted', 'expired', 'revoked', 'review_required')",
            name="ck_team_trial_state",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    team_id: Mapped[str] = mapped_column(
        ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    activated_by_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    activated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    venue_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    activation_local_date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    report_access_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    prerequisite_sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)


class TeamPerformanceTrialEvent(Base):
    """Append-only policy and consumption history; no credit is deleted."""

    __tablename__ = "team_performance_trial_events"
    __table_args__ = (
        UniqueConstraint("trial_id", "event_key", name="uq_team_trial_event_key"),
        Index("ix_team_trial_events_trial_time", "trial_id", "recorded_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    trial_id: Mapped[str] = mapped_column(
        ForeignKey("team_performance_trials.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    event_key: Mapped[str] = mapped_column(String(160), nullable=False)
    game_id: Mapped[str | None] = mapped_column(ForeignKey("games.id", ondelete="RESTRICT"))
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TeamPerformanceTrialConsumption(Base):
    """Immutable Game claim; compensating reversal is a separate trial event."""

    __tablename__ = "team_performance_trial_consumptions"
    __table_args__ = (
        UniqueConstraint("trial_id", "game_id", name="uq_team_trial_consumed_game"),
        UniqueConstraint("trial_id", "completion_event_id", name="uq_team_trial_completion_event"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    trial_id: Mapped[str] = mapped_column(
        ForeignKey("team_performance_trials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    game_id: Mapped[str] = mapped_column(
        ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    completion_event_id: Mapped[str] = mapped_column(
        ForeignKey("team_performance_trial_completions.id", ondelete="RESTRICT"), nullable=False
    )
    played_date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    metadata_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    ledger_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TeamPerformanceTrialCompletion(Base):
    """Server-recorded transition evidence captured after Free completion commits."""

    __tablename__ = "team_performance_trial_completions"
    __table_args__ = (
        UniqueConstraint("trial_id", "game_id", name="uq_team_trial_completion_game"),
        Index("ix_team_trial_completion_order", "trial_id", "completed_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    trial_id: Mapped[str] = mapped_column(
        ForeignKey("team_performance_trials.id", ondelete="RESTRICT"), nullable=False
    )
    game_id: Mapped[str] = mapped_column(
        ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    completed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class TeamPerformanceTrialSnapshot(Base):
    """Immutable, scoped rendered report for one valid consumed Game."""

    __tablename__ = "team_performance_trial_snapshots"
    __table_args__ = (Index("ix_team_trial_snapshot_trial_ordinal", "trial_id", "ordinal"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    trial_id: Mapped[str] = mapped_column(
        ForeignKey("team_performance_trials.id", ondelete="RESTRICT"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# -----------------------------
# Helpers for safe JSON defaults
# (avoid default={} or default=[])
# -----------------------------


def _empty_dict() -> dict[str, Any]:
    return {}


def _empty_list() -> list[Any]:
    return []


def _empty_extras() -> dict[str, int]:
    # Matches Snapshot.extras shape
    return {
        "wides": 0,
        "no_balls": 0,
        "byes": 0,
        "leg_byes": 0,
        "penalty": 0,
        "total": 0,
    }


# -----------------------------
# Optional typed helpers
# -----------------------------


class TeamPlayer(TypedDict, total=False):
    id: str
    name: str


class TeamJSON(TypedDict, total=False):
    name: str
    players: list[TeamPlayer]


# -----------------------------
# Core Game model
# -----------------------------


class GameCompletionEvidence(Base):
    """Immutable first-completion proof, written in the Game transaction."""

    __tablename__ = "game_completion_evidence"
    __table_args__ = (Index("ix_game_completion_time", "occurred_at"),)
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    game_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    occurred_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    scopes: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class GameCompletionDispatch(Base):
    """Mutable delivery bookkeeping; source evidence and audit remain immutable."""

    __tablename__ = "game_completion_dispatch"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pending', 'processed', 'failed', 'review_required')",
            name="ck_completion_dispatch_state",
        ),
        CheckConstraint("attempts >= 0", name="ck_completion_dispatch_attempts"),
        Index("ix_completion_dispatch_state", "state"),
    )
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_attempt_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))


class GameCompletionRecoveryAudit(Base):
    """Append-only automatic and operator dispatch outcomes; no raw error text."""

    __tablename__ = "game_completion_recovery_audit"
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CompletionRecoveryControl(Base):
    """One logical automatic run; initially paused. Never match evidence."""

    __tablename__ = "completion_recovery_control"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    owner_run_id: Mapped[str | None] = mapped_column(String)
    lease_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    cursor_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    cursor_id: Mapped[str | None] = mapped_column(String)


class CompletionRecoveryRun(Base):
    __tablename__ = "completion_recovery_runs"
    __table_args__ = (
        CheckConstraint(
            "selected >= 0 AND selected <= selection_limit", name="ck_recovery_selected"
        ),
        CheckConstraint("selection_limit BETWEEN 1 AND 50", name="ck_recovery_selection_limit"),
        CheckConstraint(
            "state IN ('running', 'finished', 'interrupted', 'timed_out')",
            name="ck_recovery_run_state",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    selected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selection_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CompletionRecoveryProofState(Base):
    """Automatic accounting only; immediate/manual dispatches never debit it."""

    __tablename__ = "completion_recovery_proof_state"
    __table_args__ = (
        CheckConstraint("retries_reserved BETWEEN 0 AND 5", name="ck_recovery_retry_budget"),
    )
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"), primary_key=True
    )
    initial_reserved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retries_reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_eligible_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lease_run_id: Mapped[str | None] = mapped_column(String)
    lease_fence: Mapped[int | None] = mapped_column(BigInteger)
    lease_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class CompletionRecoveryAttempt(Base):
    """Durable reservation/result projection; immutable transitions are audited."""

    __tablename__ = "completion_recovery_attempts"
    __table_args__ = (
        UniqueConstraint("evidence_id", "ordinal", name="uq_recovery_proof_ordinal"),
        UniqueConstraint("run_id", "evidence_id", name="uq_recovery_run_proof"),
        CheckConstraint("ordinal BETWEEN 0 AND 5", name="ck_recovery_attempt_ordinal"),
        CheckConstraint("dispatch_attempts >= 0", name="ck_recovery_dispatch_version"),
        CheckConstraint(
            "outcome IN ('reserved', 'processed', 'failed', 'review_required', 'deferred', "
            "'interrupted', 'deadline', 'superseded')",
            name="ck_recovery_attempt_outcome",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id: Mapped[str] = mapped_column(
        ForeignKey("completion_recovery_runs.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    dispatch_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False, default="reserved")
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class CompletionRecoveryOperationAudit(Base):
    """Append-only operational history; does not impersonate a service identity."""

    __tablename__ = "completion_recovery_operation_audit"
    __table_args__ = (
        ForeignKeyConstraint(
            ["service_audit_id", "service_principal_id", "service_token_id"],
            [
                "recovery_service_audit.id",
                "recovery_service_audit.principal_id",
                "recovery_service_audit.token_id",
            ],
            name="fk_recovery_operation_service_actor",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "(service_principal_id IS NULL AND service_token_id IS NULL "
            "AND service_audit_id IS NULL) OR "
            "(actor_user_id IS NULL AND service_principal_id IS NOT NULL AND "
            "service_token_id IS NOT NULL AND service_audit_id IS NOT NULL)",
            name="ck_recovery_operation_actor",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("completion_recovery_runs.id", ondelete="RESTRICT"), index=True
    )
    evidence_id: Mapped[str | None] = mapped_column(
        ForeignKey("game_completion_evidence.id", ondelete="RESTRICT")
    )
    attempt_id: Mapped[str | None] = mapped_column(
        ForeignKey("completion_recovery_attempts.id", ondelete="RESTRICT")
    )
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    service_principal_id: Mapped[str | None] = mapped_column(
        ForeignKey("recovery_service_principals.id", ondelete="RESTRICT")
    )
    service_token_id: Mapped[str | None] = mapped_column(
        ForeignKey("recovery_service_tokens.id", ondelete="RESTRICT")
    )
    service_audit_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "recovery_service_audit.id", ondelete="RESTRICT", deferrable=True, initially="DEFERRED"
        )
    )
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RecoveryServicePrincipal(Base):
    """No User relationship or administrator privileges; enrollment starts inactive."""

    __tablename__ = "recovery_service_principals"
    __table_args__ = (CheckConstraint("epoch >= 1", name="ck_service_epoch"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    credential_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    credential_expires_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    capabilities: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    team_scopes: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RecoveryServiceToken(Base):
    """Immutable token facts. Revocation uses the principal epoch, never audit edits."""

    __tablename__ = "recovery_service_tokens"
    __table_args__ = (
        UniqueConstraint("id", "principal_id", name="uq_service_token_actor"),
        UniqueConstraint("principal_id", "nonce", name="uq_service_token_nonce"),
        CheckConstraint("epoch >= 1", name="ck_service_token_epoch"),
        CheckConstraint(
            "expires_at > issued_at AND expires_at <= issued_at + interval '300 seconds'",
            name="ck_service_token_lifetime",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "purpose = 'completion-recovery' AND audience = 'cricksy-recovery-api'",
            name="ck_service_token_purpose",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    principal_id: Mapped[str] = mapped_column(
        ForeignKey("recovery_service_principals.id", ondelete="RESTRICT"), nullable=False
    )
    digest: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False)
    audience: Mapped[str] = mapped_column(String(40), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False)
    issued_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RecoveryServiceAudit(Base):
    """Append-only lifecycle and idempotent operation results, with actual actors."""

    __tablename__ = "recovery_service_audit"
    __table_args__ = (
        UniqueConstraint("id", "principal_id", "token_id", name="uq_service_audit_actor"),
        ForeignKeyConstraint(
            ["token_id", "principal_id"],
            ["recovery_service_tokens.id", "recovery_service_tokens.principal_id"],
            name="fk_service_audit_token_actor",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("principal_id", "request_id", name="uq_service_request"),
        CheckConstraint(
            "(actor_kind = 'human' AND actor_user_id IS NOT NULL "
            "AND token_id IS NULL AND request_id IS NULL) OR "
            "(actor_kind = 'service' AND actor_user_id IS NULL AND token_id IS NOT NULL "
            "AND request_id IS NOT NULL AND request_hash IS NOT NULL)",
            name="ck_service_audit_actor",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    principal_id: Mapped[str] = mapped_column(
        ForeignKey("recovery_service_principals.id", ondelete="RESTRICT"), nullable=False
    )
    token_id: Mapped[str | None] = mapped_column(
        ForeignKey("recovery_service_tokens.id", ondelete="RESTRICT")
    )
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    response: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("completion_recovery_runs.id", ondelete="RESTRICT")
    )
    attempt_id: Mapped[str | None] = mapped_column(
        ForeignKey("completion_recovery_attempts.id", ondelete="RESTRICT")
    )
    completion_audit_id: Mapped[str | None] = mapped_column(
        ForeignKey("game_completion_recovery_audit.id", ondelete="RESTRICT")
    )
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OperationalIncidentControl(Base):
    __tablename__ = "operational_incident_control"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    proof_cursor: Mapped[str | None] = mapped_column(String)
    principal_cursor: Mapped[str | None] = mapped_column(String)
    scanned_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class OperationalIncident(Base):
    __tablename__ = "operational_incidents"
    __table_args__ = (
        CheckConstraint(
            "source_kind IN ('service','dispatch') AND code IN "
            "('dispatch_failed','review_required','pending_aging','worker_error',"
            "'monitor_incomplete','heartbeat_missing')",
            name="ck_incident_source_code",
        ),
        CheckConstraint(
            "state IN ('open','acknowledged','resolved','disposed')", name="ck_incident_state"
        ),
        CheckConstraint("severity IN ('warning','critical')", name="ck_incident_severity"),
        CheckConstraint(
            "version >= 1 AND occurrences >= 1 AND escalation >= 0", name="ck_incident_counters"
        ),
        Index("ix_incident_due", "state", "escalate_at"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    dedup_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    source_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    source_id: Mapped[str] = mapped_column(String, nullable=False)
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False)
    escalation: Mapped[int] = mapped_column(Integer, nullable=False)
    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledge_by: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    escalate_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OperationalIncidentEvent(Base):
    __tablename__ = "operational_incident_events"
    __table_args__ = (
        CheckConstraint(
            "sequence >= 1 AND kind IN ('detected','observed','reopened','escalated',"
            "'acknowledge','disposition','resolve','pause','resume')",
            name="ck_incident_event_kind",
        ),
        CheckConstraint(
            "(actor_kind='human' AND request_key IS NOT NULL AND request_hash IS NOT NULL "
            "AND source_audit_id IS NULL) OR (actor_kind='service' AND source_audit_id IS NOT NULL "
            "AND request_key IS NULL AND request_hash IS NULL) OR (actor_kind='system' "
            "AND source_audit_id IS NULL AND request_key IS NULL AND request_hash IS NULL)",
            name="ck_incident_event_receipt",
        ),
        UniqueConstraint("incident_id", "sequence", name="uq_incident_sequence"),
        CheckConstraint(
            "actor_kind IN ('human','service','system')", name="ck_incident_actor_kind"
        ),
        CheckConstraint(
            "(actor_kind='human' AND actor_user_id IS NOT NULL AND principal_id IS NULL) OR "
            "(actor_kind='service' AND actor_user_id IS NULL AND principal_id IS NOT NULL) OR "
            "(actor_kind='system' AND actor_user_id IS NULL AND principal_id IS NULL)",
            name="ck_incident_actor",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey("operational_incidents.id", ondelete="RESTRICT"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    principal_id: Mapped[str | None] = mapped_column(
        ForeignKey("recovery_service_principals.id", ondelete="RESTRICT")
    )
    source_audit_id: Mapped[str | None] = mapped_column(
        ForeignKey("recovery_service_audit.id", ondelete="RESTRICT")
    )
    request_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    request_hash: Mapped[str | None] = mapped_column(String(64))
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OperationalMonitorState(Base):
    __tablename__ = "operational_monitor_state"
    principal_id: Mapped[str] = mapped_column(
        ForeignKey("recovery_service_principals.id", ondelete="RESTRICT"), primary_key=True
    )
    last_heartbeat_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    last_scan_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    complete: Mapped[bool | None] = mapped_column(Boolean)


class OperationalNotification(Base):
    __tablename__ = "operational_notification_outbox"
    __table_args__ = (
        CheckConstraint(
            "(state='leased' AND lease_id IS NOT NULL AND lease_until IS NOT NULL) OR "
            "(state!='leased' AND lease_id IS NULL AND lease_until IS NULL)",
            name="ck_notification_lease",
        ),
        UniqueConstraint("event_id", "channel", "target", name="uq_incident_notification"),
        CheckConstraint(
            "state IN ('pending','leased','unknown','delivered','failed')",
            name="ck_notification_state",
        ),
        CheckConstraint(
            "channel IN ('email','mobile') AND target IN ('primary','backup')",
            name="ck_notification_target",
        ),
        CheckConstraint(
            "send_count BETWEEN 0 AND 5 AND sequence >= 0", name="ck_notification_budget"
        ),
        Index("ix_notification_due", "state", "next_attempt_at"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey("operational_incidents.id", ondelete="RESTRICT"), nullable=False
    )
    event_id: Mapped[str] = mapped_column(
        ForeignKey("operational_incident_events.id", ondelete="RESTRICT"), nullable=False
    )
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    send_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_id: Mapped[str | None] = mapped_column(String)
    lease_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OperationalNotificationAttempt(Base):
    __tablename__ = "operational_notification_attempts"
    __table_args__ = (
        CheckConstraint("deadline_at > started_at", name="ck_notification_attempt_time"),
        UniqueConstraint("notification_id", "sequence", name="uq_notification_attempt"),
        CheckConstraint(
            "kind IN ('send','reconcile') AND sequence >= 1", name="ck_notification_attempt"
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    notification_id: Mapped[str] = mapped_column(
        ForeignKey("operational_notification_outbox.id", ondelete="RESTRICT"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OperationalNotificationReceipt(Base):
    __tablename__ = "operational_notification_receipts"
    __table_args__ = (
        CheckConstraint(
            "receipt_digest IS NULL OR length(receipt_digest)=64",
            name="ck_notification_receipt_digest",
        ),
        UniqueConstraint("attempt_id", name="uq_notification_receipt"),
        CheckConstraint(
            "outcome IN ('delivered','retryable','unknown','permanent')",
            name="ck_notification_outcome",
        ),
        CheckConstraint(
            "outcome != 'delivered' OR receipt_digest IS NOT NULL",
            name="ck_notification_delivery_proof",
        ),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("operational_notification_attempts.id", ondelete="RESTRICT"), nullable=False
    )
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    receipt_digest: Mapped[str | None] = mapped_column(String(64))
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Game(Base):
    __tablename__ = "games"

    # Identifiers
    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True
    )

    # Existing team JSON (name + players[{id,name}, ...])
    team_a: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)
    team_b: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)

    # --- Match Setup Fields ---
    match_type: Mapped[str] = mapped_column(
        String, default="custom", nullable=False
    )  # e.g., T20, ODI, Test, custom
    # Deliberately separate from match_type: B1 persists the dormant purpose,
    # but does not wire any creation or scoring behavior to it yet.
    match_purpose: Mapped[str] = mapped_column(
        String(16), default="official", server_default="official", nullable=False
    )
    match_rules: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Private-practice-only start metadata. This is deliberately separate from
    # B1's versioned match_rules contract and uses side keys rather than names.
    practice_start_context: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Private-practice workflow concurrency token.  It is deliberately kept
    # outside the immutable rules and start-context contracts.
    practice_workflow_revision: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    practice_innings_history: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True
    )
    overs_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None for unlimited
    actual_played_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    played_date_trust_state: Mapped[str] = mapped_column(
        String(16), default="unknown", server_default="unknown", nullable=False
    )
    played_date_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    original_overs_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    original_format_trust_state: Mapped[str] = mapped_column(
        String(24), default="unknown", server_default="unknown", nullable=False
    )
    original_format_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    team_performance_metadata_revision: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    days_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)  # For multi-day matches
    dls_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )  # Duckworth-Lewis-Stern toggle
    interruptions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )  # list of events
    overs_per_day: Mapped[int | None] = mapped_column(Integer, nullable=True)

    toss_winner_team: Mapped[str | None] = mapped_column(String, nullable=True)
    decision: Mapped[str | None] = mapped_column(String, nullable=True)
    batting_team_name: Mapped[str | None] = mapped_column(String, nullable=True)
    bowling_team_name: Mapped[str | None] = mapped_column(String, nullable=True)

    # Align with Snapshot.status
    status: Mapped[GameStatus] = mapped_column(
        SAEnum(GameStatus, name="game_status"),
        default=GameStatus.not_started,
        nullable=False,
    )

    # Running total for *current innings* (recomputed when innings changes)
    total_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_wickets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    overs_completed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    balls_this_over: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    current_striker_id: Mapped[str | None] = mapped_column(String, nullable=True)
    current_non_striker_id: Mapped[str | None] = mapped_column(String, nullable=True)

    # --- Team roles (NEW already present; keep) ---
    team_a_captain_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    team_a_keeper_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    team_b_captain_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    team_b_keeper_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    # --- Live context for Snapshot (NEW) ---
    current_bowler_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # whoâ€™s bowling now (optional)
    last_ball_bowler_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # bowler of most recent ball

    # Extras totals for the *current innings* (fast access for snapshot/extras)
    extras_totals: Mapped[dict[str, int]] = mapped_column(
        JSON, default=_empty_extras, nullable=False
    )

    # Fall of wickets (array of {score_at_fall, over, batter_id})
    fall_of_wickets: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )

    # Optional caches (compute on the fly; keep persisted for convenience)
    phases: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )  # {powerplay|middle|death: {...}}
    projections: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )  # rr_current, rr_last_5_overs, etc.

    # Chase context (nullable when not chasing)
    target: Mapped[int | None] = mapped_column(Integer, nullable=True)
    par_score: Mapped[int | None] = mapped_column(Integer, nullable=True)  # if you wire DLS
    required_run_rate: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # computed; convenience

    # --- Deliveries ledger ---
    # per-ball dicts with dismissal, extras, etc. (authoritative event store)
    deliveries: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )

    # Per-player tallies (you already had; ensure safe defaults)
    batting_scorecard: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )
    bowling_scorecard: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )

    # Innings / result
    current_inning: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    first_inning_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result: Mapped[str | None] = mapped_column(String, nullable=True)
    publication_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    public_scorecard_identifier: Mapped[str] = mapped_column(
        String(28), unique=True, default=lambda: f"sc_{uuid.uuid4().hex[:24]}", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_fan_match: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    created_by_user: Mapped[User | None] = relationship(back_populates="fan_matches")

    # Relationship backref from GameContributor is set below
    contributors: Mapped[list[GameContributor]] = relationship(
        back_populates="game", cascade="all, delete-orphan"
    )

    # Innings grades relationship
    innings_grades: Mapped[list[InningsGrade]] = relationship(
        back_populates="game", cascade="all, delete-orphan"
    )

    # Pressure points relationship
    pressure_points: Mapped[list[PressurePoint]] = relationship(
        back_populates="game", cascade="all, delete-orphan"
    )

    # Phase predictions relationship
    phase_predictions: Mapped[list[PhasePrediction]] = relationship(
        back_populates="game", cascade="all, delete-orphan"
    )

    # New relationships for analytics routes
    batting_scorecards: Mapped[list[BattingScorecard]] = relationship(
        back_populates="game", cascade="all, delete-orphan"
    )
    bowling_scorecards: Mapped[list[BowlingScorecard]] = relationship(
        back_populates="game", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint(
            "(played_date_trust_state IS NOT NULL AND "
            "((played_date_trust_state = 'unknown' AND actual_played_date IS NULL "
            "AND played_date_source IS NULL) OR "
            "(played_date_trust_state = 'confirmed' AND actual_played_date IS NOT NULL "
            "AND played_date_source IS NOT NULL AND played_date_source = 'staff_confirmed')))",
            name="ck_games_played_date_provenance",
        ),
        CheckConstraint(
            "(original_format_trust_state IS NOT NULL AND "
            "((original_format_trust_state = 'unknown' AND original_overs_limit IS NULL "
            "AND original_format_source IS NULL) OR "
            "(original_format_trust_state = 'setup_capture' "
            "AND original_overs_limit IS NOT NULL AND original_overs_limit BETWEEN 1 AND 120 "
            "AND original_format_source IS NOT NULL "
            "AND original_format_source = 'school_match_setup') OR "
            "(original_format_trust_state = 'staff_corrected' "
            "AND original_overs_limit IS NOT NULL AND original_overs_limit BETWEEN 1 AND 120 "
            "AND original_format_source IS NOT NULL "
            "AND original_format_source = 'staff_correction')))",
            name="ck_games_original_format_provenance",
        ),
        CheckConstraint(
            "team_performance_metadata_revision >= 1",
            name="ck_games_team_performance_metadata_revision",
        ),
        CheckConstraint(
            "match_purpose IN ('official', 'practice')",
            name="ck_games_match_purpose",
        ),
        CheckConstraint(
            "publication_state IS NULL OR publication_state IN "
            "('private', 'published_live', 'published_final')",
            name="ck_games_publication_state",
        ),
        Index(
            "ix_games_original_overs_played_date",
            "original_overs_limit",
            "actual_played_date",
        ),
        Index("ix_games_is_fan_match", "is_fan_match"),
        Index("ix_games_publication_state", "publication_state"),
    )

    def get_winner(self):
        """
        Logic to determine the winner of the game.
        This may involve comparing team scores, checking any decided rules or tie-breakers.
        """
        # Placeholder logic, replace with actual game win condition logic
        if self.target is not None:
            if self.total_runs > self.target:  # Simplified logic example
                return self.batting_team_name
            elif self.total_runs < self.target:
                return self.bowling_team_name
            else:
                return "Draw"  # or other logic for tie condition
        else:
            return None  # or handle case where target is not set

    def get_team_scores(self):
        """
        Logic to calculate team scores.
        This will typically return scores for both teams in a tuple.
        """
        team_a_score = self.batting_scorecard.get("total", 0)
        team_b_score = self.bowling_scorecard.get("total", 0)
        return team_a_score, team_b_score

    @property
    def is_game_over(self) -> bool:
        return self.status in (GameStatus.completed, GameStatus.abandoned)

    @property
    def needs_new_innings(self) -> bool:
        return self.status == GameStatus.innings_break


class GamePerformanceMetadataAudit(Base):
    """Immutable actor/reason history for explicit Team Performance metadata changes."""

    __tablename__ = "game_performance_metadata_audit"
    __table_args__ = (
        CheckConstraint(
            "field_name IN ('actual_played_date', 'original_overs_limit')",
            name="ck_game_performance_metadata_audit_field",
        ),
        CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_game_performance_metadata_audit_reason",
        ),
        CheckConstraint(
            "metadata_revision >= 1",
            name="ck_game_performance_metadata_audit_revision",
        ),
        CheckConstraint(
            "length(trim(source)) > 0",
            name="ck_game_performance_metadata_audit_source",
        ),
        UniqueConstraint(
            "game_id",
            "metadata_revision",
            "field_name",
            name="uq_game_performance_metadata_audit_revision_field",
        ),
        Index(
            "ix_game_performance_metadata_audit_game_revision",
            "game_id",
            "metadata_revision",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    game_id: Mapped[str] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"), nullable=False)
    metadata_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    field_name: Mapped[str] = mapped_column(String(32), nullable=False)
    old_value: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    new_value: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    recorded_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ---------- Pydantic payloads you already had ----------


class PlayingXIRequest(BaseModel):
    team_a: list[uuid.UUID]
    team_b: list[uuid.UUID]
    captain_a: uuid.UUID | None = None
    keeper_a: uuid.UUID | None = None
    captain_b: uuid.UUID | None = None
    keeper_b: uuid.UUID | None = None


class PlayingXIResponse(BaseModel):
    ok: bool
    game_id: uuid.UUID


# ===== Game Staff / Contributors =====


class GameContributor(Base):
    __tablename__ = "game_contributors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String, ForeignKey("games.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[GameContributorRoleEnum] = mapped_column(
        SAEnum(GameContributorRoleEnum, name="game_contributor_role"), nullable=False
    )
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)

    game: Mapped[Game] = relationship(back_populates="contributors")


# Unique index for (game_id, user_id, role)
Index(
    "ix_game_contributors_unique",
    GameContributor.game_id,
    GameContributor.user_id,
    GameContributor.role,
    unique=True,
)


# ===== Innings Grades =====


class InningsGrade(Base):
    """Stores letter grades for innings performance (A+, A, B, C, D)."""

    __tablename__ = "innings_grades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String, ForeignKey("games.id", ondelete="CASCADE"), index=True, nullable=False
    )
    inning_num: Mapped[int] = mapped_column(Integer, nullable=False)
    grade: Mapped[str] = mapped_column(String(3), nullable=False)  # A+, A, B, C, D
    score_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    par_score: Mapped[int] = mapped_column(Integer, nullable=False)
    total_runs: Mapped[int] = mapped_column(Integer, nullable=False)
    run_rate: Mapped[float] = mapped_column(Float, nullable=False)
    wickets_lost: Mapped[int] = mapped_column(Integer, nullable=False)
    wicket_efficiency: Mapped[float] = mapped_column(Float, nullable=False)
    boundary_count: Mapped[int] = mapped_column(Integer, nullable=False)
    boundary_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    dot_ball_ratio: Mapped[float] = mapped_column(Float, nullable=False)
    overs_played: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )

    game: Mapped[Game] = relationship(back_populates="innings_grades")


# Unique index for (game_id, inning_num)
Index(
    "ix_innings_grades_game_inning",
    InningsGrade.game_id,
    InningsGrade.inning_num,
    unique=True,
)


# ===== Pressure Points =====


class PressurePoint(Base):
    """Stores pressure analysis data for each delivery in a game."""

    __tablename__ = "pressure_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String, ForeignKey("games.id", ondelete="CASCADE"), index=True, nullable=False
    )
    inning_num: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_num: Mapped[int] = mapped_column(Integer, nullable=False)
    over_num: Mapped[float] = mapped_column(Float, nullable=False)
    pressure_score: Mapped[float] = mapped_column(Float, nullable=False)  # 0-100
    pressure_level: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # low, moderate, building, high, extreme
    factors: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    rates: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    cumulative_stats: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )

    game: Mapped[Game] = relationship(back_populates="pressure_points")


# Unique index for (game_id, inning_num, delivery_num)
Index(
    "ix_pressure_points_game_inning_delivery",
    PressurePoint.game_id,
    PressurePoint.inning_num,
    PressurePoint.delivery_num,
    unique=True,
)

# Index for faster lookups by game and inning
Index(
    "ix_pressure_points_game_inning",
    PressurePoint.game_id,
    PressurePoint.inning_num,
)


# ===== Phase Predictions =====


class PhasePrediction(Base):
    """Stores phase-based predictions for each delivery in a game."""

    __tablename__ = "phase_predictions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String, ForeignKey("games.id", ondelete="CASCADE"), index=True, nullable=False
    )
    inning_num: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_num: Mapped[int] = mapped_column(Integer, nullable=False)
    current_over: Mapped[float] = mapped_column(Float, nullable=False)
    current_phase: Mapped[str] = mapped_column(
        String(20), nullable=False
    )  # powerplay, middle, death, mini_death

    # Prediction fields
    projected_total: Mapped[int] = mapped_column(Integer, nullable=False)
    next_over_predicted_runs: Mapped[int] = mapped_column(Integer, nullable=False)
    next_over_range_min: Mapped[int] = mapped_column(Integer, nullable=False)
    next_over_range_max: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)  # 0-1

    # Phase statistics at this point
    phase_stats: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    # Win probability (if chasing)
    win_probability: Mapped[float | None] = mapped_column(Float, nullable=True)

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )

    game: Mapped[Game] = relationship(back_populates="phase_predictions")


# Unique index for (game_id, inning_num, delivery_num)
Index(
    "ix_phase_predictions_game_inning_delivery",
    PhasePrediction.game_id,
    PhasePrediction.inning_num,
    PhasePrediction.delivery_num,
    unique=True,
)

# Index for faster lookups by game and inning
Index(
    "ix_phase_predictions_game_inning",
    PhasePrediction.game_id,
    PhasePrediction.inning_num,
)


# ===== Sponsors =====


class Sponsor(Base):
    __tablename__ = "sponsors"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String, nullable=False)

    # stored as relative path under STATIC_DIR, e.g. "sponsors/<uuid>.svg"
    logo_path: Mapped[str] = mapped_column(String, nullable=False)

    click_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 1..5
    surfaces: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["all"], nullable=False)

    start_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # UTC
    end_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # UTC

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        Index("ix_sponsors_weight", "weight"),
        Index("ix_sponsors_active_window", "start_at", "end_at"),
    )


# ===== Sponsor Impressions =====


class SponsorImpression(Base):
    __tablename__ = "sponsor_impressions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String, ForeignKey("games.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sponsor_id: Mapped[str] = mapped_column(
        String, ForeignKey("sponsors.id", ondelete="CASCADE"), nullable=False
    )
    at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_sponsor_impressions_sponsor_id", "sponsor_id"),
        Index("ix_sponsor_impressions_at", "at"),
    )


# Block 4C: an organization may propose one conservative public-homepage sponsor.
# A proposal is never itself a publication; only a platform-superuser approval can
# make it eligible for the public projection, and takedown is append-only audited.
class OrganizationSponsorPlacement(Base):
    __tablename__ = "organization_sponsor_placements"
    __table_args__ = (
        CheckConstraint(
            "placement_surface = 'public_organization_homepage'",
            name="ck_org_sponsor_placement_surface",
        ),
        CheckConstraint(
            "state IN ('proposed', 'approved', 'taken_down')", name="ck_org_sponsor_placement_state"
        ),
        CheckConstraint(
            "length(category) BETWEEN 1 AND 64", name="ck_org_sponsor_placement_category"
        ),
        Index("ix_org_sponsor_placement_public", "organization_id", "state", "placement_surface"),
        Index(
            "uq_org_sponsor_one_approved",
            "organization_id",
            "placement_surface",
            unique=True,
            postgresql_where=text("state = 'approved'"),
            sqlite_where=text("state = 'approved'"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    sponsor_name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    sponsor_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    placement_surface: Mapped[str] = mapped_column(
        String(64), nullable=False, default="public_organization_homepage"
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="proposed")
    visibility_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    proposed_by_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    taken_down_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    approved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    taken_down_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrganizationSponsorPlacementAudit(Base):
    __tablename__ = "organization_sponsor_placement_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    placement_id: Mapped[str] = mapped_column(
        ForeignKey("organization_sponsor_placements.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SponsorVisibilityGlobalSetting(Base):
    __tablename__ = "sponsor_visibility_global_settings"
    key: Mapped[str] = mapped_column(String(32), primary_key=True, default="global")
    visibility_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OrganizationSponsorVisibilitySetting(Base):
    __tablename__ = "organization_sponsor_visibility_settings"
    organization_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), primary_key=True
    )
    visibility_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class SponsorVisibilityAudit(Base):
    __tablename__ = "sponsor_visibility_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    organization_id: Mapped[str | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    placement_id: Mapped[str | None] = mapped_column(
        ForeignKey("organization_sponsor_placements.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    visibility_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    actor_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SponsorPlacementDailyMetric(Base):
    """Anonymous, organization-scoped daily placement totals; never a viewer log."""

    __tablename__ = "sponsor_placement_daily_metrics"
    __table_args__ = (
        UniqueConstraint("placement_id", "metric_date", name="uq_sponsor_placement_daily_metric"),
        CheckConstraint(
            "display_count >= 0 AND click_count >= 0", name="ck_sponsor_daily_metric_nonnegative"
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    placement_id: Mapped[str] = mapped_column(
        ForeignKey("organization_sponsor_placements.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    metric_date: Mapped[dt.date] = mapped_column(Date, nullable=False, index=True)
    display_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    click_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class SponsorPlacementReportDedup(Base):
    """Short-lived anonymous event nonce, retained two days only for replay protection."""

    __tablename__ = "sponsor_placement_report_dedup"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    placement_id: Mapped[str] = mapped_column(
        ForeignKey("organization_sponsor_placements.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    received_date: Mapped[dt.date] = mapped_column(Date, nullable=False, index=True)
    received_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class SponsorPlacementReportingCapability(Base):
    """Short-lived, one-time anonymous public reporting nonce."""

    __tablename__ = "sponsor_placement_reporting_capabilities"
    nonce: Mapped[str] = mapped_column(String(36), primary_key=True)
    placement_id: Mapped[str] = mapped_column(
        ForeignKey("organization_sponsor_placements.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(8), nullable=False)
    expires_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    consumed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SponsorPlacementReportRateBucket(Base):
    __tablename__ = "sponsor_placement_report_rate_buckets"
    placement_id: Mapped[str] = mapped_column(
        ForeignKey("organization_sponsor_placements.id", ondelete="RESTRICT"), primary_key=True
    )
    bucket_start: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    event_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


# ===== Player Profiles =====


class PlayerProfile(Base):
    """Stores comprehensive player statistics and profile information."""

    __tablename__ = "player_profiles"

    player_id: Mapped[str] = mapped_column(String, primary_key=True, index=True)
    player_name: Mapped[str] = mapped_column(String, nullable=False)
    date_of_birth: Mapped[dt.date | None] = mapped_column(Date, nullable=True)

    # Batting statistics
    total_matches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_innings_batted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_runs_scored: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_balls_faced: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_fours: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_sixes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    times_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    highest_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    centuries: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    half_centuries: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Bowling statistics
    total_innings_bowled: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_overs_bowled: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_runs_conceded: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_wickets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    best_bowling_figures: Mapped[str | None] = mapped_column(String, nullable=True)  # "5/23"
    five_wicket_hauls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    maidens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Fielding statistics
    catches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stumpings: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    run_outs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Timestamps
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    achievements: Mapped[list[PlayerAchievement]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    form_entries: Mapped[list[PlayerForm]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    coaching_notes: Mapped[list[PlayerCoachingNotes]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    summary: Mapped[PlayerSummary] = relationship(back_populates="player_profile", uselist=False)
    coach_assignments: Mapped[list[CoachPlayerAssignment]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    coaching_sessions: Mapped[list[CoachingSession]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    development_plans: Mapped[list[PlayerDevelopmentPlan]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    weakness_tags: Mapped[list[PlayerWeaknessTag]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    strength_tags: Mapped[list[PlayerStrengthTag]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    drill_assignments: Mapped[list[PlayerDrillAssignment]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )
    progress_checkpoints: Mapped[list[PlayerProgressCheckpoint]] = relationship(
        back_populates="player_profile", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_player_profiles_total_runs", "total_runs_scored"),
        Index("ix_player_profiles_total_wickets", "total_wickets"),
        Index("ix_player_profiles_batting_avg", "total_runs_scored", "times_out"),
    )

    @property
    def batting_average(self) -> float:
        """Calculate batting average: total runs / times out."""
        return (
            round(self.total_runs_scored / self.times_out, 2)
            if self.times_out > 0
            else float(self.total_runs_scored)
        )

    @property
    def strike_rate(self) -> float:
        """Calculate strike rate: (total runs / balls faced) * 100."""
        return (
            round((self.total_runs_scored / self.total_balls_faced) * 100, 2)
            if self.total_balls_faced > 0
            else 0.0
        )

    @property
    def bowling_average(self) -> float:
        """Calculate bowling average: runs conceded / wickets taken."""
        return (
            round(self.total_runs_conceded / self.total_wickets, 2)
            if self.total_wickets > 0
            else float(self.total_runs_conceded)
        )

    @property
    def economy_rate(self) -> float:
        """Calculate economy rate: runs conceded / overs bowled."""
        return (
            round(self.total_runs_conceded / self.total_overs_bowled, 2)
            if self.total_overs_bowled > 0
            else 0.0
        )


class SchoolPlayerMembership(Base):
    """An organization's roster association to one canonical PlayerProfile."""

    __tablename__ = "school_player_memberships"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "player_profile_id",
            name="uq_school_player_memberships_organization_player",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_school_player_memberships_id_organization",
        ),
        CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_school_player_memberships_status",
        ),
        Index(
            "ix_school_player_memberships_organization_status",
            "organization_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    student_identifier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    year_group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class SchoolTeamPlayerMembership(Base):
    """A retained assignment from one School master-roster row to one School Team."""

    __tablename__ = "school_team_player_memberships"
    __table_args__ = (
        UniqueConstraint(
            "team_id",
            "school_player_membership_id",
            name="uq_school_team_player_memberships_team_player",
        ),
        CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_school_team_player_memberships_status",
        ),
        Index(
            "ix_school_team_player_memberships_organization_team_status",
            "organization_id",
            "team_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    team_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("teams.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    school_player_membership_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("school_player_memberships.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class SchoolPlayerImport(Base):
    """Immutable, short-lived School roster-import preview and apply ledger."""

    __tablename__ = "school_player_imports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('previewed', 'applied')",
            name="ck_school_player_imports_status",
        ),
        CheckConstraint(
            "file_type IN ('csv', 'xlsx')",
            name="ck_school_player_imports_file_type",
        ),
        Index(
            "ix_school_player_imports_organization_actor_status",
            "organization_id",
            "actor_user_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), default="previewed", server_default="previewed", nullable=False
    )
    file_type: Mapped[str] = mapped_column(String(8), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    column_mapping: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    preview_rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    applied_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ===== Player Achievements =====


class AchievementType(str, enum.Enum):
    """Types of achievements that can be awarded to players."""

    century = "century"  # 100+ runs in an innings
    half_century = "half_century"  # 50-99 runs in an innings
    five_wickets = "five_wickets"  # 5+ wickets in an innings
    best_scorer = "best_scorer"  # Best scorer of the match
    best_bowler = "best_bowler"  # Best bowler of the match
    hat_trick = "hat_trick"  # 3 wickets in consecutive balls
    golden_duck = "golden_duck"  # Out on first ball
    maiden_over = "maiden_over"  # Bowled a maiden over
    six_sixes = "six_sixes"  # 6 sixes in an innings
    perfect_catch = "perfect_catch"  # 3+ catches in a match


class PlayerAchievement(Base):
    """Stores individual achievements and badges earned by players."""

    __tablename__ = "player_achievements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    game_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("games.id", ondelete="SET NULL"), index=True, nullable=True
    )

    achievement_type: Mapped[AchievementType] = mapped_column(
        SAEnum(AchievementType, name="achievement_type"), nullable=False
    )
    title: Mapped[str] = mapped_column(String, nullable=False)  # e.g., "Century Maker"
    description: Mapped[str] = mapped_column(
        Text, nullable=False
    )  # e.g., "Scored 105 runs vs Team B"
    badge_icon: Mapped[str | None] = mapped_column(String, nullable=True)  # emoji or icon class

    earned_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Optional: achievement details (runs scored, wickets taken, etc.)
    achievement_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )

    # Relationships
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="achievements")

    __table_args__ = (
        Index("ix_player_achievements_type", "achievement_type"),
        Index("ix_player_achievements_earned_at", "earned_at"),
    )


# ===== Player Pro =====


class PlayerForm(Base):
    __tablename__ = "player_forms"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    period_start: Mapped[dt.date] = mapped_column(Date, nullable=False)
    period_end: Mapped[dt.date] = mapped_column(Date, nullable=False)
    matches_played: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    wickets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    batting_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    strike_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    economy: Mapped[float | None] = mapped_column(Float, nullable=True)
    form_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    player_profile: Mapped[PlayerProfile] = relationship(back_populates="form_entries")

    __table_args__ = (Index("ix_player_forms_period", "player_id", "period_start", "period_end"),)


class PlayerCoachingNotes(Base):
    __tablename__ = "player_coaching_notes"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    strengths: Mapped[str] = mapped_column(Text, nullable=False)
    weaknesses: Mapped[str] = mapped_column(Text, nullable=False)
    action_plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[PlayerCoachingNoteVisibility] = mapped_column(
        postgresql.ENUM(
            PlayerCoachingNoteVisibility,
            name="coaching_note_visibility",
            create_type=False,
        ),
        nullable=False,
        default=PlayerCoachingNoteVisibility.private_to_coach,
        server_default=PlayerCoachingNoteVisibility.private_to_coach.value,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    player_profile: Mapped[PlayerProfile] = relationship(back_populates="coaching_notes")

    __table_args__ = (Index("ix_player_coaching_notes_visibility", "visibility"),)


class PlayerSummary(Base):
    __tablename__ = "player_summaries"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    total_matches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_wickets: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    batting_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    bowling_average: Mapped[float | None] = mapped_column(Float, nullable=True)
    strike_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    player_profile: Mapped[PlayerProfile] = relationship(back_populates="summary")

    __table_args__ = (
        Index("ix_player_summaries_player_id", "player_id"),
        Index("ix_player_summaries_totals", "total_runs", "total_wickets"),
    )


class CoachPlayerAssignment(Base):
    __tablename__ = "coach_player_assignments"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
        server_default="true",
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    coach_user: Mapped[User] = relationship(back_populates="coach_assignments")
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="coach_assignments")

    __table_args__ = (
        Index(
            "ix_coach_assignments_unique",
            "coach_user_id",
            "player_profile_id",
            unique=True,
        ),
    )


class CoachingSession(Base):
    __tablename__ = "coaching_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scheduled_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    focus_area: Mapped[str] = mapped_column(String, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    coach_user: Mapped[User] = relationship(back_populates="coaching_sessions")
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="coaching_sessions")

    __table_args__ = (
        Index("ix_coaching_sessions_coach_time", "coach_user_id", "scheduled_at"),
        Index("ix_coaching_sessions_player_time", "player_profile_id", "scheduled_at"),
    )


class PlayerDevelopmentPlan(Base):
    __tablename__ = "player_development_plans"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    org_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[PlayerDevelopmentPlanStatus] = mapped_column(
        SAEnum(PlayerDevelopmentPlanStatus, name="player_development_plan_status"),
        default=PlayerDevelopmentPlanStatus.draft,
        server_default=PlayerDevelopmentPlanStatus.draft.value,
        nullable=False,
        index=True,
    )
    source_type: Mapped[PlayerDevelopmentSourceType] = mapped_column(
        SAEnum(PlayerDevelopmentSourceType, name="player_development_source_type"),
        default=PlayerDevelopmentSourceType.manual,
        server_default=PlayerDevelopmentSourceType.manual.value,
        nullable=False,
        index=True,
    )
    coach_approved: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )
    approval_state: Mapped[PlayerDevelopmentApprovalState] = mapped_column(
        SAEnum(PlayerDevelopmentApprovalState, name="player_development_approval_state"),
        default=PlayerDevelopmentApprovalState.not_required,
        server_default=PlayerDevelopmentApprovalState.not_required.value,
        nullable=False,
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    ai_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)
    activated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    player_profile: Mapped[PlayerProfile] = relationship(back_populates="development_plans")
    coach_user: Mapped[User] = relationship(back_populates="player_development_plans")
    goals: Mapped[list[PlayerDevelopmentGoal]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )
    weakness_tags: Mapped[list[PlayerWeaknessTag]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )
    strength_tags: Mapped[list[PlayerStrengthTag]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )
    interventions: Mapped[list[PlayerDevelopmentIntervention]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )
    drill_assignments: Mapped[list[PlayerDrillAssignment]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )
    progress_checkpoints: Mapped[list[PlayerProgressCheckpoint]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="ck_player_development_plans_confidence_range",
        ),
        Index(
            "ix_player_development_plans_owner_status",
            "player_profile_id",
            "coach_user_id",
            "org_id",
            "status",
        ),
    )

    def __init__(self, **kwargs: Any):
        normalized_status, normalized_coach_approved, normalized_approval_state = (
            normalize_player_development_plan_governance(
                kwargs.get("source_type", PlayerDevelopmentSourceType.manual),
                kwargs.get("status"),
                kwargs.get("coach_approved"),
                kwargs.get("approval_state"),
            )
        )
        kwargs["status"] = PlayerDevelopmentPlanStatus(normalized_status)
        kwargs["coach_approved"] = normalized_coach_approved
        kwargs["approval_state"] = PlayerDevelopmentApprovalState(normalized_approval_state)
        super().__init__(**kwargs)


class CoachingSkillAuditLog(Base):
    __tablename__ = "coaching_skill_audit_logs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    skill_id: Mapped[str] = mapped_column(String(128), nullable=False)
    skill_version: Mapped[str] = mapped_column(String(32), nullable=False)
    triggered_by_user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    player_profile_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    video_session_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    video_analysis_job_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    approval_decision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approval_state_after: Mapped[str | None] = mapped_column(String(64), nullable=True)
    coach_approved_after: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    organization_id: Mapped[str | None] = mapped_column(String, nullable=True)
    input_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)
    output_summary: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class PlayerDevelopmentGoal(Base):
    __tablename__ = "player_development_goals"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_development_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_metric: Mapped[str | None] = mapped_column(String(100), nullable=True)
    baseline_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    current_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[PlayerDevelopmentPlanStatus] = mapped_column(
        SAEnum(
            PlayerDevelopmentPlanStatus, name="player_development_plan_status", create_type=False
        ),
        default=PlayerDevelopmentPlanStatus.draft,
        server_default=PlayerDevelopmentPlanStatus.draft.value,
        nullable=False,
        index=True,
    )
    due_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    plan: Mapped[PlayerDevelopmentPlan] = relationship(back_populates="goals")


class PlayerWeaknessTag(Base):
    __tablename__ = "player_weakness_tags"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_development_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    safe_display_label: Mapped[str] = mapped_column(String(255), nullable=False)
    severity: Mapped[PlayerDevelopmentSeverity] = mapped_column(
        SAEnum(PlayerDevelopmentSeverity, name="player_development_severity"),
        default=PlayerDevelopmentSeverity.medium,
        server_default=PlayerDevelopmentSeverity.medium.value,
        nullable=False,
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_type: Mapped[PlayerDevelopmentSourceType] = mapped_column(
        SAEnum(
            PlayerDevelopmentSourceType, name="player_development_source_type", create_type=False
        ),
        default=PlayerDevelopmentSourceType.manual,
        server_default=PlayerDevelopmentSourceType.manual.value,
        nullable=False,
        index=True,
    )
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    ai_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    plan: Mapped[PlayerDevelopmentPlan] = relationship(back_populates="weakness_tags")
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="weakness_tags")

    __table_args__ = (
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="ck_player_weakness_tags_confidence_range",
        ),
        Index("ix_player_weakness_tags_category", "category"),
    )


class PlayerStrengthTag(Base):
    __tablename__ = "player_strength_tags"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_development_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_type: Mapped[PlayerDevelopmentSourceType] = mapped_column(
        SAEnum(
            PlayerDevelopmentSourceType, name="player_development_source_type", create_type=False
        ),
        default=PlayerDevelopmentSourceType.manual,
        server_default=PlayerDevelopmentSourceType.manual.value,
        nullable=False,
        index=True,
    )
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    ai_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    plan: Mapped[PlayerDevelopmentPlan] = relationship(back_populates="strength_tags")
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="strength_tags")

    __table_args__ = (
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="ck_player_strength_tags_confidence_range",
        ),
        Index("ix_player_strength_tags_category", "category"),
    )


class PlayerDevelopmentIntervention(Base):
    __tablename__ = "player_development_interventions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_development_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_type: Mapped[PlayerDevelopmentSourceType] = mapped_column(
        SAEnum(
            PlayerDevelopmentSourceType, name="player_development_source_type", create_type=False
        ),
        default=PlayerDevelopmentSourceType.manual,
        server_default=PlayerDevelopmentSourceType.manual.value,
        nullable=False,
        index=True,
    )
    intervention_type: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_for: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    plan: Mapped[PlayerDevelopmentPlan] = relationship(back_populates="interventions")
    coach_user: Mapped[User] = relationship(back_populates="player_development_interventions")


class PlayerDrillAssignment(Base):
    __tablename__ = "player_drill_assignments"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_development_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    drill_category: Mapped[str] = mapped_column(String(100), nullable=False)
    drill_name: Mapped[str] = mapped_column(String(255), nullable=False)
    drill_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    frequency: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[PlayerDevelopmentPlanStatus] = mapped_column(
        SAEnum(
            PlayerDevelopmentPlanStatus, name="player_development_plan_status", create_type=False
        ),
        default=PlayerDevelopmentPlanStatus.draft,
        server_default=PlayerDevelopmentPlanStatus.draft.value,
        nullable=False,
        index=True,
    )
    assigned_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    due_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    plan: Mapped[PlayerDevelopmentPlan] = relationship(back_populates="drill_assignments")
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="drill_assignments")
    coach_user: Mapped[User] = relationship(back_populates="player_drill_assignments")


class PlayerProgressCheckpoint(Base):
    __tablename__ = "player_progress_checkpoints"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_development_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_profile_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    coach_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    checkpoint_date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    progress_status: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=_empty_list, nullable=False
    )
    ai_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=_empty_dict, nullable=False)
    coach_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    plan: Mapped[PlayerDevelopmentPlan] = relationship(back_populates="progress_checkpoints")
    player_profile: Mapped[PlayerProfile] = relationship(back_populates="progress_checkpoints")
    coach_user: Mapped[User] = relationship(back_populates="player_progress_checkpoints")

    __table_args__ = (
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="ck_player_progress_checkpoints_confidence_range",
        ),
        Index(
            "ix_player_progress_checkpoints_player_date",
            "player_profile_id",
            "checkpoint_date",
        ),
    )


class MentalQuestionnaireCategory(str, enum.Enum):
    mental_toughness = "Mental Toughness"
    pressure_handling = "Pressure Handling"
    game_awareness = "Game Awareness / Cricket IQ"
    training_habits = "Training Habits & Discipline"


class MentalQuestionnaireQuestion(Base):
    __tablename__ = "mental_questionnaire_questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[MentalQuestionnaireCategory] = mapped_column(
        SAEnum(MentalQuestionnaireCategory, name="mental_questionnaire_category"),
        nullable=False,
        index=True,
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_mental_questionnaire_question_category_order",
            "category",
            "display_order",
            unique=True,
        ),
    )


class MentalQuestionnaireSession(Base):
    __tablename__ = "mental_questionnaire_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    submitted_by_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    overall_average_score: Mapped[float] = mapped_column(Float, nullable=False)
    overall_summary: Mapped[str] = mapped_column(Text, nullable=False)
    strengths: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=_empty_list)
    development_areas: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=_empty_list)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_mental_questionnaire_sessions_player_created", "player_id", "created_at"),
    )


class MentalQuestionnaireAnswer(Base):
    __tablename__ = "mental_questionnaire_answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("mental_questionnaire_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    question_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("mental_questionnaire_questions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    score: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("score >= 1 AND score <= 5", name="ck_mental_questionnaire_score_range"),
        Index(
            "ix_mental_questionnaire_answers_session_question",
            "session_id",
            "question_id",
            unique=True,
        ),
    )


class MentalQuestionnaireCategoryScore(Base):
    __tablename__ = "mental_questionnaire_category_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("mental_questionnaire_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category: Mapped[MentalQuestionnaireCategory] = mapped_column(
        SAEnum(
            MentalQuestionnaireCategory, name="mental_questionnaire_category", create_type=False
        ),
        nullable=False,
        index=True,
    )
    average_score: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        Index(
            "ix_mental_questionnaire_category_scores_session_category",
            "session_id",
            "category",
            unique=True,
        ),
    )


class FanFavorite(Base):
    __tablename__ = "fan_favorites"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    favorite_type: Mapped[FanFavoriteType] = mapped_column(
        postgresql.ENUM(
            FanFavoriteType,
            name="fan_favorite_type",
            create_type=False,
        ),
        nullable=False,
    )
    player_profile_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("player_profiles.player_id", ondelete="CASCADE"),
        nullable=True,
    )
    team_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="fan_favorites")
    player_profile: Mapped[PlayerProfile | None] = relationship()

    __table_args__ = (
        CheckConstraint(
            "(player_profile_id IS NOT NULL AND team_id IS NULL) OR "
            "(player_profile_id IS NULL AND team_id IS NOT NULL)",
            name="ck_fan_favorites_target",
        ),
        Index("ix_fan_favorites_user_type", "user_id", "favorite_type"),
        Index(
            "ix_fan_favorites_user_player",
            "user_id",
            "player_profile_id",
        ),
        Index("ix_fan_favorites_user_team", "user_id", "team_id"),
    )


# ===== Tournament Management =====


class Tournament(Base):
    __tablename__ = "tournaments"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    tournament_type: Mapped[str] = mapped_column(
        String, nullable=False, default="league"
    )  # league, knockout, round-robin
    start_date: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_date: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="upcoming"
    )  # upcoming, ongoing, completed
    organization_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    teams: Mapped[list[TournamentTeam]] = relationship(
        back_populates="tournament", cascade="all, delete-orphan"
    )
    fixtures: Mapped[list[Fixture]] = relationship(
        back_populates="tournament", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_tournaments_id_organization",
        ),
        Index("ix_tournaments_status", "status"),
        Index("ix_tournaments_organization_status", "organization_id", "status"),
    )


class TournamentTeam(Base):
    __tablename__ = "tournament_teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tournament_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("tournaments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    team_name: Mapped[str] = mapped_column(String, nullable=False)
    team_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    team_data: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=_empty_dict, nullable=False
    )  # Store team info like players

    # Points table data
    matches_played: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matches_won: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matches_lost: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matches_drawn: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    points: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    net_run_rate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    # Relationships
    tournament: Mapped[Tournament] = relationship(back_populates="teams")

    __table_args__ = (
        UniqueConstraint("tournament_id", "team_id", name="uq_tournament_teams_tournament_team"),
        Index("ix_tournament_teams_points", "points"),
    )


class Fixture(Base):
    __tablename__ = "fixtures"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    public_identifier: Mapped[str] = mapped_column(
        String(28), unique=True, default=lambda: f"fix_{uuid.uuid4().hex[:24]}", nullable=False
    )
    tournament_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("tournaments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    match_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    team_a_name: Mapped[str] = mapped_column(String, nullable=False)
    team_b_name: Mapped[str] = mapped_column(String, nullable=False)
    team_a_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    team_b_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    venue: Mapped[str | None] = mapped_column(String, nullable=True)
    scheduled_date: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Link to actual game if created
    game_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("games.id", ondelete="SET NULL"), nullable=True
    )

    status: Mapped[str] = mapped_column(
        String, nullable=False, default="scheduled"
    )  # scheduled, in_progress, completed, cancelled
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    youtube_video_id: Mapped[str | None] = mapped_column(String(11), nullable=True)
    youtube_video_updated_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    youtube_video_updated_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    tournament: Mapped[Tournament] = relationship(back_populates="fixtures")

    __table_args__ = (
        UniqueConstraint(
            "id",
            "tournament_id",
            name="uq_fixtures_id_tournament",
        ),
        Index("ix_fixtures_status", "status"),
        Index("ix_fixtures_scheduled_date", "scheduled_date"),
        Index(
            "uq_school_fixtures_game_id",
            "game_id",
            unique=True,
            postgresql_where=text(
                "game_id IS NOT NULL AND team_a_id IS NOT NULL AND team_b_id IS NOT NULL"
            ),
            sqlite_where=text(
                "game_id IS NOT NULL AND team_a_id IS NOT NULL AND team_b_id IS NOT NULL"
            ),
        ),
    )


# ===== Feedback Submissions =====


class FeedbackSubmission(Base):
    __tablename__ = "feedback_submissions"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_role: Mapped[str | None] = mapped_column(String, nullable=True)
    page_route: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_feedback_submissions_created_at", "created_at"),)


# ===== Team Management =====


class OrganizationTeamPublication(Base):
    """Default-private, tenant-bound publication authority for a team."""

    __tablename__ = "organization_team_publications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            ondelete="CASCADE",
            name="fk_org_team_publication_team_org",
        ),
        UniqueConstraint("public_identifier", name="uq_org_team_publication_public_identifier"),
        CheckConstraint(
            "publication_state IN ('unpublished', 'published')",
            name="ck_org_team_publication_state",
        ),
        CheckConstraint("publication_version >= 1", name="ck_org_team_publication_version"),
    )
    team_id: Mapped[str] = mapped_column(String, primary_key=True)
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    public_identifier: Mapped[str] = mapped_column(String(29), nullable=False)
    publication_state: Mapped[str] = mapped_column(
        String(16), default="unpublished", server_default="unpublished", nullable=False
    )
    publication_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    unpublished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    published_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    unpublished_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OrganizationTeamPublicationAudit(Base):
    """Append-only transition evidence; intentionally has no update path."""

    __tablename__ = "organization_team_publication_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    team_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    organization_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    publication_version: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            ondelete="RESTRICT",
            name="fk_org_team_publication_audit_team_org",
        ),
        CheckConstraint(
            "action IN ('published', 'unpublished', 'archived')",
            name="ck_org_team_publication_audit_action",
        ),
        CheckConstraint("publication_version >= 1", name="ck_org_team_publication_audit_version"),
        Index("ix_org_team_publication_audit_team_time", "team_id", "occurred_at"),
    )


class Team(Base):
    """Standalone team entity for organization-level team management."""

    __tablename__ = "teams"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    home_ground: Mapped[str | None] = mapped_column(String(255), nullable=True)
    season: Mapped[str | None] = mapped_column(String(50), nullable=True)
    organization_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active", nullable=False
    )
    owner_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    coach_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    coach_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    players: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )  # [{id, name}, ...]
    competitions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )  # [{id, name}, ...]
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_teams_id_organization",
        ),
        CheckConstraint(
            "status IN ('active', 'archived')",
            name="ck_teams_status",
        ),
        Index("ix_teams_name", "name"),
        Index("ix_teams_owner", "owner_user_id"),
        Index("ix_teams_organization_status", "organization_id", "status"),
    )


class OrganizationEvent(Base):
    """Organization-owned calendar event distinct from authoritative cricket fixtures."""

    __tablename__ = "organization_events"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_organization_events_id_organization",
        ),
        CheckConstraint(
            "participant_scope IN ('organization', 'teams', 'selected_players')",
            name="ck_organization_events_participant_scope",
        ),
        CheckConstraint(
            "status IN ('scheduled', 'cancelled')",
            name="ck_organization_events_status",
        ),
        CheckConstraint(
            "end_at IS NULL OR end_at > start_at",
            name="ck_organization_events_time_range",
        ),
        CheckConstraint(
            "(status = 'scheduled' AND cancelled_at IS NULL) OR "
            "(status = 'cancelled' AND cancelled_at IS NOT NULL)",
            name="ck_organization_events_cancellation_state",
        ),
        Index(
            "ix_organization_events_organization_start",
            "organization_id",
            "start_at",
            "id",
        ),
        Index(
            "ix_organization_events_organization_status_start",
            "organization_id",
            "status",
            "start_at",
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    location: Mapped[str] = mapped_column(String(255), nullable=False)
    participant_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="scheduled", server_default="scheduled", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    cancelled_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    cancelled_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OrganizationEventTeam(Base):
    """Tenant-enforced Team audience for an organization event."""

    __tablename__ = "organization_event_teams"
    __table_args__ = (
        ForeignKeyConstraint(
            ["event_id", "organization_id"],
            ["organization_events.id", "organization_events.organization_id"],
            name="fk_organization_event_teams_event_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            name="fk_organization_event_teams_team_organization",
            ondelete="CASCADE",
        ),
        Index(
            "ix_organization_event_teams_organization_team",
            "organization_id",
            "team_id",
        ),
    )

    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    team_id: Mapped[str] = mapped_column(String, primary_key=True)
    organization_id: Mapped[str] = mapped_column(String, nullable=False)


class OrganizationEventRosterPlayer(Base):
    """Tenant-enforced roster-player audience without requiring a User account."""

    __tablename__ = "organization_event_roster_players"
    __table_args__ = (
        ForeignKeyConstraint(
            ["event_id", "organization_id"],
            ["organization_events.id", "organization_events.organization_id"],
            name="fk_organization_event_players_event_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_event_players_roster_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_event_players_organization_player",
            "organization_id",
            "school_player_membership_id",
        ),
    )

    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    school_player_membership_id: Mapped[str] = mapped_column(String, primary_key=True)
    organization_id: Mapped[str] = mapped_column(String, nullable=False)


class OrganizationAvailabilityTarget(Base):
    """Availability metadata for one authoritative event or fixture target."""

    __tablename__ = "organization_availability_targets"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_organization_availability_targets_id_organization",
        ),
        UniqueConstraint(
            "organization_event_id",
            name="uq_organization_availability_targets_event",
        ),
        UniqueConstraint(
            "fixture_id",
            name="uq_organization_availability_targets_fixture",
        ),
        CheckConstraint(
            "target_type IN ('event', 'fixture')",
            name="ck_organization_availability_targets_type",
        ),
        CheckConstraint(
            "(target_type = 'event' AND organization_event_id IS NOT NULL "
            "AND fixture_id IS NULL AND fixture_tournament_id IS NULL) OR "
            "(target_type = 'fixture' AND organization_event_id IS NULL "
            "AND fixture_id IS NOT NULL AND fixture_tournament_id IS NOT NULL)",
            name="ck_organization_availability_targets_reference",
        ),
        ForeignKeyConstraint(
            ["organization_event_id", "organization_id"],
            ["organization_events.id", "organization_events.organization_id"],
            name="fk_organization_availability_targets_event_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fixture_id", "fixture_tournament_id"],
            ["fixtures.id", "fixtures.tournament_id"],
            name="fk_organization_availability_targets_fixture_tournament",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fixture_tournament_id", "organization_id"],
            ["tournaments.id", "tournaments.organization_id"],
            name="fk_organization_availability_targets_tournament_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_availability_targets_organization_type",
            "organization_id",
            "target_type",
        ),
        Index(
            "ix_organization_availability_targets_deadline",
            "organization_id",
            "response_deadline",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    organization_event_id: Mapped[str | None] = mapped_column(String, nullable=True)
    fixture_id: Mapped[str | None] = mapped_column(String, nullable=True)
    fixture_tournament_id: Mapped[str | None] = mapped_column(String, nullable=True)
    response_deadline: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    updated_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OrganizationPlayerAvailability(Base):
    """One deterministic current availability state per player and target."""

    __tablename__ = "organization_player_availability"
    __table_args__ = (
        UniqueConstraint(
            "target_id",
            "school_player_membership_id",
            name="uq_organization_player_availability_target_player",
        ),
        CheckConstraint(
            "state IN ('available', 'unavailable', 'maybe')",
            name="ck_organization_player_availability_state",
        ),
        ForeignKeyConstraint(
            ["target_id", "organization_id"],
            [
                "organization_availability_targets.id",
                "organization_availability_targets.organization_id",
            ],
            name="fk_organization_player_availability_target_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_player_availability_roster_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_player_availability_target_state",
            "organization_id",
            "target_id",
            "state",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[str] = mapped_column(String, nullable=False)
    school_player_membership_id: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_after_deadline: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )


class OrganizationPlayerAvailabilityHistory(Base):
    """Append-only audit history for staff-recorded availability changes."""

    __tablename__ = "organization_player_availability_history"
    __table_args__ = (
        CheckConstraint(
            "state IN ('available', 'unavailable', 'maybe')",
            name="ck_organization_player_availability_history_state",
        ),
        ForeignKeyConstraint(
            ["target_id", "organization_id"],
            [
                "organization_availability_targets.id",
                "organization_availability_targets.organization_id",
            ],
            name="fk_organization_player_availability_history_target_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_player_availability_history_roster_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_player_availability_history_target_player_time",
            "organization_id",
            "target_id",
            "school_player_membership_id",
            "recorded_at",
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[str] = mapped_column(String, nullable=False)
    school_player_membership_id: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_after_deadline: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )


class OrganizationPlayerAttendance(Base):
    """One deterministic current attendance state per event and roster player."""

    __tablename__ = "organization_player_attendance"
    __table_args__ = (
        UniqueConstraint(
            "organization_event_id",
            "school_player_membership_id",
            name="uq_organization_player_attendance_event_player",
        ),
        CheckConstraint(
            "state IN ('present', 'absent', 'excused')",
            name="ck_organization_player_attendance_state",
        ),
        ForeignKeyConstraint(
            ["organization_event_id", "organization_id"],
            ["organization_events.id", "organization_events.organization_id"],
            name="fk_organization_player_attendance_event_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_player_attendance_roster_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_player_attendance_event_state",
            "organization_id",
            "organization_event_id",
            "state",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    organization_event_id: Mapped[str] = mapped_column(String, nullable=False)
    school_player_membership_id: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OrganizationPlayerAttendanceHistory(Base):
    """Append-only audit history for staff-recorded event attendance changes."""

    __tablename__ = "organization_player_attendance_history"
    __table_args__ = (
        CheckConstraint(
            "state IN ('present', 'absent', 'excused')",
            name="ck_organization_player_attendance_history_state",
        ),
        ForeignKeyConstraint(
            ["organization_event_id", "organization_id"],
            ["organization_events.id", "organization_events.organization_id"],
            name="fk_organization_player_attendance_history_event_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_player_attendance_history_roster_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_player_attendance_history_event_player_time",
            "organization_id",
            "organization_event_id",
            "school_player_membership_id",
            "recorded_at",
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    organization_event_id: Mapped[str] = mapped_column(String, nullable=False)
    school_player_membership_id: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    recorded_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OrganizationNotification(Base):
    """One immutable, private in-app notification for a real organization User."""

    __tablename__ = "organization_notifications"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "recipient_user_id",
            "idempotency_key",
            name="uq_organization_notifications_logical_delivery",
        ),
        CheckConstraint(
            "category IN ('organization_announcement', 'team_announcement', 'event', "
            "'selection', 'availability_reminder')",
            name="ck_organization_notifications_category",
        ),
        CheckConstraint(
            "source_type IN ('organization_announcement', 'team_announcement', "
            "'organization_event', 'selection_publication', 'availability_target')",
            name="ck_organization_notifications_source_type",
        ),
        CheckConstraint(
            "(category = 'organization_announcement' AND source_type = "
            "'organization_announcement') OR "
            "(category = 'team_announcement' AND source_type = 'team_announcement') OR "
            "(category = 'event' AND source_type = 'organization_event') OR "
            "(category = 'selection' AND source_type = 'selection_publication') OR "
            "(category = 'availability_reminder' AND source_type = 'availability_target')",
            name="ck_organization_notifications_category_source",
        ),
        CheckConstraint(
            "source_id IS NOT NULL OR source_key IS NOT NULL",
            name="ck_organization_notifications_source_identity",
        ),
        CheckConstraint(
            "(origin = 'actor' AND actor_user_id IS NOT NULL) OR "
            "(origin = 'system' AND actor_user_id IS NULL)",
            name="ck_organization_notifications_origin_actor",
        ),
        CheckConstraint(
            "read_at IS NULL OR read_at >= created_at",
            name="ck_organization_notifications_read_time",
        ),
        ForeignKeyConstraint(
            ["organization_id", "recipient_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_organization_notifications_recipient_membership",
            ondelete="CASCADE",
        ),
        Index(
            "ix_organization_notifications_inbox",
            "organization_id",
            "recipient_user_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_organization_notifications_unread",
            "organization_id",
            "recipient_user_id",
            "created_at",
            "id",
            postgresql_where=text("read_at IS NULL"),
        ),
        Index(
            "ix_organization_notifications_category",
            "organization_id",
            "recipient_user_id",
            "category",
            "created_at",
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    recipient_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str] = mapped_column(String(1000), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    read_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrganizationNotificationDeliveryOutcome(Base):
    """Durable result for one logical notification delivery attempt."""

    __tablename__ = "organization_notification_delivery_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "recipient_user_id",
            "idempotency_key",
            name="uq_org_notification_delivery_outcomes_logical",
        ),
        UniqueConstraint(
            "notification_id",
            name="uq_org_notification_delivery_outcomes_notification",
        ),
        CheckConstraint(
            "category IN ('organization_announcement', 'team_announcement', 'event', "
            "'selection', 'availability_reminder')",
            name="ck_org_notification_delivery_outcomes_category",
        ),
        CheckConstraint(
            "outcome IN ('delivered', 'suppressed_by_preference')",
            name="ck_org_notification_delivery_outcomes_state",
        ),
        CheckConstraint(
            "(outcome = 'delivered' AND notification_id IS NOT NULL) OR "
            "(outcome = 'suppressed_by_preference' AND notification_id IS NULL)",
            name="ck_org_notification_delivery_outcomes_binding",
        ),
        ForeignKeyConstraint(
            ["organization_id", "recipient_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_org_notification_delivery_outcomes_membership",
            ondelete="CASCADE",
        ),
        Index(
            "ix_org_notification_delivery_outcomes_recipient",
            "organization_id",
            "recipient_user_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    recipient_user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    notification_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("organization_notifications.id", ondelete="CASCADE"),
        nullable=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrganizationNotificationPreference(Base):
    """One User's future-delivery preference for one organization category."""

    __tablename__ = "organization_notification_preferences"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "user_id",
            "category",
            name="uq_organization_notification_preferences_user_category",
        ),
        CheckConstraint(
            "category IN ('organization_announcement', 'team_announcement', 'event', "
            "'selection', 'availability_reminder')",
            name="ck_organization_notification_preferences_category",
        ),
        ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_organization_notification_preferences_membership",
            ondelete="CASCADE",
        ),
        Index(
            "ix_organization_notification_preferences_user",
            "organization_id",
            "user_id",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OrganizationAnnouncement(Base):
    """Mutable announcement draft whose published snapshots remain immutable."""

    __tablename__ = "organization_announcements"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_organization_announcements_id_organization",
        ),
        CheckConstraint(
            "audience_type IN ('organization', 'team', 'staff')",
            name="ck_organization_announcements_audience",
        ),
        CheckConstraint(
            "status IN ('draft', 'published')",
            name="ck_organization_announcements_status",
        ),
        CheckConstraint(
            "(audience_type = 'team' AND team_id IS NOT NULL) OR "
            "(audience_type <> 'team' AND team_id IS NULL)",
            name="ck_organization_announcements_team_audience",
        ),
        CheckConstraint(
            "revision >= 1 AND last_published_version >= 0",
            name="ck_organization_announcements_versions",
        ),
        CheckConstraint(
            "status <> 'published' OR last_published_version >= 1",
            name="ck_organization_announcements_published_version",
        ),
        CheckConstraint(
            "length(title) BETWEEN 1 AND 255",
            name="ck_organization_announcements_title_length",
        ),
        CheckConstraint(
            "length(body) BETWEEN 1 AND 6000",
            name="ck_organization_announcements_body_length",
        ),
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            name="fk_organization_announcements_team_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_announcements_feed",
            "organization_id",
            "status",
            "updated_at",
            "id",
        ),
        Index(
            "ix_organization_announcements_team",
            "organization_id",
            "team_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    audience_type: Mapped[str] = mapped_column(String(24), nullable=False)
    team_id: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="draft", server_default="draft", nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    last_published_version: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OrganizationAnnouncementPublication(Base):
    """Immutable published content and bounded delivery accounting."""

    __tablename__ = "organization_announcement_publications"
    __table_args__ = (
        UniqueConstraint(
            "announcement_id",
            "publication_version",
            name="uq_organization_announcement_publication_version",
        ),
        CheckConstraint(
            "publication_version >= 1",
            name="ck_organization_announcement_publications_version",
        ),
        CheckConstraint(
            "audience_type IN ('organization', 'team', 'staff')",
            name="ck_organization_announcement_publications_audience",
        ),
        CheckConstraint(
            "(audience_type = 'team' AND team_id IS NOT NULL) OR "
            "(audience_type <> 'team' AND team_id IS NULL)",
            name="ck_organization_announcement_publications_team_audience",
        ),
        CheckConstraint(
            "length(title) BETWEEN 1 AND 255",
            name="ck_organization_announcement_publications_title_length",
        ),
        CheckConstraint(
            "length(body) BETWEEN 1 AND 6000",
            name="ck_organization_announcement_publications_body_length",
        ),
        CheckConstraint(
            "eligible_recipient_count >= 0 AND delivered_count >= 0 AND "
            "suppressed_by_preference_count >= 0 AND unresolved_recipient_count >= 0",
            name="ck_organization_announcement_publications_counts_nonnegative",
        ),
        CheckConstraint(
            "eligible_recipient_count = delivered_count + "
            "suppressed_by_preference_count + unresolved_recipient_count",
            name="ck_organization_announcement_publications_counts_total",
        ),
        ForeignKeyConstraint(
            ["announcement_id", "organization_id"],
            ["organization_announcements.id", "organization_announcements.organization_id"],
            name="fk_organization_announcement_publications_announcement",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            name="fk_organization_announcement_publications_team_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_announcement_publications_feed",
            "organization_id",
            "published_at",
            "id",
        ),
        Index(
            "ix_organization_announcement_publications_team",
            "organization_id",
            "team_id",
            "published_at",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    announcement_id: Mapped[str] = mapped_column(String, nullable=False)
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    publication_version: Mapped[int] = mapped_column(Integer, nullable=False)
    announcement_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    audience_type: Mapped[str] = mapped_column(String(24), nullable=False)
    team_id: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    published_by_user_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    published_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    eligible_recipient_count: Mapped[int] = mapped_column(Integer, nullable=False)
    delivered_count: Mapped[int] = mapped_column(Integer, nullable=False)
    suppressed_by_preference_count: Mapped[int] = mapped_column(Integer, nullable=False)
    unresolved_recipient_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )


class OrganizationSelectionPlan(Base):
    """One current private draft selection plan for an organization Team and Fixture."""

    __tablename__ = "organization_selection_plans"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_organization_selection_plans_id_organization",
        ),
        UniqueConstraint(
            "organization_id",
            "team_id",
            "fixture_id",
            name="uq_organization_selection_plans_context",
        ),
        CheckConstraint(
            "status IN ('draft', 'published')",
            name="ck_organization_selection_plans_status",
        ),
        CheckConstraint(
            "revision >= 1",
            name="ck_organization_selection_plans_revision",
        ),
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            name="fk_organization_selection_plans_team_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fixture_id", "fixture_tournament_id"],
            ["fixtures.id", "fixtures.tournament_id"],
            name="fk_organization_selection_plans_fixture_tournament",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fixture_tournament_id", "organization_id"],
            ["tournaments.id", "tournaments.organization_id"],
            name="fk_organization_selection_plans_tournament_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["captain_roster_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_selection_plans_captain_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["wicketkeeper_roster_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_selection_plans_wicketkeeper_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_selection_plans_fixture",
            "organization_id",
            "fixture_id",
        ),
        Index(
            "ix_organization_selection_plans_team_status",
            "organization_id",
            "team_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    organization_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    team_id: Mapped[str] = mapped_column(String, nullable=False)
    fixture_id: Mapped[str] = mapped_column(String, nullable=False)
    fixture_tournament_id: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="draft", server_default="draft", nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    captain_roster_membership_id: Mapped[str | None] = mapped_column(String, nullable=True)
    wicketkeeper_roster_membership_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    updated_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OrganizationSelectionPlanPlayer(Base):
    """Normalized planned XI or reserve membership for a selection plan."""

    __tablename__ = "organization_selection_plan_players"
    __table_args__ = (
        CheckConstraint(
            "selection_role IN ('xi', 'reserve')",
            name="ck_organization_selection_plan_players_role",
        ),
        CheckConstraint(
            "batting_position IS NULL OR batting_position > 0",
            name="ck_organization_selection_plan_players_batting_position",
        ),
        CheckConstraint(
            "bowling_priority IS NULL OR bowling_priority > 0",
            name="ck_organization_selection_plan_players_bowling_priority",
        ),
        CheckConstraint(
            "bowling_role IS NULL OR bowling_role IN ('primary', 'secondary')",
            name="ck_organization_selection_plan_players_bowling_role",
        ),
        CheckConstraint(
            "(bowling_priority IS NULL) = (bowling_role IS NULL)",
            name="ck_organization_selection_plan_players_bowling_pair",
        ),
        CheckConstraint(
            "selection_role = 'xi' OR (batting_position IS NULL AND bowling_priority IS NULL "
            "AND bowling_role IS NULL)",
            name="ck_organization_selection_plan_players_xi_planning",
        ),
        UniqueConstraint(
            "selection_plan_id",
            "batting_position",
            name="uq_organization_selection_plan_players_batting_position",
        ),
        UniqueConstraint(
            "selection_plan_id",
            "bowling_priority",
            name="uq_organization_selection_plan_players_bowling_priority",
        ),
        ForeignKeyConstraint(
            ["selection_plan_id", "organization_id"],
            ["organization_selection_plans.id", "organization_selection_plans.organization_id"],
            name="fk_organization_selection_plan_players_plan_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_selection_plan_players_roster_organization",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_selection_plan_players_plan_role",
            "organization_id",
            "selection_plan_id",
            "selection_role",
        ),
    )

    selection_plan_id: Mapped[str] = mapped_column(String, primary_key=True)
    school_player_membership_id: Mapped[str] = mapped_column(String, primary_key=True)
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    selection_role: Mapped[str] = mapped_column(String(16), nullable=False)
    batting_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bowling_priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bowling_role: Mapped[str | None] = mapped_column(String(16), nullable=True)


class OrganizationSelectionPublication(Base):
    """Immutable private publication of one selection-plan revision."""

    __tablename__ = "organization_selection_publications"
    __table_args__ = (
        UniqueConstraint(
            "id", "organization_id", name="uq_organization_selection_publications_id_org"
        ),
        UniqueConstraint(
            "selection_plan_id",
            "publication_version",
            name="uq_organization_selection_publications_plan_version",
        ),
        UniqueConstraint(
            "selection_plan_id",
            "plan_revision",
            name="uq_organization_selection_publications_plan_revision",
        ),
        CheckConstraint(
            "publication_version >= 1",
            name="ck_organization_selection_publications_version",
        ),
        CheckConstraint(
            "plan_revision >= 1",
            name="ck_organization_selection_publications_revision",
        ),
        ForeignKeyConstraint(
            ["selection_plan_id", "organization_id"],
            ["organization_selection_plans.id", "organization_selection_plans.organization_id"],
            name="fk_organization_selection_publications_plan_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["team_id", "organization_id"],
            ["teams.id", "teams.organization_id"],
            name="fk_organization_selection_publications_team_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fixture_id", "fixture_tournament_id"],
            ["fixtures.id", "fixtures.tournament_id"],
            name="fk_organization_selection_publications_fixture_tournament",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fixture_tournament_id", "organization_id"],
            ["tournaments.id", "tournaments.organization_id"],
            name="fk_organization_selection_publications_tournament_org",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_selection_publications_plan_version",
            "organization_id",
            "selection_plan_id",
            "publication_version",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id: Mapped[str] = mapped_column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    selection_plan_id: Mapped[str] = mapped_column(String, nullable=False)
    team_id: Mapped[str] = mapped_column(String, nullable=False)
    fixture_id: Mapped[str] = mapped_column(String, nullable=False)
    fixture_tournament_id: Mapped[str] = mapped_column(String, nullable=False)
    plan_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    publication_version: Mapped[int] = mapped_column(Integer, nullable=False)
    captain_roster_membership_id: Mapped[str] = mapped_column(String, nullable=False)
    wicketkeeper_roster_membership_id: Mapped[str] = mapped_column(String, nullable=False)
    published_by_user_id: Mapped[str] = mapped_column(String, nullable=False)
    published_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrganizationSelectionPublicationPlayer(Base):
    """Immutable normalized player and plan detail in a publication snapshot."""

    __tablename__ = "organization_selection_publication_players"
    __table_args__ = (
        CheckConstraint(
            "selection_role IN ('xi', 'reserve')",
            name="ck_organization_selection_publication_players_role",
        ),
        CheckConstraint(
            "batting_position IS NULL OR batting_position > 0",
            name="ck_organization_selection_publication_players_batting_position",
        ),
        CheckConstraint(
            "bowling_priority IS NULL OR bowling_priority > 0",
            name="ck_organization_selection_publication_players_bowling_priority",
        ),
        CheckConstraint(
            "bowling_role IS NULL OR bowling_role IN ('primary', 'secondary')",
            name="ck_organization_selection_publication_players_bowling_role",
        ),
        CheckConstraint(
            "(bowling_priority IS NULL) = (bowling_role IS NULL)",
            name="ck_organization_selection_publication_players_bowling_pair",
        ),
        CheckConstraint(
            "selection_role = 'xi' OR (batting_position IS NULL AND bowling_priority IS NULL "
            "AND bowling_role IS NULL)",
            name="ck_organization_selection_publication_players_xi_planning",
        ),
        UniqueConstraint(
            "publication_id",
            "batting_position",
            name="uq_organization_selection_publication_players_batting_position",
        ),
        UniqueConstraint(
            "publication_id",
            "bowling_priority",
            name="uq_organization_selection_publication_players_bowling_priority",
        ),
        ForeignKeyConstraint(
            ["publication_id", "organization_id"],
            [
                "organization_selection_publications.id",
                "organization_selection_publications.organization_id",
            ],
            name="fk_organization_selection_publication_players_publication_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["school_player_membership_id", "organization_id"],
            ["school_player_memberships.id", "school_player_memberships.organization_id"],
            name="fk_organization_selection_publication_players_roster_org",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_selection_publication_players_role",
            "organization_id",
            "publication_id",
            "selection_role",
        ),
    )

    publication_id: Mapped[str] = mapped_column(String, primary_key=True)
    school_player_membership_id: Mapped[str] = mapped_column(String, primary_key=True)
    organization_id: Mapped[str] = mapped_column(String, nullable=False)
    player_profile_id: Mapped[str] = mapped_column(String, nullable=False)
    player_name: Mapped[str] = mapped_column(String, nullable=False)
    selection_role: Mapped[str] = mapped_column(String(16), nullable=False)
    batting_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bowling_priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bowling_role: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AiUsageLog(Base):
    """Tracks AI/LLM feature usage for billing and analytics."""

    __tablename__ = "ai_usage_logs"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    org_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )  # Optional org association for billing
    feature: Mapped[str] = mapped_column(
        String(100), nullable=False, index=True
    )  # e.g. "match_summary", "player_insights", "tactical_advice"
    tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    context_id: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # Optional reference (game_id, player_id, etc.)
    model_name: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )  # e.g. "gpt-4", "claude-3"
    timestamp: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (
        Index("ix_ai_usage_user_feature", "user_id", "feature"),
        Index("ix_ai_usage_org_timestamp", "org_id", "timestamp"),
    )


class BetaAccess(Base):
    """Beta access entitlements for early access users.

    Allows granting feature access beyond role restrictions:
    - is_super_beta: Access to all features (beta super user)
    - entitlements: Specific features like ["video_upload", "advanced_analytics"]
    - expires_at: Optional expiration date
    """

    __tablename__ = "beta_access"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    is_super_beta: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="Grants all features (beta super user)",
    )
    entitlements: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
        comment='Custom feature list: ["video_upload", "advanced_analytics"]',
    )
    expires_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Beta access expiration (NULL = permanent)",
    )
    granted_by: Mapped[str | None] = mapped_column(
        String, nullable=True, comment="Admin who granted access"
    )
    notes: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="Admin notes about beta access"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_beta_access_expires_at", "expires_at"),)


# -------- Cricket Player & Statistics Models --------


# ============================================================================
# Coach Notes (Coach Pro Plus)
# ============================================================================


class CoachNoteSeverity(str, enum.Enum):
    """Severity level for coach notes."""

    info = "info"
    improvement = "improvement"
    critical = "critical"


class VideoMomentType(str, enum.Enum):
    """Types of moments to mark in fielding/wicketkeeping videos."""

    setup = "setup"  # Initial positioning
    catch = "catch"  # Taking a catch
    throw = "throw"  # Throwing the ball
    dive = "dive"  # Diving save or effort
    stumping = "stumping"  # Wicketkeeping stumping
    other = "other"  # Other notable moments


class VideoMomentMarker(Base):
    """Timestamped markers for specific moments in video sessions.

    Used primarily for fielding and wicketkeeping analysis to mark
    key moments like catches, throws, dives, stumpings, etc.
    """

    __tablename__ = "video_moment_markers"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    video_session_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("video_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    timestamp_ms: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        index=True,
        comment="Timestamp in milliseconds from video start",
    )
    moment_type: Mapped[VideoMomentType] = mapped_column(
        SAEnum(VideoMomentType, name="video_moment_type"),
        nullable=False,
        index=True,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        comment="Coach who created this marker",
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CoachNote(Base):
    """Coach feedback/notes on individual players.

    Allows coaches to document observations, areas for improvement,
    and feedback linked to specific video sessions.
    """

    __tablename__ = "coach_notes"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    coach_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Coach who created the note",
    )
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("players.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Player the note is about",
    )
    video_session_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("video_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Optional link to video session",
    )
    moment_marker_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("video_moment_markers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Optional link to specific moment in video",
    )
    note_text: Mapped[str] = mapped_column(Text, nullable=False)
    tags: Mapped[list[str] | None] = mapped_column(
        ArrayOrJSON,
        nullable=True,
        comment='Tags like ["footwork", "timing", "technique"]',
    )
    severity: Mapped[CoachNoteSeverity] = mapped_column(
        SAEnum(CoachNoteSeverity, name="coach_note_severity"),
        nullable=False,
        server_default="info",
        index=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


# -------- Cricket Player & Statistics Models --------


class Player(Base):
    """Cricket player profile."""

    __tablename__ = "players"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    country: Mapped[str | None] = mapped_column(String(100), nullable=True)
    role: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # Batsman, Bowler, All-rounder
    jersey_number: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (Index("ix_players_name", "name"),)


class BattingScorecard(Base):
    """Batting statistics for a player in a game."""

    __tablename__ = "batting_scorecards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    game_id: Mapped[str] = mapped_column(String, ForeignKey("games.id"), nullable=False)
    player_id: Mapped[int] = mapped_column(Integer, ForeignKey("players.id"), nullable=False)

    runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    balls_faced: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    fours: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sixes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_wicket: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    dismissal_type: Mapped[str | None] = mapped_column(String(50), nullable=True)

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    game: Mapped[Game] = relationship(back_populates="batting_scorecards")
    player: Mapped[Player] = relationship()

    __table_args__ = (Index("ix_batting_scorecard_game_player", "game_id", "player_id"),)


class BowlingScorecard(Base):
    """Bowling statistics for a player in a game."""

    __tablename__ = "bowling_scorecards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    game_id: Mapped[str] = mapped_column(String, ForeignKey("games.id"), nullable=False)
    bowler_id: Mapped[int] = mapped_column(Integer, ForeignKey("players.id"), nullable=False)

    overs_bowled: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    runs_conceded: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    wickets_taken: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    maiden_overs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extras_bowled: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    game: Mapped[Game] = relationship(back_populates="bowling_scorecards")
    bowler: Mapped[Player] = relationship()

    __table_args__ = (Index("ix_bowling_scorecard_game_bowler", "game_id", "bowler_id"),)


class Delivery(Base):
    """Individual ball delivery record."""

    __tablename__ = "deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    game_id: Mapped[str] = mapped_column(String, ForeignKey("games.id"), nullable=False)
    inning_number: Mapped[int] = mapped_column(Integer, nullable=False)
    over: Mapped[int] = mapped_column(Integer, nullable=False)
    ball: Mapped[int] = mapped_column(Integer, nullable=False)

    bowler_id: Mapped[int] = mapped_column(Integer, ForeignKey("players.id"), nullable=False)
    batter_id: Mapped[int] = mapped_column(Integer, ForeignKey("players.id"), nullable=False)

    runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extras: Mapped[str | None] = mapped_column(String(20), nullable=True)  # 'wd', 'nb', 'b', 'lb'
    is_wicket: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    wicket_type: Mapped[str | None] = mapped_column(String(50), nullable=True)

    pitch_coordinate_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    pitch_coordinate_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    delivery_type: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # 'fast', 'spin', etc.

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    game: Mapped[Game] = relationship()
    bowler: Mapped[Player] = relationship(foreign_keys=[bowler_id])
    batter: Mapped[Player] = relationship(foreign_keys=[batter_id])

    __table_args__ = (
        Index("ix_delivery_game_inning", "game_id", "inning_number"),
        Index("ix_delivery_bowler", "bowler_id"),
        Index("ix_delivery_batter", "batter_id"),
    )


# ============================================================================
# Video Analysis Models (Coach Pro Plus)
# ============================================================================


class OwnerTypeEnum(str, enum.Enum):
    """Type of owner for video sessions and analysis jobs."""

    coach = "coach"
    org = "org"


class VideoSessionStatus(str, enum.Enum):
    """Status of a video session."""

    pending = "pending"  # Created but no video uploaded
    uploaded = "uploaded"  # Video file uploaded to S3
    processing = "processing"  # Analysis in progress
    ready = "ready"  # Analysis complete
    failed = "failed"  # Analysis failed


class VideoSessionType(str, enum.Enum):
    """Type of cricket coaching session."""

    batting = "batting"
    bowling = "bowling"
    fielding = "fielding"
    wicketkeeping = "wicketkeeping"


class AnalysisContext(str, enum.Enum):
    """What aspect of cricket is being analyzed in the video."""

    batting = "batting"
    bowling = "bowling"
    wicketkeeping = "wicketkeeping"
    fielding = "fielding"
    mixed = "mixed"


class CameraView(str, enum.Enum):
    """Camera angle/view for the video recording."""

    side = "side"
    front = "front"
    behind = "behind"
    other = "other"


class VideoAnalysisJobStatus(str, enum.Enum):
    """Status of a video analysis job."""

    awaiting_upload = "awaiting_upload"  # Job created, waiting for upload to complete
    queued = "queued"  # Upload confirmed, ready for worker to claim

    # Staged processing (DB-backed worker)
    quick_running = "quick_running"
    quick_done = "quick_done"
    deep_running = "deep_running"
    done = "done"

    # Legacy states (kept for backward compatibility)
    processing = "processing"  # Job is being processed
    completed = "completed"  # Job completed successfully
    failed = "failed"  # Job failed


class VideoSession(Base):
    """Video session for Coach Pro Plus features.

    Tracks uploaded coaching videos with metadata about ownership and S3 storage.
    """

    __tablename__ = "video_sessions"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    # Ownership (flexible: coach user or org)
    owner_type: Mapped[OwnerTypeEnum] = mapped_column(
        SAEnum(OwnerTypeEnum, name="owner_type"),
        nullable=False,
        comment="Type of owner: coach or org",
    )
    owner_id: Mapped[str] = mapped_column(
        String, nullable=False, index=True, comment="Coach user_id or org_id"
    )

    # Session metadata
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_type: Mapped[VideoSessionType | None] = mapped_column(
        SAEnum(VideoSessionType, name="video_session_type"),
        nullable=True,
        index=True,
        comment="Type of session: batting, bowling, fielding, wicketkeeping",
    )
    analysis_context: Mapped[AnalysisContext | None] = mapped_column(
        SAEnum(AnalysisContext, name="analysis_context"),
        nullable=True,
        index=True,
        comment="What aspect is being analyzed: batting, bowling, wicketkeeping, fielding, mixed",
    )
    camera_view: Mapped[CameraView | None] = mapped_column(
        SAEnum(CameraView, name="camera_view"),
        nullable=True,
        comment="Camera angle: side, front, behind, other",
    )
    min_duration_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="300",
        comment="Minimum video duration required (default 5 minutes)",
    )
    player_ids: Mapped[list[str]] = mapped_column(
        ArrayOrJSON,
        nullable=False,
        comment="Player IDs involved (handles both ARRAY and JSON types)",
    )
    primary_player_id: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        index=True,
        comment="Primary player anchor for player-centered sessions",
    )
    discipline: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment=(
            "V2 discipline context (batting, pace_bowling, spin_bowling, wicketkeeping, fielding)"
        ),
    )
    coaching_focus: Mapped[str | None] = mapped_column(
        String(160),
        nullable=True,
        comment="Optional coaching focus entered when creating a session",
    )

    # S3 storage details
    s3_bucket: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="S3 bucket name where video is stored"
    )
    s3_key: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="S3 object key for the video file"
    )
    file_size_bytes: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="File size in bytes for quota tracking"
    )

    # Pitch calibration data
    pitch_corners: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="4 corner points for pitch homography: [{x, y}, {x, y}, {x, y}, {x, y}]",
    )

    # Status tracking
    status: Mapped[VideoSessionStatus] = mapped_column(
        SAEnum(VideoSessionStatus, name="video_session_status"),
        default=VideoSessionStatus.pending,
        nullable=False,
    )

    # Timestamps
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    analysis_jobs: Mapped[list[VideoAnalysisJob]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_video_sessions_owner", "owner_type", "owner_id"),
        Index("ix_video_sessions_status", "status"),
        Index("ix_video_sessions_created_at", "created_at"),
    )


class VideoAnalysisJob(Base):
    """Video analysis job for processing video content.

    Represents an async job in the SQS queue for frame extraction, pose detection, etc.
    """

    __tablename__ = "video_analysis_jobs"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )

    # Reference to session
    session_id: Mapped[str] = mapped_column(
        String, ForeignKey("video_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # Job configuration
    sample_fps: Mapped[int] = mapped_column(
        Integer, default=10, nullable=False, comment="Frames sampled per second"
    )
    include_frames: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="Include per-frame data in results",
    )

    # Status and error handling
    status: Mapped[VideoAnalysisJobStatus] = mapped_column(
        SAEnum(VideoAnalysisJobStatus, name="video_analysis_job_status"),
        default=VideoAnalysisJobStatus.queued,
        nullable=False,
    )

    # Progress tracking (0-100) and stage label
    progress_pct: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
        comment="Progress percent (0-100) across quick/deep stages",
    )
    stage: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        comment="Current stage label (e.g. QUICK, DEEP)",
    )

    # Stage control
    deep_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
        comment="If false, job completes after quick stage",
    )
    deep_mode: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default="cpu",
        comment="Deep processing mode: cpu (monolithic) or gpu (chunked)",
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="Error details if job failed"
    )

    # Chunked processing tracking
    total_chunks: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="Total number of chunks for GPU processing",
    )
    completed_chunks: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=0,
        comment="Number of completed chunks",
    )
    video_duration_seconds: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="Video duration in seconds",
    )

    # Analysis configuration
    analysis_mode: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        comment="Analysis mode: batting, bowling, or wicketkeeping",
    )

    # SQS tracking
    sqs_message_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="AWS SQS message ID when enqueued"
    )

    # S3 storage snapshot (immutable per job - prevents 404s from session mutations)
    s3_bucket: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="S3 bucket snapshot at job creation"
    )
    s3_key: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="S3 key snapshot at job creation"
    )

    # Results storage
    # Keep legacy `results` for backward compatibility (older clients/tests)
    results: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Legacy combined analysis results"
    )

    # New staged results
    quick_results: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Quick pass results JSON"
    )
    deep_results: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Deep pass results JSON"
    )

    # Extracted artifacts for frontend consumption
    quick_findings: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Quick pass findings extracted from quick_results"
    )
    quick_report: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Quick pass report extracted from quick_results"
    )
    deep_findings: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Deep pass findings extracted from deep_results"
    )
    deep_report: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Deep pass report extracted from deep_results"
    )

    # S3 artifact keys for large payloads
    quick_results_s3_key: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="S3 key for quick results JSON"
    )
    deep_results_s3_key: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="S3 key for deep results JSON"
    )

    # PDF export
    pdf_s3_key: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="S3 key for exported PDF report"
    )
    pdf_generated_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When PDF was generated"
    )

    # Phase 2: Coach goals and outcomes tracking
    coach_goals: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment=(
            "Coach-defined goals: "
            "{zones: [{zone_id, target_accuracy}], metrics: [{code, target_score}]}"
        ),
    )
    outcomes: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment=(
            "Calculated outcomes vs goals: {zones: [...], metrics: [...], overall_compliance_pct}"
        ),
    )
    goal_compliance_pct: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="Overall goal compliance percentage (0-100)"
    )

    # Phase 3: AI coaching suggestions
    coach_suggestions: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment=(
            "AI-generated coaching suggestions: "
            "{primary_focus, secondary_focus, coaching_cues, drills, "
            "proposed_next_goal, rationale}"
        ),
    )
    player_summary: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment=(
            "Player-facing simplified summary of suggestions: "
            "{focus, what_to_practice, encouragement}"
        ),
    )

    # Timestamps
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When processing started"
    )
    completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When processing completed"
    )

    # Per-stage timestamps (optional)
    quick_started_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When quick stage started"
    )
    quick_completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When quick stage completed"
    )
    deep_started_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When deep stage started"
    )
    deep_completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When deep stage completed"
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    session: Mapped[VideoSession] = relationship(back_populates="analysis_jobs")
    chunks: Mapped[list[VideoAnalysisChunk]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_analysis_jobs_session_id", "session_id"),
        Index("ix_analysis_jobs_status", "status"),
        Index("ix_analysis_jobs_created_at", "created_at"),
        Index("ix_analysis_jobs_sqs_message_id", "sqs_message_id"),
    )


class VideoAnalysisChunkStatus(str, enum.Enum):
    """Status of a video analysis chunk."""

    queued = "queued"  # Chunk ready for GPU worker
    processing = "processing"  # Chunk being processed
    completed = "completed"  # Chunk processing complete
    failed = "failed"  # Chunk processing failed


class TargetZone(Base):
    """Coach-defined target zones on the pitch for accuracy analysis."""

    __tablename__ = "target_zones"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    owner_id: Mapped[str] = mapped_column(
        String, nullable=False, index=True, comment="Coach user_id who created the zone"
    )
    session_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("video_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Optional link to specific session",
    )
    name: Mapped[str] = mapped_column(
        String(100), nullable=False, comment="Zone name (e.g., 'Yorker Line', 'Off Stump')"
    )
    shape: Mapped[str] = mapped_column(
        String(20), nullable=False, default="rect", comment="Shape type: rect, circle, polygon"
    )
    definition_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        comment="Shape definition: {x, y, width, height} for rect, {cx, cy, r} for circle, etc.",
    )
    target_accuracy: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="Target accuracy percentage (0.0-1.0) for goal compliance"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, comment="Whether zone is active for analysis"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class VideoAnalysisChunk(Base):
    """Individual chunk for parallel GPU processing.

    Each chunk represents a time segment of the video to be processed independently.
    GPU workers claim chunks via SKIP LOCKED for parallel processing.
    """

    __tablename__ = "video_analysis_chunks"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )

    # Reference to parent job
    job_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("video_analysis_jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Chunk specification
    chunk_index: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="0-based chunk index for ordering"
    )
    start_sec: Mapped[float] = mapped_column(Float, nullable=False, comment="Start time in seconds")
    end_sec: Mapped[float] = mapped_column(Float, nullable=False, comment="End time in seconds")

    # Status tracking
    status: Mapped[VideoAnalysisChunkStatus] = mapped_column(
        SAEnum(VideoAnalysisChunkStatus, name="video_analysis_chunk_status"),
        default=VideoAnalysisChunkStatus.queued,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, comment="Number of processing attempts"
    )

    # Results
    artifact_s3_key: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
        comment="S3 key for chunk JSON output: jobs/{job_id}/chunks/chunk_{index:04d}.json",
    )
    runtime_ms: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="Processing time in milliseconds"
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="Error details if chunk failed"
    )

    # Timestamps
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When processing started"
    )
    completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="When processing completed"
    )

    # Relationships
    job: Mapped[VideoAnalysisJob] = relationship(back_populates="chunks")

    __table_args__ = (
        Index("ix_analysis_chunks_job_id", "job_id"),
        Index("ix_analysis_chunks_status", "status"),
        Index("ix_analysis_chunks_job_chunk_idx", "job_id", "chunk_index", unique=True),
    )


# ---------------------------------------------------------------------------
# Phase 5C - Historical Import Batch Tracking
# ---------------------------------------------------------------------------


class HistoricalImportBatch(Base):
    """Tracks metadata for each historical JSON import dry-run preview.

    Persisted only when the caller explicitly requests record_preview=true.
    Phase 5C: never creates Game/Delivery/Player/Team rows; is_finalized stays False.
    Phase 5D: apply path sets is_finalized=True and applied_game_id after a successful write.
    """

    __tablename__ = "historical_import_batches"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )

    # Ownership - at least one should be set when available
    owner_user_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True, comment="User who triggered the import preview"
    )
    owner_org_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True, comment="Org scope for duplicate detection"
    )

    # Source provenance
    source_filename: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="Original upload filename if supplied"
    )
    source_format: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="Detected format: cricksy_fixture, cricsheet_json, unknown",
    )
    source_hash_sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
        comment="SHA-256 of canonical JSON bytes for exact dup detection",
    )

    # Semantic duplicate key - competition|date|team_a|team_b when derivable
    semantic_key: Mapped[str | None] = mapped_column(
        String(512), nullable=True, index=True, comment="Semantic match key for fuzzy dup detection"
    )

    # Validation summary
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="valid | invalid | unsupported"
    )
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    warning_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    innings_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    delivery_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Full dry-run summary stored as JSON for auditability
    dry_run_summary: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="Serialized dry-run response payload for audit"
    )

    # Write-path gate - always False in Phase 5C; set True by Phase 5D apply path
    is_finalized: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="True only when actual Game rows have been committed (Phase 5D+)",
    )

    # Phase 5D: ID of the Game row created when this batch was applied.
    # Null until apply succeeds; enables rollback and audit.
    applied_game_id: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        comment="Game.id created by Phase 5D apply; null until batch is finalized",
    )

    # Timestamps
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_hist_import_hash_user", "source_hash_sha256", "owner_user_id"),
        Index("ix_hist_import_hash_org", "source_hash_sha256", "owner_org_id"),
        Index("ix_hist_import_semantic_user", "semantic_key", "owner_user_id"),
        Index("ix_hist_import_semantic_org", "semantic_key", "owner_org_id"),
    )


# ---------------------------------------------------------------------------
# Phase 10E - Historical Player Registry + Identity Resolution
# ---------------------------------------------------------------------------


class HistoricalPlayerResolutionState(str, enum.Enum):
    unresolved = "unresolved"
    auto_resolved = "auto_resolved"
    manually_resolved = "manually_resolved"
    ambiguous = "ambiguous"
    blocked = "blocked"
    duplicate = "duplicate"


class HistoricalSourcePlayerRegistry(Base):
    __tablename__ = "historical_source_player_registry"

    source_player_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    source_player_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_schema: Mapped[str] = mapped_column(String(64), nullable=False)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False)
    resolution_state: Mapped[HistoricalPlayerResolutionState] = mapped_column(
        SAEnum(HistoricalPlayerResolutionState, name="historical_player_resolution_state"),
        nullable=False,
        default=HistoricalPlayerResolutionState.unresolved,
        server_default=HistoricalPlayerResolutionState.unresolved.value,
        index=True,
    )
    canonical_player_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("players.id", ondelete="SET NULL"), nullable=True, index=True
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    mapping_method: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    manual_override: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    first_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    match_references: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    competition_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    provenance_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    alias_references: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    metadata_field_history: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    metadata_conflicts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    career_profile_foundation: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_hist_source_player_unique_key",
            "source_system",
            "source_schema",
            "normalized_name",
            unique=True,
        ),
    )


class HistoricalSourcePlayerAlias(Base):
    __tablename__ = "historical_source_player_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("historical_source_player_registry.source_player_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    alias_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_alias: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_schema: Mapped[str] = mapped_column(String(64), nullable=False)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_reference: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    first_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_hist_source_player_alias_unique",
            "source_player_id",
            "normalized_alias",
            "source_schema",
            "source_system",
            unique=True,
        ),
    )


class HistoricalPlayerResolutionQueue(Base):
    __tablename__ = "historical_player_resolution_queue"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    source_player_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("historical_source_player_registry.source_player_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    queue_state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    reason: Mapped[str] = mapped_column(String(128), nullable=False, default="unresolved")
    resolution_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------
# Phase 10G - Competition Squad/Roster Intelligence
# ---------------------------------------------------------------------------


class HistoricalCompetitionRosterStatus(str, enum.Enum):
    named_squad = "named_squad"
    playing_xi = "playing_xi"
    substitute = "substitute"
    unresolved = "unresolved"
    unavailable_unknown = "unavailable_unknown"


class HistoricalCompetitionRosterEntry(Base):
    __tablename__ = "historical_competition_roster_entries"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    competition_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    competition_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    season: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    team_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    roster_status: Mapped[HistoricalCompetitionRosterStatus] = mapped_column(
        SAEnum(HistoricalCompetitionRosterStatus, name="historical_competition_roster_status"),
        nullable=False,
        default=HistoricalCompetitionRosterStatus.unavailable_unknown,
        server_default=HistoricalCompetitionRosterStatus.unavailable_unknown.value,
        index=True,
    )
    canonical_player_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("players.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_player_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("historical_source_player_registry.source_player_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_player_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_source_player_name: Mapped[str] = mapped_column(
        String(255), nullable=False, index=True
    )
    source_schema: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    batch_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("historical_import_batches.id", ondelete="SET NULL"), nullable=True
    )
    game_id: Mapped[str | None] = mapped_column(String, ForeignKey("games.id", ondelete="SET NULL"))
    provenance_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    conflict_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_hist_comp_roster_unique_context",
            "source_system",
            "source_schema",
            "game_id",
            "team_name",
            "roster_status",
            "normalized_source_player_name",
            unique=True,
        ),
        Index(
            "ix_hist_comp_roster_comp_season_team",
            "competition_type",
            "competition_name",
            "season",
            "team_name",
        ),
    )


# ---------------------------------------------------------------------------
# Phase 10H - Venue Intelligence Backfill
# ---------------------------------------------------------------------------


class HistoricalVenueVerificationStatus(str, enum.Enum):
    unverified = "unverified"
    verified = "verified"
    review_required = "review_required"


class HistoricalVenueResolutionState(str, enum.Enum):
    resolved = "resolved"
    unresolved = "unresolved"
    review_required = "review_required"


class HistoricalVenueIntelligence(Base):
    __tablename__ = "historical_venue_intelligence"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    canonical_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_canonical_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    short_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    normalized_short_name: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    alternate_names: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    region: Mapped[str | None] = mapped_column(String(128), nullable=True)
    country: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(128), nullable=True)
    venue_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    indoor_outdoor: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verification_status: Mapped[HistoricalVenueVerificationStatus] = mapped_column(
        SAEnum(HistoricalVenueVerificationStatus, name="historical_venue_verification_status"),
        nullable=False,
        default=HistoricalVenueVerificationStatus.unverified,
        server_default=HistoricalVenueVerificationStatus.unverified.value,
        index=True,
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_from_import: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    provenance_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    first_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class HistoricalVenueAlias(Base):
    __tablename__ = "historical_venue_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    venue_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("historical_venue_intelligence.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    alias_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_alias: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_schema: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_system: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    provenance_reference: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    first_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_hist_venue_alias_unique",
            "venue_id",
            "normalized_alias",
            unique=True,
        ),
    )


class HistoricalVenueResolutionDecision(Base):
    __tablename__ = "historical_venue_resolution_decisions"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    batch_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("historical_import_batches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    game_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("games.id", ondelete="SET NULL"), nullable=True, index=True
    )
    raw_imported_value: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_raw_value: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    canonical_venue_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("historical_venue_intelligence.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    resolution_state: Mapped[HistoricalVenueResolutionState] = mapped_column(
        SAEnum(HistoricalVenueResolutionState, name="historical_venue_resolution_state"),
        nullable=False,
        default=HistoricalVenueResolutionState.unresolved,
        server_default=HistoricalVenueResolutionState.unresolved.value,
        index=True,
    )
    matched_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    unresolved_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_schema: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_system: Mapped[str | None] = mapped_column(String(64), nullable=True)
    competition_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    season: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    provenance_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    resolution_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_hist_venue_resolution_unique_context",
            "game_id",
            "normalized_raw_value",
            "source_schema",
            "source_system",
            unique=True,
        ),
    )


class HistoricalVenueResolutionQueue(Base):
    __tablename__ = "historical_venue_resolution_queue"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    decision_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("historical_venue_resolution_decisions.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        index=True,
    )
    raw_imported_value: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_raw_value: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_schema: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_system: Mapped[str | None] = mapped_column(String(64), nullable=True)
    queue_state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    reason: Mapped[str] = mapped_column(String(128), nullable=False, default="unresolved")
    review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    provenance_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_hist_venue_queue_unique_context",
            "normalized_raw_value",
            "source_schema",
            "source_system",
            "reason",
            unique=True,
        ),
    )


class HistoricalCompetitionVenueUsage(Base):
    __tablename__ = "historical_competition_venue_usage"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    canonical_venue_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("historical_venue_intelligence.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    competition_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    season: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_schema: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_system: Mapped[str | None] = mapped_column(String(64), nullable=True)
    matches_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    game_references: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    provenance_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_hist_comp_venue_usage_unique_context",
            "canonical_venue_id",
            "competition_name",
            "season",
            "source_schema",
            "source_system",
            unique=True,
        ),
    )


# ---------------------------------------------------------------------------
# Phase 8C — AI Insight Review
# ---------------------------------------------------------------------------


class AiInsightReviewState(str, enum.Enum):
    """Review state lifecycle for an AI-generated insight."""

    pending = "pending"
    """Awaiting reviewer action (default for requires_review outputs)."""

    approved = "approved"
    """Approved for internal-use distribution."""

    rejected = "rejected"
    """Blocked / rejected — must not be distributed."""

    changes_requested = "changes_requested"
    """Reviewer has requested revisions before approval."""

    flagged = "flagged"
    """Flagged as containing an unsafe claim or unsupported language."""


class AiInsightFeedbackType(str, enum.Enum):
    """Discrete feedback signal attached to a review action."""

    useful = "useful"
    not_useful = "not_useful"
    unsafe = "unsafe"
    unsupported_claim = "unsupported_claim"


class AiInsightReview(Base):
    """
    Persistent audit record for a reviewer's decision on an AI-generated insight.

    Phase 8C — Governance rule:
        This table stores advisory review metadata only.  It must never be
        used to write back to official scoring, player stats, match results,
        DLS calculations, or any other official cricket truth column.

    One row is created per reviewer action.  The latest row for a given
    (insight_type, insight_id) pair represents the current review state.
    """

    __tablename__ = "ai_insight_reviews"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        nullable=False,
    )

    # Insight identity
    insight_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="AI output type: summary, insight, commentary, recommendation, report, draft",
        index=True,
    )
    insight_id: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        comment="Logical ID for the insight (e.g. match_id, player_id)",
        index=True,
    )

    # Reviewer identity + org at time of review
    reviewer_id: Mapped[str] = mapped_column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=False, index=True
    )
    reviewer_org_id: Mapped[str | None] = mapped_column(
        String, nullable=True, comment="Org at time of review (snapshot)"
    )

    # Review decision
    review_state: Mapped[AiInsightReviewState] = mapped_column(
        String(64),
        nullable=False,
        default=AiInsightReviewState.pending.value,
        index=True,
    )
    feedback_type: Mapped[AiInsightFeedbackType | None] = mapped_column(
        String(64),
        nullable=True,
    )
    note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="Optional reviewer note or change request text",
    )

    # Timestamps
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (Index("ix_ai_insight_review_type_id", "insight_type", "insight_id"),)


# ---------------------------------------------------------------------------
# Phase 10T — Podcast Prep Studio: Saved Reports
# ---------------------------------------------------------------------------


class PodcastPrepReportStatus(str, enum.Enum):
    draft = "draft"
    reviewed = "reviewed"
    approved = "approved"
    archived = "archived"


class PodcastPrepTopicType(str, enum.Enum):
    match = "match"
    tournament = "tournament"
    team = "team"
    archive = "archive"
    custom = "custom"


class PodcastPrepReport(Base):
    """Saved podcast prep report generated in the Podcast Prep Studio.

    Phase 10T: stores deterministic research packs generated from imported
    match/tournament/archive data. All content is derived from real data;
    no fabricated stats are stored.
    """

    __tablename__ = "podcast_prep_reports"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    topic_type: Mapped[PodcastPrepTopicType] = mapped_column(
        SAEnum(PodcastPrepTopicType, name="podcast_prep_topic_type"),
        nullable=False,
        default=PodcastPrepTopicType.custom,
        index=True,
    )
    # Source entity IDs (e.g. match_id, competition_code, season)
    source_match_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    source_competition_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_season: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_team_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Generated content
    generated_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_plain_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    trust_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[PodcastPrepReportStatus] = mapped_column(
        SAEnum(PodcastPrepReportStatus, name="podcast_prep_report_status"),
        nullable=False,
        default=PodcastPrepReportStatus.draft,
        server_default=PodcastPrepReportStatus.draft.value,
        index=True,
    )
    # Creator identity
    created_by_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# ---------------------------------------------------------------------------
# Phase 10T — CPL Current-Season Team / Player Registry
# ---------------------------------------------------------------------------


class CplRosterPlayerStatus(str, enum.Enum):
    active = "active"
    inactive = "inactive"
    retired = "retired"
    disabled = "disabled"
    unknown = "unknown"


class CplRosterTeamStatus(str, enum.Enum):
    active = "active"
    inactive = "inactive"


class CplCurrentSeasonTeam(Base):
    """Current-season CPL team registry record.

    Phase 10T: allows manual registration of current CPL teams for podcast
    prep without requiring all historical matches to be imported.
    """

    __tablename__ = "cpl_current_season_teams"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    competition_code: Mapped[str] = mapped_column(
        String(64), nullable=False, default="CPL_MEN", index=True
    )
    season: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    team_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_team_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    team_short_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    country: Mapped[str | None] = mapped_column(String(128), nullable=True)
    coach_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    captain_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[CplRosterTeamStatus] = mapped_column(
        SAEnum(CplRosterTeamStatus, name="cpl_roster_team_status"),
        nullable=False,
        default=CplRosterTeamStatus.active,
        server_default=CplRosterTeamStatus.active.value,
        index=True,
    )
    home_ground: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_cpl_current_team_unique",
            "competition_code",
            "season",
            "normalized_team_name",
            unique=True,
        ),
    )


class CplCurrentSeasonPlayer(Base):
    """Current-season CPL player registry record.

    Phase 10T: stores manually entered / CSV-imported player data for the
    current CPL season so podcast prep can reference current squads without
    requiring all historical data to be imported.
    """

    __tablename__ = "cpl_current_season_players"

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4()), nullable=False
    )
    competition_code: Mapped[str] = mapped_column(
        String(64), nullable=False, default="CPL_MEN", index=True
    )
    season: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    player_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_player_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    team_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    nationality: Mapped[str | None] = mapped_column(String(128), nullable=True)
    date_of_birth: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    batting_style: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bowling_style: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[CplRosterPlayerStatus] = mapped_column(
        SAEnum(CplRosterPlayerStatus, name="cpl_roster_player_status"),
        nullable=False,
        default=CplRosterPlayerStatus.active,
        server_default=CplRosterPlayerStatus.active.value,
        index=True,
    )
    # True if player appeared in a prior CPL season (derived or manually set)
    is_returning: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    prior_season: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_cpl_current_player_unique",
            "competition_code",
            "season",
            "normalized_player_name",
            unique=True,
        ),
    )
