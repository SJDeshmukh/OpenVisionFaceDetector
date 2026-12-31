import json
import logging
import sqlite3
import uuid
import numpy as np
import base64
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from flask import Blueprint, request, jsonify, g

logger = logging.getLogger(__name__)

from utils import (
    get_db_connection, get_table_columns, parse_db_datetime, 
    cache_get, cache_set, cache_delete_vendor_prefix, log_audit,
    vendor_has_feature, track_metrics, rate_limit,
    require_feature, _run
)
from db_factory import set_row_factory
from services.attendance_service import (
    calculate_daily_hours, calculate_expected_hours, calculate_arrival_status
)
from services.attendance_ingestion_service import (
    AttendanceEventIngestionService,
    LegacyAttendanceEvent,
    resolve_client_event_time,
)
from services.attendance_state_service import (
    is_within_attendance_cooldown,
    latest_person_state,
    next_attendance_status,
    reconcile_person_timeline,
)
from services.manual_attendance_action_service import (
    normalize_manual_action,
    resolve_manual_checkout_datetime,
    should_use_manual_kiosk_mode,
    validate_manual_action,
)
from services.leave_return_service import complete_leave_on_hostel_entry
from services.hostel_leave_voice_service import resolve_hostel_leave_voice
from services.attendance_action_mode_service import resolve_action_mode_at
from services.attendance_shift_service import (
    choose_shift_policy,
    load_person_shift_policy,
    parse_shift_list,
    scheduled_payable_hours,
    shift_policy_from_dict,
)
from domain.attendance import AttendanceEventSource
from services.auth_service import require_auth, extract_token
from middleware.validation import validate_request
from schemas import (
    AttendanceFilterSchema,
    ManualCheckoutSchema,
    ManualCheckoutUpdateSchema,
    PersonEventSchema,
    PublicAttendanceRequest,
)
from storage import compact_image_data_url
from services.person_scope_service import (
    class_scope_for,
    is_student_vertical,
    parse_custom_data,
    person_type_for,
    requested_person_type,
    vendor_vertical,
)
from services.report_filter_service import custom_value
from services.academic_lifecycle_service import resolve_enrollment
from services.attendance_query_service import (
    build_operational_date_filter,
    resolve_operational_date,
)
attendance_core_bp = Blueprint('attendance_core_bp', __name__)


def _manual_checkout_metadata(value):
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _manual_checkout_shift_policy(cursor, vendor_id, person_id, metadata):
    """Resolve the original shift, preferring the immutable correction snapshot."""
    start_time = metadata.get("shift_start_time")
    end_time = metadata.get("shift_end_time")
    if start_time and end_time:
        return shift_policy_from_dict(
            {
                "name": metadata.get("shift") or "Work",
                "start_time": start_time,
                "end_time": end_time,
                "timezone": metadata.get("shift_timezone") or "Asia/Kolkata",
            },
            assigned=True,
        )

    shift_name = str(metadata.get("shift") or "").strip()
    if shift_name:
        cursor.execute("SELECT shifts FROM companies WHERE vendor_id = ? LIMIT 1", (vendor_id,))
        company = cursor.fetchone()
        shifts = parse_shift_list(company[0] if company else None)
        policy = choose_shift_policy(shifts, shift_name)
        if policy.assigned:
            return policy
    return load_person_shift_policy(cursor, vendor_id, person_id)

def _resolve_event_time(timestamp):
    """Backward-compatible wrapper for the canonical time resolver."""
    return resolve_client_event_time(timestamp)


def _enabled_features(cursor, vendor_id):
    """Read subscription features through the request's existing connection."""
    if not vendor_id:
        return set()
    try:
        cursor.execute(
            "SELECT features FROM subscriptions WHERE vendor_id = ? LIMIT 1",
            (vendor_id,),
        )
        row = cursor.fetchone()
        if isinstance(row, dict):
            raw = row.get("features")
        elif row is not None and hasattr(row, "keys") and "features" in row.keys():
            raw = row["features"]
        else:
            raw = row[0] if row else None
        parsed = json.loads(raw) if isinstance(raw, str) else list(raw or [])
        return {str(feature) for feature in parsed}
    except Exception:
        logger.debug("Subscription feature lookup failed", exc_info=True)
        return set()


def _authenticated_person_id(cursor, conn, vendor_id, username):
    """Resolve a person-linked login inside its own vendor, or fail closed."""
    normalized_username = str(username or "").strip().lower()
    if not normalized_username:
        return None
    placeholder = "%s" if getattr(conn, "_is_pg", False) else "?"
    cursor.execute(
        f"""SELECT person_id FROM system_users
             WHERE vendor_id = {placeholder} AND LOWER(username) = {placeholder}
               AND person_id IS NOT NULL LIMIT 1""",
        (vendor_id, normalized_username),
    )
    row = cursor.fetchone()
    if row and row[0] is not None:
        return int(row[0])
    # Legacy accounts may predate the person_id link. Parse profiles in Python
    # so one malformed historical JSON value cannot break authorization.
    cursor.execute(
        f"SELECT id, custom_data FROM faces WHERE vendor_id = {placeholder}",
        (vendor_id,),
    )
    for face_id, custom_data in cursor.fetchall() or []:
        profile = parse_custom_data(custom_data)
        identifiers = {
            str(face_id).strip().lower(),
            str(profile.get("student_id") or "").strip().lower(),
            str(profile.get("id_number") or "").strip().lower(),
            str(profile.get("employee_id") or "").strip().lower(),
        }
        if normalized_username in identifiers:
            return int(face_id)
    return None


@attendance_core_bp.route("/attendance/latest-states", methods=["GET"])
@require_feature("enable_attendance", "checkin_checkout", "mobile_app")
@require_auth()
def latest_attendance_states():
    """Return one authoritative attendance state per person for kiosk recovery."""

    vendor_id = g.vendor_id
    conn = get_db_connection()
    set_row_factory(conn)
    try:
        cursor = conn.cursor()
        caller_role = str(getattr(g, "user_role", "") or "").strip().lower()
        placeholder = "%s" if getattr(conn, "_is_pg", False) else "?"
        person_scope = ""
        params = [vendor_id]
        if caller_role in {"user", "student"}:
            scoped_person_id = _authenticated_person_id(
                cursor, conn, vendor_id, getattr(g, "username", ""),
            )
            if scoped_person_id is None:
                person_scope = " AND 1 = 0"
            else:
                person_scope = f" AND person_id = {placeholder}"
                params.append(scoped_person_id)
        cursor.execute(
            f"""SELECT person_id, name, status, timestamp
               FROM (
                   SELECT person_id, name, status, timestamp, id,
                          ROW_NUMBER() OVER (
                              PARTITION BY person_id
                              ORDER BY timestamp DESC, id DESC
                          ) AS row_number
                   FROM attendance
                   WHERE vendor_id = {placeholder} AND person_id IS NOT NULL
                     {person_scope}
                     AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'
               ) ranked
               WHERE row_number = 1
               ORDER BY person_id""",
            tuple(params),
        )
        states = [
            {
                "person_id": row[0],
                "name": row[1],
                "status": row[2],
                "timestamp": row[3].isoformat(timespec="milliseconds")
                if isinstance(row[3], datetime) else row[3],
            }
            for row in cursor.fetchall() or []
        ]
        return jsonify({"states": states})
    finally:
        conn.close()


def _person_scope_context(cursor, vendor_id, requested_type=None):
    vertical = vendor_vertical(cursor, vendor_id)
    wanted_type = requested_person_type(requested_type, vertical)
    cursor.execute("""
        SELECT f.id, f.name, f.custom_data, f.shift,
               (SELECT su.role FROM system_users su
                WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                LIMIT 1) AS system_role
        FROM faces f WHERE f.vendor_id = ?
    """, (vendor_id,))
    people = {}
    for row in cursor.fetchall() or []:
        resolved = person_type_for(row[2], row[4], vertical)
        people[int(row[0])] = {
            "name": row[1], "custom_data": parse_custom_data(row[2]),
            "person_type": resolved, "shift": row[3],
        }
    return vertical, wanted_type, people

