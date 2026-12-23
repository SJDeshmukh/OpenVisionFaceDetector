"""Add multiple faculty invigilators to examination rooms.

Revision ID: 8b7d3e91a4c2
Revises: 6e4c91b7a2d0
Create Date: 2026-12-23
"""

from alembic import op


revision = "8b7d3e91a4c2"
down_revision = "6e4c91b7a2d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE IF NOT EXISTS academic_exam_invigilators (
        id SERIAL PRIMARY KEY,
        vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE,
        faculty_username TEXT NOT NULL REFERENCES system_users(username) ON DELETE CASCADE,
        is_primary INTEGER NOT NULL DEFAULT 0,
        assigned_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, exam_session_id, faculty_username))""")
    op.execute("""INSERT INTO academic_exam_invigilators
        (vendor_id, exam_session_id, faculty_username, is_primary, assigned_by)
        SELECT vendor_id, id, invigilator_username, 1, created_by
        FROM academic_exam_sessions
        ON CONFLICT(vendor_id, exam_session_id, faculty_username) DO NOTHING""")
    op.execute("""CREATE INDEX IF NOT EXISTS idx_exam_invigilators_faculty
        ON academic_exam_invigilators(vendor_id, faculty_username, exam_session_id)""")


def downgrade() -> None:
    raise RuntimeError("Multi-invigilator examination history requires a reviewed data migration")
