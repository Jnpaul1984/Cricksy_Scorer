"""Atomic organization Game completion evidence and recoverable dispatch.

Revision ID: 20261018040000
Revises: 20261018030000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261018040000"
down_revision: str | Sequence[str] | None = "20261018030000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "game_completion_evidence",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "game_id",
            sa.String(),
            nullable=False,
            unique=True,
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
    )
    op.create_index("ix_game_completion_time", "game_completion_evidence", ["occurred_at"])
    op.create_table(
        "game_completion_dispatch",
        sa.Column(
            "evidence_id",
            sa.String(),
            sa.ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)),
        sa.CheckConstraint(
            "state IN ('pending', 'processed', 'failed', 'review_required')",
            name="ck_completion_dispatch_state",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_completion_dispatch_attempts"),
    )
    op.create_index("ix_completion_dispatch_state", "game_completion_dispatch", ["state"])
    op.create_table(
        "game_completion_recovery_audit",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "evidence_id",
            sa.String(),
            sa.ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("actor_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("error_code", sa.String(80)),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_game_completion_recovery_audit_evidence_id",
        "game_completion_recovery_audit",
        ["evidence_id"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION protect_completion_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Completion evidence and recovery audit are append-only'; END; $$""")
        for table in ("game_completion_evidence", "game_completion_recovery_audit"):
            op.execute(
                f"CREATE TRIGGER protect_history BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION protect_completion_history()"
            )


def downgrade() -> None:
    for table in ("game_completion_evidence", "game_completion_recovery_audit"):
        if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError(
                "Cannot downgrade with completion evidence or recovery audit history"
            )
    for table in (
        "game_completion_recovery_audit",
        "game_completion_dispatch",
        "game_completion_evidence",
    ):
        op.drop_table(table)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION protect_completion_history()")