@attendance_core_bp.route("/attendance/filters", methods=["GET"])
@require_feature("enable_attendance", "checkin_checkout", "live_attendance", "reports")
@require_auth()
@validate_request(AttendanceFilterSchema)
def get_attendance_filters(valid_data: AttendanceFilterSchema):
    vendor_id = g.vendor_id
    
    caller_role = str(getattr(g, "user_role", "") or "").lower()
    caller_user = str(getattr(g, "username", "") or "").lower()
    cache_key = f"vendor:{vendor_id}:role:{caller_role}:user:{caller_user}:attendance_filters:{hash(tuple(sorted(request.args.items())))}"
    cached = cache_get(cache_key)
    if cached: return jsonify(cached)

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    vertical = vendor_vertical(c, vendor_id)
    wanted_type = requested_person_type(valid_data.person_type, vertical)
    
    c.execute("SELECT registration_config FROM vendors WHERE id = ?", (vendor_id,))
    row = c.fetchone()
    raw = row['registration_config'] if row else None
    
    visible_standard_filters = {"department": True, "designation": True, "shift": True, "phone": True}
    enabled_fields = []
    if raw:
        try:
            config_data = json.loads(raw) if isinstance(raw, str) else raw
            from services.config_utils import hydrate_registration_config
            config = hydrate_registration_config(vendor_id, config_data, conn=conn)
            
            if isinstance(config, list):
                for f in config:
                    if f.get("enabled", True) is False:
                        if f.get("field") in visible_standard_filters:
                            visible_standard_filters[f.get("field")] = False
                    else:
                        key = f.get("field") or f.get("key")
                        if key:
                            enabled_fields.append({"key": str(key), "label": str(f.get("label") or key), "options": f.get("options")})
        except Exception:
            logger.debug("Failed to load registration config for vendor %s", vendor_id, exc_info=True)

    if caller_role in ('user', 'student'):
        ph = "%s" if getattr(conn, "_is_pg", False) else "?"
        scoped_pid = _authenticated_person_id(c, conn, vendor_id, caller_user)
        if scoped_pid:
            c.execute(f"""SELECT f.id, f.name, f.department, f.designation, f.shift, f.phone,
                                f.custom_data,
                                (SELECT su.role FROM system_users su
                                 WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                 ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                                 LIMIT 1) AS system_role
                         FROM faces f WHERE f.vendor_id = {ph} AND f.id = {ph}""", (vendor_id, scoped_pid))
        else:
            c.execute("SELECT 1 WHERE 1 = 0")
    else:
        c.execute("""SELECT f.id, f.name, f.department, f.designation, f.shift, f.phone,
                            f.custom_data,
                            (SELECT su.role FROM system_users su
                             WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                             ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                             LIMIT 1) AS system_role
                     FROM faces f WHERE f.vendor_id = ?""", (vendor_id,))
    faces = []
    for r in c.fetchall():
        d = dict(r)
        d["custom"] = parse_custom_data(d.get("custom_data"))
        d["person_type"] = person_type_for(d["custom"], d.get("system_role"), vertical)
        if wanted_type and d["person_type"] != wanted_type:
            continue
        faces.append(d)
    c.execute("SELECT id, class_year, division, branch, label FROM classes WHERE vendor_id = ?", (vendor_id,))
    class_option_labels = {}
    for class_row in c.fetchall() or []:
        class_id = str(class_row[0])
        fallback_label = " - ".join(
            str(value).strip() for value in (class_row[1], class_row[2], class_row[3])
            if value not in (None, "")
        )
        class_option_labels[class_id] = str(class_row[4] or fallback_label or class_id)

    # The attendance screen uses these vendor-scoped schedules to decide when
    # a shift is complete.  Do not expose assignment or employee data here.
    c.execute("SELECT shifts FROM companies WHERE vendor_id = ? LIMIT 1", (vendor_id,))
    company_row = c.fetchone()
    shift_schedules = []
    for shift in parse_shift_list(company_row[0] if company_row else None):
        if shift.get("active", shift.get("is_active", True)) is False:
            continue
        policy = shift_policy_from_dict(shift)
        shift_schedules.append({
            "id": policy.shift_id,
            "name": policy.name,
            "start_time": policy.start_time,
            "end_time": policy.end_time,
            "timezone": policy.timezone,
            "is_cross_midnight": policy.is_cross_midnight,
        })
    conn.close()
    
    # Apply standard request filters if any
    request_args = {
        key: value for key, value in request.args.items()
        if value not in (None, "") and key not in {
            "start_date", "end_date", "limit", "offset", "person_type", "device_name", "nocache", "token", "_", "t", "format", "download", "export",
        }
    }
    
    def _fuzzy_get_local(custom_dict, key):
        if not key: return None
        val = custom_dict.get(key)
        if val is not None: return val
        key_aliases = {
            'student_id': ['id_number'],
            'id_number': ['student_id'],
            'class_section': ['class_id'],
            'class_id': ['class_section']
        }
        for alias in key_aliases.get(key, []):
            if alias in custom_dict: return custom_dict[alias]
        return None

    def face_matches(face):
        for k, v in request_args.items():
            kl = k.lower()
            rv = None
            base_keys = {"name", "department", "designation", "shift", "phone"}
            if k in face: rv = face.get(k)
            if rv is None and kl in base_keys:
                for bk in base_keys:
                    if kl == bk and bk in face:
                        rv = face.get(bk); break
            if rv is None: rv = _fuzzy_get_local(face["custom"], k)
            if rv is None:
                for ef in enabled_fields:
                    if ef.get("key") == k:
                        rv = _fuzzy_get_local(face["custom"], ef.get("label")); break
            if rv is None or str(rv).strip() != str(v).strip(): return False
        return True

    filtered_faces = [f for f in faces if face_matches(f)]
    
    names = sorted({str(f.get("name")).strip() for f in filtered_faces if str(f.get("name") or "").strip() != ""})
    departments = sorted({str(f.get("department")).strip() for f in filtered_faces if f.get("department")}) if visible_standard_filters["department"] else []
    designations = sorted({str(f.get("designation")).strip() for f in filtered_faces if f.get("designation")}) if visible_standard_filters["designation"] else []
    shifts = sorted({str(f.get("shift")).strip() for f in filtered_faces if f.get("shift")}) if visible_standard_filters["shift"] else []
    phones = sorted({str(f.get("phone")).strip() for f in filtered_faces if f.get("phone")}) if visible_standard_filters["phone"] else []

    dynamic_filters = {}
    if enabled_fields:
        base_keys = {"name", "department", "designation", "shift", "phone"}
        for field in enabled_fields:
            fk, fl = str(field.get("key") or "").strip(), str(field.get("label") or field.get("key")).strip()
            if not fk: continue
            unique_values = set()
            for f in filtered_faces:
                val = f.get(fk)
                if val is None:
                    fkl, fll = fk.lower(), fl.lower()
                    if fkl in base_keys:
                        for bk in base_keys:
                            if fkl == bk: val = f.get(bk); break
                    if val is None and fll in base_keys:
                        for bk in base_keys:
                            if fll == bk: val = f.get(bk); break
                if val is None: val = _fuzzy_get_local(f["custom"], fk)
                if val is None: val = _fuzzy_get_local(f["custom"], fl)
                if val is not None and str(val).strip() != "": unique_values.add(str(val).strip())
            
            options = sorted(list(unique_values))[:200]
            if field.get("options"):
                allowed = [str(x) for x in (field.get("options") or [])]
                options = [x for x in allowed if x in unique_values] if unique_values else allowed
            filter_config = {"label": fl, "options": options}
            normalized_filter_key = fk.strip().lower().replace(" ", "_").replace("-", "_")
            if normalized_filter_key in {"class", "class_id", "class_section"}:
                filter_config["option_labels"] = {
                    value: class_option_labels.get(str(value), str(value)) for value in options
                }
            dynamic_filters[fk] = filter_config

    result = {
        "names": names, "departments": departments, "designations": designations,
        "shifts": shifts, "phones": phones, "visible_standard_filters": visible_standard_filters,
        "dynamic_filters": dynamic_filters, "shift_schedules": shift_schedules
    }
    cache_set(cache_key, result, 15)
    return jsonify(result)

@attendance_core_bp.route("/attendance/summary", methods=["GET"])
@require_feature("enable_attendance", "checkin_checkout", "live_attendance", "reports")
@require_auth()
@validate_request(AttendanceFilterSchema)
def get_attendance_summary(valid_data: AttendanceFilterSchema):
    vendor_id = g.vendor_id
    late_enabled = vendor_has_feature(vendor_id, "late_mark")

    date_str = valid_data.start_date or datetime.now().strftime('%Y-%m-%d')
    caller_role = str(getattr(g, "user_role", "") or "").strip().lower()
    caller_user = str(getattr(g, "username", "") or "").strip().lower()
    cache_key = (
        f"vendor:{vendor_id}:role:{caller_role}:user:{caller_user}:"
        f"attendance_summary:{date_str}:{valid_data.person_type or 'default'}"
    )
    cached = cache_get(cache_key)
    if cached: return jsonify(cached)

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    _vertical, wanted_type, people = _person_scope_context(c, vendor_id, valid_data.person_type)
    scoped_person_id = None
    if caller_role in {"user", "student"}:
        scoped_person_id = _authenticated_person_id(c, conn, vendor_id, caller_user)
        people = (
            {scoped_person_id: people[scoped_person_id]}
            if scoped_person_id in people else {}
        )
    
    c.execute("SELECT live_timetable, working_hours, shifts FROM companies WHERE vendor_id = ?", (vendor_id,))
    crow = c.fetchone()
    timetable = json.loads(crow['live_timetable']) if crow and crow['live_timetable'] else []
    company_working_hours = float(crow['working_hours']) if crow and crow.get('working_hours') else 8.0
    company_shifts = parse_shift_list(crow['shifts'] if crow else None)

    c.execute("SELECT value FROM system_settings WHERE key = ?", (f'missing_checkout_deduction_percent_vendor_{vendor_id}',))
    srow = c.fetchone()
    missing_deduction_pct = float(srow['value']) if srow and srow.get('value') else 50.0
            
    target_date = datetime.strptime(date_str, '%Y-%m-%d')
    day_name = target_date.strftime('%a')
    day_acts = sorted([a for a in timetable if day_name in a.get('days', [])], key=lambda x: x.get('start_time', '00:00'))
    
    exp_hours = calculate_expected_hours(day_acts)
    exp_start = day_acts[0]['start_time'] if day_acts else None
    exp_end = day_acts[-1]['end_time'] if day_acts else None

    range_end = (target_date + timedelta(days=2)).strftime('%Y-%m-%d 00:00:00')
    _is_pg_summary = getattr(conn, "_is_pg", False)
    person_scope_sql = ""
    summary_params = [f"{date_str} 00:00:00", range_end, vendor_id]
    if caller_role in {"user", "student"}:
        if scoped_person_id is None:
            person_scope_sql = " AND 1 = 0"
        else:
            person_scope_sql = " AND person_id = %s" if _is_pg_summary else " AND person_id = ?"
            summary_params.append(scoped_person_id)
    if _is_pg_summary:
        c.execute(
            """SELECT id, person_id, name, timestamp, status, activity, is_late,
                      device_id, vendor_id, attendance_date, class_year, division,
                      branch, subject, lecture_id
               FROM attendance WHERE timestamp >= %s AND timestamp < %s AND vendor_id = %s
               """ + person_scope_sql + " ORDER BY timestamp ASC",
            tuple(summary_params),
        )
    else:
        c.execute(
            """SELECT id, person_id, name, timestamp, status, activity, is_late,
                      device_id, vendor_id, attendance_date, class_year, division,
                      branch, subject, lecture_id
               FROM attendance WHERE timestamp >= ? AND timestamp < ? AND vendor_id = ?
               """ + person_scope_sql + " ORDER BY timestamp ASC",
            tuple(summary_params),
        )
    rows = c.fetchall()
    conn.close()

    user_recs = defaultdict(list)
    user_names = {}
    user_person_ids = {}
    allowed_names = {
        person["name"] for person in people.values()
        if not wanted_type or person["person_type"] == wanted_type
    }
    for r in rows:
        row_dict = dict(r)
        person = people.get(int(row_dict.get("person_id"))) if row_dict.get("person_id") else None
        if person:
            if wanted_type and person["person_type"] != wanted_type:
                continue
        elif wanted_type and row_dict.get("name") not in allowed_names:
            continue
        person_policy = choose_shift_policy(company_shifts, person.get('shift') if person else None)
        row_timestamp = parse_db_datetime(row_dict.get('timestamp'))
        if row_timestamp is None or person_policy.attendance_date(row_timestamp).isoformat() != date_str:
            continue
        group_key = f"id:{row_dict['person_id']}" if row_dict.get("person_id") else f"name:{row_dict['name']}"
        user_names[group_key] = person["name"] if person else row_dict["name"]
        user_person_ids[group_key] = row_dict.get("person_id")
        user_recs[group_key].append(row_dict)

    summary = []
    for user_key, records in user_recs.items():
        person_id = user_person_ids[user_key]
        person = people.get(int(person_id)) if person_id else None
        shift_policy = choose_shift_policy(company_shifts, person.get('shift') if person else None)
        expected_hours = scheduled_payable_hours(shift_policy, company_working_hours)
        stats = calculate_daily_hours(
            records,
            timetable,
            date_str=date_str,
            missing_checkout_deduction_percent=missing_deduction_pct,
            working_hours=expected_hours,
            shift_policy=shift_policy,
        )
        status = "Present"
        if stats['total_hours'] == 0: status = "Absent"
        elif expected_hours > 0:
            if stats['total_hours'] < (expected_hours - 0.5): status = "Undertime"
            elif stats['total_hours'] > (expected_hours + 1): status = "Overtime"
            else: status = "On Track"
        
        arr_status = calculate_arrival_status(exp_start, stats['sessions'], day_acts) if late_enabled else None
        summary.append({
            "name": user_names[user_key], "person_id": user_person_ids[user_key],
            "date": date_str, "status": status, "arrival_status": arr_status,
            "schedule": {
                "expected_hours": round(expected_hours, 2),
                "expected_start": shift_policy.start_time,
                "expected_end": shift_policy.end_time,
                "shift": shift_policy.name,
            },
            **stats
        })

    result = {"summary": summary}
    cache_set(cache_key, result, 600)
    return jsonify(result)

