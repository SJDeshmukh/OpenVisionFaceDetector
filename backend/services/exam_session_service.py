"""Multi-cohort examination rooms and immutable candidate rosters."""

from __future__ import annotations

from datetime import date, datetime
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.academic_access_service import (
    FACULTY_CAPABLE_ROLES,
    INSTITUTION_ADMIN_ROLES,
    class_in_academic_actor_scope,
)
from services.academic_lifecycle_service import AcademicLifecycleError
from services.tenant_identity_service import find_tenant_account_key, supports_login_email


EXAM_MANAGER_ROLES = set(INSTITUTION_ADMIN_ROLES) | {"branch_admin", "year_admin"}
EXAM_STATUSES = {"DRAFT", "READY", "ACTIVE", "LOCKED", "CANCELLED"}
EXAM_SCOPES = {"BRANCH", "COLLEGE"}
MAX_EXAM_INVIGILATORS = 20


def _exam_is_current(exam, now=None):
    """Return true only while the configured exam window is open."""
    timezone_name = os.environ.get("DEFAULT_TIMEZONE", "Asia/Kolkata")
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        timezone = ZoneInfo("Asia/Kolkata")
    current = now or datetime.now(timezone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone)
    else:
        current = current.astimezone(timezone)
    try:
        start = datetime.fromisoformat(
            f"{str(exam.get('exam_date'))[:10]}T{str(exam.get('start_time'))[:5]}:00"
        ).replace(tzinfo=timezone)
        end = datetime.fromisoformat(
            f"{str(exam.get('exam_date'))[:10]}T{str(exam.get('end_time'))[:5]}:00"
        ).replace(tzinfo=timezone)
    except (TypeError, ValueError):
        return False
    return start <= current <= end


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


