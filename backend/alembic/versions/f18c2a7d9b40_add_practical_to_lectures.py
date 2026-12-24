"""Link attendance lectures directly to configured practicals.

Revision ID: f18c2a7d9b40
Revises: e73b1c9d4a20
Create Date: 2026-12-24
"""

from alembic import op


revision = "f18c2a7d9b40"
down_revision = "e73b1c9d4a20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE lectures ADD COLUMN IF NOT EXISTS practical_id INTEGER")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_lectures_practical "
        "ON lectures(vendor_id, practical_id, lecture_date)"
    )


def downgrade() -> None:
    raise RuntimeError("Practical attendance linkage must be retained")