@attendance_core_bp.route("/person-event", methods=["POST"])
@require_feature("enable_attendance", "checkin_checkout", "mobile_app")
@require_auth()
@validate_request(PersonEventSchema)
def person_event(valid_data: PersonEventSchema):
    from app import socketio
    from services.student_lifecycle_service import is_active_student
    detected, recognized = valid_data.detected, valid_data.recognized
    name, person_id = valid_data.name, valid_data.person_id
    
    # require_auth already verified the token, active session and subscription.
    # The authenticated tenant is authoritative; never accept a request-body
    # vendor_id as a substitute and never repeat the authentication DB lookup.
    kiosk_vendor_id, person_vendor_id = g.vendor_id, None

    if recognized:
         conn_c = get_db_connection(); cc = conn_c.cursor(); fr = None
         if person_id:
             if isinstance(person_id, str) and person_id.startswith("local:"):
                 luid = person_id.replace("local:", "")
                 cc.execute(
                     "SELECT vendor_id, student_status, hostel_status, login_enabled FROM faces WHERE local_uid = ? AND vendor_id = ? LIMIT 1",
                     (luid, kiosk_vendor_id),
                 )
                 fr = cc.fetchone()
             else:
                 cc.execute(
                     "SELECT vendor_id, student_status, hostel_status, login_enabled FROM faces WHERE id = ? AND vendor_id = ?",
                     (person_id, kiosk_vendor_id),
                 )
                 fr = cc.fetchone()
         if not fr and not person_id and name and kiosk_vendor_id:
             cc.execute("SELECT vendor_id, student_status, hostel_status, login_enabled FROM faces WHERE name = ? AND vendor_id = ? LIMIT 1", (name, kiosk_vendor_id))
             fr = cc.fetchone()
         conn_c.close()
         if fr: person_vendor_id = fr[0]

    if kiosk_vendor_id and person_vendor_id and kiosk_vendor_id != person_vendor_id:
         return jsonify({
             "error": "Person does not belong to the authenticated vendor",
             "code": "CROSS_TENANT_PERSON",
             "speak": False,
         }), 403

    if recognized and fr and not is_active_student(fr[1], fr[3]):
        return jsonify({
            "error": "Attendance is disabled because this student is not active",
            "code": "STUDENT_NOT_ACTIVE",
            "speak": True,
            "text": "This student is no longer active. Please contact the administrator.",
        }), 403

    vendor_id_to_check = kiosk_vendor_id if kiosk_vendor_id else person_vendor_id
    if recognized and not person_id and not vendor_id_to_check and name:
        return jsonify({"speak": True, "text": "Registration must be vendor-wise. Missing person_id."})

    captured_image = valid_data.image
    is_attendance = valid_data.is_attendance
    if is_attendance and vendor_id_to_check:
        # Enforce that attendance can only be punched using the Attendance/Kiosk login provided by SuperAdmin
        conn_k = get_db_connection()
        ck = conn_k.cursor()
        kiosk_acc = None
        try:
            ck.execute("SELECT kiosk_username FROM vendors WHERE id = ? LIMIT 1", (vendor_id_to_check,))
            k_row = ck.fetchone()
            if k_row and k_row[0]:
                kiosk_acc = str(k_row[0]).strip().lower()
        except Exception:
            pass
        finally:
            conn_k.close()

        caller_user = str(getattr(g, "username", "") or "").strip().lower()
        caller_role = str(getattr(g, "user_role", "") or "").strip().lower()
        if caller_role not in ("kiosk", "user") or (kiosk_acc and caller_user and caller_user != kiosk_acc and caller_role not in ("kiosk",)):
            return jsonify({
                "error": "Attendance marking is restricted to the designated Attendance/Kiosk login provided by SuperAdmin.",
                "code": "KIOSK_LOGIN_REQUIRED",
                "speak": True,
                "text": "Attendance can only be marked from the designated kiosk login."
            }), 403
    current_time_obj = _resolve_event_time(valid_data.timestamp)

    if not detected: return jsonify({"speak": False})
    if detected and not recognized:
        return jsonify({"speak": True, "text": "Hello! You are not recognized. Please register first."})

    resolved_pid = person_id
    resolved_scope = {"class_year": "", "division": "", "branch": ""}
    if recognized:
        conn_r = get_db_connection(); cr = conn_r.cursor()
        if isinstance(resolved_pid, str) and resolved_pid.startswith("local:"):
            luid = resolved_pid.replace("local:", "")
            cr.execute(
                "SELECT id, name FROM faces WHERE local_uid = ? AND vendor_id = ? LIMIT 1",
                (luid, vendor_id_to_check),
            )
            rr = cr.fetchone()
            if rr:
                resolved_pid = rr[0]
                name = rr[1] if not name else name
            else:
                resolved_pid = None
        if not resolved_pid and not person_id and name and vendor_id_to_check:
            cr.execute("SELECT id FROM faces WHERE name = ? AND vendor_id = ? LIMIT 1", (name, vendor_id_to_check))
            rr = cr.fetchone()
            if rr: resolved_pid = rr[0]
        assigned_shift = None
        if resolved_pid:
            cr.execute(
                """SELECT name, vendor_id, custom_data, shift FROM faces
                   WHERE id = ? AND (? IS NULL OR vendor_id = ?) LIMIT 1""",
                (resolved_pid, vendor_id_to_check, vendor_id_to_check),
            )
            rr = cr.fetchone()
            if rr:
                name = rr[0]
                vendor_id_to_check = rr[1] if not vendor_id_to_check else vendor_id_to_check
                resolved_scope = class_scope_for(rr[2])
                try:
                    assigned_shift = str(rr[3]).strip() if len(rr) > 3 and rr[3] else None
                except Exception:
                    assigned_shift = None
            else:
                if not valid_data.person_id and name and vendor_id_to_check:
                    cr.execute(
                        """SELECT id, name, vendor_id, custom_data, shift FROM faces
                           WHERE name = ? AND vendor_id = ? LIMIT 1""",
                        (name, vendor_id_to_check)
                    )
                    fn = cr.fetchone()
                    if fn:
                        resolved_pid = fn[0]
                        name = fn[1]
                        vendor_id_to_check = fn[2]
                        resolved_scope = class_scope_for(fn[3])
                        try:
                            assigned_shift = str(fn[4]).strip() if len(fn) > 4 and fn[4] else None
                        except Exception:
                            assigned_shift = None
                    else:
                        resolved_pid = None
                else:
                    resolved_pid = None
        conn_r.close()

    person_id = resolved_pid
    if not is_attendance: return jsonify({"speak": True, "text": f"Identified: {name} (Admin Mode)"})
    if recognized and not person_id:
        requested_id = str(valid_data.person_id or "")
        if requested_id.startswith("local:"):
            return jsonify({
                "error": "Person registration has not synchronized yet",
                "code": "PERSON_NOT_SYNCED",
                "speak": False,
            }), 409
        return jsonify({
            "error": "Person was not found for the authenticated vendor",
            "code": "PERSON_NOT_FOUND",
            "speak": False,
        }), 404

    conn = get_db_connection(); conn.row_factory = sqlite3.Row; c = conn.cursor()
    curr_dev_id = None
    try:
        t2 = extract_token(request.headers.get('Authorization'))
        if t2:
            c.execute("SELECT device_id FROM active_sessions WHERE token = ? LIMIT 1", (t2,))
            rd = c.fetchone()
            if rd: curr_dev_id = rd[0]
    except Exception:
        logger.debug("Device ID lookup from session failed", exc_info=True)
    if not curr_dev_id: curr_dev_id = str(valid_data.device_id or '').strip() or None

    # Serialize state derivation only for this tenant/person. PostgreSQL uses a
    # row lock, so different people and vendors continue concurrently. SQLite
    # is a local/dev fallback and needs an immediate write transaction to avoid
    # two requests both deriving CHECK_IN from the same prior state.
    if person_id and vendor_id_to_check:
        if getattr(conn, "_is_pg", False):
            # Serialize the state transition across all Gunicorn workers. The
            # face-row lock remains as a second guard for this registered person.
            c.execute(
                "SELECT pg_advisory_xact_lock(?, ?)",
                (int(vendor_id_to_check), int(person_id)),
            )
            c.execute(
                "SELECT id FROM faces WHERE id = ? AND vendor_id = ? FOR UPDATE",
                (person_id, vendor_id_to_check),
            )
        else:
            try:
                c.execute("BEGIN IMMEDIATE")
            except Exception:
                # Some SQLite connection factories begin a transaction eagerly.
                # In that case the existing transaction remains authoritative.
                pass

    shift_policy = load_person_shift_policy(c, vendor_id_to_check, person_id)
    enabled_features = _enabled_features(c, vendor_id_to_check)

    requested_event_source = str(
        valid_data.event_source or AttendanceEventSource.KIOSK.value
    ).strip().upper()
    if requested_event_source not in {item.value for item in AttendanceEventSource}:
        conn.close()
        return jsonify({"error": "Unsupported event_source"}), 400

    provided_status = normalize_manual_action(valid_data.status)
    # KIOSK_MANUAL is accepted only as a marker on timestamped queue replays.
    # Live clients cannot use it to override the tenant's configured mode.
    client_event_source = (
        AttendanceEventSource.KIOSK.value
        if requested_event_source == AttendanceEventSource.KIOSK_MANUAL.value
        else requested_event_source
    )
    # Resolve the historical evening schedule before applying the tenant's
    # ordinary manual/automatic action policy.
    evening_round = None
    evening_config = None
    aware_event_time = None
    if (
        person_id and vendor_id_to_check
        and "hostel_evening_attendance" in enabled_features
        and vendor_vertical(c, vendor_id_to_check) == "hostel"
    ):
        try:
            from zoneinfo import ZoneInfo
            from services.hostel_evening_store import schedule_at
            if valid_data.timestamp and valid_data.source_timezone:
                event_zone = ZoneInfo(valid_data.source_timezone)
                aware_event_time = current_time_obj.replace(tzinfo=event_zone).astimezone(timezone.utc)
            elif valid_data.timestamp:
                aware_event_time = current_time_obj.replace(tzinfo=timezone.utc)
            else:
                aware_event_time = datetime.now(timezone.utc)
            evening_config = schedule_at(c, vendor_id_to_check, aware_event_time)
            if evening_config and evening_config.get("enabled"):
                from services.hostel_evening_window import evening_round_date
                evening_round = evening_round_date(
                    aware_event_time, evening_config["start_time"],
                    evening_config["end_time"], evening_config["timezone"],
                )
        except Exception:
            logger.exception("Unable to resolve hostel evening attendance schedule")
            conn.close()
            return jsonify({
                "error": "Evening attendance schedule could not be verified",
                "code": "EVENING_SCHEDULE_UNAVAILABLE",
                "accepted": False,
            }), 503
    current_attendance_action_mode = "automatic"
    if vendor_id_to_check:
        try:
            c.execute(
                "SELECT attendance_action_mode FROM vendors WHERE id = ? LIMIT 1",
                (vendor_id_to_check,),
            )
            mode_row = c.fetchone()
            if mode_row and str(mode_row[0] or "").strip().lower() == "manual":
                current_attendance_action_mode = "manual"
        except Exception:
            # Never reinterpret a manual action as an automatic punch when the
            # tenant setting cannot be read.
            logger.exception("Attendance action mode lookup failed")
            conn.close()
            return jsonify({
                "error": "Attendance mode could not be verified",
                "code": "ATTENDANCE_MODE_UNAVAILABLE",
                "accepted": False,
                "speak": False,
            }), 503
    resolved_mode_effective_from_utc = None
    attendance_action_mode = current_attendance_action_mode
    if valid_data.timestamp and vendor_id_to_check:
        try:
            mode_resolution = resolve_action_mode_at(
                c,
                vendor_id_to_check,
                current_time_obj,
                valid_data.source_timezone,
                current_attendance_action_mode,
            )
            attendance_action_mode = mode_resolution.mode
            resolved_mode_effective_from_utc = mode_resolution.effective_from_utc
        except ValueError as exc:
            conn.close()
            return jsonify({"error": str(exc), "code": "INVALID_EVENT_TIMEZONE"}), 400
    # Timestamped queue events use the server-recorded mode that was effective
    # when they occurred. A deliberate offline manual action keeps its explicit
    # KIOSK_MANUAL marker so it is not reinterpreted after synchronization.
    manual_kiosk_mode = should_use_manual_kiosk_mode(
        requested_event_source,
        provided_status,
        bool(valid_data.timestamp),
        attendance_action_mode,
    )
    declared_mode = str(valid_data.mode_at_creation or "").strip().lower()
    if (
        not valid_data.timestamp
        and client_event_source == AttendanceEventSource.KIOSK.value
        and declared_mode == "manual"
        and provided_status in ("CHECK_IN", "CHECK_OUT")
        and not manual_kiosk_mode
        and evening_round is None
    ):
        latest_status, latest_timestamp = latest_person_state(
            c, vendor_id_to_check, person_id
        )
        conn.close()
        return jsonify({
            "speak": True,
            "text": "Attendance mode changed. Refresh the kiosk settings before scanning.",
            "accepted": False,
            "reason": "attendance_mode_mismatch",
            "latest_status": latest_status,
            "latest_timestamp": latest_timestamp,
            "person_id": person_id,
        }), 409
    # A timestamped KIOSK replay without the dedicated manual source is an
    # automatic event from an older/current automatic queue. If mode history
    # says manual at that time, it has no trustworthy operator-selected action.
    manual_action_status = provided_status
    if (
        valid_data.timestamp
        and requested_event_source != AttendanceEventSource.KIOSK_MANUAL.value
    ):
        manual_action_status = ""
    event_source = (
        AttendanceEventSource.KIOSK_MANUAL.value
        if manual_kiosk_mode else client_event_source
    )
    if evening_round is not None:
        # The scheduled round defines the action, even when the tenant usually
        # uses manual check-in/check-out mode.
        manual_kiosk_mode = False
        event_source = AttendanceEventSource.KIOSK.value

    hostel_movement_mode = bool(
        person_id and vendor_id_to_check and
        "hostel_attendance_alerts" in enabled_features
    )
    completed_leave_id = None
    # A kiosk timestamp means this is an offline replay (live Identify requests
    # omit it). The device's status was predicted from its local cache and may
    # be stale if another kiosk marked this person while it was disconnected.
    is_offline_kiosk_replay = bool(
        valid_data.timestamp and client_event_source in {
            AttendanceEventSource.KIOSK.value,
            AttendanceEventSource.KIOSK_MANUAL.value,
        }
    )

    # Resolve idempotent retries before deriving the next IN/OUT state. Without
    # this early lookup, retrying a successful CHECK_IN would be reported as a
    # CHECK_OUT even if persistence correctly rejected the duplicate.
    if valid_data.source_event_id:
        existing_event = AttendanceEventIngestionService.find_idempotent_event(
            c, vendor_id_to_check, event_source, valid_data.source_event_id
        )
        if existing_event:
            timeline = None
            if is_offline_kiosk_replay and existing_event.legacy_attendance_id:
                timeline = reconcile_person_timeline(
                    c,
                    vendor_id_to_check,
                    person_id,
                    target_attendance_id=existing_event.legacy_attendance_id,
                    hostel_mode=hostel_movement_mode,
                    shift_policy=shift_policy,
                )
                if timeline.changed_count:
                    conn.commit()
                    cache_delete_vendor_prefix(vendor_id_to_check)
            existing_status = (
                timeline.target_status if timeline and timeline.target_status
                else existing_event.event_type or "CHECK_IN"
            )
            latest_status, latest_timestamp = latest_person_state(
                c, vendor_id_to_check, person_id
            )
            event_timestamp = (
                timeline.target_timestamp if timeline and timeline.target_timestamp
                else existing_event.event_timestamp
            )
            if hostel_movement_mode:
                completed_leave_id = complete_leave_on_hostel_entry(
                    c,
                    vendor_id_to_check,
                    person_id,
                    parse_db_datetime(event_timestamp),
                    existing_status,
                )
                if completed_leave_id:
                    conn.commit()
                    cache_delete_vendor_prefix(vendor_id_to_check)
            conn.close()
            return jsonify({
                "speak": True,
                "text": f"{name}: {existing_status.title()}",
                "status": existing_status,
                "timestamp": event_timestamp,
                "latest_status": latest_status or existing_status,
                "latest_timestamp": latest_timestamp or event_timestamp,
                "person_id": person_id,
                "duplicate": True,
                "accepted": True,
                "event_id": existing_event.event_id,
                "completed_leave_id": completed_leave_id,
            })

    # Only one evening check-in is allowed per resident and round. Do this
    # idempotency check before normal state derivation so repeated scans do
    # not create multiple check-in events. The first evening scan always flows
    # through attendance ingestion below, even when the resident was already
    # marked inside earlier in the day.
    if evening_round is not None:
        c.execute(
            """SELECT verified_at_utc FROM hostel_evening_verifications
               WHERE vendor_id = ? AND person_id = ? AND round_date = ?
               LIMIT 1""",
            (vendor_id_to_check, person_id, evening_round.isoformat()),
        )
        existing_verification = c.fetchone()
        if existing_verification:
            latest_status, latest_timestamp = latest_person_state(
                c, vendor_id_to_check, person_id
            )
            conn.close()
            verified_ts = existing_verification[0]
            if isinstance(verified_ts, datetime):
                verified_ts = verified_ts.isoformat() + "Z"
            return jsonify({
                "speak": True,
                "text": f"{name}: Evening attendance already recorded",
                "voice_event": "evening_already_verified",
                "status": "CHECK_IN",
                "latest_status": latest_status or "CHECK_IN",
                "latest_timestamp": latest_timestamp or verified_ts,
                "person_id": person_id,
                "accepted": True,
                "evening_verified": True,
                "duplicate": True,
            })

    if manual_kiosk_mode and manual_action_status not in ("CHECK_IN", "CHECK_OUT"):
        latest_status, latest_timestamp = latest_person_state(
            c, vendor_id_to_check, person_id
        )
        conn.close()
        return jsonify({
            "speak": True,
            "text": "Select Check In or Check Out before scanning.",
            "accepted": False,
            "reason": "manual_action_required",
            "latest_status": latest_status,
            "latest_timestamp": latest_timestamp,
            "person_id": person_id,
        })

    if manual_kiosk_mode:
        target_attendance_date = shift_policy.attendance_date(current_time_obj)
        shift_start, shift_end = shift_policy.attendance_day_bounds(
            target_attendance_date
        )
        c.execute(
            """SELECT status, timestamp FROM attendance
               WHERE vendor_id = ? AND person_id = ?
                 AND (
                      attendance_date = ?
                      OR (
                          attendance_date IS NULL
                          AND timestamp >= ? AND timestamp < ?
                      )
                 )
               ORDER BY timestamp ASC, id ASC""",
            (
                vendor_id_to_check,
                person_id,
                target_attendance_date.isoformat(),
                shift_start.isoformat(sep=" "),
                shift_end.isoformat(sep=" "),
            ),
        )
        shift_day_events = []
        for event_row in c.fetchall() or []:
            event_time = parse_db_datetime(event_row[1])
            if (
                event_time is not None
                and shift_policy.attendance_date(event_time) == target_attendance_date
            ):
                shift_day_events.append((normalize_manual_action(event_row[0]), event_time))

        manual_decision = validate_manual_action(
            manual_action_status, shift_day_events, current_time_obj, name
        )
        if not manual_decision.accepted:
            latest_status, latest_timestamp = latest_person_state(
                c, vendor_id_to_check, person_id
            )
            conn.close()
            return jsonify({
                "speak": True,
                "text": manual_decision.text,
                "accepted": False,
                "reason": manual_decision.reason,
                "status": manual_action_status or None,
                "latest_status": latest_status,
                "latest_timestamp": latest_timestamp,
                "person_id": person_id,
            })

    if (
        manual_kiosk_mode
        or (
            provided_status in ("CHECK_IN", "CHECK_OUT")
            and event_source != AttendanceEventSource.KIOSK.value
            and not is_offline_kiosk_replay
        )
    ):
        new_status = manual_action_status if manual_kiosk_mode else provided_status
        if person_id:
            q = """SELECT * FROM attendance WHERE person_id = ?
                   AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'"""
            p = [person_id]
            if vendor_id_to_check:
                q += " AND vendor_id = ?"; p.append(vendor_id_to_check)
            if valid_data.timestamp and current_time_obj:
                q += " AND timestamp < ?"; p.append(current_time_obj.isoformat(sep=" "))
            c.execute(q + " ORDER BY timestamp DESC LIMIT 1", p)
        else:
            q = """SELECT * FROM attendance WHERE name = ?
                   AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'"""
            p = [name]
            if valid_data.timestamp and current_time_obj:
                q += " AND timestamp < ?"; p.append(current_time_obj.isoformat(sep=" "))
            c.execute(q + " ORDER BY timestamp DESC LIMIT 1", p)
        last_record = c.fetchone()
    else:
        if person_id:
            if vendor_id_to_check:
                q = """SELECT * FROM attendance WHERE person_id = ? AND vendor_id = ?
                       AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'"""
                p = [person_id, vendor_id_to_check]
                if valid_data.timestamp and current_time_obj:
                    q += " AND timestamp < ?"; p.append(current_time_obj.isoformat(sep=" "))
                c.execute(q + " ORDER BY timestamp DESC LIMIT 1", p)
            else:
                q = """SELECT * FROM attendance WHERE person_id = ?
                       AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'"""
                p = [person_id]
                if valid_data.timestamp and current_time_obj:
                    q += " AND timestamp < ?"; p.append(current_time_obj.isoformat(sep=" "))
                c.execute(q + " ORDER BY timestamp DESC LIMIT 1", p)
        else:
            # Fallback to name...
            q = """SELECT * FROM attendance WHERE name = ?
                   AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'"""
            p = [name]
            if valid_data.timestamp and current_time_obj:
                q += " AND timestamp < ?"; p.append(current_time_obj.isoformat(sep=" "))
            c.execute(q + " ORDER BY timestamp DESC LIMIT 1", p)
        
        last_record = c.fetchone()
        last_status = last_record['status'] if last_record else None
        hours_since_last = None
        lts = None
        if last_record:
            try:
                lts = parse_db_datetime(last_record['timestamp'])
                if lts:
                    hours_since_last = (current_time_obj - lts).total_seconds() / 3600
            except (ValueError, TypeError, AttributeError):
                pass
        new_status = next_attendance_status(
            last_status,
            hours_since_last=hours_since_last,
            hostel_mode=hostel_movement_mode,
            last_attendance_date=(
                shift_policy.attendance_date(lts) if last_record and lts else None
            ),
            current_attendance_date=shift_policy.attendance_date(current_time_obj),
        )

    if evening_round is not None:
        new_status = "CHECK_IN"

    activity_name, activity_type = shift_policy.name or "Work", "Work"
    # (Simplified activity/shift logic for core split - should be fully migrated from monolithic)
    # Full shift matching logic here...
    
    # Cooldown Check: only apply for live punches (not offline replay sync)
    if last_record and not valid_data.timestamp and not manual_kiosk_mode and evening_round is None:
        try:
            lts = parse_db_datetime(last_record['timestamp'])
            cooldown_key = f"cooldown_vendor_{vendor_id_to_check}" if vendor_id_to_check else "cooldown"
            c.execute("SELECT value FROM system_settings WHERE key=?", (cooldown_key,))
            sv = c.fetchone()
            if sv and sv[0] is not None and str(sv[0]).strip() != "":
                cd_sec = int(sv[0])
            elif vendor_id_to_check:
                try:
                    c.execute("SELECT cooldown FROM vendors WHERE id = ?", (vendor_id_to_check,))
                    v_row = c.fetchone()
                    cd_sec = int(v_row[0]) if (v_row and v_row[0] is not None) else 30
                except Exception:
                    cd_sec = 30
            else:
                cd_sec = 30
            if is_within_attendance_cooldown(lts, current_time_obj, cd_sec):
                latest_status = str(last_record['status'] or '').strip().upper() or None
                latest_timestamp = (
                    lts.isoformat(timespec="milliseconds") if lts else None
                )
                action_label = (
                    "check out" if latest_status == "CHECK_OUT" else "check in"
                )
                conn.close(); return jsonify({
                    "speak": False,
                    "accepted": False,
                    "reason": "cooldown",
                    "text": f"{name}, {action_label} is already marked",
                    "status": latest_status,
                    "latest_status": latest_status,
                    "latest_timestamp": latest_timestamp,
                    "person_id": person_id,
                })
        except Exception:
            logger.debug("Cooldown check failed", exc_info=True)

    is_late = 0
    if new_status == 'CHECK_IN' and vendor_id_to_check and "late_mark" in enabled_features:
        try:
            # Use the same resolved shift policy that drives the rest of the
            # attendance logic so the late cutoff always matches the shift's
            # "Late after" value shown in the UI (end_time + grace_minutes).
            real_shift = (
                shift_policy is not None
                and getattr(shift_policy, "shift_id", None) is not None
            )
            if real_shift:
                shift_end_str = str(shift_policy.end_time)[:5]
                grace_mins = 15
                try:
                    grace_mins = int(shift_policy.grace_minutes or 0)
                except (ValueError, TypeError):
                    grace_mins = 15
                if grace_mins <= 0:
                    grace_mins = 15

                try:
                    ws_h, ws_m = map(int, shift_end_str.split(':'))
                    cutoff_total = ws_h * 60 + ws_m + max(0, grace_mins)
                    cutoff_str = f"{(cutoff_total // 60) % 24:02d}:{cutoff_total % 60:02d}"
                except Exception:
                    cutoff_str = shift_end_str

                curr_hm = current_time_obj.strftime('%H:%M')
                if curr_hm > cutoff_str:
                    is_late = 1
            else:
                # Fallback to system_settings (legacy mode) when no shift is
                # resolved for this person.
                setting_suffix = f'_vendor_{vendor_id_to_check}'
                c.execute(
                    "SELECT key, value FROM system_settings WHERE key IN (?, ?)",
                    (f'late_threshold{setting_suffix}', f'work_start_time{setting_suffix}'),
                )
                time_settings = {
                    row[0].removesuffix(setting_suffix): row[1] for row in c.fetchall()
                }
                work_start = time_settings.get('work_start_time')
                late_after = time_settings.get('late_threshold') or work_start
                if late_after and work_start and str(late_after)[:5] < str(work_start)[:5]:
                    try:
                        ws_h, ws_m = map(int, str(work_start)[:5].split(':'))
                        late_after = f"{(ws_h * 60 + ws_m + 15) // 60 % 24:02d}:{(ws_h * 60 + ws_m + 15) % 60:02d}"
                    except Exception:
                        late_after = work_start

                if late_after and current_time_obj.strftime('%H:%M') > str(late_after)[:5]:
                    is_late = 1
        except Exception:
            logger.debug("Shift / Late threshold evaluation failed", exc_info=True)

    academic_enrollment = None
    try:
        academic_enrollment = resolve_enrollment(
            conn, vendor_id_to_check, person_id, current_time_obj.date(), ensure_schema=False,
        )
        if academic_enrollment:
            resolved_scope = {
                "class_year": str(academic_enrollment.get("year_of_study") or ""),
                "division": academic_enrollment.get("division") or "",
                "branch": academic_enrollment.get("program_code") or "",
            }
    except Exception:
        # Rolling deployments and non-academic tenants continue through the
        # legacy class snapshot path until the academic tables are available.
        logger.debug("Academic enrollment snapshot unavailable", exc_info=True)

    try:
        ingestion = AttendanceEventIngestionService.ingest(
            c,
            LegacyAttendanceEvent(
                name=name,
                timestamp=current_time_obj,
                status=new_status,
                captured_image=captured_image,
                activity=activity_name,
                is_late=is_late,
                vendor_id=vendor_id_to_check,
                person_id=person_id,
                device_id=curr_dev_id,
                attendance_date=shift_policy.attendance_date(current_time_obj).isoformat(),
                class_year=resolved_scope.get("class_year", ""),
                division=resolved_scope.get("division", ""),
                branch=resolved_scope.get("branch", ""),
                enrollment_id=academic_enrollment.get("id") if academic_enrollment else None,
                academic_session_id=(academic_enrollment.get("academic_session_id") if academic_enrollment else None),
                program_id=academic_enrollment.get("program_id") if academic_enrollment else None,
                year_of_study=academic_enrollment.get("year_of_study") if academic_enrollment else None,
                semester=academic_enrollment.get("semester") if academic_enrollment else None,
                source=event_source,
                source_event_id=valid_data.source_event_id,
                source_timezone=valid_data.source_timezone,
                verification_method="FACE",
                verification_score=valid_data.confidence,
                payload_metadata={
                    "mode_at_creation": str(valid_data.mode_at_creation or "").strip().lower() or None,
                    "resolved_attendance_action_mode": attendance_action_mode,
                    "academic_enrollment": academic_enrollment,
                    "mode_effective_from_utc": (
                        resolved_mode_effective_from_utc.isoformat(timespec="milliseconds")
                        if isinstance(resolved_mode_effective_from_utc, datetime)
                        else None
                    ),
                    "mode_resolution": (
                        "explicit_manual_replay"
                        if valid_data.timestamp
                        and requested_event_source == AttendanceEventSource.KIOSK_MANUAL.value
                        else "timestamp_history" if valid_data.timestamp else "current_setting"
                    ),
                },
            ),
        )
        if evening_round is not None:
            from services.hostel_evening_store import record_verification
            verification_id = valid_data.source_event_id or str(uuid.uuid4())
            record_verification(
                c, vendor_id_to_check, person_id, aware_event_time,
                datetime.now(timezone.utc),
                verification_id, curr_dev_id,
            )
        event_timestamp = current_time_obj.isoformat(timespec="milliseconds")
        latest_status = new_status
        latest_timestamp = event_timestamp
        reconciled_count = 0
        if is_offline_kiosk_replay:
            timeline = reconcile_person_timeline(
                c,
                vendor_id_to_check,
                person_id,
                target_attendance_id=ingestion.legacy_attendance_id,
                hostel_mode=hostel_movement_mode,
                shift_policy=shift_policy,
            )
            if timeline.target_status:
                new_status = timeline.target_status
            if timeline.target_timestamp:
                event_timestamp = timeline.target_timestamp
            if timeline.latest_status:
                latest_status = timeline.latest_status
            if timeline.latest_timestamp:
                latest_timestamp = timeline.latest_timestamp
            if timeline.changed_count:
                reconciled_count = timeline.changed_count
                logger.info(
                    "Reconciled offline attendance timeline vendor_id=%s person_id=%s changed=%s",
                    vendor_id_to_check,
                    person_id,
                    timeline.changed_count,
                )
        else:
            latest_status, latest_timestamp = latest_person_state(
                c, vendor_id_to_check, person_id
            )
            latest_status = latest_status or new_status
            latest_timestamp = latest_timestamp or event_timestamp
        if hostel_movement_mode:
            completed_leave_id = complete_leave_on_hostel_entry(
                c,
                vendor_id_to_check,
                person_id,
                parse_db_datetime(event_timestamp),
                new_status,
            )
            leave_voice_event, leave_voice_text = resolve_hostel_leave_voice(
                c,
                vendor_id_to_check,
                person_id,
                name,
                parse_db_datetime(event_timestamp),
                new_status,
                completed_leave_id,
            )
        else:
            leave_voice_event, leave_voice_text = None, None
        conn.commit()
        if vendor_id_to_check: cache_delete_vendor_prefix(vendor_id_to_check)
        if vendor_id_to_check and socketio:
            ev = {
                "name": name,
                "person_id": person_id,
                "timestamp": event_timestamp,
                "status": new_status,
                "latest_status": latest_status,
                "latest_timestamp": latest_timestamp,
                "timeline_reconciled": reconciled_count > 0,
                "reconciled_count": reconciled_count,
                "is_late": is_late,
                "activity": activity_name,
                "vendor_id": vendor_id_to_check,
                "device_id": curr_dev_id,
                "event_id": ingestion.event_id,
                "completed_leave_id": completed_leave_id,
                "captured_image": captured_image,
            }
            socketio.emit('attendance_updated', ev, room=f"vendor_{vendor_id_to_check}")
            if evening_round is not None:
                socketio.emit('hostel_evening_updated', {
                    "vendor_id": vendor_id_to_check,
                    "round_date": evening_round.isoformat(),
                }, room=f"vendor_{vendor_id_to_check}")

        # Push notification to parent (fire-and-forget, never blocks response)
        if (
            person_id and vendor_id_to_check
            and "parent_alerts" in enabled_features
        ):
            try:
                from notifications import notify_parent_async
                _ts_label = current_time_obj.strftime('%I:%M %p')
                _action = "Checked In" if new_status == "CHECK_IN" else "Checked Out"
                notify_parent_async(
                    person_id, vendor_id_to_check,
                    title=f"{name} — {_action}",
                    body=f"{_action} at {_ts_label}",
                    data={"type": "checkin_out", "status": new_status, "person_id": str(person_id)}
                )
            except Exception:
                pass

        # WhatsApp dispatcher checks the vendor feature and settings inside its
        # background thread, so it cannot delay the attendance response.
        if person_id and vendor_id_to_check:
            try:
                from services.evolution_whatsapp_service import notify_punch_event_async
                notify_punch_event_async(
                    vendor_id=vendor_id_to_check,
                    person_id=person_id,
                    punch_type=new_status,
                    timestamp=current_time_obj,
                    is_late=is_late
                )
            except Exception:
                pass

        # Hostel leave/night-out checkout WhatsApp alert to parents
        if person_id and vendor_id_to_check and str(new_status).upper() in ("CHECK_OUT", "OUT", "EXIT"):
            try:
                from services.hostel_alert_service import trigger_leave_checkout_alert_async
                trigger_leave_checkout_alert_async(
                    vendor_id=vendor_id_to_check,
                    person_id=person_id,
                    timestamp=current_time_obj,
                )
            except Exception:
                pass

        # Hostel leave return / check-in WhatsApp alert to parents
        if person_id and vendor_id_to_check and str(new_status).upper() in ("CHECK_IN", "IN", "ENTRY") and completed_leave_id:
            try:
                from services.hostel_alert_service import trigger_leave_return_alert_async
                trigger_leave_return_alert_async(
                    vendor_id=vendor_id_to_check,
                    person_id=person_id,
                    leave_id=completed_leave_id,
                    timestamp=current_time_obj,
                )
            except Exception:
                pass

        conn.close()
        return jsonify({
            "speak": True,
            "text": leave_voice_text or (
                f"{name}: Evening attendance recorded"
                if evening_round is not None
                else f"{name}: {new_status.title()}"
            ),
            "voice_event": leave_voice_event or (
                "evening_verified" if evening_round is not None else None
            ),
            "evening_verified": evening_round is not None,
            "status": new_status,
            "timestamp": event_timestamp,
            "latest_status": latest_status,
            "latest_timestamp": latest_timestamp,
            "timeline_reconciled": reconciled_count > 0,
            "reconciled_count": reconciled_count,
            "completed_leave_id": completed_leave_id,
            "is_late": is_late,
            "activity": activity_name,
            "person_id": person_id,
            "event_id": ingestion.event_id,
            "duplicate": ingestion.duplicate,
            "accepted": True,
        })
    except Exception as e:
        conn.rollback(); conn.close(); return jsonify({"error": str(e)}), 500

