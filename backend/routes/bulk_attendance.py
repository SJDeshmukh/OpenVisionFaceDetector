"""
Bulk Attendance (Lecture-based) routes
---------------------------------------
- Superadmin configures custom registration fields per vendor
- Vendor creates lectures and marks students present/absent per lecture
- Parents view their child's lecture attendance
"""
import csv
import io
import json
import sqlite3
import logging
import traceback
import uuid as _uuid
import threading as _threading
import time as _time
from flask import Blueprint, request, jsonify, g, current_app, make_response
from datetime import date, datetime, timedelta
from services.auth_service import authenticate_vendor_access, require_auth, verify_token, extract_token
from db_factory import get_db_connection, set_row_factory
from utils import cache_delete_vendor_prefix, require_feature, vendor_has_feature
from services.person_scope_service import (
    class_scope_for,
    class_scope_matches,
    is_school_hostel,
    parse_custom_data,
    person_type_for,
    vendor_vertical,
)
from services.attendance_ingestion_service import (
    AttendanceEventIngestionService,
    LegacyAttendanceEvent,
)
from services.academic_report_service import academic_report_dates, lecture_matches_academic_class
from services.subscription_capacity_service import SubscriptionCapacityError, assert_face_profile_capacity
from services.display_id_service import acquire_vendor_mutation_locks
from storage import compact_image_data_url
from domain.attendance import AttendanceEventSource
from services.academic_access_service import (
    FACULTY_CAPABLE_ROLES,
    INSTITUTION_ADMIN_ROLES,
    branch_admin_can_access_student,
    class_in_academic_actor_scope,
    ensure_academic_access_tables,
    faculty_can_access_class,
    faculty_can_access_student,
    faculty_can_use_class_subject,
    list_academic_access,
    list_faculty_assigned_classes,
)

logger = logging.getLogger(__name__)
bulk_attendance_bp = Blueprint('bulk_attendance', __name__)
FACULTY_ATTENDANCE_ROLES = set(FACULTY_CAPABLE_ROLES)

# ── Async scan job store ───────────────────────────────────────────────────────
_SCAN_JOBS: dict = {}
_SCAN_JOBS_LOCK = _threading.Lock()


def _get_faculty_identifiers(c, username, vendor_id):
    """Fetch all possible strings that identify this faculty member (username, name, email)."""
    ids = {str(username or "").lower().strip()}
    if not username: return list(ids)
    
    # Try multiple ways to find the faculty's profile in the faces table
    f_row = None
    
    # 1. Direct link via person_id in system_users
    c.execute(
        """SELECT f.name, f.phone, f.custom_data, f.id
           FROM faces f
           JOIN system_users su ON su.person_id = f.id
           WHERE su.username = ? AND su.vendor_id = ? AND f.vendor_id = ?""",
        (username, vendor_id, vendor_id),
    )
    f_row = c.fetchone()
    
    # 2. If no direct link, search for any face where name or phone or custom_data matches username
    if not f_row:
        # Search name/phone directly first
        c.execute(
            """SELECT name, phone, custom_data, id FROM faces
               WHERE vendor_id = ? AND (LOWER(name) = ? OR phone = ?)""",
            (vendor_id, username.lower(), username),
        )
        f_row = c.fetchone()
        
    if not f_row:
        # Search in custom_data (SQL LIKE is faster than Python loop)
        search_pattern = f'%"{username}"%'
        c.execute(
            "SELECT name, phone, custom_data, id FROM faces WHERE vendor_id = ? AND custom_data LIKE ? LIMIT 1",
            (vendor_id, search_pattern),
        )
        f_row = c.fetchone()

    if f_row:
        # Extract name, phone, email
        name = f_row[0] if not hasattr(f_row, 'keys') else f_row['name']
        phone = f_row[1] if not hasattr(f_row, 'keys') else f_row['phone']
        cd_raw = f_row[2] if not hasattr(f_row, 'keys') else f_row['custom_data']
        
        if name: ids.add(str(name).lower().strip())
        if phone: ids.add(str(phone).lower().strip())
        try:
            cd = json.loads(cd_raw) if isinstance(cd_raw, str) else (cd_raw or {})
            email = cd.get('email') or cd.get('Email') or cd.get('username')
            if email: ids.add(str(email).lower().strip())
        except: pass
        
    return [i for i in ids if i]

def _faculty_matches(mapped_faculty: str, user_ids: list) -> bool:
    """True if mapped_faculty matches any of the current user's identifiers."""
    a = (mapped_faculty or "").lower().strip()
    if not a or not user_ids: return False
    a_local = a.split("@")[0]
    for b in user_ids:
        if a == b: return True
        b_local = b.split("@")[0]
        if a_local == b_local or a_local == b or a == b_local:
            return True
    return False


def _faculty_can_use_scope(c, vendor_id, username, class_year, division, branch, subject):
    """Authorize a faculty member against normalized class/subject assignments."""
    return faculty_can_use_class_subject(
        c, vendor_id, username, class_year, division, branch, subject,
    )

def _cleanup_scan_jobs():
    now = _time.time()
    with _SCAN_JOBS_LOCK:
        expired = [k for k, v in _SCAN_JOBS.items() if now - v.get("created_at", 0) > 600]
        for k in expired:
            del _SCAN_JOBS[k]


def _run_scan_job(job_id: str, raw: bytes, params: dict, vendor_id: int):
    try:
        from services.face_service import _detect_faces_from_bytes
        params = dict(params or {})
        params["person_type"] = "student"
        faces_raw, _ = _detect_faces_from_bytes(raw, params, vendor_id)
    except Exception as exc:
        logger.warning("async scan job %s error: %s", job_id, exc)
        faces_raw = []

    results = []
    for face in faces_raw:
        suggestions = face.get("suggestions") or []
        if suggestions:
            best       = suggestions[0]
            person_id  = best.get("person_id")
            name       = best.get("name") or "Unknown"
            confidence = round(float(best.get("similarity", 0.0)) * 100, 1)
            matched    = True
        else:
            person_id  = None
            name       = "Unknown"
            confidence = 0.0
            matched    = False
        face_thumb = (face.get("thumbs") or {}).get("face") or ""
        emb_vec    = face.get("emb_vec") or ""
        results.append({
            "person_id":  str(person_id) if person_id is not None else None,
            "name":       name,
            "confidence": confidence,
            "matched":    matched,
            "face_thumb": face_thumb,
            "emb_vec":    emb_vec,
        })

    with _SCAN_JOBS_LOCK:
        if job_id in _SCAN_JOBS:
            _SCAN_JOBS[job_id]["status"] = "done"
            _SCAN_JOBS[job_id]["faces"]  = results


# ── helpers ───────────────────────────────────────────────────────────────────

def _row(conn):
    """Ensure sqlite3.Row factory is set on conn."""
    if not getattr(conn, "_is_pg", False):
        conn.row_factory = sqlite3.Row
    return conn


def _student_face(c, vendor_id, person_id, class_year="", division="", branch="", class_id=""):
    """Return a student face row only when it belongs to the requested class."""
    c.execute("""
        SELECT f.id, f.name, f.custom_data,
               (SELECT su.role FROM system_users su
                WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                LIMIT 1) AS system_role
        FROM faces f WHERE f.id = ? AND f.vendor_id = ?
    """, (person_id, vendor_id))
    row = c.fetchone()
    if not row:
        return None
    custom = row[2]
    role = row[3]
    if person_type_for(custom, role, vendor_vertical(c, vendor_id)) != "student":
        return None
    if any((class_id, class_year, division, branch)) and not class_scope_matches(
        custom, class_id=class_id, class_year=class_year,
        division=division, branch=branch,
    ):
        return None
    return row


def _faculty_student_ids(c, vendor_id, assigned_classes):
    """Resolve the union of normalized and legacy students in assigned scopes."""
    if not assigned_classes:
        return set()
    allowed = set()
    # Legacy migrations can leave duplicate class rows for one cohort. Only
    # accept an alternate ID when the complete normalized academic and branch
    # scope is identical to a class explicitly assigned to this faculty user.
    equivalent_class_ids = set()
    for scope in assigned_classes:
        scope_id = scope.get("id")
        if scope_id not in (None, ""):
            equivalent_class_ids.add(str(scope_id))
        if scope.get("academic_session_id") is None or scope.get("program_id") is None:
            continue
        c.execute(
            """SELECT id FROM classes
               WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ?
                 AND year_of_study = ? AND COALESCE(semester, 0) = ?
                 AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
                 AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?))
                 AND COALESCE(status, 'ACTIVE') = 'ACTIVE'""",
            (
                vendor_id, scope["academic_session_id"], scope["program_id"],
                scope.get("year_of_study"), scope.get("semester") or 0,
                scope.get("division") or "", scope.get("branch") or "",
            ),
        )
        equivalent_class_ids.update(str(row[0]) for row in (c.fetchall() or []))
    c.execute(
        """SELECT person_id, class_id, academic_session_id, program_id,
                  year_of_study, semester, division
           FROM student_enrollments
           WHERE vendor_id = ? AND status = 'ACTIVE'""",
        (vendor_id,),
    )
    for enrollment in c.fetchall() or []:
        for scope in assigned_classes:
            scope_id = scope.get("id")
            class_match = (
                enrollment[1] is not None
                and scope_id not in (None, "")
                and int(enrollment[1]) == int(scope_id)
            )
            academic_match = (
                scope.get("academic_session_id") is not None
                and int(enrollment[2] or 0) == int(scope["academic_session_id"])
                and int(enrollment[3] or 0) == int(scope.get("program_id") or 0)
                and int(enrollment[4] or 0) == int(scope.get("year_of_study") or 0)
                and (scope.get("semester") is None or int(enrollment[5] or 0) == int(scope["semester"]))
                and (not str(scope.get("division") or "").strip()
                     or str(enrollment[6] or "").strip().casefold() == str(scope["division"]).strip().casefold())
            )
            if class_match or academic_match:
                allowed.add(int(enrollment[0]))
                break

    c.execute(
        """SELECT f.id, f.custom_data,
                  (SELECT su.role FROM system_users su
                   WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                   ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                   LIMIT 1) AS system_role
           FROM faces f WHERE f.vendor_id = ?""",
        (vendor_id,),
    )
    vertical = vendor_vertical(c, vendor_id)
    for person_id, custom_data, system_role in c.fetchall() or []:
        if person_type_for(custom_data, system_role, vertical) != "student":
            continue
        if class_scope_for(custom_data).get("class_id") in equivalent_class_ids:
            allowed.add(int(person_id))
            continue
        if any(
            class_scope_matches(
                custom_data, class_id=scope.get("id"),
                class_year=scope.get("class_year"), division=scope.get("division"),
                branch=scope.get("branch"),
            )
            for scope in assigned_classes
        ):
            allowed.add(int(person_id))
    return allowed


def _academic_attendance_classes(conn, vendor_id, username, role):
    """Return only classes the current academic role may inspect."""
    if role == "faculty":
        return list_faculty_assigned_classes(conn, vendor_id, username)
    if role not in INSTITUTION_ADMIN_ROLES and role not in {"branch_admin", "year_admin"}:
        return []
    access = list_academic_access(conn, vendor_id, username, role)
    classes = access.get("classes") or []
    assignments = access.get("assignments") or []
    subjects = access.get("subjects") or []
    by_class = {}
    for assignment in assignments:
        by_class.setdefault(str(assignment.get("class_id")), set()).add(
            str(assignment.get("subject_name") or "").strip()
        )
    for item in classes:
        names = by_class.get(str(item.get("id")), set())
        names.update(
            str(mapping.get("subject") or "").strip()
            for mapping in (item.get("mapped_subjects") or [])
            if isinstance(mapping, dict)
        )
        for subject in subjects:
            if (
                str(subject.get("academic_session_id")) == str(item.get("academic_session_id"))
                and str(subject.get("program_id")) == str(item.get("program_id"))
                and str(subject.get("year_of_study")) == str(item.get("year_of_study"))
                and (subject.get("semester") is None or str(subject.get("semester")) == str(item.get("semester")))
            ):
                names.add(str(subject.get("name") or "").strip())
        item["attendance_subjects"] = sorted(name for name in names if name)
    return classes


def _academic_class_allowed(conn, vendor_id, username, role, class_id):
    if role == "faculty":
        return faculty_can_access_class(conn, vendor_id, username, class_id=class_id)
    if role in {"branch_admin", "year_admin"}:
        return class_in_academic_actor_scope(
            conn, vendor_id, username, role, class_id,
        )
    if role in INSTITUTION_ADMIN_ROLES:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM classes WHERE id = ? AND vendor_id = ?", (class_id, vendor_id))
        return bool(cursor.fetchone())
    return False


def _academic_lecture_allowed(conn, vendor_id, username, role, lecture):
    """Authorize normalized and historical lecture snapshots for one actor."""
    if role in INSTITUTION_ADMIN_ROLES:
        return True
    return any(
        lecture_matches_academic_class(lecture, academic_class)
        for academic_class in _academic_attendance_classes(
            conn, vendor_id, username, role,
        )
    )


