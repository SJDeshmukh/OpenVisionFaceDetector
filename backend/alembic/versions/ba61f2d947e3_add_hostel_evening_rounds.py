"""Add immutable hostel evening round settings and verification records.

Revision ID: ba61f2d947e3
Revises: c71e9b4a2f30
"""
from alembic import op

revision = "ba61f2d947e3"
down_revision = "c71e9b4a2f30"
branch_labels = None
depends_on = None


def upgrade():
    # init_schemas() may have already created these tables before Alembic runs
    # on a legacy production database. Keep adoption/restarts idempotent.
    op.execute(
        """CREATE TABLE IF NOT EXISTS hostel_evening_config_versions (
            id SERIAL PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id),
            enabled BOOLEAN NOT NULL,
            start_time VARCHAR(5) NOT NULL,
            end_time VARCHAR(5) NOT NULL,
            timezone TEXT NOT NULL,
            effective_from_utc TIMESTAMP NOT NULL,
            changed_by TEXT NOT NULL
        )"""
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_evening_config_lookup "
        "ON hostel_evening_config_versions (vendor_id, effective_from_utc, id)"
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS hostel_evening_verifications (
            id SERIAL PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id),
            person_id INTEGER NOT NULL REFERENCES faces(id),
            config_id INTEGER NOT NULL REFERENCES hostel_evening_config_versions(id),
            round_date DATE NOT NULL,
            verified_at_utc TIMESTAMP NOT NULL,
            received_at_utc TIMESTAMP NOT NULL,
            device_id TEXT,
            source_event_id TEXT NOT NULL,
            CONSTRAINT uq_evening_person_round UNIQUE (vendor_id, person_id, round_date),
            CONSTRAINT uq_evening_source_event UNIQUE (vendor_id, source_event_id)
        )"""
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_evening_round "
        "ON hostel_evening_verifications (vendor_id, round_date)"
    )


def downgrade():
    # Round evidence must not be silently destroyed by a downgrade.
    raise RuntimeError("Evening attendance evidence requires an explicit archival migration before downgrade")