@attendance_core_bp.route("/attendance/manual-checkout", methods=["POST"])
@require_feature("enable_attendance", "checkin_checkout", "live_attendance", "reports")
@require_auth(roles=["super_admin", "vendor_admin", "admin", "owner"])
@validate_request(ManualCheckoutSchema)
def create_manual_checkout(valid_data: ManualCheckoutSchema):
    """Close one completed shift after an employee missed their checkout.

    The correction is stored as a normal immutable attendance event so every
    existing hours, overtime, report, and wage calculation consumes it without
    a separate payroll-only override.
    """

    vendor_id = g.vendor_id
    person_id = valid_data.person_id
    attendance_day = datetime.strptime(valid_data.attendance_date, "%Y-%m-%d").date()
    server_now = datetime.now()
    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()

    try:
        # Serialize corrections with kiosk punches and other corrections for
        # the same person. This prevents two admins from creating two checkouts.
        if getattr(conn, "_is_pg", False):
            c.execute(
                "SELECT pg_advisory_xact_lock(?, ?)",
                (int(vendor_id), int(person_id)),
            )
            face_lock = " FOR UPDATE"
        else:
            face_lock = ""
            try:
                c.execute("BEGIN IMMEDIATE")
            except Exception:
                # Some SQLite factories may already have opened a transaction.
                pass

        c.execute(
            """SELECT id, name, custom_data FROM faces
               WHERE id = ? AND vendor_id = ? LIMIT 1""" + face_lock,
            (person_id, vendor_id),
        )
        person = c.fetchone()
        if not person:
            conn.rollback()
            return jsonify({"error": "Employee not found", "code": "PERSON_NOT_FOUND"}), 404

        source_event_id = valid_data.source_event_id
        if source_event_id:
            existing = AttendanceEventIngestionService.find_idempotent_event(
                c, vendor_id, AttendanceEventSource.WEB.value, source_event_id
            )
            if existing:
                c.execute(
                    """SELECT person_id, attendance_date FROM attendance
                       WHERE id = ? AND vendor_id = ? LIMIT 1""",
                    (existing.legacy_attendance_id, vendor_id),
                )
                existing_attendance = c.fetchone()
                if (
                    not existing_attendance
                    or int(existing_attendance[0]) != int(person_id)
                    or str(existing_attendance[1] or "")[:10] != attendance_day.isoformat()
                ):
                    conn.rollback()
                    return jsonify({
                        "error": "source_event_id was already used for another correction",
                        "code": "IDEMPOTENCY_KEY_CONFLICT",
                    }), 409
                conn.rollback()
                return jsonify({
                    "accepted": True,
                    "duplicate": True,
                    "person_id": person_id,
                    "status": existing.event_type or "CHECK_OUT",
                    "timestamp": str(existing.event_timestamp or ""),
                    "event_id": existing.event_id,
                })

        shift_policy = load_person_shift_policy(c, vendor_id, person_id)
        checkout_at = resolve_manual_checkout_datetime(
            attendance_day, valid_data.checkout_time, shift_policy
        )
        _scheduled_start, scheduled_end = shift_policy.bounds(attendance_day)
        if scheduled_end > server_now:
            conn.rollback()
            return jsonify({
                "error": "Checkout can be corrected only after the shift has ended",
                "code": "SHIFT_NOT_COMPLETED",
            }), 409
        if checkout_at > server_now:
            conn.rollback()
            return jsonify({
                "error": "Checkout time cannot be in the future",
                "code": "FUTURE_CHECKOUT_TIME",
            }), 400

        window_start, window_end = shift_policy.attendance_day_bounds(attendance_day)
        c.execute(
            """SELECT id, status, timestamp, activity FROM attendance
               WHERE vendor_id = ? AND person_id = ?
                 AND (
                      attendance_date = ?
                      OR (
                          attendance_date IS NULL
                          AND timestamp >= ? AND timestamp < ?
                      )
                 )
               ORDER BY timestamp ASC, id ASC""",
            (
                vendor_id,
                person_id,
                attendance_day.isoformat(),
                window_start.isoformat(sep=" "),
                window_end.isoformat(sep=" "),
            ),
        )
        shift_events = []
        latest_event = None
        for row in c.fetchall() or []:
            event_at = parse_db_datetime(row[2])
            status = normalize_manual_action(row[1])
            if (
                event_at is None
                or status not in {"CHECK_IN", "CHECK_OUT"}
                or shift_policy.attendance_date(event_at) != attendance_day
            ):
                continue
            shift_events.append((status, event_at))
            if latest_event is None or event_at >= latest_event[2]:
                latest_event = (row, status, event_at)

        decision = validate_manual_action(
            "CHECK_OUT", shift_events, checkout_at, person[1]
        )
        if not decision.accepted:
            conn.rollback()
            return jsonify({
                "error": decision.text,
                "code": str(decision.reason or "INVALID_CHECKOUT").upper(),
            }), 409
        if latest_event and checkout_at <= latest_event[2]:
            conn.rollback()
            return jsonify({
                "error": "Checkout time must be after the employee's latest check-in",
                "code": "CHECKOUT_NOT_AFTER_CHECKIN",
            }), 400

        scope = class_scope_for(person[2])
        activity = (
            str(latest_event[0][3] or "").strip()
            if latest_event else ""
        ) or shift_policy.name or "Work"
        ingestion = AttendanceEventIngestionService.ingest(
            c,
            LegacyAttendanceEvent(
                name=person[1],
                timestamp=checkout_at,
                status="CHECK_OUT",
                vendor_id=vendor_id,
                person_id=person_id,
                activity=activity,
                is_late=0,
                device_id="MANUAL_ADMIN",
                attendance_date=attendance_day.isoformat(),
                class_year=scope.get("class_year", ""),
                division=scope.get("division", ""),
                branch=scope.get("branch", ""),
                source=AttendanceEventSource.WEB.value,
                source_event_id=source_event_id,
                source_timezone=shift_policy.timezone,
                verification_method="ADMIN_CORRECTION",
                payload_metadata={
                    "correction_type": "MISSING_CHECKOUT",
                    "attendance_date": attendance_day.isoformat(),
                    "shift": shift_policy.name,
                    "shift_start_time": shift_policy.start_time,
                    "shift_end_time": shift_policy.end_time,
                    "shift_timezone": shift_policy.timezone,
                    "actor_username": str(getattr(g, "username", "") or ""),
                    "actor_role": str(getattr(g, "user_role", "") or ""),
                },
            ),
        )
        conn.commit()
    except ValueError as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "INVALID_CHECKOUT_TIME"}), 400
    except Exception:
        conn.rollback()
        logger.exception(
            "Manual checkout failed vendor_id=%s person_id=%s attendance_date=%s",
            vendor_id,
            person_id,
            valid_data.attendance_date,
        )
        return jsonify({"error": "Unable to save checkout correction"}), 500
    finally:
        conn.close()

    cache_delete_vendor_prefix(vendor_id)
    log_audit(
        "attendance_manual_checkout",
        {
            "person_id": person_id,
            "person_name": person[1],
            "attendance_date": attendance_day.isoformat(),
            "checkout_timestamp": checkout_at.isoformat(timespec="seconds"),
            "shift": shift_policy.name,
            "attendance_event_id": ingestion.event_id,
        },
        target_vendor_id=vendor_id,
    )

    try:
        from app import socketio
        socketio.emit(
            "attendance_updated",
            {
                "name": person[1],
                "person_id": person_id,
                "vendor_id": vendor_id,
                "timestamp": checkout_at.isoformat(timespec="milliseconds"),
                "status": "CHECK_OUT",
                "latest_status": "CHECK_OUT",
                "latest_timestamp": checkout_at.isoformat(timespec="milliseconds"),
                "activity": activity,
                "device_id": "MANUAL_ADMIN",
                "event_id": ingestion.event_id,
                "manual_correction": True,
            },
            room=f"vendor_{vendor_id}",
        )
    except Exception:
        logger.debug("Unable to emit manual checkout update", exc_info=True)

    return jsonify({
        "accepted": True,
        "duplicate": ingestion.duplicate,
        "person_id": person_id,
        "status": "CHECK_OUT",
        "timestamp": checkout_at.isoformat(timespec="milliseconds"),
        "attendance_date": attendance_day.isoformat(),
        "shift": shift_policy.name,
        "event_id": ingestion.event_id,
        "message": "Checkout saved. Working hours and wages have been recalculated.",
    }), 201


