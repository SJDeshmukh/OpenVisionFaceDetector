"""Add multi-cohort and cross-branch examination rooms.

Revision ID: 6e4c91b7a2d0
Revises: 0c4f8a21d6b7
Create Date: 2026-12-23
"""

from alembic import op


revision = "6e4c91b7a2d0"
down_revision = "0c4f8a21d6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE IF NOT EXISTS academic_exam_sessions (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        academic_session_id INTEGER NOT NULL REFERENCES academic_sessions(id) ON DELETE CASCADE,
        scope_type TEXT NOT NULL DEFAULT 'BRANCH', exam_name TEXT NOT NULL,
        paper_code TEXT, paper_name TEXT NOT NULL, exam_date DATE NOT NULL,
        start_time TEXT NOT NULL, end_time TEXT NOT NULL, room TEXT NOT NULL,
        invigilator_username TEXT NOT NULL REFERENCES system_users(username),
        status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
    op.execute("""CREATE TABLE IF NOT EXISTS academic_exam_session_classes (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE,
        class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
        added_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, exam_session_id, class_id))""")
    op.execute("""CREATE TABLE IF NOT EXISTS academic_exam_candidates (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE,
        person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
        enrollment_id INTEGER, class_id INTEGER REFERENCES classes(id),
        academic_session_id INTEGER, program_id INTEGER, year_of_study INTEGER,
        semester INTEGER, division TEXT, roll_number TEXT, source TEXT NOT NULL DEFAULT 'CLASS_ROSTER',
        is_active INTEGER NOT NULL DEFAULT 1, added_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, exam_session_id, person_id))""")
    op.execute("""CREATE TABLE IF NOT EXISTS academic_exam_attendance (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        exam_session_id INTEGER NOT NULL REFERENCES academic_exam_sessions(id) ON DELETE CASCADE,
        person_id INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'absent', marked_at TIMESTAMP,
        marked_by TEXT, evidence_image TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, exam_session_id, person_id))""")
    op.execute("ALTER TABLE class_batches ADD COLUMN IF NOT EXISTS exam_session_id INTEGER")
    op.execute("CREATE INDEX IF NOT EXISTS idx_exam_sessions_schedule ON academic_exam_sessions(vendor_id, exam_date, start_time, end_time, status)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_exam_sessions_invigilator ON academic_exam_sessions(vendor_id, invigilator_username, exam_date, status)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_exam_candidates_room ON academic_exam_candidates(vendor_id, exam_session_id, is_active, person_id)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_exam_candidates_conflict ON academic_exam_candidates(vendor_id, person_id, exam_session_id)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_class_batches_exam ON class_batches(vendor_id, exam_session_id, status)")


def downgrade() -> None:
    raise RuntimeError("Examination-room history requires a reviewed data migration")
