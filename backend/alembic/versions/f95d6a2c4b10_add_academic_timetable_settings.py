"""add configurable academic timetable days

Revision ID: f95d6a2c4b10
Revises: e84f6b7c2a10
"""

from alembic import op


revision = "f95d6a2c4b10"
down_revision = "e84f6b7c2a10"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """CREATE TABLE IF NOT EXISTS academic_timetable_settings (
            id SERIAL PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
            class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            day_start_time TEXT NOT NULL DEFAULT '07:00',
            day_end_time TEXT NOT NULL DEFAULT '19:00',
            teaching_weekdays TEXT NOT NULL DEFAULT '[1,2,3,4,5,6,7]',
            created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, class_id)
        )"""
    )
    op.execute(
        """CREATE INDEX IF NOT EXISTS idx_academic_timetable_settings_class
           ON academic_timetable_settings(vendor_id, class_id)"""
    )


def downgrade():
    op.execute("DROP TABLE IF EXISTS academic_timetable_settings")
