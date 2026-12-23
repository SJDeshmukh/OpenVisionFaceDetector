"""Multi-cohort examination rooms and immutable candidate rosters."""

from __future__ import annotations

from datetime import date

from services.academic_access_service import (
    INSTITUTION_ADMIN_ROLES,
    class_in_academic_actor_scope,
)
from services.academic_lifecycle_service import AcademicLifecycleError


EXAM_MANAGER_ROLES = set(INSTITUTION_ADMIN_ROLES) | {"branch_admin", "year_admin"}
EXAM_STATUSES = {"DRAFT", "READY", "ACTIVE", "LOCKED", "CANCELLED"}
EXAM_SCOPES = {"BRANCH", "COLLEGE"}


def _dict(row, columns):
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns, row))


def _clean_text(value, label, maximum, *, required=True):
    normalized = " ".join(str(value or "").strip().split())
    if required and not normalized:
        raise AcademicLifecycleError(f"{label} is required")
    if len(normalized) > maximum:
        raise AcademicLifecycleError(f"{label} must be {maximum} characters or fewer")
    return normalized


def _positive_ids(values, label):
    result = []
    for value in values or []:
        try:
            normalized = int(value)
        except (TypeError, ValueError):
            raise AcademicLifecycleError(f"{label} contains an invalid identifier")
        if normalized <= 0:
            raise AcademicLifecycleError(f"{label} contains an invalid identifier")
        if normalized not in result:
            result.append(normalized)
    return result


def _normalize_date(value):
    try:
        return date.fromisoformat(str(value or "").strip()).isoformat()
    except (TypeError, ValueError):
        raise AcademicLifecycleError("Exam date must use YYYY-MM-DD")


def _normalize_time(value, label):
    normalized = str(value or "").strip()[:5]
    parts = normalized.split(":")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (IndexError, TypeError, ValueError):
        raise AcademicLifecycleError(f"{label} must use HH:MM")
    if hour not in range(24) or minute not in range(60):
        raise AcademicLifecycleError(f"{label} must use HH:MM")
    return f"{hour:02d}:{minute:02d}"


def _exam_row(conn, vendor_id, exam_session_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, vendor_id, academic_session_id, scope_type, exam_name,
                  paper_code, paper_name, exam_date, start_time, end_time,
                  room, invigilator_username, status, created_by, created_at, updated_at
           FROM academic_exam_sessions WHERE id = ? AND vendor_id = ?""",
        (exam_session_id, vendor_id),
    )
    row = cursor.fetchone()
    return _dict(row, [
        "id", "vendor_id", "academic_session_id", "scope_type", "exam_name",
        "paper_code", "paper_name", "exam_date", "start_time", "end_time",
        "room", "invigilator_username", "status", "created_by", "created_at", "updated_at",
    ]) if row else None


def _exam_class_ids(conn, vendor_id, exam_session_id):
    cursor = conn.cursor()
    cursor.execute(
        "SELECT class_id FROM academic_exam_session_classes WHERE vendor_id = ? AND exam_session_id = ? ORDER BY class_id",
        (vendor_id, exam_session_id),
    )
    return [int(row[0]) for row in (cursor.fetchall() or [])]


def can_access_exam_session(conn, vendor_id, username, role, exam_session_id, *, write=False):
    """Authorize a room without accidentally broadening normal class access."""
    role = str(role or "").lower()
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if not exam:
        return False
    if role == "faculty":
        return (
            str(exam.get("invigilator_username") or "").strip().casefold()
            == str(username or "").strip().casefold()
            and str(exam.get("status") or "").upper() in {"READY", "ACTIVE"}
        )
    if role in INSTITUTION_ADMIN_ROLES:
        return True
    if role not in {"branch_admin", "year_admin"}:
        return False
    if write and str(exam.get("status") or "").upper() not in {"DRAFT", "READY", "ACTIVE"}:
        return False
    class_ids = _exam_class_ids(conn, vendor_id, exam_session_id)
    return bool(class_ids) and all(
        class_in_academic_actor_scope(conn, vendor_id, username, role, class_id)
        for class_id in class_ids
    )


def exam_candidate_ids(conn, vendor_id, exam_session_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT person_id FROM academic_exam_candidates
           WHERE vendor_id = ? AND exam_session_id = ? AND is_active = 1 ORDER BY person_id""",
        (vendor_id, exam_session_id),
    )
    return [int(row[0]) for row in (cursor.fetchall() or [])]


