"""Add immutable hostel evening round settings and verification records.

Revision ID: ba61f2d947e3
Revises: c71e9b4a2f30
"""
from alembic import op
import sqlalchemy as sa

revision = "ba61f2d947e3"
down_revision = "c71e9b4a2f30"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "hostel_evening_config_versions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("vendor_id", sa.Integer, sa.ForeignKey("vendors.id"), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("start_time", sa.String(5), nullable=False),
        sa.Column("end_time", sa.String(5), nullable=False),
        sa.Column("timezone", sa.Text, nullable=False),
        sa.Column("effective_from_utc", sa.DateTime, nullable=False),
        sa.Column("changed_by", sa.Text, nullable=False),
    )
    op.create_index("idx_evening_config_lookup", "hostel_evening_config_versions", ["vendor_id", "effective_from_utc", "id"])
    op.create_table(
        "hostel_evening_verifications",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("vendor_id", sa.Integer, sa.ForeignKey("vendors.id"), nullable=False),
        sa.Column("person_id", sa.Integer, sa.ForeignKey("faces.id"), nullable=False),
        sa.Column("config_id", sa.Integer, sa.ForeignKey("hostel_evening_config_versions.id"), nullable=False),
        sa.Column("round_date", sa.Date, nullable=False),
        sa.Column("verified_at_utc", sa.DateTime, nullable=False),
        sa.Column("received_at_utc", sa.DateTime, nullable=False),
        sa.Column("device_id", sa.Text, nullable=True),
        sa.Column("source_event_id", sa.Text, nullable=False),
        sa.UniqueConstraint("vendor_id", "person_id", "round_date", name="uq_evening_person_round"),
        sa.UniqueConstraint("vendor_id", "source_event_id", name="uq_evening_source_event"),
    )
    op.create_index("idx_evening_round", "hostel_evening_verifications", ["vendor_id", "round_date"])


def downgrade():
    # Round evidence must not be silently destroyed by a downgrade.
    raise RuntimeError("Evening attendance evidence requires an explicit archival migration before downgrade")
