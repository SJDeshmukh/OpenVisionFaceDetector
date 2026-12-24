"""Branch-scoped practical definitions, student groups, and membership rules."""

from __future__ import annotations

import json
import math

from services.academic_lifecycle_service import AcademicLifecycleError
from services.academic_access_service import class_in_academic_actor_scope, ensure_academic_access_tables
from services.person_scope_service import class_scope_matches, person_type_for


def _is_pg(conn):
    return bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()


def _dict(row, columns):
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns, row))


def ensure_practical_group_tables(conn):
    if _is_pg(conn):
        ensure_academic_access_tables(conn)
        return
    cursor = conn.cursor()
    serial = "SERIAL PRIMARY KEY" if _is_pg(conn) else "INTEGER PRIMARY KEY AUTOINCREMENT"
    statements = [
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
        "CREATE INDEX IF NOT EXISTS idx_practical_class ON academic_practicals(vendor_id, class_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_practical_groups ON academic_practical_groups(vendor_id, practical_id, sort_order)",
        "CREATE INDEX IF NOT EXISTS idx_practical_members ON academic_practical_group_members(vendor_id, group_id, person_id)",
    ]
    for statement in statements:
        cursor.execute(statement)


def _clean_text(value, label, max_length, required=True):
    text = " ".join(str(value or "").strip().split())
    if required and not text:
        raise AcademicLifecycleError(f"{label} is required")
    if len(text) > max_length:
        raise AcademicLifecycleError(f"{label} must be {max_length} characters or fewer")
    return text


def _scoped_class(conn, vendor_id, actor, actor_role, class_id):
    try:
        class_id = int(class_id)
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Select a valid class") from exc
    if not class_in_academic_actor_scope(conn, vendor_id, actor, actor_role, class_id):
        raise AcademicLifecycleError("This class is outside your assigned academic scope", "FORBIDDEN", 403)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, academic_session_id, program_id, year_of_study, semester,
                  class_year, division, branch, label
           FROM classes WHERE id = ? AND vendor_id = ?""",
        (class_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Class not found", "CLASS_NOT_FOUND", 404)
    return _dict(row, ["id", "academic_session_id", "program_id", "year_of_study", "semester", "class_year", "division", "branch", "label"])


def _eligible_students(conn, vendor_id, class_row):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT person_id FROM student_enrollments
           WHERE vendor_id = ? AND class_id = ? AND status = 'ACTIVE'""",
        (vendor_id, class_row["id"]),
    )
    enrolled = {int(row[0]) for row in (cursor.fetchall() or [])}
    # Re-run the face query because this database wrapper exposes one active result set.
    cursor.execute(
        """SELECT f.id, f.name, f.custom_data,
                  (SELECT su.role FROM system_users su
                   WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                   ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END LIMIT 1)
           FROM faces f WHERE f.vendor_id = ? ORDER BY f.name, f.id""",
        (vendor_id,),
    )
    result = []
    for row in cursor.fetchall() or []:
        if person_type_for(row[2], row[3], "college") != "student":
            continue
        person_id = int(row[0])
        if person_id not in enrolled and not class_scope_matches(
            row[2], class_id=class_row["id"], class_year=class_row["class_year"],
            division=class_row["division"], branch=class_row["branch"],
        ):
            continue
        try:
            custom = json.loads(row[2] or "{}") if isinstance(row[2], str) else (row[2] or {})
        except (TypeError, ValueError):
            custom = {}
        result.append({
            "id": person_id,
            "name": row[1],
            "roll_number": str(custom.get("roll_number") or ""),
            "admission_number": str(custom.get("student_id") or custom.get("admission_number") or ""),
        })
    return result