def _exam_invigilator_usernames(conn, vendor_id, exam_session_id, legacy_primary=None):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT faculty_username FROM academic_exam_invigilators
           WHERE vendor_id = ? AND exam_session_id = ?
           ORDER BY is_primary DESC, id""",
        (vendor_id, exam_session_id),
    )
    usernames = []
    for row in cursor.fetchall() or []:
        normalized = str(row[0] or "").strip().lower()
        if normalized and normalized not in usernames:
            usernames.append(normalized)
    primary = str(legacy_primary or "").strip().lower()
    if primary and primary not in usernames:
        usernames.insert(0, primary)
    return usernames


def _faculty_is_exam_invigilator(conn, vendor_id, exam_session_id, username, legacy_primary=None):
    normalized = str(username or "").strip().casefold()
    return bool(normalized) and normalized in {
        item.casefold() for item in _exam_invigilator_usernames(
            conn, vendor_id, exam_session_id, legacy_primary,
        )
    }


def can_access_exam_session(conn, vendor_id, username, role, exam_session_id, *, write=False):
    """Authorize a room without accidentally broadening normal class access."""
    role = str(role or "").lower()
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if not exam:
        return False
    if role == "faculty":
        return (
            _faculty_is_exam_invigilator(
                conn, vendor_id, exam_session_id, username,
                exam.get("invigilator_username"),
            )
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


def can_take_exam_attendance(conn, vendor_id, username, role, exam_session_id):
    """Return whether this actor is an assigned examination invigilator."""
    if str(role or "").lower() not in FACULTY_CAPABLE_ROLES:
        return False
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if (
        not exam
        or str(exam.get("status") or "").upper() not in {"READY", "ACTIVE"}
    ):
        return False
    return _faculty_is_exam_invigilator(
        conn, vendor_id, exam_session_id, username,
        exam.get("invigilator_username"),
    )


def exam_attendance_window_open(conn, vendor_id, exam_session_id):
    """Return whether the configured examination time window is open now."""
    exam = _exam_row(conn, vendor_id, exam_session_id)
    return bool(exam and _exam_is_current(exam))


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
                   p.code AS program_code, s.code AS session_code,
                   c.status AS class_status, s.status AS session_status
            FROM classes c
            LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
            LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
            WHERE c.vendor_id = ? AND c.id IN ({marks})""",
        (vendor_id, *class_ids),
    )
    columns = [
        "id", "academic_session_id", "program_id", "year_of_study", "semester",
        "division", "class_year", "branch", "label", "program_code", "session_code",
        "class_status", "session_status",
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
                   c.class_year, c.branch, c.label, p.code AS program_code,
                   e.status AS enrollment_status
            FROM student_enrollments e
            JOIN faces f ON f.id = e.person_id AND f.vendor_id = e.vendor_id
            JOIN classes c ON c.id = e.class_id AND c.vendor_id = e.vendor_id
            LEFT JOIN academic_programs p ON p.id = e.program_id AND p.vendor_id = e.vendor_id
            WHERE e.vendor_id = ? AND e.class_id IN ({marks})
              AND (
                (COALESCE(c.status, 'ACTIVE') = 'ACTIVE' AND e.status = 'ACTIVE')
                OR (
                  COALESCE(c.status, 'ACTIVE') != 'ACTIVE'
                  AND e.status IN ('ACTIVE', 'COMPLETED', 'PROMOTED', 'TRANSFERRED',
                                   'REPEAT', 'GRADUATED', 'LEFT')
                )
              )
              AND COALESCE(f.student_status, 'active') != 'deleted'
              {person_sql}
            ORDER BY e.id DESC""",
        tuple(params),
    )
    columns = [
        "person_id", "enrollment_id", "class_id", "academic_session_id", "program_id",
        "year_of_study", "semester", "division", "roll_number", "name", "display_id",
        "class_year", "branch", "class_label", "program_code", "enrollment_status",
    ]
    # Closed sessions can contain more than one historical enrollment for the
    # same person after a correction or transfer. The newest valid enrollment
    # is the authoritative source for the immutable examination snapshot.
    candidates = []
    seen_people = set()
    for row in cursor.fetchall() or []:
        item = _dict(row, columns)
        person_id = int(item["person_id"])
        if person_id in seen_people:
            continue
        seen_people.add(person_id)
        candidates.append(item)
    candidates.sort(key=lambda item: (
        str(item.get("program_code") or "").casefold(),
        int(item.get("year_of_study") or 0),
        str(item.get("division") or "").casefold(),
        str(item.get("roll_number") or "").casefold(),
        str(item.get("name") or "").casefold(),
    ))
    return candidates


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
    normalized = find_tenant_account_key(conn, vendor_id, normalized) or normalized
    cursor = conn.cursor()
    cursor.execute(
        """SELECT 1 FROM system_users WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
           AND LOWER(role) IN
               ('faculty', 'branch_admin', 'year_admin', 'vendor_admin', 'admin', 'owner')
           LIMIT 1""",
        (vendor_id, normalized),
    )
    if not cursor.fetchone():
        raise AcademicLifecycleError(
            "The selected invigilator is not an active faculty or academic administrator login",
            "INVALID_INVIGILATOR", 409,
        )
    return normalized


def _validate_invigilators(conn, vendor_id, payload):
    raw_usernames = payload.get("invigilator_usernames")
    if raw_usernames is None:
        raw_usernames = [payload.get("invigilator_username")]
    if not isinstance(raw_usernames, list):
        raise AcademicLifecycleError("Invigilating faculty must be provided as a list")

    requested_primary = str(payload.get("invigilator_username") or "").strip().lower()
    unique = []
    for value in raw_usernames:
        normalized = str(value or "").strip().lower()
        if normalized and normalized not in unique:
            unique.append(normalized)
    if requested_primary and requested_primary not in unique:
        unique.insert(0, requested_primary)
    if not unique:
        raise AcademicLifecycleError("Assign at least one invigilating faculty member")
    if len(unique) > MAX_EXAM_INVIGILATORS:
        raise AcademicLifecycleError(
            f"A maximum of {MAX_EXAM_INVIGILATORS} faculty members can be assigned to one examination room"
        )

    validated = [_validate_invigilator(conn, vendor_id, item) for item in unique]
    primary = requested_primary if requested_primary in validated else validated[0]
    return primary, [primary, *[item for item in validated if item != primary]]


def _assert_no_conflicts(conn, vendor_id, exam_id, exam_date, start_time, end_time, room, invigilators, person_ids):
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
    overlapping_invigilators = {}
    for row in overlapping:
        other_id, other_room, other_invigilator = int(row[0]), str(row[1] or ""), str(row[2] or "")
        if other_room.strip().casefold() == room.strip().casefold():
            raise AcademicLifecycleError("This room already has an overlapping examination", "ROOM_CONFLICT", 409)
        overlap_ids.append(other_id)
        overlapping_invigilators.setdefault(other_id, set()).add(other_invigilator.strip().casefold())
    if overlap_ids:
        exam_marks = ",".join("?" for _ in overlap_ids)
        cursor.execute(
            f"""SELECT exam_session_id, faculty_username FROM academic_exam_invigilators
                WHERE vendor_id = ? AND exam_session_id IN ({exam_marks})""",
            (vendor_id, *overlap_ids),
        )
        for row in cursor.fetchall() or []:
            overlapping_invigilators.setdefault(int(row[0]), set()).add(
                str(row[1] or "").strip().casefold()
            )
        requested = {str(item or "").strip().casefold() for item in invigilators}
        if any(requested.intersection(items) for items in overlapping_invigilators.values()):
            raise AcademicLifecycleError(
                "A selected invigilator has another examination at this time",
                "INVIGILATOR_CONFLICT", 409,
            )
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
    invigilator, invigilators = _validate_invigilators(conn, vendor_id, payload)
    status = str(payload.get("status") or "DRAFT").strip().upper()
    if status not in {"DRAFT", "READY"}:
        raise AcademicLifecycleError("A configured examination must be saved as Draft or Ready")

    selected_person_ids = payload.get("candidate_ids")
    selected_person_ids = None if selected_person_ids is None else _positive_ids(selected_person_ids, "Selected candidates")
    candidates = _candidate_rows(conn, vendor_id, class_ids, selected_person_ids)
    if selected_person_ids is not None and len({int(row["person_id"]) for row in candidates}) != len(selected_person_ids):
        raise AcademicLifecycleError(
            "A selected candidate is not enrolled in the chosen session classes",
            "INVALID_CANDIDATE", 409,
        )
    if not candidates:
        raise AcademicLifecycleError("The examination room must contain at least one enrolled student")

    existing = _exam_row(conn, vendor_id, exam_id) if exam_id else None
    if exam_id and not existing:
        raise AcademicLifecycleError("Examination room not found", "NOT_FOUND", 404)
    if existing and str(existing.get("status") or "").upper() not in {"DRAFT", "READY"}:
        raise AcademicLifecycleError("Active or locked examination rooms cannot be reconfigured", "EXAM_LOCKED", 409)
    if existing and not can_access_exam_session(conn, vendor_id, username, role, exam_id, write=True):
        raise AcademicLifecycleError("Examination room not found", "FORBIDDEN", 403)

    _assert_no_conflicts(
        conn, vendor_id, exam_id, exam_date, start_time, end_time,
        room, invigilators, [int(item["person_id"]) for item in candidates],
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
    cursor.execute(
        "DELETE FROM academic_exam_invigilators WHERE vendor_id = ? AND exam_session_id = ?",
        (vendor_id, exam_id),
    )
    for faculty_username in invigilators:
        cursor.execute(
            """INSERT INTO academic_exam_invigilators
               (vendor_id, exam_session_id, faculty_username, is_primary, assigned_by)
               VALUES (?, ?, ?, ?, ?)""",
            (vendor_id, exam_id, faculty_username, int(faculty_username == invigilator), username),
        )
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
                  c.year_of_study, c.semester, c.academic_session_id,
                  c.program_id, p.code AS program_code, p.name AS program_name,
                  s.code AS session_code, c.status AS class_status,
                  s.status AS session_status
           FROM academic_exam_session_classes ec
           JOIN classes c ON c.id = ec.class_id AND c.vendor_id = ec.vendor_id
           LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
           LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
           WHERE ec.vendor_id = ? AND ec.exam_session_id = ? ORDER BY p.code, c.year_of_study, c.division""",
        (vendor_id, exam_id),
    )
    class_columns = [
        "id", "label", "class_year", "division", "branch", "year_of_study",
        "semester", "academic_session_id", "program_id", "program_code",
        "program_name", "session_code", "class_status", "session_status",
    ]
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
    invigilator_email = "COALESCE(NULLIF(u.login_email, ''), ai.faculty_username)" if supports_login_email(conn) else "ai.faculty_username"
    cursor.execute(
        f"""SELECT {invigilator_email} AS username,
                  ai.is_primary AS is_primary, f.name AS name
           FROM academic_exam_invigilators ai
           LEFT JOIN system_users u ON LOWER(u.username) = LOWER(ai.faculty_username)
             AND u.vendor_id = ai.vendor_id
           LEFT JOIN faces f ON f.id = u.person_id AND f.vendor_id = u.vendor_id
           WHERE ai.vendor_id = ? AND ai.exam_session_id = ?
           ORDER BY ai.is_primary DESC, ai.id""",
        (vendor_id, exam_id),
    )
    invigilators = [
        _dict(row, ["username", "is_primary", "name"])
        for row in (cursor.fetchall() or [])
    ]
    if not invigilators and exam.get("invigilator_username"):
        invigilators = [{
            "username": exam["invigilator_username"], "is_primary": 1, "name": None,
        }]
    detail["invigilators"] = invigilators
    detail["invigilator_usernames"] = [item["username"] for item in invigilators]
    detail["classes"] = classes
    detail["candidates"] = candidates
    detail["candidate_count"] = len(candidates)
    detail["present_count"] = sum(1 for item in candidates if str(item.get("status")).lower() == "present")
    detail["is_assigned_invigilator"] = _faculty_is_exam_invigilator(
        conn, vendor_id, int(exam["id"]), username,
        exam.get("invigilator_username"),
    )
    detail["attendance_window_open"] = _exam_is_current(exam)
    detail["can_manage"] = role in EXAM_MANAGER_ROLES and can_access_exam_session(
        conn, vendor_id, username, role, exam_id, write=True,
    )
    detail["can_take_attendance"] = bool(
        detail["is_assigned_invigilator"]
        and str(exam.get("status") or "").upper() in {"READY", "ACTIVE"}
        and detail["attendance_window_open"]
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
        where.append(
            """(LOWER(e.invigilator_username) = LOWER(?) OR EXISTS (
                   SELECT 1 FROM academic_exam_invigilators ai
                   WHERE ai.vendor_id = e.vendor_id AND ai.exam_session_id = e.id
                     AND LOWER(ai.faculty_username) = LOWER(?)))"""
        )
        params.extend([username, username])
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
            _exam_invigilator_usernames(
                conn, vendor_id, exam_session_id,
                exam.get("invigilator_username"),
            ),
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
    if str(exam.get("status") or "").upper() not in {"DRAFT", "READY"}:
        raise AcademicLifecycleError("Only unused Draft or Ready examination rooms can be deleted", "EXAM_IN_USE", 409)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT 1 FROM academic_exam_attendance WHERE vendor_id = ? AND exam_session_id = ? LIMIT 1",
        (vendor_id, exam_session_id),
    )
    has_attendance = bool(cursor.fetchone())
    cursor.execute(
        "SELECT 1 FROM class_batches WHERE vendor_id = ? AND exam_session_id = ? LIMIT 1",
        (vendor_id, exam_session_id),
    )
    if has_attendance or cursor.fetchone():
        raise AcademicLifecycleError(
            "This examination room already contains attendance processing history and cannot be deleted",
            "EXAM_IN_USE", 409,
        )
    cursor.execute("DELETE FROM academic_exam_attendance WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_candidates WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_session_classes WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_invigilators WHERE vendor_id = ? AND exam_session_id = ?", (vendor_id, exam_session_id))
    cursor.execute("DELETE FROM academic_exam_sessions WHERE vendor_id = ? AND id = ?", (vendor_id, exam_session_id))


def save_exam_attendance(conn, vendor_id, username, role, exam_session_id, entries):
    role = str(role or "").lower()
    if role not in FACULTY_CAPABLE_ROLES:
        raise AcademicLifecycleError("Exam attendance marking permission required", "FORBIDDEN", 403)
    if not can_take_exam_attendance(conn, vendor_id, username, role, exam_session_id):
        raise AcademicLifecycleError("Examination room not found", "NOT_FOUND", 404)
    exam = _exam_row(conn, vendor_id, exam_session_id)
    if str(exam.get("status") or "").upper() not in {"READY", "ACTIVE"}:
        raise AcademicLifecycleError("This examination room is not open for attendance", "EXAM_NOT_OPEN", 409)
    if not _exam_is_current(exam):
        raise AcademicLifecycleError(
            "Attendance can be marked only during the configured examination time",
            "EXAM_OUTSIDE_TIME_WINDOW", 409,
        )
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