def _academic_report_payload(conn, vendor_id, username, role, start_day, end_day, filters):
    """Build a tenant- and role-scoped academic report without trusting UI filters."""
    classes = _academic_attendance_classes(conn, vendor_id, username, role)
    allowed_classes = {int(item["id"]): item for item in classes if item.get("id") is not None}
    requested_class = filters.get("class_id")
    if requested_class is not None:
        if requested_class not in allowed_classes:
            raise PermissionError("This class is outside your assigned academic scope")
        classes = [allowed_classes[requested_class]]

    session = filters.get("session", "").casefold()
    branch = filters.get("branch", "").casefold()
    year = filters.get("year", "")
    semester = filters.get("semester", "")
    division = filters.get("division", "").casefold()
    subject_filter = filters.get("subject", "").casefold()
    faculty_filter = filters.get("faculty", "").casefold()
    attendance_type_filter = filters.get("attendance_type", "ALL")
    classes = [item for item in classes if (
        (not session or str(item.get("session_code") or item.get("academic_session_id") or "").casefold() == session)
        and (not branch or str(item.get("program_code") or item.get("branch") or "").casefold() == branch)
        and (not year or str(item.get("year_of_study") or item.get("class_year") or "") == year)
        and (not semester or str(item.get("semester") or "") == semester)
        and (not division or str(item.get("division") or "").casefold() == division)
    )]

    cursor = conn.cursor()
    cursor.execute(
        """SELECT l.id, l.class_id, l.subject, l.class_year, l.division, l.branch,
                  l.lecture_date, l.start_time, l.teacher,
                  COUNT(la.id) AS validated_count,
                  SUM(CASE WHEN LOWER(COALESCE(la.status, '')) = 'present' THEN 1 ELSE 0 END) AS present_count,
                  SUM(CASE WHEN LOWER(COALESCE(la.status, '')) = 'absent' THEN 1 ELSE 0 END) AS absent_count,
                  COALESCE(l.practical_id, tt.practical_id) AS practical_id,
                  CASE WHEN COALESCE(l.practical_id, tt.practical_id) IS NOT NULL
                            OR UPPER(COALESCE(et.category, '')) IN ('PRACTICAL', 'LAB')
                       THEN 'PRACTICAL' ELSE 'CLASS' END AS attendance_type,
                  COALESCE(ap.name, ce.title, l.subject) AS attendance_title
           FROM lectures l
           LEFT JOIN lecture_attendance la
             ON la.lecture_id = l.id AND la.vendor_id = l.vendor_id
           LEFT JOIN academic_timetable_entries tt
             ON tt.id = l.timetable_entry_id AND tt.vendor_id = l.vendor_id
           LEFT JOIN academic_practicals ap
             ON ap.id = COALESCE(l.practical_id, tt.practical_id) AND ap.vendor_id = l.vendor_id
           LEFT JOIN academic_calendar_events ce
             ON ce.id = l.academic_calendar_event_id AND ce.vendor_id = l.vendor_id
           LEFT JOIN academic_event_types et
             ON et.id = ce.event_type_id AND et.vendor_id = l.vendor_id
           WHERE l.vendor_id = ? AND l.lecture_date >= ? AND l.lecture_date <= ?
           GROUP BY l.id, l.class_id, l.subject, l.class_year, l.division, l.branch,
                    l.lecture_date, l.start_time, l.teacher, l.practical_id,
                    tt.practical_id, et.category, ap.name, ce.title
           ORDER BY l.lecture_date DESC, l.start_time DESC, l.id DESC""",
        (vendor_id, start_day.isoformat(), end_day.isoformat()),
    )
    columns = ["id", "class_id", "subject", "class_year", "division", "branch", "lecture_date",
               "start_time", "teacher", "validated_count", "present_count", "absent_count",
               "practical_id", "attendance_type", "attendance_title"]
    raw_lectures = []
    for row in cursor.fetchall() or []:
        raw_lectures.append(dict(row) if hasattr(row, "keys") else dict(zip(columns, row)))

    faculty_ids = _get_faculty_identifiers(cursor, username, vendor_id) if role == "faculty" else []
    roster_cache = {}
    matched = []
    for lecture in raw_lectures:
        academic_class = next((item for item in classes if lecture_matches_academic_class(lecture, item)), None)
        if not academic_class:
            continue
        subject = str(lecture.get("subject") or "").strip()
        teacher = str(lecture.get("teacher") or "").strip()
        attendance_type = str(lecture.get("attendance_type") or "CLASS").upper()
        if attendance_type_filter not in {"ALL", attendance_type}:
            continue
        if subject_filter and subject.casefold() != subject_filter:
            continue
        if faculty_filter and faculty_filter not in teacher.casefold():
            continue
        if role == "faculty":
            if not _faculty_matches(teacher, faculty_ids):
                continue
            if not faculty_can_use_class_subject(
                cursor, vendor_id, username, academic_class.get("class_year"),
                academic_class.get("division"), academic_class.get("branch"), subject,
            ):
                continue
        class_id = int(academic_class["id"])
        roster_key = (class_id, int(lecture.get("practical_id") or 0))
        if roster_key not in roster_cache:
            roster = _faculty_student_ids(cursor, vendor_id, [academic_class])
            if roster_key[1] and roster:
                cursor.execute(
                    """SELECT DISTINCT person_id FROM academic_practical_group_members
                       WHERE vendor_id = ? AND practical_id = ?""",
                    (vendor_id, roster_key[1]),
                )
                configured_members = {int(row[0]) for row in (cursor.fetchall() or [])}
                if configured_members:
                    roster &= configured_members
            roster_cache[roster_key] = roster
        validated = int(lecture.get("validated_count") or 0)
        expected = max(len(roster_cache[roster_key]), validated)
        present = int(lecture.get("present_count") or 0)
        absent = int(lecture.get("absent_count") or 0)
        lecture_day = str(lecture.get("lecture_date") or "")[:10]
        matched.append({
            "id": int(lecture["id"]), "date": lecture_day, "start_time": lecture.get("start_time") or "",
            "session": academic_class.get("session_code") or "", "branch": academic_class.get("program_code") or academic_class.get("branch") or "",
            "year": academic_class.get("year_of_study") or academic_class.get("class_year") or "",
            "semester": academic_class.get("semester"), "division": academic_class.get("division") or "",
            "class_id": class_id, "class_label": academic_class.get("label") or "",
            "subject": subject, "session_title": lecture.get("attendance_title") or subject,
            "attendance_type": attendance_type,
            "faculty": teacher or "Unassigned", "students": expected,
            "validated": validated, "present": present, "absent": absent,
            "pending": max(0, expected - validated),
            "percentage": round((present / validated) * 100, 1) if validated else 0,
        })

    if attendance_type_filter in {"ALL", "EXAM"}:
        from services.exam_session_service import list_exam_sessions

        visible_class_ids = {int(item["id"]) for item in classes}
        for exam in list_exam_sessions(conn, vendor_id, username, role):
            exam_day = str(exam.get("exam_date") or "")[:10]
            if not (start_day.isoformat() <= exam_day <= end_day.isoformat()):
                continue
            exam_classes = [
                item for item in (exam.get("classes") or [])
                if int(item.get("id") or 0) in visible_class_ids
            ]
            if not exam_classes:
                continue
            class_ids = {int(item["id"]) for item in exam_classes}
            candidates = [
                item for item in (exam.get("candidates") or [])
                if int(item.get("class_id") or 0) in class_ids
            ]
            subject = str(exam.get("paper_name") or exam.get("exam_name") or "Examination").strip()
            invigilators = exam.get("invigilators") or []
            faculty = ", ".join(
                str(item.get("name") or item.get("username") or "").strip()
                for item in invigilators if str(item.get("name") or item.get("username") or "").strip()
            ) or str(exam.get("invigilator_username") or "Unassigned").strip()
            if subject_filter and subject.casefold() != subject_filter:
                continue
            if faculty_filter and faculty_filter not in faculty.casefold():
                continue
            validated_candidates = [item for item in candidates if item.get("marked_at")]
            present = sum(1 for item in validated_candidates if str(item.get("status") or "").lower() == "present")
            absent = sum(1 for item in validated_candidates if str(item.get("status") or "").lower() == "absent")

            def combined_class_value(primary, fallback=""):
                values = []
                for item in exam_classes:
                    value = str(item.get(primary) or item.get(fallback) or "").strip()
                    if value and value not in values:
                        values.append(value)
                return " + ".join(values) if values else "Multiple"

            class_labels = [str(item.get("label") or "").strip() for item in exam_classes]
            class_labels = list(dict.fromkeys(value for value in class_labels if value))
            validated = len(validated_candidates)
            expected = len(candidates)
            matched.append({
                "id": f"exam-{int(exam['id'])}", "source_id": int(exam["id"]),
                "date": exam_day, "start_time": exam.get("start_time") or "",
                "session": combined_class_value("session_code"),
                "branch": combined_class_value("program_code", "branch"),
                "year": combined_class_value("year_of_study", "class_year"),
                "semester": combined_class_value("semester"),
                "division": combined_class_value("division"),
                "class_id": int(exam_classes[0]["id"]) if len(exam_classes) == 1 else None,
                "class_label": " + ".join(class_labels) or "Examination roster",
                "subject": subject,
                "session_title": str(exam.get("exam_name") or "Examination").strip(),
                "attendance_type": "EXAM", "faculty": faculty,
                "students": expected, "validated": validated,
                "present": present, "absent": absent,
                "pending": max(0, expected - validated),
                "percentage": round((present / validated) * 100, 1) if validated else 0,
            })

    matched.sort(
        key=lambda item: (str(item.get("date") or ""), str(item.get("start_time") or ""), str(item.get("id") or "")),
        reverse=True,
    )

    def grouped(key):
        values = {}
        for item in matched:
            label = str(item.get(key) or "Not configured")
            bucket = values.setdefault(label, {"name": label, "lectures": 0, "students": 0, "present": 0, "absent": 0, "validated": 0, "pending": 0})
            bucket["lectures"] += 1
            for metric in ("students", "present", "absent", "validated", "pending"):
                bucket[metric] += int(item.get(metric) or 0)
        for bucket in values.values():
            bucket["percentage"] = round((bucket["present"] / bucket["validated"]) * 100, 1) if bucket["validated"] else 0
        return sorted(values.values(), key=lambda item: (-item["lectures"], item["name"].casefold()))

    trend_values = {}
    for offset in range((end_day - start_day).days + 1):
        day_key = (start_day + timedelta(days=offset)).isoformat()
        trend_values[day_key] = {"date": day_key, "lectures": 0, "students": 0, "present": 0, "absent": 0, "percentage": 0}
    for item in matched:
        bucket = trend_values[item["date"]]
        bucket["lectures"] += 1
        bucket["students"] += item["students"]
        bucket["present"] += item["present"]
        bucket["absent"] += item["absent"]
    for bucket in trend_values.values():
        bucket["percentage"] = round((bucket["present"] / (bucket["present"] + bucket["absent"])) * 100, 1) if bucket["present"] + bucket["absent"] else 0

    student_ids = set()
    for item in classes:
        class_id = int(item["id"])
        roster_key = (class_id, 0)
        if roster_key not in roster_cache:
            roster_cache[roster_key] = _faculty_student_ids(cursor, vendor_id, [item])
        student_ids.update(roster_cache[roster_key])
    expected_total = sum(item["students"] for item in matched)
    present_total = sum(item["present"] for item in matched)
    absent_total = sum(item["absent"] for item in matched)
    validated_total = sum(item["validated"] for item in matched)
    summary = {
        "students": len(student_ids), "lectures": len(matched), "expected_records": expected_total,
        "present": present_total, "absent": absent_total,
        "validated": validated_total, "pending": max(0, expected_total - validated_total),
        "percentage": round((present_total / validated_total) * 100, 1) if validated_total else 0,
    }
    return {
        "role": role, "start_date": start_day.isoformat(), "end_date": end_day.isoformat(),
        "summary": summary, "trend": list(trend_values.values()),
        "breakdowns": {"branch": grouped("branch"), "faculty": grouped("faculty"), "subject": grouped("subject"), "class": grouped("class_label"), "attendance_type": grouped("attendance_type")},
        "lectures": matched,
    }


def _upsert_config(c, vendor_id, fields_json, now):
    c.execute("SELECT id FROM bulk_attendance_config WHERE vendor_id = ?", (vendor_id,))
    if c.fetchone():
        c.execute(
            "UPDATE bulk_attendance_config SET fields = ?, updated_at = ? WHERE vendor_id = ?",
            (fields_json, now, vendor_id)
        )
    else:
        c.execute(
            "INSERT INTO bulk_attendance_config (vendor_id, fields, updated_at) VALUES (?, ?, ?)",
            (vendor_id, fields_json, now)
        )


# ── Config endpoints (superadmin sets custom fields per vendor) ────────────────

