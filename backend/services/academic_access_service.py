"""Tenant-scoped institution access and faculty assignment rules."""

from __future__ import annotations

import json
import threading
from datetime import date, time

from services.academic_lifecycle_service import AcademicLifecycleError, ensure_academic_tables
from services.tenant_identity_service import (
    find_tenant_account_key,
    supports_login_email,
    tenant_email_exists,
)


INSTITUTION_ADMIN_ROLES = {"super_admin", "vendor_admin", "admin", "owner"}
ACADEMIC_ACCESS_ROLES = INSTITUTION_ADMIN_ROLES | {"year_admin", "branch_admin"}
COLLEGE_ADMIN_ROLES = {"vendor_admin", "admin", "owner"}
# Academic administrators retain their primary role while also being eligible
# for ordinary faculty assignments. Super Admin is deliberately excluded: it
# is a platform role, not an institution teaching identity.
FACULTY_CAPABLE_ROLES = {
    "faculty", "branch_admin", "year_admin", *COLLEGE_ADMIN_ROLES,
}
ACADEMIC_EVENT_CATEGORIES = {"LECTURE", "EXAM", "HOLIDAY", "LEAVE", "OTHER"}
ACADEMIC_ATTENDANCE_MODES = {"REQUIRED", "OPTIONAL", "DISABLED"}
DEFAULT_ACADEMIC_DAY_START = "07:00"
DEFAULT_ACADEMIC_DAY_END = "19:00"
DEFAULT_TEACHING_WEEKDAYS = (1, 2, 3, 4, 5, 6, 7)
DEFAULT_ACADEMIC_EVENT_TYPES = (
    ("Special Lecture", "LECTURE", "REQUIRED", "#2563eb"),
    ("Preparatory Leave", "LEAVE", "DISABLED", "#d97706"),
    ("Holiday", "HOLIDAY", "DISABLED", "#dc2626"),
    ("In-semester Exam", "EXAM", "REQUIRED", "#7c3aed"),
    ("End-semester Exam", "EXAM", "REQUIRED", "#9333ea"),
    ("Practical Exam", "EXAM", "REQUIRED", "#0891b2"),
)
_pg_academic_access_ready = False
_pg_academic_access_lock = threading.RLock()


def _is_pg(conn):
    return bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()


def _dict(row, columns):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns, row))