def exam_candidate_allowed(conn, vendor_id, exam_session_id, person_id):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM academic_exam_candidates
           WHERE vendor_id = ? AND exam_session_id = ? AND person_id = ? AND is_active = 1 LIMIT 1""",
        (vendor_id, exam_session_id, person_id),
    )
    return bool(cursor.fetchone())


def _load_classes(conn, vendor_id, class_ids):
    if not class_ids:
        raise AcademicLifecycleError("Select at least one class for the examination room")
    cursor = conn.cursor()
    marks = ",".join("?" for _ in class_ids)
    cursor.execute(
        f"""SELECT c.id, c.academic_session_id, c.program_id, c.year_of_study,
                   c.semester, c.division, c.class_year, c.branch, c.label,
                   p.code AS program_code, s.code AS session_code
            FROM classes c
            LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
            LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
            WHERE c.vendor_id = ? AND c.id IN ({marks}) AND COALESCE(c.status, 'ACTIVE') = 'ACTIVE'""",
        (vendor_id, *class_ids),
    )
    columns = [
        "id", "academic_session_id", "program_id", "year_of_study", "semester",
        "division", "class_year", "branch", "label", "program_code", "session_code",
    ]
    rows = [_dict(row, columns) for row in (cursor.fetchall() or [])]
    if len(rows) != len(class_ids):
        raise AcademicLifecycleError("One or more selected classes are unavailable", "INVALID_CLASS", 409)
    return rows


def _candidate_rows(conn, vendor_id, class_ids, person_ids=None):
    cursor = conn.cursor()
    marks = ",".join("?" for _ in class_ids)
    params = [vendor_id, *class_ids]
    person_sql = ""
    if person_ids is not None:
        if not person_ids:
            return []
        person_marks = ",".join("?" for _ in person_ids)
        person_sql = f" AND e.person_id IN ({person_marks})"
        params.extend(person_ids)
    cursor.execute(
        f"""SELECT e.person_id, e.id AS enrollment_id, e.class_id,
                   e.academic_session_id, e.program_id, e.year_of_study,
                   e.semester, e.division, e.roll_number, f.name, f.display_id,
                   c.class_year, c.branch, c.label, p.code AS program_code
            FROM student_enrollments e
            JOIN faces f ON f.id = e.person_id AND f.vendor_id = e.vendor_id
            JOIN classes c ON c.id = e.class_id AND c.vendor_id = e.vendor_id
            LEFT JOIN academic_programs p ON p.id = e.program_id AND p.vendor_id = e.vendor_id
            WHERE e.vendor_id = ? AND e.class_id IN ({marks})
              AND e.status = 'ACTIVE' AND COALESCE(f.student_status, 'active') != 'deleted'
              {person_sql}
            ORDER BY p.code, e.year_of_study, e.division, e.roll_number, f.name""",
        tuple(params),
    )
    columns = [
        "person_id", "enrollment_id", "class_id", "academic_session_id", "program_id",
        "year_of_study", "semester", "division", "roll_number", "name", "display_id",
        "class_year", "branch", "class_label", "program_code",
    ]
    return [_dict(row, columns) for row in (cursor.fetchall() or [])]


def preview_exam_candidates(conn, vendor_id, username, role, payload):
    role = str(role or "").lower()
    if role not in EXAM_MANAGER_ROLES:
        raise AcademicLifecycleError("Exam-room configuration permission required", "FORBIDDEN", 403)
    class_ids = _positive_ids(payload.get("class_ids"), "Selected classes")
    classes = _load_classes(conn, vendor_id, class_ids)
    for item in classes:
        if not class_in_academic_actor_scope(conn, vendor_id, username, role, int(item["id"])):
            raise AcademicLifecycleError("A selected class is outside your academic scope", "FORBIDDEN", 403)
    candidates = _candidate_rows(conn, vendor_id, class_ids)
    return {"classes": classes, "candidates": candidates}


def _validate_invigilator(conn, vendor_id, username):
    normalized = str(username or "").strip().lower()
    if not normalized:
        raise AcademicLifecycleError("Assign an invigilating faculty member")
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM system_users WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
           AND LOWER(role) = 'faculty' LIMIT 1""",
        (vendor_id, normalized),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError("The selected invigilator is not an active faculty login", "INVALID_INVIGILATOR", 409)
    return normalized


