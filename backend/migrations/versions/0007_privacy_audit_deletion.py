"""Add PII processing metadata, audit trails, and durable deletion jobs."""
from alembic import op

revision = "0007_privacy_audit_deletion"
down_revision = "0005_memory_followups"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE users ADD COLUMN deletion_requested_at timestamptz")
    op.execute("""CREATE TABLE audit_requests (
        id uuid PRIMARY KEY,
        request_id varchar(80) NOT NULL,
        actor_user_id uuid REFERENCES users(id) ON DELETE CASCADE,
        anonymous boolean NOT NULL,
        method varchar(10) NOT NULL,
        route varchar(180) NOT NULL,
        summary varchar(180) NOT NULL,
        status_code integer,
        latency_ms integer,
        decisions jsonb NOT NULL DEFAULT '[]'::jsonb,
        created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("CREATE INDEX ix_audit_requests_request_id ON audit_requests(request_id)")
    op.execute("CREATE INDEX ix_audit_requests_actor_user_id ON audit_requests(actor_user_id)")
    op.execute("CREATE INDEX ix_audit_requests_created_at ON audit_requests(created_at)")
    op.execute("""CREATE TABLE audit_sources (
        id uuid PRIMARY KEY,
        audit_request_id uuid NOT NULL REFERENCES audit_requests(id) ON DELETE CASCADE,
        source_type varchar(40) NOT NULL,
        source_id varchar(128) NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("CREATE INDEX ix_audit_sources_audit_request_id ON audit_sources(audit_request_id)")
    op.execute("""CREATE TABLE audit_operations (
        id uuid PRIMARY KEY,
        audit_request_id uuid NOT NULL REFERENCES audit_requests(id) ON DELETE CASCADE,
        provider varchar(32) NOT NULL,
        operation varchar(32) NOT NULL,
        model varchar(120) NOT NULL,
        outcome varchar(32) NOT NULL,
        provider_status integer,
        usage_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
        cost_estimate_usd numeric(18,9),
        estimate_partial boolean NOT NULL,
        pricing_as_of varchar(10) NOT NULL,
        latency_ms integer NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("CREATE INDEX ix_audit_operations_audit_request_id ON audit_operations(audit_request_id)")
    op.execute("CREATE INDEX ix_audit_operations_created_at ON audit_operations(created_at)")
    op.execute("""CREATE TABLE deletion_jobs (
        id uuid PRIMARY KEY,
        receipt_hash varchar(64) NOT NULL UNIQUE,
        subject_hash varchar(64) NOT NULL,
        firebase_uid varchar(128),
        request_id varchar(80) NOT NULL,
        status varchar(24) NOT NULL,
        postgres_status varchar(24) NOT NULL,
        audit_status varchar(24) NOT NULL,
        firebase_status varchar(24) NOT NULL,
        browser_status varchar(24) NOT NULL,
        backup_status varchar(32) NOT NULL,
        gemini_status varchar(32) NOT NULL,
        firebase_attempts integer NOT NULL DEFAULT 0,
        last_error_type varchar(80),
        last_attempt_at timestamptz,
        completed_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("CREATE INDEX ix_deletion_jobs_subject_hash ON deletion_jobs(subject_hash)")
    op.execute("CREATE INDEX ix_deletion_jobs_firebase_uid ON deletion_jobs(firebase_uid)")
    op.execute("CREATE INDEX ix_deletion_jobs_created_at ON deletion_jobs(created_at)")
    op.execute("""CREATE TABLE deletion_tombstones (
        subject_hash varchar(64) PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now()
    )""")


def downgrade():
    op.execute("DROP TABLE IF EXISTS deletion_tombstones")
    op.execute("DROP TABLE IF EXISTS deletion_jobs")
    op.execute("DROP TABLE IF EXISTS audit_operations")
    op.execute("DROP TABLE IF EXISTS audit_sources")
    op.execute("DROP TABLE IF EXISTS audit_requests")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS deletion_requested_at")
