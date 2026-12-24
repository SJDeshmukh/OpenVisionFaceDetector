"""Link timetable entries to configured practical sessions.

Revision ID: d42f6a8c1e90
Revises: 8b7d3e91a4c2
Create Date: 2026-12-24
"""

from alembic import op


revision = "d42f6a8c1e90"
down_revision = "8b7d3e91a4c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE academic_timetable_entries "
        "ADD COLUMN IF NOT EXISTS practical_id INTEGER"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Timetable practical assignments require a reviewed data migration"
    )