def _pg_academic_access_schema_complete(cursor):
    required_tables = {
        "academic_admin_scopes", "faculty_academic_assignments",
        "academic_faculty_scope_assignments", "academic_branch_admin_scopes",
        "academic_timetable_entries", "academic_timetable_settings", "academic_event_types",
        "academic_calendar_events", "academic_institution_holidays",
        "academic_subjects", "academic_practicals", "academic_practical_groups",
        "academic_practical_group_members", "academic_promotion_batches",
        "academic_promotion_items",
    }
    cursor.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = current_schema()"
    )
    tables = {str(row[0]) for row in (cursor.fetchall() or [])}
    if not required_tables.issubset(tables):
        return False
    cursor.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name IN "
        "('lectures', 'academic_subjects', 'academic_timetable_entries')"
    )
    columns = {}
    for row in cursor.fetchall() or []:
        columns.setdefault(str(row[0]), set()).add(str(row[1]))
    # New feature-specific lecture columns are checked by their owning routes.
    # Do not make every academic selector unavailable during a rolling deploy.
    if not {"academic_calendar_event_id", "timetable_entry_id"}.issubset(columns.get("lectures", set())):
        return False
    if "semester" not in columns.get("academic_subjects", set()):
        return False
    if "practical_id" not in columns.get("academic_timetable_entries", set()):
        return False
    cursor.execute("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
    indexes = {str(row[0]) for row in (cursor.fetchall() or [])}
    return {
        "idx_academic_admin_scope_lookup", "uq_academic_admin_scope",
        "idx_faculty_assignment_class", "idx_faculty_scope_assignment",
        "uq_faculty_scope_assignment", "idx_branch_admin_scope_lookup",
        "idx_academic_timetable_class", "idx_academic_timetable_settings_class",
        "idx_academic_event_types_program",
        "idx_practical_class", "idx_practical_groups", "idx_practical_members",
        "idx_academic_calendar_class_date", "uq_academic_calendar_period",
        "idx_academic_institution_holiday", "idx_academic_subject_scope",
        "idx_promotion_batches_vendor_status", "idx_promotion_items_batch",
        "uq_open_promotion_enrollment",
    }.issubset(indexes)


def _ensure_academic_access_tables_unlocked(conn):
    cursor = conn.cursor()
    serial = "SERIAL PRIMARY KEY" if _is_pg(conn) else "INTEGER PRIMARY KEY AUTOINCREMENT"
    statements = [
        f"""CREATE TABLE IF NOT EXISTS academic_admin_scopes (
            id {serial}, vendor_id INTEGER NOT NULL, username TEXT NOT NULL,
            academic_session_id INTEGER NOT NULL, program_id INTEGER,
            year_of_study INTEGER NOT NULL, is_active INTEGER NOT NULL DEFAULT 1,
            created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, username, academic_session_id, program_id, year_of_study))""",
        f"""CREATE TABLE IF NOT EXISTS faculty_academic_assignments (
            id {serial}, vendor_id INTEGER NOT NULL, faculty_username TEXT NOT NULL,
            class_id INTEGER NOT NULL, subject_name TEXT NOT NULL, assigned_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, faculty_username, class_id, subject_name))""",
        f"""CREATE TABLE IF NOT EXISTS academic_faculty_scope_assignments (
            id {serial}, vendor_id INTEGER NOT NULL, faculty_username TEXT NOT NULL,
            academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
            year_of_study INTEGER NOT NULL, semester INTEGER, subject_name TEXT NOT NULL,
            assigned_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
        f"""CREATE TABLE IF NOT EXISTS academic_branch_admin_scopes (
            id {serial}, vendor_id INTEGER NOT NULL, username TEXT NOT NULL,
            academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, username, academic_session_id, program_id))""",
        f"""CREATE TABLE IF NOT EXISTS academic_timetable_entries (
            id {serial}, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
            faculty_username TEXT NOT NULL, subject_name TEXT NOT NULL,
            practical_id INTEGER,
            weekday INTEGER NOT NULL, period_number INTEGER NOT NULL,
            start_time TEXT, end_time TEXT, room TEXT, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, class_id, weekday, period_number))""",
        f"""CREATE TABLE IF NOT EXISTS academic_timetable_settings (
            id {serial}, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
            day_start_time TEXT NOT NULL DEFAULT '07:00',
            day_end_time TEXT NOT NULL DEFAULT '19:00',
            teaching_weekdays TEXT NOT NULL DEFAULT '[1,2,3,4,5,6,7]',
            created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, class_id))""",
        f"""CREATE TABLE IF NOT EXISTS academic_event_types (
            id {serial}, vendor_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
            name TEXT NOT NULL, category TEXT NOT NULL, attendance_mode TEXT NOT NULL,
            color TEXT, is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, program_id, name))""",
        f"""CREATE TABLE IF NOT EXISTS academic_calendar_events (
            id {serial}, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
            event_type_id INTEGER NOT NULL, event_date DATE NOT NULL,
            period_number INTEGER, start_time TEXT, end_time TEXT,
            subject_name TEXT, faculty_username TEXT, title TEXT NOT NULL,
            room TEXT, notes TEXT, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
        f"""CREATE TABLE IF NOT EXISTS academic_institution_holidays (
            id {serial}, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL,
            name TEXT NOT NULL, holiday_date DATE NOT NULL, notes TEXT, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, academic_session_id, holiday_date))""",
        f"""CREATE TABLE IF NOT EXISTS academic_subjects (
            id {serial}, vendor_id INTEGER NOT NULL, academic_session_id INTEGER NOT NULL,
            program_id INTEGER NOT NULL,
            year_of_study INTEGER NOT NULL, name TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, academic_session_id, program_id, year_of_study, name))""",
        f"""CREATE TABLE IF NOT EXISTS academic_practicals (
            id {serial}, vendor_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
            name TEXT NOT NULL, subject_name TEXT NOT NULL, session_type TEXT NOT NULL,
            faculty_username TEXT, room TEXT, status TEXT NOT NULL DEFAULT 'DRAFT',
            created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
        f"""CREATE TABLE IF NOT EXISTS academic_practical_groups (
            id {serial}, vendor_id INTEGER NOT NULL, practical_id INTEGER NOT NULL,
            name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, practical_id, name))""",
        f"""CREATE TABLE IF NOT EXISTS academic_practical_group_members (
            id {serial}, vendor_id INTEGER NOT NULL, practical_id INTEGER NOT NULL,
            group_id INTEGER NOT NULL, person_id INTEGER NOT NULL, assigned_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, practical_id, person_id))""",
        "CREATE INDEX IF NOT EXISTS idx_academic_admin_scope_lookup ON academic_admin_scopes(vendor_id, username, is_active, academic_session_id, year_of_study)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_admin_scope ON academic_admin_scopes(vendor_id, username, academic_session_id, COALESCE(program_id, 0), year_of_study)",
        "CREATE INDEX IF NOT EXISTS idx_faculty_assignment_class ON faculty_academic_assignments(vendor_id, class_id, subject_name)",
        "CREATE INDEX IF NOT EXISTS idx_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, academic_session_id, program_id, year_of_study, semester)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_faculty_scope_assignment ON academic_faculty_scope_assignments(vendor_id, faculty_username, academic_session_id, program_id, year_of_study, COALESCE(semester, 0), subject_name)",
        "CREATE INDEX IF NOT EXISTS idx_branch_admin_scope_lookup ON academic_branch_admin_scopes(vendor_id, username, is_active, academic_session_id, program_id)",
        "CREATE INDEX IF NOT EXISTS idx_academic_timetable_class ON academic_timetable_entries(vendor_id, class_id, weekday, period_number)",
        "CREATE INDEX IF NOT EXISTS idx_academic_timetable_settings_class ON academic_timetable_settings(vendor_id, class_id)",
        "CREATE INDEX IF NOT EXISTS idx_academic_event_types_program ON academic_event_types(vendor_id, program_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_practical_class ON academic_practicals(vendor_id, class_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_practical_groups ON academic_practical_groups(vendor_id, practical_id, sort_order)",
        "CREATE INDEX IF NOT EXISTS idx_practical_members ON academic_practical_group_members(vendor_id, group_id, person_id)",
        "CREATE INDEX IF NOT EXISTS idx_academic_calendar_class_date ON academic_calendar_events(vendor_id, class_id, event_date, period_number)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_calendar_period ON academic_calendar_events(vendor_id, class_id, event_date, COALESCE(period_number, 0))",
        "CREATE INDEX IF NOT EXISTS idx_academic_institution_holiday ON academic_institution_holidays(vendor_id, academic_session_id, holiday_date)",
        "CREATE INDEX IF NOT EXISTS idx_academic_subject_scope ON academic_subjects(vendor_id, academic_session_id, program_id, year_of_study, is_active)",
    ]
    for statement in statements:
        cursor.execute(statement)
    if _is_pg(conn):
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name IN "
            "('lectures', 'academic_subjects', 'academic_timetable_entries')"
        )
        columns = {}
        for row in cursor.fetchall() or []:
            columns.setdefault(str(row[0]), set()).add(str(row[1]))
        if "academic_calendar_event_id" not in columns.get("lectures", set()):
            cursor.execute("ALTER TABLE lectures ADD COLUMN academic_calendar_event_id INTEGER")
        if "timetable_entry_id" not in columns.get("lectures", set()):
            cursor.execute("ALTER TABLE lectures ADD COLUMN timetable_entry_id INTEGER")
        if "practical_id" not in columns.get("lectures", set()):
            cursor.execute("ALTER TABLE lectures ADD COLUMN practical_id INTEGER")
        if "semester" not in columns.get("academic_subjects", set()):
            cursor.execute("ALTER TABLE academic_subjects ADD COLUMN semester INTEGER")
        if "practical_id" not in columns.get("academic_timetable_entries", set()):
            cursor.execute("ALTER TABLE academic_timetable_entries ADD COLUMN practical_id INTEGER")
    else:
        try:
            cursor.execute("ALTER TABLE system_users ADD COLUMN contact_phone TEXT")
        except Exception:
            pass
        for column in ("academic_calendar_event_id INTEGER", "timetable_entry_id INTEGER", "practical_id INTEGER"):
            try:
                cursor.execute(f"ALTER TABLE lectures ADD COLUMN {column}")
            except Exception:
                pass
        try:
            cursor.execute("ALTER TABLE academic_subjects ADD COLUMN semester INTEGER")
        except Exception:
            pass
        try:
            cursor.execute("ALTER TABLE academic_timetable_entries ADD COLUMN practical_id INTEGER")
        except Exception:
            pass
    try:
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_lectures_practical "
            "ON lectures(vendor_id, practical_id, lecture_date)"
        )
    except Exception:
        if _is_pg(conn):
            raise
    conn.commit()


def ensure_academic_access_tables(conn):
    """Ensure academic access schema without request-time PostgreSQL DDL races."""
    global _pg_academic_access_ready
    ensure_academic_tables(conn)
    if not _is_pg(conn):
        _ensure_academic_access_tables_unlocked(conn)
        return
    if _pg_academic_access_ready:
        return
    with _pg_academic_access_lock:
        if _pg_academic_access_ready:
            return
        cursor = conn.cursor()
        if not _pg_academic_access_schema_complete(cursor):
            conn.rollback()
            raise AcademicLifecycleError(
                "Academic access migration is incomplete; run the deployment schema bootstrap",
                "SCHEMA_MIGRATION_REQUIRED",
                503,
            )
        conn.commit()
        _pg_academic_access_ready = True


def copy_academic_session_configuration(conn, vendor_id, source_session_id, target_session_id, actor, ensure=True):
    """Carry reusable academic configuration into a new planned session.

    Historical/operational data such as students, lectures, attendance, holidays,
    calendar dates and promotion queues is intentionally excluded.
    """
    if ensure:
        ensure_academic_access_tables(conn)
    try:
        source_session_id = int(source_session_id)
        target_session_id = int(target_session_id)
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Select a valid previous academic session") from exc
    if source_session_id == target_session_id:
        raise AcademicLifecycleError("The new session cannot copy configuration from itself")

    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, code, status FROM academic_sessions WHERE vendor_id = ? AND id IN (?, ?)",
        (vendor_id, source_session_id, target_session_id),
    )
    sessions = {}
    for row in cursor.fetchall() or []:
        item = _dict(row, ["id", "code", "status"])
        sessions[int(item["id"])] = item
    source = sessions.get(source_session_id)
    target = sessions.get(target_session_id)
    if not source:
        raise AcademicLifecycleError("Previous academic session was not found", "SESSION_NOT_FOUND", 404)
    if not target:
        raise AcademicLifecycleError("New academic session was not found", "SESSION_NOT_FOUND", 404)
    if str(target["status"]).upper() != "PLANNED":
        raise AcademicLifecycleError("Configuration can only be copied into a planned session", "SESSION_NOT_PLANNED", 409)

    cursor.execute(
        """SELECT id, class_year, division, branch, label, mapped_subjects,
                  program_id, year_of_study, semester
           FROM classes WHERE vendor_id = ? AND academic_session_id = ?
           ORDER BY id""",
        (vendor_id, source_session_id),
    )
    class_columns = ["id", "class_year", "division", "branch", "label", "mapped_subjects", "program_id", "year_of_study", "semester"]
    class_mapping = {}
    for row in cursor.fetchall() or []:
        item = _dict(row, class_columns)
        label = str(item.get("label") or "")
        if source.get("code") and target.get("code"):
            label = label.replace(str(source["code"]), str(target["code"]))
        cursor.execute(
            """INSERT INTO classes
               (vendor_id, class_year, division, branch, label, mapped_subjects,
                academic_session_id, program_id, year_of_study, semester, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ARCHIVED')""",
            (
                vendor_id, item.get("class_year"), item.get("division"), item.get("branch"),
                label, item.get("mapped_subjects") or "[]", target_session_id,
                item.get("program_id"), item.get("year_of_study"), item.get("semester"),
            ),
        )
        class_mapping[int(item["id"])] = int(cursor.lastrowid)

    cursor.execute(
        """SELECT program_id, year_of_study, semester, name, is_active
           FROM academic_subjects
           WHERE vendor_id = ? AND academic_session_id = ? ORDER BY id""",
        (vendor_id, source_session_id),
    )
    subjects = cursor.fetchall() or []
    for row in subjects:
        cursor.execute(
            """INSERT INTO academic_subjects
               (vendor_id, academic_session_id, program_id, year_of_study, semester,
                name, is_active, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, target_session_id, row[0], row[1], row[2], row[3], row[4], actor),
        )

    cursor.execute(
        """SELECT username, program_id, year_of_study, is_active
           FROM academic_admin_scopes WHERE vendor_id = ? AND academic_session_id = ?""",
        (vendor_id, source_session_id),
    )
    year_scopes = cursor.fetchall() or []
    for row in year_scopes:
        cursor.execute(
            """INSERT INTO academic_admin_scopes
               (vendor_id, username, academic_session_id, program_id, year_of_study, is_active, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, row[0], target_session_id, row[1], row[2], row[3], actor),
        )

    cursor.execute(
        """SELECT username, program_id, is_active FROM academic_branch_admin_scopes
           WHERE vendor_id = ? AND academic_session_id = ?""",
        (vendor_id, source_session_id),
    )
    branch_scopes = cursor.fetchall() or []
    for row in branch_scopes:
        cursor.execute(
            """INSERT INTO academic_branch_admin_scopes
               (vendor_id, username, academic_session_id, program_id, is_active, created_by)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (vendor_id, row[0], target_session_id, row[1], row[2], actor),
        )

    cursor.execute(
        """SELECT faculty_username, program_id, year_of_study, semester, subject_name
           FROM academic_faculty_scope_assignments
           WHERE vendor_id = ? AND academic_session_id = ?""",
        (vendor_id, source_session_id),
    )
    faculty_scopes = cursor.fetchall() or []
    for row in faculty_scopes:
        cursor.execute(
            """INSERT INTO academic_faculty_scope_assignments
               (vendor_id, faculty_username, academic_session_id, program_id,
                year_of_study, semester, subject_name, assigned_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, row[0], target_session_id, row[1], row[2], row[3], row[4], actor),
        )

    copied_class_assignments = 0
    copied_timetable = 0
    copied_timetable_settings = 0
    copied_practicals = 0
    copied_practical_groups = 0
    for source_class_id, target_class_id in class_mapping.items():
        cursor.execute(
            """SELECT day_start_time, day_end_time, teaching_weekdays
               FROM academic_timetable_settings
               WHERE vendor_id = ? AND class_id = ?""",
            (vendor_id, source_class_id),
        )
        timetable_setting = cursor.fetchone()
        if timetable_setting:
            cursor.execute(
                """INSERT INTO academic_timetable_settings
                   (vendor_id, class_id, day_start_time, day_end_time,
                    teaching_weekdays, created_by)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (vendor_id, target_class_id, timetable_setting[0], timetable_setting[1],
                 timetable_setting[2], actor),
            )
            copied_timetable_settings += 1
        cursor.execute(
            """SELECT faculty_username, subject_name FROM faculty_academic_assignments
               WHERE vendor_id = ? AND class_id = ?""",
            (vendor_id, source_class_id),
        )
        for row in cursor.fetchall() or []:
            cursor.execute(
                """INSERT INTO faculty_academic_assignments
                   (vendor_id, faculty_username, class_id, subject_name, assigned_by)
                   VALUES (?, ?, ?, ?, ?)""",
                (vendor_id, row[0], target_class_id, row[1], actor),
            )
            copied_class_assignments += 1
        cursor.execute(
            """SELECT faculty_username, subject_name, weekday, period_number,
                      start_time, end_time, room
               FROM academic_timetable_entries WHERE vendor_id = ? AND class_id = ?""",
            (vendor_id, source_class_id),
        )
        for row in cursor.fetchall() or []:
            cursor.execute(
                """INSERT INTO academic_timetable_entries
                   (vendor_id, class_id, faculty_username, subject_name, weekday,
                    period_number, start_time, end_time, room, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (vendor_id, target_class_id, row[0], row[1], row[2], row[3], row[4], row[5], row[6], actor),
            )
            copied_timetable += 1

        # Carry the reusable practical structure forward, but intentionally do
        # not copy student membership. New-session enrollment must be reviewed.
        cursor.execute(
            """SELECT id, name, subject_name, session_type, faculty_username, room
               FROM academic_practicals WHERE vendor_id = ? AND class_id = ?""",
            (vendor_id, source_class_id),
        )
        for practical_row in cursor.fetchall() or []:
            source_practical_id = int(practical_row[0])
            cursor.execute(
                """INSERT INTO academic_practicals
                   (vendor_id, class_id, name, subject_name, session_type,
                    faculty_username, room, status, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'DRAFT', ?)""",
                (vendor_id, target_class_id, practical_row[1], practical_row[2],
                 practical_row[3], practical_row[4], practical_row[5], actor),
            )
            target_practical_id = int(cursor.lastrowid)
            copied_practicals += 1
            cursor.execute(
                """SELECT name, sort_order FROM academic_practical_groups
                   WHERE vendor_id = ? AND practical_id = ? ORDER BY sort_order, id""",
                (vendor_id, source_practical_id),
            )
            for group_row in cursor.fetchall() or []:
                cursor.execute(
                    """INSERT INTO academic_practical_groups
                       (vendor_id, practical_id, name, sort_order) VALUES (?, ?, ?, ?)""",
                    (vendor_id, target_practical_id, group_row[0], group_row[1]),
                )
                copied_practical_groups += 1

    return {
        "classes": len(class_mapping), "subjects": len(subjects),
        "year_admin_scopes": len(year_scopes), "branch_admin_scopes": len(branch_scopes),
        "faculty_scope_assignments": len(faculty_scopes),
        "faculty_class_assignments": copied_class_assignments, "timetable_entries": copied_timetable,
        "timetable_settings": copied_timetable_settings,
        "practicals": copied_practicals, "practical_groups": copied_practical_groups,
    }


def delete_planned_academic_session(conn, vendor_id, session_id):
    """Delete a never-activated session and its reusable configuration only."""
    ensure_academic_access_tables(conn)
    try:
        session_id = int(session_id)
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Invalid academic session") from exc
    cursor = conn.cursor()
    cursor.execute(
        "SELECT status FROM academic_sessions WHERE id = ? AND vendor_id = ?",
        (session_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Academic session not found", "SESSION_NOT_FOUND", 404)
    if str(row[0]).upper() != "PLANNED":
        raise AcademicLifecycleError(
            "Only planned sessions that have never been activated can be deleted",
            "SESSION_HISTORY_LOCKED", 409,
        )

    operational_checks = [
        (
            """SELECT COUNT(*) FROM student_enrollments
               WHERE vendor_id = ? AND academic_session_id = ?""",
            "students",
            (vendor_id, session_id),
        ),
        (
            """SELECT COUNT(*) FROM lectures l
               WHERE l.vendor_id = ? AND (
                 l.academic_session_id = ? OR EXISTS (
                   SELECT 1 FROM classes c WHERE c.id = l.class_id
                     AND c.vendor_id = l.vendor_id AND c.academic_session_id = ?
                 )
               )""",
            "lectures",
            (vendor_id, session_id, session_id),
        ),
        (
            """SELECT COUNT(*) FROM attendance a
               WHERE a.vendor_id = ? AND a.academic_session_id = ?""",
            "attendance records",
            (vendor_id, session_id),
        ),
    ]
    if getattr(conn, "_is_pg", False):
        cursor.execute("SELECT to_regclass('academic_exam_sessions')")
        exam_table_exists = bool((cursor.fetchone() or [None])[0])
    else:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'academic_exam_sessions'"
        )
        exam_table_exists = bool(cursor.fetchone())
    if exam_table_exists:
        operational_checks.append((
            """SELECT COUNT(*) FROM academic_exam_sessions
               WHERE vendor_id = ? AND academic_session_id = ?""",
            "examination rooms",
            (vendor_id, session_id),
        ))
    for query, label, params in operational_checks:
        cursor.execute(query, params)
        if int(cursor.fetchone()[0] or 0):
            raise AcademicLifecycleError(
                f"This planned session contains {label} and cannot be deleted",
                "SESSION_IN_USE", 409,
            )

    cursor.execute("SELECT id FROM classes WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    class_ids = [int(row[0]) for row in cursor.fetchall() or []]
    for class_id in class_ids:
        cursor.execute("SELECT id FROM academic_practicals WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
        practical_ids = [int(row[0]) for row in cursor.fetchall() or []]
        for practical_id in practical_ids:
            cursor.execute("DELETE FROM academic_practical_group_members WHERE vendor_id = ? AND practical_id = ?", (vendor_id, practical_id))
            cursor.execute("DELETE FROM academic_practical_groups WHERE vendor_id = ? AND practical_id = ?", (vendor_id, practical_id))
        cursor.execute("DELETE FROM academic_practicals WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
        cursor.execute("DELETE FROM academic_calendar_events WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
        cursor.execute("DELETE FROM academic_timetable_entries WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
        cursor.execute("DELETE FROM academic_timetable_settings WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
        cursor.execute("DELETE FROM faculty_academic_assignments WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
    cursor.execute("DELETE FROM classes WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    cursor.execute("DELETE FROM academic_faculty_scope_assignments WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    cursor.execute("DELETE FROM academic_subjects WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    cursor.execute("DELETE FROM academic_branch_admin_scopes WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    cursor.execute("DELETE FROM academic_admin_scopes WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    cursor.execute("DELETE FROM academic_institution_holidays WHERE vendor_id = ? AND academic_session_id = ?", (vendor_id, session_id))
    cursor.execute("DELETE FROM academic_sessions WHERE id = ? AND vendor_id = ?", (session_id, vendor_id))
    return {"classes": len(class_ids)}


def _ensure_faculty_scope_classes(conn, vendor_id, username=None):
    """Create a usable no-division cohort when a faculty scope has none.

    Faculty may be assigned at Session -> Branch -> Year with semester and
    division intentionally omitted.  Bulk attendance still needs a concrete,
    tenant-owned class id, so older and newly-created scope assignments are
    given a default cohort only when no matching class already exists.
    """
    cursor = conn.cursor()
    username_clause = ""
    params = [vendor_id]
    if username:
        username_clause = " AND LOWER(a.faculty_username) = LOWER(?)"
        params.append(str(username).strip())
    cursor.execute(
        """SELECT DISTINCT a.academic_session_id, a.program_id,
                          a.year_of_study, a.semester,
                          s.code AS session_code, p.code AS program_code,
                          p.name AS program_name
           FROM academic_faculty_scope_assignments a
           JOIN academic_sessions s ON s.id = a.academic_session_id
             AND s.vendor_id = a.vendor_id
           JOIN academic_programs p ON p.id = a.program_id
             AND p.vendor_id = a.vendor_id
           WHERE a.vendor_id = ?""" + username_clause,
        tuple(params),
    )
    rows = cursor.fetchall() or []
    columns = [
        "academic_session_id", "program_id", "year_of_study", "semester",
        "session_code", "program_code", "program_name",
    ]
    created = 0
    for row in rows:
        scope = _dict(row, columns)
        cursor.execute(
            """SELECT 1 FROM classes
               WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ?
                 AND year_of_study = ? AND (? IS NULL OR semester = ?)
               LIMIT 1""",
            (
                vendor_id, scope["academic_session_id"], scope["program_id"],
                scope["year_of_study"], scope["semester"], scope["semester"],
            ),
        )
        if cursor.fetchone():
            continue
        label = (
            f"{scope['session_code']} · {scope['program_code']} · "
            f"Year {scope['year_of_study']}"
        )
        if scope.get("semester") is not None:
            label += f" · Semester {scope['semester']}"
        cursor.execute(
            """INSERT INTO classes
               (vendor_id, class_year, division, branch, label, mapped_subjects,
                academic_session_id, program_id, year_of_study, semester, status)
               VALUES (?, ?, '', ?, ?, '[]', ?, ?, ?, ?, 'ACTIVE')""",
            (
                vendor_id, str(scope["year_of_study"]), scope["program_code"], label,
                scope["academic_session_id"], scope["program_id"],
                scope["year_of_study"], scope["semester"],
            ),
        )
        created += 1
    return created


def _resolve_faculty_identities(cursor, vendor_id, username):
    """Return canonical username plus lowercased (username, login_email) variants for one tenant account."""
    raw = str(username or "").strip().lower()
    variants = {raw} if raw else set()
    canonical = raw
    if not raw or vendor_id is None:
        return canonical, variants
    try:
        cursor.execute(
            """SELECT username, login_email FROM system_users
               WHERE vendor_id = ?
                 AND (LOWER(username) = LOWER(?) OR LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?))
               LIMIT 1""",
            (vendor_id, raw, raw),
        )
        row = cursor.fetchone()
    except Exception:
        row = None
    if row:
        u = str(row["username"] if hasattr(row, "keys") else row[0] or "").strip().lower()
        le = str(row["login_email"] if hasattr(row, "keys") else row[1] or "").strip().lower()
        if u:
            canonical = u
            variants.add(u)
        if le:
            variants.add(le)
    return canonical, variants


def list_faculty_assigned_classes(conn, vendor_id, username, include_archived=False):
    """Return a faculty login's classes and subjects from normalized assignments.

    Scope assignments are resolved dynamically so a division created after the
    branch/year/semester assignment is still available without another manual
    mapping step. Legacy class assignments remain supported during migration.
    """
    ensure_academic_access_tables(conn)
    canonical_username, identity_variants = _resolve_faculty_identities(conn.cursor(), vendor_id, username)
    if _ensure_faculty_scope_classes(conn, vendor_id, canonical_username):
        # Compatibility backfill for scope assignments created before default
        # no-division cohorts were introduced.
        conn.commit()
    cursor = conn.cursor()
    ident_list = sorted(identity_variants) or [str(username or "").strip().lower()]
    ident_placeholders = ", ".join("?" for _ in ident_list)
    active_clause = "" if include_archived else " AND (c.academic_session_id IS NULL OR c.status = 'ACTIVE')"
    cursor.execute(
        f"""WITH assigned_subjects AS (
               SELECT a.vendor_id, a.class_id, a.faculty_username, a.subject_name
               FROM faculty_academic_assignments a
               WHERE a.vendor_id = ? AND LOWER(a.faculty_username) IN ({ident_placeholders})
               UNION
               SELECT a.vendor_id, c2.id, a.faculty_username, a.subject_name
               FROM academic_faculty_scope_assignments a
               JOIN classes c2 ON c2.vendor_id = a.vendor_id
                 AND c2.academic_session_id = a.academic_session_id
                 AND c2.program_id = a.program_id
                 AND c2.year_of_study = a.year_of_study
                 AND (a.semester IS NULL OR c2.semester = a.semester)
               WHERE a.vendor_id = ? AND LOWER(a.faculty_username) IN ({ident_placeholders})
               UNION
               SELECT ap.vendor_id, ap.class_id, ap.faculty_username, ap.subject_name
               FROM academic_practicals ap
               WHERE ap.vendor_id = ? AND LOWER(ap.faculty_username) IN ({ident_placeholders})
                 AND ap.status = 'ACTIVE'
           )
           SELECT c.id, c.class_year, c.division, c.branch, c.label,
                  c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                  c.status, ses.code AS session_code, p.code AS program_code,
                  p.name AS program_name, a.subject_name, a.faculty_username
           FROM assigned_subjects a
           JOIN classes c ON c.id = a.class_id AND c.vendor_id = a.vendor_id
           LEFT JOIN academic_sessions ses ON ses.id = c.academic_session_id AND ses.vendor_id = c.vendor_id
           LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
           WHERE c.vendor_id = ?""" + active_clause +
        " ORDER BY c.year_of_study, c.semester, c.division, a.subject_name",
        (vendor_id, *ident_list, vendor_id, *ident_list, vendor_id, *ident_list, vendor_id),
    )
    columns = [
        "id", "class_year", "division", "branch", "label", "academic_session_id",
        "program_id", "year_of_study", "semester", "status", "session_code",
        "program_code", "program_name", "subject_name", "faculty_username",
    ]
    grouped = {}
    for row in cursor.fetchall() or []:
        item = _dict(row, columns)
        class_id = int(item["id"])
        current = grouped.get(class_id)
        if current is None:
            current = {key: item.get(key) for key in columns[:13]}
            current["mapped_subjects"] = []
            grouped[class_id] = current
        mapping = {"subject": item["subject_name"], "faculty": item["faculty_username"]}
        if mapping not in current["mapped_subjects"]:
            current["mapped_subjects"].append(mapping)

    # Preserve classes configured before normalized assignment tables existed.
    cursor.execute(
        """SELECT c.id, c.class_year, c.division, c.branch, c.label,
                  c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                  c.status, ses.code AS session_code, p.code AS program_code,
                  p.name AS program_name, c.mapped_subjects AS legacy_mapped_subjects
           FROM classes c
           LEFT JOIN academic_sessions ses ON ses.id = c.academic_session_id AND ses.vendor_id = c.vendor_id
           LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
           WHERE c.vendor_id = ?""" + active_clause,
        (vendor_id,),
    )
    legacy_columns = columns[:13] + ["legacy_mapped_subjects"]
    for row in cursor.fetchall() or []:
        item = _dict(row, legacy_columns)
        try:
            legacy_mappings = json.loads(item.get("legacy_mapped_subjects") or "[]")
        except (TypeError, ValueError):
            legacy_mappings = []
        matches = [
            {"subject": str(mapping.get("subject") or "").strip(), "faculty": str(mapping.get("faculty") or "").strip()}
            for mapping in legacy_mappings if isinstance(mapping, dict)
            and str(mapping.get("faculty") or "").strip().lower() in identity_variants
            and str(mapping.get("subject") or "").strip()
        ]
        if not matches:
            continue
        class_id = int(item["id"])
        current = grouped.get(class_id)
        if current is None:
            current = {key: item.get(key) for key in columns[:13]}
            current["mapped_subjects"] = []
            grouped[class_id] = current
        for mapping in matches:
            if mapping not in current["mapped_subjects"]:
                current["mapped_subjects"].append(mapping)
    return list(grouped.values())


def faculty_can_use_class_subject(cursor, vendor_id, username, class_year, division, branch, subject):
    """Authorize attendance access using class-level or academic-scope assignment."""
    _, identity_variants = _resolve_faculty_identities(cursor, vendor_id, username)
    ident_list = sorted(identity_variants) or [str(username or "").strip().lower()]
    ident_placeholders = ", ".join("?" for _ in ident_list)
    cursor.execute(
        f"""SELECT cl.mapped_subjects FROM classes cl
           WHERE cl.vendor_id = ?
             AND LOWER(TRIM(COALESCE(cl.class_year, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(COALESCE(cl.division, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(COALESCE(cl.branch, ''))) = LOWER(TRIM(?))
             AND (
               EXISTS (
                 SELECT 1 FROM faculty_academic_assignments a
                 WHERE a.vendor_id = cl.vendor_id AND a.class_id = cl.id
                   AND LOWER(a.faculty_username) IN ({ident_placeholders})
                   AND LOWER(TRIM(a.subject_name)) = LOWER(TRIM(?))
               ) OR EXISTS (
                 SELECT 1 FROM academic_faculty_scope_assignments a
                 WHERE a.vendor_id = cl.vendor_id
                   AND a.academic_session_id = cl.academic_session_id
                   AND a.program_id = cl.program_id
                   AND a.year_of_study = cl.year_of_study
                   AND (a.semester IS NULL OR a.semester = cl.semester)
                   AND LOWER(a.faculty_username) IN ({ident_placeholders})
                   AND LOWER(TRIM(a.subject_name)) = LOWER(TRIM(?))
               ) OR EXISTS (
                 SELECT 1 FROM academic_practicals p
                 WHERE p.vendor_id = cl.vendor_id AND p.class_id = cl.id
                   AND p.status = 'ACTIVE'
                   AND LOWER(p.faculty_username) IN ({ident_placeholders})
                   AND LOWER(TRIM(p.subject_name)) = LOWER(TRIM(?))
               )
             ) LIMIT 1""",
        (vendor_id, class_year or "", division or "", branch or "",
         *ident_list, subject or "", *ident_list, subject or "", *ident_list, subject or ""),
    )
    if cursor.fetchone():
        return True
    cursor.execute(
        """SELECT cl.mapped_subjects FROM classes cl
           WHERE cl.vendor_id = ?
             AND LOWER(TRIM(COALESCE(cl.class_year, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(COALESCE(cl.division, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(COALESCE(cl.branch, ''))) = LOWER(TRIM(?))""",
        (vendor_id, class_year or "", division or "", branch or ""),
    )
    wanted_subject = str(subject or "").strip().lower()
    for row in cursor.fetchall() or []:
        raw_ms = row["mapped_subjects"] if hasattr(row, "keys") else row[0]
        try:
            mappings = json.loads(raw_ms or "[]")
        except (TypeError, ValueError):
            mappings = []
        for mapping in mappings:
            if not isinstance(mapping, dict):
                continue
            if (
                str(mapping.get("faculty") or "").strip().lower() in identity_variants
                and str(mapping.get("subject") or "").strip().lower() == wanted_subject
            ):
                return True
    return False


def faculty_can_access_class(conn, vendor_id, username, class_id=None, class_year="", division="", branch=""):
    """Return the assigned class record for a faculty login, if any."""
    wanted_id = str(class_id or "").strip()
    wanted_scope = tuple(str(value or "").strip().casefold() for value in (class_year, division, branch))
    for item in list_faculty_assigned_classes(conn, vendor_id, username):
        if wanted_id and str(item.get("id") or "") == wanted_id:
            return item
        actual_scope = tuple(
            str(item.get(key) or "").strip().casefold()
            for key in ("class_year", "division", "branch")
        )
        if any(wanted_scope) and all(
            not expected or expected == actual
            for expected, actual in zip(wanted_scope, actual_scope)
        ):
            return item
    return None


def faculty_can_access_student(conn, vendor_id, username, person_id):
    """Authorize a student against the faculty's normalized/legacy class scopes."""
    try:
        person_id = int(person_id)
    except (TypeError, ValueError):
        return False
    assigned = list_faculty_assigned_classes(conn, vendor_id, username)
    if not assigned:
        return False
    cursor = conn.cursor()
    cursor.execute(
        """SELECT f.custom_data,
                  (SELECT su.role FROM system_users su
                   WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                   ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                   LIMIT 1) AS system_role
           FROM faces f WHERE f.id = ? AND f.vendor_id = ?""",
        (person_id, vendor_id),
    )
    face = cursor.fetchone()
    if not face:
        return False
    from services.person_scope_service import class_scope_matches, person_type_for
    if person_type_for(face[0], face[1], "college") != "student":
        return False

    cursor.execute(
        """SELECT class_id, academic_session_id, program_id, year_of_study,
                  semester, division
           FROM student_enrollments
           WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE'
           ORDER BY effective_from DESC, id DESC""",
        (vendor_id, person_id),
    )
    for enrollment in cursor.fetchall() or []:
        for scope in assigned:
            if enrollment[0] is not None and int(enrollment[0]) == int(scope["id"]):
                return True
            if (
                scope.get("academic_session_id") is not None
                and int(enrollment[1] or 0) == int(scope["academic_session_id"])
                and int(enrollment[2] or 0) == int(scope.get("program_id") or 0)
                and int(enrollment[3] or 0) == int(scope.get("year_of_study") or 0)
                and (scope.get("semester") is None or int(enrollment[4] or 0) == int(scope["semester"]))
                and (not str(scope.get("division") or "").strip()
                     or str(enrollment[5] or "").strip().casefold() == str(scope["division"]).strip().casefold())
            ):
                return True

    return any(
        class_scope_matches(
            face[0], class_id=scope.get("id"),
            class_year=scope.get("class_year"), division=scope.get("division"),
            branch=scope.get("branch"),
        )
        for scope in assigned
    )


def _normalize_event_type_payload(payload):
    name = " ".join(str(payload.get("name") or "").strip().split())
    category = str(payload.get("category") or "OTHER").strip().upper()
    attendance_mode = str(payload.get("attendance_mode") or "DISABLED").strip().upper()
    color = str(payload.get("color") or "#64748b").strip()[:20]
    if not name or len(name) > 100:
        raise AcademicLifecycleError("Event type name is required and must be 100 characters or fewer")
    if category not in ACADEMIC_EVENT_CATEGORIES:
        raise AcademicLifecycleError("Invalid academic event category")
    if attendance_mode not in ACADEMIC_ATTENDANCE_MODES:
        raise AcademicLifecycleError("Invalid attendance mode")
    if len(color) != 7 or not color.startswith("#") or any(char not in "0123456789abcdefABCDEF" for char in color[1:]):
        raise AcademicLifecycleError("Event type color must be a six-digit hex color")
    if category in {"HOLIDAY", "LEAVE"}:
        attendance_mode = "DISABLED"
    return name, category, attendance_mode, color


def _program_in_branch_scope(conn, vendor_id, username, program_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM academic_branch_admin_scopes
           WHERE vendor_id = ? AND LOWER(username) = LOWER(?) AND program_id = ?
             AND is_active = 1 LIMIT 1""",
        (vendor_id, username, program_id),
    )
    return bool(cursor.fetchone())


def _session_program_in_branch_scope(conn, vendor_id, username, session_id, program_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM academic_branch_admin_scopes
           WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
             AND academic_session_id = ? AND program_id = ? AND is_active = 1 LIMIT 1""",
        (vendor_id, username, session_id, program_id),
    )
    return bool(cursor.fetchone())


def _class_in_actor_scope(conn, vendor_id, username, role, class_id):
    if role in INSTITUTION_ADMIN_ROLES:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM classes WHERE id = ? AND vendor_id = ?", (class_id, vendor_id))
        return bool(cursor.fetchone())
    if role == "year_admin":
        return class_in_year_admin_scope(conn, vendor_id, username, class_id)
    if role == "branch_admin":
        return class_in_branch_admin_scope(conn, vendor_id, username, class_id)
    return False


def class_in_academic_actor_scope(conn, vendor_id, username, role, class_id):
    """Public, tenant-safe class scope check for academic administrator routes."""
    return _class_in_actor_scope(conn, vendor_id, username, role, class_id)


def _session_program_year_in_actor_scope(
    conn, vendor_id, username, role, session_id, program_id, year_of_study,
):
    """Check an exact Session/Branch/Year boundary for an academic actor."""
    if role in INSTITUTION_ADMIN_ROLES:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT 1 FROM academic_sessions s
               JOIN academic_programs p ON p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND s.id = ? AND p.id = ?
                 AND ? BETWEEN 1 AND p.duration_years AND p.is_active = 1 LIMIT 1""",
            (vendor_id, session_id, program_id, year_of_study),
        )
        return bool(cursor.fetchone())
    if role == "year_admin":
        cursor = conn.cursor()
        cursor.execute(
            """SELECT 1 FROM academic_admin_scopes
               WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
                 AND academic_session_id = ? AND program_id = ?
                 AND year_of_study = ? AND is_active = 1 LIMIT 1""",
            (vendor_id, username, session_id, program_id, year_of_study),
        )
        return bool(cursor.fetchone())
    if role == "branch_admin":
        return _session_program_in_branch_scope(
            conn, vendor_id, username, session_id, program_id,
        )
    return False


def _program_in_actor_scope(conn, vendor_id, username, role, program_id):
    if role in INSTITUTION_ADMIN_ROLES:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM academic_programs WHERE vendor_id = ? AND id = ? AND is_active = 1",
            (vendor_id, program_id),
        )
        return bool(cursor.fetchone())
    if role == "year_admin":
        cursor = conn.cursor()
        cursor.execute(
            """SELECT 1 FROM academic_admin_scopes
               WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
                 AND program_id = ? AND is_active = 1 LIMIT 1""",
            (vendor_id, username, program_id),
        )
        return bool(cursor.fetchone())
    if role == "branch_admin":
        return _program_in_branch_scope(conn, vendor_id, username, program_id)
    return False


def ensure_default_academic_event_types(conn, vendor_id, program_ids, actor):
    cursor = conn.cursor()
    for program_id in sorted({int(value) for value in program_ids if value not in (None, "")}):
        for name, category, attendance_mode, color in DEFAULT_ACADEMIC_EVENT_TYPES:
            cursor.execute(
                """INSERT INTO academic_event_types
                   (vendor_id, program_id, name, category, attendance_mode, color, created_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(vendor_id, program_id, name) DO NOTHING""",
                (vendor_id, program_id, name, category, attendance_mode, color, actor),
            )


def save_academic_event_type(conn, vendor_id, actor, actor_role, payload):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Academic event type payload must be an object")
    try:
        program_id = int(payload.get("program_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("A branch/program is required") from exc
    if not _program_in_actor_scope(conn, vendor_id, actor, actor_role, program_id):
        raise AcademicLifecycleError("This event type is outside your assigned academic scope", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM academic_programs WHERE id = ? AND vendor_id = ? AND is_active = 1", (program_id, vendor_id))
    if not cursor.fetchone():
        raise AcademicLifecycleError("Branch/program not found", "PROGRAM_NOT_FOUND", 404)
    name, category, attendance_mode, color = _normalize_event_type_payload(payload)
    entry_id = payload.get("id")
    if entry_id not in (None, ""):
        try:
            entry_id = int(entry_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Invalid event type") from exc
        cursor.execute(
            """UPDATE academic_event_types SET name = ?, category = ?, attendance_mode = ?,
                      color = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ? AND program_id = ?""",
            (name, category, attendance_mode, color, entry_id, vendor_id, program_id),
        )
        if cursor.rowcount != 1:
            raise AcademicLifecycleError("Event type not found", "EVENT_TYPE_NOT_FOUND", 404)
        return entry_id
    try:
        cursor.execute(
            """INSERT INTO academic_event_types
               (vendor_id, program_id, name, category, attendance_mode, color, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, program_id, name, category, attendance_mode, color, actor),
        )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise AcademicLifecycleError("This event type already exists for the branch", "EVENT_TYPE_EXISTS", 409) from exc
        raise
    return cursor.lastrowid


def delete_academic_event_type(conn, vendor_id, actor, actor_role, event_type_id):
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute("SELECT program_id, name FROM academic_event_types WHERE id = ? AND vendor_id = ?", (event_type_id, vendor_id))
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Event type not found", "EVENT_TYPE_NOT_FOUND", 404)
    program_id = int(row[0])
    if str(row[1]) in {item[0] for item in DEFAULT_ACADEMIC_EVENT_TYPES}:
        raise AcademicLifecycleError("Default academic event types cannot be deleted", "DEFAULT_EVENT_TYPE", 409)
    if not _program_in_actor_scope(conn, vendor_id, actor, actor_role, program_id):
        raise AcademicLifecycleError("This event type is outside your assigned academic scope", "FORBIDDEN", 403)
    cursor.execute("SELECT 1 FROM academic_calendar_events WHERE vendor_id = ? AND event_type_id = ? LIMIT 1", (vendor_id, event_type_id))
    if cursor.fetchone():
        raise AcademicLifecycleError("This event type is used by scheduled events", "EVENT_TYPE_IN_USE", 409)
    cursor.execute("DELETE FROM academic_event_types WHERE id = ? AND vendor_id = ?", (event_type_id, vendor_id))


def _scope_values(conn, vendor_id, payload):
    try:
        session_id = int(payload.get("academic_session_id"))
        year = int(payload.get("year_of_study"))
        raw_program = payload.get("program_id")
        program_id = int(raw_program) if raw_program not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Session and a valid year of study are required") from exc

    cursor = conn.cursor()
    cursor.execute(
        "SELECT id FROM academic_sessions WHERE id = ? AND vendor_id = ?",
        (session_id, vendor_id),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("Academic session not found", "SCOPE_NOT_FOUND", 404)
    if program_id is not None:
        cursor.execute(
            "SELECT duration_years FROM academic_programs WHERE id = ? AND vendor_id = ? AND is_active = 1",
            (program_id, vendor_id),
        )
        program = cursor.fetchone()
        if not program:
            raise AcademicLifecycleError("Academic program not found", "SCOPE_NOT_FOUND", 404)
        duration = int(program["duration_years"] if hasattr(program, "keys") else program[0])
        if year < 1 or year > duration:
            raise AcademicLifecycleError(f"Year of study must be between 1 and {duration}")
    elif year < 1 or year > 20:
        raise AcademicLifecycleError("Year of study must be between 1 and 20")
    return session_id, program_id, year


def _branch_admin_scope_contains(conn, vendor_id, username, session_id, program_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM academic_branch_admin_scopes
           WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
             AND academic_session_id = ? AND program_id = ? AND is_active = 1
           LIMIT 1""",
        (vendor_id, username, session_id, program_id),
    )
    return bool(cursor.fetchone())


def year_admin_has_active_scope(conn, vendor_id, username):
    """Return whether a Year Admin currently owns at least one academic year scope."""
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM academic_admin_scopes
           WHERE vendor_id = ? AND LOWER(username) = LOWER(?) AND is_active = 1
           LIMIT 1""",
        (vendor_id, username),
    )
    return bool(cursor.fetchone())


def branch_admin_can_manage_year_admin(conn, vendor_id, branch_username, year_username):
    """A Branch Admin may manage only Year Admins wholly contained in their branch scopes."""
    cursor = conn.cursor()
    cursor.execute(
        """SELECT academic_session_id, program_id FROM academic_admin_scopes
           WHERE vendor_id = ? AND LOWER(username) = LOWER(?) AND is_active = 1""",
        (vendor_id, year_username),
    )
    scopes = cursor.fetchall() or []
    return bool(scopes) and all(
        scope[1] is not None and _branch_admin_scope_contains(
            conn, vendor_id, branch_username, int(scope[0]), int(scope[1])
        )
        for scope in scopes
    )


def replace_year_admin_scopes(conn, vendor_id, username, scopes, actor, actor_role=None):
    if not isinstance(scopes, list) or not scopes:
        raise AcademicLifecycleError("At least one academic scope is required")
    normalized = []
    seen = set()
    for scope in scopes:
        if not isinstance(scope, dict):
            raise AcademicLifecycleError("Each academic scope must be an object")
        session_id, program_id, year = _scope_values(conn, vendor_id, scope)
        if program_id is None:
            raise AcademicLifecycleError("Session, branch/program and year are required")
        if str(actor_role or "").lower() == "branch_admin" and not _branch_admin_scope_contains(
            conn, vendor_id, actor, session_id, program_id
        ):
            raise AcademicLifecycleError(
                "Year Admin scope must belong to one of your assigned branches",
                "FORBIDDEN",
                403,
            )
        values = (session_id, program_id, year)
        if values not in seen:
            normalized.append(values)
            seen.add(values)

    cursor = conn.cursor()
    cursor.execute(
        "SELECT role FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ?",
        (username, vendor_id),
    )
    account = cursor.fetchone()
    if not account or str(account[0]).lower() != "year_admin":
        raise AcademicLifecycleError("Year Admin account not found", "YEAR_ADMIN_NOT_FOUND", 404)
    cursor.execute(
        "DELETE FROM academic_admin_scopes WHERE vendor_id = ? AND LOWER(username) = LOWER(?)",
        (vendor_id, username),
    )
    for session_id, program_id, year in normalized:
        cursor.execute(
            """INSERT INTO academic_admin_scopes
               (vendor_id, username, academic_session_id, program_id, year_of_study, created_by)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (vendor_id, username, session_id, program_id, year, actor),
        )
    return normalized


def replace_branch_admin_scopes(conn, vendor_id, username, scopes, actor):
    if not isinstance(scopes, list) or not scopes:
        raise AcademicLifecycleError("At least one branch scope is required")
    cursor = conn.cursor()
    normalized = []
    seen = set()
    for scope in scopes:
        if not isinstance(scope, dict):
            raise AcademicLifecycleError("Each branch scope must be an object")
        try:
            session_id = int(scope.get("academic_session_id"))
            program_id = int(scope.get("program_id"))
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Session and branch/program are required") from exc
        cursor.execute(
            """SELECT 1 FROM academic_sessions s JOIN academic_programs p ON p.vendor_id = s.vendor_id
               WHERE s.id = ? AND p.id = ? AND s.vendor_id = ? AND p.is_active = 1""",
            (session_id, program_id, vendor_id),
        )
        if not cursor.fetchone():
            raise AcademicLifecycleError("Academic session or branch was not found", "SCOPE_NOT_FOUND", 404)
        if (session_id, program_id) not in seen:
            normalized.append((session_id, program_id))
            seen.add((session_id, program_id))
    cursor.execute(
        "SELECT role FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ?",
        (username, vendor_id),
    )
    account = cursor.fetchone()
    if not account or str(account[0]).lower() != "branch_admin":
        raise AcademicLifecycleError("Branch Admin account not found", "BRANCH_ADMIN_NOT_FOUND", 404)
    cursor.execute(
        "DELETE FROM academic_branch_admin_scopes WHERE vendor_id = ? AND LOWER(username) = LOWER(?)",
        (vendor_id, username),
    )
    for session_id, program_id in normalized:
        cursor.execute(
            """INSERT INTO academic_branch_admin_scopes
               (vendor_id, username, academic_session_id, program_id, created_by)
               VALUES (?, ?, ?, ?, ?)""",
            (vendor_id, username, session_id, program_id, actor),
        )
    return normalized


def rename_academic_admin(conn, vendor_id, current_username, new_username, expected_role):
    """Rename a scoped administrator while preserving their academic scopes."""
    role = str(expected_role or "").strip().lower()
    if role not in {"year_admin", "branch_admin"}:
        raise AcademicLifecycleError("Unsupported academic administrator role")
    current = find_tenant_account_key(conn, vendor_id, current_username, role)
    replacement = str(new_username or "").strip().lower()
    if not current or not replacement:
        raise AcademicLifecycleError("Current and new login emails are required")

    cursor = conn.cursor()
    cursor.execute(
        """SELECT password, password_plain, person_id, has_set_password, force_password_change
             FROM system_users
            WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = ?""",
        (current, vendor_id, role),
    )
    account = cursor.fetchone()
    if not account:
        label = "Year Admin" if role == "year_admin" else "Branch Admin"
        raise AcademicLifecycleError(f"{label} account not found", "ADMIN_NOT_FOUND", 404)
    if tenant_email_exists(conn, vendor_id, replacement, exclude_username=current):
        raise AcademicLifecycleError("Email address is already registered", "EMAIL_ALREADY_REGISTERED", 409)

    if not supports_login_email(conn):
        cursor.execute(
            """INSERT INTO system_users
               (username, password, password_plain, role, vendor_id, person_id,
                has_set_password, force_password_change)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (replacement, account[0], account[1], role, vendor_id, account[2], account[3], account[4]),
        )
        scope_table = "academic_admin_scopes" if role == "year_admin" else "academic_branch_admin_scopes"
        cursor.execute(
            f"UPDATE {scope_table} SET username = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE vendor_id = ? AND LOWER(username) = LOWER(?)",
            (replacement, vendor_id, current),
        )
        cursor.execute(
            "UPDATE external_auth_identities SET username = ?, email = ? "
            "WHERE vendor_id = ? AND LOWER(username) = LOWER(?)",
            (replacement, replacement, vendor_id, current),
        )
        cursor.execute("DELETE FROM active_sessions WHERE vendor_id = ? AND LOWER(username) = LOWER(?)", (vendor_id, current))
        cursor.execute("DELETE FROM login_email_challenges WHERE vendor_id = ? AND LOWER(username) = LOWER(?)", (vendor_id, current))
        cursor.execute(
            "DELETE FROM system_users WHERE vendor_id = ? AND LOWER(username) = LOWER(?) AND LOWER(role) = ?",
            (vendor_id, current, role),
        )
        return replacement

    # Keep the opaque account key stable so all academic foreign keys remain valid.
    cursor.execute(
        "UPDATE system_users SET login_email = ? WHERE vendor_id = ? AND username = ?",
        (replacement, vendor_id, current),
    )
    cursor.execute(
        "UPDATE external_auth_identities SET username = ?, email = ? "
        "WHERE vendor_id = ? AND LOWER(username) = LOWER(?)",
        (current, replacement, vendor_id, current),
    )
    cursor.execute("DELETE FROM active_sessions WHERE vendor_id = ? AND LOWER(username) = LOWER(?)", (vendor_id, current))
    cursor.execute("DELETE FROM login_email_challenges WHERE vendor_id = ? AND LOWER(username) = LOWER(?)", (vendor_id, current))
    return current


def class_in_year_admin_scope(conn, vendor_id, username, class_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM classes c
           JOIN academic_admin_scopes s
             ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
            AND s.year_of_study = c.year_of_study
            AND s.program_id = c.program_id
           WHERE c.id = ? AND c.vendor_id = ? AND LOWER(s.username) = LOWER(?)
             AND s.is_active = 1 LIMIT 1""",
        (class_id, vendor_id, username),
    )
    return bool(cursor.fetchone())


def class_in_branch_admin_scope(conn, vendor_id, username, class_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM classes c JOIN academic_branch_admin_scopes s
             ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
            AND s.program_id = c.program_id
           WHERE c.id = ? AND c.vendor_id = ? AND LOWER(s.username) = LOWER(?)
             AND s.is_active = 1 LIMIT 1""",
        (class_id, vendor_id, username),
    )
    return bool(cursor.fetchone())


def branch_admin_can_access_student(
    conn, vendor_id, username, person_id, actor_role="branch_admin",
):
    """Return whether a student belongs to an academic admin's effective scope."""
    try:
        person_id = int(person_id)
    except (TypeError, ValueError):
        return False
    cursor = conn.cursor()
    cursor.execute(
        """SELECT f.custom_data,
                  (SELECT su.role FROM system_users su
                   WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                   ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                   LIMIT 1)
           FROM faces f WHERE f.id = ? AND f.vendor_id = ?""",
        (person_id, vendor_id),
    )
    face = cursor.fetchone()
    if not face:
        return False
    from services.person_scope_service import class_scope_matches, person_type_for
    if person_type_for(face[0], face[1], "college") != "student":
        return False
    if actor_role == "year_admin":
        cursor.execute(
            """SELECT DISTINCT c.id, c.class_year, c.division, c.branch
               FROM classes c JOIN academic_admin_scopes s
                 ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
                AND s.program_id = c.program_id AND s.year_of_study = c.year_of_study
               WHERE c.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1""",
            (vendor_id, username),
        )
    elif actor_role == "branch_admin":
        cursor.execute(
            """SELECT DISTINCT c.id, c.class_year, c.division, c.branch
               FROM classes c JOIN academic_branch_admin_scopes s
                 ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
                AND s.program_id = c.program_id
               WHERE c.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1""",
            (vendor_id, username),
        )
    else:
        return False
    classes = [
        {"id": row[0], "class_year": row[1], "division": row[2], "branch": row[3]}
        for row in (cursor.fetchall() or [])
    ]
    if not classes:
        return False
    class_ids = [int(item["id"]) for item in classes]
    marks = ",".join("?" for _ in class_ids)
    cursor.execute(
        f"""SELECT 1 FROM student_enrollments
            WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE'
              AND class_id IN ({marks}) LIMIT 1""",
        (vendor_id, person_id, *class_ids),
    )
    if cursor.fetchone():
        return True
    return any(
        class_scope_matches(
            face[0], class_id=item["id"], class_year=item["class_year"],
            division=item["division"], branch=item["branch"],
        )
        for item in classes
    )


def save_institution_holiday(conn, vendor_id, actor, payload):
    ensure_academic_access_tables(conn)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Holiday payload must be an object")
    try:
        session_id = int(payload.get("academic_session_id"))
        holiday_date = date.fromisoformat(str(payload.get("holiday_date") or "")[:10])
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("A valid academic session and holiday date are required") from exc
    name = " ".join(str(payload.get("name") or "").strip().split())
    notes = str(payload.get("notes") or "").strip()
    if not name or len(name) > 150 or len(notes) > 500:
        raise AcademicLifecycleError("Holiday name is required (maximum 150 characters) and notes may contain up to 500 characters")
    cursor = conn.cursor()
    cursor.execute(
        "SELECT start_date, end_date FROM academic_sessions WHERE id = ? AND vendor_id = ?",
        (session_id, vendor_id),
    )
    session = cursor.fetchone()
    if not session:
        raise AcademicLifecycleError("Academic session not found", "SESSION_NOT_FOUND", 404)
    start_date = date.fromisoformat(str(session[0])[:10])
    end_date = date.fromisoformat(str(session[1])[:10])
    if holiday_date < start_date or holiday_date > end_date:
        raise AcademicLifecycleError("Holiday date must fall within the selected academic session")
    holiday_id = payload.get("id")
    if holiday_id not in (None, ""):
        try:
            holiday_id = int(holiday_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Invalid holiday") from exc
        cursor.execute(
            "SELECT 1 FROM academic_institution_holidays WHERE id = ? AND vendor_id = ?",
            (holiday_id, vendor_id),
        )
        if not cursor.fetchone():
            raise AcademicLifecycleError("Holiday not found", "HOLIDAY_NOT_FOUND", 404)
        cursor.execute(
            """UPDATE academic_institution_holidays
               SET academic_session_id = ?, name = ?, holiday_date = ?, notes = ?,
                   updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?""",
            (session_id, name, holiday_date.isoformat(), notes or None, holiday_id, vendor_id),
        )
        return holiday_id
    try:
        cursor.execute(
            """INSERT INTO academic_institution_holidays
               (vendor_id, academic_session_id, name, holiday_date, notes, created_by)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (vendor_id, session_id, name, holiday_date.isoformat(), notes or None, actor),
        )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise AcademicLifecycleError("A college holiday already exists on this date", "HOLIDAY_CONFLICT", 409) from exc
        raise
    return int(cursor.lastrowid)


def delete_institution_holiday(conn, vendor_id, holiday_id):
    ensure_academic_access_tables(conn)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM academic_institution_holidays WHERE id = ? AND vendor_id = ?", (holiday_id, vendor_id))
    if not cursor.rowcount:
        raise AcademicLifecycleError("Holiday not found", "HOLIDAY_NOT_FOUND", 404)


def save_academic_subject(conn, vendor_id, actor, payload, actor_role="year_admin"):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Subject payload must be an object")
    name = " ".join(str(payload.get("name") or "").strip().split())
    if not name or len(name) > 150:
        raise AcademicLifecycleError("Subject name is required and must be 150 characters or fewer")
    cursor = conn.cursor()
    if payload.get("class_id") not in (None, ""):
        try:
            class_id = int(payload.get("class_id"))
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("A valid branch and year class is required") from exc
        if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
            raise AcademicLifecycleError("This class is outside your assigned academic year", "FORBIDDEN", 403)
        cursor.execute(
            "SELECT academic_session_id, program_id, year_of_study, semester FROM classes WHERE id = ? AND vendor_id = ?",
            (class_id, vendor_id),
        )
        scope_row = cursor.fetchone()
    else:
        try:
            session_id = int(payload.get("academic_session_id"))
            program_id = int(payload.get("program_id"))
            year_of_study = int(payload.get("year_of_study"))
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Session, branch and year are required") from exc
        if not _session_program_year_in_actor_scope(
            conn, vendor_id, actor, actor_role, session_id, program_id, year_of_study,
        ):
            raise AcademicLifecycleError("This session, branch and year are outside your assigned scope", "FORBIDDEN", 403)
        cursor.execute(
            "SELECT duration_years, structure, semesters_per_year FROM academic_programs WHERE id = ? AND vendor_id = ? AND is_active = 1",
            (program_id, vendor_id),
        )
        program = cursor.fetchone()
        if not program:
            raise AcademicLifecycleError("Branch/program not found", "PROGRAM_NOT_FOUND", 404)
        if year_of_study < 1 or year_of_study > int(program[0]):
            raise AcademicLifecycleError(f"Year of study must be between 1 and {int(program[0])}")
        semester = None
        if str(program[1]).upper() == "SEMESTER" and payload.get("semester") not in (None, ""):
            try:
                semester = int(payload.get("semester"))
            except (TypeError, ValueError) as exc:
                raise AcademicLifecycleError("Select a valid semester") from exc
            first_semester = ((year_of_study - 1) * int(program[2])) + 1
            last_semester = year_of_study * int(program[2])
            if semester < first_semester or semester > last_semester:
                raise AcademicLifecycleError(f"Semester must be between {first_semester} and {last_semester} for Year {year_of_study}")
        scope_row = (session_id, program_id, year_of_study, semester)
    if not scope_row or any(value is None for value in scope_row[:3]):
        raise AcademicLifecycleError("The selected scope is not linked to a session, branch and year")
    cursor.execute(
        """INSERT INTO academic_subjects
           (vendor_id, academic_session_id, program_id, year_of_study, semester, name, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(vendor_id, academic_session_id, program_id, year_of_study, name)
           DO UPDATE SET semester = excluded.semester, is_active = 1, updated_at = CURRENT_TIMESTAMP""",
        (vendor_id, int(scope_row[0]), int(scope_row[1]), int(scope_row[2]), scope_row[3], name, actor),
    )


def update_academic_subject(conn, vendor_id, actor, actor_role, subject_id, name):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    subject_name = " ".join(str(name or "").strip().split())
    if not subject_name or len(subject_name) > 150:
        raise AcademicLifecycleError("Subject name is required and must be 150 characters or fewer")
    cursor = conn.cursor()
    cursor.execute(
        """SELECT academic_session_id, program_id, year_of_study
           FROM academic_subjects WHERE id = ? AND vendor_id = ?""",
        (subject_id, vendor_id),
    )
    subject = cursor.fetchone()
    if not subject:
        raise AcademicLifecycleError("Subject not found", "SUBJECT_NOT_FOUND", 404)
    if not _session_program_year_in_actor_scope(
        conn, vendor_id, actor, actor_role,
        int(subject[0]), int(subject[1]), int(subject[2]),
    ):
        raise AcademicLifecycleError("This subject is outside your assigned academic year", "FORBIDDEN", 403)
    cursor.execute(
        """UPDATE academic_subjects SET name = ?, updated_at = CURRENT_TIMESTAMP
           WHERE id = ? AND vendor_id = ?""",
        (subject_name, subject_id, vendor_id),
    )


def delete_academic_subject(conn, vendor_id, actor, subject_id, actor_role="year_admin"):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT academic_session_id, program_id, year_of_study, semester, name FROM academic_subjects WHERE id = ? AND vendor_id = ?",
        (subject_id, vendor_id),
    )
    subject = cursor.fetchone()
    if not subject:
        raise AcademicLifecycleError("Subject not found", "SUBJECT_NOT_FOUND", 404)
    session_id, program_id, year_of_study, semester, name = int(subject[0]), int(subject[1]), int(subject[2]), subject[3], subject[4]
    if not _session_program_year_in_actor_scope(
        conn, vendor_id, actor, actor_role, session_id, program_id, year_of_study,
    ):
        raise AcademicLifecycleError("This subject is outside your assigned academic year", "FORBIDDEN", 403)
    cursor.execute(
        """SELECT 1 FROM faculty_academic_assignments a JOIN classes c ON c.id = a.class_id AND c.vendor_id = a.vendor_id
           WHERE a.vendor_id = ? AND c.academic_session_id = ? AND c.program_id = ? AND c.year_of_study = ?
             AND LOWER(a.subject_name) = LOWER(?) LIMIT 1""",
        (vendor_id, session_id, program_id, year_of_study, name),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("Remove this subject's faculty assignments before deleting it", "SUBJECT_IN_USE", 409)
    cursor.execute(
        """SELECT 1 FROM academic_faculty_scope_assignments
           WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ? AND year_of_study = ?
             AND (? IS NULL OR semester = ?) AND LOWER(subject_name) = LOWER(?) LIMIT 1""",
        (vendor_id, session_id, program_id, year_of_study, semester, semester, name),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("Remove this subject's faculty assignments before deleting it", "SUBJECT_IN_USE", 409)
    cursor.execute("DELETE FROM academic_subjects WHERE id = ? AND vendor_id = ?", (subject_id, vendor_id))


def _academic_scope_key(item):
    try:
        return (int(item.get("academic_session_id")), int(item.get("program_id")))
    except (TypeError, ValueError):
        return None


def _build_academic_oversight(
    branch_scopes, scopes, classes, faculty, assignments, scope_assignments,
    timetable, subjects, admin_profiles,
):
    """Build a role-scoped administrative view from already-authorized records."""
    branches = {}

    def ensure_branch(item):
        key = _academic_scope_key(item)
        if key is None:
            return None
        branch = branches.setdefault(key, {
            "academic_session_id": key[0],
            "session_code": item.get("session_code"),
            "program_id": key[1],
            "program_code": item.get("program_code"),
            "program_name": item.get("program_name"),
            "branch_admins": [],
            "year_admins": [],
            "classes": [],
            "subjects": [],
            "faculty": [],
            "counts": {},
        })
        for field in ("session_code", "program_code", "program_name"):
            if not branch.get(field) and item.get(field):
                branch[field] = item[field]
        return branch

    for collection in (branch_scopes, scopes, classes, scope_assignments, subjects):
        for item in collection:
            ensure_branch(item)

    profile_by_username = {
        str(item.get("username") or "").strip().lower(): item
        for item in admin_profiles
        if item.get("username")
    }
    faculty_by_username = {
        str(item.get("username") or "").strip().lower(): item
        for item in faculty
        if item.get("username")
    }
    class_by_id = {
        int(item["id"]): item
        for item in classes
        if item.get("id") is not None
    }
    timetable_by_class = {}
    for item in timetable:
        if item.get("class_id") is None:
            continue
        timetable_by_class.setdefault(int(item["class_id"]), []).append(item)

    def public_admin(username, fallback_role):
        normalized = str(username or "").strip().lower()
        profile = profile_by_username.get(normalized, {})
        return {
            "username": username,
            "role": profile.get("role") or fallback_role,
            "name": profile.get("name"),
            "phone": profile.get("phone"),
            "designation": profile.get("designation"),
        }

    for scope in branch_scopes:
        branch = ensure_branch(scope)
        if branch is None:
            continue
        username = scope.get("username")
        admin = public_admin(username, "branch_admin")
        if str(admin.get("role") or "").lower() != "branch_admin":
            continue
        if username and not any(
            str(item.get("username") or "").lower() == str(username).lower()
            for item in branch["branch_admins"]
        ):
            branch["branch_admins"].append(admin)

    for item in classes:
        branch = ensure_branch(item)
        if branch is not None:
            branch["classes"].append(item)
    for item in subjects:
        branch = ensure_branch(item)
        if branch is not None:
            branch["subjects"].append(item)

    legacy_assignments_by_branch = {}
    for item in assignments:
        class_item = class_by_id.get(int(item["class_id"])) if item.get("class_id") is not None else None
        key = _academic_scope_key(class_item or {})
        if key is None:
            continue
        legacy_assignments_by_branch.setdefault(key, []).append({
            **item,
            "year_of_study": class_item.get("year_of_study"),
            "semester": class_item.get("semester"),
        })

    faculty_directory = {}

    def add_faculty_profile(target, faculty_username, faculty_assignments):
        normalized = str(faculty_username or "").strip().lower()
        if not normalized:
            return
        base = faculty_by_username.get(normalized, {"username": faculty_username})
        item = {
            "username": base.get("username") or faculty_username,
            "name": base.get("name"),
            "phone": base.get("phone"),
            "designation": base.get("designation"),
            "assignments": faculty_assignments,
        }
        target.append(item)
        directory_item = faculty_directory.setdefault(normalized, {
            "username": item["username"],
            "name": item["name"],
            "phone": item["phone"],
            "designation": item["designation"],
            "assignments": [],
        })
        seen = {
            (
                assignment.get("academic_session_id"), assignment.get("program_id"),
                assignment.get("year_of_study"), assignment.get("semester"),
                assignment.get("subject_name"), assignment.get("class_id"),
            )
            for assignment in directory_item["assignments"]
        }
        for assignment in faculty_assignments:
            assignment_key = (
                assignment.get("academic_session_id"), assignment.get("program_id"),
                assignment.get("year_of_study"), assignment.get("semester"),
                assignment.get("subject_name"), assignment.get("class_id"),
            )
            if assignment_key not in seen:
                directory_item["assignments"].append(assignment)
                seen.add(assignment_key)

    for key, branch in branches.items():
        branch_scope_assignments = [
            item for item in scope_assignments if _academic_scope_key(item) == key
        ]
        modern_assignment_keys = {
            (
                str(item.get("faculty_username") or "").lower(),
                item.get("year_of_study"), item.get("semester"), item.get("subject_name"),
            )
            for item in branch_scope_assignments
        }
        combined_assignments = list(branch_scope_assignments)
        for item in legacy_assignments_by_branch.get(key, []):
            legacy_key = (
                str(item.get("faculty_username") or "").lower(),
                item.get("year_of_study"), item.get("semester"), item.get("subject_name"),
            )
            if legacy_key not in modern_assignment_keys:
                combined_assignments.append({
                    **item,
                    "academic_session_id": key[0],
                    "program_id": key[1],
                    "session_code": branch.get("session_code"),
                    "program_code": branch.get("program_code"),
                    "program_name": branch.get("program_name"),
                })

        faculty_usernames = sorted({
            str(item.get("faculty_username") or "").strip()
            for item in combined_assignments if item.get("faculty_username")
        }, key=str.lower)
        for faculty_username in faculty_usernames:
            matched = [
                item for item in combined_assignments
                if str(item.get("faculty_username") or "").lower() == faculty_username.lower()
            ]
            add_faculty_profile(branch["faculty"], faculty_username, matched)

        year_scope_groups = {}
        for scope in scopes:
            if _academic_scope_key(scope) != key or not scope.get("username"):
                continue
            year_scope_groups.setdefault(str(scope["username"]), []).append(scope)
        for year_username, owned_scopes in sorted(year_scope_groups.items(), key=lambda pair: pair[0].lower()):
            owned_years = {
                int(scope["year_of_study"])
                for scope in owned_scopes if scope.get("year_of_study") is not None
            }
            owned_classes = [
                item for item in branch["classes"]
                if item.get("year_of_study") is not None
                and int(item["year_of_study"]) in owned_years
            ]
            owned_class_ids = {
                int(item["id"]) for item in owned_classes if item.get("id") is not None
            }
            owned_subjects = [
                item for item in branch["subjects"]
                if item.get("year_of_study") is not None
                and int(item["year_of_study"]) in owned_years
            ]
            owned_assignments = [
                item for item in combined_assignments
                if item.get("year_of_study") is not None
                and int(item["year_of_study"]) in owned_years
            ]
            owned_faculty = []
            for faculty_username in sorted({
                str(item.get("faculty_username") or "").strip()
                for item in owned_assignments if item.get("faculty_username")
            }, key=str.lower):
                add_faculty_profile(
                    owned_faculty,
                    faculty_username,
                    [
                        item for item in owned_assignments
                        if str(item.get("faculty_username") or "").lower() == faculty_username.lower()
                    ],
                )
            timetable_periods = sum(
                len(timetable_by_class.get(class_id, [])) for class_id in owned_class_ids
            )
            subject_names = {
                str(item.get("name") or "").strip().lower()
                for item in owned_subjects if item.get("name")
            }
            subject_names.update(
                str(item.get("subject_name") or "").strip().lower()
                for item in owned_assignments if item.get("subject_name")
            )
            branch["year_admins"].append({
                **public_admin(year_username, "year_admin"),
                "scopes": owned_scopes,
                "classes": owned_classes,
                "subjects": owned_subjects,
                "faculty": owned_faculty,
                "counts": {
                    "years": len(owned_years),
                    "classes": len(owned_classes),
                    "subjects": len(subject_names),
                    "faculty": len(owned_faculty),
                    "faculty_assignments": len(owned_assignments),
                    "timetable_periods": timetable_periods,
                },
            })

        branch_subject_names = {
            str(item.get("name") or "").strip().lower()
            for item in branch["subjects"] if item.get("name")
        }
        branch_subject_names.update(
            str(item.get("subject_name") or "").strip().lower()
            for item in combined_assignments if item.get("subject_name")
        )
        branch["counts"] = {
            "branch_admins": len(branch["branch_admins"]),
            "year_admins": len(branch["year_admins"]),
            "classes": len(branch["classes"]),
            "subjects": len(branch_subject_names),
            "faculty": len(branch["faculty"]),
            "faculty_assignments": len(combined_assignments),
            "timetable_periods": sum(
                len(timetable_by_class.get(int(item["id"]), []))
                for item in branch["classes"] if item.get("id") is not None
            ),
        }

    for normalized, profile in faculty_by_username.items():
        faculty_directory.setdefault(normalized, {
            "username": profile.get("username"),
            "name": profile.get("name"),
            "phone": profile.get("phone"),
            "designation": profile.get("designation"),
            "assignments": [],
        })

    return {
        "branches": sorted(
            branches.values(),
            key=lambda item: (
                str(item.get("session_code") or ""),
                str(item.get("program_code") or ""),
            ),
            reverse=True,
        ),
        "faculty_directory": sorted(
            faculty_directory.values(),
            key=lambda item: (
                not bool(item.get("assignments")),
                str(item.get("name") or "").lower(),
                str(item.get("username") or "").lower(),
            ),
        ),
    }


def list_academic_access(conn, vendor_id, username, role):
    ensure_academic_access_tables(conn)
    cursor = conn.cursor()
    if role == "year_admin":
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.year_of_study, s.is_active, ses.code AS session_code,
                      p.code AS program_code, p.name AS program_name
               FROM academic_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               LEFT JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1
               ORDER BY ses.start_date DESC, s.year_of_study, p.code""",
            (vendor_id, username),
        )
    elif role == "branch_admin":
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.year_of_study, s.is_active, ses.code AS session_code,
                      p.code AS program_code, p.name AS program_name
               FROM academic_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND s.is_active = 1
                 AND EXISTS (
                     SELECT 1
                       FROM academic_branch_admin_scopes bas
                      WHERE bas.vendor_id = s.vendor_id
                        AND bas.academic_session_id = s.academic_session_id
                        AND bas.program_id = s.program_id
                        AND LOWER(bas.username) = LOWER(?)
                        AND bas.is_active = 1
                 )
               ORDER BY s.username, ses.start_date DESC, s.year_of_study, p.code""",
            (vendor_id, username),
        )
    elif role in INSTITUTION_ADMIN_ROLES:
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.year_of_study, s.is_active, ses.code AS session_code,
                      p.code AS program_code, p.name AS program_name
               FROM academic_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               LEFT JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? ORDER BY s.username, ses.start_date DESC, s.year_of_study, p.code""",
            (vendor_id,),
        )
    scope_cols = ["id", "username", "academic_session_id", "program_id", "year_of_study", "is_active", "session_code", "program_code", "program_name"]
    scopes = [_dict(row, scope_cols) for row in (cursor.fetchall() or [])]

    if role == "branch_admin":
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.is_active, ses.code AS session_code, p.code AS program_code,
                      p.name AS program_name, p.duration_years, p.structure, p.semesters_per_year
               FROM academic_branch_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1
               ORDER BY ses.start_date DESC, p.code""",
            (vendor_id, username),
        )
    elif role == "year_admin":
        cursor.execute(
            """SELECT MIN(s.id) AS id, s.username, s.academic_session_id, s.program_id,
                      MIN(s.is_active) AS is_active, ses.code AS session_code,
                      p.code AS program_code, p.name AS program_name,
                      p.duration_years, p.structure, p.semesters_per_year
               FROM academic_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1
               GROUP BY s.username, s.academic_session_id, s.program_id, ses.code,
                        ses.start_date, p.code, p.name, p.duration_years,
                        p.structure, p.semesters_per_year
               ORDER BY ses.start_date DESC, p.code""",
            (vendor_id, username),
        )
    else:
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.is_active, ses.code AS session_code, p.code AS program_code,
                      p.name AS program_name, p.duration_years, p.structure, p.semesters_per_year
               FROM academic_branch_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? ORDER BY s.username, ses.start_date DESC, p.code""",
            (vendor_id,),
        )
    branch_scope_cols = ["id", "username", "academic_session_id", "program_id", "is_active", "session_code", "program_code", "program_name", "duration_years", "structure", "semesters_per_year"]
    branch_scopes = [_dict(row, branch_scope_cols) for row in (cursor.fetchall() or [])]

    if role == "year_admin":
        cursor.execute(
            """SELECT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                      c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name,
                      c.status AS class_status, ses.status AS session_status
               FROM classes c JOIN academic_admin_scopes s
                 ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
                AND s.year_of_study = c.year_of_study
                AND s.program_id = c.program_id
               LEFT JOIN academic_sessions ses ON ses.id = c.academic_session_id
               LEFT JOIN academic_programs p ON p.id = c.program_id
               WHERE c.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1
               ORDER BY c.year_of_study, c.division""",
            (vendor_id, username),
        )
    elif role == "branch_admin":
        cursor.execute(
            """SELECT DISTINCT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                      c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name,
                      c.status AS class_status, ses.status AS session_status
               FROM classes c JOIN academic_branch_admin_scopes s
                 ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
                AND s.program_id = c.program_id
               LEFT JOIN academic_sessions ses ON ses.id = c.academic_session_id
               LEFT JOIN academic_programs p ON p.id = c.program_id
               WHERE c.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1
               ORDER BY c.year_of_study, c.division""",
            (vendor_id, username),
        )
    else:
        cursor.execute(
            """SELECT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                      c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name,
                      c.status AS class_status, ses.status AS session_status
               FROM classes c LEFT JOIN academic_sessions ses ON ses.id = c.academic_session_id
               LEFT JOIN academic_programs p ON p.id = c.program_id
               WHERE c.vendor_id = ? ORDER BY c.created_at DESC""",
            (vendor_id,),
        )
    class_cols = [
        "id", "class_year", "division", "branch", "label", "mapped_subjects",
        "academic_session_id", "program_id", "year_of_study", "semester",
        "session_code", "program_code", "program_name", "class_status",
        "session_status",
    ]
    classes = []
    for row in cursor.fetchall() or []:
        item = _dict(row, class_cols)
        try:
            item["mapped_subjects"] = json.loads(item.get("mapped_subjects") or "[]")
        except (TypeError, ValueError):
            item["mapped_subjects"] = []
        classes.append(item)

    cursor.execute(
        """SELECT u.username, f.name, f.phone, f.designation
           FROM system_users u LEFT JOIN faces f ON f.id = u.person_id AND f.vendor_id = u.vendor_id
           WHERE u.vendor_id = ? AND LOWER(u.role) IN
                 ('faculty', 'branch_admin', 'year_admin', 'vendor_admin', 'admin', 'owner')
           ORDER BY CASE WHEN LOWER(u.role) = 'faculty' THEN 0 ELSE 1 END, u.username""",
        (vendor_id,),
    )
    faculty_cols = ["username", "name", "phone", "designation"]
    faculty = [_dict(row, faculty_cols) for row in (cursor.fetchall() or [])]

    visible_admin_usernames = {
        str(item.get("username") or "").strip().lower()
        for item in (*scopes, *branch_scopes)
        if item.get("username")
    }
    if role in {"branch_admin", "year_admin"}:
        visible_admin_usernames.add(str(username or "").strip().lower())
    cursor.execute(
        """SELECT u.username, LOWER(u.role) AS role, f.name,
                  COALESCE(u.contact_phone, f.phone) AS phone, f.designation
           FROM system_users u
           LEFT JOIN faces f ON f.id = u.person_id AND f.vendor_id = u.vendor_id
           WHERE u.vendor_id = ? AND LOWER(u.role) IN ('branch_admin', 'year_admin')
           ORDER BY LOWER(u.role), u.username""",
        (vendor_id,),
    )
    admin_profile_cols = ["username", "role", "name", "phone", "designation"]
    admin_profiles = [
        item for item in (
            _dict(row, admin_profile_cols) for row in (cursor.fetchall() or [])
        )
        if str(item.get("username") or "").strip().lower() in visible_admin_usernames
    ]

    # Keep legacy class-level permissions available for attendance/timetable while
    # the source of truth remains the branch/year/semester assignment.
    cursor.execute(
        """INSERT INTO faculty_academic_assignments
           (vendor_id, faculty_username, class_id, subject_name, assigned_by)
           SELECT a.vendor_id, a.faculty_username, c.id, a.subject_name, a.assigned_by
           FROM academic_faculty_scope_assignments a
           JOIN classes c ON c.vendor_id = a.vendor_id
             AND c.academic_session_id = a.academic_session_id AND c.program_id = a.program_id
             AND c.year_of_study = a.year_of_study
             AND (a.semester IS NULL OR c.semester = a.semester)
           WHERE a.vendor_id = ?
           ON CONFLICT(vendor_id, faculty_username, class_id, subject_name) DO NOTHING""",
        (vendor_id,),
    )
    scope_assignments = []
    if role in {"branch_admin", "year_admin"}:
        cursor.execute(
            """SELECT a.id, a.faculty_username, a.academic_session_id, a.program_id,
                      a.year_of_study, a.semester, a.subject_name, a.assigned_by,
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name
               FROM academic_faculty_scope_assignments a
               JOIN academic_sessions ses ON ses.id = a.academic_session_id AND ses.vendor_id = a.vendor_id
               JOIN academic_programs p ON p.id = a.program_id AND p.vendor_id = a.vendor_id
               WHERE a.vendor_id = ? AND EXISTS (
                   SELECT 1 FROM academic_admin_scopes aas
                   WHERE aas.vendor_id = a.vendor_id AND LOWER(aas.username) = LOWER(?)
                     AND aas.academic_session_id = a.academic_session_id
                     AND aas.program_id = a.program_id
                     AND aas.year_of_study = a.year_of_study AND aas.is_active = 1)
               ORDER BY ses.start_date DESC, p.code, a.year_of_study, a.semester, a.subject_name""",
            (vendor_id, username),
        )
        if role == "branch_admin":
            cursor.execute(
                """SELECT a.id, a.faculty_username, a.academic_session_id, a.program_id,
                          a.year_of_study, a.semester, a.subject_name, a.assigned_by,
                          ses.code AS session_code, p.code AS program_code, p.name AS program_name
                   FROM academic_faculty_scope_assignments a
                   JOIN academic_sessions ses ON ses.id = a.academic_session_id AND ses.vendor_id = a.vendor_id
                   JOIN academic_programs p ON p.id = a.program_id AND p.vendor_id = a.vendor_id
                   WHERE a.vendor_id = ? AND EXISTS (
                       SELECT 1 FROM academic_branch_admin_scopes bas
                       WHERE bas.vendor_id = a.vendor_id AND LOWER(bas.username) = LOWER(?)
                         AND bas.academic_session_id = a.academic_session_id
                         AND bas.program_id = a.program_id AND bas.is_active = 1)
                   ORDER BY ses.start_date DESC, p.code, a.year_of_study, a.semester, a.subject_name""",
                (vendor_id, username),
            )
        scope_assignment_cols = ["id", "faculty_username", "academic_session_id", "program_id", "year_of_study", "semester", "subject_name", "assigned_by", "session_code", "program_code", "program_name"]
        scope_assignments = [_dict(row, scope_assignment_cols) for row in (cursor.fetchall() or [])]
    elif role in INSTITUTION_ADMIN_ROLES:
        cursor.execute(
            """SELECT a.id, a.faculty_username, a.academic_session_id, a.program_id,
                      a.year_of_study, a.semester, a.subject_name, a.assigned_by,
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name
               FROM academic_faculty_scope_assignments a
               JOIN academic_sessions ses ON ses.id = a.academic_session_id AND ses.vendor_id = a.vendor_id
               JOIN academic_programs p ON p.id = a.program_id AND p.vendor_id = a.vendor_id
               WHERE a.vendor_id = ?
               ORDER BY ses.start_date DESC, p.code, a.year_of_study,
                        a.semester, a.subject_name, a.faculty_username""",
            (vendor_id,),
        )
        scope_assignment_cols = ["id", "faculty_username", "academic_session_id", "program_id", "year_of_study", "semester", "subject_name", "assigned_by", "session_code", "program_code", "program_name"]
        scope_assignments = [_dict(row, scope_assignment_cols) for row in (cursor.fetchall() or [])]

    if role == "branch_admin":
        scoped_faculty = {
            str(item.get("faculty_username") or "").strip().lower()
            for item in scope_assignments
        }
        faculty = [
            item for item in faculty
            if str(item.get("username") or "").strip().lower() in scoped_faculty
        ]

    class_ids = [int(item["id"]) for item in classes]
    assignments = []
    practicals = []
    if class_ids:
        marks = ",".join("?" for _ in class_ids)
        cursor.execute(
            f"""SELECT a.id, a.faculty_username, a.class_id, a.subject_name, a.assigned_by,
                       c.label AS class_label, c.class_year, c.division, c.branch
                FROM faculty_academic_assignments a JOIN classes c ON c.id = a.class_id AND c.vendor_id = a.vendor_id
                WHERE a.vendor_id = ? AND a.class_id IN ({marks}) ORDER BY c.label, a.subject_name""",
            (vendor_id, *class_ids),
        )
        assignment_cols = ["id", "faculty_username", "class_id", "subject_name", "assigned_by", "class_label", "class_year", "division", "branch"]
        assignments = [_dict(row, assignment_cols) for row in (cursor.fetchall() or [])]
        cursor.execute(
            f"""SELECT p.id, p.class_id, p.name, p.subject_name, p.session_type,
                       p.faculty_username, p.room, p.status
                FROM academic_practicals p
                WHERE p.vendor_id = ? AND p.class_id IN ({marks}) AND p.status = 'ACTIVE'
                ORDER BY p.name, p.id""",
            (vendor_id, *class_ids),
        )
        practical_cols = [
            "id", "class_id", "name", "subject_name", "session_type",
            "faculty_username", "room", "status",
        ]
        practicals = [_dict(row, practical_cols) for row in (cursor.fetchall() or [])]
    class_ids = [int(item["id"]) for item in classes]
    timetable = []
    timetable_settings = []
    if class_ids:
        marks = ",".join("?" for _ in class_ids)
        cursor.execute(
            f"""SELECT t.id, t.class_id, t.faculty_username, t.subject_name, t.weekday,
                       t.period_number, t.start_time, t.end_time, t.room, c.label AS class_label
                FROM academic_timetable_entries t
                JOIN classes c ON c.id = t.class_id AND c.vendor_id = t.vendor_id
                WHERE t.vendor_id = ? AND t.class_id IN ({marks})
                ORDER BY t.weekday, t.period_number, c.label""",
            (vendor_id, *class_ids),
        )
        timetable_cols = ["id", "class_id", "faculty_username", "subject_name", "weekday", "period_number", "start_time", "end_time", "room", "class_label"]
        timetable = [_dict(row, timetable_cols) for row in (cursor.fetchall() or [])]
        cursor.execute(
            f"""SELECT class_id, day_start_time, day_end_time, teaching_weekdays
                FROM academic_timetable_settings
                WHERE vendor_id = ? AND class_id IN ({marks})""",
            (vendor_id, *class_ids),
        )
        setting_cols = ["class_id", "day_start_time", "day_end_time", "teaching_weekdays"]
        settings_by_class = {}
        for row in cursor.fetchall() or []:
            item = _dict(row, setting_cols)
            try:
                item["teaching_weekdays"] = _normalize_teaching_weekdays(item.get("teaching_weekdays"))
            except AcademicLifecycleError:
                item["teaching_weekdays"] = list(DEFAULT_TEACHING_WEEKDAYS)
            item["day_start_time"] = str(item.get("day_start_time") or DEFAULT_ACADEMIC_DAY_START)[:5]
            item["day_end_time"] = str(item.get("day_end_time") or DEFAULT_ACADEMIC_DAY_END)[:5]
            settings_by_class[int(item["class_id"])] = item
        timetable_settings = [
            settings_by_class.get(class_id, {
                "class_id": class_id,
                "day_start_time": DEFAULT_ACADEMIC_DAY_START,
                "day_end_time": DEFAULT_ACADEMIC_DAY_END,
                "teaching_weekdays": list(DEFAULT_TEACHING_WEEKDAYS),
            })
            for class_id in class_ids
        ]
    program_ids = {int(item["program_id"]) for item in classes if item.get("program_id") is not None}
    if role == "branch_admin":
        program_ids.update(
            int(item["program_id"])
            for item in branch_scopes
            if item.get("program_id") is not None
        )
    ensure_default_academic_event_types(conn, vendor_id, program_ids, username)
    event_types = []
    calendar_events = []
    if program_ids:
        marks = ",".join("?" for _ in program_ids)
        cursor.execute(
            f"""SELECT t.id, t.program_id, t.name, t.category, t.attendance_mode,
                       t.color, t.is_active, p.code AS program_code, p.name AS program_name
                FROM academic_event_types t JOIN academic_programs p ON p.id = t.program_id AND p.vendor_id = t.vendor_id
                WHERE t.vendor_id = ? AND t.program_id IN ({marks}) AND t.is_active = 1
                ORDER BY p.code, t.category, t.name""",
            (vendor_id, *sorted(program_ids)),
        )
        event_type_cols = ["id", "program_id", "name", "category", "attendance_mode", "color", "is_active", "program_code", "program_name"]
        event_types = [_dict(row, event_type_cols) for row in (cursor.fetchall() or [])]
        default_names = {item[0] for item in DEFAULT_ACADEMIC_EVENT_TYPES}
        for item in event_types:
            item["is_default"] = item.get("name") in default_names
    if class_ids:
        marks = ",".join("?" for _ in class_ids)
        cursor.execute(
            f"""SELECT e.id, e.class_id, e.event_type_id, e.event_date, e.period_number,
                       e.start_time, e.end_time, e.subject_name, e.faculty_username,
                       e.title, e.room, e.notes, t.name AS event_type_name,
                       t.category, t.attendance_mode, t.color, c.label AS class_label
                FROM academic_calendar_events e
                JOIN academic_event_types t ON t.id = e.event_type_id AND t.vendor_id = e.vendor_id
                JOIN classes c ON c.id = e.class_id AND c.vendor_id = e.vendor_id
                WHERE e.vendor_id = ? AND e.class_id IN ({marks})
                ORDER BY e.event_date DESC, COALESCE(e.period_number, 0), e.start_time""",
            (vendor_id, *class_ids),
        )
        event_cols = ["id", "class_id", "event_type_id", "event_date", "period_number", "start_time", "end_time", "subject_name", "faculty_username", "title", "room", "notes", "event_type_name", "category", "attendance_mode", "color", "class_label"]
        calendar_events = [_dict(row, event_cols) for row in (cursor.fetchall() or [])]
        for item in calendar_events:
            value = item.get("event_date")
            if hasattr(value, "isoformat"):
                item["event_date"] = value.isoformat()
    subjects = []
    scope_pairs = {
        (int(item["academic_session_id"]), int(item["program_id"]), int(item["year_of_study"]))
        for item in classes
        if item.get("academic_session_id") is not None
        and item.get("program_id") is not None
        and item.get("year_of_study") is not None
    }
    if role == "branch_admin":
        for item in branch_scopes:
            if item.get("academic_session_id") is None or item.get("program_id") is None:
                continue
            for year_of_study in range(1, max(1, int(item.get("duration_years") or 1)) + 1):
                scope_pairs.add((
                    int(item["academic_session_id"]),
                    int(item["program_id"]),
                    year_of_study,
                ))
    scope_pairs = sorted(scope_pairs)
    for session_id, program_id, year_of_study in scope_pairs:
        cursor.execute(
            """INSERT INTO academic_subjects (vendor_id, academic_session_id, program_id, year_of_study, semester, name, created_by)
               SELECT DISTINCT a.vendor_id, c.academic_session_id, c.program_id, c.year_of_study, c.semester, a.subject_name, a.assigned_by
               FROM faculty_academic_assignments a JOIN classes c ON c.id = a.class_id AND c.vendor_id = a.vendor_id
               WHERE a.vendor_id = ? AND c.academic_session_id = ? AND c.program_id = ? AND c.year_of_study = ?
               ON CONFLICT(vendor_id, academic_session_id, program_id, year_of_study, name) DO NOTHING""",
            (vendor_id, session_id, program_id, year_of_study),
        )
        cursor.execute(
            """SELECT s.id, s.academic_session_id, s.program_id, s.year_of_study, s.semester, s.name, p.code AS program_code
               FROM academic_subjects s JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND s.academic_session_id = ? AND s.program_id = ? AND s.year_of_study = ? AND s.is_active = 1
               ORDER BY s.name""",
            (vendor_id, session_id, program_id, year_of_study),
        )
        subject_cols = ["id", "academic_session_id", "program_id", "year_of_study", "semester", "name", "program_code"]
        subjects.extend(_dict(row, subject_cols) for row in (cursor.fetchall() or []))
    session_ids = {int(item["academic_session_id"]) for item in classes if item.get("academic_session_id") is not None}
    if role == "branch_admin":
        session_ids.update(
            int(item["academic_session_id"])
            for item in branch_scopes
            if item.get("academic_session_id") is not None
        )
    session_ids = sorted(session_ids)
    institution_holidays = []
    if role in INSTITUTION_ADMIN_ROLES:
        cursor.execute(
            """SELECT h.id, h.academic_session_id, h.name, h.holiday_date, h.notes, s.code AS session_code
               FROM academic_institution_holidays h
               JOIN academic_sessions s ON s.id = h.academic_session_id AND s.vendor_id = h.vendor_id
               WHERE h.vendor_id = ? ORDER BY h.holiday_date DESC, h.name""",
            (vendor_id,),
        )
    elif session_ids:
        marks = ",".join("?" for _ in session_ids)
        cursor.execute(
            f"""SELECT h.id, h.academic_session_id, h.name, h.holiday_date, h.notes, s.code AS session_code
                FROM academic_institution_holidays h
                JOIN academic_sessions s ON s.id = h.academic_session_id AND s.vendor_id = h.vendor_id
                WHERE h.vendor_id = ? AND h.academic_session_id IN ({marks})
                ORDER BY h.holiday_date DESC, h.name""",
            (vendor_id, *session_ids),
        )
    if role in INSTITUTION_ADMIN_ROLES or session_ids:
        holiday_cols = ["id", "academic_session_id", "name", "holiday_date", "notes", "session_code"]
        institution_holidays = [_dict(row, holiday_cols) for row in (cursor.fetchall() or [])]
        for item in institution_holidays:
            if hasattr(item.get("holiday_date"), "isoformat"):
                item["holiday_date"] = item["holiday_date"].isoformat()
    oversight = _build_academic_oversight(
        branch_scopes, scopes, classes, faculty, assignments, scope_assignments,
        timetable, subjects, admin_profiles,
    )
    try:
        cursor.execute(
            """SELECT username, COALESCE(NULLIF(login_email, ''), username) AS login_email,
                      contact_phone FROM system_users
                WHERE vendor_id = ? AND LOWER(role) IN ('branch_admin', 'year_admin')""",
            (vendor_id,),
        )
        admin_rows = cursor.fetchall() or []
        admin_contacts = {
            str(row[1]).strip().lower(): (row[2] or "")
            for row in admin_rows
        }
    except Exception:
        # Isolated legacy test databases may not yet include this optional field.
        try:
            cursor.execute(
                """SELECT username, username, contact_phone FROM system_users
                    WHERE vendor_id = ? AND LOWER(role) IN ('branch_admin', 'year_admin')""",
                (vendor_id,),
            )
            admin_contacts = {
                str(row[1]).strip().lower(): (row[2] or "")
                for row in (cursor.fetchall() or [])
            }
        except Exception:
            admin_contacts = {}
    try:
        cursor.execute(
            """SELECT username, COALESCE(NULLIF(login_email, ''), username)
                 FROM system_users WHERE vendor_id = ?""",
            (vendor_id,),
        )
    except Exception:
        cursor.execute("SELECT username, username FROM system_users WHERE vendor_id = ?", (vendor_id,))
    public_emails = {
        str(row[0]).strip().lower(): str(row[1]).strip().lower()
        for row in (cursor.fetchall() or [])
    }

    def expose_login_emails(value):
        if isinstance(value, list):
            return [expose_login_emails(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, item in value.items():
            if key in {"username", "faculty", "faculty_username", "invigilator_username"} and item:
                result[key] = public_emails.get(str(item).strip().lower(), item)
            else:
                result[key] = expose_login_emails(item)
        return result

    conn.commit()
    return {
        "scopes": expose_login_emails(scopes),
        "branch_scopes": expose_login_emails(branch_scopes),
        "classes": expose_login_emails(classes),
        "faculty": expose_login_emails(faculty),
        "assignments": expose_login_emails(assignments),
        "scope_assignments": expose_login_emails(scope_assignments),
        "practicals": expose_login_emails(practicals),
        "timetable": expose_login_emails(timetable), "timetable_settings": timetable_settings,
        "event_types": event_types, "calendar_events": expose_login_emails(calendar_events),
        "subjects": subjects, "institution_holidays": institution_holidays,
        "oversight": expose_login_emails(oversight), "admin_contacts": admin_contacts,
    }


def assign_faculty(conn, vendor_id, actor, actor_role, payload):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    email = str(payload.get("faculty_username") or "").strip().lower()
    subject = " ".join(str(payload.get("subject_name") or "").strip().split())
    if not email or not subject or len(subject) > 150:
        raise AcademicLifecycleError("Faculty email and a subject up to 150 characters are required")
    account_key = find_tenant_account_key(conn, vendor_id, email)
    if not account_key:
        raise AcademicLifecycleError("Registered faculty or academic administrator account not found", "FACULTY_NOT_FOUND", 404)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM system_users
           WHERE LOWER(username) = LOWER(?) AND vendor_id = ?
             AND LOWER(role) IN
                 ('faculty', 'branch_admin', 'year_admin', 'vendor_admin', 'admin', 'owner')""",
        (account_key, vendor_id),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("Registered faculty or academic administrator account not found", "FACULTY_NOT_FOUND", 404)
    email = account_key
    if payload.get("class_id") in (None, ""):
        try:
            session_id = int(payload.get("academic_session_id"))
            program_id = int(payload.get("program_id"))
            year_of_study = int(payload.get("year_of_study"))
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Session, branch and year are required") from exc
        if not _session_program_year_in_actor_scope(
            conn, vendor_id, actor, actor_role, session_id, program_id, year_of_study,
        ):
            raise AcademicLifecycleError("This session, branch and year are outside your assigned scope", "FORBIDDEN", 403)
        cursor.execute(
            "SELECT duration_years, structure, semesters_per_year FROM academic_programs WHERE id = ? AND vendor_id = ? AND is_active = 1",
            (program_id, vendor_id),
        )
        program = cursor.fetchone()
        if not program or year_of_study < 1 or year_of_study > int(program[0]):
            raise AcademicLifecycleError("Select a valid year for this branch")
        semester = None
        if str(program[1]).upper() == "SEMESTER" and payload.get("semester") not in (None, ""):
            try:
                semester = int(payload.get("semester"))
            except (TypeError, ValueError) as exc:
                raise AcademicLifecycleError("Select a valid semester for this assignment") from exc
            first_semester = ((year_of_study - 1) * int(program[2])) + 1
            last_semester = year_of_study * int(program[2])
            if semester < first_semester or semester > last_semester:
                raise AcademicLifecycleError(f"Semester must be between {first_semester} and {last_semester} for Year {year_of_study}")
        cursor.execute(
            """SELECT 1 FROM academic_subjects
               WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ? AND year_of_study = ?
                 AND (semester IS NULL OR semester = ?) AND LOWER(name) = LOWER(?) AND is_active = 1 LIMIT 1""",
            (vendor_id, session_id, program_id, year_of_study, semester, subject),
        )
        if not cursor.fetchone():
            raise AcademicLifecycleError("Create this subject for the selected year and optional semester before assigning faculty", "SUBJECT_NOT_FOUND", 404)
        cursor.execute(
            """INSERT INTO academic_faculty_scope_assignments
               (vendor_id, faculty_username, academic_session_id, program_id, year_of_study,
                semester, subject_name, assigned_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT DO NOTHING""",
            (vendor_id, email, session_id, program_id, year_of_study, semester, subject, actor),
        )
        _ensure_faculty_scope_classes(conn, vendor_id, email)
        cursor.execute(
            """INSERT INTO faculty_academic_assignments
               (vendor_id, faculty_username, class_id, subject_name, assigned_by)
               SELECT ?, ?, c.id, ?, ? FROM classes c
               WHERE c.vendor_id = ? AND c.academic_session_id = ? AND c.program_id = ?
                 AND c.year_of_study = ? AND (? IS NULL OR c.semester = ?)
               ON CONFLICT(vendor_id, faculty_username, class_id, subject_name) DO NOTHING""",
            (vendor_id, email, subject, actor, vendor_id, session_id, program_id,
             year_of_study, semester, semester),
        )
        return
    try:
        class_id = int(payload.get("class_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("A valid class is required") from exc
    cursor.execute("SELECT mapped_subjects, academic_session_id, program_id, year_of_study FROM classes WHERE id = ? AND vendor_id = ?", (class_id, vendor_id))
    class_row = cursor.fetchone()
    if not class_row:
        raise AcademicLifecycleError("Class not found", "CLASS_NOT_FOUND", 404)
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your assigned academic year", "FORBIDDEN", 403)
    cursor.execute(
        """SELECT 1 FROM academic_subjects
           WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ? AND year_of_study = ?
             AND LOWER(name) = LOWER(?) AND is_active = 1 LIMIT 1""",
        (vendor_id, class_row[1], class_row[2], class_row[3], subject),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("Create this subject for the selected branch and year before assigning faculty", "SUBJECT_NOT_FOUND", 404)
    cursor.execute(
        """INSERT INTO faculty_academic_assignments
           (vendor_id, faculty_username, class_id, subject_name, assigned_by)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(vendor_id, faculty_username, class_id, subject_name) DO NOTHING""",
        (vendor_id, email, class_id, subject, actor),
    )
    try:
        mapped = json.loads(class_row[0] or "[]")
    except (TypeError, ValueError):
        mapped = []
    if not any(str(item.get("faculty", "")).lower() == email and str(item.get("subject", "")).lower() == subject.lower() for item in mapped if isinstance(item, dict)):
        mapped.append({"subject": subject, "faculty": email})
        cursor.execute(
            "UPDATE classes SET mapped_subjects = ? WHERE id = ? AND vendor_id = ?",
            (json.dumps(mapped), class_id, vendor_id),
        )


def sync_class_faculty_assignments(conn, vendor_id, class_id, mapped_subjects, actor):
    """Keep the normalized assignment table aligned with the legacy class JSON."""
    if not isinstance(mapped_subjects, list):
        raise AcademicLifecycleError("mapped_subjects must be a list")
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM classes WHERE id = ? AND vendor_id = ?", (class_id, vendor_id))
    if not cursor.fetchone():
        raise AcademicLifecycleError("Class not found", "CLASS_NOT_FOUND", 404)
    cursor.execute("SELECT 1 FROM academic_calendar_events WHERE vendor_id = ? AND class_id = ? LIMIT 1", (vendor_id, class_id))
    if cursor.fetchone():
        raise AcademicLifecycleError(
            "Delete this class's scheduled calendar events before replacing its faculty mappings",
            "FACULTY_ASSIGNMENT_IN_USE", 409,
        )
    cursor.execute("DELETE FROM academic_timetable_entries WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
    cursor.execute("DELETE FROM faculty_academic_assignments WHERE vendor_id = ? AND class_id = ?", (vendor_id, class_id))
    seen = set()
    for item in mapped_subjects:
        if not isinstance(item, dict):
            continue
        faculty = str(item.get("faculty") or "").strip().lower()
        subject = " ".join(str(item.get("subject") or "").strip().split())
        key = (faculty, subject.lower())
        if not faculty or not subject or len(subject) > 150 or key in seen:
            continue
        try:
            cursor.execute(
                """SELECT username FROM system_users
                   WHERE vendor_id = ?
                     AND (LOWER(username) = LOWER(?) OR LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?))
                     AND LOWER(role) IN
                         ('faculty', 'branch_admin', 'year_admin', 'vendor_admin',
                          'admin', 'owner', 'hod', 'staff', 'warden')
                   LIMIT 1""",
                (vendor_id, faculty, faculty),
            )
            found = cursor.fetchone()
        except Exception:
            cursor.execute(
                """SELECT username FROM system_users
                   WHERE LOWER(username) = LOWER(?) AND vendor_id = ?
                     AND LOWER(role) IN
                         ('faculty', 'branch_admin', 'year_admin', 'vendor_admin',
                          'admin', 'owner', 'hod', 'staff', 'warden')
                   LIMIT 1""",
                (faculty, vendor_id),
            )
            found = cursor.fetchone()
        if not found:
            continue
        resolved_faculty = str(found["username"] if hasattr(found, "keys") else found[0] or faculty).strip().lower()
        cursor.execute(
            """INSERT INTO faculty_academic_assignments
               (vendor_id, faculty_username, class_id, subject_name, assigned_by)
               VALUES (?, ?, ?, ?, ?)""",
            (vendor_id, resolved_faculty, class_id, subject, actor),
        )
        seen.add(key)


def remove_faculty_assignment(conn, vendor_id, actor, actor_role, assignment_id):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT faculty_username, class_id, subject_name FROM faculty_academic_assignments WHERE id = ? AND vendor_id = ?",
        (assignment_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Faculty assignment not found", "ASSIGNMENT_NOT_FOUND", 404)
    faculty, class_id, subject = row[0], int(row[1]), row[2]
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your assigned academic year", "FORBIDDEN", 403)
    cursor.execute(
        """SELECT 1 FROM academic_calendar_events
           WHERE vendor_id = ? AND class_id = ? AND LOWER(faculty_username) = LOWER(?)
             AND LOWER(subject_name) = LOWER(?) LIMIT 1""",
        (vendor_id, class_id, faculty, subject),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError(
            "Delete this faculty member's scheduled calendar events before removing the assignment",
            "FACULTY_ASSIGNMENT_IN_USE", 409,
        )
    cursor.execute(
        """DELETE FROM academic_timetable_entries
           WHERE vendor_id = ? AND class_id = ? AND LOWER(faculty_username) = LOWER(?)
             AND LOWER(subject_name) = LOWER(?)""",
        (vendor_id, class_id, faculty, subject),
    )
    cursor.execute("DELETE FROM faculty_academic_assignments WHERE id = ? AND vendor_id = ?", (assignment_id, vendor_id))
    cursor.execute("SELECT mapped_subjects FROM classes WHERE id = ? AND vendor_id = ?", (class_id, vendor_id))
    class_row = cursor.fetchone()
    if class_row:
        try:
            mapped = json.loads(class_row[0] or "[]")
        except (TypeError, ValueError):
            mapped = []
        mapped = [item for item in mapped if not (
            isinstance(item, dict) and str(item.get("faculty", "")).lower() == str(faculty).lower()
            and str(item.get("subject", "")).lower() == str(subject).lower()
        )]
        cursor.execute("UPDATE classes SET mapped_subjects = ? WHERE id = ? AND vendor_id = ?", (json.dumps(mapped), class_id, vendor_id))


def remove_faculty_scope_assignment(conn, vendor_id, actor, actor_role, assignment_id):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT faculty_username, academic_session_id, program_id, year_of_study,
                  semester, subject_name
           FROM academic_faculty_scope_assignments WHERE id = ? AND vendor_id = ?""",
        (assignment_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Faculty assignment not found", "ASSIGNMENT_NOT_FOUND", 404)
    faculty, session_id, program_id, year_of_study, semester, subject = row
    if not _session_program_year_in_actor_scope(
        conn, vendor_id, actor, actor_role,
        int(session_id), int(program_id), int(year_of_study),
    ):
        raise AcademicLifecycleError("This assignment is outside your assigned academic year", "FORBIDDEN", 403)
    cursor.execute(
        """SELECT 1 FROM academic_timetable_entries t JOIN classes c ON c.id = t.class_id AND c.vendor_id = t.vendor_id
           WHERE t.vendor_id = ? AND c.academic_session_id = ? AND c.program_id = ? AND c.year_of_study = ?
             AND (? IS NULL OR c.semester = ?) AND LOWER(t.faculty_username) = LOWER(?)
             AND LOWER(t.subject_name) = LOWER(?) LIMIT 1""",
        (vendor_id, session_id, program_id, year_of_study, semester, semester, faculty, subject),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("Delete this faculty member's timetable entries before removing the assignment", "FACULTY_ASSIGNMENT_IN_USE", 409)
    cursor.execute(
        """SELECT 1 FROM academic_calendar_events e JOIN classes c ON c.id = e.class_id AND c.vendor_id = e.vendor_id
           WHERE e.vendor_id = ? AND c.academic_session_id = ? AND c.program_id = ? AND c.year_of_study = ?
             AND (? IS NULL OR c.semester = ?) AND LOWER(e.faculty_username) = LOWER(?)
             AND LOWER(e.subject_name) = LOWER(?) LIMIT 1""",
        (vendor_id, session_id, program_id, year_of_study, semester, semester, faculty, subject),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("Delete this faculty member's scheduled events before removing the assignment", "FACULTY_ASSIGNMENT_IN_USE", 409)
    cursor.execute(
        """DELETE FROM faculty_academic_assignments
           WHERE vendor_id = ? AND LOWER(faculty_username) = LOWER(?) AND LOWER(subject_name) = LOWER(?)
             AND class_id IN (SELECT id FROM classes WHERE vendor_id = ? AND academic_session_id = ?
                 AND program_id = ? AND year_of_study = ? AND (? IS NULL OR semester = ?))""",
        (vendor_id, faculty, subject, vendor_id, session_id, program_id, year_of_study, semester, semester),
    )
    cursor.execute("DELETE FROM academic_faculty_scope_assignments WHERE id = ? AND vendor_id = ?", (assignment_id, vendor_id))


def _normalize_timetable_time(value, label):
    raw_value = str(value or "").strip()
    if not raw_value:
        raise AcademicLifecycleError(f"{label} is required")
    try:
        parsed = time.fromisoformat(raw_value)
    except ValueError as exc:
        raise AcademicLifecycleError(f"{label} must be a valid time") from exc
    if parsed.second or parsed.microsecond or parsed.tzinfo is not None:
        raise AcademicLifecycleError(f"{label} must use local hours and minutes")
    return parsed.strftime("%H:%M")


def _normalize_teaching_weekdays(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Teaching days must be a list of weekdays") from exc
    if not isinstance(value, (list, tuple, set)):
        raise AcademicLifecycleError("Teaching days must be a list of weekdays")
    try:
        weekdays = sorted({int(day) for day in value})
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Teaching days must contain weekday numbers from 1 to 7") from exc
    if not weekdays or any(day < 1 or day > 7 for day in weekdays):
        raise AcademicLifecycleError("Select at least one teaching day from Monday to Sunday")
    return weekdays


def _timetable_settings_for_class(cursor, vendor_id, class_id):
    cursor.execute(
        """SELECT day_start_time, day_end_time, teaching_weekdays
           FROM academic_timetable_settings
           WHERE vendor_id = ? AND class_id = ?""",
        (vendor_id, class_id),
    )
    row = cursor.fetchone()
    if not row:
        return {
            "class_id": int(class_id),
            "day_start_time": DEFAULT_ACADEMIC_DAY_START,
            "day_end_time": DEFAULT_ACADEMIC_DAY_END,
            "teaching_weekdays": list(DEFAULT_TEACHING_WEEKDAYS),
        }
    item = _dict(row, ["day_start_time", "day_end_time", "teaching_weekdays"])
    try:
        teaching_weekdays = _normalize_teaching_weekdays(item.get("teaching_weekdays"))
    except AcademicLifecycleError:
        teaching_weekdays = list(DEFAULT_TEACHING_WEEKDAYS)
    return {
        "class_id": int(class_id),
        "day_start_time": str(item.get("day_start_time") or DEFAULT_ACADEMIC_DAY_START)[:5],
        "day_end_time": str(item.get("day_end_time") or DEFAULT_ACADEMIC_DAY_END)[:5],
        "teaching_weekdays": teaching_weekdays,
    }


def save_timetable_settings(conn, vendor_id, actor, actor_role, payload):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Academic day settings payload must be an object")
    try:
        class_id = int(payload.get("class_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Select a valid class") from exc
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your assigned academic year", "FORBIDDEN", 403)
    day_start = _normalize_timetable_time(payload.get("day_start_time"), "Academic day start time")
    day_end = _normalize_timetable_time(payload.get("day_end_time"), "Academic day end time")
    if day_start >= day_end:
        raise AcademicLifecycleError(
            "Academic day end time must be later than its start time",
            "INVALID_ACADEMIC_DAY_TIME",
            400,
        )
    teaching_weekdays = _normalize_teaching_weekdays(payload.get("teaching_weekdays"))
    cursor = conn.cursor()
    cursor.execute(
        """SELECT weekday, start_time, end_time
           FROM academic_timetable_entries
           WHERE vendor_id = ? AND class_id = ?""",
        (vendor_id, class_id),
    )
    incompatible = []
    for row in cursor.fetchall() or []:
        item = _dict(row, ["weekday", "start_time", "end_time"])
        if (
            int(item["weekday"]) not in teaching_weekdays
            or str(item.get("start_time") or "")[:5] < day_start
            or str(item.get("end_time") or "")[:5] > day_end
        ):
            incompatible.append(item)
    if incompatible:
        raise AcademicLifecycleError(
            "Move or remove lectures outside the new academic day before saving these settings",
            "ACADEMIC_DAY_HAS_CONFLICTS",
            409,
        )
    cursor.execute(
        """INSERT INTO academic_timetable_settings
           (vendor_id, class_id, day_start_time, day_end_time, teaching_weekdays, created_by)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(vendor_id, class_id) DO UPDATE SET
             day_start_time = excluded.day_start_time,
             day_end_time = excluded.day_end_time,
             teaching_weekdays = excluded.teaching_weekdays,
             updated_at = CURRENT_TIMESTAMP""",
        (vendor_id, class_id, day_start, day_end, json.dumps(teaching_weekdays), actor),
    )
    return {
        "class_id": class_id,
        "day_start_time": day_start,
        "day_end_time": day_end,
        "teaching_weekdays": teaching_weekdays,
    }


def save_timetable_entry(conn, vendor_id, actor, actor_role, payload):
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Timetable payload must be an object")
    try:
        class_id = int(payload.get("class_id"))
        weekday = int(payload.get("weekday"))
        period_number = int(payload.get("period_number"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Class, weekday and period number are required") from exc
    if weekday < 1 or weekday > 7 or period_number < 1 or period_number > 20:
        raise AcademicLifecycleError("Weekday must be 1-7 and period must be 1-20")
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your assigned academic year", "FORBIDDEN", 403)
    faculty = str(payload.get("faculty_username") or "").strip().lower()
    subject = " ".join(str(payload.get("subject_name") or "").strip().split())[:150]
    start_time = _normalize_timetable_time(payload.get("start_time"), "Start time")
    end_time = _normalize_timetable_time(payload.get("end_time"), "End time")
    room = str(payload.get("room") or "").strip()[:80] or None
    practical_id = payload.get("practical_id")
    cursor = conn.cursor()
    if practical_id not in (None, ""):
        try:
            practical_id = int(practical_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Select a valid practical") from exc
        cursor.execute(
            """SELECT faculty_username, subject_name, room
               FROM academic_practicals
               WHERE id = ? AND vendor_id = ? AND class_id = ? AND status = 'ACTIVE'""",
            (practical_id, vendor_id, class_id),
        )
        practical = cursor.fetchone()
        if not practical:
            raise AcademicLifecycleError(
                "Select an active practical configured for this class",
                "PRACTICAL_NOT_AVAILABLE",
                409,
            )
        faculty = str(practical[0] or "").strip().lower()
        subject = " ".join(str(practical[1] or "").strip().split())[:150]
        room = room or (str(practical[2] or "").strip()[:80] or None)
        if not faculty:
            raise AcademicLifecycleError(
                "Assign a faculty member to this practical before scheduling it",
                "PRACTICAL_FACULTY_REQUIRED",
                409,
            )
    if not faculty or not subject:
        raise AcademicLifecycleError("Faculty and subject are required")
    faculty = find_tenant_account_key(conn, vendor_id, faculty) or faculty
    if start_time >= end_time:
        raise AcademicLifecycleError("End time must be later than start time", "INVALID_TIMETABLE_TIME", 400)
    timetable_settings = _timetable_settings_for_class(cursor, vendor_id, class_id)
    if weekday not in timetable_settings["teaching_weekdays"]:
        raise AcademicLifecycleError(
            "The selected weekday is not enabled as a teaching day for this class",
            "TIMETABLE_DAY_DISABLED",
            409,
        )
    if start_time < timetable_settings["day_start_time"] or end_time > timetable_settings["day_end_time"]:
        raise AcademicLifecycleError(
            f"Lecture time must be within {timetable_settings['day_start_time']} and {timetable_settings['day_end_time']}",
            "TIMETABLE_OUTSIDE_ACADEMIC_DAY",
            409,
        )
    if practical_id in (None, ""):
        cursor.execute(
            """SELECT 1 FROM faculty_academic_assignments
               WHERE vendor_id = ? AND class_id = ? AND LOWER(faculty_username) = LOWER(?)
                 AND LOWER(subject_name) = LOWER(?)""",
            (vendor_id, class_id, faculty, subject),
        )
        if not cursor.fetchone():
            raise AcademicLifecycleError("Assign this faculty member to the class and subject first", "FACULTY_ASSIGNMENT_REQUIRED", 409)
    raw_entry_id = payload.get("id")
    entry_id = None
    if raw_entry_id not in (None, ""):
        try:
            entry_id = int(raw_entry_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Invalid timetable entry") from exc
        cursor.execute(
            "SELECT class_id FROM academic_timetable_entries WHERE id = ? AND vendor_id = ?",
            (entry_id, vendor_id),
        )
        existing_entry = cursor.fetchone()
        if not existing_entry:
            raise AcademicLifecycleError("Timetable entry not found", "TIMETABLE_NOT_FOUND", 404)
        if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, int(existing_entry[0])):
            raise AcademicLifecycleError("This timetable entry is outside your assigned academic year", "FORBIDDEN", 403)

    # Serialize scheduling for a tenant and weekday on PostgreSQL. This closes the
    # check-then-insert race where two requests could otherwise create overlaps.
    if _is_pg(conn):
        cursor.execute(
            "SELECT pg_advisory_xact_lock(?, ?)",
            (int(vendor_id) % 2147483647, weekday),
        )
    cursor.execute(
        """SELECT id FROM academic_timetable_entries
           WHERE vendor_id = ? AND class_id = ? AND weekday = ? AND period_number = ?
             AND id <> ? LIMIT 1""",
        (vendor_id, class_id, weekday, period_number, entry_id or -1),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("This class already has a timetable entry for that day and period", "TIMETABLE_CONFLICT", 409)

    cursor.execute(
        """SELECT t.id, t.class_id, t.faculty_username, t.subject_name,
                  t.start_time, t.end_time, t.room, c.label
           FROM academic_timetable_entries t
           JOIN classes c ON c.id = t.class_id AND c.vendor_id = t.vendor_id
           WHERE t.vendor_id = ? AND t.weekday = ? AND t.id <> ?
             AND t.start_time IS NOT NULL AND t.end_time IS NOT NULL
             AND t.start_time < ? AND t.end_time > ?
             AND (
               t.class_id = ?
               OR LOWER(t.faculty_username) = LOWER(?)
               OR (? IS NOT NULL AND LOWER(TRIM(t.room)) = LOWER(TRIM(?)))
             )
           ORDER BY t.start_time, t.id LIMIT 1""",
        (vendor_id, weekday, entry_id or -1, end_time, start_time, class_id, faculty, room, room),
    )
    conflict = cursor.fetchone()
    if conflict:
        conflict_class_id = int(conflict[1])
        conflict_faculty = str(conflict[2] or "")
        conflict_room = str(conflict[6] or "")
        conflict_label = str(conflict[7] or "the scheduled class")
        conflict_window = f"{conflict[4]}-{conflict[5]}"
        if conflict_class_id == class_id:
            message = f"This class already has {conflict[3]} scheduled at {conflict_window}"
        elif conflict_faculty.lower() == faculty.lower():
            message = f"This faculty member is already teaching {conflict_label} at {conflict_window}"
        else:
            message = f"{conflict_room or room} is already occupied by {conflict_label} at {conflict_window}"
        raise AcademicLifecycleError(message, "TIMETABLE_TIME_CONFLICT", 409)

    if entry_id is not None:
        cursor.execute(
            """UPDATE academic_timetable_entries SET class_id = ?, faculty_username = ?,
                      subject_name = ?, practical_id = ?, weekday = ?, period_number = ?, start_time = ?,
                      end_time = ?, room = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ?""",
            (class_id, faculty, subject, practical_id, weekday, period_number, start_time, end_time, room, entry_id, vendor_id),
        )
        if cursor.rowcount != 1:
            raise AcademicLifecycleError("Timetable entry not found", "TIMETABLE_NOT_FOUND", 404)
        return entry_id
    cursor.execute(
        """INSERT INTO academic_timetable_entries
           (vendor_id, class_id, faculty_username, subject_name, practical_id, weekday, period_number,
            start_time, end_time, room, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (vendor_id, class_id, faculty, subject, practical_id, weekday, period_number, start_time, end_time, room, actor),
    )
    return cursor.lastrowid


def delete_timetable_entry(conn, vendor_id, actor, actor_role, entry_id):
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT class_id FROM academic_timetable_entries WHERE id = ? AND vendor_id = ?",
        (entry_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Timetable entry not found", "TIMETABLE_NOT_FOUND", 404)
    class_id = int(row[0])
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your assigned academic year", "FORBIDDEN", 403)
    cursor.execute("DELETE FROM academic_timetable_entries WHERE id = ? AND vendor_id = ?", (entry_id, vendor_id))


def save_academic_calendar_event(conn, vendor_id, actor, actor_role, payload):
    ensure_academic_access_tables(conn)
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Academic calendar event payload must be an object")
    try:
        class_id = int(payload.get("class_id"))
        event_type_id = int(payload.get("event_type_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Class and event type are required") from exc
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your academic scope", "FORBIDDEN", 403)
    raw_date = str(payload.get("event_date") or "").strip()
    try:
        event_date = date.fromisoformat(raw_date)
    except ValueError as exc:
        raise AcademicLifecycleError("A valid event date is required") from exc
    cursor = conn.cursor()
    cursor.execute(
        """SELECT t.category, t.attendance_mode, t.program_id, t.name, c.program_id,
                  s.start_date, s.end_date
           FROM academic_event_types t JOIN classes c ON c.id = ? AND c.vendor_id = t.vendor_id
           JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
           WHERE t.id = ? AND t.vendor_id = ? AND t.is_active = 1""",
        (class_id, event_type_id, vendor_id),
    )
    type_row = cursor.fetchone()
    if not type_row:
        raise AcademicLifecycleError("Event type not found", "EVENT_TYPE_NOT_FOUND", 404)
    category, attendance_mode = str(type_row[0]), str(type_row[1])
    if int(type_row[2]) != int(type_row[4]):
        raise AcademicLifecycleError("The event type belongs to a different branch", "EVENT_TYPE_SCOPE_MISMATCH", 409)
    session_start = date.fromisoformat(str(type_row[5])[:10])
    session_end = date.fromisoformat(str(type_row[6])[:10])
    if event_date < session_start or event_date > session_end:
        raise AcademicLifecycleError("Event date must be inside the class academic session", "EVENT_DATE_OUTSIDE_SESSION", 409)
    period_raw = payload.get("period_number")
    period_number = None
    if period_raw not in (None, ""):
        try:
            period_number = int(period_raw)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Period number must be between 1 and 20") from exc
        if period_number < 1 or period_number > 20:
            raise AcademicLifecycleError("Period number must be between 1 and 20")
    if category in {"LECTURE", "EXAM"} and period_number is None:
        raise AcademicLifecycleError("A period is required for lectures and exams")
    subject = " ".join(str(payload.get("subject_name") or "").strip().split())[:150] or None
    faculty = str(payload.get("faculty_username") or "").strip().lower() or None
    if attendance_mode != "DISABLED":
        if not subject or not faculty:
            raise AcademicLifecycleError("An assigned faculty member and subject are required when attendance is enabled")
        faculty = find_tenant_account_key(conn, vendor_id, faculty) or faculty
        cursor.execute(
            """SELECT 1 FROM faculty_academic_assignments
               WHERE vendor_id = ? AND class_id = ? AND LOWER(faculty_username) = LOWER(?)
                 AND LOWER(subject_name) = LOWER(?)""",
            (vendor_id, class_id, faculty, subject),
        )
        if not cursor.fetchone():
            raise AcademicLifecycleError("Assign this faculty member to the class and subject first", "FACULTY_ASSIGNMENT_REQUIRED", 409)
    else:
        subject = None
        faculty = None
    start_time = str(payload.get("start_time") or "").strip()[:8] or None
    end_time = str(payload.get("end_time") or "").strip()[:8] or None
    try:
        parsed_start = time.fromisoformat(start_time) if start_time else None
        parsed_end = time.fromisoformat(end_time) if end_time else None
    except ValueError as exc:
        raise AcademicLifecycleError("Start and end time must be valid times") from exc
    if category in {"LECTURE", "EXAM"} and (not start_time or not end_time):
        raise AcademicLifecycleError("Start and end time are required for lectures and exams")
    if parsed_start and parsed_end and parsed_start >= parsed_end:
        raise AcademicLifecycleError("End time must be after start time")
    title = " ".join(str(payload.get("title") or type_row[3]).strip().split())[:150]
    room = " ".join(str(payload.get("room") or "").strip().split())[:80] or None
    notes = str(payload.get("notes") or "").strip()[:500] or None
    entry_id = payload.get("id")
    parsed_id = int(entry_id) if str(entry_id or "").isdigit() else None
    cursor.execute(
        """SELECT 1 FROM academic_calendar_events
           WHERE vendor_id = ? AND class_id = ? AND event_date = ?
             AND (? IS NULL OR period_number IS NULL OR period_number = ?)
             AND (? IS NULL OR id <> ?) LIMIT 1""",
        (vendor_id, class_id, event_date.isoformat(), period_number, period_number, parsed_id, parsed_id),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("This class already has an event for the selected date and period", "ACADEMIC_EVENT_CONFLICT", 409)
    if entry_id not in (None, ""):
        if parsed_id is None:
            raise AcademicLifecycleError("Invalid academic calendar event")
        cursor.execute(
            """UPDATE academic_calendar_events SET event_type_id = ?, event_date = ?,
                      period_number = ?, start_time = ?, end_time = ?, subject_name = ?,
                      faculty_username = ?, title = ?, room = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ? AND class_id = ?""",
            (event_type_id, event_date.isoformat(), period_number, start_time, end_time,
             subject, faculty, title, room, notes, parsed_id, vendor_id, class_id),
        )
        if cursor.rowcount != 1:
            raise AcademicLifecycleError("Academic calendar event not found", "ACADEMIC_EVENT_NOT_FOUND", 404)
        return parsed_id
    try:
        cursor.execute(
            """INSERT INTO academic_calendar_events
               (vendor_id, class_id, event_type_id, event_date, period_number,
                start_time, end_time, subject_name, faculty_username, title, room, notes, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, class_id, event_type_id, event_date.isoformat(), period_number,
             start_time, end_time, subject, faculty, title, room, notes, actor),
        )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise AcademicLifecycleError("This class already has an event for the selected date and period", "ACADEMIC_EVENT_CONFLICT", 409) from exc
        raise
    return cursor.lastrowid


def delete_academic_calendar_event(conn, vendor_id, actor, actor_role, event_id):
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute("SELECT class_id FROM academic_calendar_events WHERE id = ? AND vendor_id = ?", (event_id, vendor_id))
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Academic calendar event not found", "ACADEMIC_EVENT_NOT_FOUND", 404)
    if not _class_in_actor_scope(conn, vendor_id, actor, actor_role, int(row[0])):
        raise AcademicLifecycleError("This event is outside your academic scope", "FORBIDDEN", 403)
    cursor.execute("SELECT 1 FROM lectures WHERE vendor_id = ? AND academic_calendar_event_id = ? LIMIT 1", (vendor_id, event_id))
    if cursor.fetchone():
        raise AcademicLifecycleError("Attendance already exists for this scheduled event", "ACADEMIC_EVENT_IN_USE", 409)
    cursor.execute("DELETE FROM academic_calendar_events WHERE id = ? AND vendor_id = ?", (event_id, vendor_id))


def list_resolved_academic_schedule(
    conn, vendor_id, username, role, schedule_date, class_id=None, *, assigned_to_me=False,
):
    ensure_academic_access_tables(conn)
    try:
        resolved_date = date.fromisoformat(str(schedule_date)[:10])
    except ValueError as exc:
        raise AcademicLifecycleError("A valid schedule date is required") from exc
    cursor = conn.cursor()
    assigned_to_me = bool(assigned_to_me)
    if class_id in (None, "") and not assigned_to_me:
        raise AcademicLifecycleError("A class is required to view the resolved schedule")
    if assigned_to_me and str(role or "").lower() not in FACULTY_CAPABLE_ROLES:
        raise AcademicLifecycleError("A faculty assignment is required", "FORBIDDEN", 403)
    faculty_view = str(role or "").lower() == "faculty" or assigned_to_me
    params = [vendor_id, resolved_date.isoformat()]
    class_filter = ""
    if class_id not in (None, ""):
        try:
            class_id = int(class_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Invalid class") from exc
        if not _class_in_actor_scope(conn, vendor_id, username, role, class_id) and role != "faculty":
            raise AcademicLifecycleError("This class is outside your academic scope", "FORBIDDEN", 403)
        if faculty_view:
            cursor.execute(
                """SELECT 1 FROM faculty_academic_assignments
                   WHERE vendor_id = ? AND class_id = ? AND LOWER(faculty_username) = LOWER(?)
                   UNION ALL
                   SELECT 1 FROM academic_practicals
                   WHERE vendor_id = ? AND class_id = ? AND status = 'ACTIVE'
                     AND LOWER(faculty_username) = LOWER(?) LIMIT 1""",
                (vendor_id, class_id, username, vendor_id, class_id, username),
            )
            if not cursor.fetchone():
                raise AcademicLifecycleError("This class is outside your faculty assignment", "FORBIDDEN", 403)
        cursor.execute(
            """SELECT h.id, h.name, h.notes, c.label, c.class_year, c.division, c.branch
               FROM classes c JOIN academic_institution_holidays h
                 ON h.vendor_id = c.vendor_id AND h.academic_session_id = c.academic_session_id
               WHERE c.id = ? AND c.vendor_id = ? AND h.holiday_date = ? LIMIT 1""",
            (class_id, vendor_id, resolved_date.isoformat()),
        )
        holiday = cursor.fetchone()
        if holiday:
            holiday_columns = ["id", "title", "notes", "class_label", "class_year", "division", "branch"]
            item = _dict(holiday, holiday_columns)
            return [{
                **item, "class_id": class_id, "event_date": resolved_date.isoformat(),
                "period_number": None, "start_time": None, "end_time": None,
                "subject_name": None, "faculty_username": None, "room": None,
                "source": "INSTITUTION_HOLIDAY", "event_type_name": "College Holiday",
                "category": "HOLIDAY", "attendance_mode": "DISABLED", "color": "#dc2626",
            }]
        class_filter = " AND e.class_id = ?"
        params.append(class_id)
    faculty_filter = ""
    if faculty_view:
        faculty_filter = """ AND (
            LOWER(e.faculty_username) = LOWER(?) OR
            (t.attendance_mode = 'DISABLED' AND EXISTS (
                SELECT 1 FROM faculty_academic_assignments faa
                WHERE faa.vendor_id = e.vendor_id AND faa.class_id = e.class_id
                  AND LOWER(faa.faculty_username) = LOWER(?)
            )))"""
        params.append(username)
        params.append(username)
    cursor.execute(
        """SELECT e.id, e.class_id, e.event_date, e.period_number, e.start_time, e.end_time,
                  e.subject_name, e.faculty_username, e.title, e.room, e.notes,
                  t.name AS event_type_name, t.category, t.attendance_mode, t.color,
                  c.label AS class_label, c.class_year, c.division, c.branch
           FROM academic_calendar_events e
           JOIN academic_event_types t ON t.id = e.event_type_id AND t.vendor_id = e.vendor_id
           JOIN classes c ON c.id = e.class_id AND c.vendor_id = e.vendor_id
           WHERE e.vendor_id = ? AND e.event_date = ?""" + class_filter + faculty_filter +
        " ORDER BY COALESCE(e.period_number, 0), e.start_time, e.id",
        tuple(params),
    )
    columns = ["id", "class_id", "event_date", "period_number", "start_time", "end_time", "subject_name", "faculty_username", "title", "room", "notes", "event_type_name", "category", "attendance_mode", "color", "class_label", "class_year", "division", "branch"]
    calendar = [{**_dict(row, columns), "source": "CALENDAR"} for row in (cursor.fetchall() or [])]
    for item in calendar:
        value = item.get("event_date")
        if hasattr(value, "isoformat"):
            item["event_date"] = value.isoformat()
    all_day_class_ids = {int(item["class_id"]) for item in calendar if item["period_number"] is None}
    overridden = {(int(item["class_id"]), int(item["period_number"])) for item in calendar if item["period_number"] is not None}

    timetable_params = [vendor_id, resolved_date.isoweekday()]
    timetable_class_filter = ""
    if class_id not in (None, ""):
        timetable_class_filter = " AND t.class_id = ?"
        timetable_params.append(class_id)
    timetable_faculty_filter = ""
    if faculty_view:
        timetable_faculty_filter = " AND LOWER(t.faculty_username) = LOWER(?)"
        timetable_params.append(username)
    cursor.execute(
        """SELECT t.id, t.class_id, t.period_number, t.start_time, t.end_time,
                  t.subject_name, t.faculty_username, t.room, c.label AS class_label,
                  c.class_year, c.division, c.branch, t.practical_id,
                  p.name AS practical_name, p.session_type AS practical_session_type
           FROM academic_timetable_entries t JOIN classes c ON c.id = t.class_id AND c.vendor_id = t.vendor_id
           LEFT JOIN academic_practicals p ON p.id = t.practical_id AND p.vendor_id = t.vendor_id
           WHERE t.vendor_id = ? AND t.weekday = ?""" + timetable_class_filter + timetable_faculty_filter +
        " ORDER BY t.period_number, t.start_time, t.id",
        tuple(timetable_params),
    )
    timetable_columns = ["id", "class_id", "period_number", "start_time", "end_time", "subject_name", "faculty_username", "room", "class_label", "class_year", "division", "branch", "practical_id", "practical_name", "practical_session_type"]
    timetable = []
    for row in cursor.fetchall() or []:
        item = _dict(row, timetable_columns)
        key = (int(item["class_id"]), int(item["period_number"]))
        if int(item["class_id"]) in all_day_class_ids or key in overridden:
            continue
        is_practical = item.get("practical_id") not in (None, "")
        timetable.append({
            **item, "source": "TIMETABLE", "event_date": resolved_date.isoformat(),
            "title": item.get("practical_name") or item["subject_name"],
            "event_type_name": item.get("practical_session_type") or ("Practical / Lab" if is_practical else "Regular Lecture"),
            "category": "PRACTICAL" if is_practical else "LECTURE",
            "attendance_mode": "REQUIRED", "color": "#7c3aed" if is_practical else "#2563eb", "notes": None,
        })
    return calendar + timetable