def _assert_no_conflicts(conn, vendor_id, exam_id, exam_date, start_time, end_time, room, invigilator, person_ids):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, room, invigilator_username FROM academic_exam_sessions
           WHERE vendor_id = ? AND exam_date = ? AND id != ?
             AND status NOT IN ('CANCELLED', 'DRAFT')
             AND start_time < ? AND end_time > ?""",
        (vendor_id, exam_date, int(exam_id or 0), end_time, start_time),
    )
    overlapping = cursor.fetchall() or []
    overlap_ids = []
    for row in overlapping:
        other_id, other_room, other_invigilator = int(row[0]), str(row[1] or ""), str(row[2] or "")
        if other_room.strip().casefold() == room.strip().casefold():
            raise AcademicLifecycleError("This room already has an overlapping examination", "ROOM_CONFLICT", 409)
        if other_invigilator.strip().casefold() == invigilator.strip().casefold():
            raise AcademicLifecycleError("The selected invigilator has another examination at this time", "INVIGILATOR_CONFLICT", 409)
        overlap_ids.append(other_id)
    if overlap_ids and person_ids:
        exam_marks = ",".join("?" for _ in overlap_ids)
        person_marks = ",".join("?" for _ in person_ids)
        cursor.execute(
            f"""SELECT COUNT(*) FROM academic_exam_candidates
                WHERE vendor_id = ? AND exam_session_id IN ({exam_marks})
                  AND person_id IN ({person_marks}) AND is_active = 1""",
            (vendor_id, *overlap_ids, *person_ids),
        )
        if int((cursor.fetchone() or [0])[0] or 0):
            raise AcademicLifecycleError(
                "One or more students are already assigned to another examination at this time",
                "CANDIDATE_CONFLICT", 409,
            )


def save_exam_session(conn, vendor_id, username, role, payload):
    role = str(role or "").lower()
    if role not in EXAM_MANAGER_ROLES:
        raise AcademicLifecycleError("Exam-room configuration permission required", "FORBIDDEN", 403)
    exam_id = int(payload.get("id") or 0)
    scope_type = str(payload.get("scope_type") or "BRANCH").strip().upper()
    if scope_type not in EXAM_SCOPES:
        raise AcademicLifecycleError("Exam scope must be Branch or College")
    if scope_type == "COLLEGE" and role not in INSTITUTION_ADMIN_ROLES:
        raise AcademicLifecycleError("Only the College Admin can combine multiple branches", "FORBIDDEN", 403)
    class_ids = _positive_ids(payload.get("class_ids"), "Selected classes")
    classes = _load_classes(conn, vendor_id, class_ids)
    for item in classes:
        if not class_in_academic_actor_scope(conn, vendor_id, username, role, int(item["id"])):
            raise AcademicLifecycleError("A selected class is outside your academic scope", "FORBIDDEN", 403)
    session_ids = {int(item.get("academic_session_id") or 0) for item in classes}
    if len(session_ids) != 1 or 0 in session_ids:
        raise AcademicLifecycleError("All selected classes must belong to the same academic session")
    program_ids = {int(item.get("program_id") or 0) for item in classes}
    if scope_type == "BRANCH" and len(program_ids) > 1:
        raise AcademicLifecycleError("Use College scope when combining multiple branches")

    exam_name = _clean_text(payload.get("exam_name"), "Exam name", 120)
    paper_code = _clean_text(payload.get("paper_code"), "Paper code", 60, required=False)
    paper_name = _clean_text(payload.get("paper_name"), "Paper name", 150)
    exam_date = _normalize_date(payload.get("exam_date"))
    start_time = _normalize_time(payload.get("start_time"), "Start time")
    end_time = _normalize_time(payload.get("end_time"), "End time")
    if end_time <= start_time:
        raise AcademicLifecycleError("End time must be later than start time")
    room = _clean_text(payload.get("room"), "Exam room", 80)
    invigilator = _validate_invigilator(conn, vendor_id, payload.get("invigilator_username"))
    status = str(payload.get("status") or "DRAFT").strip().upper()
    if status not in {"DRAFT", "READY"}:
        raise AcademicLifecycleError("A configured examination must be saved as Draft or Ready")

    selected_person_ids = payload.get("candidate_ids")
    selected_person_ids = None if selected_person_ids is None else _positive_ids(selected_person_ids, "Selected candidates")
    candidates = _candidate_rows(conn, vendor_id, class_ids, selected_person_ids)
    if selected_person_ids is not None and len({int(row["person_id"]) for row in candidates}) != len(selected_person_ids):
        raise AcademicLifecycleError("A selected candidate is not actively enrolled in the chosen classes", "INVALID_CANDIDATE", 409)
    if not candidates:
        raise AcademicLifecycleError("The examination room must contain at least one active student")

    existing = _exam_row(conn, vendor_id, exam_id) if exam_id else None
    if exam_id and not existing:
        raise AcademicLifecycleError("Examination room not found", "NOT_FOUND", 404)
    if existing and str(existing.get("status") or "").upper() not in {"DRAFT", "READY"}:
        raise AcademicLifecycleError("Active or locked examination rooms cannot be reconfigured", "EXAM_LOCKED", 409)
    if existing and not can_access_exam_session(conn, vendor_id, username, role, exam_id, write=True):
        raise AcademicLifecycleError("Examination room not found", "FORBIDDEN", 403)

    _assert_no_conflicts(
        conn, vendor_id, exam_id, exam_date, start_time, end_time,
        room, invigilator, [int(item["person_id"]) for item in candidates],
    )
    cursor = conn.cursor()
    if existing:
        cursor.execute(
            """UPDATE academic_exam_sessions SET academic_session_id = ?, scope_type = ?, exam_name = ?,
                      paper_code = ?, paper_name = ?, exam_date = ?, start_time = ?, end_time = ?,
                      room = ?, invigilator_username = ?, status = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ?""",
            (next(iter(session_ids)), scope_type, exam_name, paper_code, paper_name, exam_date,
             start_time, end_time, room, invigilator, status, exam_id, vendor_id),
        )
        cursor.execute("DELETE FROM academic_exam_session_classes WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_id))
        cursor.execute("DELETE FROM academic_exam_candidates WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_id))
    else:
        cursor.execute(
            """INSERT INTO academic_exam_sessions
               (vendor_id, academic_session_id, scope_type, exam_name, paper_code, paper_name,
                exam_date, start_time, end_time, room, invigilator_username, status, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, next(iter(session_ids)), scope_type, exam_name, paper_code, paper_name,
             exam_date, start_time, end_time, room, invigilator, status, username),
        )
        exam_id = int(cursor.lastrowid)
    for class_id in class_ids:
        cursor.execute(
            """INSERT INTO academic_exam_session_classes
               (vendor_id, exam_session_id, class_id, added_by) VALUES (?, ?, ?, ?)""",
            (vendor_id, exam_id, class_id, username),
        )
    for item in candidates:
        cursor.execute(
            """INSERT INTO academic_exam_candidates
               (vendor_id, exam_session_id, person_id, enrollment_id, class_id,
                academic_session_id, program_id, year_of_study, semester, division,
                roll_number, source, is_active, added_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'CLASS_ROSTER', 1, ?)""",
            (vendor_id, exam_id, item["person_id"], item["enrollment_id"], item["class_id"],
             item["academic_session_id"], item["program_id"], item["year_of_study"],
             item["semester"], item["division"], item["roll_number"], username),
        )
    return exam_id