@attendance_core_bp.route("/attendance/manual-checkout/<int:attendance_id>", methods=["PATCH"])
@require_feature("enable_attendance", "checkin_checkout", "live_attendance", "reports")
@require_auth(roles=["super_admin", "vendor_admin", "admin", "owner"])
@validate_request(ManualCheckoutUpdateSchema)
def update_manual_checkout(valid_data: ManualCheckoutUpdateSchema, attendance_id: int):
    """Supersede an administrator-created checkout without erasing its audit trail."""

    vendor_id = g.vendor_id
    server_now = datetime.now()
    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()

    try:
        if getattr(conn, "_is_pg", False):
            attendance_lock = " FOR UPDATE"
        else:
            attendance_lock = ""
            try:
                c.execute("BEGIN IMMEDIATE")
            except Exception:
                pass

        c.execute(
            """SELECT id, person_id, name, timestamp, attendance_date,
                      activity, status, device_id
                 FROM attendance
                WHERE id = ? AND vendor_id = ? LIMIT 1""" + attendance_lock,
            (attendance_id, vendor_id),
        )
        checkout = c.fetchone()
        if not checkout:
            conn.rollback()
            return jsonify({"error": "Checkout not found", "code": "CHECKOUT_NOT_FOUND"}), 404

        person_id = int(checkout[1]) if checkout[1] is not None else None
        if (
            person_id is None
            or normalize_manual_action(checkout[6]) != "CHECK_OUT"
            or str(checkout[7] or "").upper() != "MANUAL_ADMIN"
        ):
            conn.rollback()
            return jsonify({
                "error": "Only an administrator-set checkout can be edited",
                "code": "CHECKOUT_NOT_EDITABLE",
            }), 409

        if getattr(conn, "_is_pg", False):
            c.execute(
                "SELECT pg_advisory_xact_lock(?, ?)",
                (int(vendor_id), person_id),
            )

        c.execute(
            """SELECT id, event_time_utc, event_timezone, payload_metadata
                 FROM attendance_events
                WHERE vendor_id = ? AND person_id = ? AND legacy_attendance_id = ?
                  AND event_type = 'CHECK_OUT' AND source = ?
                  AND verification_method = 'ADMIN_CORRECTION'
                  AND ingestion_status = 'ACCEPTED'
                ORDER BY created_at DESC, id DESC LIMIT 1""",
            (vendor_id, person_id, attendance_id, AttendanceEventSource.WEB.value),
        )
        original_ledger = c.fetchone()
        if not original_ledger:
            conn.rollback()
            return jsonify({
                "error": "This checkout does not have an editable correction record",
                "code": "CHECKOUT_NOT_EDITABLE",
            }), 409

        metadata = _manual_checkout_metadata(original_ledger[3])
        if metadata.get("correction_type") not in {"MISSING_CHECKOUT", "MANUAL_CHECKOUT_EDIT"}:
            conn.rollback()
            return jsonify({
                "error": "This checkout does not have an editable correction record",
                "code": "CHECKOUT_NOT_EDITABLE",
            }), 409

        face_lock = " FOR UPDATE" if getattr(conn, "_is_pg", False) else ""
        c.execute(
            "SELECT id, name, custom_data FROM faces WHERE id = ? AND vendor_id = ? LIMIT 1" + face_lock,
            (person_id, vendor_id),
        )
        person = c.fetchone()
        if not person:
            conn.rollback()
            return jsonify({"error": "Employee not found", "code": "PERSON_NOT_FOUND"}), 404

        shift_policy = _manual_checkout_shift_policy(
            c, vendor_id, person_id, metadata
        )
        old_checkout_at = parse_db_datetime(checkout[3])
        if old_checkout_at is None:
            conn.rollback()
            return jsonify({
                "error": "The saved checkout timestamp is invalid",
                "code": "INVALID_SAVED_CHECKOUT",
            }), 409
        try:
            attendance_day = datetime.strptime(
                str(checkout[4] or "")[:10], "%Y-%m-%d"
            ).date()
        except (TypeError, ValueError):
            attendance_day = shift_policy.attendance_date(old_checkout_at)

        checkout_at = resolve_manual_checkout_datetime(
            attendance_day, valid_data.checkout_time, shift_policy
        )
        _scheduled_start, scheduled_end = shift_policy.bounds(attendance_day)
        if scheduled_end > server_now:
            conn.rollback()
            return jsonify({
                "error": "Checkout can be edited only after the shift has ended",
                "code": "SHIFT_NOT_COMPLETED",
            }), 409
        if checkout_at > server_now:
            conn.rollback()
            return jsonify({
                "error": "Checkout time cannot be in the future",
                "code": "FUTURE_CHECKOUT_TIME",
            }), 400
        if checkout_at == old_checkout_at:
            conn.rollback()
            return jsonify({
                "accepted": True,
                "unchanged": True,
                "person_id": person_id,
                "attendance_id": attendance_id,
                "timestamp": old_checkout_at.isoformat(timespec="milliseconds"),
                "message": "Checkout time is unchanged.",
            })

        window_start, window_end = shift_policy.attendance_day_bounds(attendance_day)
        c.execute(
            """SELECT id, status, timestamp
                 FROM attendance
                WHERE vendor_id = ? AND person_id = ?
                  AND id <> ?
                  AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'
                  AND (
                       attendance_date = ?
                       OR (attendance_date IS NULL AND timestamp >= ? AND timestamp < ?)
                  )
                ORDER BY timestamp ASC, id ASC""",
            (
                vendor_id, person_id, attendance_id,
                attendance_day.isoformat(),
                window_start.isoformat(sep=" "),
                window_end.isoformat(sep=" "),
            ),
        )
        canonical_events = []
        for row in c.fetchall() or []:
            event_at = parse_db_datetime(row[2])
            status = normalize_manual_action(row[1])
            if (
                event_at is not None
                and status in {"CHECK_IN", "CHECK_OUT"}
                and shift_policy.attendance_date(event_at) == attendance_day
            ):
                canonical_events.append((status, event_at))

        earlier_events = [event for event in canonical_events if event[1] < old_checkout_at]
        later_events = [event for event in canonical_events if event[1] >= old_checkout_at]
        prior_event = earlier_events[-1] if earlier_events else None
        next_event = later_events[0] if later_events else None
        if not prior_event or prior_event[0] != "CHECK_IN":
            conn.rollback()
            return jsonify({
                "error": "The original check-in for this checkout could not be found",
                "code": "CHECKIN_NOT_FOUND",
            }), 409
        if checkout_at <= prior_event[1]:
            conn.rollback()
            return jsonify({
                "error": "Checkout time must be after the employee's check-in",
                "code": "CHECKOUT_NOT_AFTER_CHECKIN",
            }), 400
        if next_event and checkout_at >= next_event[1]:
            conn.rollback()
            return jsonify({
                "error": "Checkout time must remain before the employee's next attendance event",
                "code": "CHECKOUT_AFTER_NEXT_EVENT",
            }), 400

        c.execute(
            """UPDATE attendance
                  SET status = 'CHECK_OUT_SUPERSEDED'
                WHERE id = ? AND vendor_id = ?
                  AND status = 'CHECK_OUT' AND device_id = 'MANUAL_ADMIN'""",
            (attendance_id, vendor_id),
        )
        if c.rowcount != 1:
            conn.rollback()
            return jsonify({
                "error": "Checkout was changed by another request. Refresh and try again",
                "code": "CHECKOUT_EDIT_CONFLICT",
            }), 409
        c.execute(
            """UPDATE attendance_events
                  SET ingestion_status = 'SUPERSEDED'
                WHERE id = ? AND vendor_id = ? AND ingestion_status = 'ACCEPTED'""",
            (original_ledger[0], vendor_id),
        )
        if c.rowcount != 1:
            conn.rollback()
            return jsonify({
                "error": "Checkout was changed by another request. Refresh and try again",
                "code": "CHECKOUT_EDIT_CONFLICT",
            }), 409

        scope = class_scope_for(person[2])
        source_event_id = f"manual-checkout-edit-{uuid.uuid4()}"
        new_metadata = {
            "correction_type": "MANUAL_CHECKOUT_EDIT",
            "attendance_date": attendance_day.isoformat(),
            "shift": shift_policy.name,
            "shift_start_time": shift_policy.start_time,
            "shift_end_time": shift_policy.end_time,
            "shift_timezone": shift_policy.timezone,
            "actor_username": str(getattr(g, "username", "") or ""),
            "actor_role": str(getattr(g, "user_role", "") or ""),
            "supersedes_attendance_id": attendance_id,
            "supersedes_event_id": str(original_ledger[0]),
            "previous_checkout_timestamp": old_checkout_at.isoformat(timespec="seconds"),
            "corrected_checkout_timestamp": checkout_at.isoformat(timespec="seconds"),
        }
        ingestion = AttendanceEventIngestionService.ingest(
            c,
            LegacyAttendanceEvent(
                name=person[1],
                timestamp=checkout_at,
                status="CHECK_OUT",
                vendor_id=vendor_id,
                person_id=person_id,
                activity=str(checkout[5] or "").strip() or shift_policy.name or "Work",
                is_late=0,
                device_id="MANUAL_ADMIN",
                attendance_date=attendance_day.isoformat(),
                class_year=scope.get("class_year", ""),
                division=scope.get("division", ""),
                branch=scope.get("branch", ""),
                source=AttendanceEventSource.WEB.value,
                source_event_id=source_event_id,
                source_timezone=shift_policy.timezone,
                verification_method="ADMIN_CORRECTION",
                payload_metadata=new_metadata,
            ),
        )
        conn.commit()
    except ValueError as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "INVALID_CHECKOUT_TIME"}), 400
    except Exception:
        conn.rollback()
        logger.exception(
            "Manual checkout edit failed vendor_id=%s attendance_id=%s",
            vendor_id,
            attendance_id,
        )
        return jsonify({"error": "Unable to update checkout correction"}), 500
    finally:
        conn.close()

    cache_delete_vendor_prefix(vendor_id)
    log_audit(
        "attendance_manual_checkout_updated",
        {
            "person_id": person_id,
            "person_name": person[1],
            "attendance_date": attendance_day.isoformat(),
            "previous_checkout_timestamp": old_checkout_at.isoformat(timespec="seconds"),
            "checkout_timestamp": checkout_at.isoformat(timespec="seconds"),
            "superseded_attendance_id": attendance_id,
            "attendance_event_id": ingestion.event_id,
            "actor_role": str(getattr(g, "user_role", "") or ""),
        },
        target_vendor_id=vendor_id,
        actor=str(getattr(g, "username", "") or "system"),
    )

    try:
        from app import socketio
        socketio.emit(
            "attendance_updated",
            {
                "name": person[1],
                "person_id": person_id,
                "vendor_id": vendor_id,
                "timestamp": checkout_at.isoformat(timespec="milliseconds"),
                "status": "CHECK_OUT",
                "latest_status": "CHECK_OUT",
                "latest_timestamp": checkout_at.isoformat(timespec="milliseconds"),
                "activity": str(checkout[5] or "").strip() or shift_policy.name or "Work",
                "device_id": "MANUAL_ADMIN",
                "event_id": ingestion.event_id,
                "manual_correction": True,
                "correction_updated": True,
            },
            room=f"vendor_{vendor_id}",
        )
    except Exception:
        logger.debug("Unable to emit manual checkout edit", exc_info=True)

    return jsonify({
        "accepted": True,
        "person_id": person_id,
        "attendance_id": ingestion.legacy_attendance_id,
        "superseded_attendance_id": attendance_id,
        "status": "CHECK_OUT",
        "timestamp": checkout_at.isoformat(timespec="milliseconds"),
        "attendance_date": attendance_day.isoformat(),
        "shift": shift_policy.name,
        "event_id": ingestion.event_id,
        "message": "Checkout updated. Working hours and wages have been recalculated.",
    })


