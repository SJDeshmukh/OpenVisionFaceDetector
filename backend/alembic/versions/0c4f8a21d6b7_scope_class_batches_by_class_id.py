"""Scope bulk-attendance batches to an exact academic class.

Revision ID: 0c4f8a21d6b7
Revises: f95d6a2c4b10
"""

from alembic import op


revision = "0c4f8a21d6b7"
down_revision = "f95d6a2c4b10"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE class_batches ADD COLUMN IF NOT EXISTS class_id INTEGER")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_class_batches_class "
        "ON class_batches(vendor_id, class_id, status)"
    )


def downgrade():
    # Existing attendance drafts may rely on this identifier. Removing it is a
    # data migration and must be reviewed instead of happening automatically.
    raise RuntimeError("class_batches.class_id downgrade requires a reviewed data migration")
