"""OR-4 private operational history and provider-neutral notification outbox.

Revision ID: 20261130030000
Revises: 20261130020000

Additive only. A populated downgrade is refused to preserve history; disable
incident/worker/delivery gates for application rollback and retain this schema.
No provider, credential, principal or activation is created.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261130030000"
down_revision = "20261130020000"
branch_labels = None
depends_on = None

DDL = (
    """CREATE TABLE operational_incident_control (
	id VARCHAR NOT NULL,
	proof_cursor VARCHAR,
	principal_cursor VARCHAR,
	scanned_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id)
)""",
    """CREATE TABLE operational_incidents (
	id VARCHAR NOT NULL,
	dedup_key VARCHAR(64) NOT NULL,
	source_kind VARCHAR(20) NOT NULL,
	source_id VARCHAR NOT NULL,
	code VARCHAR(40) NOT NULL,
	severity VARCHAR(16) NOT NULL,
	state VARCHAR(16) NOT NULL,
	version INTEGER NOT NULL,
	occurrences INTEGER NOT NULL,
	escalation INTEGER NOT NULL,
	first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
	last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
	acknowledge_by TIMESTAMP WITH TIME ZONE NOT NULL,
	escalate_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_incident_source_code CHECK (source_kind IN ('service','dispatch') AND code IN ('dispatch_failed','review_required','pending_aging','worker_error','monitor_incomplete','heartbeat_missing')),
	CONSTRAINT ck_incident_state CHECK (state IN ('open','acknowledged','resolved','disposed')),
	CONSTRAINT ck_incident_severity CHECK (severity IN ('warning','critical')),
	CONSTRAINT ck_incident_counters CHECK (version >= 1 AND occurrences >= 1 AND escalation >= 0),
	UNIQUE (dedup_key)
)""",
    """CREATE INDEX ix_incident_due ON operational_incidents (state, escalate_at)""",
    """CREATE TABLE operational_incident_events (
	id VARCHAR NOT NULL,
	incident_id VARCHAR NOT NULL,
	sequence INTEGER NOT NULL,
	kind VARCHAR(32) NOT NULL,
	actor_kind VARCHAR(16) NOT NULL,
	actor_user_id VARCHAR,
	principal_id VARCHAR(64),
	source_audit_id VARCHAR,
	request_key VARCHAR(64),
	request_hash VARCHAR(64),
	reason_code VARCHAR(32) NOT NULL,
	result JSON NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_incident_event_kind CHECK (sequence >= 1 AND kind IN ('detected','observed','reopened','escalated','acknowledge','disposition','resolve','pause','resume')),
	CONSTRAINT ck_incident_event_receipt CHECK ((actor_kind='human' AND request_key IS NOT NULL AND request_hash IS NOT NULL AND source_audit_id IS NULL) OR (actor_kind='service' AND source_audit_id IS NOT NULL AND request_key IS NULL AND request_hash IS NULL) OR (actor_kind='system' AND source_audit_id IS NULL AND request_key IS NULL AND request_hash IS NULL)),
	CONSTRAINT uq_incident_sequence UNIQUE (incident_id, sequence),
	CONSTRAINT ck_incident_actor_kind CHECK (actor_kind IN ('human','service','system')),
	CONSTRAINT ck_incident_actor CHECK ((actor_kind='human' AND actor_user_id IS NOT NULL AND principal_id IS NULL) OR (actor_kind='service' AND actor_user_id IS NULL AND principal_id IS NOT NULL) OR (actor_kind='system' AND actor_user_id IS NULL AND principal_id IS NULL)),
	FOREIGN KEY(incident_id) REFERENCES operational_incidents (id) ON DELETE RESTRICT,
	FOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE RESTRICT,
	FOREIGN KEY(principal_id) REFERENCES recovery_service_principals (id) ON DELETE RESTRICT,
	FOREIGN KEY(source_audit_id) REFERENCES recovery_service_audit (id) ON DELETE RESTRICT,
	UNIQUE (request_key)
)""",
    """CREATE TABLE operational_monitor_state (
	principal_id VARCHAR(64) NOT NULL,
	last_heartbeat_at TIMESTAMP WITH TIME ZONE,
	last_scan_at TIMESTAMP WITH TIME ZONE,
	complete BOOLEAN,
	PRIMARY KEY (principal_id),
	FOREIGN KEY(principal_id) REFERENCES recovery_service_principals (id) ON DELETE RESTRICT
)""",
    """CREATE TABLE operational_notification_outbox (
	id VARCHAR NOT NULL,
	incident_id VARCHAR NOT NULL,
	event_id VARCHAR NOT NULL,
	channel VARCHAR(16) NOT NULL,
	target VARCHAR(16) NOT NULL,
	state VARCHAR(16) NOT NULL,
	send_count INTEGER NOT NULL,
	sequence INTEGER NOT NULL,
	lease_id VARCHAR,
	lease_until TIMESTAMP WITH TIME ZONE,
	next_attempt_at TIMESTAMP WITH TIME ZONE NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_notification_lease CHECK ((state='leased' AND lease_id IS NOT NULL AND lease_until IS NOT NULL) OR (state!='leased' AND lease_id IS NULL AND lease_until IS NULL)),
	CONSTRAINT uq_incident_notification UNIQUE (event_id, channel, target),
	CONSTRAINT ck_notification_state CHECK (state IN ('pending','leased','unknown','delivered','failed')),
	CONSTRAINT ck_notification_target CHECK (channel IN ('email','mobile') AND target IN ('primary','backup')),
	CONSTRAINT ck_notification_budget CHECK (send_count BETWEEN 0 AND 5 AND sequence >= 0),
	FOREIGN KEY(incident_id) REFERENCES operational_incidents (id) ON DELETE RESTRICT,
	FOREIGN KEY(event_id) REFERENCES operational_incident_events (id) ON DELETE RESTRICT
)""",
    """CREATE INDEX ix_notification_due ON operational_notification_outbox (state, next_attempt_at)""",
    """CREATE TABLE operational_notification_attempts (
	id VARCHAR NOT NULL,
	notification_id VARCHAR NOT NULL,
	sequence INTEGER NOT NULL,
	kind VARCHAR(16) NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE NOT NULL,
	deadline_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_notification_attempt_time CHECK (deadline_at > started_at),
	CONSTRAINT uq_notification_attempt UNIQUE (notification_id, sequence),
	CONSTRAINT ck_notification_attempt CHECK (kind IN ('send','reconcile') AND sequence >= 1),
	FOREIGN KEY(notification_id) REFERENCES operational_notification_outbox (id) ON DELETE RESTRICT
)""",
    """CREATE TABLE operational_notification_receipts (
	id VARCHAR NOT NULL,
	attempt_id VARCHAR NOT NULL,
	outcome VARCHAR(16) NOT NULL,
	receipt_digest VARCHAR(64),
	recorded_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_notification_receipt_digest CHECK (receipt_digest IS NULL OR length(receipt_digest)=64),
	CONSTRAINT uq_notification_receipt UNIQUE (attempt_id),
	CONSTRAINT ck_notification_outcome CHECK (outcome IN ('delivered','retryable','unknown','permanent')),
	CONSTRAINT ck_notification_delivery_proof CHECK (outcome != 'delivered' OR receipt_digest IS NOT NULL),
	FOREIGN KEY(attempt_id) REFERENCES operational_notification_attempts (id) ON DELETE RESTRICT
)""",
)

HISTORY = (
    "operational_incident_events",
    "operational_notification_attempts",
    "operational_notification_receipts",
)
TABLES = (
    "operational_incident_control",
    "operational_incidents",
    "operational_incident_events",
    "operational_monitor_state",
    "operational_notification_outbox",
    "operational_notification_attempts",
    "operational_notification_receipts",
)


def upgrade() -> None:
    for statement in DDL:
        op.execute(statement)
    op.execute("""CREATE FUNCTION protect_operational_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'Operational history is append-only'; END; $$""")
    op.execute("""CREATE FUNCTION protect_notification_facts() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (NEW.id, NEW.incident_id, NEW.event_id, NEW.channel, NEW.target, NEW.created_at)
         IS DISTINCT FROM (OLD.id, OLD.incident_id, OLD.event_id, OLD.channel, OLD.target, OLD.created_at)
      THEN RAISE EXCEPTION 'Notification identity and routing facts are immutable'; END IF;
      RETURN NEW;
    END; $$""")
    op.execute(
        "CREATE TRIGGER protect_notification_facts BEFORE UPDATE ON operational_notification_outbox FOR EACH ROW EXECUTE FUNCTION protect_notification_facts()"
    )
    for table in HISTORY:
        op.execute(
            f"CREATE TRIGGER protect_operational_history BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION protect_operational_history()"
        )


def downgrade() -> None:
    for table in TABLES:
        if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError("Cannot downgrade populated operational incident history or state")
    for table in reversed(TABLES):
        op.drop_table(table)
    op.execute("DROP FUNCTION protect_operational_history()")
    op.execute("DROP FUNCTION protect_notification_facts()")