def _validate_subject_and_faculty(conn, vendor_id, class_row, subject_name, faculty_username):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM academic_subjects
           WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ?
             AND year_of_study = ? AND is_active = 1
             AND (semester IS NULL OR semester = ?)
             AND LOWER(name) = LOWER(?) LIMIT 1""",
        (vendor_id, class_row["academic_session_id"], class_row["program_id"],
         class_row["year_of_study"], class_row["semester"], subject_name),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("Select a subject configured for this class", "SUBJECT_NOT_FOUND", 404)
    if faculty_username:
        cursor.execute(
            """SELECT 1 FROM system_users WHERE vendor_id = ?
               AND LOWER(username) = LOWER(?) AND LOWER(role) = 'faculty' LIMIT 1""",
            (vendor_id, faculty_username),
        )
        if not cursor.fetchone():
            raise AcademicLifecycleError("Select a valid faculty member", "FACULTY_NOT_FOUND", 404)


def _replace_members(conn, vendor_id, actor, practical_id, group_id, person_ids, class_row):
    eligible = {student["id"] for student in _eligible_students(conn, vendor_id, class_row)}
    normalized = []
    for value in person_ids or []:
        try:
            person_id = int(value)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Student selection contains an invalid student") from exc
        if person_id not in eligible:
            raise AcademicLifecycleError("A selected student is outside this class", "FORBIDDEN", 403)
        if person_id not in normalized:
            normalized.append(person_id)
    cursor = conn.cursor()
    cursor.execute(
        "DELETE FROM academic_practical_group_members WHERE vendor_id = ? AND group_id = ?",
        (vendor_id, group_id),
    )
    for person_id in normalized:
        cursor.execute(
            """DELETE FROM academic_practical_group_members
               WHERE vendor_id = ? AND practical_id = ? AND person_id = ?""",
            (vendor_id, practical_id, person_id),
        )
        cursor.execute(
            """INSERT INTO academic_practical_group_members
               (vendor_id, practical_id, group_id, person_id, assigned_by)
               VALUES (?, ?, ?, ?, ?)""",
            (vendor_id, practical_id, group_id, person_id, actor),
        )
    return len(normalized)


def _require_year_admin(actor_role):
    if actor_role != "year_admin":
        raise AcademicLifecycleError("Year Admin permission required", "FORBIDDEN", 403)


def save_practical(conn, vendor_id, actor, payload, actor_role="year_admin"):
    ensure_practical_group_tables(conn)
    _require_year_admin(actor_role)
    if not isinstance(payload, dict):
        raise AcademicLifecycleError("Practical configuration must be an object")
    class_row = _scoped_class(conn, vendor_id, actor, actor_role, payload.get("class_id"))
    name = _clean_text(payload.get("name"), "Practical name", 120)
    subject_name = _clean_text(payload.get("subject_name"), "Subject", 150)
    session_type = _clean_text(payload.get("session_type") or "Practical/Lab", "Session type", 60)
    faculty_username = _clean_text(payload.get("faculty_username"), "Faculty", 255, required=False)
    room = _clean_text(payload.get("room"), "Lab/room", 80, required=False)
    status = str(payload.get("status") or "DRAFT").strip().upper()
    if status not in {"DRAFT", "ACTIVE"}:
        raise AcademicLifecycleError("Practical status must be Draft or Active")
    _validate_subject_and_faculty(conn, vendor_id, class_row, subject_name, faculty_username)
    cursor = conn.cursor()
    practical_id = payload.get("id")
    if practical_id not in (None, ""):
        try:
            practical_id = int(practical_id)
        except (TypeError, ValueError) as exc:
            raise AcademicLifecycleError("Invalid practical") from exc
        cursor.execute(
            "SELECT class_id FROM academic_practicals WHERE id = ? AND vendor_id = ?",
            (practical_id, vendor_id),
        )
        existing = cursor.fetchone()
        if not existing or not class_in_academic_actor_scope(
            conn, vendor_id, actor, actor_role, int(existing[0]),
        ):
            raise AcademicLifecycleError("Practical not found", "PRACTICAL_NOT_FOUND", 404)
        if int(existing[0]) != int(class_row["id"]):
            cursor.execute(
                "SELECT 1 FROM academic_practical_group_members WHERE vendor_id = ? AND practical_id = ? LIMIT 1",
                (vendor_id, practical_id),
            )
            if cursor.fetchone():
                raise AcademicLifecycleError(
                    "Remove the practical's student mappings before changing its class",
                    "PRACTICAL_CLASS_IN_USE", 409,
                )
        cursor.execute(
            """UPDATE academic_practicals SET class_id = ?, name = ?, subject_name = ?,
                      session_type = ?, faculty_username = ?, room = ?, status = ?,
                      updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?""",
            (class_row["id"], name, subject_name, session_type, faculty_username or None,
             room or None, status, practical_id, vendor_id),
        )
        return practical_id

    cursor.execute(
        """INSERT INTO academic_practicals
           (vendor_id, class_id, name, subject_name, session_type, faculty_username,
            room, status, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (vendor_id, class_row["id"], name, subject_name, session_type,
         faculty_username or None, room or None, status, actor),
    )
    practical_id = int(cursor.lastrowid)
    mode = str(payload.get("creation_mode") or "EMPTY").strip().upper()
    if mode not in {"EQUAL_BATCHES", "MAX_SIZE", "MANUAL", "EMPTY"}:
        raise AcademicLifecycleError("Invalid practical group creation method")
    try:
        factor = int(payload.get("factor") or 1)
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Enter a valid split factor") from exc
    if factor < 1:
        raise AcademicLifecycleError("Split factor must be at least 1")
    if mode in {"EQUAL_BATCHES", "EMPTY"} and factor > 200:
        raise AcademicLifecycleError("A practical may contain at most 200 groups")
    eligible = _eligible_students(conn, vendor_id, class_row)
    eligible_ids = {item["id"] for item in eligible}
    requested_ids = payload.get("student_ids") or []
    if payload.get("use_all_students") and mode in {"EQUAL_BATCHES", "MAX_SIZE"}:
        selected = [item["id"] for item in eligible]
    else:
        selected = []
        for value in requested_ids:
            try:
                value = int(value)
            except (TypeError, ValueError) as exc:
                raise AcademicLifecycleError("Student selection contains an invalid student") from exc
            if value not in eligible_ids:
                raise AcademicLifecycleError("A selected student is outside this class", "FORBIDDEN", 403)
            if value not in selected:
                selected.append(value)
    if mode == "MAX_SIZE":
        group_count = max(1, math.ceil(len(selected) / factor)) if selected else 1
    elif mode == "MANUAL":
        group_count = 1
    else:
        group_count = factor
    if group_count > 200:
        raise AcademicLifecycleError("This split would create more than 200 groups; increase the maximum group size")
    groups = []
    for index in range(group_count):
        cursor.execute(
            """INSERT INTO academic_practical_groups
               (vendor_id, practical_id, name, sort_order) VALUES (?, ?, ?, ?)""",
            (vendor_id, practical_id, f"Group {index + 1}", index + 1),
        )
        groups.append(int(cursor.lastrowid))
    if selected:
        base, extra = divmod(len(selected), len(groups))
        offset = 0
        for index, group_id in enumerate(groups):
            size = base + (1 if index < extra else 0)
            _replace_members(conn, vendor_id, actor, practical_id, group_id, selected[offset:offset + size], class_row)
            offset += size
    return practical_id


