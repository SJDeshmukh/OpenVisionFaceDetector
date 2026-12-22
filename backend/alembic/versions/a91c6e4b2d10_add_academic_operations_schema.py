"""Add the normalized academic operations schema.

Revision ID: a91c6e4b2d10
Revises: f4a8c2d19e71
Create Date: 2026-12-22

This migration is deliberately additive and idempotent because the first
production rollout adopts databases previously maintained by ``init_schemas``.
"""

from alembic import op


revision = "a91c6e4b2d10"
down_revision = "f4a8c2d19e71"
branch_labels = None
depends_on = None


TABLES = (
    """CREATE TABLE IF NOT EXISTS academic_sessions (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        code TEXT NOT NULL, name TEXT NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL,
        status TEXT NOT NULL DEFAULT 'PLANNED', created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, code))""",
    """CREATE TABLE IF NOT EXISTS academic_programs (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
        code TEXT NOT NULL, name TEXT NOT NULL, department_code TEXT, duration_years INTEGER NOT NULL,
        structure TEXT NOT NULL DEFAULT 'SEMESTER', semesters_per_year INTEGER NOT NULL DEFAULT 2,
        is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, code))""",
    """CREATE TABLE IF NOT EXISTS academic_admin_scopes (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, username TEXT NOT NULL,
        academic_session_id INTEGER NOT NULL, program_id INTEGER, year_of_study INTEGER NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, username, academic_session_id, program_id, year_of_study))""",
    """CREATE TABLE IF NOT EXISTS academic_branch_admin_scopes (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, username TEXT NOT NULL,
        academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, username, academic_session_id, program_id))""",
    """CREATE TABLE IF NOT EXISTS faculty_academic_assignments (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, faculty_username TEXT NOT NULL,
        class_id INTEGER NOT NULL, subject_name TEXT NOT NULL, assigned_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, faculty_username, class_id, subject_name))""",
    """CREATE TABLE IF NOT EXISTS academic_faculty_scope_assignments (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, faculty_username TEXT NOT NULL,
        academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
        year_of_study INTEGER NOT NULL, semester INTEGER, subject_name TEXT NOT NULL,
        assigned_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS academic_timetable_entries (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
        faculty_username TEXT NOT NULL, subject_name TEXT NOT NULL, weekday INTEGER NOT NULL,
        period_number INTEGER NOT NULL, start_time TEXT, end_time TEXT, room TEXT, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, class_id, weekday, period_number))""",
    """CREATE TABLE IF NOT EXISTS academic_event_types (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
        name TEXT NOT NULL, category TEXT NOT NULL, attendance_mode TEXT NOT NULL, color TEXT,
        is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, program_id, name))""",
    """CREATE TABLE IF NOT EXISTS academic_calendar_events (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
        event_type_id INTEGER NOT NULL, event_date DATE NOT NULL, period_number INTEGER,
        start_time TEXT, end_time TEXT, subject_name TEXT, faculty_username TEXT,
        title TEXT NOT NULL, room TEXT, notes TEXT, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS academic_institution_holidays (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL,
        name TEXT NOT NULL, holiday_date DATE NOT NULL, notes TEXT, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, academic_session_id, holiday_date))""",
    """CREATE TABLE IF NOT EXISTS academic_subjects (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL,
        program_id INTEGER NOT NULL, year_of_study INTEGER NOT NULL, semester INTEGER,
        name TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, academic_session_id, program_id, year_of_study, name))""",
    """CREATE TABLE IF NOT EXISTS academic_practicals (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
        name TEXT NOT NULL, subject_name TEXT NOT NULL, session_type TEXT NOT NULL,
        faculty_username TEXT, room TEXT, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS academic_practical_groups (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, practical_id INTEGER NOT NULL,
        name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(vendor_id, practical_id, name))""",
    """CREATE TABLE IF NOT EXISTS academic_practical_group_members (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, practical_id INTEGER NOT NULL,
        group_id INTEGER NOT NULL, person_id INTEGER NOT NULL, assigned_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, practical_id, person_id))""",
    """CREATE TABLE IF NOT EXISTS student_enrollments (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL,
        academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, class_id INTEGER,
        year_of_study INTEGER NOT NULL, semester INTEGER, division TEXT NOT NULL, roll_number TEXT,
        status TEXT NOT NULL DEFAULT 'ACTIVE', effective_from DATE NOT NULL, effective_to DATE,
        source TEXT NOT NULL DEFAULT 'MANUAL', change_reason TEXT NOT NULL DEFAULT 'Initial enrollment',
        created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS academic_promotion_batches (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, source_class_id INTEGER NOT NULL,
        source_session_id INTEGER NOT NULL, target_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
        source_year_of_study INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'DRAFT', created_by TEXT NOT NULL,
        submitted_by TEXT, reviewed_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, submitted_at TIMESTAMP,
        applied_at TIMESTAMP, cancelled_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS academic_promotion_items (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, batch_id INTEGER NOT NULL,
        person_id INTEGER NOT NULL, source_enrollment_id INTEGER NOT NULL,
        selected INTEGER NOT NULL DEFAULT 1, action TEXT NOT NULL, reason TEXT,
        target_division TEXT, target_roll_number TEXT, is_open INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(batch_id, person_id))""",
    """CREATE TABLE IF NOT EXISTS student_enrollment_audit (
        id SERIAL PRIMARY KEY, vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL,
        enrollment_id INTEGER, action TEXT NOT NULL, previous_data TEXT, new_data TEXT,
        actor_username TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
)


ADDITIVE_COLUMNS = (
    "ALTER TABLE academic_programs ADD COLUMN IF NOT EXISTS department_code TEXT",
    "ALTER TABLE faces ADD COLUMN IF NOT EXISTS department TEXT",
    "ALTER TABLE classes ADD COLUMN IF NOT EXISTS academic_session_id INTEGER",
    "ALTER TABLE classes ADD COLUMN IF NOT EXISTS program_id INTEGER",
    "ALTER TABLE classes ADD COLUMN IF NOT EXISTS year_of_study INTEGER",
    "ALTER TABLE classes ADD COLUMN IF NOT EXISTS semester INTEGER",
    "ALTER TABLE classes ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'ACTIVE'",
    "ALTER TABLE attendance ADD COLUMN IF NOT EXISTS enrollment_id INTEGER",
    "ALTER TABLE attendance ADD COLUMN IF NOT EXISTS academic_session_id INTEGER",
    "ALTER TABLE attendance ADD COLUMN IF NOT EXISTS program_id INTEGER",
    "ALTER TABLE attendance ADD COLUMN IF NOT EXISTS year_of_study INTEGER",
    "ALTER TABLE attendance ADD COLUMN IF NOT EXISTS semester INTEGER",
    "ALTER TABLE lectures ADD COLUMN IF NOT EXISTS class_id INTEGER",
    "ALTER TABLE lectures ADD COLUMN IF NOT EXISTS academic_session_id INTEGER",
    "ALTER TABLE lectures ADD COLUMN IF NOT EXISTS program_id INTEGER",
    "ALTER TABLE lectures ADD COLUMN IF NOT EXISTS academic_calendar_event_id INTEGER",
    "ALTER TABLE lectures ADD COLUMN IF NOT EXISTS timetable_entry_id INTEGER",
    "ALTER TABLE academic_subjects ADD COLUMN IF NOT EXISTS semester INTEGER",
)


INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_academic_sessions_vendor_status ON academic_sessions(vendor_id, status, start_date)",
    "CREATE INDEX IF NOT EXISTS idx_academic_programs_vendor_active ON academic_programs(vendor_id, is_active, code)",
    "CREATE INDEX IF NOT EXISTS idx_student_enrollment_resolution ON student_enrollments(vendor_id, person_id, effective_from, effective_to)",
    "CREATE INDEX IF NOT EXISTS idx_student_enrollment_roster ON student_enrollments(vendor_id, academic_session_id, program_id, year_of_study, division, status)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_student_enrollment_active_scope ON student_enrollments(vendor_id, person_id, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), LOWER(TRIM(division))) WHERE status = 'ACTIVE'",
    "CREATE INDEX IF NOT EXISTS idx_academic_admin_scope_lookup ON academic_admin_scopes(vendor_id, username, is_active, academic_session_id, year_of_study)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_admin_scope ON academic_admin_scopes(vendor_id, username, academic_session_id, COALESCE(program_id, 0), year_of_study)",
    "CREATE INDEX IF NOT EXISTS idx_faculty_assignment_class ON faculty_academic_assignments(vendor_id, class_id, subject_name)",
    "CREATE INDEX IF NOT EXISTS idx_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, academic_session_id, program_id, year_of_study, semester)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, faculty_username, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), subject_name)",
    "CREATE INDEX IF NOT EXISTS idx_branch_admin_scope_lookup ON academic_branch_admin_scopes(vendor_id, username, is_active, academic_session_id, program_id)",
    "CREATE INDEX IF NOT EXISTS idx_academic_timetable_class ON academic_timetable_entries(vendor_id, class_id, weekday, period_number)",
    "CREATE INDEX IF NOT EXISTS idx_academic_event_types_program ON academic_event_types(vendor_id, program_id, is_active)",
    "CREATE INDEX IF NOT EXISTS idx_practical_class ON academic_practicals(vendor_id, class_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_practical_groups ON academic_practical_groups(vendor_id, practical_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS idx_practical_members ON academic_practical_group_members(vendor_id, group_id, person_id)",
    "CREATE INDEX IF NOT EXISTS idx_academic_calendar_class_date ON academic_calendar_events(vendor_id, class_id, event_date, period_number)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_calendar_period ON academic_calendar_events(vendor_id, class_id, event_date, COALESCE(period_number, 0))",
    "CREATE INDEX IF NOT EXISTS idx_academic_institution_holiday ON academic_institution_holidays(vendor_id, academic_session_id, holiday_date)",
    "CREATE INDEX IF NOT EXISTS idx_academic_subject_scope ON academic_subjects(vendor_id, academic_session_id, program_id, year_of_study, is_active)",
    "CREATE INDEX IF NOT EXISTS idx_promotion_batches_vendor_status ON academic_promotion_batches(vendor_id, status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_promotion_items_batch ON academic_promotion_items(vendor_id, batch_id, selected)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_open_promotion_enrollment ON academic_promotion_items(vendor_id, source_enrollment_id) WHERE is_open = 1",
)


def upgrade() -> None:
    for statement in TABLES + ADDITIVE_COLUMNS + INDEXES:
        op.execute(statement)


def downgrade() -> None:
    # Academic records are institutional history.  An automatic destructive
    # downgrade is intentionally unsupported; restore from a reviewed backup.
    raise RuntimeError("Academic operations schema downgrade requires a reviewed data migration")
