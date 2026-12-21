"""
Bulk Attendance (Lecture-based) routes
---------------------------------------
- Superadmin configures custom registration fields per vendor
- Vendor creates lectures and marks students present/absent per lecture
- Parents view their child's lecture attendance
"""
import json
import sqlite3
import logging
import traceback
import uuid as _uuid
import threading as _threading
import time as _time
from flask import Blueprint, request, jsonify, g, current_app
from datetime import date, datetime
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
from domain.attendance import AttendanceEventSource
from services.academic_access_service import ensure_academic_access_tables

logger = logging.getLogger(__name__)
bulk_attendance_bp = Blueprint('bulk_attendance', __name__)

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
    c.execute(
        """SELECT 1 FROM faculty_academic_assignments a
           JOIN classes cl ON cl.id = a.class_id AND cl.vendor_id = a.vendor_id
           WHERE a.vendor_id = ? AND LOWER(a.faculty_username) = LOWER(?)
             AND LOWER(TRIM(COALESCE(cl.class_year, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(COALESCE(cl.division, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(COALESCE(cl.branch, ''))) = LOWER(TRIM(?))
             AND LOWER(TRIM(a.subject_name)) = LOWER(TRIM(?)) LIMIT 1""",
        (vendor_id, username, class_year or "", division or "", branch or "", subject or ""),
    )
    return bool(c.fetchone())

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

    return jsonify({"fields": configured_fields, "custom_fields": configured_fields})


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
    if g.user_role == "faculty":
        q += """ AND EXISTS (
            SELECT 1 FROM faculty_academic_assignments a
            JOIN classes cl ON cl.id = a.class_id AND cl.vendor_id = a.vendor_id
            WHERE a.vendor_id = l.vendor_id AND LOWER(a.faculty_username) = LOWER(?)
              AND LOWER(TRIM(COALESCE(cl.class_year, ''))) = LOWER(TRIM(COALESCE(l.class_year, '')))
              AND LOWER(TRIM(COALESCE(cl.division, ''))) = LOWER(TRIM(COALESCE(l.division, '')))
              AND LOWER(TRIM(COALESCE(cl.branch, ''))) = LOWER(TRIM(COALESCE(l.branch, '')))
              AND LOWER(TRIM(a.subject_name)) = LOWER(TRIM(l.subject)))"""
        params.append(g.username)
    q += " ORDER BY l.lecture_date DESC, l.start_time DESC, l.id DESC"

    c.execute(q, params)
    lectures = [dict(r) for r in (c.fetchall() or [])]
    conn.close()
    return jsonify({"lectures": lectures})


