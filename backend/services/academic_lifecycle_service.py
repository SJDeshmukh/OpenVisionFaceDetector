"""Session-aware academic enrollment and promotion rules.

Student identity belongs to ``faces``.  Program, year, semester, division and
roll number belong to an effective-dated enrollment so promotions never rewrite
historical academic context.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import re
import threading

from services.person_scope_service import parse_custom_data
from services.display_id_service import acquire_vendor_mutation_locks
from services.subscription_capacity_service import assert_capacity, table_columns


SESSION_STATUSES = {"PLANNED", "ACTIVE", "CLOSED"}
PROGRAM_STRUCTURES = {"ANNUAL", "SEMESTER"}
ENROLLMENT_STATUSES = {
    "ACTIVE", "COMPLETED", "PROMOTED", "TRANSFERRED", "REPEAT",
    "GRADUATED", "LEFT", "CANCELLED", "CORRECTED",
}
CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,49}$")
_pg_academic_schema_ready = False
_pg_academic_schema_lock = threading.RLock()


class AcademicLifecycleError(ValueError):
    def __init__(self, message, code="ACADEMIC_VALIDATION_ERROR", status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def _is_pg(conn):
    return bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()


def _row_dict(row, columns=None):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    if columns:
        return dict(zip(columns, row))
    return row


def _parse_date(value, field, required=True):
    if value in (None, ""):
        if required:
            raise AcademicLifecycleError(f"{field} is required")
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise AcademicLifecycleError(f"{field} must use YYYY-MM-DD") from exc


def _code(value, field):
    normalized = str(value or "").strip().upper()
    if not CODE_PATTERN.fullmatch(normalized):
        raise AcademicLifecycleError(
            f"{field} must contain 1-50 letters, numbers, dots, underscores or hyphens"
        )
    return normalized


def _department(value):
    normalized = " ".join(str(value or "").strip().split())
    if not normalized:
        raise AcademicLifecycleError("Department is required")
    if len(normalized) > 100:
        raise AcademicLifecycleError("Department must be 100 characters or fewer")
    return normalized


def _positive_int(value, field, minimum=1, maximum=20):
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError(f"{field} must be a whole number") from exc
    if parsed < minimum or parsed > maximum:
        raise AcademicLifecycleError(f"{field} must be between {minimum} and {maximum}")
    return parsed


def _pg_academic_schema_complete(cursor):
    required_columns = {
        "academic_sessions": {"id", "vendor_id", "code", "status"},
        "academic_programs": {"id", "vendor_id", "code", "department_code"},
        "student_enrollments": {"id", "vendor_id", "person_id", "academic_session_id", "program_id"},
        "student_enrollment_audit": {"id", "vendor_id", "person_id", "action"},
        "faces": {"department"},
        "classes": {"academic_session_id", "program_id", "year_of_study", "semester", "status"},
        "attendance": {"enrollment_id", "academic_session_id", "program_id", "year_of_study", "semester"},
        "lectures": {"class_id", "academic_session_id", "program_id"},
    }
    cursor.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = current_schema()"
    )
    available = {}
    for row in cursor.fetchall() or []:
        available.setdefault(str(row[0]), set()).add(str(row[1]))
    if any(not columns.issubset(available.get(table, set())) for table, columns in required_columns.items()):
        return False
    cursor.execute("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
    indexes = {str(row[0]) for row in (cursor.fetchall() or [])}
    return {
        "idx_academic_sessions_vendor_status", "idx_academic_programs_vendor_active",
        "idx_student_enrollment_resolution", "idx_student_enrollment_roster",
        "uq_student_enrollment_active_scope", "uq_student_single_active_enrollment",
    }.issubset(indexes)


def _ensure_academic_tables_unlocked(conn, pg):
    """Create the normalized lifecycle tables for tests and rolling deployments."""

    cursor = conn.cursor()
    statements = [
        (
            "CREATE TABLE IF NOT EXISTS academic_sessions ("
            + ("id SERIAL PRIMARY KEY" if pg else "id INTEGER PRIMARY KEY AUTOINCREMENT")
            + ", vendor_id INTEGER NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, "
              "start_date DATE NOT NULL, end_date DATE NOT NULL, status TEXT NOT NULL DEFAULT 'PLANNED', "
              "created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
              "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))"
        ),
        (
            "CREATE TABLE IF NOT EXISTS academic_programs ("
            + ("id SERIAL PRIMARY KEY" if pg else "id INTEGER PRIMARY KEY AUTOINCREMENT")
            + ", vendor_id INTEGER NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, department_code TEXT, "
              "duration_years INTEGER NOT NULL, structure TEXT NOT NULL DEFAULT 'SEMESTER', "
              "semesters_per_year INTEGER NOT NULL DEFAULT 2, is_active INTEGER NOT NULL DEFAULT 1, "
              "created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
              "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(vendor_id, code))"
        ),
        (
            "CREATE TABLE IF NOT EXISTS student_enrollments ("
            + ("id SERIAL PRIMARY KEY" if pg else "id INTEGER PRIMARY KEY AUTOINCREMENT")
            + ", vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, "
              "academic_session_id INTEGER NOT NULL, program_id INTEGER NOT NULL, class_id INTEGER, "
              "year_of_study INTEGER NOT NULL, semester INTEGER, division TEXT NOT NULL, roll_number TEXT, "
              "status TEXT NOT NULL DEFAULT 'ACTIVE', effective_from DATE NOT NULL, effective_to DATE, "
              "source TEXT NOT NULL DEFAULT 'MANUAL', change_reason TEXT NOT NULL DEFAULT 'Initial enrollment', "
              "created_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
              "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        ),
        (
            "CREATE TABLE IF NOT EXISTS student_enrollment_audit ("
            + ("id SERIAL PRIMARY KEY" if pg else "id INTEGER PRIMARY KEY AUTOINCREMENT")
            + ", vendor_id INTEGER NOT NULL, person_id INTEGER NOT NULL, enrollment_id INTEGER, "
              "action TEXT NOT NULL, previous_data TEXT, new_data TEXT, actor_username TEXT, "
              "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        ),
        "CREATE INDEX IF NOT EXISTS idx_academic_sessions_vendor_status ON academic_sessions(vendor_id, status, start_date)",
        "CREATE INDEX IF NOT EXISTS idx_academic_programs_vendor_active ON academic_programs(vendor_id, is_active, code)",
        "CREATE INDEX IF NOT EXISTS idx_student_enrollment_resolution ON student_enrollments(vendor_id, person_id, effective_from, effective_to)",
        "CREATE INDEX IF NOT EXISTS idx_student_enrollment_roster ON student_enrollments(vendor_id, academic_session_id, program_id, year_of_study, division, status)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_student_enrollment_active_scope "
        "ON student_enrollments(vendor_id, person_id, academic_session_id, program_id, "
        "year_of_study, COALESCE(semester, 0), LOWER(TRIM(division))) WHERE status = 'ACTIVE'",
        # A student may have only one current academic home.  The older scope
        # index prevented duplicates only inside the same class and still
        # allowed two different ACTIVE branches/years for one student.
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_student_single_active_enrollment "
        "ON student_enrollments(vendor_id, person_id) WHERE status = 'ACTIVE'",
    ]
    for statement in statements:
        cursor.execute(statement)

    additive_columns = {
        "academic_programs": ["department_code TEXT"],
        # Older installations and isolated test databases may not have the
        # denormalized department column.  Keep it in sync with the resident's
        # active program so department-scoped HOD queues can use a simple,
        # indexed value while custom_data remains backward compatible.
        "faces": ["department TEXT"],
        "classes": [
            "academic_session_id INTEGER", "program_id INTEGER", "year_of_study INTEGER",
            "semester INTEGER", "status TEXT DEFAULT 'ACTIVE'",
        ],
        "attendance": [
            "enrollment_id INTEGER", "academic_session_id INTEGER", "program_id INTEGER",
            "year_of_study INTEGER", "semester INTEGER",
        ],
        "lectures": ["class_id INTEGER", "academic_session_id INTEGER", "program_id INTEGER"],
    }
    for table, definitions in additive_columns.items():
        existing_columns = set()
        if pg:
            cursor.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = ?",
                (table,),
            )
            existing_columns = {str(row[0]) for row in (cursor.fetchall() or [])}
        for definition in definitions:
            if pg and definition.split()[0] in existing_columns:
                continue
            try:
                if pg:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
                else:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
            except Exception as exc:
                message = str(exc).lower()
                if "duplicate column" not in message and "already exists" not in message:
                    raise
    conn.commit()


def ensure_academic_tables(conn):
    """Ensure lifecycle schema once per worker without concurrent PostgreSQL DDL."""
    global _pg_academic_schema_ready
    if not _is_pg(conn):
        _ensure_academic_tables_unlocked(conn, False)
        return
    if _pg_academic_schema_ready:
        return
    with _pg_academic_schema_lock:
        if _pg_academic_schema_ready:
            return
        cursor = conn.cursor()
        if not _pg_academic_schema_complete(cursor):
            conn.rollback()
            raise AcademicLifecycleError(
                "Academic database migration is incomplete; run the deployment schema bootstrap",
                "SCHEMA_MIGRATION_REQUIRED",
                503,
            )
        conn.commit()
        _pg_academic_schema_ready = True


def list_academic_config(conn, vendor_id):
    ensure_academic_tables(conn)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, code, name, start_date, end_date, status, created_at, updated_at "
        "FROM academic_sessions WHERE vendor_id = ? ORDER BY start_date DESC, id DESC",
        (vendor_id,),
    )
    session_columns = ["id", "code", "name", "start_date", "end_date", "status", "created_at", "updated_at"]
    sessions = [_row_dict(row, session_columns) for row in cursor.fetchall()]
    cursor.execute(
        "SELECT id, code, name, department_code, duration_years, structure, semesters_per_year, is_active, created_at, updated_at "
        "FROM academic_programs WHERE vendor_id = ? ORDER BY name, code",
        (vendor_id,),
    )
    program_columns = [
        "id", "code", "name", "department_code", "duration_years", "structure", "semesters_per_year",
        "is_active", "created_at", "updated_at",
    ]
    programs = [_row_dict(row, program_columns) for row in cursor.fetchall()]
    cursor.execute(
        "SELECT DISTINCT c.program_id, s.id, s.code, s.name, s.status, s.start_date "
        "FROM classes c "
        "JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id "
        "WHERE c.vendor_id = ? AND c.program_id IS NOT NULL "
        "ORDER BY s.start_date DESC, s.id DESC",
        (vendor_id,),
    )
    usage_by_program = {}
    for row in cursor.fetchall() or []:
        program_id = int(row[0])
        usage_by_program.setdefault(program_id, []).append({
            "id": row[1],
            "code": row[2],
            "name": row[3],
            "status": row[4],
        })
    for program in programs:
        program["session_usage"] = usage_by_program.get(int(program["id"]), [])
    return {"sessions": sessions, "programs": programs}


def create_academic_session(conn, vendor_id, payload, actor, commit=True):
    code = _code(payload.get("code"), "Session code")
    name = str(payload.get("name") or code).strip()[:100]
    start_date = _parse_date(payload.get("start_date"), "start_date")
    end_date = _parse_date(payload.get("end_date"), "end_date")
    if end_date < start_date:
        raise AcademicLifecycleError("end_date must be on or after start_date")
    status = str(payload.get("status") or "PLANNED").strip().upper()
    if status not in SESSION_STATUSES:
        raise AcademicLifecycleError(f"status must be one of {sorted(SESSION_STATUSES)}")
    ensure_academic_tables(conn)
    cursor = conn.cursor()
    if status == "ACTIVE":
        cursor.execute(
            "UPDATE academic_sessions SET status = 'CLOSED', updated_at = CURRENT_TIMESTAMP "
            "WHERE vendor_id = ? AND status = 'ACTIVE'",
            (vendor_id,),
        )
        cursor.execute(
            "UPDATE classes SET status = 'ARCHIVED' WHERE vendor_id = ? "
            "AND academic_session_id IS NOT NULL",
            (vendor_id,),
        )
    try:
        cursor.execute(
            "INSERT INTO academic_sessions "
            "(vendor_id, code, name, start_date, end_date, status, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (vendor_id, code, name, start_date.isoformat(), end_date.isoformat(), status, actor),
        )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise AcademicLifecycleError("This academic session code already exists", "DUPLICATE_SESSION", 409) from exc
        raise
    session_id = cursor.lastrowid
    if status == "ACTIVE":
        cursor.execute(
            "UPDATE classes SET status = 'ACTIVE' WHERE vendor_id = ? AND academic_session_id = ?",
            (vendor_id, session_id),
        )
    if commit:
        conn.commit()
    return session_id


def create_academic_program(conn, vendor_id, payload, actor):
    code = _code(payload.get("code"), "Program code")
    name = str(payload.get("name") or "").strip()[:120]
    if not name:
        raise AcademicLifecycleError("Program name is required")
    department_code = _department(payload.get("department_code") or code)
    duration_years = _positive_int(payload.get("duration_years"), "duration_years", 1, 12)
    structure = str(payload.get("structure") or "SEMESTER").strip().upper()
    if structure not in PROGRAM_STRUCTURES:
        raise AcademicLifecycleError(f"structure must be one of {sorted(PROGRAM_STRUCTURES)}")
    semesters_per_year = 1 if structure == "ANNUAL" else _positive_int(
        payload.get("semesters_per_year", 2), "semesters_per_year", 1, 4,
    )
    ensure_academic_tables(conn)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO academic_programs "
            "(vendor_id, code, name, department_code, duration_years, structure, semesters_per_year, is_active, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (vendor_id, code, name, department_code, duration_years, structure, semesters_per_year,
             1 if payload.get("is_active", True) else 0, actor),
        )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise AcademicLifecycleError("This program code already exists", "DUPLICATE_PROGRAM", 409) from exc
        raise
    program_id = cursor.lastrowid
    conn.commit()
    return program_id


def update_academic_session(conn, vendor_id, session_id, payload, *, commit=True):
    ensure_academic_tables(conn)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, code, name, start_date, end_date, status FROM academic_sessions "
        "WHERE id = ? AND vendor_id = ?",
        (session_id, vendor_id),
    )
    row = _row_dict(cursor.fetchone(), ["id", "code", "name", "start_date", "end_date", "status"])
    if not row:
        raise AcademicLifecycleError("Academic session not found", "SESSION_NOT_FOUND", 404)
    code = _code(payload.get("code", row["code"]), "Session code")
    name = str(payload.get("name", row["name"]) or code).strip()[:100]
    start_date = _parse_date(payload.get("start_date", row["start_date"]), "start_date")
    end_date = _parse_date(payload.get("end_date", row["end_date"]), "end_date")
    if end_date < start_date:
        raise AcademicLifecycleError("end_date must be on or after start_date")
    status = str(payload.get("status", row["status"]) or "PLANNED").strip().upper()
    if status not in SESSION_STATUSES:
        raise AcademicLifecycleError(f"status must be one of {sorted(SESSION_STATUSES)}")
    previous_session_status = str(row["status"]).upper()
    allowed_transitions = {
        "PLANNED": {"PLANNED", "ACTIVE", "CLOSED"},
        "ACTIVE": {"ACTIVE", "CLOSED"},
        "CLOSED": {"CLOSED"},
    }
    if status not in allowed_transitions.get(previous_session_status, set()):
        raise AcademicLifecycleError(
            f"Academic session cannot change from {previous_session_status} to {status}",
            "SESSION_HISTORY_LOCKED",
            409,
        )
    cursor.execute(
        "SELECT COUNT(*) FROM student_enrollments WHERE vendor_id = ? AND academic_session_id = ?",
        (vendor_id, session_id),
    )
    if int(cursor.fetchone()[0] or 0) > 0 and (
        code != str(row["code"])
        or start_date != _parse_date(row["start_date"], "start_date")
        or end_date != _parse_date(row["end_date"], "end_date")
    ):
        raise AcademicLifecycleError(
            "Session code and dates cannot change after students are enrolled",
            "SESSION_HISTORY_LOCKED",
            409,
        )
    if status == "ACTIVE":
        cursor.execute(
            "UPDATE academic_sessions SET status = 'CLOSED', updated_at = CURRENT_TIMESTAMP "
            "WHERE vendor_id = ? AND status = 'ACTIVE' AND id <> ?",
            (vendor_id, session_id),
        )
        cursor.execute(
            "UPDATE classes SET status = CASE WHEN academic_session_id = ? THEN 'ACTIVE' ELSE 'ARCHIVED' END "
            "WHERE vendor_id = ? AND academic_session_id IS NOT NULL",
            (session_id, vendor_id),
        )
    elif status == "CLOSED":
        cursor.execute(
            "UPDATE classes SET status = 'ARCHIVED' WHERE vendor_id = ? AND academic_session_id = ?",
            (vendor_id, session_id),
        )
    cursor.execute(
        "UPDATE academic_sessions SET code = ?, name = ?, start_date = ?, end_date = ?, status = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?",
        (code, name, start_date.isoformat(), end_date.isoformat(), status, session_id, vendor_id),
    )
    if commit:
        conn.commit()


def update_academic_program(conn, vendor_id, program_id, payload):
    ensure_academic_tables(conn)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, code, name, department_code, duration_years, structure, semesters_per_year, is_active "
        "FROM academic_programs WHERE id = ? AND vendor_id = ?",
        (program_id, vendor_id),
    )
    columns = ["id", "code", "name", "department_code", "duration_years", "structure", "semesters_per_year", "is_active"]
    row = _row_dict(cursor.fetchone(), columns)
    if not row:
        raise AcademicLifecycleError("Academic program not found", "PROGRAM_NOT_FOUND", 404)
    code = _code(payload.get("code", row["code"]), "Program code")
    name = str(payload.get("name", row["name"]) or "").strip()[:120]
    department_code = _department(payload.get("department_code", row.get("department_code") or code))
    duration = _positive_int(payload.get("duration_years", row["duration_years"]), "duration_years", 1, 12)
    structure = str(payload.get("structure", row["structure"]) or "SEMESTER").strip().upper()
    if structure not in PROGRAM_STRUCTURES:
        raise AcademicLifecycleError(f"structure must be one of {sorted(PROGRAM_STRUCTURES)}")
    semesters = 1 if structure == "ANNUAL" else _positive_int(
        payload.get("semesters_per_year", row["semesters_per_year"]), "semesters_per_year", 1, 4,
    )
    cursor.execute(
        "SELECT COUNT(*), COALESCE(MAX(year_of_study), 0) FROM student_enrollments "
        "WHERE vendor_id = ? AND program_id = ?",
        (vendor_id, program_id),
    )
    usage_count, maximum_enrolled_year = cursor.fetchone()
    if int(usage_count or 0) > 0 and (
        code != str(row["code"])
        or department_code != str(row.get("department_code") or row["code"])
    ):
        raise AcademicLifecycleError(
            "Program code and department cannot change after students are enrolled",
            "PROGRAM_HISTORY_LOCKED",
            409,
        )
    if duration < int(maximum_enrolled_year or 0):
        raise AcademicLifecycleError(
            f"Program duration cannot be below enrolled year {maximum_enrolled_year}",
            "PROGRAM_DURATION_CONFLICT",
            409,
        )
    term_structure_changed = (
        structure != str(row["structure"])
        or semesters != int(row["semesters_per_year"])
    )
    if term_structure_changed:
        cursor.execute(
            """SELECT year_of_study, semester, 'student enrolment' AS source
                 FROM student_enrollments
                WHERE vendor_id = ? AND program_id = ?
               UNION ALL
               SELECT year_of_study, semester, 'configured class' AS source
                 FROM classes
                WHERE vendor_id = ? AND program_id = ? AND academic_session_id IS NOT NULL""",
            (vendor_id, program_id, vendor_id, program_id),
        )
        for academic_year, existing_semester, source in cursor.fetchall() or []:
            if existing_semester in (None, ""):
                continue
            semester_number = int(existing_semester)
            if structure == "ANNUAL":
                raise AcademicLifecycleError(
                    f"Cannot switch to annual structure because {source} data already uses semester {semester_number}",
                    "PROGRAM_TERM_STRUCTURE_CONFLICT",
                    409,
                )
            expected_year = ((semester_number - 1) // semesters) + 1
            if expected_year != int(academic_year or 0) or semester_number > duration * semesters:
                raise AcademicLifecycleError(
                    f"The new semester structure would move semester {semester_number} from year {academic_year} "
                    f"to year {expected_year}. Update the affected {source} records first.",
                    "PROGRAM_TERM_STRUCTURE_CONFLICT",
                    409,
                )
    cursor.execute(
        "UPDATE academic_programs SET code = ?, name = ?, department_code = ?, duration_years = ?, structure = ?, "
        "semesters_per_year = ?, is_active = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND vendor_id = ?",
        (code, name, department_code, duration, structure, semesters,
         1 if payload.get("is_active", bool(row["is_active"])) else 0, program_id, vendor_id),
    )
    conn.commit()


def _find_session(cursor, vendor_id, *, session_id=None, code=None):
    if session_id not in (None, ""):
        try:
            parsed_id = int(session_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("academic_session_id must be a whole number") from exc
        cursor.execute(
            "SELECT id, code, name, start_date, end_date, status FROM academic_sessions "
            "WHERE vendor_id = ? AND id = ?",
            (vendor_id, parsed_id),
        )
    elif code not in (None, ""):
        cursor.execute(
            "SELECT id, code, name, start_date, end_date, status FROM academic_sessions "
            "WHERE vendor_id = ? AND UPPER(code) = UPPER(?)",
            (vendor_id, str(code).strip()),
        )
    else:
        cursor.execute(
            "SELECT id, code, name, start_date, end_date, status FROM academic_sessions "
            "WHERE vendor_id = ? AND status = 'ACTIVE' ORDER BY start_date DESC LIMIT 1",
            (vendor_id,),
        )
    return _row_dict(cursor.fetchone(), ["id", "code", "name", "start_date", "end_date", "status"])


def _find_program(cursor, vendor_id, *, program_id=None, code=None):
    if program_id in (None, "") and code in (None, ""):
        return None
    if program_id not in (None, ""):
        try:
            parsed_id = int(program_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("program_id must be a whole number") from exc
        cursor.execute(
            "SELECT id, code, name, department_code, duration_years, structure, semesters_per_year, is_active "
            "FROM academic_programs WHERE vendor_id = ? AND id = ?",
            (vendor_id, parsed_id),
        )
    else:
        cursor.execute(
            "SELECT id, code, name, department_code, duration_years, structure, semesters_per_year, is_active "
            "FROM academic_programs WHERE vendor_id = ? AND UPPER(code) = UPPER(?)",
            (vendor_id, str(code).strip()),
        )
    return _row_dict(
        cursor.fetchone(),
        ["id", "code", "name", "department_code", "duration_years", "structure", "semesters_per_year", "is_active"],
    )


def validate_enrollment_scope(conn, vendor_id, payload, *, ensure_schema=True):
    if ensure_schema:
        ensure_academic_tables(conn)
    cursor = conn.cursor()
    session = _find_session(
        cursor, vendor_id, session_id=payload.get("academic_session_id"),
        code=payload.get("academic_session"),
    )
    if not session:
        raise AcademicLifecycleError("Academic session was not found", "SESSION_NOT_FOUND", 400)
    if session["status"] != "ACTIVE":
        raise AcademicLifecycleError(
            "Enrollments can only be saved in the active academic session",
            "SESSION_NOT_ACTIVE",
            409,
        )
    program = _find_program(
        cursor, vendor_id, program_id=payload.get("program_id"),
        code=payload.get("program_code") or payload.get("branch"),
    )
    if not program or not program["is_active"]:
        raise AcademicLifecycleError("Active program code was not found", "PROGRAM_NOT_FOUND", 400)
    year = _positive_int(payload.get("year_of_study") or payload.get("class_year"), "year_of_study", 1, int(program["duration_years"]))
    semester = payload.get("semester")
    if program["structure"] == "SEMESTER" and semester not in (None, ""):
        semester = _positive_int(semester, "semester", 1, int(program["duration_years"]) * int(program["semesters_per_year"]))
        expected_year = ((semester - 1) // int(program["semesters_per_year"])) + 1
        if expected_year != year:
            raise AcademicLifecycleError(
                f"Semester {semester} belongs to year {expected_year}, not year {year}",
                "SEMESTER_YEAR_MISMATCH",
            )
    else:
        semester = None
    division = str(payload.get("division") or "").strip()[:80]
    effective_from = _parse_date(payload.get("effective_from") or session["start_date"], "effective_from")
    session_start = _parse_date(session["start_date"], "session start date")
    session_end = _parse_date(session["end_date"], "session end date")
    if effective_from < session_start or effective_from > session_end:
        raise AcademicLifecycleError(
            "effective_from must fall within the selected academic session",
            "ENROLLMENT_DATE_OUTSIDE_SESSION",
        )
    return {
        "session": session,
        "program": program,
        "year_of_study": year,
        "semester": semester,
        "division": division,
        "roll_number": str(payload.get("roll_number") or "").strip()[:80] or None,
        "effective_from": effective_from,
    }


def ensure_academic_class(conn, vendor_id, scope):
    cursor = conn.cursor()
    semester = scope["semester"]
    cursor.execute(
        "SELECT id FROM classes WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ? "
        "AND year_of_study = ? AND COALESCE(semester, 0) = ? "
        "AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?)) LIMIT 1",
        (vendor_id, scope["session"]["id"], scope["program"]["id"], scope["year_of_study"],
         semester or 0, scope["division"]),
    )
    row = cursor.fetchone()
    if row:
        return row[0]
    parts = [scope["session"]["code"], scope["program"]["code"], f"Year {scope['year_of_study']}"]
    if semester:
        parts.append(f"Sem {semester}")
    if scope["division"]:
        parts.append(scope["division"])
    label = " · ".join(parts)
    cursor.execute(
        "INSERT INTO classes "
        "(vendor_id, class_year, division, branch, label, mapped_subjects, academic_session_id, "
        "program_id, year_of_study, semester, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE')",
        (vendor_id, str(scope["year_of_study"]), scope["division"], scope["program"]["code"],
         label, "[]", scope["session"]["id"], scope["program"]["id"],
         scope["year_of_study"], semester),
    )
    return cursor.lastrowid


def _table_exists(conn, table_name):
    """Return whether one known optional table exists without issuing failing DDL/DML."""

    if table_name not in {"person_embeddings", "active_sessions", "system_users"}:
        raise ValueError("Unsupported academic lifecycle table lookup")
    cursor = conn.cursor()
    if _is_pg(conn):
        cursor.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = ? LIMIT 1",
            (table_name,),
        )
    else:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
            (table_name,),
        )
    return cursor.fetchone() is not None


def update_academic_class_configuration(
    conn, vendor_id, class_id, payload, actor, *, commit=True, ensure_schema=True,
):
    """Correct an existing class setup while retaining its stable class identity.

    Academic session and program are deliberately immutable here. Administrators
    may correct the year, optional semester, division and display label for both
    current and historical classes. Linked enrollment snapshots follow the stable
    class ID, while only a current ACTIVE class updates live recognition scope.
    Past lectures and attendance remain historical records.
    """

    if ensure_schema:
        ensure_academic_tables(conn)
    cursor = conn.cursor()
    try:
        resolved_class_id = int(class_id)
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("The selected class is invalid", "CLASS_NOT_FOUND", 404) from exc
    if _is_pg(conn):
        cursor.execute("SELECT pg_advisory_xact_lock(?, ?)", (int(vendor_id), resolved_class_id))

    cursor.execute(
        "SELECT c.id, c.academic_session_id, c.program_id, c.year_of_study, c.semester, "
        "c.division, c.label, c.status AS class_status, s.code AS session_code, "
        "s.status AS session_status, p.code AS program_code, p.department_code, "
        "p.duration_years, p.structure, p.semesters_per_year "
        "FROM classes c "
        "JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id "
        "JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id "
        "WHERE c.id = ? AND c.vendor_id = ?" + (" FOR UPDATE" if _is_pg(conn) else ""),
        (resolved_class_id, vendor_id),
    )
    columns = [
        "id", "academic_session_id", "program_id", "year_of_study", "semester",
        "division", "label", "class_status", "session_code", "session_status",
        "program_code", "department_code", "duration_years", "structure",
        "semesters_per_year",
    ]
    current = _row_dict(cursor.fetchone(), columns)
    if not current:
        raise AcademicLifecycleError("Academic class was not found", "CLASS_NOT_FOUND", 404)
    if str(current["class_status"] or "").upper() not in {"ACTIVE", "ARCHIVED"}:
        raise AcademicLifecycleError(
            "This class configuration cannot be changed in its current state",
            "CLASS_CONFIGURATION_LOCKED", 409,
        )
    is_current_class = (
        str(current["session_status"] or "").upper() == "ACTIVE"
        and str(current["class_status"] or "").upper() == "ACTIVE"
    )

    if any(key in payload for key in ("academic_session_id", "program_id", "branch", "program_code")):
        raise AcademicLifecycleError(
            "Academic session and branch cannot be changed here. Create the target class instead.",
            "CLASS_PARENT_SCOPE_IMMUTABLE", 409,
        )

    year = _positive_int(
        payload.get("year_of_study", current["year_of_study"]),
        "year_of_study", 1, int(current["duration_years"]),
    )
    semester = payload.get("semester", current["semester"])
    if current["structure"] == "SEMESTER" and semester not in (None, ""):
        maximum_semester = int(current["duration_years"]) * int(current["semesters_per_year"])
        semester = _positive_int(semester, "semester", 1, maximum_semester)
        expected_year = ((semester - 1) // int(current["semesters_per_year"])) + 1
        if expected_year != year:
            raise AcademicLifecycleError(
                f"Semester {semester} belongs to year {expected_year}, not year {year}",
                "SEMESTER_YEAR_MISMATCH",
            )
    else:
        semester = None

    division = " ".join(str(payload.get("division", current["division"]) or "").strip().split())
    if len(division) > 80:
        raise AcademicLifecycleError("Division must be 80 characters or fewer")
    label = " ".join(str(payload.get("label", current["label"]) or "").strip().split())
    if len(label) > 180:
        raise AcademicLifecycleError("Class label must be 180 characters or fewer")
    if not label:
        label_parts = [current["session_code"], current["program_code"], f"Year {year}"]
        if semester:
            label_parts.append(f"Sem {semester}")
        if division:
            label_parts.append(division)
        label = " · ".join(label_parts)

    cursor.execute(
        "SELECT id FROM classes WHERE vendor_id = ? AND id <> ? "
        "AND academic_session_id = ? AND program_id = ? AND year_of_study = ? "
        "AND COALESCE(semester, 0) = ? "
        "AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?)) LIMIT 1",
        (
            vendor_id, resolved_class_id, current["academic_session_id"], current["program_id"],
            year, semester or 0, division,
        ),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError(
            "A class already exists for this year, semester and division",
            "CLASS_SCOPE_EXISTS", 409,
        )

    before = {
        "id": resolved_class_id,
        "academic_session_id": current["academic_session_id"],
        "program_id": current["program_id"],
        "year_of_study": current["year_of_study"],
        "semester": current["semester"],
        "division": current["division"] or "",
        "label": current["label"] or "",
    }
    after = {
        **before,
        "year_of_study": year,
        "semester": semester,
        "division": division,
        "label": label,
    }
    if before == after:
        if commit:
            conn.commit()
        return {"before": before, "after": after, "affected_students": 0, "changed": False}

    cursor.execute(
        "UPDATE classes SET class_year = ?, year_of_study = ?, semester = ?, division = ?, label = ? "
        "WHERE id = ? AND vendor_id = ?",
        (str(year), year, semester, division, label, resolved_class_id, vendor_id),
    )
    cursor.execute(
        "SELECT id, person_id, roll_number, status, effective_from, effective_to, source, change_reason "
        "FROM student_enrollments WHERE vendor_id = ? AND class_id = ?",
        (vendor_id, resolved_class_id),
    )
    enrollment_columns = [
        "id", "person_id", "roll_number", "status", "effective_from", "effective_to",
        "source", "change_reason",
    ]
    enrollments = [_row_dict(row, enrollment_columns) for row in (cursor.fetchall() or [])]
    for enrollment in enrollments:
        previous_enrollment = {
            **enrollment,
            "academic_session_id": current["academic_session_id"],
            "program_id": current["program_id"],
            "class_id": resolved_class_id,
            "year_of_study": current["year_of_study"],
            "semester": current["semester"],
            "division": current["division"] or "",
        }
        updated_enrollment = {
            **previous_enrollment,
            "year_of_study": year,
            "semester": semester,
            "division": division,
            "program_code": current["program_code"],
            "department_code": current["department_code"] or current["program_code"],
            "session_code": current["session_code"],
        }
        cursor.execute(
            "UPDATE student_enrollments SET year_of_study = ?, semester = ?, division = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?",
            (year, semester, division, enrollment["id"], vendor_id),
        )
        _audit(
            cursor, vendor_id, enrollment["person_id"], enrollment["id"],
            "CLASS_CONFIGURATION_CORRECTED", previous_enrollment, updated_enrollment, actor,
        )
        if is_current_class and str(enrollment.get("status") or "").upper() == "ACTIVE":
            _sync_face_scope(conn, cursor, vendor_id, enrollment["person_id"], updated_enrollment)

    active_enrollments = [
        enrollment for enrollment in enrollments
        if str(enrollment.get("status") or "").upper() == "ACTIVE"
    ]
    if is_current_class and active_enrollments and _table_exists(conn, "person_embeddings"):
        placeholders = ",".join("?" for _ in active_enrollments)
        person_ids = [enrollment["person_id"] for enrollment in active_enrollments]
        cursor.execute(
            f"UPDATE person_embeddings SET class_year = ?, division = ?, branch = ? "
            f"WHERE vendor_id = ? AND person_id IN ({placeholders})",
            (str(year), division, current["program_code"], vendor_id, *person_ids),
        )

    if commit:
        conn.commit()
    return {
        "before": before,
        "after": after,
        "affected_students": len(enrollments),
        "changed": True,
    }


def resolve_submitted_class(conn, vendor_id, scope, class_id):
    """Resolve an explicitly selected class without substituting an equivalent row."""
    if class_id in (None, ""):
        return ensure_academic_class(conn, vendor_id, scope)
    try:
        selected_id = int(class_id)
    except (TypeError, ValueError):
        raise AcademicLifecycleError("The selected class is invalid", "CLASS_NOT_FOUND", 400)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id FROM classes WHERE id = ? AND vendor_id = ? "
        "AND academic_session_id = ? AND program_id = ? AND year_of_study = ? "
        "AND COALESCE(semester, 0) = ? "
        "AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?)) "
        "AND COALESCE(status, 'ACTIVE') = 'ACTIVE' LIMIT 1",
        (
            selected_id, vendor_id, scope["session"]["id"], scope["program"]["id"],
            scope["year_of_study"], scope["semester"] or 0, scope["division"],
        ),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError(
            "The selected class does not match the enrollment scope",
            "CLASS_SCOPE_MISMATCH", 409,
        )
    return selected_id


def _audit(cursor, vendor_id, person_id, enrollment_id, action, previous, new, actor):
    cursor.execute(
        "INSERT INTO student_enrollment_audit "
        "(vendor_id, person_id, enrollment_id, action, previous_data, new_data, actor_username) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (vendor_id, person_id, enrollment_id, action,
         json.dumps(previous, default=str, separators=(",", ":")) if previous else None,
         json.dumps(new, default=str, separators=(",", ":")) if new else None, actor),
    )


def _sync_face_scope(conn, cursor, vendor_id, person_id, enrollment):
    cursor.execute("SELECT custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Student was not found", "STUDENT_NOT_FOUND", 404)
    custom = parse_custom_data(row[0])
    custom.update({
        "person_type": "student",
        "class_id": str(enrollment["class_id"]),
        "class_year": str(enrollment["year_of_study"]),
        "year_of_study": enrollment["year_of_study"],
        "semester": enrollment["semester"],
        "division": enrollment["division"],
        "branch": enrollment["program_code"],
        "program_code": enrollment["program_code"],
        "department": enrollment.get("department_code") or enrollment["program_code"],
        "academic_session": enrollment["session_code"],
        "academic_session_id": enrollment["academic_session_id"],
        "enrollment_id": enrollment["id"],
    })
    if enrollment.get("roll_number"):
        custom["roll_number"] = enrollment["roll_number"]
    cursor.execute(
        "UPDATE faces SET custom_data = ?, department = ? WHERE id = ? AND vendor_id = ?",
        (json.dumps(custom, separators=(",", ":")), custom["department"], person_id, vendor_id),
    )
    # Embedding rows carry a denormalized academic scope so the recognition
    # gallery can be narrowed to the selected class. Keep it aligned with the
    # canonical active enrollment whenever a student is promoted, transferred,
    # repeated or manually corrected. The class ID remains canonical for UI
    # labels; these values are only the recognition-scope snapshot.
    if _table_exists(conn, "person_embeddings"):
        cursor.execute(
            "UPDATE person_embeddings SET class_year = ?, division = ?, branch = ? "
            "WHERE vendor_id = ? AND person_id = ?",
            (
                str(enrollment["year_of_study"]),
                enrollment["division"],
                enrollment["program_code"],
                vendor_id,
                person_id,
            ),
        )
    face_columns = set(table_columns(conn, "faces"))
    if {"student_status", "login_enabled"}.issubset(face_columns):
        assignments = ["student_status = 'active'", "login_enabled = 1"]
        if "exit_date" in face_columns:
            assignments.append("exit_date = NULL")
        if "exit_reason" in face_columns:
            assignments.append("exit_reason = NULL")
        if "status_updated_at" in face_columns:
            assignments.append("status_updated_at = CURRENT_TIMESTAMP")
        cursor.execute(
            f"UPDATE faces SET {', '.join(assignments)} WHERE id = ? AND vendor_id = ?",
            (person_id, vendor_id),
        )


def enroll_student(
    conn, vendor_id, person_id, payload, actor, source="MANUAL", *,
    ensure_schema=True, commit=True, previous_status=None, force_transition=False,
):
    # A vendor-wide transaction lock makes the capacity check atomic even when
    # two administrators enroll different students concurrently.
    acquire_vendor_mutation_locks(conn, [vendor_id])
    scope = validate_enrollment_scope(conn, vendor_id, payload, ensure_schema=ensure_schema)
    cursor = conn.cursor()
    # Serialize enrollment changes for the same tenant/student.  This closes
    # the race where two administrators transfer the same student at once.
    if _is_pg(conn):
        cursor.execute(
            "SELECT pg_advisory_xact_lock(?, ?)",
            (int(vendor_id), int(person_id)),
        )
    class_id = resolve_submitted_class(conn, vendor_id, scope, payload.get("class_id"))
    session_id = scope["session"]["id"]
    cursor.execute(
        "SELECT id, vendor_id, person_id, academic_session_id, program_id, class_id, year_of_study, "
        "semester, division, roll_number, status, effective_from, effective_to, source, change_reason "
        "FROM student_enrollments WHERE vendor_id = ? AND person_id = ? AND academic_session_id = ? "
        "AND program_id = ? AND year_of_study = ? AND COALESCE(semester, 0) = ? "
        "AND LOWER(TRIM(division)) = LOWER(TRIM(?)) AND status = 'ACTIVE' LIMIT 1",
        (vendor_id, person_id, session_id, scope["program"]["id"], scope["year_of_study"],
         scope["semester"] or 0, scope["division"]),
    )
    columns = [
        "id", "vendor_id", "person_id", "academic_session_id", "program_id", "class_id",
        "year_of_study", "semester", "division", "roll_number", "status", "effective_from",
        "effective_to", "source", "change_reason",
    ]
    existing = _row_dict(cursor.fetchone(), columns)
    if force_transition:
        existing = None
    reason = str(payload.get("change_reason") or "Initial enrollment").strip()[:255]
    if existing:
        changed = existing.get("roll_number") != scope["roll_number"] or existing.get("class_id") != class_id
        if changed:
            cursor.execute(
                "UPDATE student_enrollments SET class_id = ?, roll_number = ?, change_reason = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?",
                (class_id, scope["roll_number"], reason, existing["id"], vendor_id),
            )
            _audit(cursor, vendor_id, person_id, existing["id"], "UPDATED", existing,
                   {**existing, "class_id": class_id, "roll_number": scope["roll_number"]}, actor)
        result = {
            **existing, "class_id": class_id, "roll_number": scope["roll_number"],
            "program_code": scope["program"]["code"], "department_code": scope["program"].get("department_code") or scope["program"]["code"], "session_code": scope["session"]["code"],
        }
        _sync_face_scope(conn, cursor, vendor_id, person_id, result)
        if commit:
            conn.commit()
        return result, "updated" if changed else "unchanged"

    close_date = scope["effective_from"] - timedelta(days=1)
    cursor.execute(
        "SELECT id, academic_session_id, program_id, year_of_study, semester, division, status, "
        "effective_from, effective_to FROM student_enrollments "
        "WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE'",
        (vendor_id, person_id),
    )
    active_rows = cursor.fetchall() or []
    if not active_rows:
        assert_capacity(conn, vendor_id, "active_students")
    active_columns = [
        "id", "academic_session_id", "program_id", "year_of_study", "semester", "division",
        "status", "effective_from", "effective_to",
    ]
    for active_row in active_rows:
        previous = _row_dict(active_row, active_columns)
        previous_start = _parse_date(previous["effective_from"], "effective_from")
        if close_date < previous_start and previous_status != "CORRECTED":
            raise AcademicLifecycleError(
                "The new enrollment starts before the current enrollment. Correct the effective date first.",
                "ENROLLMENT_DATE_CONFLICT", 409,
            )
        if previous_status == "CORRECTED" and close_date < previous_start:
            # A correction may replace an enrollment from its first day.  Keep
            # the invalid row as history without creating a negative date range.
            close_date = previous_start
        close_status = previous_status or (
            "TRANSFERRED" if int(previous["academic_session_id"]) == int(session_id) else "PROMOTED"
        )
        if close_status not in {"PROMOTED", "TRANSFERRED", "REPEAT", "CORRECTED"}:
            raise AcademicLifecycleError("Invalid prior enrollment status")
        cursor.execute(
            "UPDATE student_enrollments SET status = ?, effective_to = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND vendor_id = ?",
            (close_status, close_date.isoformat(), previous["id"], vendor_id),
        )
        _audit(cursor, vendor_id, person_id, previous["id"], close_status, previous,
               {**previous, "status": close_status, "effective_to": close_date.isoformat()}, actor)

    cursor.execute(
        "INSERT INTO student_enrollments "
        "(vendor_id, person_id, academic_session_id, program_id, class_id, year_of_study, semester, "
        "division, roll_number, status, effective_from, source, change_reason, created_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)",
        (vendor_id, person_id, session_id, scope["program"]["id"], class_id,
         scope["year_of_study"], scope["semester"], scope["division"], scope["roll_number"],
         scope["effective_from"].isoformat(), str(source or "MANUAL")[:40], reason, actor),
    )
    enrollment_id = cursor.lastrowid
    result = {
        "id": enrollment_id, "vendor_id": vendor_id, "person_id": person_id,
        "academic_session_id": session_id, "program_id": scope["program"]["id"],
        "class_id": class_id, "year_of_study": scope["year_of_study"],
        "semester": scope["semester"], "division": scope["division"],
        "roll_number": scope["roll_number"], "status": "ACTIVE",
        "effective_from": scope["effective_from"].isoformat(), "effective_to": None,
        "program_code": scope["program"]["code"], "department_code": scope["program"].get("department_code") or scope["program"]["code"], "session_code": scope["session"]["code"],
    }
    _audit(cursor, vendor_id, person_id, enrollment_id, "CREATED", None, result, actor)
    _sync_face_scope(conn, cursor, vendor_id, person_id, result)
    if commit:
        conn.commit()
    return result, "created"


def resolve_enrollment(conn, vendor_id, person_id, on_date, *, ensure_schema=True):
    if ensure_schema:
        ensure_academic_tables(conn)
    target = _parse_date(on_date, "on_date")
    cursor = conn.cursor()
    cursor.execute(
        "SELECT e.id, e.academic_session_id, e.program_id, e.class_id, e.year_of_study, "
        "e.semester, e.division, e.roll_number, e.status, e.effective_from, e.effective_to, "
        "s.code, p.code, p.name, p.department_code FROM student_enrollments e "
        "JOIN academic_sessions s ON s.id = e.academic_session_id AND s.vendor_id = e.vendor_id "
        "JOIN academic_programs p ON p.id = e.program_id AND p.vendor_id = e.vendor_id "
        "WHERE e.vendor_id = ? AND e.person_id = ? AND e.effective_from <= ? "
        "AND (e.effective_to IS NULL OR e.effective_to >= ?) "
        "ORDER BY e.effective_from DESC, e.id DESC LIMIT 1",
        (vendor_id, person_id, target.isoformat(), target.isoformat()),
    )
    columns = [
        "id", "academic_session_id", "program_id", "class_id", "year_of_study", "semester",
        "division", "roll_number", "status", "effective_from", "effective_to", "session_code",
        "program_code", "program_name", "department_code",
    ]
    return _row_dict(cursor.fetchone(), columns)


def list_enrollments(conn, vendor_id, person_id=None, session_id=None, active_only=False):
    ensure_academic_tables(conn)
    cursor = conn.cursor()
    query = (
        "SELECT e.id, e.person_id, f.name, e.academic_session_id, s.code, e.program_id, p.code, p.name, "
        "e.class_id, e.year_of_study, e.semester, e.division, e.roll_number, e.status, "
        "e.effective_from, e.effective_to, e.source, e.change_reason, e.created_by, e.created_at, p.department_code "
        "FROM student_enrollments e JOIN faces f ON f.id = e.person_id AND f.vendor_id = e.vendor_id "
        "JOIN academic_sessions s ON s.id = e.academic_session_id AND s.vendor_id = e.vendor_id "
        "JOIN academic_programs p ON p.id = e.program_id AND p.vendor_id = e.vendor_id "
        "WHERE e.vendor_id = ?"
    )
    params = [vendor_id]
    if person_id is not None:
        query += " AND e.person_id = ?"
        params.append(person_id)
    if session_id is not None:
        query += " AND e.academic_session_id = ?"
        params.append(session_id)
    if active_only:
        query += " AND e.status = 'ACTIVE'"
    query += " ORDER BY s.start_date DESC, p.name, e.year_of_study, e.division, f.name"
    cursor.execute(query, tuple(params))
    columns = [
        "id", "person_id", "student_name", "academic_session_id", "session_code", "program_id",
        "program_code", "program_name", "class_id", "year_of_study", "semester", "division",
        "roll_number", "status", "effective_from", "effective_to", "source", "change_reason", "created_by", "created_at", "department_code",
    ]
    return [_row_dict(row, columns) for row in cursor.fetchall()]


def list_enrollment_history(conn, vendor_id, person_id):
    """Return immutable enrollment versions and their before/after audit trail."""
    enrollments = list_enrollments(conn, vendor_id, person_id=person_id)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, enrollment_id, action, previous_data, new_data, actor_username, created_at "
        "FROM student_enrollment_audit WHERE vendor_id = ? AND person_id = ? "
        "ORDER BY created_at DESC, id DESC",
        (vendor_id, person_id),
    )
    audit_columns = [
        "id", "enrollment_id", "action", "previous_data", "new_data",
        "actor_username", "created_at",
    ]
    events = []
    for row in cursor.fetchall() or []:
        event = _row_dict(row, audit_columns)
        for field in ("previous_data", "new_data"):
            raw = event.get(field)
            if raw:
                try:
                    event[field] = json.loads(raw) if isinstance(raw, str) else raw
                except (TypeError, ValueError):
                    event[field] = None
        events.append(event)
    return {"enrollments": enrollments, "events": events}


def close_active_student_enrollments(
    conn, vendor_id, person_id, effective_date, status, reason, actor, *, ensure_schema=True,
):
    """Close current enrollments for a withdrawal or graduation, preserving history."""
    if ensure_schema:
        ensure_academic_tables(conn)
    normalized_status = str(status or "").strip().upper()
    if normalized_status not in {"LEFT", "GRADUATED"}:
        raise AcademicLifecycleError("Invalid enrollment closing status")
    normalized_reason = " ".join(str(reason or "").strip().split())
    if len(normalized_reason) < 5:
        raise AcademicLifecycleError("An enrollment closing reason is required")
    transition_date = _parse_date(effective_date, "effective_date")
    cursor = conn.cursor()
    if _is_pg(conn):
        cursor.execute("SELECT pg_advisory_xact_lock(?, ?)", (int(vendor_id), int(person_id)))
    cursor.execute(
        "SELECT id, academic_session_id, program_id, class_id, year_of_study, semester, division, "
        "roll_number, status, effective_from, effective_to, source, change_reason "
        "FROM student_enrollments WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE' "
        "ORDER BY effective_from DESC, id DESC",
        (vendor_id, person_id),
    )
    columns = [
        "id", "academic_session_id", "program_id", "class_id", "year_of_study",
        "semester", "division", "roll_number", "status", "effective_from", "effective_to",
        "source", "change_reason",
    ]
    closed = []
    for row in cursor.fetchall() or []:
        previous = _row_dict(row, columns)
        start_date = _parse_date(previous["effective_from"], "effective_from")
        close_date = transition_date - timedelta(days=1)
        if close_date < start_date:
            raise AcademicLifecycleError(
                "The lifecycle effective date cannot be before the current enrollment",
                "ENROLLMENT_DATE_CONFLICT", 409,
            )
        cursor.execute(
            "UPDATE student_enrollments SET status = ?, effective_to = ?, change_reason = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ? AND status = 'ACTIVE'",
            (normalized_status, close_date.isoformat(), normalized_reason, previous["id"], vendor_id),
        )
        updated = {
            **previous, "status": normalized_status, "effective_to": close_date.isoformat(),
            "change_reason": normalized_reason,
        }
        _audit(
            cursor, vendor_id, person_id, previous["id"], normalized_status,
            previous, updated, actor,
        )
        closed.append(updated)
    return closed


def promotion_preview(conn, vendor_id, source_session_id, target_session_id):
    config = list_academic_config(conn, vendor_id)
    sessions = {int(item["id"]): item for item in config["sessions"]}
    if int(source_session_id) not in sessions or int(target_session_id) not in sessions:
        raise AcademicLifecycleError("Source or target academic session was not found", "SESSION_NOT_FOUND", 404)
    if int(source_session_id) == int(target_session_id):
        raise AcademicLifecycleError("Source and target sessions must be different")
    source_session = sessions[int(source_session_id)]
    target_session = sessions[int(target_session_id)]
    if _parse_date(target_session["start_date"], "target start date") <= _parse_date(
        source_session["start_date"], "source start date"
    ):
        raise AcademicLifecycleError(
            "Target session must start after the source session",
            "SESSION_ORDER_INVALID",
        )
    rows = list_enrollments(conn, vendor_id, session_id=source_session_id, active_only=True)
    programs = {int(item["id"]): item for item in config["programs"]}
    preview = []
    for row in rows:
        program = programs[int(row["program_id"])]
        next_year = int(row["year_of_study"]) + 1
        if next_year > int(program["duration_years"]):
            action = "graduate"
            next_semester = None
        else:
            action = "promote"
            next_semester = (
                ((next_year - 1) * int(program["semesters_per_year"])) + 1
                if program["structure"] == "SEMESTER" else None
            )
        preview.append({
            **row, "suggested_action": action, "target_session_id": int(target_session_id),
            "target_session_code": target_session["code"],
            "target_year_of_study": None if action == "graduate" else next_year,
            "target_semester": next_semester,
        })
    return preview


def execute_promotions(conn, vendor_id, source_session_id, target_session_id, decisions, actor):
    preview = promotion_preview(conn, vendor_id, source_session_id, target_session_id)
    by_person = {int(item["person_id"]): item for item in preview}
    decision_rows = decisions or []
    supplied = {int(item.get("person_id")): item for item in decision_rows if item.get("person_id") is not None}
    if len(supplied) != len(decision_rows):
        raise AcademicLifecycleError("Each promotion decision must contain one unique person_id")
    missing = sorted(set(by_person) - set(supplied))
    unknown = sorted(set(supplied) - set(by_person))
    if missing or unknown:
        raise AcademicLifecycleError(
            "Promotion decisions must include every student in the preview exactly once",
            "INCOMPLETE_PROMOTION_DECISIONS",
            409,
        )
    results = []
    target_session = next(
        item for item in list_academic_config(conn, vendor_id)["sessions"]
        if int(item["id"]) == int(target_session_id)
    )
    if target_session["status"] != "ACTIVE":
        raise AcademicLifecycleError(
            "Activate the target academic session before applying promotions",
            "SESSION_NOT_ACTIVE",
            409,
        )
    cursor = conn.cursor()
    for person_id, current in by_person.items():
        decision = supplied.get(person_id, {})
        action = str(decision.get("action") or current["suggested_action"]).strip().lower()
        if action in {"graduate", "leave"}:
            final_status = "GRADUATED" if action == "graduate" else "LEFT"
            end_date = _parse_date(target_session["start_date"], "target start date") - timedelta(days=1)
            cursor.execute(
                "UPDATE student_enrollments SET status = ?, effective_to = ?, change_reason = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ? AND status = 'ACTIVE'",
                (final_status, end_date.isoformat(), decision.get("reason") or final_status.title(),
                 current["id"], vendor_id),
            )
            _audit(cursor, vendor_id, person_id, current["id"], final_status, current,
                   {**current, "status": final_status, "effective_to": end_date.isoformat()}, actor)
            if action == "graduate":
                face_columns = set(table_columns(conn, "faces"))
                assignments = []
                params = []
                if "student_status" in face_columns:
                    assignments.append("student_status = ?")
                    params.append("graduated")
                if "login_enabled" in face_columns:
                    assignments.append("login_enabled = ?")
                    params.append(0)
                if "exit_date" in face_columns:
                    assignments.append("exit_date = ?")
                    params.append(end_date.isoformat())
                if "exit_reason" in face_columns:
                    assignments.append("exit_reason = ?")
                    params.append(decision.get("reason") or "Program completed")
                if "status_updated_at" in face_columns:
                    assignments.append("status_updated_at = CURRENT_TIMESTAMP")
                if "status_updated_by" in face_columns:
                    assignments.append("status_updated_by = ?")
                    params.append(actor)
                if assignments:
                    cursor.execute(
                        f"UPDATE faces SET {', '.join(assignments)} WHERE id = ? AND vendor_id = ?",
                        (*params, person_id, vendor_id),
                    )
                if _table_exists(conn, "active_sessions") and _table_exists(conn, "system_users"):
                    cursor.execute(
                        "DELETE FROM active_sessions WHERE vendor_id = ? AND username IN "
                        "(SELECT username FROM system_users WHERE vendor_id = ? AND person_id = ?)",
                        (vendor_id, vendor_id, person_id),
                    )
            results.append({"person_id": person_id, "action": action, "status": final_status})
            continue
        if action not in {"promote", "repeat", "transfer"}:
            raise AcademicLifecycleError(f"Unsupported promotion action for student {person_id}")
        target_payload = {
            "academic_session_id": target_session_id,
            "program_id": decision.get("program_id") or current["program_id"],
            "year_of_study": decision.get("year_of_study") or (
                current["year_of_study"] if action == "repeat" else current["target_year_of_study"]
            ),
            "semester": decision.get("semester") if "semester" in decision else (
                current["semester"] if action == "repeat" else current["target_semester"]
            ),
            "division": decision.get("division") or current["division"],
            "roll_number": decision.get("roll_number") or current["roll_number"],
            "effective_from": target_session["start_date"],
            "change_reason": decision.get("reason") or action.title(),
        }
        enrollment, result = enroll_student(
            conn, vendor_id, person_id, target_payload, actor, source="PROMOTION",
            ensure_schema=False, commit=False,
            previous_status=("REPEAT" if action == "repeat" else "TRANSFERRED" if action == "transfer" else None),
        )
        results.append({"person_id": person_id, "action": action, "result": result, "enrollment": enrollment})
    conn.commit()
    return results