def save_practical_group(conn, vendor_id, actor, payload, actor_role="year_admin"):
    ensure_practical_group_tables(conn)
    _require_year_admin(actor_role)
    try:
        practical_id = int(payload.get("practical_id"))
    except (TypeError, ValueError) as exc:
        raise AcademicLifecycleError("Select a practical") from exc
    cursor = conn.cursor()
    cursor.execute("SELECT class_id FROM academic_practicals WHERE id = ? AND vendor_id = ?", (practical_id, vendor_id))
    practical = cursor.fetchone()
    if not practical or not class_in_academic_actor_scope(
        conn, vendor_id, actor, actor_role, int(practical[0]),
    ):
        raise AcademicLifecycleError("Practical not found", "PRACTICAL_NOT_FOUND", 404)
    name = _clean_text(payload.get("name"), "Group name", 80)
    group_id = payload.get("id")
    if group_id not in (None, ""):
        cursor.execute(
            """UPDATE academic_practical_groups SET name = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND practical_id = ? AND vendor_id = ?""",
            (name, int(group_id), practical_id, vendor_id),
        )
        if cursor.rowcount != 1:
            raise AcademicLifecycleError("Practical group not found", "GROUP_NOT_FOUND", 404)
        return int(group_id)
    cursor.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM academic_practical_groups WHERE vendor_id = ? AND practical_id = ?", (vendor_id, practical_id))
    order = int(cursor.fetchone()[0])
    try:
        cursor.execute(
            "INSERT INTO academic_practical_groups (vendor_id, practical_id, name, sort_order) VALUES (?, ?, ?, ?)",
            (vendor_id, practical_id, name, order),
        )
    except Exception as exc:
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise AcademicLifecycleError("A group with this name already exists", "GROUP_EXISTS", 409) from exc
        raise
    return int(cursor.lastrowid)