@bulk_attendance_bp.route("/bulk-attendance/config", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def get_bulk_attendance_config():
    vendor_id = g.vendor_id
    if g.user_role == 'super_admin':
        qv = request.args.get('vendor_id')
        if qv:
            try:
                vendor_id = int(qv)
            except ValueError:
                pass

    conn = _row(get_db_connection())
    c = conn.cursor()
    c.execute("SELECT fields FROM bulk_attendance_config WHERE vendor_id = ?", (vendor_id,))
    row = c.fetchone()
    conn.close()

    configured_fields = []
    if row:
        try:
            raw = row[0] if isinstance(row, (list, tuple)) else row['fields']
            configured_fields = json.loads(raw) if raw else []
        except Exception:
            configured_fields = []

    if not configured_fields and vendor_id:
        try:
            conn2 = get_db_connection()
            c2 = conn2.cursor()
            c2.execute("SELECT registration_config FROM vendors WHERE id = ?", (vendor_id,))
            v_row = c2.fetchone()
            conn2.close()
            if v_row and v_row[0]:
                v_cfg = json.loads(v_row[0])
                for f in v_cfg:
                    fname = f.get('field') or f.get('name')
                    if fname:
                        configured_fields.append({
                            "name": fname,
                            "label": f.get('label', fname),
                            "type": f.get('type', 'text'),
                            "required": bool(f.get('required', False)),
                            "options": f.get('options', [])
                        })
        except Exception:
            pass

    tuition_attendance_mode = "lecture_wise"
    if vendor_id:
        try:
            conn3 = get_db_connection()
            c3 = conn3.cursor()
            c3.execute("SELECT tuition_attendance_mode FROM vendors WHERE id = ?", (vendor_id,))
            mrow = c3.fetchone()
            conn3.close()
            if mrow and str(mrow[0] or "").strip().lower() == "daily":
                tuition_attendance_mode = "daily"
        except Exception:
            pass

    return jsonify({
        "fields": configured_fields,
        "custom_fields": configured_fields,
        "tuition_attendance_mode": tuition_attendance_mode,
    })


@bulk_attendance_bp.route("/bulk-attendance/config", methods=["PUT"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def save_bulk_attendance_config():
    if g.user_role != 'super_admin':
        return jsonify({"error": "Forbidden"}), 403

    vendor_id = g.vendor_id
    if g.user_role == 'super_admin':
        qv = (request.json or {}).get('vendor_id') or request.args.get('vendor_id')
        if qv:
            try:
                vendor_id = int(qv)
            except ValueError:
                pass

    data = request.json or {}
    raw_fields = data.get('custom_fields', [])

    if not vendor_id:
        return jsonify({"error": "Vendor is required"}), 400

    # Sanitise and deduplicate. Nothing is implicitly retained: this list is the
    # authoritative Superadmin schema for the selected business.
    seen = set()
    valid = []
    for f in raw_fields:
        name = str(f.get('name', '') or f.get('field', '')).strip().replace(' ', '_').lower()
        if not name or name in seen:
            continue
        field_type = f.get('type', 'text')
        if field_type not in ('text', 'number', 'select', 'date'):
            field_type = 'text'
        valid.append({
            "name":     name,
            "label":    str(f.get('label', name)).strip() or name,
            "type":     field_type,
            "required": bool(f.get('required', False)),
            "options":  [str(o) for o in f.get('options', [])] if field_type == 'select' else [],
        })
        seen.add(name)

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT id, registration_config FROM vendors WHERE id = ?", (vendor_id,))
    v_row = c.fetchone()
    if not v_row:
        conn.close()
        return jsonify({"error": "Vendor not found"}), 404
    old_reg_config = []
    try:
        old_reg_raw = v_row[1] if isinstance(v_row, (list, tuple)) else v_row['registration_config']
        old_reg_config = json.loads(old_reg_raw) if old_reg_raw else []
    except Exception:
        old_reg_config = []

    _upsert_config(c, vendor_id, json.dumps(valid), datetime.utcnow().isoformat())
    registration_config = []
    for field in valid:
        identity = field['name'].lower()
        existing_reg = next((reg for reg in old_reg_config if str(reg.get('field') or reg.get('name') or '').strip().lower() == identity), None)
        item = {
            "field": field['name'],
            "name": field['name'],
            "label": field['label'],
            "type": field.get('type') or (existing_reg.get('type') if existing_reg else 'text'),
            "required": field.get('required', False),
            "enabled": True,
            "options": field.get('options', []) or (existing_reg.get('options', []) if existing_reg else []),
            "is_name": identity in {'name', 'full_name', 'student_name', 'employee_name'},
            "is_phone": identity in {'phone', 'mobile', 'mobile_number', 'phone_number', 'contact_number'},
            "is_id": identity in {'student_id', 'student_number', 'employee_id', 'roll_number'},
        }
        registration_config.append(item)
    c.execute(
        "UPDATE vendors SET registration_config = ? WHERE id = ?",
        (json.dumps(registration_config, separators=(',', ':')), vendor_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "saved", "custom_fields": valid, "fields": valid})


# ── Lecture CRUD ───────────────────────────────────────────────────────────────

@bulk_attendance_bp.route("/bulk-attendance/lectures", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def list_lectures():
    vendor_id = g.vendor_id
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"branch_admin", "year_admin", "faculty"}:
        return jsonify({"error": "Academic attendance access is not available for this role"}), 403
    date_filter = request.args.get('date', '').strip()
    class_year  = request.args.get('class_year', '').strip()
    division    = request.args.get('division', '').strip()
    branch      = request.args.get('branch', '').strip()

    conn = _row(get_db_connection())
    c = conn.cursor()

    q = """
        SELECT l.*,
               COALESCE(
                 (SELECT COUNT(*) FROM lecture_attendance la
                  WHERE la.lecture_id = l.id AND la.status = 'present'), 0
               ) AS present_count
        FROM lectures l
        WHERE l.vendor_id = ?
    """
    params = [vendor_id]
    if date_filter:
        q += " AND l.lecture_date = ?"; params.append(date_filter)
    if class_year:
        q += " AND l.class_year = ?";  params.append(class_year)
    if division:
        q += " AND l.division = ?";    params.append(division)
    if branch:
        q += " AND l.branch = ?";      params.append(branch)
    if role in FACULTY_ATTENDANCE_ROLES:
        q += """ AND EXISTS (
            SELECT 1 FROM classes cl
            WHERE cl.vendor_id = l.vendor_id
              AND (
                cl.id = l.class_id OR (
                  LOWER(TRIM(COALESCE(cl.class_year, ''))) = LOWER(TRIM(COALESCE(l.class_year, '')))
                  AND LOWER(TRIM(COALESCE(cl.division, ''))) = LOWER(TRIM(COALESCE(l.division, '')))
                  AND LOWER(TRIM(COALESCE(cl.branch, ''))) = LOWER(TRIM(COALESCE(l.branch, '')))
                )
              )
              AND (
                EXISTS (
                  SELECT 1 FROM faculty_academic_assignments a
                  WHERE a.vendor_id = cl.vendor_id AND a.class_id = cl.id
                    AND LOWER(a.faculty_username) = LOWER(?)
                    AND LOWER(TRIM(a.subject_name)) = LOWER(TRIM(l.subject))
                ) OR EXISTS (
                  SELECT 1 FROM academic_faculty_scope_assignments a
                  WHERE a.vendor_id = cl.vendor_id
                    AND a.academic_session_id = cl.academic_session_id
                    AND a.program_id = cl.program_id
                    AND a.year_of_study = cl.year_of_study
                    AND (a.semester IS NULL OR a.semester = cl.semester)
                    AND LOWER(a.faculty_username) = LOWER(?)
                    AND LOWER(TRIM(a.subject_name)) = LOWER(TRIM(l.subject))
                )
              ))"""
        params.extend((g.username, g.username))
    q += " ORDER BY l.lecture_date DESC, l.start_time DESC, l.id DESC"

    c.execute(q, params)
    lectures = [dict(r) for r in (c.fetchall() or [])]
    if role in {"branch_admin", "year_admin"}:
        allowed_classes = _academic_attendance_classes(conn, vendor_id, g.username, role)
        lectures = [
            lecture for lecture in lectures
            if any(lecture_matches_academic_class(lecture, item) for item in allowed_classes)
        ]
    conn.close()
    return jsonify({"lectures": lectures})


@bulk_attendance_bp.route("/bulk-attendance/lectures", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def create_lecture():
    vendor_id = g.vendor_id
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"year_admin", "faculty", "branch_admin"}:
        return jsonify({"error": "Attendance marking permission required"}), 403
    data    = request.json or {}
    subject = (data.get('subject') or '').strip()
    if not subject:
        return jsonify({"error": "subject is required"}), 400

    today = datetime.utcnow().strftime('%Y-%m-%d')
    conn  = get_db_connection()
    ensure_academic_access_tables(conn)
    c     = conn.cursor()
    class_year = data.get('class_year', '') or ''
    division = data.get('division', '') or ''
    branch = data.get('branch', '') or ''
    class_id = None
    requested_class_id = data.get("class_id")
    if requested_class_id not in (None, ""):
        try:
            requested_class_id = int(requested_class_id)
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": "Select a valid configured class"}), 400
        c.execute(
            """SELECT id, class_year, division, branch FROM classes
               WHERE id = ? AND vendor_id = ?""",
            (requested_class_id, vendor_id),
        )
        class_rows = c.fetchall() or []
    elif any((class_year, division, branch)):
        c.execute(
            """SELECT id, class_year, division, branch FROM classes WHERE vendor_id = ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?))
               ORDER BY id LIMIT 2""",
            (vendor_id, class_year, division, branch),
        )
        class_rows = c.fetchall() or []
    else:
        class_rows = []
    if len(class_rows) > 1:
        conn.close()
        return jsonify({"error": "Select the exact academic class and session"}), 409
    if class_rows:
        class_id = int(class_rows[0][0])
        class_year = class_rows[0][1] or ''
        division = class_rows[0][2] or ''
        branch = class_rows[0][3] or ''
    elif requested_class_id not in (None, "") or is_school_hostel(vendor_vertical(c, vendor_id)):
        conn.close()
        return jsonify({"error": "Select a valid configured class"}), 400
    if class_id is not None and not _academic_class_allowed(
        conn, vendor_id, g.username, role, class_id,
    ):
        conn.close()
        return jsonify({"error": "This class is outside your assigned academic scope"}), 403
    lecture_date = str(data.get('lecture_date') or today)[:10]
    try:
        parsed_lecture_date = date.fromisoformat(lecture_date)
    except ValueError:
        conn.close()
        return jsonify({"error": "A valid lecture date is required"}), 400
    schedule_source = str(data.get("schedule_source") or "").strip().upper()
    schedule_id = data.get("schedule_id")
    calendar_event_id = None
    timetable_entry_id = None
    practical_id = None
    requested_practical_id = data.get("practical_id")
    if requested_practical_id not in (None, ""):
        try:
            practical_id = int(requested_practical_id)
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": "Select a valid configured practical"}), 400
        c.execute(
            """SELECT id, subject_name, faculty_username FROM academic_practicals
               WHERE id = ? AND vendor_id = ? AND class_id = ? AND status = 'ACTIVE'""",
            (practical_id, vendor_id, class_id),
        )
        practical_row = c.fetchone()
        if not practical_row:
            conn.close()
            return jsonify({"error": "The selected practical is not active for this class"}), 409
        if str(practical_row[1] or "").strip().lower() != subject.lower():
            conn.close()
            return jsonify({"error": "The selected practical does not match this subject"}), 409
        data["teacher"] = practical_row[2] or data.get("teacher", "")
        if role in FACULTY_ATTENDANCE_ROLES and str(practical_row[2] or "").strip().lower() != str(g.username or "").strip().lower():
            conn.close()
            return jsonify({"error": "This practical is assigned to another faculty member"}), 403
    if class_id is not None:
        c.execute(
            """SELECT h.name FROM classes c
               JOIN academic_institution_holidays h
                 ON h.vendor_id = c.vendor_id AND h.academic_session_id = c.academic_session_id
               WHERE c.id = ? AND c.vendor_id = ? AND h.holiday_date = ? LIMIT 1""",
            (class_id, vendor_id, lecture_date),
        )
        institution_holiday = c.fetchone()
        if institution_holiday:
            conn.close()
            return jsonify({"error": f"Attendance is disabled today: {institution_holiday[0]}"}), 409
        c.execute(
            """SELECT e.title FROM academic_calendar_events e
               JOIN academic_event_types t ON t.id = e.event_type_id AND t.vendor_id = e.vendor_id
               WHERE e.vendor_id = ? AND e.class_id = ? AND e.event_date = ?
                 AND e.period_number IS NULL AND t.attendance_mode = 'DISABLED' LIMIT 1""",
            (vendor_id, class_id, lecture_date),
        )
        blocked_event = c.fetchone()
        if blocked_event:
            conn.close()
            return jsonify({"error": f"Attendance is disabled today: {blocked_event[0]}"}), 409
    if role in FACULTY_ATTENDANCE_ROLES and not schedule_source and class_id is not None:
        c.execute(
            """SELECT 1 FROM academic_calendar_events e
               JOIN academic_event_types t ON t.id = e.event_type_id AND t.vendor_id = e.vendor_id
               WHERE e.vendor_id = ? AND e.class_id = ? AND e.event_date = ?
                 AND t.attendance_mode <> 'DISABLED' AND LOWER(e.faculty_username) = LOWER(?)
               UNION ALL
               SELECT 1 FROM academic_timetable_entries tt
               WHERE tt.vendor_id = ? AND tt.class_id = ? AND tt.weekday = ?
                 AND LOWER(tt.faculty_username) = LOWER(?) LIMIT 1""",
            (vendor_id, class_id, lecture_date, g.username,
             vendor_id, class_id, parsed_lecture_date.isoweekday(), g.username),
        )
        if c.fetchone():
            conn.close()
            return jsonify({"error": "Select one of today's configured timetable or exam periods"}), 409
    if schedule_source in {"CALENDAR", "TIMETABLE"}:
        try:
            schedule_id = int(schedule_id)
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": "Invalid scheduled period"}), 400
        if schedule_source == "CALENDAR":
            c.execute(
                """SELECT e.id, e.class_id, e.event_date, e.subject_name, e.faculty_username,
                          e.start_time, t.attendance_mode, t.category
                   FROM academic_calendar_events e
                   JOIN academic_event_types t ON t.id = e.event_type_id AND t.vendor_id = e.vendor_id
                   WHERE e.id = ? AND e.vendor_id = ?""",
                (schedule_id, vendor_id),
            )
            scheduled = c.fetchone()
            if not scheduled or int(scheduled[1]) != int(class_id or 0) or str(scheduled[2])[:10] != lecture_date:
                conn.close()
                return jsonify({"error": "The selected calendar event does not match this class and date"}), 409
            if str(scheduled[6]).upper() == "DISABLED":
                conn.close()
                return jsonify({"error": "Attendance is disabled for this academic calendar event"}), 409
            subject = str(scheduled[3] or "").strip()
            data["teacher"] = scheduled[4] or data.get("teacher", "")
            data["start_time"] = scheduled[5] or data.get("start_time", "")
            calendar_event_id = schedule_id
        else:
            c.execute(
                """SELECT id, class_id, subject_name, faculty_username, start_time, weekday,
                          practical_id
                   FROM academic_timetable_entries WHERE id = ? AND vendor_id = ?""",
                (schedule_id, vendor_id),
            )
            scheduled = c.fetchone()
            if not scheduled or int(scheduled[1]) != int(class_id or 0) or int(scheduled[5]) != parsed_lecture_date.isoweekday():
                conn.close()
                return jsonify({"error": "The selected timetable period does not match this class and date"}), 409
            subject = str(scheduled[2] or "").strip()
            data["teacher"] = scheduled[3] or data.get("teacher", "")
            data["start_time"] = scheduled[4] or data.get("start_time", "")
            timetable_entry_id = schedule_id
            practical_id = int(scheduled[6]) if scheduled[6] is not None else None
        if role in FACULTY_ATTENDANCE_ROLES and str(data.get("teacher") or "").strip().lower() != str(g.username or "").strip().lower():
            conn.close()
            return jsonify({"error": "This scheduled period is assigned to another faculty member"}), 403
    if role in FACULTY_ATTENDANCE_ROLES and practical_id is None and not _faculty_can_use_scope(
        c, vendor_id, g.username, class_year, division, branch, subject,
    ):
        conn.close()
        return jsonify({"error": "This class and subject are not assigned to you"}), 403
    if calendar_event_id is not None:
        c.execute("SELECT id FROM lectures WHERE vendor_id = ? AND academic_calendar_event_id = ? LIMIT 1", (vendor_id, calendar_event_id))
        existing = c.fetchone()
        if existing:
            conn.close()
            return jsonify({"status": "existing", "lecture_id": int(existing[0])}), 200
    if timetable_entry_id is not None:
        c.execute(
            "SELECT id FROM lectures WHERE vendor_id = ? AND timetable_entry_id = ? AND lecture_date = ? LIMIT 1",
            (vendor_id, timetable_entry_id, lecture_date),
        )
        existing = c.fetchone()
        if existing:
            conn.close()
            return jsonify({"status": "existing", "lecture_id": int(existing[0])}), 200
    c.execute(
        """INSERT INTO lectures
           (vendor_id, subject, class_year, division, branch, lecture_date, start_time,
            teacher, class_id, academic_calendar_event_id, timetable_entry_id, practical_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            vendor_id,
            subject,
            class_year,
            division,
            branch,
            lecture_date,
            data.get('start_time',  '') or '',
            data.get('teacher',     '') or '',
            class_id,
            calendar_event_id,
            timetable_entry_id,
            practical_id,
            datetime.utcnow().isoformat(),
        )
    )
    conn.commit()
    lecture_id = c.lastrowid
    conn.close()
    return jsonify({"status": "created", "lecture_id": lecture_id}), 201


@bulk_attendance_bp.route("/bulk-attendance/lectures/<int:lecture_id>", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def get_lecture(lecture_id):
    vendor_id = g.vendor_id
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"branch_admin", "year_admin", "faculty"}:
        return jsonify({"error": "Academic attendance access is not available for this role"}), 403
    conn = _row(get_db_connection())
    c    = conn.cursor()
    vertical = vendor_vertical(c, vendor_id)

    c.execute("SELECT * FROM lectures WHERE id = ? AND vendor_id = ?", (lecture_id, vendor_id))
    lec = c.fetchone()
    if not lec:
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404

    lecture_data = dict(lec) if hasattr(lec, "keys") else {}
    if not _academic_lecture_allowed(conn, vendor_id, g.username, role, lecture_data):
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404

    if role in FACULTY_ATTENDANCE_ROLES:
        subject = lec[2] if not hasattr(lec, "keys") else lec.get("subject", "")
        class_year = lec[3] if not hasattr(lec, "keys") else lec.get("class_year", "")
        division = lec[4] if not hasattr(lec, "keys") else lec.get("division", "")
        branch = lec[5] if not hasattr(lec, "keys") else lec.get("branch", "")
        if not _faculty_can_use_scope(c, vendor_id, g.username, class_year, division, branch, subject):
            conn.close()
            return jsonify({"error": "This lecture is not assigned to you"}), 403

    # Extract metadata safely
    if hasattr(lec, 'keys') and callable(lec.keys):
        l_year = lec.get('class_year', '')
        l_div  = lec.get('division', '')
        l_branch = lec.get('branch', '')
    else:
        l_year = lec[3] if len(lec) > 3 else ''
        l_div  = lec[4] if len(lec) > 4 else ''
        l_branch = lec[5] if len(lec) > 5 else ''

    # 1. Fetch current marked attendance
    c.execute(
        """SELECT la.person_id, la.status, la.marked_at, f.name, f.display_id, f.custom_data
           FROM lecture_attendance la
           JOIN faces f ON f.id = la.person_id
           WHERE la.lecture_id = ? AND la.vendor_id = ?""",
        (lecture_id, vendor_id)
    )
    marked_rows = c.fetchall() or []
    marked_map  = {}
    for mr in marked_rows:
        marked_map[mr[0]] = {
            "person_id": mr[0],
            "status":    mr[1],
            "marked_at": mr[2],
            "name":      mr[3],
            "display_id": mr[4],
            "custom_data": mr[5]
        }

    c.execute(
        """SELECT COALESCE(l.practical_id, tt.practical_id)
           FROM lectures l
           LEFT JOIN academic_timetable_entries tt
             ON tt.id = l.timetable_entry_id AND tt.vendor_id = l.vendor_id
           WHERE l.id = ? AND l.vendor_id = ?""",
        (lecture_id, vendor_id),
    )
    practical_row = c.fetchone()
    practical_id = int(practical_row[0]) if practical_row and practical_row[0] is not None else None
    practical_member_ids = None
    if practical_id is not None:
        c.execute(
            """SELECT DISTINCT person_id FROM academic_practical_group_members
               WHERE vendor_id = ? AND practical_id = ?""",
            (vendor_id, practical_id),
        )
        configured_members = {int(row[0]) for row in (c.fetchall() or [])}
        if configured_members:
            practical_member_ids = configured_members

    # 2. Fetch all students who *should* be in this class
    is_pg = getattr(conn, "_is_pg", False)
    ph = "%s" if is_pg else "?"
    c.execute(f"""SELECT f.id, f.name, f.display_id, f.custom_data,
                         (SELECT su.role FROM system_users su
                          WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                          ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                          LIMIT 1) AS system_role
                  FROM faces f WHERE f.vendor_id = {ph} ORDER BY f.name""", (vendor_id,))
    all_faces = c.fetchall() or []
    
    roster = []
    l_year_norm = (l_year or '').strip().lower()
    l_div_norm  = (l_div  or '').strip().lower()

    for fr in all_faces:
        fid   = fr[0]
        fname = fr[1]
        f_did = fr[2]
        f_cd  = fr[3]
        f_role = fr[4]

        if person_type_for(f_cd, f_role, vertical) != "student":
            continue
        if practical_member_ids is not None and int(fid) not in practical_member_ids:
            continue
        if not class_scope_matches(
            f_cd, class_year=l_year, division=l_div, branch=l_branch,
        ):
            continue
        
        # If student already has a record, use it
        if fid in marked_map:
            roster.append(marked_map[fid])
            continue
            
        roster.append({
            "person_id": fid,
            "status":    "absent",
            "marked_at": None,
            "name":      fname,
            "display_id": f_did,
            "custom_data": f_cd,
            "person_type": "student",
        })

    conn.close()

    result = dict(lec)
    result['attendance_type'] = 'PRACTICAL' if practical_id is not None else 'CLASS'
    result['practical_id'] = practical_id
    result['attendance']    = sorted(roster, key=lambda x: (x['status'] != 'present', x['name'] or ''))
    result['present_count'] = sum(1 for r in roster if r['status'] == 'present')
    result['absent_count']  = sum(1 for r in roster if r['status'] == 'absent')
    return jsonify(result)


@bulk_attendance_bp.route("/bulk-attendance/lectures/<int:lecture_id>", methods=["DELETE"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def delete_lecture(lecture_id):
    vendor_id = g.vendor_id
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"year_admin", "faculty", "branch_admin"}:
        return jsonify({"error": "Attendance management permission required"}), 403
    conn = get_db_connection()
    ensure_academic_access_tables(conn)
    c    = conn.cursor()
    c.execute(
        "SELECT id, class_id, subject, class_year, division, branch FROM lectures WHERE id = ? AND vendor_id = ?",
        (lecture_id, vendor_id),
    )
    lecture_row = c.fetchone()
    if not lecture_row:
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404
    lecture_data = dict(lecture_row) if hasattr(lecture_row, "keys") else dict(zip(
        ("id", "class_id", "subject", "class_year", "division", "branch"), lecture_row,
    ))
    if not _academic_lecture_allowed(conn, vendor_id, g.username, role, lecture_data):
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404
    if role in FACULTY_ATTENDANCE_ROLES:
        if not _faculty_can_use_scope(
            c, vendor_id, g.username, lecture_data["class_year"],
            lecture_data["division"], lecture_data["branch"], lecture_data["subject"],
        ):
            conn.close()
            return jsonify({"error": "This lecture is not assigned to you"}), 403
    c.execute("DELETE FROM lecture_whatsapp_deliveries WHERE lecture_id = ? AND vendor_id = ?", (lecture_id, vendor_id))
    c.execute("DELETE FROM lecture_attendance WHERE lecture_id = ? AND vendor_id = ?", (lecture_id, vendor_id))
    c.execute("DELETE FROM lectures WHERE id = ? AND vendor_id = ?", (lecture_id, vendor_id))
    conn.commit()
    conn.close()
    return jsonify({"status": "deleted"})


# ── Attendance marking ─────────────────────────────────────────────────────────

@bulk_attendance_bp.route("/bulk-attendance/lectures/<int:lecture_id>/mark", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def mark_lecture_attendance(lecture_id):
    vendor_id = g.vendor_id
    role = str(g.user_role or "").lower()
    # A faculty-capable administrator keeps the administrator role, but may
    # mark attendance only when personally assigned to this class and subject.
    if role not in FACULTY_ATTENDANCE_ROLES:
        return jsonify({"error": "Only the assigned faculty member can mark attendance"}), 403
    data = request.json or {}
    client_now = data.get('timestamp')

    # Support single {person_id, status} or batch {entries: [{person_id, status}]}
    entries = data.get('entries')
    if not entries:
        pid = data.get('person_id')
        if not pid:
            return jsonify({"error": "person_id required"}), 400
        entries = [{"person_id": int(pid), "status": data.get('status', 'present'), "image": data.get('image', '')}]

    conn = get_db_connection()
    ensure_academic_access_tables(conn)
    c    = conn.cursor()

    c.execute("SELECT id, subject, class_year, division, branch, academic_calendar_event_id, class_id, lecture_date FROM lectures WHERE id = ? AND vendor_id = ?", (lecture_id, vendor_id))
    lecture = c.fetchone()
    if not lecture:
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404
    
    # Extract metadata safely
    if hasattr(lecture, 'keys') and callable(lecture.keys): # dict-like
        l_subj = lecture.get('subject', '')
        l_year = lecture.get('class_year', '')
        l_div  = lecture.get('division', '')
        l_branch = lecture.get('branch', '')
        calendar_event_id = lecture.get('academic_calendar_event_id')
        l_date = str(lecture.get('lecture_date') or '')[:10]
    else: # tuple
        l_subj = lecture[1] if len(lecture) > 1 else ''
        l_year = lecture[2] if len(lecture) > 2 else ''
        l_div  = lecture[3] if len(lecture) > 3 else ''
        l_branch = lecture[4] if len(lecture) > 4 else ''
        calendar_event_id = lecture[5] if len(lecture) > 5 else None
        l_date = str(lecture[7] if len(lecture) > 7 and lecture[7] else '')[:10]

    lecture_scope = {
        "id": lecture.get("id") if hasattr(lecture, "keys") else lecture[0],
        "subject": l_subj, "class_year": l_year,
        "division": l_div, "branch": l_branch,
        "class_id": lecture.get("class_id") if hasattr(lecture, "keys") else (lecture[6] if len(lecture) > 6 else None),
    }
    if not _academic_lecture_allowed(conn, vendor_id, g.username, role, lecture_scope):
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404

    if calendar_event_id:
        c.execute(
            """SELECT t.attendance_mode FROM academic_calendar_events e
               JOIN academic_event_types t ON t.id = e.event_type_id AND t.vendor_id = e.vendor_id
               WHERE e.id = ? AND e.vendor_id = ?""",
            (calendar_event_id, vendor_id),
        )
        event_row = c.fetchone()
        if not event_row or str(event_row[0]).upper() == "DISABLED":
            conn.close()
            return jsonify({"error": "Attendance is disabled for this scheduled event"}), 409

    if not _faculty_can_use_scope(
        c, vendor_id, g.username, l_year, l_div, l_branch, l_subj,
    ):
        conn.close()
        return jsonify({"error": "This lecture is not assigned to you"}), 403

    # Build lecture class key for validation (empty means no restriction)
    lecture_class_year   = (l_year or '').strip()
    lecture_class_div    = (l_div  or '').strip()
    lecture_has_class    = bool(lecture_class_year or lecture_class_div)

    now = client_now or datetime.now().isoformat()
    effective_date = l_date or str(now)[:10]
    daily_mode = False
    try:
        c.execute("SELECT vertical, tuition_attendance_mode FROM vendors WHERE id = ?", (vendor_id,))
        v_mode_row = c.fetchone()
        if v_mode_row:
            v_vert = str((v_mode_row["vertical"] if hasattr(v_mode_row, "keys") else v_mode_row[0]) or "").strip().lower()
            v_mode = str((v_mode_row["tuition_attendance_mode"] if hasattr(v_mode_row, "keys") else v_mode_row[1]) or "lecture_wise").strip().lower()
            daily_mode = (v_vert in ("tuition_bulk_attendance", "tuition")) and (v_mode == "daily")
    except Exception:
        daily_mode = False

    present_today_ids = set()
    if daily_mode and effective_date:
        try:
            c.execute(
                """SELECT DISTINCT la.person_id
                     FROM lecture_attendance la
                     JOIN lectures l ON l.id = la.lecture_id
                    WHERE la.vendor_id = ?
                      AND LOWER(COALESCE(la.status, '')) = 'present'
                      AND (
                        CAST(l.lecture_date AS TEXT) = ?
                        OR (l.lecture_date IS NULL AND SUBSTR(CAST(la.marked_at AS TEXT), 1, 10) = ?)
                      )""",
                (vendor_id, effective_date, effective_date),
            )
            for pr in c.fetchall() or []:
                val = pr["person_id"] if hasattr(pr, "keys") else pr[0]
                if val is not None:
                    present_today_ids.add(int(val))
        except Exception:
            if getattr(conn, "_is_pg", False):
                conn.rollback()

    marked = 0
    already_marked = 0
    skipped_already_present_today = 0
    skipped_class_mismatch = 0
    newly_marked_entries = []
    for entry in entries:
        try:
            pid = int(entry.get('person_id'))
            status = entry.get('status', 'present')
            # The URL-selected lecture is authoritative; a batch entry cannot
            # redirect a student mark into another class's lecture.
            l_id = int(lecture_id)

            # Every lecture-attendance target must be a student in this exact class.
            student_row = _student_face(
                c, vendor_id, pid, class_year=l_year,
                division=l_div, branch=l_branch,
            )
            if not student_row:
                skipped_class_mismatch += 1
                continue
            
            if status not in ('present', 'absent'):
                status = 'present'

            # Tuition Daily Mode: once marked present for the day, encountering
            # the student again will neither re-mark them present nor mark them absent.
            if daily_mode and pid in present_today_ids:
                already_marked += 1
                skipped_already_present_today += 1
                continue

            c.execute(
                "SELECT id, status FROM lecture_attendance WHERE lecture_id = ? AND person_id = ?",
                (l_id, pid)
            )
            existing_row = c.fetchone()
            if existing_row:
                existing_status = (existing_row['status'] if hasattr(existing_row, 'keys') else existing_row[1]) or ''
                if str(existing_status).strip().lower() == 'present' and status == 'present':
                    already_marked += 1
                    continue
                c.execute(
                    "UPDATE lecture_attendance SET status = ?, marked_at = ? WHERE lecture_id = ? AND person_id = ?",
                    (status, now, l_id, pid)
                )
            else:
                c.execute(
                    "INSERT INTO lecture_attendance (vendor_id, lecture_id, person_id, status, marked_at) VALUES (?, ?, ?, ?, ?)",
                    (vendor_id, l_id, pid, status, now)
                )
            if daily_mode and status == 'present':
                present_today_ids.add(pid)
            newly_marked_entries.append(entry)
            
            # Sync to core attendance logs
            if status == 'present':
                image = entry.get('image', '')
                name = student_row[1]
                
                # Check for recent duplicate for this specific lecture to avoid redundant logs
                c.execute(
                    "SELECT id FROM attendance WHERE person_id = ? AND lecture_id = ? AND vendor_id = ?",
                    (pid, l_id, vendor_id)
                )
                if not c.fetchone():
                    device_id = 'Faculty_App'
                    AttendanceEventIngestionService.ingest(
                        c,
                        LegacyAttendanceEvent(
                            name=name,
                            timestamp=now,
                            status="CHECK_IN",
                            activity="Lecture",
                            person_id=pid,
                            vendor_id=vendor_id,
                            captured_image=image,
                            is_late=0,
                            device_id=device_id,
                            class_year=l_year,
                            division=l_div,
                            branch=l_branch,
                            subject=l_subj,
                            lecture_id=l_id,
                            source=AttendanceEventSource.FACULTY_APP.value,
                            source_event_id=f"lecture:{l_id}:person:{pid}",
                            verification_method="FACE",
                        ),
                    )
            elif status == 'absent':
                # Remove from global attendance logs if it was previously marked present for this lecture
                c.execute(
                    "DELETE FROM attendance WHERE person_id = ? AND lecture_id = ? AND vendor_id = ?",
                    (pid, l_id, vendor_id)
                )
            marked += 1
        except Exception as e:
            logger.error("Error marking lecture attendance for person %s: %s\n%s", 
                         entry.get('person_id'), e, traceback.format_exc())
            # Don't stop the whole batch for one failing record
            pass

    conn.commit()
    conn.close()

    # Invalidate attendance cache to show new records immediately
    cache_delete_vendor_prefix(vendor_id)

    # Notify connected clients for real-time updates
    try:
        if 'socketio' in current_app.extensions:
            socketio = current_app.extensions['socketio']
            socketio.emit('attendance_updated', {'vendor_id': vendor_id}, room=f"vendor_{vendor_id}")
    except Exception as e:
        logger.warning(f"Failed to emit attendance_updated socket event: {e}")

    # Push FCM notification to parents for each present student (fire-and-forget)
    try:
        from notifications import notify_parent_async
        try:
            _ts_label = datetime.fromisoformat(now[:19]).strftime('%I:%M %p')
        except Exception:
            _ts_label = datetime.now().strftime('%I:%M %p')
        for entry in newly_marked_entries:
            try:
                _pid = int(entry.get('person_id', 0))
                _status = entry.get('status', 'present')
                if _pid and _status == 'present':
                    _subj_label = l_subj or "Lecture"
                    notify_parent_async(
                        _pid, vendor_id,
                        title=f"Attendance Marked — {_subj_label}",
                        body=f"Present at {_ts_label}",
                        data={"type": "lecture_attendance", "lecture_id": str(lecture_id), "person_id": str(_pid)}
                    )
            except Exception:
                pass
    except Exception:
        pass

    # Parent WhatsApp notifications are college-configured and asynchronous.
    # The worker re-reads the committed status and uses an idempotent delivery
    # record, so refreshes or repeated saves cannot send duplicate messages.
    if newly_marked_entries:
        try:
            from services.evolution_whatsapp_service import notify_lecture_parent_attendance_async
            notify_lecture_parent_attendance_async(vendor_id, lecture_id, newly_marked_entries)
        except Exception:
            logger.exception("Could not queue lecture parent WhatsApp notifications")

    return jsonify({
        "status": "marked", 
        "count": marked, 
        "already_marked": already_marked,
        "skipped_already_present_today": skipped_already_present_today,
        "tuition_attendance_mode": "daily" if daily_mode else "lecture_wise",
        "skipped_class_mismatch": skipped_class_mismatch
    })


# ── Per-student lecture history (vendor view) ──────────────────────────────────

@bulk_attendance_bp.route("/bulk-attendance/student/<int:person_id>", methods=["GET"])
@require_feature("bulk_image_attendance", "lecture_wise_reports")
@require_auth()
def get_student_lecture_history(person_id):
    vendor_id  = g.vendor_id
    start_date = request.args.get('start_date', '').strip()
    end_date   = request.args.get('end_date',   '').strip()

    conn = _row(get_db_connection())
    c    = conn.cursor()

    student_row = _student_face(c, vendor_id, person_id)
    if not student_row:
        conn.close()
        return jsonify({"error": "Student not found"}), 404
    student_custom_data = student_row[2]

    q = """
        SELECT l.id AS lecture_id, l.subject, l.class_year, l.division, l.branch,
               l.lecture_date, l.start_time, l.teacher,
               COALESCE(la.status, 'absent') AS status,
               la.marked_at
        FROM lectures l
        LEFT JOIN lecture_attendance la
               ON la.lecture_id = l.id AND la.person_id = ?
        WHERE l.vendor_id = ?
    """
    params = [person_id, vendor_id]
    if start_date:
        q += " AND l.lecture_date >= ?"; params.append(start_date)
    if end_date:
        q += " AND l.lecture_date <= ?"; params.append(end_date)
    q += " ORDER BY l.lecture_date DESC, l.start_time DESC"

    c.execute(q, params)
    rows = []
    for raw_row in c.fetchall() or []:
        row = dict(raw_row)
        if any((row.get('class_year'), row.get('division'), row.get('branch'))) and not class_scope_matches(
            student_custom_data,
            class_year=row.get('class_year'),
            division=row.get('division'),
            branch=row.get('branch'),
        ):
            continue
        rows.append(row)
    conn.close()
    return jsonify({"attendance": rows, "person_id": person_id})


# ── Parent: view child's lecture attendance ────────────────────────────────────

@bulk_attendance_bp.route("/parents/lecture-attendance", methods=["GET"])
def get_parent_lecture_attendance():
    """
    Public-ish endpoint authenticated via parent token (Bearer or cookie).
    Returns lecture attendance for the linked student.
    """
    auth_header = request.headers.get('Authorization')
    token = extract_token(auth_header) or request.cookies.get('token')
    if not token:
        return jsonify({"error": "Authentication required"}), 401

    token_data = verify_token(token)
    if not token_data or token_data.get('role') != 'parent':
        return jsonify({"error": "Invalid or expired token"}), 401

    conn = _row(get_db_connection())
    c    = conn.cursor()

    c.execute("SELECT id, vendor_id, selected_person_id, session_version FROM parent_users WHERE username = %s" if getattr(conn, "_is_pg", False) else "SELECT id, vendor_id, selected_person_id, session_version FROM parent_users WHERE username = ?", (token_data['username'],))
    pu = c.fetchone()
    if not pu:
        import logging
        logging.error(f"[DEBUG] Parent not found in lecture-attendance for username: '{token_data.get('username')}'")
        conn.close()
        return jsonify({"error": "Parent not found"}), 404

    # Validate session_version
    token_sv = token_data.get('sv')
    pu_sv    = pu['session_version'] if 'session_version' in (pu.keys() if hasattr(pu, 'keys') else {}) else 1
    if token_sv is None or int(token_sv) != int(pu_sv or 1):
        conn.close()
        return jsonify({"error": "Session expired"}), 401

    vendor_id = pu['vendor_id']
    if not (
        vendor_has_feature(vendor_id, "parent_login")
        and vendor_has_feature(vendor_id, "lecture_wise_reports")
    ):
        conn.close()
        return jsonify({"error": "Parent lecture reports are not enabled"}), 403
    person_id = pu['selected_person_id']
    if not person_id:
        # Try to resolve from student_parents
        c.execute(
            "SELECT person_id FROM student_parents WHERE parent_id = ? LIMIT 1",
            (pu['id'],)
        )
        sp = c.fetchone()
        person_id = sp['person_id'] if sp else None

    if not person_id:
        conn.close()
        return jsonify({"error": "No student linked to this parent account"}), 404

    student_row = _student_face(c, vendor_id, person_id)
    if not student_row:
        conn.close()
        return jsonify({"error": "No student linked to this parent account"}), 404
    student_custom_data = student_row[2]

    start_date = request.args.get('start_date', '').strip()
    end_date   = request.args.get('end_date',   '').strip()

    is_pg = getattr(conn, "_is_pg", False)
    ph = "%s" if is_pg else "?"

    q = f"""
        SELECT l.id AS lecture_id, l.subject, l.class_year, l.division, l.branch,
               l.lecture_date, l.start_time, l.teacher,
               COALESCE(la.status, 'absent') AS status,
               la.marked_at
        FROM lectures l
        LEFT JOIN lecture_attendance la
               ON la.lecture_id = l.id AND la.person_id = {ph}
        WHERE l.vendor_id = {ph}
    """
    params = [person_id, vendor_id]
    if start_date:
        q += f" AND l.lecture_date >= {ph}"; params.append(start_date)
    if end_date:
        q += f" AND l.lecture_date <= {ph}"; params.append(end_date)
    q += " ORDER BY l.lecture_date DESC, l.start_time DESC"

    c.execute(q, tuple(params))
    rows = []
    for r in (c.fetchall() or []):
        d = dict(r)
        if any((d.get('class_year'), d.get('division'), d.get('branch'))) and not class_scope_matches(
            student_custom_data,
            class_year=d.get('class_year'),
            division=d.get('division'),
            branch=d.get('branch'),
        ):
            continue
        # Format date for mobile app regex: YYYY-MM-DD
        if 'lecture_date' in d and d['lecture_date']:
            try:
                if hasattr(d['lecture_date'], 'strftime'):
                    d['lecture_date'] = d['lecture_date'].strftime('%Y-%m-%d')
                else:
                    d['lecture_date'] = str(d['lecture_date'])[:10]
            except Exception:
                pass
        rows.append(d)

    conn.close()
    return jsonify({"attendance": rows, "person_id": person_id})


# ── Faculty Mobile Sync ───────────────────────────────────────────────────────

@bulk_attendance_bp.route("/bulk-attendance/academic/scopes", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def academic_attendance_scopes():
    role = str(g.user_role or "").lower()
    if role not in (INSTITUTION_ADMIN_ROLES | FACULTY_ATTENDANCE_ROLES):
        return jsonify({"error": "Academic attendance access is not available for this role"}), 403
    conn = get_db_connection()
    try:
        ensure_academic_access_tables(conn)
        assigned_to_me = (
            role in FACULTY_ATTENDANCE_ROLES
            and str(request.args.get("assigned_to_me") or "").strip().lower()
            in {"1", "true", "yes"}
        )
        classes = (
            list_faculty_assigned_classes(conn, g.vendor_id, g.username)
            if assigned_to_me
            else _academic_attendance_classes(conn, g.vendor_id, g.username, role)
        )
        cursor = conn.cursor()
        for academic_class in classes:
            practical_params = [g.vendor_id, int(academic_class["id"])]
            practical_filter = ""
            if assigned_to_me:
                practical_filter = " AND LOWER(faculty_username) = LOWER(?)"
                practical_params.append(g.username)
            cursor.execute(
                """SELECT id, name, subject_name, session_type, faculty_username, room
                   FROM academic_practicals
                   WHERE vendor_id = ? AND class_id = ? AND status = 'ACTIVE'"""
                + practical_filter + " ORDER BY name, id",
                tuple(practical_params),
            )
            academic_class["practicals"] = [
                {
                    "id": row[0], "name": row[1], "subject_name": row[2],
                    "session_type": row[3], "faculty_username": row[4], "room": row[5],
                }
                for row in (cursor.fetchall() or [])
            ]
        return jsonify({"classes": classes, "role": role})
    finally:
        conn.close()


def _academic_report_request_filters():
    values = {}
    for key in ("session", "branch", "year", "semester", "division", "subject", "faculty"):
        value = " ".join(str(request.args.get(key) or "").strip().split())
        if len(value) > 120:
            raise ValueError(f"{key.replace('_', ' ').title()} filter is too long")
        values[key] = value
    class_value = str(request.args.get("class_id") or "").strip()
    if class_value:
        try:
            values["class_id"] = int(class_value)
        except ValueError as exc:
            raise ValueError("Select a valid class") from exc
    else:
        values["class_id"] = None
    attendance_type = str(request.args.get("attendance_type") or "ALL").strip().upper()
    if attendance_type not in {"ALL", "CLASS", "PRACTICAL", "EXAM"}:
        raise ValueError("Attendance type must be classes, practicals, exams, or all")
    values["attendance_type"] = attendance_type
    return values


@bulk_attendance_bp.route("/bulk-attendance/academic/reports", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def academic_attendance_reports():
    """Role-scoped academic attendance analytics for an inclusive 31-day window."""
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"branch_admin", "year_admin", "faculty"}:
        return jsonify({"error": "Academic report access is not available for this role"}), 403
    try:
        start_day, end_day = academic_report_dates(request.args.get("start_date"), request.args.get("end_date"))
        filters = _academic_report_request_filters()
        page = max(1, int(request.args.get("page", 1)))
        page_size = min(100, max(10, int(request.args.get("page_size", 25))))
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc) or "Invalid academic report filters"}), 400

    conn = _row(get_db_connection())
    try:
        ensure_academic_access_tables(conn)
        payload = _academic_report_payload(conn, g.vendor_id, g.username, role, start_day, end_day, filters)
        all_lectures = payload.pop("lectures")
        total = len(all_lectures)
        start = (page - 1) * page_size
        payload["lectures"] = all_lectures[start:start + page_size]
        payload["pagination"] = {
            "page": page, "page_size": page_size, "total": total,
            "pages": max(1, (total + page_size - 1) // page_size),
        }
        return jsonify(payload)
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    finally:
        conn.close()


@bulk_attendance_bp.route("/bulk-attendance/academic/reports/export.csv", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def export_academic_attendance_report():
    """Download the complete filtered report while preserving the same server-side scope checks."""
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"branch_admin", "year_admin", "faculty"}:
        return jsonify({"error": "Academic report access is not available for this role"}), 403
    try:
        start_day, end_day = academic_report_dates(request.args.get("start_date"), request.args.get("end_date"))
        filters = _academic_report_request_filters()
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc) or "Invalid academic report filters"}), 400

    conn = _row(get_db_connection())
    try:
        ensure_academic_access_tables(conn)
        payload = _academic_report_payload(conn, g.vendor_id, g.username, role, start_day, end_day, filters)
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    finally:
        conn.close()

    def csv_safe(value):
        text = str(value if value is not None else "")
        return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Type", "Date", "Time", "Session", "Branch", "Year", "Semester", "Division", "Class", "Activity", "Subject", "Faculty", "Students", "Present", "Absent", "Validated", "Pending", "Attendance %"])
    for item in payload["lectures"]:
        writer.writerow([csv_safe(value) for value in [
            item["attendance_type"], item["date"], item["start_time"], item["session"], item["branch"], item["year"],
            item["semester"] or "", item["division"], item["class_label"], item["session_title"], item["subject"], item["faculty"],
            item["students"], item["present"], item["absent"], item["validated"], item["pending"], item["percentage"],
        ]])
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = f'attachment; filename="academic-attendance-{start_day.isoformat()}-to-{end_day.isoformat()}.csv"'
    return response


@bulk_attendance_bp.route("/bulk-attendance/academic/records", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def academic_attendance_records():
    """Role-scoped class or practical attendance for one configured class/day."""
    role = str(g.user_role or "").lower()
    if role not in INSTITUTION_ADMIN_ROLES | {"branch_admin", "year_admin", "faculty"}:
        return jsonify({"error": "Academic attendance access is not available for this role"}), 403
    try:
        class_id = int(request.args.get("class_id", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "Select a valid class"}), 400
    day_value = str(request.args.get("date") or date.today().isoformat()).strip()[:10]
    try:
        selected_day = date.fromisoformat(day_value)
    except ValueError:
        return jsonify({"error": "Date must use YYYY-MM-DD format"}), 400
    subject = " ".join(str(request.args.get("subject") or "").strip().split())
    if len(subject) > 120:
        return jsonify({"error": "Subject is too long"}), 400
    lecture_id_value = str(request.args.get("lecture_id") or "").strip()
    attendance_type = str(request.args.get("attendance_type") or "CLASS").strip().upper()
    if attendance_type not in {"CLASS", "PRACTICAL"}:
        return jsonify({"error": "Attendance type must be class or practical"}), 400
    practical_id = None
    practical_id_value = str(request.args.get("practical_id") or "").strip()
    if practical_id_value:
        try:
            practical_id = int(practical_id_value)
        except (TypeError, ValueError):
            return jsonify({"error": "Select a valid configured practical"}), 400
        if practical_id <= 0 or attendance_type != "PRACTICAL":
            return jsonify({"error": "Select a valid configured practical"}), 400

    conn = _row(get_db_connection())
    try:
        ensure_academic_access_tables(conn)
        allowed = _academic_class_allowed(conn, g.vendor_id, g.username, role, class_id)
        if not allowed:
            return jsonify({"error": "This class is outside your assigned academic scope"}), 403
        c = conn.cursor()
        c.execute(
            """SELECT id, class_year, division, branch, label, academic_session_id,
                      program_id, year_of_study, semester
               FROM classes WHERE id = ? AND vendor_id = ?""",
            (class_id, g.vendor_id),
        )
        class_row = c.fetchone()
        if not class_row:
            return jsonify({"error": "Class not found"}), 404
        class_data = dict(class_row)
        lecture_sql = """SELECT l.id, l.subject, l.lecture_date, l.start_time, l.teacher,
                                COUNT(la.id) AS marked_count,
                                SUM(CASE WHEN LOWER(la.status) = 'present' THEN 1 ELSE 0 END) AS present_count,
                                COALESCE(l.practical_id, tt.practical_id, 0) AS practical_id,
                                CASE WHEN COALESCE(l.practical_id, tt.practical_id) IS NOT NULL
                                          OR UPPER(COALESCE(et.category, '')) IN ('PRACTICAL', 'LAB')
                                     THEN 'PRACTICAL' ELSE 'CLASS' END AS attendance_type,
                                COALESCE(ap.name, ce.title, l.subject) AS attendance_title
                         FROM lectures l
                         LEFT JOIN lecture_attendance la ON la.lecture_id = l.id AND la.vendor_id = l.vendor_id
                         LEFT JOIN academic_timetable_entries tt
                           ON tt.id = l.timetable_entry_id AND tt.vendor_id = l.vendor_id
                         LEFT JOIN academic_practicals ap
                           ON ap.id = COALESCE(l.practical_id, tt.practical_id) AND ap.vendor_id = l.vendor_id
                         LEFT JOIN academic_calendar_events ce
                           ON ce.id = l.academic_calendar_event_id AND ce.vendor_id = l.vendor_id
                         LEFT JOIN academic_event_types et
                           ON et.id = ce.event_type_id AND et.vendor_id = l.vendor_id
                         WHERE l.vendor_id = ? AND l.lecture_date = ?
                           AND (l.class_id = ? OR (l.class_id IS NULL
                             AND LOWER(TRIM(COALESCE(l.class_year, ''))) = LOWER(TRIM(?))
                             AND LOWER(TRIM(COALESCE(l.division, ''))) = LOWER(TRIM(?))
                             AND LOWER(TRIM(COALESCE(l.branch, ''))) = LOWER(TRIM(?))))"""
        params = [g.vendor_id, selected_day.isoformat(), class_id, class_data["class_year"] or "", class_data["division"] or "", class_data["branch"] or ""]
        if subject:
            lecture_sql += " AND LOWER(TRIM(l.subject)) = LOWER(TRIM(?))"
            params.append(subject)
        if attendance_type == "PRACTICAL":
            lecture_sql += " AND (COALESCE(l.practical_id, tt.practical_id) IS NOT NULL OR UPPER(COALESCE(et.category, '')) IN ('PRACTICAL', 'LAB'))"
            if practical_id is not None:
                lecture_sql += " AND COALESCE(l.practical_id, tt.practical_id) = ?"
                params.append(practical_id)
        else:
            lecture_sql += " AND COALESCE(l.practical_id, tt.practical_id) IS NULL AND UPPER(COALESCE(et.category, '')) NOT IN ('PRACTICAL', 'LAB')"
        lecture_sql += """ GROUP BY l.id, l.subject, l.lecture_date, l.start_time, l.teacher,
                            l.practical_id, tt.practical_id, et.category, ap.name, ce.title
                            ORDER BY l.start_time DESC, l.id DESC"""
        c.execute(lecture_sql, tuple(params))
        lectures = [dict(row) for row in (c.fetchall() or [])]
        if role == "faculty":
            lectures = [
                lecture for lecture in lectures
                if (
                    str(lecture.get("teacher") or "").strip().casefold()
                    == str(g.username or "").strip().casefold()
                ) or faculty_can_use_class_subject(
                    c, g.vendor_id, g.username, class_data["class_year"],
                    class_data["division"], class_data["branch"], lecture.get("subject") or "",
                )
            ]

        recorded_lectures = [
            item for item in lectures if int(item.get("marked_count") or 0) > 0
        ]
        if recorded_lectures:
            lectures = recorded_lectures
        elif lectures:
            deduped = []
            seen_drafts = set()
            for item in lectures:
                draft_key = (
                    str(item.get("subject") or "").strip().lower(),
                    str(item.get("start_time") or "").strip(),
                )
                if draft_key not in seen_drafts:
                    seen_drafts.add(draft_key)
                    deduped.append(item)
            lectures = deduped

        selected_lecture = None
        if lecture_id_value:
            selected_lecture = next((item for item in lectures if str(item["id"]) == lecture_id_value), None)
            if selected_lecture is None:
                return jsonify({"error": "The selected lecture does not match these filters"}), 400
        elif lectures:
            selected_lecture = lectures[0]

        roster_ids = _faculty_student_ids(c, g.vendor_id, [class_data])
        practical_id = int((selected_lecture or {}).get("practical_id") or 0)
        if practical_id and roster_ids:
            c.execute(
                """SELECT DISTINCT person_id FROM academic_practical_group_members
                   WHERE vendor_id = ? AND practical_id = ?""",
                (g.vendor_id, practical_id),
            )
            configured_members = {int(row[0]) for row in (c.fetchall() or [])}
            if configured_members:
                roster_ids &= configured_members
        students = []
        if roster_ids:
            marks = ",".join("?" for _ in roster_ids)
            c.execute(
                f"SELECT id, name, display_id FROM faces WHERE vendor_id = ? AND id IN ({marks}) ORDER BY name",
                (g.vendor_id, *sorted(roster_ids)),
            )
            students = [{"person_id": row[0], "name": row[1], "display_id": row[2]} for row in (c.fetchall() or [])]
        attendance = {}
        if selected_lecture:
            c.execute(
                """SELECT la.person_id, LOWER(la.status), la.marked_at
                   FROM lecture_attendance la
                   WHERE la.vendor_id = ? AND la.lecture_id = ?""",
                (g.vendor_id, selected_lecture["id"]),
            )
            attendance = {int(row[0]): {"status": row[1], "marked_at": row[2]} for row in (c.fetchall() or [])}
        records = []
        for student in students:
            mark = attendance.get(int(student["person_id"]), {})
            records.append({**student, "status": mark.get("status", "absent"), "marked_at": mark.get("marked_at")})
        present = sum(1 for item in records if item["status"] == "present")
        total = len(records)
        return jsonify({
            "class": class_data,
            "date": selected_day.isoformat(),
            "attendance_type": attendance_type,
            "lectures": lectures,
            "selected_lecture": selected_lecture,
            "records": records,
            "summary": {
                "total": total, "present": present, "absent": max(0, total - present),
                "percentage": round((present / total) * 100, 1) if total else 0,
            },
        })
    finally:
        conn.close()


@bulk_attendance_bp.route("/bulk-attendance/faculty/classes", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def faculty_assigned_classes():
    """Return classes and subjects assigned to the logged-in teaching identity.

    Faculty-capable administrators receive the same personal assignment scope
    as a dedicated faculty login. Platform Super Admin retains diagnostic
    access to all classes but cannot mark attendance.
    Response: {classes: [{id, class_year, division, branch, label, subjects: [str]}]}
    """
    role = str(g.user_role or "").lower()
    if role not in (FACULTY_ATTENDANCE_ROLES | {"super_admin"}):
        return jsonify({"error": "Forbidden"}), 403

    vendor_id = g.vendor_id
    username  = g.username

    conn = get_db_connection()
    c    = conn.cursor()
    if role in FACULTY_ATTENDANCE_ROLES:
        assigned = list_faculty_assigned_classes(conn, vendor_id, username)
        conn.close()
        return jsonify({"classes": [{
            "id": item["id"],
            "class_year": item.get("class_year") or "",
            "division": item.get("division") or "",
            "branch": item.get("branch") or "",
            "label": item.get("label") or f"{item.get('class_year') or ''}-{item.get('division') or ''}",
            "subjects": [mapping["subject"] for mapping in item["mapped_subjects"]],
        } for item in assigned]})

    c.execute(
        "SELECT id, class_year, division, branch, label, mapped_subjects "
        "FROM classes WHERE vendor_id = ? ORDER BY class_year, division",
        (vendor_id,),
    )
    rows = c.fetchall() or []
    conn.close()
    
    result = []
    for r in rows:
        try:
            ms = json.loads(r[5]) if r[5] else []
        except Exception:
            ms = []

        subjects = list({m["subject"] for m in ms if m.get("subject")})

        result.append({
            "id":         r[0],
            "class_year": r[1] or "",
            "division":   r[2] or "",
            "branch":     r[3] or "",
            "label":      r[4] or f"{r[1]}-{r[2]}",
            "subjects":   subjects,
        })

    return jsonify({"classes": result})


@bulk_attendance_bp.route("/bulk-attendance/faculty/dashboard", methods=["GET"])
@require_feature("bulk_image_attendance", "classes", "lecture_wise_reports")
@require_auth()
def faculty_dashboard():
    """Return attendance and correction metrics limited to this faculty login."""
    if str(g.user_role or "").lower() not in FACULTY_ATTENDANCE_ROLES:
        return jsonify({"error": "Faculty access required"}), 403

    vendor_id = g.vendor_id
    conn = get_db_connection()
    try:
        assigned = list_faculty_assigned_classes(conn, vendor_id, g.username)
        c = conn.cursor()
        student_ids = _faculty_student_ids(c, vendor_id, assigned)
        faculty_ids = _get_faculty_identifiers(c, g.username, vendor_id)
        c.execute(
            """SELECT id, subject, class_year, division, branch, lecture_date,
                      start_time, teacher, class_id
               FROM lectures WHERE vendor_id = ?
               ORDER BY lecture_date DESC, start_time DESC, id DESC LIMIT 500""",
            (vendor_id,),
        )
        lecture_rows = []
        for row in c.fetchall() or []:
            if not _faculty_matches(row[7], faculty_ids):
                continue
            subject = str(row[1] or "").strip().casefold()
            for scope in assigned:
                same_class = row[8] is not None and int(row[8]) == int(scope["id"])
                same_snapshot = all(
                    not str(expected or "").strip()
                    or str(expected or "").strip().casefold() == str(actual or "").strip().casefold()
                    for expected, actual in zip(
                        (scope.get("class_year"), scope.get("division"), scope.get("branch")),
                        (row[2], row[3], row[4]),
                    )
                )
                subjects = {
                    str(item.get("subject") or "").strip().casefold()
                    for item in scope.get("mapped_subjects") or []
                }
                if (same_class or same_snapshot) and subject in subjects:
                    lecture_rows.append(row)
                    break

        lecture_ids = [int(row[0]) for row in lecture_rows]
        counts = {}
        if lecture_ids:
            marks = ",".join("?" for _ in lecture_ids)
            c.execute(
                f"""SELECT lecture_id,
                            SUM(CASE WHEN LOWER(status) = 'present' THEN 1 ELSE 0 END),
                            COUNT(*)
                     FROM lecture_attendance
                     WHERE vendor_id = ? AND lecture_id IN ({marks})
                     GROUP BY lecture_id""",
                (vendor_id, *lecture_ids),
            )
            counts = {
                int(row[0]): {"present": int(row[1] or 0), "validated": int(row[2] or 0)}
                for row in c.fetchall() or []
            }

        today = date.today().isoformat()
        recent = []
        for row in lecture_rows[:8]:
            item_counts = counts.get(int(row[0]), {"present": 0, "validated": 0})
            recent.append({
                "id": int(row[0]), "subject": row[1] or "", "class_year": row[2] or "",
                "division": row[3] or "", "branch": row[4] or "",
                "lecture_date": str(row[5])[:10], "start_time": row[6] or "",
                **item_counts,
            })
        trend = []
        for offset in range(6, -1, -1):
            day = (date.today() - timedelta(days=offset)).isoformat()
            day_lectures = [row for row in lecture_rows if str(row[5])[:10] == day]
            trend.append({
                "date": day, "lectures": len(day_lectures),
                "present": sum(counts.get(int(row[0]), {}).get("present", 0) for row in day_lectures),
                "validated": sum(counts.get(int(row[0]), {}).get("validated", 0) for row in day_lectures),
            })
        subjects = sorted({
            mapping["subject"]
            for scope in assigned for mapping in scope.get("mapped_subjects") or []
            if mapping.get("subject")
        })

        # Preload bounded, faculty-scoped drill-down rows for the dashboard
        # summary cards.  The browser only switches between these datasets;
        # it never supplies IDs that could broaden the faculty member's scope.
        student_details = []
        if student_ids:
            student_marks = ",".join("?" for _ in student_ids)
            c.execute(
                f"""SELECT id, name, display_id, custom_data
                     FROM faces
                     WHERE vendor_id = ? AND id IN ({student_marks})
                     ORDER BY name, display_id LIMIT 200""",
                (vendor_id, *sorted(student_ids)),
            )
            for student in c.fetchall() or []:
                scope = class_scope_for(student[3])
                student_details.append({
                    "id": int(student[0]),
                    "name": student[1] or "",
                    "display_id": student[2] or "",
                    "branch": scope.get("branch") or "",
                    "class_year": scope.get("class_year") or "",
                    "division": scope.get("division") or "",
                })

        class_details = [{
            "id": int(scope["id"]),
            "session": scope.get("session_code") or "",
            "branch": scope.get("program_code") or scope.get("branch") or "",
            "program": scope.get("program_name") or "",
            "class_year": scope.get("year_of_study") or scope.get("class_year") or "",
            "semester": scope.get("semester"),
            "division": scope.get("division") or "",
            "label": scope.get("label") or "",
            "subjects": sorted({
                str(mapping.get("subject") or "").strip()
                for mapping in scope.get("mapped_subjects") or []
                if str(mapping.get("subject") or "").strip()
            }),
        } for scope in assigned]

        subject_details = []
        for subject_name in subjects:
            matching_scopes = [scope for scope in class_details if subject_name in scope["subjects"]]
            subject_details.append({
                "name": subject_name,
                "scope_count": len(matching_scopes),
                "scopes": [scope["label"] for scope in matching_scopes if scope["label"]],
            })

        lecture_lookup = {
            int(row[0]): {
                "subject": row[1] or "", "class_year": row[2] or "",
                "division": row[3] or "", "branch": row[4] or "",
                "lecture_date": str(row[5])[:10], "start_time": row[6] or "",
            }
            for row in lecture_rows
        }
        present_today_details = []
        validated_details = []
        if lecture_ids:
            marks = ",".join("?" for _ in lecture_ids)
            c.execute(
                f"""SELECT la.lecture_id, la.person_id, la.status, la.marked_at,
                            f.name, f.display_id
                     FROM lecture_attendance la
                     JOIN faces f ON f.id = la.person_id AND f.vendor_id = la.vendor_id
                     WHERE la.vendor_id = ? AND la.lecture_id IN ({marks})
                     ORDER BY la.marked_at DESC, la.lecture_id DESC LIMIT 200""",
                (vendor_id, *lecture_ids),
            )
            for attendance in c.fetchall() or []:
                lecture = lecture_lookup.get(int(attendance[0]), {})
                detail = {
                    "lecture_id": int(attendance[0]),
                    "person_id": int(attendance[1]),
                    "status": str(attendance[2] or "absent").lower(),
                    "marked_at": str(attendance[3] or ""),
                    "student": attendance[4] or "",
                    "display_id": attendance[5] or "",
                    **lecture,
                }
                validated_details.append(detail)
                if detail["lecture_date"] == today and detail["status"] == "present":
                    present_today_details.append(detail)

        correction_details = []
        correction_count = 0
        if student_ids:
            student_marks = ",".join("?" for _ in student_ids)
            correction_params = (vendor_id, g.username, *sorted(student_ids))
            c.execute(
                f"""SELECT COUNT(*) FROM person_embeddings pe
                     WHERE pe.vendor_id = ?
                       AND LOWER(COALESCE(pe.confirmed_by, '')) = LOWER(?)
                       AND pe.source = 'faculty_correction'
                       AND pe.person_id IN ({student_marks})""",
                correction_params,
            )
            correction_count = int((c.fetchone() or [0])[0] or 0)
            c.execute(
                f"""SELECT pe.id, pe.person_id, f.name, f.display_id,
                            pe.class_year, pe.division, pe.branch,
                            pe.confirmed_at, pe.created_at
                     FROM person_embeddings pe
                     JOIN faces f ON f.id = pe.person_id AND f.vendor_id = pe.vendor_id
                     WHERE pe.vendor_id = ?
                       AND LOWER(COALESCE(pe.confirmed_by, '')) = LOWER(?)
                       AND pe.source = 'faculty_correction'
                       AND pe.person_id IN ({student_marks})
                     ORDER BY COALESCE(pe.confirmed_at, pe.created_at) DESC LIMIT 200""",
                correction_params,
            )
            correction_details = [{
                "id": int(row[0]), "person_id": int(row[1]),
                "student": row[2] or "", "display_id": row[3] or "",
                "class_year": row[4] or "", "division": row[5] or "",
                "branch": row[6] or "",
                "corrected_at": str(row[7] or row[8] or ""),
            } for row in c.fetchall() or []]

        return jsonify({
            "summary": {
                "assigned_classes": len(assigned), "assigned_subjects": len(subjects),
                "students": len(student_ids), "lectures": len(lecture_rows),
                "validated_records": sum(item.get("validated", 0) for item in counts.values()),
                "present_today": sum(
                    counts.get(int(row[0]), {}).get("present", 0)
                    for row in lecture_rows if str(row[5])[:10] == today
                ),
                "model_corrections": correction_count,
            },
            "classes": assigned, "subjects": subjects,
            "recent_lectures": recent, "trend": trend,
            "details": {
                "students": student_details,
                "assigned_classes": class_details,
                "assigned_subjects": subject_details,
                "present_today": present_today_details,
                "validated_records": validated_details,
                "model_corrections": correction_details,
            },
        })
    finally:
        conn.close()


@bulk_attendance_bp.route("/bulk-attendance/faculty/sync", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def faculty_sync_attendance():
    """Accept queued attendance records from AttendX faculty mobile app."""
    correction_roles = {
        "faculty", "branch_admin", "year_admin", "vendor_admin", "admin", "owner", "super_admin",
    }
    if g.user_role not in correction_roles:
        return jsonify({"error": "Forbidden"}), 403

    vendor_id = g.vendor_id
    payload   = request.get_json(silent=True) or {}
    records   = payload.get("records", [])
    if not records:
        return jsonify({"error": "No records provided"}), 400

    conn = get_db_connection()
    c    = conn.cursor()
    is_pg = getattr(conn, "_is_pg", False)
    ph    = "%s" if is_pg else "?"

    synced = 0
    errors = 0
    now    = datetime.now().isoformat()

    for rec in records:
        try:
            lecture_id = int(rec.get("lecture_id", 0))
            person_id  = str(rec.get("person_id", "")).strip()
            status     = str(rec.get("status", "present")).strip()
            ts         = str(rec.get("timestamp", now))
            if not lecture_id or not person_id:
                errors += 1
                continue

            # Verify lecture belongs to vendor and get metadata
            c.execute(
                f"SELECT id, subject, class_year, division, branch, lecture_date FROM lectures WHERE id = {ph} AND vendor_id = {ph}",
                (lecture_id, vendor_id),
            )
            lecture = c.fetchone()
            if not lecture:
                errors += 1
                continue

            if hasattr(lecture, 'keys') and callable(lecture.keys):
                l_subj = lecture.get('subject', '')
                l_year = lecture.get('class_year', '')
                l_div  = lecture.get('division', '')
                l_branch = lecture.get('branch', '')
                l_date = str(lecture.get('lecture_date') or '')[:10]
            else:
                l_subj = lecture[1] if len(lecture) > 1 else ''
                l_year = lecture[2] if len(lecture) > 2 else ''
                l_div  = lecture[3] if len(lecture) > 3 else ''
                l_branch = lecture[4] if len(lecture) > 4 else ''
                l_date = str(lecture[5] if len(lecture) > 5 and lecture[5] else '')[:10]

            if str(g.user_role or "").lower() in FACULTY_ATTENDANCE_ROLES and not _faculty_can_use_scope(
                c, vendor_id, g.username, l_year, l_div, l_branch, l_subj,
            ):
                errors += 1
                continue

            student_row = _student_face(
                c, vendor_id, person_id, class_year=l_year,
                division=l_div, branch=l_branch,
            )
            if not student_row:
                errors += 1
                continue

            # Tuition Daily Mode: skip if already marked present today (do not re-mark present or absent)
            try:
                c.execute(f"SELECT vertical, tuition_attendance_mode FROM vendors WHERE id = {ph}", (vendor_id,))
                vm = c.fetchone()
                if vm:
                    vv = str((vm["vertical"] if hasattr(vm, "keys") else vm[0]) or "").strip().lower()
                    vd = str((vm["tuition_attendance_mode"] if hasattr(vm, "keys") else vm[1]) or "lecture_wise").strip().lower()
                    if vv in ("tuition_bulk_attendance", "tuition") and vd == "daily":
                        eff_d = l_date or str(ts)[:10]
                        c.execute(
                            f"""SELECT 1
                                  FROM lecture_attendance la
                                  JOIN lectures l ON l.id = la.lecture_id
                                 WHERE la.vendor_id = {ph}
                                   AND la.person_id = {ph}
                                   AND LOWER(COALESCE(la.status, '')) = 'present'
                                   AND (
                                     CAST(l.lecture_date AS TEXT) = {ph}
                                     OR (l.lecture_date IS NULL AND SUBSTR(CAST(la.marked_at AS TEXT), 1, 10) = {ph})
                                   )
                                 LIMIT 1""",
                            (vendor_id, person_id, eff_d, eff_d),
                        )
                        if c.fetchone():
                            continue
            except Exception:
                pass

            if is_pg:
                c.execute(
                    """INSERT INTO lecture_attendance (lecture_id, vendor_id, person_id, status, marked_at)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (lecture_id, person_id) DO UPDATE
                       SET status = EXCLUDED.status, marked_at = EXCLUDED.marked_at""",
                    (lecture_id, vendor_id, person_id, status, ts),
                )
            else:
                c.execute(
                    """INSERT OR REPLACE INTO lecture_attendance
                       (lecture_id, vendor_id, person_id, status, marked_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (lecture_id, vendor_id, person_id, status, ts),
                )

            # Sync to core attendance logs if present
            if status == 'present':
                name = student_row[1]
                
                c.execute(
                    f"SELECT id FROM attendance WHERE person_id = {ph} AND lecture_id = {ph} AND vendor_id = {ph}",
                    (person_id, lecture_id, vendor_id)
                )
                if not c.fetchone():
                    img = rec.get("image", "")
                    AttendanceEventIngestionService.ingest(
                        c,
                        LegacyAttendanceEvent(
                            name=name,
                            timestamp=ts,
                            status="CHECK_IN",
                            activity="Lecture",
                            person_id=int(person_id),
                            vendor_id=vendor_id,
                            captured_image=img,
                            is_late=0,
                            device_id="Faculty_App",
                            class_year=l_year,
                            division=l_div,
                            branch=l_branch,
                            subject=l_subj,
                            lecture_id=lecture_id,
                            source=AttendanceEventSource.FACULTY_APP.value,
                            source_event_id=f"lecture:{lecture_id}:person:{person_id}",
                            verification_method="FACE",
                        ),
                    )
            synced += 1
        except Exception as e:
            logger.warning("faculty_sync record error: %s", e)
            errors += 1

    conn.commit()
    conn.close()
    return jsonify({"synced": synced, "errors": errors})


@bulk_attendance_bp.route("/bulk-attendance/faculty/scan", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
def faculty_scan_image():
    """Faculty submits a photo; starts async detection, returns job_id immediately.

    POST  {image: base64_str, lecture_id: int (optional)}
    Returns {job_id, status: "processing"}  — poll /scan/status/<job_id>
    """
    import base64 as _b64

    role = str(g.user_role or "").lower()
    if role not in (FACULTY_ATTENDANCE_ROLES | {"super_admin"}):
        return jsonify({"error": "Faculty access required"}), 403

    vendor_id = g.vendor_id
    data      = request.get_json(silent=True) or request.form.to_dict() or {}
    img_b64   = data.get("image")

    if not img_b64:
        if "image" in request.files:
            uploaded = request.files["image"].read((10 * 1024 * 1024) + 1)
            if len(uploaded) > 10 * 1024 * 1024:
                return jsonify({"error": "Image must be 10 MB or smaller"}), 413
            img_b64 = "data:image/jpeg;base64," + _b64.b64encode(uploaded).decode()
        else:
            return jsonify({"error": "image required"}), 400

    if not isinstance(img_b64, str) or len(img_b64) > 14 * 1024 * 1024:
        return jsonify({"error": "Image must be 10 MB or smaller"}), 413
    try:
        header, encoded = img_b64.split(",", 1) if "," in img_b64 else ("", img_b64)
        if header and not any(kind in header.lower() for kind in ("image/jpeg", "image/png", "image/webp")):
            return jsonify({"error": "Only JPEG, PNG, or WebP images are supported"}), 400
        raw = _b64.b64decode(encoded, validate=True)
        if not raw or len(raw) > 10 * 1024 * 1024:
            return jsonify({"error": "Image must be between 1 byte and 10 MB"}), 413
    except Exception:
        return jsonify({"error": "invalid image encoding"}), 400

    params = {
        "fast": True, "crop_mode": "Portrait", "det_max_side": 1280,
        "person_type": "student",
    }
    lecture_id = data.get("lecture_id")
    class_id = data.get("class_id")
    if role in FACULTY_ATTENDANCE_ROLES and not lecture_id and not class_id:
        return jsonify({"error": "Select one of your assigned classes before scanning"}), 400
    if class_id:
        conn = get_db_connection()
        try:
            assigned_class = faculty_can_access_class(
                conn, vendor_id, g.username, class_id=class_id,
            ) if role in FACULTY_ATTENDANCE_ROLES else None
            if role in FACULTY_ATTENDANCE_ROLES and not assigned_class:
                return jsonify({"error": "This class is not assigned to you"}), 403
            if not assigned_class:
                c = conn.cursor()
                c.execute(
                    "SELECT id, class_year, division, branch FROM classes WHERE id = ? AND vendor_id = ?",
                    (class_id, vendor_id),
                )
                row = c.fetchone()
                if not row:
                    return jsonify({"error": "Class not found"}), 404
                assigned_class = {"id": row[0], "class_year": row[1], "division": row[2], "branch": row[3]}
            params.update({
                "class_year": assigned_class.get("class_year") or "",
                "division": assigned_class.get("division") or "",
                "branch": assigned_class.get("branch") or "",
            })
        finally:
            conn.close()
    if lecture_id:
        conn = get_db_connection()
        try:
            c = conn.cursor()
            c.execute(
                "SELECT class_year, division, branch, subject FROM lectures WHERE id = ? AND vendor_id = ?",
                (lecture_id, vendor_id),
            )
            lecture = c.fetchone()
            if not lecture:
                return jsonify({"error": "Lecture not found"}), 404
            if role in FACULTY_ATTENDANCE_ROLES and not _faculty_can_use_scope(
                c, vendor_id, g.username, lecture[0], lecture[1], lecture[2], lecture[3],
            ):
                return jsonify({"error": "This lecture is not assigned to you"}), 403
            params.update({
                "class_year": lecture[0] or "",
                "division": lecture[1] or "",
                "branch": lecture[2] or "",
            })
        finally:
            conn.close()

    _cleanup_scan_jobs()
    job_id = str(_uuid.uuid4())
    with _SCAN_JOBS_LOCK:
        _SCAN_JOBS[job_id] = {
            "status": "processing", "faces": [], "created_at": _time.time(),
            "vendor_id": vendor_id, "username": g.username,
        }

    t = _threading.Thread(target=_run_scan_job, args=(job_id, raw, params, vendor_id), daemon=True)
    t.start()

    return jsonify({"job_id": job_id, "status": "processing"})


@bulk_attendance_bp.route("/bulk-attendance/faculty/scan/status/<job_id>", methods=["GET"])
@require_feature("bulk_image_attendance")
@require_auth()
def faculty_scan_status(job_id):
    """Poll for async scan result.

    Returns {status: "processing"} or {status: "done", faces: [...], count: N}
    """
    if str(g.user_role or "").lower() not in (FACULTY_ATTENDANCE_ROLES | {"super_admin"}):
        return jsonify({"error": "Faculty access required"}), 403

    with _SCAN_JOBS_LOCK:
        job = dict(_SCAN_JOBS.get(job_id, {}))

    if not job:
        return jsonify({"error": "Job not found or expired"}), 404
    if int(job.get("vendor_id") or 0) != int(g.vendor_id or 0) or str(job.get("username") or "").lower() != str(g.username or "").lower():
        return jsonify({"error": "Job not found or expired"}), 404

    if job["status"] == "processing":
        return jsonify({"status": "processing"})

    return jsonify({"status": "done", "faces": job["faces"], "count": len(job["faces"])})


@bulk_attendance_bp.route("/bulk-attendance/faculty/class-students", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def faculty_class_students():
    """Return students in a specific class/division (for relabeling UI).

    GET ?class_year=FY&division=A
    Returns {students: [{id, name}]}
    """
    role = str(g.user_role or "").lower()
    if role not in (FACULTY_ATTENDANCE_ROLES | {"super_admin"}):
        return jsonify({"error": "Forbidden"}), 403

    vendor_id  = g.vendor_id
    class_id   = request.args.get("class_id", "").strip()
    class_year = request.args.get("class_year", "").strip()
    division   = request.args.get("division", "").strip()
    branch     = request.args.get("branch", "").strip()

    if not any((class_id, class_year, division, branch)):
        return jsonify({"error": "class_id or class scope is required"}), 400

    conn   = get_db_connection()
    c      = conn.cursor()
    is_pg  = getattr(conn, "_is_pg", False)
    ph     = "%s" if is_pg else "?"

    assigned_class = None
    if role in FACULTY_ATTENDANCE_ROLES:
        assigned_class = faculty_can_access_class(
            conn, vendor_id, g.username, class_id=class_id,
            class_year=class_year, division=division, branch=branch,
        )
        if not assigned_class:
            conn.close()
            return jsonify({"error": "This class is not assigned to you"}), 403
        class_id = str(assigned_class.get("id") or "")
        class_year = str(assigned_class.get("class_year") or "")
        division = str(assigned_class.get("division") or "")
        branch = str(assigned_class.get("branch") or "")

    roster_scope = assigned_class
    if class_id and not roster_scope:
        c.execute(
            """SELECT id, class_year, division, branch, academic_session_id,
                      program_id, year_of_study, semester
               FROM classes WHERE vendor_id = ? AND id = ?""",
            (vendor_id, class_id),
        )
        scope_row = c.fetchone()
        if not scope_row:
            conn.close()
            return jsonify({"error": "Class not found"}), 404
        roster_scope = {
            "id": scope_row[0], "class_year": scope_row[1],
            "division": scope_row[2], "branch": scope_row[3],
            "academic_session_id": scope_row[4], "program_id": scope_row[5],
            "year_of_study": scope_row[6], "semester": scope_row[7],
        }
    if not roster_scope:
        roster_scope = {
            "id": None, "class_year": class_year, "division": division,
            "branch": branch, "academic_session_id": None,
            "program_id": None, "year_of_study": None, "semester": None,
        }

    roster_ids = _faculty_student_ids(c, vendor_id, [roster_scope])
    rows = []
    if roster_ids:
        marks = ",".join([ph] * len(roster_ids))
        c.execute(
            f"""SELECT f.id, f.name, f.custom_data, f.display_id,
                   CASE WHEN COALESCE(f.face_image, '') <> '' THEN 1 ELSE 0 END AS has_face,
                   (SELECT COUNT(*) FROM person_embeddings pe
                    WHERE pe.vendor_id = f.vendor_id AND pe.person_id = f.id
                      AND COALESCE(pe.status, 'trusted') = 'trusted') AS embedding_count,
                   (SELECT su.role FROM system_users su
                    WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                    ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                    LIMIT 1) AS system_role
             FROM faces f
             WHERE f.vendor_id = {ph} AND f.id IN ({marks})
             ORDER BY f.display_id ASC""",
            (vendor_id, *sorted(roster_ids)),
        )
        rows = list(c.fetchall() or [])

    logger.info(
        "Faculty student roster username=%s vendor_id=%s class_id=%s resolved=%s returned=%s",
        g.username, vendor_id, class_id or "legacy-scope", len(roster_ids), len(rows),
    )

    conn.close()

    students = [{
        "id": str(row[0]), "name": row[1] or "", "display_id": row[3],
        "has_face": bool(row[4]), "embedding_count": int(row[5] or 0),
        "image_url": f"/api/persons/{int(row[0])}/image" if row[4] else None,
    } for row in rows]
    return jsonify({"students": students, "scope": {
        "class_id": class_id, "class_year": class_year,
        "division": division, "branch": branch,
    }})


@bulk_attendance_bp.route("/bulk-attendance/faculty/save-embedding", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
def faculty_save_embedding():
    """Store a corrected face embedding (faculty relabels a student).

    POST {person_id, emb_vec: base64(float32 bytes)}
    """
    import base64 as _b64, numpy as _np

    role = str(g.user_role or "").lower()
    if role not in (FACULTY_ATTENDANCE_ROLES | {"super_admin"}):
        return jsonify({"error": "Forbidden"}), 403

    vendor_id    = g.vendor_id
    data         = request.get_json(silent=True) or {}
    person_id    = data.get("person_id")
    emb_vec_b64  = data.get("emb_vec")
    face_image   = data.get("face_image")

    if not person_id or not emb_vec_b64:
        return jsonify({"error": "person_id and emb_vec required"}), 400
    if not isinstance(emb_vec_b64, str) or len(emb_vec_b64) > 16_384:
        return jsonify({"error": "invalid emb_vec encoding"}), 400
    if face_image is not None and (
        not isinstance(face_image, str)
        or len(face_image) > 1_500_000
        or not face_image.startswith(("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,"))
    ):
        return jsonify({"error": "invalid face image"}), 400

    try:
        person_id = int(person_id)
    except (TypeError, ValueError):
        return jsonify({"error": "person_id must be a whole number"}), 400

    try:
        vec_bytes = _b64.b64decode(emb_vec_b64, validate=True)
        emb       = _np.frombuffer(vec_bytes, dtype=_np.float32).copy()
        if emb.size == 0:
            return jsonify({"error": "empty embedding"}), 400
    except Exception:
        return jsonify({"error": "invalid emb_vec encoding"}), 400

    from services.batch_recognition import EMBEDDING_MODEL_VERSION as _EMB_VER
    from services.bulk_face_engine import EMBEDDING_DIM as _EMB_DIM
    from utils import invalidate_vendor_emb_cache

    if emb.size != _EMB_DIM:
        return jsonify({"error": f"Expected {_EMB_DIM}-d embedding, got {emb.size}-d"}), 400
    emb_norm = float(_np.linalg.norm(emb))
    if not _np.isfinite(emb_norm) or emb_norm <= 1e-12:
        return jsonify({"error": "invalid zero embedding"}), 400
    emb = (emb / emb_norm).astype(_np.float32)

    conn   = get_db_connection()
    c      = conn.cursor()
    is_pg  = getattr(conn, "_is_pg", False)

    try:
        acquire_vendor_mutation_locks(conn, [vendor_id])
        if role in FACULTY_ATTENDANCE_ROLES and not faculty_can_access_student(
            conn, vendor_id, g.username, person_id,
        ):
            return jsonify({"error": "This student is not assigned to you"}), 403
        if g.user_role in {"branch_admin", "year_admin"} and not branch_admin_can_access_student(
            conn, vendor_id, g.username, person_id, g.user_role,
        ):
            return jsonify({"error": "This student is outside your academic scope"}), 403
        student_row = _student_face(c, vendor_id, person_id)
        if not student_row:
            return jsonify({"error": "Student not found"}), 404

        scope = class_scope_for(student_row[2])
        class_year = scope["class_year"]
        division   = scope["division"]
        branch     = scope["branch"]

        vec_blob = emb.tobytes()
        dim      = int(emb.size)
        now      = datetime.now().isoformat()
        assert_face_profile_capacity(conn, vendor_id, person_id)

        sample_status = "pending" if g.user_role in FACULTY_ATTENDANCE_ROLES else "trusted"
        if is_pg:
            c.execute(
                """INSERT INTO person_embeddings
                   (vendor_id, person_id, class_year, division, branch, vec, dim,
                    model_version, source, status, confirmed_by, confirmed_at, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    vendor_id, person_id, class_year, division, branch, vec_blob, dim,
                    _EMB_VER, 'faculty_correction', sample_status,
                    str(getattr(g, 'username', '') or '') if sample_status == "trusted" else None,
                    now if sample_status == "trusted" else None, now,
                ),
            )
        else:
            c.execute(
                """INSERT INTO person_embeddings
                   (vendor_id, person_id, class_year, division, branch, vec, dim,
                    model_version, source, status, confirmed_by, confirmed_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    vendor_id, person_id, class_year, division, branch, vec_blob, dim,
                    _EMB_VER, 'faculty_correction', sample_status,
                    str(getattr(g, 'username', '') or '') if sample_status == "trusted" else None,
                    now if sample_status == "trusted" else None, now,
                ),
            )
        embedding_id = int(c.lastrowid)
        source_group_id = f"faculty-correction:{_uuid.uuid4().hex}"
        compact_face = compact_image_data_url(face_image, max_size=220, quality=60) if face_image else None
        c.execute(
            """INSERT INTO face_training_samples
               (vendor_id, embedding_id, person_id, source_group_id, source,
                image_reference, augmentation_manifest, status, created_by,
                confirmed_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'faculty_correction', ?, ?, ?, ?, ?, ?, ?)""",
            (
                vendor_id, embedding_id, person_id, source_group_id, compact_face,
                json.dumps({"strategy": "none", "accepted_views": ["original"]}),
                sample_status, g.username,
                g.username if sample_status == "trusted" else None, now, now,
            ),
        )

        conn.commit()
    except SubscriptionCapacityError as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"error": str(exc), "code": exc.code, "resource": exc.resource}), exc.status
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.exception("Could not save faculty face correction")
        return jsonify({"error": "Could not save the face correction"}), 500
    finally:
        try:
            conn.close()
        except Exception:
            pass

    invalidate_vendor_emb_cache(vendor_id)
    try:
        from metric_learning import schedule_retrain
        schedule_retrain(int(vendor_id))
    except Exception:
        logger.exception("Could not schedule model refresh after faculty correction")
    try:
        from app import socketio
        socketio.emit(
            "face_training_updated",
            {"vendor_id": vendor_id, "person_ids": [person_id], "status": sample_status},
            room=f"vendor_{vendor_id}",
        )
    except Exception:
        pass
    return jsonify({"success": True, "status": sample_status})