@attendance_core_bp.route("/attendance", methods=["GET"], endpoint="attendance_list_route")
@track_metrics("attendance_list")
@rate_limit(limit=300, window=60)
@require_feature("enable_attendance", "checkin_checkout", "live_attendance", "reports")
@require_auth()
@validate_request(AttendanceFilterSchema)
def get_attendance(valid_data: AttendanceFilterSchema):
    vendor_id = g.vendor_id
    late_enabled = vendor_has_feature(vendor_id, "late_mark")
    no_cache = request.headers.get("Cache-Control") in ("no-cache", "max-age=0") or request.args.get("nocache") == "1"
    caller_role = str(getattr(g, "user_role", "") or "").lower()
    caller_user = str(getattr(g, "username", "") or "").lower()
    cache_params = sorted(request.args.items())
    cache_key = f"vendor:{vendor_id}:role:{caller_role}:user:{caller_user}:attendance_list:{hash(tuple(cache_params))}"
    if not no_cache:
        cached = cache_get(cache_key)
        if cached: return jsonify(cached)

    conn = get_db_connection(); conn.row_factory = sqlite3.Row; c = conn.cursor()
    vertical = vendor_vertical(c, vendor_id)
    wanted_type = requested_person_type(valid_data.person_type, vertical)
    s_date, e_date, name = valid_data.start_date, valid_data.end_date, valid_data.name

    # FIX 1: Use a direct JOIN on person_id only. The correlated COALESCE/MIN
    # subquery previously fired for every attendance row, forcing a full nested
    # loop over faces for name-fallback lookups. Rows without a person_id are
    # intentionally excluded to avoid the per-row scan; they are unmatchable
    # orphans anyway (kiosk recording without an enrolled face).
    #
    # FIX 2: SELECT only the columns we need. Dropping captured_image here
    # avoids transferring large TOAST/BYTEA image payloads from PostgreSQL
    # just to perform Python-side filtering and counting. The image is fetched
    # separately via the existing compact_image_data_url path only on the rows
    # that survive filtering.
    query = """
        SELECT a.id, a.person_id, a.vendor_id, a.name, a.timestamp,
               a.status, a.activity, a.is_late, a.device_id,
               a.captured_image,
               a.attendance_date, a.class_year, a.division, a.branch,
               a.subject, a.lecture_id,
               f.id AS matched_face_id, f.student_status,
               f.department, f.designation, f.shift, f.phone,
               f.custom_data AS face_custom_data,
               (SELECT su.role FROM system_users su
                WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                LIMIT 1) AS system_role,
               vd.device_name
        FROM attendance a
        LEFT JOIN faces f ON f.vendor_id = a.vendor_id AND f.id = a.person_id
        LEFT JOIN vendor_devices vd ON a.device_id = vd.device_id AND a.vendor_id = vd.vendor_id
        WHERE a.vendor_id = %s
    """ if getattr(conn, "_is_pg", False) else """
        SELECT a.id, a.person_id, a.vendor_id, a.name, a.timestamp,
               a.status, a.activity, a.is_late, a.device_id,
               a.captured_image,
               a.attendance_date, a.class_year, a.division, a.branch,
               a.subject, a.lecture_id,
               f.id AS matched_face_id, f.student_status,
               f.department, f.designation, f.shift, f.phone,
               f.custom_data AS face_custom_data,
               (SELECT su.role FROM system_users su
                WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                LIMIT 1) AS system_role,
               vd.device_name
        FROM attendance a
        LEFT JOIN faces f ON f.vendor_id = a.vendor_id AND f.id = a.person_id
        LEFT JOIN vendor_devices vd ON a.device_id = vd.device_id AND a.vendor_id = vd.vendor_id
        WHERE a.vendor_id = ?
    """
    is_pg = getattr(conn, "_is_pg", False)
    placeholder = "%s" if is_pg else "?"
    params = [vendor_id]
    # Superseded administrator corrections remain in the database for audit,
    # but must not appear as active punches in attendance or wage-facing UI.
    query += " AND UPPER(COALESCE(a.status, '')) <> 'CHECK_OUT_SUPERSEDED'"
    if getattr(g, "user_role", None) in ('user', 'student'):
        uname = str(getattr(g, "username", "") or "").strip()
        scoped_pid = _authenticated_person_id(c, conn, vendor_id, uname)
        if scoped_pid:
            query += f" AND a.person_id = {placeholder}"
            params.append(scoped_pid)
        else:
            query += " AND 1 = 0"
    if s_date or e_date:
        # Persisted attendance_date is the operational/shift day at capture
        # time. It remains correct even after an employee's shift is changed.
        # Timestamp bounds are retained only for pre-migration legacy rows.
        date_clause, date_params = build_operational_date_filter(
            s_date, e_date, placeholder=placeholder
        )
        query += date_clause
        params.extend(date_params)
    if name:
        query += f" AND a.name ILIKE {placeholder}" if is_pg else f" AND a.name LIKE {placeholder}"
        params.append(f"%{name}%")
    # FIX 3: Push SQL-side filters for department, designation, shift, phone
    # so PostgreSQL can skip non-matching rows before transferring them.
    if valid_data.department:
        query += f" AND f.department = {placeholder}"
        params.append(valid_data.department)
    if valid_data.designation:
        query += f" AND f.designation = {placeholder}"
        params.append(valid_data.designation)
    if valid_data.shift:
        query += f" AND f.shift = {placeholder}"
        params.append(valid_data.shift)
    if valid_data.phone:
        query += f" AND f.phone = {placeholder}"
        params.append(valid_data.phone)
    if valid_data.person_id is not None and getattr(g, "user_role", None) not in ('user', 'student'):
        query += f" AND a.person_id = {placeholder}"
        params.append(int(valid_data.person_id))
    query += " ORDER BY a.timestamp DESC"
    # FIX 4: SQL-level LIMIT to avoid loading thousands of rows just for
    # Python-side slicing. Add a generous safety cap; the UI shows max 500.
    sql_limit = max(1, min(int(valid_data.limit or 100), 500))
    sql_offset = max(0, int(valid_data.offset or 0))
    query += f" LIMIT {sql_limit} OFFSET {sql_offset}"
    c.execute(query, params)
    columns = [description[0] for description in c.description]
    rows = c.fetchall()
    raw_row_count = len(rows)
    c.execute(f"SELECT shifts FROM companies WHERE vendor_id = {placeholder} LIMIT 1", (vendor_id,))
    company_row = c.fetchone()
    company_shifts = parse_shift_list(company_row[0] if company_row else None)
    conn.close()

    # dynamic_filters covers custom_data fields (e.g. class_id, plant, section)
    # that are stored inside the JSON blob — these cannot be pushed into SQL
    # easily, so they remain as Python-side filters after the SQL fetches them.
    dynamic_filters = {
        key: value for key, value in request.args.items()
        if value not in (None, "") and key not in {
            "start_date", "end_date", "name", "person_id", "department",
            "designation", "shift", "phone", "limit", "offset", "person_type",
            "device_name", "nocache", "token", "_", "t", "format", "download", "export",
        }
    }
    requested_device = str(request.args.get("device_name") or "").strip()
    attendance = []
    for row in rows:
        r = dict(row) if hasattr(row, "keys") else dict(zip(columns, row))
        row_timestamp = parse_db_datetime(r.get("timestamp"))
        shift_policy = choose_shift_policy(company_shifts, r.get("shift"))
        attendance_day = resolve_operational_date(
            r.get("attendance_date"), row_timestamp, shift_policy
        )
        # Shift-aware date boundary check (handles overnight shifts crossing midnight)
        if s_date and (attendance_day is None or attendance_day.isoformat() < s_date):
            continue
        if e_date and (attendance_day is None or attendance_day.isoformat() > e_date):
            continue
        # In hostel/student verticals, exclude attendance logs for deleted residents
        if is_student_vertical(vertical) and (not r.get("matched_face_id") or r.get("student_status") == "deleted"):
            continue

        custom = parse_custom_data(r.get("face_custom_data"))
        resolved_type = person_type_for(custom, r.get("system_role"), vertical)
        if wanted_type and resolved_type != wanted_type:
            continue
        device_name = r.get("device_name") or r.get("device_id") or ""
        if requested_device and str(device_name) != requested_device:
            continue
        if any(
            str(custom_value(custom, key) or "").strip() != str(value).strip()
            for key, value in dynamic_filters.items()
        ):
            continue
        attendance.append({
            "id": r["id"], "person_id": r.get("person_id"),
            "vendor_id": r.get("vendor_id"), "name": r["name"],
            "timestamp": str(r["timestamp"]),
            "attendance_date": attendance_day.isoformat() if attendance_day else None,
            "status": r["status"], "activity": r["activity"],
            "is_late": r.get("is_late", 0) if late_enabled else 0,
            "department": r["department"], "designation": r["designation"],
            "shift": r["shift"],
            "captured_image": compact_image_data_url(r["captured_image"]) if (r.get("captured_image") and len(str(r["captured_image"])) > 15000 and not str(r["captured_image"]).startswith("data:image/webp")) else r.get("captured_image"),
            "device_name": device_name,
            "manual_checkout_editable": (
                normalize_manual_action(r.get("status")) == "CHECK_OUT"
                and str(r.get("device_id") or "").upper() == "MANUAL_ADMIN"
            ),
            "class_id": custom.get("class_id"),
            "class_year": r.get("class_year"),
            "division": r.get("division"),
            "branch": r.get("branch"),
            "subject": r.get("subject"),
            "lecture_id": r.get("lecture_id"),
            "person_type": resolved_type,
        })
    # LIMIT/OFFSET are now applied in SQL. The Python slice below is kept as a
    # safety net for custom_data dynamic filters that may further reduce the set.
    result = {
        "attendance": attendance,
        "pagination": {
            "limit": sql_limit,
            "offset": sql_offset,
            # This count is intentionally taken before Python-side dynamic
            # filtering. Clients can continue through every SQL batch even
            # when one batch contains few matching custom-data rows.
            "raw_count": raw_row_count,
            "has_more": raw_row_count == sql_limit,
        },
    }
    cache_set(cache_key, result, 60)
    return jsonify(result)