def replace_practical_group_members(
    conn, vendor_id, actor, group_id, person_ids, actor_role="year_admin",
):
    ensure_practical_group_tables(conn)
    _require_year_admin(actor_role)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT g.practical_id, p.class_id FROM academic_practical_groups g
           JOIN academic_practicals p ON p.id = g.practical_id AND p.vendor_id = g.vendor_id
           WHERE g.id = ? AND g.vendor_id = ?""",
        (group_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Practical group not found", "GROUP_NOT_FOUND", 404)
    practical_id, class_id = int(row[0]), int(row[1])
    class_row = _scoped_class(conn, vendor_id, actor, actor_role, class_id)
    return _replace_members(conn, vendor_id, actor, practical_id, int(group_id), person_ids, class_row)


def delete_practical_group(conn, vendor_id, actor, group_id, actor_role="year_admin"):
    ensure_practical_group_tables(conn)
    _require_year_admin(actor_role)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT p.class_id FROM academic_practical_groups g JOIN academic_practicals p
             ON p.id = g.practical_id AND p.vendor_id = g.vendor_id
           WHERE g.id = ? AND g.vendor_id = ?""",
        (group_id, vendor_id),
    )
    row = cursor.fetchone()
    if not row or not class_in_academic_actor_scope(
        conn, vendor_id, actor, actor_role, int(row[0]),
    ):
        raise AcademicLifecycleError("Practical group not found", "GROUP_NOT_FOUND", 404)
    cursor.execute("DELETE FROM academic_practical_group_members WHERE vendor_id = ? AND group_id = ?", (vendor_id, group_id))
    cursor.execute("DELETE FROM academic_practical_groups WHERE vendor_id = ? AND id = ?", (vendor_id, group_id))


def delete_practical(conn, vendor_id, actor, practical_id, actor_role="year_admin"):
    ensure_practical_group_tables(conn)
    _require_year_admin(actor_role)
    cursor = conn.cursor()
    cursor.execute("SELECT class_id FROM academic_practicals WHERE id = ? AND vendor_id = ?", (practical_id, vendor_id))
    row = cursor.fetchone()
    if not row or not class_in_academic_actor_scope(
        conn, vendor_id, actor, actor_role, int(row[0]),
    ):
        raise AcademicLifecycleError("Practical not found", "PRACTICAL_NOT_FOUND", 404)
    cursor.execute("DELETE FROM academic_practical_group_members WHERE vendor_id = ? AND practical_id = ?", (vendor_id, practical_id))
    cursor.execute("DELETE FROM academic_practical_groups WHERE vendor_id = ? AND practical_id = ?", (vendor_id, practical_id))
    cursor.execute("DELETE FROM academic_practicals WHERE vendor_id = ? AND id = ?", (vendor_id, practical_id))