def _session_detail(conn, exam, username, role):
    vendor_id, exam_id = int(exam["vendor_id"]), int(exam["id"])
    cursor = conn.cursor()
    cursor.execute(
        """SELECT c.id, c.label, c.class_year, c.division, c.branch,
                  c.year_of_study, c.semester, p.code AS program_code,
                  p.name AS program_name, s.code AS session_code
           FROM academic_exam_session_classes ec
           JOIN classes c ON c.id = ec.class_id AND c.vendor_id = ec.vendor_id
           LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
           LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
           WHERE ec.vendor_id = ? AND ec.exam_session_id = ? ORDER BY p.code, c.year_of_study, c.division""",
        (vendor_id, exam_id),
    )
    class_columns = ["id", "label", "class_year", "division", "branch", "year_of_study", "semester", "program_code", "program_name", "session_code"]
    classes = [_dict(row, class_columns) for row in (cursor.fetchall() or [])]
    visible_class_ids = {int(item["id"]) for item in classes}
    if role in {"branch_admin", "year_admin"}:
        visible_class_ids = {
            class_id for class_id in visible_class_ids
            if class_in_academic_actor_scope(conn, vendor_id, username, role, class_id)
        }
        classes = [item for item in classes if int(item["id"]) in visible_class_ids]

    cursor.execute(
        """SELECT ec.person_id, ec.enrollment_id, ec.class_id, ec.year_of_study,
                  ec.semester, ec.division, ec.roll_number, f.name, f.display_id,
                  p.code AS program_code, c.label AS class_label,
                  COALESCE(a.status, 'absent') AS attendance_status, a.marked_at
           FROM academic_exam_candidates ec
           JOIN faces f ON f.id = ec.person_id AND f.vendor_id = ec.vendor_id
           LEFT JOIN academic_programs p ON p.id = ec.program_id AND p.vendor_id = ec.vendor_id
           LEFT JOIN classes c ON c.id = ec.class_id AND c.vendor_id = ec.vendor_id
           LEFT JOIN academic_exam_attendance a ON a.vendor_id = ec.vendor_id
             AND a.exam_session_id = ec.exam_session_id AND a.person_id = ec.person_id
           WHERE ec.vendor_id = ? AND ec.exam_session_id = ? AND ec.is_active = 1
           ORDER BY p.code, ec.year_of_study, ec.division, ec.roll_number, f.name""",
        (vendor_id, exam_id),
    )
    candidate_columns = [
        "person_id", "enrollment_id", "class_id", "year_of_study", "semester",
        "division", "roll_number", "name", "display_id", "program_code",
        "class_label", "status", "marked_at",
    ]
    candidates = [_dict(row, candidate_columns) for row in (cursor.fetchall() or [])]
    if role in {"branch_admin", "year_admin"}:
        candidates = [item for item in candidates if int(item.get("class_id") or 0) in visible_class_ids]
    detail = dict(exam)
    detail["classes"] = classes
    detail["candidates"] = candidates
    detail["candidate_count"] = len(candidates)
    detail["present_count"] = sum(1 for item in candidates if str(item.get("status")).lower() == "present")
    detail["can_manage"] = role in EXAM_MANAGER_ROLES and can_access_exam_session(
        conn, vendor_id, username, role, exam_id, write=True,
    )
    return detail


