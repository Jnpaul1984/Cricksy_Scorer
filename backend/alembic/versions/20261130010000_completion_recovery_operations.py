"""Add bounded recovery coordination separately from immutable completion proof.

Revision ID: 20261130010000
Revises: 20261018040000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261130010000"
down_revision: str | Sequence[str] | None = "20261018040000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "completion_recovery_control",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("owner_run_id", sa.String()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("cursor_at", sa.DateTime(timezone=True)),
        sa.Column("cursor_id", sa.String()),
    )
    op.create_table(
        "completion_recovery_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("owner", sa.String(128), nullable=False),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("selected", sa.Integer(), nullable=False),
        sa.Column("selection_limit", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "selected >= 0 AND selected <= selection_limit", name="ck_recovery_selected"
        ),
        sa.CheckConstraint("selection_limit BETWEEN 1 AND 50", name="ck_recovery_selection_limit"),
        sa.CheckConstraint(
            "state IN ('running', 'finished', 'interrupted', 'timed_out')",
            name="ck_recovery_run_state",
        ),
    )
    op.create_table(
        "completion_recovery_proof_state",
        sa.Column(
            "evidence_id",
            sa.String(),
            sa.ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("initial_reserved", sa.Boolean(), nullable=False),
        sa.Column("retries_reserved", sa.Integer(), nullable=False),
        sa.Column("next_eligible_at", sa.DateTime(timezone=True)),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("lease_run_id", sa.String()),
        sa.Column("lease_fence", sa.BigInteger()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.CheckConstraint("retries_reserved BETWEEN 0 AND 5", name="ck_recovery_retry_budget"),
    )
    op.create_table(
        "completion_recovery_attempts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(),
            sa.ForeignKey("completion_recovery_runs.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "evidence_id",
            sa.String(),
            sa.ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("dispatch_attempts", sa.Integer(), nullable=False),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("evidence_id", "ordinal", name="uq_recovery_proof_ordinal"),
        sa.UniqueConstraint("run_id", "evidence_id", name="uq_recovery_run_proof"),
        sa.CheckConstraint("ordinal BETWEEN 0 AND 5", name="ck_recovery_attempt_ordinal"),
        sa.CheckConstraint("dispatch_attempts >= 0", name="ck_recovery_dispatch_version"),
        sa.CheckConstraint(
            "outcome IN ('reserved', 'processed', 'failed', 'review_required', 'deferred', "
            "'interrupted', 'deadline', 'superseded')",
            name="ck_recovery_attempt_outcome",
        ),
    )
    op.create_index(
        "ix_completion_recovery_attempts_run_id", "completion_recovery_attempts", ["run_id"]
    )
    op.create_table(
        "completion_recovery_operation_audit",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "run_id", sa.String(), sa.ForeignKey("completion_recovery_runs.id", ondelete="RESTRICT")
        ),
        sa.Column(
            "evidence_id",
            sa.String(),
            sa.ForeignKey("game_completion_evidence.id", ondelete="RESTRICT"),
        ),
        sa.Column(
            "attempt_id",
            sa.String(),
            sa.ForeignKey("completion_recovery_attempts.id", ondelete="RESTRICT"),
        ),
        sa.Column("actor_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_completion_recovery_operation_audit_run_id",
        "completion_recovery_operation_audit",
        ["run_id"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION protect_recovery_operation_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Recovery operational history is append-only'; END; $$""")
        op.execute("""CREATE TRIGGER protect_recovery_operations BEFORE UPDATE OR DELETE
        ON completion_recovery_operation_audit FOR EACH ROW
        EXECUTE FUNCTION protect_recovery_operation_history()""")


def downgrade() -> None:
    # Never discard accounting/reservations either, even if an audit write was absent.
    for table in (
        "completion_recovery_operation_audit",
        "completion_recovery_attempts",
        "completion_recovery_proof_state",
        "completion_recovery_runs",
        "completion_recovery_control",
    ):
        if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError("Cannot downgrade with recovery operational history or coordination")
    for table in (
        "completion_recovery_operation_audit",
        "completion_recovery_attempts",
        "completion_recovery_proof_state",
        "completion_recovery_runs",
        "completion_recovery_control",
    ):
        op.drop_table(table)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION protect_recovery_operation_history()")