def list_practicals(conn, vendor_id, actor, actor_role="branch_admin"):
    ensure_practical_group_tables(conn)
    cursor = conn.cursor()
    if actor_role == "year_admin":
        scope_join = """JOIN academic_admin_scopes scope ON scope.vendor_id = c.vendor_id
             AND scope.academic_session_id = c.academic_session_id
             AND scope.program_id = c.program_id AND scope.year_of_study = c.year_of_study
             AND LOWER(scope.username) = LOWER(?) AND scope.is_active = 1"""
    elif actor_role == "branch_admin":
        scope_join = """JOIN academic_branch_admin_scopes scope ON scope.vendor_id = c.vendor_id
             AND scope.academic_session_id = c.academic_session_id
             AND scope.program_id = c.program_id
             AND LOWER(scope.username) = LOWER(?) AND scope.is_active = 1"""
    else:
        raise AcademicLifecycleError("Academic administrator permission required", "FORBIDDEN", 403)
    cursor.execute(
        f"""SELECT DISTINCT p.id, p.class_id, p.name, p.subject_name, p.session_type,
                  p.faculty_username, p.room, p.status, c.label AS class_label,
                  c.academic_session_id, c.program_id, c.year_of_study, c.semester,
                  c.division, s.code AS session_code, ap.code AS program_code,
                  s.start_date AS session_start_date
           FROM academic_practicals p
           JOIN classes c ON c.id = p.class_id AND c.vendor_id = p.vendor_id
           {scope_join}
           LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
           LEFT JOIN academic_programs ap ON ap.id = c.program_id AND ap.vendor_id = c.vendor_id
           WHERE p.vendor_id = ?
           ORDER BY session_start_date DESC, ap.code, c.year_of_study, p.name""",
        (actor, vendor_id),
    )
    columns = ["id", "class_id", "name", "subject_name", "session_type", "faculty_username", "room", "status", "class_label", "academic_session_id", "program_id", "year_of_study", "semester", "division", "session_code", "program_code", "session_start_date"]
    practicals = [_dict(row, columns) for row in (cursor.fetchall() or [])]
    for practical in practicals:
        # Used only to produce deterministic cross-session ordering. Keep the
        # public response compatible with clients that consume practical data.
        practical.pop("session_start_date", None)
        cursor.execute(
            """SELECT id, name, sort_order FROM academic_practical_groups
               WHERE vendor_id = ? AND practical_id = ? ORDER BY sort_order, name""",
            (vendor_id, practical["id"]),
        )
        groups = [_dict(row, ["id", "name", "sort_order"]) for row in (cursor.fetchall() or [])]
        for group in groups:
            cursor.execute(
                """SELECT m.person_id, f.name, f.custom_data FROM academic_practical_group_members m
                   JOIN faces f ON f.id = m.person_id AND f.vendor_id = m.vendor_id
                   WHERE m.vendor_id = ? AND m.group_id = ? ORDER BY f.name, f.id""",
                (vendor_id, group["id"]),
            )
            members = []
            for row in cursor.fetchall() or []:
                try:
                    custom = json.loads(row[2] or "{}") if isinstance(row[2], str) else (row[2] or {})
                except (TypeError, ValueError):
                    custom = {}
                members.append({
                    "person_id": int(row[0]), "name": row[1],
                    "roll_number": str(custom.get("roll_number") or ""),
                    "admission_number": str(custom.get("student_id") or custom.get("admission_number") or ""),
                })
            group["members"] = members
            group["student_count"] = len(members)
        practical["groups"] = groups
        practical["student_count"] = sum(group["student_count"] for group in groups)
    return practicals