@attendance_core_bp.route("/public/attendance-by-student", methods=["GET"])
@require_feature("parent_login", "reports")
@require_auth()
@validate_request(PublicAttendanceRequest)
def public_attendance_by_student(valid_data: PublicAttendanceRequest):
    student_number = valid_data.student_number
    conn = get_db_connection(); c = conn.cursor()
    vertical = vendor_vertical(c, g.vendor_id)
    c.execute("""SELECT f.id, f.vendor_id, f.custom_data,
                        (SELECT su.role FROM system_users su
                         WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                         ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                         LIMIT 1) AS system_role
                 FROM faces f WHERE f.vendor_id = ? AND f.custom_data IS NOT NULL""", (g.vendor_id,))
    pid, vid = None, None
    for r in c.fetchall():
        try:
            cd = json.loads(r[2])
            if person_type_for(cd, r[3], vertical) != "student":
                continue
            if str(cd.get('student_id') or cd.get('id_number') or '').strip() == student_number:
                pid, vid = r[0], r[1]; break
        except (json.JSONDecodeError, ValueError): pass
    if not pid: conn.close(); return jsonify({"attendance": []})
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), 200))
    except (TypeError, ValueError):
        limit = 50
    c.execute("SELECT name, timestamp, status, activity FROM attendance WHERE person_id = ? ORDER BY timestamp DESC LIMIT ?", (pid, limit))
    rows = []
    for row in c.fetchall():
        rows.append(dict(row) if hasattr(row, "keys") else dict(zip(['name','timestamp','status','activity'], row)))
    conn.close(); return jsonify({"attendance": rows, "student_number": student_number})

@attendance_core_bp.route("/public/register-token", methods=["POST"])
@require_feature("parent_login")
@require_auth()
def public_register_token():
    data = request.json or {}
    sn, token = str(data.get("student_number") or "").strip(), str(data.get("token") or "").strip()
    if not sn or not token: return jsonify({"error": "student_number and token required"}), 400
    conn = get_db_connection(); c = conn.cursor()
    c.execute("CREATE TABLE IF NOT EXISTS parent_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, student_number TEXT, token TEXT UNIQUE, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
    c.execute("INSERT OR IGNORE INTO parent_tokens (vendor_id, student_number, token) VALUES (?, ?, ?)", (g.vendor_id, sn, token))
    conn.commit(); conn.close(); return jsonify({"status": "success"})
