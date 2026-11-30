"""Add inactive-by-default recovery principals and immutable service attribution.

Revision ID: 20261130020000
Revises: 20261130010000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261130020000"
down_revision: str | Sequence[str] | None = "20261130010000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recovery_service_principals",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("credential_digest", sa.String(64), nullable=False),
        sa.Column("credential_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("team_scopes", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("epoch >= 1", name="ck_service_epoch"),
    )
    constraints = []
    if op.get_bind().dialect.name == "postgresql":
        constraints.append(
            sa.CheckConstraint(
                "expires_at > issued_at AND expires_at <= issued_at + interval '300 seconds'",
                name="ck_service_token_lifetime",
            )
        )
    op.create_table(
        "recovery_service_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "principal_id",
            sa.String(64),
            sa.ForeignKey("recovery_service_principals.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(40), nullable=False),
        sa.Column("audience", sa.String(40), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("id", "principal_id", name="uq_service_token_actor"),
        sa.UniqueConstraint("principal_id", "nonce", name="uq_service_token_nonce"),
        sa.CheckConstraint("epoch >= 1", name="ck_service_token_epoch"),
        sa.CheckConstraint(
            "purpose = 'completion-recovery' AND audience = 'cricksy-recovery-api'",
            name="ck_service_token_purpose",
        ),
        *constraints,
    )
    op.create_table(
        "recovery_service_audit",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "principal_id",
            sa.String(64),
            sa.ForeignKey("recovery_service_principals.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "token_id",
            sa.String(),
            sa.ForeignKey("recovery_service_tokens.id", ondelete="RESTRICT"),
        ),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("request_id", sa.String(64)),
        sa.Column("request_hash", sa.String(64)),
        sa.Column("response", sa.JSON(), nullable=False),
        sa.Column(
            "run_id", sa.String(), sa.ForeignKey("completion_recovery_runs.id", ondelete="RESTRICT")
        ),
        sa.Column(
            "attempt_id",
            sa.String(),
            sa.ForeignKey("completion_recovery_attempts.id", ondelete="RESTRICT"),
        ),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "completion_audit_id",
            sa.String(),
            sa.ForeignKey("game_completion_recovery_audit.id", ondelete="RESTRICT"),
        ),
        sa.UniqueConstraint("id", "principal_id", "token_id", name="uq_service_audit_actor"),
        sa.ForeignKeyConstraint(
            ["token_id", "principal_id"],
            ["recovery_service_tokens.id", "recovery_service_tokens.principal_id"],
            name="fk_service_audit_token_actor",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("principal_id", "request_id", name="uq_service_request"),
        sa.CheckConstraint(
            "(actor_kind = 'human' AND actor_user_id IS NOT NULL AND token_id IS NULL AND request_id IS NULL) OR "
            "(actor_kind = 'service' AND actor_user_id IS NULL AND token_id IS NOT NULL AND request_id IS NOT NULL AND request_hash IS NOT NULL)",
            name="ck_service_audit_actor",
        ),
    )
    for column, target in (
        ("service_principal_id", "recovery_service_principals.id"),
        ("service_token_id", "recovery_service_tokens.id"),
        ("service_audit_id", "recovery_service_audit.id"),
    ):
        op.add_column(
            "completion_recovery_operation_audit", sa.Column(column, sa.String(), nullable=True)
        )
        op.create_foreign_key(
            f"fk_recovery_operation_{column}",
            "completion_recovery_operation_audit",
            target.split(".")[0],
            [column],
            ["id"],
            ondelete="RESTRICT",
            deferrable=column == "service_audit_id",
            initially="DEFERRED" if column == "service_audit_id" else None,
        )
    op.create_check_constraint(
        "ck_recovery_operation_actor",
        "completion_recovery_operation_audit",
        "(service_principal_id IS NULL AND service_token_id IS NULL AND service_audit_id IS NULL) OR "
        "(actor_user_id IS NULL AND service_principal_id IS NOT NULL AND service_token_id IS NOT NULL AND service_audit_id IS NOT NULL)",
    )
    op.create_foreign_key(
        "fk_recovery_operation_service_actor",
        "completion_recovery_operation_audit",
        "recovery_service_audit",
        ["service_audit_id", "service_principal_id", "service_token_id"],
        ["id", "principal_id", "token_id"],
        ondelete="RESTRICT",
        deferrable=True,
        initially="DEFERRED",
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION protect_recovery_service_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Recovery service history is append-only'; END; $$""")
        for table in ("recovery_service_tokens", "recovery_service_audit"):
            op.execute(
                f"CREATE TRIGGER protect_service_history BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION protect_recovery_service_history()"
            )


def downgrade() -> None:
    for table in (
        "recovery_service_audit",
        "recovery_service_tokens",
        "recovery_service_principals",
    ):
        if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError("Cannot downgrade with recovery service identity or history")
    op.drop_constraint(
        "ck_recovery_operation_actor", "completion_recovery_operation_audit", type_="check"
    )
    op.drop_constraint(
        "fk_recovery_operation_service_actor",
        "completion_recovery_operation_audit",
        type_="foreignkey",
    )
    for column in ("service_audit_id", "service_token_id", "service_principal_id"):
        op.drop_constraint(
            f"fk_recovery_operation_{column}",
            "completion_recovery_operation_audit",
            type_="foreignkey",
        )
        op.drop_column("completion_recovery_operation_audit", column)
    for table in (
        "recovery_service_audit",
        "recovery_service_tokens",
        "recovery_service_principals",
    ):
        op.drop_table(table)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION protect_recovery_service_history()")