def list_exam_sessions(conn, vendor_id, username, role, *, exam_session_id=None):
    role = str(role or "").lower()
    if role not in EXAM_MANAGER_ROLES | {"faculty"}:
        raise AcademicLifecycleError("Examination-room access is unavailable for this role", "FORBIDDEN", 403)
    cursor = conn.cursor()
    params = [vendor_id]
    where = ["e.vendor_id = ?"]
    if exam_session_id:
        where.append("e.id = ?")
        params.append(int(exam_session_id))
    if role == "faculty":
        where.append("LOWER(e.invigilator_username) = LOWER(?)")
        params.append(username)
    cursor.execute(
        f"""SELECT e.id, e.vendor_id, e.academic_session_id, e.scope_type, e.exam_name,
                   e.paper_code, e.paper_name, e.exam_date, e.start_time, e.end_time,
                   e.room, e.invigilator_username, e.status, e.created_by, e.created_at, e.updated_at,
                   s.code AS session_code
            FROM academic_exam_sessions e
            LEFT JOIN academic_sessions s ON s.id = e.academic_session_id AND s.vendor_id = e.vendor_id
            WHERE {' AND '.join(where)} ORDER BY e.exam_date DESC, e.start_time DESC, e.id DESC""",
        tuple(params),
    )
    columns = [
        "id", "vendor_id", "academic_session_id", "scope_type", "exam_name", "paper_code",
        "paper_name", "exam_date", "start_time", "end_time", "room", "invigilator_username",
        "status", "created_by", "created_at", "updated_at", "session_code",
    ]
    result = []
    for row in cursor.fetchall() or []:
        exam = _dict(row, columns)
        if hasattr(exam.get("exam_date"), "isoformat"):
            exam["exam_date"] = exam["exam_date"].isoformat()
        for key in ("start_time", "end_time"):
            if exam.get(key) is not None:
                exam[key] = str(exam[key])[:5]
        if role in {"branch_admin", "year_admin"}:
            class_ids = _exam_class_ids(conn, vendor_id, int(exam["id"]))
            if not any(class_in_academic_actor_scope(conn, vendor_id, username, role, class_id) for class_id in class_ids):
                continue
        result.append(_session_detail(conn, exam, username, role))
    return result


