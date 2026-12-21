"""Tenant-scoped institution access and faculty assignment rules."""

from __future__ import annotations

import json

from services.academic_lifecycle_service import AcademicLifecycleError, ensure_academic_tables


INSTITUTION_ADMIN_ROLES = {"super_admin", "vendor_admin", "admin", "owner"}
ACADEMIC_ACCESS_ROLES = INSTITUTION_ADMIN_ROLES | {"year_admin", "branch_admin"}


def _is_pg(conn):
    return bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()


def _dict(row, columns):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns, row))


def ensure_academic_access_tables(conn):
    ensure_academic_tables(conn)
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
            weekday INTEGER NOT NULL, period_number INTEGER NOT NULL,
            start_time TEXT, end_time TEXT, room TEXT, created_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, class_id, weekday, period_number))""",
        "CREATE INDEX IF NOT EXISTS idx_academic_admin_scope_lookup ON academic_admin_scopes(vendor_id, username, is_active, academic_session_id, year_of_study)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_academic_admin_scope ON academic_admin_scopes(vendor_id, username, academic_session_id, COALESCE(program_id, 0), year_of_study)",
        "CREATE INDEX IF NOT EXISTS idx_faculty_assignment_class ON faculty_academic_assignments(vendor_id, class_id, subject_name)",
        "CREATE INDEX IF NOT EXISTS idx_branch_admin_scope_lookup ON academic_branch_admin_scopes(vendor_id, username, is_active, academic_session_id, program_id)",
        "CREATE INDEX IF NOT EXISTS idx_academic_timetable_class ON academic_timetable_entries(vendor_id, class_id, weekday, period_number)",
    ]
    for statement in statements:
        cursor.execute(statement)
    conn.commit()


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


def replace_year_admin_scopes(conn, vendor_id, username, scopes, actor):
    if not isinstance(scopes, list) or not scopes:
        raise AcademicLifecycleError("At least one academic scope is required")
    normalized = []
    seen = set()
    for scope in scopes:
        if not isinstance(scope, dict):
            raise AcademicLifecycleError("Each academic scope must be an object")
        session_id, _program_id, year = _scope_values(conn, vendor_id, {**scope, "program_id": None})
        cursor = conn.cursor()
        cursor.execute("SELECT COALESCE(MAX(duration_years), 0) FROM academic_programs WHERE vendor_id = ? AND is_active = 1", (vendor_id,))
        maximum_year = int(cursor.fetchone()[0] or 0)
        if maximum_year < 1 or year > maximum_year:
            raise AcademicLifecycleError(f"Year of study must be between 1 and {maximum_year or 1}")
        values = (session_id, None, year)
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


def class_in_year_admin_scope(conn, vendor_id, username, class_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM classes c
           JOIN academic_admin_scopes s
             ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
            AND s.year_of_study = c.year_of_study
            AND (s.program_id IS NULL OR s.program_id = c.program_id)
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
    scopes = [] if role == "branch_admin" else [_dict(row, scope_cols) for row in (cursor.fetchall() or [])]

    if role == "branch_admin":
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.is_active, ses.code AS session_code, p.code AS program_code,
                      p.name AS program_name
               FROM academic_branch_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? AND LOWER(s.username) = LOWER(?) AND s.is_active = 1
               ORDER BY ses.start_date DESC, p.code""",
            (vendor_id, username),
        )
    else:
        cursor.execute(
            """SELECT s.id, s.username, s.academic_session_id, s.program_id,
                      s.is_active, ses.code AS session_code, p.code AS program_code,
                      p.name AS program_name
               FROM academic_branch_admin_scopes s
               JOIN academic_sessions ses ON ses.id = s.academic_session_id AND ses.vendor_id = s.vendor_id
               JOIN academic_programs p ON p.id = s.program_id AND p.vendor_id = s.vendor_id
               WHERE s.vendor_id = ? ORDER BY s.username, ses.start_date DESC, p.code""",
            (vendor_id,),
        )
    branch_scope_cols = ["id", "username", "academic_session_id", "program_id", "is_active", "session_code", "program_code", "program_name"]
    branch_scopes = [_dict(row, branch_scope_cols) for row in (cursor.fetchall() or [])]

    if role == "year_admin":
        cursor.execute(
            """SELECT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                      c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name
               FROM classes c JOIN academic_admin_scopes s
                 ON s.vendor_id = c.vendor_id AND s.academic_session_id = c.academic_session_id
                AND s.year_of_study = c.year_of_study
                AND (s.program_id IS NULL OR s.program_id = c.program_id)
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
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name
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
                      ses.code AS session_code, p.code AS program_code, p.name AS program_name
               FROM classes c LEFT JOIN academic_sessions ses ON ses.id = c.academic_session_id
               LEFT JOIN academic_programs p ON p.id = c.program_id
               WHERE c.vendor_id = ? ORDER BY c.created_at DESC""",
            (vendor_id,),
        )
    class_cols = ["id", "class_year", "division", "branch", "label", "mapped_subjects", "academic_session_id", "program_id", "year_of_study", "semester", "session_code", "program_code", "program_name"]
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
           WHERE u.vendor_id = ? AND LOWER(u.role) = 'faculty' ORDER BY u.username""",
        (vendor_id,),
    )
    faculty_cols = ["username", "name", "phone", "designation"]
    faculty = [_dict(row, faculty_cols) for row in (cursor.fetchall() or [])]

    class_ids = [int(item["id"]) for item in classes]
    assignments = []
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
    class_ids = [int(item["id"]) for item in classes]
    timetable = []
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
    return {"scopes": scopes, "branch_scopes": branch_scopes, "classes": classes, "faculty": faculty, "assignments": assignments, "timetable": timetable}


def assign_faculty(conn, vendor_id, actor, actor_role, payload):
    ensure_academic_access_tables(conn)
    email = str(payload.get("faculty_username") or "").strip().lower()
    subject = " ".join(str(payload.get("subject_name") or "").strip().split())
    try:
        class_id = int(payload.get("class_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("A valid class is required") from exc
    if not email or not subject or len(subject) > 150:
        raise AcademicLifecycleError("Faculty email and a subject up to 150 characters are required")
    cursor = conn.cursor()
    cursor.execute(
        "SELECT 1 FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = 'faculty'",
        (email, vendor_id),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("Registered faculty account not found", "FACULTY_NOT_FOUND", 404)
    cursor.execute("SELECT mapped_subjects FROM classes WHERE id = ? AND vendor_id = ?", (class_id, vendor_id))
    class_row = cursor.fetchone()
    if not class_row:
        raise AcademicLifecycleError("Class not found", "CLASS_NOT_FOUND", 404)
    if actor_role == "year_admin" and not class_in_year_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned year", "FORBIDDEN", 403)
    if actor_role == "branch_admin" and not class_in_branch_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned branch", "FORBIDDEN", 403)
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
        cursor.execute(
            "SELECT 1 FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = 'faculty'",
            (faculty, vendor_id),
        )
        if not cursor.fetchone():
            continue
        cursor.execute(
            """INSERT INTO faculty_academic_assignments
               (vendor_id, faculty_username, class_id, subject_name, assigned_by)
               VALUES (?, ?, ?, ?, ?)""",
            (vendor_id, faculty, class_id, subject, actor),
        )
        seen.add(key)


def remove_faculty_assignment(conn, vendor_id, actor, actor_role, assignment_id):
    ensure_academic_access_tables(conn)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT faculty_username, class_id, subject_name FROM faculty_academic_assignments WHERE id = ? AND vendor_id = ?",
        (assignment_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Faculty assignment not found", "ASSIGNMENT_NOT_FOUND", 404)
    faculty, class_id, subject = row[0], int(row[1]), row[2]
    if actor_role == "year_admin" and not class_in_year_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned year", "FORBIDDEN", 403)
    if actor_role == "branch_admin" and not class_in_branch_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned branch", "FORBIDDEN", 403)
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


def save_timetable_entry(conn, vendor_id, actor, actor_role, payload):
    try:
        class_id = int(payload.get("class_id"))
        weekday = int(payload.get("weekday"))
        period_number = int(payload.get("period_number"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Class, weekday and period number are required") from exc
    if weekday < 1 or weekday > 7 or period_number < 1 or period_number > 20:
        raise AcademicLifecycleError("Weekday must be 1-7 and period must be 1-20")
    if actor_role == "branch_admin" and not class_in_branch_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned branch", "FORBIDDEN", 403)
    if actor_role == "year_admin" and not class_in_year_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned year", "FORBIDDEN", 403)
    faculty = str(payload.get("faculty_username") or "").strip().lower()
    subject = " ".join(str(payload.get("subject_name") or "").strip().split())[:150]
    start_time = str(payload.get("start_time") or "").strip()[:8] or None
    end_time = str(payload.get("end_time") or "").strip()[:8] or None
    room = str(payload.get("room") or "").strip()[:80] or None
    if not faculty or not subject:
        raise AcademicLifecycleError("Faculty and subject are required")
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM faculty_academic_assignments
           WHERE vendor_id = ? AND class_id = ? AND LOWER(faculty_username) = LOWER(?)
             AND LOWER(subject_name) = LOWER(?)""",
        (vendor_id, class_id, faculty, subject),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("Assign this faculty member to the class and subject first", "FACULTY_ASSIGNMENT_REQUIRED", 409)
    entry_id = payload.get("id")
    cursor.execute(
        """SELECT id FROM academic_timetable_entries
           WHERE vendor_id = ? AND class_id = ? AND weekday = ? AND period_number = ?
             AND (? IS NULL OR id <> ?) LIMIT 1""",
        (vendor_id, class_id, weekday, period_number,
         int(entry_id) if str(entry_id or "").isdigit() else None,
         int(entry_id) if str(entry_id or "").isdigit() else None),
    )
    if cursor.fetchone():
        raise AcademicLifecycleError("This class already has a timetable entry for that day and period", "TIMETABLE_CONFLICT", 409)
    if entry_id not in (None, ""):
        try:
            entry_id = int(entry_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Invalid timetable entry") from exc
        cursor.execute(
            """UPDATE academic_timetable_entries SET class_id = ?, faculty_username = ?,
                      subject_name = ?, weekday = ?, period_number = ?, start_time = ?,
                      end_time = ?, room = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ?""",
            (class_id, faculty, subject, weekday, period_number, start_time, end_time, room, entry_id, vendor_id),
        )
        if cursor.rowcount != 1:
            raise AcademicLifecycleError("Timetable entry not found", "TIMETABLE_NOT_FOUND", 404)
        return entry_id
    cursor.execute(
        """INSERT INTO academic_timetable_entries
           (vendor_id, class_id, faculty_username, subject_name, weekday, period_number,
            start_time, end_time, room, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (vendor_id, class_id, faculty, subject, weekday, period_number, start_time, end_time, room, actor),
    )
    return cursor.lastrowid


def delete_timetable_entry(conn, vendor_id, actor, actor_role, entry_id):
    cursor = conn.cursor()
    cursor.execute(
        "SELECT class_id FROM academic_timetable_entries WHERE id = ? AND vendor_id = ?",
        (entry_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Timetable entry not found", "TIMETABLE_NOT_FOUND", 404)
    class_id = int(row[0])
    if actor_role == "branch_admin" and not class_in_branch_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned branch", "FORBIDDEN", 403)
    if actor_role == "year_admin" and not class_in_year_admin_scope(conn, vendor_id, actor, class_id):
        raise AcademicLifecycleError("This class is outside your assigned year", "FORBIDDEN", 403)
    cursor.execute("DELETE FROM academic_timetable_entries WHERE id = ? AND vendor_id = ?", (entry_id, vendor_id))