@bulk_attendance_bp.route("/bulk-attendance/lectures", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def create_lecture():
    vendor_id = g.vendor_id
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
    if is_school_hostel(vendor_vertical(c, vendor_id)):
        if not any((class_year, division, branch)):
            conn.close()
            return jsonify({"error": "A class is required for student attendance"}), 400
        c.execute(
            """SELECT id FROM classes WHERE vendor_id = ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?)) LIMIT 1""",
            (vendor_id, class_year, division, branch),
        )
        class_row = c.fetchone()
        if not class_row:
            conn.close()
            return jsonify({"error": "Select a valid configured class"}), 400
        class_id = int(class_row[0])
    elif any((class_year, division, branch)):
        c.execute(
            """SELECT id FROM classes WHERE vendor_id = ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?)) LIMIT 1""",
            (vendor_id, class_year, division, branch),
        )
        class_row = c.fetchone()
        class_id = int(class_row[0]) if class_row else None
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
    if g.user_role == "faculty" and not schedule_source and class_id is not None:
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
                          e.start_time, t.attendance_mode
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
                """SELECT id, class_id, subject_name, faculty_username, start_time, weekday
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
        if g.user_role == "faculty" and str(data.get("teacher") or "").strip().lower() != str(g.username or "").strip().lower():
            conn.close()
            return jsonify({"error": "This scheduled period is assigned to another faculty member"}), 403
    if g.user_role == "faculty" and not _faculty_can_use_scope(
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
            teacher, class_id, academic_calendar_event_id, timetable_entry_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
    conn = _row(get_db_connection())
    c    = conn.cursor()
    vertical = vendor_vertical(c, vendor_id)

    c.execute("SELECT * FROM lectures WHERE id = ? AND vendor_id = ?", (lecture_id, vendor_id))
    lec = c.fetchone()
    if not lec:
        conn.close()
        return jsonify({"error": "Lecture not found"}), 404

    if g.user_role == "faculty":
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
    result['attendance']    = sorted(roster, key=lambda x: (x['status'] != 'present', x['name'] or ''))
    result['present_count'] = sum(1 for r in roster if r['status'] == 'present')
    result['absent_count']  = sum(1 for r in roster if r['status'] == 'absent')
    return jsonify(result)


@bulk_attendance_bp.route("/bulk-attendance/lectures/<int:lecture_id>", methods=["DELETE"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def delete_lecture(lecture_id):
    vendor_id = g.vendor_id
    conn = get_db_connection()
    ensure_academic_access_tables(conn)
    c    = conn.cursor()
    if g.user_role == "faculty":
        c.execute("SELECT subject, class_year, division, branch FROM lectures WHERE id = ? AND vendor_id = ?", (lecture_id, vendor_id))
        lecture = c.fetchone()
        if not lecture or not _faculty_can_use_scope(c, vendor_id, g.username, lecture[1], lecture[2], lecture[3], lecture[0]):
            conn.close()
            return jsonify({"error": "This lecture is not assigned to you"}), 403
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

    c.execute("SELECT id, subject, class_year, division, branch, academic_calendar_event_id FROM lectures WHERE id = ? AND vendor_id = ?", (lecture_id, vendor_id))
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
    else: # tuple
        l_subj = lecture[1] if len(lecture) > 1 else ''
        l_year = lecture[2] if len(lecture) > 2 else ''
        l_div  = lecture[3] if len(lecture) > 3 else ''
        l_branch = lecture[4] if len(lecture) > 4 else ''
        calendar_event_id = lecture[5] if len(lecture) > 5 else None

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

    if g.user_role == "faculty" and not _faculty_can_use_scope(
        c, vendor_id, g.username, l_year, l_div, l_branch, l_subj,
    ):
        conn.close()
        return jsonify({"error": "This lecture is not assigned to you"}), 403

    # Build lecture class key for validation (empty means no restriction)
    lecture_class_year   = (l_year or '').strip()
    lecture_class_div    = (l_div  or '').strip()
    lecture_has_class    = bool(lecture_class_year or lecture_class_div)

    now = client_now or datetime.now().isoformat()
    marked = 0
    skipped_class_mismatch = 0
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
            c.execute(
                "SELECT id FROM lecture_attendance WHERE lecture_id = ? AND person_id = ?",
                (l_id, pid)
            )
            if c.fetchone():
                c.execute(
                    "UPDATE lecture_attendance SET status = ?, marked_at = ? WHERE lecture_id = ? AND person_id = ?",
                    (status, now, l_id, pid)
                )
            else:
                c.execute(
                    "INSERT INTO lecture_attendance (vendor_id, lecture_id, person_id, status, marked_at) VALUES (?, ?, ?, ?, ?)",
                    (vendor_id, l_id, pid, status, now)
                )
            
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
                    device_id = 'Faculty_App' if g.user_role == 'faculty' else 'Bulk_Image_API'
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
                            source=(AttendanceEventSource.FACULTY_APP.value if g.user_role == 'faculty' else AttendanceEventSource.BULK_IMAGE_API.value),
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
        for entry in entries:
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

    return jsonify({
        "status": "marked", 
        "count": marked, 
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

@bulk_attendance_bp.route("/bulk-attendance/faculty/classes", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def faculty_assigned_classes():
    """Return classes (+ subjects) assigned to the logged-in faculty.

    For vendor_admin / super_admin returns all classes.
    For faculty returns only classes where their username appears in mapped_subjects.
    Response: {classes: [{id, class_year, division, branch, label, subjects: [str]}]}
    """
    if g.user_role not in ("faculty", "vendor_admin", "admin", "owner", "super_admin"):
        return jsonify({"error": "Forbidden"}), 403

    vendor_id = g.vendor_id
    username  = g.username

    conn = get_db_connection()
    c    = conn.cursor()
    c.execute(
        "SELECT id, class_year, division, branch, label, mapped_subjects "
        "FROM classes WHERE vendor_id = ? ORDER BY class_year, division",
        (vendor_id,)
    )
    rows = c.fetchall() or []

    # Fetch all known identifiers for this faculty (name, email, username)
    faculty_ids = _get_faculty_identifiers(c, username, vendor_id)
    conn.close()
    
    result = []
    for r in rows:
        try:
            ms = json.loads(r[5]) if r[5] else []
        except Exception:
            ms = []

        if g.user_role == "faculty":
            if not any(_faculty_matches(m.get("faculty", ""), faculty_ids) for m in ms):
                continue
            subjects = [m["subject"] for m in ms if m.get("subject") and _faculty_matches(m.get("faculty", ""), faculty_ids)]
        else:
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


@bulk_attendance_bp.route("/bulk-attendance/faculty/sync", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth()
def faculty_sync_attendance():
    """Accept queued attendance records from AttendX faculty mobile app."""
    if g.user_role not in ("faculty", "vendor_admin", "super_admin"):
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
                f"SELECT id, subject, class_year, division, branch FROM lectures WHERE id = {ph} AND vendor_id = {ph}",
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
            else:
                l_subj = lecture[1] if len(lecture) > 1 else ''
                l_year = lecture[2] if len(lecture) > 2 else ''
                l_div  = lecture[3] if len(lecture) > 3 else ''
                l_branch = lecture[4] if len(lecture) > 4 else ''

            if g.user_role == "faculty" and not _faculty_can_use_scope(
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

    if g.user_role not in ("faculty", "vendor_admin", "super_admin"):
        return jsonify({"error": "Faculty access required"}), 403

    vendor_id = g.vendor_id
    data      = request.get_json(silent=True) or {}
    img_b64   = data.get("image")

    if not img_b64:
        if "image" in request.files:
            img_b64 = "data:image/jpeg;base64," + _b64.b64encode(
                request.files["image"].read()
            ).decode()
        else:
            return jsonify({"error": "image required"}), 400

    try:
        _, encoded = img_b64.split(",", 1) if "," in img_b64 else ("", img_b64)
        raw = _b64.b64decode(encoded)
    except Exception:
        return jsonify({"error": "invalid image encoding"}), 400

    params = {
        "fast": True, "crop_mode": "Portrait", "det_max_side": 1280,
        "person_type": "student",
    }
    lecture_id = data.get("lecture_id")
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
            if g.user_role == "faculty" and not _faculty_can_use_scope(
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
    if g.user_role not in ("faculty", "vendor_admin", "super_admin"):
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
    if g.user_role not in ("faculty", "vendor_admin", "super_admin"):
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

    c.execute(
        f"""SELECT f.id, f.name, f.custom_data, f.display_id,
                   (SELECT su.role FROM system_users su
                    WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                    ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                    LIMIT 1) AS system_role
            FROM faces f WHERE f.vendor_id = {ph} ORDER BY f.display_id ASC""",
        (vendor_id,),
    )
    vertical = vendor_vertical(c, vendor_id)
    rows = []
    for face_row in c.fetchall() or []:
        if person_type_for(face_row[2], face_row[4], vertical) != "student":
            continue
        if not class_scope_matches(
            face_row[2], class_id=class_id, class_year=class_year,
            division=division, branch=branch,
        ):
            continue
        rows.append((face_row[0], face_row[1], face_row[3]))

    conn.close()

    students = [{"id": str(r[0]), "name": (f"#{r[2]} {r[1]}" if r[2] else r[1]) or ""} for r in rows]
    return jsonify({"students": students})


@bulk_attendance_bp.route("/bulk-attendance/faculty/save-embedding", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
def faculty_save_embedding():
    """Store a corrected face embedding (faculty relabels a student).

    POST {person_id, emb_vec: base64(float32 bytes)}
    """
    import base64 as _b64, numpy as _np

    if g.user_role not in ("faculty", "vendor_admin", "super_admin"):
        return jsonify({"error": "Forbidden"}), 403

    vendor_id    = g.vendor_id
    data         = request.get_json(silent=True) or {}
    person_id    = data.get("person_id")
    emb_vec_b64  = data.get("emb_vec")

    if not person_id or not emb_vec_b64:
        return jsonify({"error": "person_id and emb_vec required"}), 400

    try:
        vec_bytes = _b64.b64decode(emb_vec_b64)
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

        if is_pg:
            c.execute(
                """INSERT INTO person_embeddings
                   (vendor_id, person_id, class_year, division, branch, vec, dim,
                    model_version, source, status, confirmed_by, confirmed_at, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    vendor_id, person_id, class_year, division, branch, vec_blob, dim,
                    _EMB_VER, 'faculty_correction', 'trusted',
                    str(getattr(g, 'username', '') or ''), now, now,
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
                    _EMB_VER, 'faculty_correction', 'trusted',
                    str(getattr(g, 'username', '') or ''), now, now,
                ),
            )

        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"error": str(exc)}), 500
    finally:
        try:
            conn.close()
        except Exception:
            pass

    invalidate_vendor_emb_cache(vendor_id)
    return jsonify({"success": True})