def update_exam_status(conn, vendor_id, username, role, exam_session_id, status):
    role = str(role or "").lower()
    status = str(status or "").strip().upper()
    if status not in EXAM_STATUSES:
        raise AcademicLifecycleError("Invalid examination status")
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if not exam or not can_access_exam_session(conn, vendor_id, username, role, exam_session_id, write=True):
        raise AcademicLifecycleError("Examination room not found", "NOT_FOUND", 404)
    current = str(exam.get("status") or "DRAFT").upper()
    transitions = {
        "DRAFT": {"READY", "CANCELLED"},
        "READY": {"DRAFT", "ACTIVE", "CANCELLED"},
        "ACTIVE": {"LOCKED"},
        "LOCKED": set(),
        "CANCELLED": set(),
    }
    if status == current:
        return status
    if status not in transitions.get(current, set()):
        raise AcademicLifecycleError(f"Cannot change an examination from {current} to {status}", "INVALID_STATUS", 409)
    if role == "faculty" and not (current == "READY" and status == "ACTIVE"):
        raise AcademicLifecycleError("Faculty can only start an assigned ready examination", "FORBIDDEN", 403)
    if status == "READY":
        _assert_no_conflicts(
            conn,
            vendor_id,
            int(exam_session_id),
            str(exam.get("exam_date") or ""),
            str(exam.get("start_time") or "")[:5],
            str(exam.get("end_time") or "")[:5],
            str(exam.get("room") or ""),
            str(exam.get("invigilator_username") or ""),
            exam_candidate_ids(conn, vendor_id, exam_session_id),
        )
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE academic_exam_sessions SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?",
        (status, exam_session_id, vendor_id),
    )
    return status


def delete_exam_session(conn, vendor_id, username, role, exam_session_id):
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if not exam or not can_access_exam_session(conn, vendor_id, username, role, exam_session_id, write=True):
        raise AcademicLifecycleError("Examination room not found", "NOT_FOUND", 404)
    if str(exam.get("status") or "").upper() != "DRAFT":
        raise AcademicLifecycleError("Only draft examination rooms can be deleted", "EXAM_IN_USE", 409)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM academic_exam_attendance WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_candidates WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_session_classes WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_sessions WHERE vendor_id = ? AND id = ?", (vendor_id, exam_session_id))


def save_exam_attendance(conn, vendor_id, username, role, exam_session_id, entries):
    role = str(role or "").lower()
    if role not in set(INSTITUTION_ADMIN_ROLES) | {"faculty"}:
        raise AcademicLifecycleError("Exam attendance marking permission required", "FORBIDDEN", 403)
    if not can_access_exam_session(conn, vendor_id, username, role, exam_session_id, write=True):
        raise AcademicLifecycleError("Examination room not found", "NOT_FOUND", 404)
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if str(exam.get("status") or "").upper() not in {"READY", "ACTIVE"}:
        raise AcademicLifecycleError("This examination room is not open for attendance", "EXAM_NOT_OPEN", 409)
    cursor = conn.cursor()
    marked = 0
    for entry in entries or []:
        try:
            person_id = int(entry.get("person_id"))
        except (AttributeError, TypeError, ValueError):
            raise AcademicLifecycleError("Attendance contains an invalid student")
        if not exam_candidate_allowed(conn, vendor_id, exam_session_id, person_id):
            raise AcademicLifecycleError("A student is outside this examination-room roster", "INVALID_CANDIDATE", 409)
        status = str(entry.get("status") or "present").strip().lower()
        if status not in {"present", "absent"}:
            raise AcademicLifecycleError("Attendance status must be present or absent")
        cursor.execute(
            """INSERT INTO academic_exam_attendance
               (vendor_id, exam_session_id, person_id, status, marked_at, marked_by, evidence_image)
               VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?)
               ON CONFLICT(vendor_id, exam_session_id, person_id) DO UPDATE SET
                 status = excluded.status, marked_at = excluded.marked_at,
                 marked_by = excluded.marked_by, evidence_image = excluded.evidence_image,
                 updated_at = CURRENT_TIMESTAMP""",
            (vendor_id, exam_session_id, person_id, status, username, entry.get("image") or ""),
        )
        marked += 1
    if str(exam.get("status") or "").upper() == "READY" and marked:
        cursor.execute(
            "UPDATE academic_exam_sessions SET status = 'ACTIVE', updated_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?",
            (exam_session_id, vendor_id),
        )
    return marked
