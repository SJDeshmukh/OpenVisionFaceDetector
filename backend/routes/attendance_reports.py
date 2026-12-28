import json
import csv
import io
import logging
import sqlite3
from datetime import datetime, date, timedelta
from collections import defaultdict
from flask import Blueprint, request, jsonify, send_file, g
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

logger = logging.getLogger(__name__)

from utils import (
    get_db_connection, get_table_columns, parse_db_date, parse_db_datetime, cache_get, cache_set,
    cache_delete_vendor_prefix, vendor_has_feature, require_feature, _run
)
from services.attendance_service import (
    calculate_daily_hours, calculate_expected_hours, calculate_arrival_status
)
from services.payroll_service import (
    calculate_salary_breakdown,
    validate_gratuity_threshold,
    validate_statutory_percentage,
)
from services.attendance_shift_service import (
    choose_shift_policy,
    current_attendance_date,
    parse_shift_list,
    scheduled_payable_hours,
)
from services.auth_service import require_auth
from services.report_filter_service import (
    STANDARD_FILTERS, custom_filter_values, face_matches, facet_options,
    merge_filter_configuration, parse_json_list,
)
from services.report_export_service import (
    payroll_export_headers,
    payroll_export_values,
    spreadsheet_safe_value,
)
from middleware.validation import validate_request
from schemas import PayrollReportRequest
from storage import compact_image_data_url
from services.person_scope_service import (
    parse_custom_data,
    person_type_for,
    requested_person_type,
    vendor_vertical,
)
from services.person_image_cache_service import load_person_image_versions
from services.salary_version_service import (
    MANAGER_ROLES,
    ReauthenticationError,
    SalaryConflictError,
    SalaryValidationError,
    apply_salary_updates,
    calculate_versioned_shift_wage,
    consume_reauth_token,
    load_salary_versions,
    resolve_salary_version,
)

attendance_reports_bp = Blueprint('attendance_reports_bp', __name__)


def _payroll_person_image_url(person_id, version=None):
    url = f"/api/persons/{int(person_id)}/image"
    return f"{url}?v={int(version)}" if version is not None else url


def _active_report_filters():
    """Return the registry filters selected on the Reports page."""
    return (
        {
            "person_id": request.args.get("person_id", "").strip(),
            "department": request.args.get("department", "").strip(),
            "designation": request.args.get("designation", "").strip(),
            "shift": request.args.get("shift", "").strip(),
            "phone": request.args.get("phone", "").strip(),
        },
        _parse_dynamic_args(),
    )


@attendance_reports_bp.route("/reports/email-employees", methods=["POST"])
@require_auth(roles=["super_admin", "vendor_admin", "admin", "owner"])
def email_employee_monthly_reports():
    """Queue one private monthly attendance/payroll email per registered employee."""
    if g.user_role != "super_admin" and not vendor_has_feature(g.vendor_id, "employee_reports"):
        return jsonify({
            "error": "The 'Report to Each Employee' feature is not enabled for your company. Please contact Super Admin to activate this add-on."
        }), 403

    payload = request.get_json(silent=True) or {}
    month = str(payload.get("month") or "").strip()
    person_type = payload.get("person_type")
    filters = payload.get("filters") or {}
    idempotency_key = str(request.headers.get("Idempotency-Key") or "").strip() or None
    if idempotency_key and (
        len(idempotency_key) > 128
        or any(not (char.isalnum() or char in "-_.:") for char in idempotency_key)
    ):
        return jsonify({
            "error": "Idempotency-Key must be at most 128 letters, numbers, dots, colons, underscores, or hyphens"
        }), 400
    from services.employee_email_reports_service import count_employee_report_recipients, month_period
    try:
        month_period(month)
        recipient_count = count_employee_report_recipients(g.vendor_id, person_type, filters=filters)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("Unable to prepare employee report email batch for vendor %s", g.vendor_id)
        return jsonify({"error": "Could not prepare employee report emails"}), 500
    if recipient_count == 0:
        return jsonify({"error": "No employees matching the selected filters have a registered email address"}), 400
    try:
        from services.report_queue_service import lambda_reports_enabled, queue_employee_monthly_report
        celery_task = None
        if not lambda_reports_enabled(g.vendor_id):
            from tasks import send_employee_monthly_reports_task
            celery_task = send_employee_monthly_reports_task
        task = queue_employee_monthly_report(
            g.vendor_id, month, person_type, filters,
            celery_task=celery_task,
            request_id=idempotency_key,
        )
    except (ImportError, AttributeError):
        return jsonify({"error": "Background email worker is not configured"}), 503
    except Exception:
        logger.exception("Unable to queue employee report emails for vendor %s", g.vendor_id)
        return jsonify({"error": "Could not queue employee report emails"}), 503
    return jsonify({
        "success": True, "status": "queued", "task_id": task.id,
        "queue_backend": task.backend,
        "recipient_count": recipient_count, "month": month,
    }), 202


@attendance_reports_bp.route("/reports/email-employees/preview", methods=["POST"])
@require_auth(roles=["super_admin", "vendor_admin", "admin", "owner"])
def preview_employee_monthly_reports():
    """Preview recipient counts and sample matching employees for the employee email report."""
    if g.user_role != "super_admin" and not vendor_has_feature(g.vendor_id, "employee_reports"):
        return jsonify({
            "error": "The 'Report to Each Employee' feature is not enabled for your company. Please contact Super Admin to activate this add-on."
        }), 403

    payload = request.get_json(silent=True) or {}
    month = str(payload.get("month") or "").strip()
    person_type = payload.get("person_type")
    filters = payload.get("filters") or {}

    from services.employee_email_reports_service import preview_employee_report_recipients, month_period
    try:
        if month:
            month_period(month)
        preview_data = preview_employee_report_recipients(g.vendor_id, person_type, filters=filters)
        return jsonify({"success": True, **preview_data}), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("Unable to generate preview for employee report emails for vendor %s", g.vendor_id)
        return jsonify({"error": "Could not generate recipient preview"}), 500


@attendance_reports_bp.route("/reports/email-employees/status/<reference_id>", methods=["GET"])
@require_auth(roles=["super_admin", "vendor_admin", "admin", "owner"])
def employee_report_delivery_status(reference_id):
    """Return reconciled Lambda delivery progress for one report request."""
    reference_id = str(reference_id or "").strip()
    if not reference_id or len(reference_id) > 128:
        return jsonify({"error": "Invalid report reference"}), 400
    try:
        from services.report_status_service import report_batch_status
        result = report_batch_status(g.vendor_id, reference_id)
        code = 404 if result["status"] == "not_found" else 200
        return jsonify({"success": code == 200, **result}), code
    except Exception:
        logger.exception(
            "Unable to read report delivery status vendor=%s reference=%s",
            g.vendor_id, reference_id,
        )
        return jsonify({"error": "Could not read report delivery status"}), 500


def _scope_face_rows(cursor, vendor_id, rows, requested_type=None):
    """Filter face rows using the shared School/Hostel identity contract."""
    vertical = vendor_vertical(cursor, vendor_id)
    wanted_type = requested_person_type(requested_type, vertical)
    scoped = []
    for row in rows:
        item = dict(row) if hasattr(row, "keys") else row
        custom = item.get("custom_data") if isinstance(item, dict) else None
        role = item.get("system_role") if isinstance(item, dict) else None
        resolved_type = person_type_for(custom, role, vertical)
        if wanted_type and resolved_type != wanted_type:
            continue
        if isinstance(item, dict):
            item["person_type"] = resolved_type
            item["custom"] = parse_custom_data(custom)
        scoped.append(item)
    return scoped, wanted_type, vertical

# ---------------------------------------------------------------------------
# Helper: parse dynamic filters from request args (dynamic_<field>=value)
# ---------------------------------------------------------------------------
def _parse_dynamic_args():
    """Return dict of dynamic field filters from query params like dynamic_site=PlantA."""
    dynamic = {}
    for key, val in request.args.items():
        if key.startswith('dynamic_') and val:
            dynamic[key[len('dynamic_'):]] = val
    return dynamic


# ---------------------------------------------------------------------------
# /reports/filters  –  mirrors /attendance/filters but under the reports prefix
# ---------------------------------------------------------------------------
@attendance_reports_bp.route("/reports/filters", methods=["GET"])
@require_feature("reports", "report_detailed", "report_payroll", "lecture_wise_reports")
@require_auth()
def get_report_filters():
    vendor_id = g.vendor_id

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    # ---- vendor meta ----
    c.execute("SELECT company_name, registration_config FROM vendors WHERE id = ?", (vendor_id,))
    vendor_row = c.fetchone()
    vendor_name = vendor_row['company_name'] if vendor_row else ''
    raw_reg = vendor_row['registration_config'] if vendor_row else None
    
    # Registration configuration and bulk-upload fields are the only authorities
    # for report filter visibility. The data itself supplies option values.
    hydrated_registration = []
    if raw_reg:
        try:
            config_data = json.loads(raw_reg) if isinstance(raw_reg, str) else raw_reg
            from services.config_utils import hydrate_registration_config
            hydrated_registration = hydrate_registration_config(vendor_id, config_data, conn=conn)
        except Exception:
            logger.exception("Unable to read report registration configuration for vendor %s", vendor_id)

    bulk_fields = []
    try:
        c.execute("SELECT fields FROM bulk_attendance_config WHERE vendor_id = ?", (vendor_id,))
        bulk_row = c.fetchone()
        if bulk_row:
            bulk_fields = parse_json_list(bulk_row['fields'])
    except Exception:
        logger.exception("Unable to read bulk report fields for vendor %s", vendor_id)
    visible_standard_filters, standard_filter_labels, enabled_dynamic_fields = merge_filter_configuration(
        hydrated_registration, bulk_fields,
    )

    # ---- collect active request-level filters for cascading ----
    req_standard = {key: request.args.get(key, '') for key in STANDARD_FILTERS}
    req_standard['person_id'] = request.args.get('person_id', '').strip()
    req_dyn   = _parse_dynamic_args()

    # ---- fetch all faces for this vendor ----
    c.execute(
        """SELECT f.id, f.name, f.display_id, f.department, f.designation, f.shift, f.phone, f.custom_data,
                  (SELECT su.role FROM system_users su
                   WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                   ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                   LIMIT 1) AS system_role
           FROM faces f WHERE f.vendor_id = ?""",
        (vendor_id,)
    )
    faces_raw = c.fetchall()
    faces, _wanted_type, _vertical = _scope_face_rows(
        c, vendor_id, faces_raw, request.args.get("person_type"),
    )
    c.execute("SELECT id, class_year, division, branch, label FROM classes WHERE vendor_id = ?", (vendor_id,))
    class_option_labels = {}
    for class_row in c.fetchall() or []:
        class_id = str(class_row[0])
        fallback_label = " - ".join(
            str(value).strip() for value in (class_row[1], class_row[2], class_row[3])
            if value not in (None, "")
        )
        class_option_labels[class_id] = str(class_row[4] or fallback_label or class_id)
    academic_facet_values = defaultdict(set)
    try:
        c.execute(
            """SELECT s.code, p.code, e.year_of_study, e.semester, e.division, e.roll_number
                 FROM student_enrollments e
                 JOIN academic_sessions s ON s.id = e.academic_session_id AND s.vendor_id = e.vendor_id
                 JOIN academic_programs p ON p.id = e.program_id AND p.vendor_id = e.vendor_id
                WHERE e.vendor_id = ?""",
            (vendor_id,),
        )
        academic_keys = (
            'academic_session', 'program_code', 'year_of_study',
            'semester', 'division', 'roll_number',
        )
        for enrollment_row in c.fetchall() or []:
            for index, key in enumerate(academic_keys):
                value = enrollment_row[index]
                if value not in (None, ''):
                    academic_facet_values[key].add(str(value))
    except Exception:
        logger.debug("Academic lifecycle facets are not available", exc_info=True)
    conn.close()

    standard_options = {}
    for key in STANDARD_FILTERS:
        candidates = [face for face in faces if face_matches(face, req_standard, req_dyn, exclude_standard=key)]
        standard_options[key] = sorted({str(face.get(key)).strip() for face in candidates if face.get(key)}) if visible_standard_filters[key] else []

    person_candidates = [
        face for face in faces
        if face_matches(face, req_standard, req_dyn, exclude_standard='person_id')
    ]
    people = [
        {
            'id': str(face.get('id')),
            'name': str(face.get('name') or '').strip(),
            'display_id': str(face.get('display_id') or '').strip(),
        }
        for face in sorted(
            person_candidates,
            key=lambda item: (str(item.get('name') or '').casefold(), str(item.get('id') or '')),
        )
        if face.get('id') is not None
    ]

    # ---- build dynamic filter option lists ----
    dynamic_filters = {}
    for field in enabled_dynamic_fields:
        fk, fl = field['key'], field['label']
        candidates = [face for face in faces if face_matches(face, req_standard, req_dyn, exclude_dynamic=fk)]
        unique_values = set()
        for f in candidates:
            unique_values.update(custom_filter_values(f['custom'], fk))
        normalized_filter_key = fk.strip().lower().replace(' ', '_').replace('-', '_')
        unique_values.update(academic_facet_values.get(normalized_filter_key, set()))
        # A configured option list defines ordering and allowed values, while
        # the current employee subset determines which values remain visible.
        options = facet_options(unique_values, field.get('options'))
        filter_config = {'label': fl, 'options': options}
        if normalized_filter_key in {'class', 'class_id', 'class_section'}:
            filter_config['option_labels'] = {
                value: class_option_labels.get(str(value), str(value)) for value in options
            }
        dynamic_filters[fk] = filter_config

    return jsonify({
        'vendor_name': vendor_name,
        'people': people,
        'departments': standard_options['department'],
        'designations': standard_options['designation'],
        'shifts': standard_options['shift'],
        'phones': standard_options['phone'],
        'visible_standard_filters': visible_standard_filters,
        'standard_filter_labels': standard_filter_labels,
        'dynamic_filters': dynamic_filters,
        'matching_employee_count': sum(
            1 for face in faces if face_matches(face, req_standard, req_dyn)
        ),
    })

@attendance_reports_bp.route("/reports/analytics", methods=["GET"])
@require_feature("reports", "report_detailed", "report_payroll", "lecture_wise_reports")
@require_auth()
@validate_request(PayrollReportRequest)
def get_analytics(valid_data: PayrollReportRequest):
    vendor_id = g.vendor_id
    late_enabled = vendor_has_feature(vendor_id, "late_mark")

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    # 1. Fetch Timetable
    timetable = []
    company_shifts = []
    c.execute("SELECT live_timetable, shifts, working_hours FROM companies WHERE vendor_id = ?", (vendor_id,))
    company_row = c.fetchone()
    if company_row and company_row['live_timetable']:
        try: timetable = json.loads(company_row['live_timetable'])
        except (json.JSONDecodeError, ValueError): pass
    if company_row:
        company_shifts = parse_shift_list(company_row['shifts'])
    analytics_working_hours = float(company_row['working_hours'] or 8.0) if company_row else 8.0

    # Default dashboard ranges end on the active operational day, not at the
    # calendar date boundary. If any configured overnight shift still belongs
    # to yesterday, keep the seven-day trend on yesterday until that shift's
    # next start boundary. Explicit report dates remain untouched.
    configured_policies = [
        choose_shift_policy([shift])
        for shift in company_shifts
        if shift.get("active", shift.get("is_active", True)) is not False
    ] or [choose_shift_policy(company_shifts)]
    operational_end = min(current_attendance_date(policy) for policy in configured_policies)
    end_date = valid_data.end_date or operational_end.isoformat()
    start_date = valid_data.start_date or (operational_end - timedelta(days=6)).isoformat()

    filter_cache_part = json.dumps(sorted(request.args.items()), separators=(",", ":"))
    cache_key = f"vendor:{vendor_id}:analytics:{start_date}:{end_date}:{valid_data.person_type or 'default'}:{filter_cache_part}"
    no_cache = request.headers.get("Cache-Control") in ("no-cache", "max-age=0") or request.args.get("nocache") == "1"
    if not no_cache:
        cached = cache_get(cache_key)
        if cached:
            conn.close()
            return jsonify(cached)

    # 2. Fetch all faces, then separate faculty from students.
    #    Faculty upload creates face records too, so we must exclude them from
    #    the student attendance denominator (absent/present calculations).
    c.execute("""SELECT f.id, f.name, f.department, f.designation, f.shift, f.custom_data,
                        (SELECT su.role FROM system_users su
                         WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                         ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                         LIMIT 1) AS system_role
                 FROM faces f WHERE f.vendor_id = ?""", (vendor_id,))
    face_rows = c.fetchall() or []
    vertical = vendor_vertical(c, vendor_id)
    wanted_type = requested_person_type(valid_data.person_type, vertical)
    standard_filters, dynamic_filters = _active_report_filters()
    enrollment_by_person = {}
    academic_people = set()
    try:
        c.execute(
            "SELECT DISTINCT person_id FROM student_enrollments WHERE vendor_id = ?",
            (vendor_id,),
        )
        academic_people = {int(row[0]) for row in (c.fetchall() or [])}
        c.execute(
            """SELECT e.person_id, e.class_id, e.year_of_study, e.semester, e.division,
                      e.roll_number, s.code AS session_code, p.code AS program_code
                 FROM student_enrollments e
                 JOIN academic_sessions s ON s.id = e.academic_session_id AND s.vendor_id = e.vendor_id
                 JOIN academic_programs p ON p.id = e.program_id AND p.vendor_id = e.vendor_id
                WHERE e.vendor_id = ? AND e.effective_from <= ?
                  AND (e.effective_to IS NULL OR e.effective_to >= ?)
                ORDER BY e.effective_from DESC, e.id DESC""",
            (vendor_id, end_date, start_date),
        )
        for enrollment in c.fetchall() or []:
            person_id = int(enrollment[0])
            if person_id not in enrollment_by_person:
                enrollment_by_person[person_id] = enrollment
    except Exception:
        logger.debug("Academic roster snapshots are not available", exc_info=True)
    all_faces = {}
    for row in face_rows:
        info = dict(row)
        info['person_type'] = person_type_for(
            info.get('custom_data'), info.get('system_role'), vertical,
        )
        custom = parse_custom_data(info.get('custom_data'))
        enrollment = enrollment_by_person.get(int(info['id']))
        if enrollment:
            custom.update({
                'class_id': str(enrollment[1]) if enrollment[1] is not None else '',
                'class_year': str(enrollment[2]),
                'year_of_study': enrollment[2],
                'semester': enrollment[3],
                'division': enrollment[4],
                'roll_number': enrollment[5],
                'academic_session': enrollment[6],
                'branch': enrollment[7],
                'program_code': enrollment[7],
            })
        info['custom'] = custom
        all_faces[info['id']] = info

    total_faculty = sum(1 for info in all_faces.values() if info['person_type'] == 'faculty')
    total_students = sum(1 for info in all_faces.values() if info['person_type'] == 'student')
    persons = {
        pid: info for pid, info in all_faces.items()
        if not wanted_type or info['person_type'] == wanted_type
    }
    persons = {
        pid: info for pid, info in persons.items()
        if (pid not in academic_people or pid in enrollment_by_person)
        and face_matches(info, standard_filters, dynamic_filters)
    }
    
    # 3. Fetch Attendance
    try:
        s_dt = datetime.strptime(start_date, '%Y-%m-%d')
        e_dt = datetime.strptime(end_date, '%Y-%m-%d')
    except ValueError:
        conn.close(); return jsonify({"error": "Invalid date format"}), 400

    fetch_end = (e_dt + timedelta(days=2)).strftime('%Y-%m-%d')
    # Skip captured_image BLOB for analytics - only timestamps/status/IDs are needed.
    is_pg_analytics = getattr(conn, "_is_pg", False)
    if is_pg_analytics:
        query = """SELECT id, person_id, name, timestamp, status, activity, is_late, device_id, vendor_id, attendance_date, class_year, division, branch, subject, lecture_id FROM attendance WHERE timestamp >= %s AND timestamp < %s AND vendor_id = %s ORDER BY timestamp ASC"""
    else:
        query = """SELECT id, person_id, name, timestamp, status, activity, is_late, device_id, vendor_id, attendance_date, class_year, division, branch, subject, lecture_id FROM attendance WHERE timestamp >= ? AND timestamp < ? AND vendor_id = ? ORDER BY timestamp ASC"""
    c.execute(query, (f"{start_date} 00:00:00", f"{fetch_end} 00:00:00", vendor_id))
    rows = c.fetchall()


    user_records = defaultdict(list)
    for row in rows:
        record = dict(row) if hasattr(row, 'keys') else dict(zip([d[0] for d in c.description], row))
        pid = record.get('person_id')
        if pid: user_records[pid].append(record)
        
    # Analysis
    daily_stats = defaultdict(lambda: {"present": 0, "late": 0, "undertime": 0, "overtime": 0})
    shift_daily_stats = defaultdict(
        lambda: defaultdict(lambda: {"present": 0, "late": 0})
    )
    current_shift_stats = {}
    person_stats = {}
    
    total_days = (e_dt - s_dt).days + 1
    all_dates = [(s_dt + timedelta(days=x)).strftime('%Y-%m-%d') for x in range(total_days)]
    for pid, person_info in persons.items():
        records = user_records.get(pid) or user_records.get(int(pid) if str(pid).isdigit() else pid) or user_records.get(str(pid)) or []
        p_total_hours = 0
        p_present_days = 0
        p_late_count = 0
        
        shift_policy = choose_shift_policy(company_shifts, person_info.get('shift'))
        # Group records by assigned shift day, not calendar date.
        p_date_records = defaultdict(list)
        p_all_date_records = defaultdict(list)
        for r in records:
            timestamp = parse_db_datetime(r['timestamp'])
            if timestamp:
                attendance_day = shift_policy.attendance_date(timestamp).isoformat()
                p_all_date_records[attendance_day].append(r)
                if start_date <= attendance_day <= end_date:
                    p_date_records[attendance_day].append(r)

        # Live dashboard figures follow each employee's assigned shift day.
        # For a 06:00-05:59 shift, 03:00 still belongs to yesterday even though
        # the calendar date has changed.
        current_day = current_attendance_date(shift_policy).isoformat()
        shift_key = "|".join((
            str(shift_policy.shift_id or ""),
            shift_policy.name.casefold(),
            shift_policy.start_time,
            shift_policy.end_time,
            shift_policy.timezone,
        ))
        live_shift = current_shift_stats.setdefault(shift_key, {
            "key": shift_key,
            "id": shift_policy.shift_id,
            "name": shift_policy.name,
            "start_time": shift_policy.start_time,
            "end_time": shift_policy.end_time,
            "timezone": shift_policy.timezone,
            "is_cross_midnight": shift_policy.is_cross_midnight,
            "operational_date": current_day,
            "total": 0,
            "present": 0,
            "absent": 0,
            "late": 0,
            "checked_out": 0,
        })
        live_shift["total"] += 1
        current_records = p_all_date_records.get(current_day, [])
        if current_records:
            live_shift["present"] += 1
            if late_enabled and any(r.get('is_late') == 1 for r in current_records):
                live_shift["late"] += 1
            latest_status = str(current_records[-1].get("status") or "").strip().upper().replace(" ", "_")
            if latest_status in {"CHECK_OUT", "OUT"}:
                live_shift["checked_out"] += 1
            
        for d_str in all_dates:
            d_records = p_date_records.get(d_str, [])
            if not d_records: continue
            
            stats = calculate_daily_hours(
                d_records, timetable, date_str=d_str, shift_policy=shift_policy,
                working_hours=scheduled_payable_hours(shift_policy, analytics_working_hours),
            )
            p_total_hours += stats['total_hours']
            p_present_days += 1
            
            # Check if late in any session of the day
            is_late_day = late_enabled and any(r.get('is_late') == 1 for r in d_records)
            if is_late_day: p_late_count += 1
            
            # Update daily global stats
            daily_stats[d_str]["present"] += 1
            if is_late_day: daily_stats[d_str]["late"] += 1
            shift_daily_stats[shift_key][d_str]["present"] += 1
            if is_late_day:
                shift_daily_stats[shift_key][d_str]["late"] += 1
            
        person_stats[pid] = {
            "name": person_info['name'],
            "department": person_info['department'],
            "shift": person_info.get('shift'),
            "total_hours": round(p_total_hours, 2),
            "present_days": p_present_days,
            "late_count": p_late_count,
            "attendance_rate": round((p_present_days / total_days) * 100, 1) if total_days > 0 else 0
        }
    
    shift_summary = []
    for shift in current_shift_stats.values():
        shift["absent"] = max(0, shift["total"] - shift["present"])
        shift_summary.append(shift)
    shift_summary.sort(key=lambda item: (item["start_time"], item["name"].casefold()))

    total_persons = len(persons)
    present_today = sum(item["present"] for item in shift_summary)
    late_today = sum(item["late"] for item in shift_summary)
    absent_today = max(0, total_persons - present_today)
    on_time_today = max(0, present_today - late_today)

    pie_data = [
        {"name": "On Time", "value": on_time_today},
        {"name": "Late", "value": late_today},
        {"name": "Absent", "value": absent_today}
    ]

    bar_data = []
    for d_str in all_dates:
        p = daily_stats[d_str]["present"]
        l = daily_stats[d_str]["late"]
        a = max(0, len(persons) - p)
        try:
            d_name = datetime.strptime(d_str, '%Y-%m-%d').strftime('%a')
        except (ValueError, TypeError):
            d_name = d_str
        bar_data.append({
            "name": d_name, "date": d_str, "present": p, "absent": a, "late": l, "total": len(persons)
        })

    # Each shift carries the same compact seven-day series used by the main
    # chart. The dashboard can switch views instantly without issuing another
    # tenant query or accepting a client-provided SQL filter.
    for shift in shift_summary:
        per_day = shift_daily_stats[shift["key"]]
        shift["bar_data"] = []
        for d_str in all_dates:
            present = per_day[d_str]["present"]
            late = per_day[d_str]["late"]
            try:
                day_name = datetime.strptime(d_str, '%Y-%m-%d').strftime('%a')
            except (ValueError, TypeError):
                day_name = d_str
            shift["bar_data"].append({
                "name": day_name,
                "date": d_str,
                "present": present,
                "absent": max(0, shift["total"] - present),
                "late": late,
                "total": shift["total"],
            })

    overdue_leaves_count = 0
    pending_leaves_count = 0
    approved_leaves_count = 0
    rejected_leaves_count = 0
    try:
        is_pg = getattr(conn, "_is_pg", False)
        today_iso = date.today().isoformat()
        if is_pg:
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = %s AND final_status = 'pending'", (vendor_id,))
            pending_leaves_count = c.fetchone()[0] or 0
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = %s AND final_status = 'approved'", (vendor_id,))
            approved_leaves_count = c.fetchone()[0] or 0
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = %s AND final_status = 'rejected'", (vendor_id,))
            rejected_leaves_count = c.fetchone()[0] or 0
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = %s AND final_status = 'approved' AND end_date < %s", (vendor_id, today_iso))
            overdue_leaves_count = c.fetchone()[0] or 0
        else:
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = ? AND final_status = 'pending'", (vendor_id,))
            pending_leaves_count = c.fetchone()[0] or 0
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = ? AND final_status = 'approved'", (vendor_id,))
            approved_leaves_count = c.fetchone()[0] or 0
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = ? AND final_status = 'rejected'", (vendor_id,))
            rejected_leaves_count = c.fetchone()[0] or 0
            c.execute("SELECT COUNT(*) FROM leave_requests WHERE vendor_id = ? AND final_status = 'approved' AND end_date < ?", (vendor_id, today_iso))
            overdue_leaves_count = c.fetchone()[0] or 0
    except Exception:
        pass
    finally:
        conn.close()
    result = {
        "daily_stats": daily_stats,
        "person_stats": person_stats,
        "bar_data": bar_data,
        "pie_data": pie_data,
        "dept_data": [],
        "summary": {
            # ``total_users`` is the active report population. Keep the two
            # explicit counters as an all-school breakdown for the UI.
            "total_users": total_persons,
            "total_students": total_students,
            "total_faculty": total_faculty,
            "person_type": wanted_type,
            "present_today": present_today,
            "absent_today": absent_today,   # based on students only
            "late_today": late_today,
            "shift_summary": shift_summary,
            "attendance_scope": "current_shift",
            "inside_today": present_today,
            "outside_today": absent_today,
            "overdue_leaves_count": overdue_leaves_count,
            "pending_leaves_count": pending_leaves_count,
            "approved_leaves_count": approved_leaves_count,
            "rejected_leaves_count": rejected_leaves_count,
            "avg_attendance": round(sum(p['attendance_rate'] for p in person_stats.values()) / len(person_stats), 1) if person_stats else 0
        }
    }
    cache_set(cache_key, result, 300)
    return jsonify(result)

def _attendance_export_rows(vendor_id, start_date, end_date, person_type=None):
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("Dates must use YYYY-MM-DD format") from exc
    if start > end:
        raise ValueError("start_date must be on or before end_date")

    standard_filters, dynamic_filters = _active_report_filters()
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    try:
        query = """
            SELECT a.name, a.timestamp, a.status, a.activity, a.is_late,
                   a.device_id, f.id AS person_id, f.display_id,
                   f.department, f.designation,
                   f.shift, f.phone, f.custom_data,
                   a.enrollment_id, a.class_year AS attendance_year,
                   a.division AS attendance_division, a.branch AS attendance_program,
                   a.semester AS attendance_semester,
                   s.code AS attendance_session_code,
                   p.code AS attendance_program_code,
                   (SELECT su.role FROM system_users su
                    WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                    ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                    LIMIT 1) AS system_role
            FROM attendance a
            LEFT JOIN faces f ON a.person_id = f.id AND a.vendor_id = f.vendor_id
            LEFT JOIN academic_sessions s ON s.id = a.academic_session_id AND s.vendor_id = a.vendor_id
            LEFT JOIN academic_programs p ON p.id = a.program_id AND p.vendor_id = a.vendor_id
            WHERE a.timestamp >= ? AND a.timestamp < ? AND a.vendor_id = ?
        """
        params = [
            f"{start_date} 00:00:00",
            f"{(end + timedelta(days=1)).isoformat()} 00:00:00",
            vendor_id,
        ]
        for key in STANDARD_FILTERS:
            value = standard_filters.get(key)
            if value:
                query += f" AND f.{key} = ?"
                params.append(value)
        query += " ORDER BY a.timestamp ASC"
        cursor.execute(query, params)
        rows = cursor.fetchall() or []
        vertical = vendor_vertical(cursor, vendor_id)
        wanted_type = requested_person_type(person_type, vertical)

        parsed_rows = []
        custom_keys = []
        for source in rows:
            row = dict(source)
            custom = parse_custom_data(row.pop("custom_data", None))
            system_role = row.pop("system_role", None)
            snapshot_program_code = row.pop("attendance_program_code", None)
            snapshot_program_name = row.pop("attendance_program", None)
            historical_scope = {
                "academic_session": row.pop("attendance_session_code", None),
                "program_code": snapshot_program_code or snapshot_program_name,
                "year_of_study": row.pop("attendance_year", None),
                "semester": row.pop("attendance_semester", None),
                "division": row.pop("attendance_division", None),
            }
            for key, value in historical_scope.items():
                if value not in (None, ""):
                    custom[key] = value
            resolved_type = person_type_for(custom, system_role, vertical)
            if wanted_type and resolved_type != wanted_type:
                continue
            face = {**row, "custom": custom}
            if not face_matches(face, standard_filters, dynamic_filters):
                continue
            for key in custom:
                if key not in custom_keys:
                    custom_keys.append(key)
            row["custom"] = custom
            parsed_rows.append(row)
    finally:
        conn.close()

    headers = [
        "Employee ID", "Employee Name", "Attendance Date", "Scan Time",
        "Status", "Activity", "Device", "Late", "Department",
        "Designation", "Shift", "Phone",
    ] + [key.replace("_", " ").title() for key in custom_keys]
    output_rows = []
    for row in parsed_rows:
        timestamp = parse_db_datetime(row.get("timestamp"))
        output_rows.append([spreadsheet_safe_value(value) for value in [
            row.get("display_id") or row.get("person_id") or "",
            row.get("name") or "",
            timestamp.strftime("%Y-%m-%d") if timestamp else "",
            timestamp.strftime("%H:%M:%S") if timestamp else "",
            row.get("status") or "",
            row.get("activity") or "",
            row.get("device_id") or "",
            "Yes" if row.get("is_late") else "No",
            row.get("department") or "",
            row.get("designation") or "",
            row.get("shift") or "",
            row.get("phone") or "",
            *[row["custom"].get(key, "") for key in custom_keys],
        ]])
    return headers, output_rows


@attendance_reports_bp.route("/reports/export", methods=["GET"])
@require_feature("reports", "report_detailed", "report_payroll", "lecture_wise_reports")
@require_auth()
@validate_request(PayrollReportRequest)
def export_attendance(valid_data: PayrollReportRequest):
    try:
        headers, rows = _attendance_export_rows(
            g.vendor_id, valid_data.start_date, valid_data.end_date, valid_data.person_type,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return output.getvalue(), 200, {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": (
            f"attachment; filename=attendance_detail_{valid_data.start_date}_{valid_data.end_date}.csv"
        ),
    }


@attendance_reports_bp.route("/reports/export-excel", methods=["GET"])
@require_feature("reports", "report_detailed", "report_payroll", "lecture_wise_reports")
@require_auth()
@validate_request(PayrollReportRequest)
def export_attendance_excel(valid_data: PayrollReportRequest):
    try:
        headers, rows = _attendance_export_rows(
            g.vendor_id, valid_data.start_date, valid_data.end_date, valid_data.person_type,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Attendance Detail"
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2563EB")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in rows:
        sheet.append(row)
    for column in range(1, len(headers) + 1):
        letter = sheet.cell(1, column).column_letter
        max_length = max(
            len(str(sheet.cell(row, column).value or ""))
            for row in range(1, sheet.max_row + 1)
        )
        sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 32)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.sheet_view.showGridLines = False

    out = io.BytesIO()
    workbook.save(out)
    out.seek(0)
    return send_file(
        out,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=(
            f"attendance_detail_{valid_data.start_date}_{valid_data.end_date}.xlsx"
        ),
    )


def _payroll_report_response(valid_data: PayrollReportRequest, include_images=None):
    vendor_id = g.vendor_id
    if include_images is None:
        include_images = str(request.args.get("include_images", "true")).strip().lower() not in {
            "0", "false", "no", "off"
        }
    standard_filters, dynamic_filters = _active_report_filters()

    start_date = valid_data.start_date
    end_date = valid_data.end_date
    try:
        requested_start = date.fromisoformat(start_date)
        requested_end = date.fromisoformat(end_date)
    except (TypeError, ValueError):
        return jsonify({"error": "Dates must use YYYY-MM-DD format"}), 400
    if requested_start > requested_end:
        return jsonify({"error": "start_date must be on or before end_date"}), 400
        
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    # 1. Fetch Timetable and Working Hours
    c.execute("SELECT name, live_timetable, working_hours, shifts FROM companies WHERE vendor_id = ?", (vendor_id,))
    company_row = c.fetchone()

    timetable = []
    company_working_hours = 8.0 # Default
    company_shifts = []
    if company_row:
        if company_row['live_timetable']:
            try: timetable = json.loads(company_row['live_timetable'])
            except (json.JSONDecodeError, ValueError): pass
        try:
            if company_row['working_hours']: company_working_hours = float(company_row['working_hours'])
        except (ValueError, TypeError): pass
        company_shifts = parse_shift_list(company_row['shifts'])

    late_enabled = vendor_has_feature(vendor_id, "late_mark")
    
    # 1. Incoming global percentages (Query params override stored settings)
    # Fetch stored settings first
    settings_keys = [
        'global_late_allowance', 
        'global_late_deduction',
        'global_pf_percentage',
        'global_esi_percentage',
        'global_gratuity_percentage',
        'global_gratuity_threshold_years',
        'global_timezone_offset',
        'missing_checkout_deduction_percent',
        'overtime_multiplier',
    ]
    try:
        # DB Factory handles the ? placeholder correctly for both PG and SQLite
        vendor_setting_keys = [f"{key}_vendor_{vendor_id}" for key in settings_keys]
        placeholders = ', '.join(['?'] * len(vendor_setting_keys))
        c.execute(f"SELECT key, value FROM system_settings WHERE key IN ({placeholders})", vendor_setting_keys)
        stored_settings = {
            row['key'].removesuffix(f"_vendor_{vendor_id}"): row['value']
            for row in c.fetchall()
        }
    except Exception:
        logger.warning("Failed to load system settings", exc_info=True)
        stored_settings = {}

    try:
        pf_pct = validate_statutory_percentage(
            request.args.get('pf_percentage', stored_settings.get('global_pf_percentage')),
            'pf_percentage', 12.0,
        )
        esi_pct = validate_statutory_percentage(
            request.args.get('esi_percentage', stored_settings.get('global_esi_percentage')),
            'esi_percentage', 0.75,
        )
        gratuity_pct = validate_statutory_percentage(
            request.args.get('gratuity_percentage', stored_settings.get('global_gratuity_percentage')),
            'gratuity_percentage', 4.81,
        )
        grat_years_threshold = validate_gratuity_threshold(
            stored_settings.get('global_gratuity_threshold_years'), 5,
        )
    except ValueError as exc:
        conn.close()
        return jsonify({'error': str(exc)}), 400
    try:
        overtime_multiplier = max(0.0, float(stored_settings.get('overtime_multiplier', 1.0)))
    except (TypeError, ValueError):
        overtime_multiplier = 1.0

    # 2. Fetch Persons
    try:
        fcols = get_table_columns(conn, "faces")
        payroll_fields = ["basic_salary", "hra", "conveyance", "special_allowance", "pf_enabled", "esi_enabled", "gratuity_enabled", "professional_tax", "joining_date"]
        extra = [col for col in (["late_allowance_days", "late_deduction_amount"] + payroll_fields) if col in fcols]
        extra_select = ", " + ", ".join(extra) if extra else ""
        image_select = "f.face_image" if include_images else "NULL AS face_image"
        c.execute(f"""SELECT f.id, f.name, f.daily_wage, f.department, f.designation, f.shift,
                             {image_select}, f.phone, f.display_id, f.custom_data,
                             CASE WHEN f.face_image IS NOT NULL AND f.face_image <> '' THEN 1 ELSE 0 END AS has_face_image,
                             (SELECT su.role FROM system_users su
                              WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                              ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                              LIMIT 1) AS system_role{extra_select}
                      FROM faces f WHERE f.vendor_id = ? ORDER BY f.id ASC""", (vendor_id,))
    except Exception:
        logger.debug("Extended faces columns unavailable, falling back to base columns", exc_info=True)
        image_select = "f.face_image" if include_images else "NULL AS face_image"
        c.execute(f"""SELECT f.id, f.name, f.daily_wage, f.department, f.designation, f.shift,
                            {image_select}, f.phone, f.custom_data,
                            CASE WHEN f.face_image IS NOT NULL AND f.face_image <> '' THEN 1 ELSE 0 END AS has_face_image,
                            (SELECT su.role FROM system_users su
                             WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                             ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                             LIMIT 1) AS system_role
                     FROM faces f WHERE f.vendor_id = ? ORDER BY f.id ASC""", (vendor_id,))
    
    person_rows = c.fetchall() or []
    vertical = vendor_vertical(c, vendor_id)
    wanted_type = requested_person_type(valid_data.person_type, vertical)
    persons = {}
    for row in person_rows:
        person = dict(row)
        person['custom'] = parse_custom_data(person.get('custom_data'))
        resolved_type = person_type_for(
            person.get('custom_data'), person.get('system_role'), vertical,
        )
        if wanted_type and resolved_type != wanted_type:
            continue
        if not face_matches(person, standard_filters, dynamic_filters):
            continue
        person['person_type'] = resolved_type
        persons[person['id']] = person

    image_versions = load_person_image_versions(conn, c, vendor_id, persons.keys())
    salary_versions_by_person = load_salary_versions(c, vendor_id, persons.keys())
    
    global_allowance = int(stored_settings.get('global_late_allowance', 7))
    global_deduction = float(stored_settings.get('global_late_deduction', 0.0))
    
    # 4. Fetch Attendance
    try:
        s_dt = datetime.strptime(start_date, '%Y-%m-%d') - timedelta(days=1)
        e_dt = datetime.strptime(end_date, '%Y-%m-%d') + timedelta(days=1)
    except ValueError:
        conn.close(); return jsonify({"error": "Invalid date format"}), 400

    # Keep timestamp bare so PostgreSQL can use idx_attendance_vendor_time.
    # The former date(timestamp) expression forced a scan of the vendor's
    # attendance history on every payroll refresh.
    range_start = s_dt.strftime('%Y-%m-%d 00:00:00')
    range_end_exclusive = (e_dt + timedelta(days=1)).strftime('%Y-%m-%d 00:00:00')
    query = """SELECT person_id, status, activity, timestamp, is_late
                 FROM attendance
                WHERE vendor_id = ? AND timestamp >= ? AND timestamp < ?
                ORDER BY timestamp ASC"""
    c.execute(query, (vendor_id, range_start, range_end_exclusive))
    rows = c.fetchall()
    
    user_records = defaultdict(list)
    for row in rows:
        pid = row.get('person_id')
        if pid: user_records[pid].append(dict(row))

    # Fetch list of advances for marking status later if needed (but here we just read)
    # The connection is still open.
        
    payroll_data = []
    # today_str = datetime.now().strftime('%Y-%m-%d') # Removed unused
    start_dt_req = requested_start
    end_dt_req = requested_end

    missing_deduction_pct = float(stored_settings.get('missing_checkout_deduction_percent', 50.0))

    # Load approved deductions once for the whole payroll. The old loop issued
    # one database query per employee.
    first_deduction_month = start_dt_req.strftime('%Y-%m')
    last_deduction_month = end_dt_req.strftime('%Y-%m')
    c.execute(
        """SELECT person_id, COALESCE(SUM(amount), 0)
             FROM advances
            WHERE vendor_id = ? AND deduction_month >= ? AND deduction_month <= ?
              AND status = 'approved'
            GROUP BY person_id""",
        (vendor_id, first_deduction_month, last_deduction_month),
    )
    advance_totals = {
        row[0]: float(row[1] or 0)
        for row in (c.fetchall() or [])
    }

    for pid, person_info in persons.items():
        total_seconds = 0.0
        present_dates = set()
        late_dates = set()
        shift_policy = choose_shift_policy(company_shifts, person_info.get('shift'))
        scheduled_hours = scheduled_payable_hours(shift_policy, company_working_hours)
        
        records = user_records.get(pid, [])
        stats = calculate_daily_hours(
            records,
            timetable,
            missing_checkout_deduction_percent=missing_deduction_pct,
            working_hours=scheduled_hours,
            shift_policy=shift_policy,
        )
        
        for r in records:
            if r.get('is_late') == 1:
                r_timestamp = parse_db_datetime(r['timestamp'])
                r_dt = shift_policy.attendance_date(r_timestamp) if r_timestamp else None
                if r_dt and start_dt_req <= r_dt <= end_dt_req:
                    late_dates.add(r_dt)
        
        late_marks_count = len(late_dates) if late_enabled else 0

        for session in stats.get('sessions', []):
            if session.get('start_ts'):
                try:
                    sess_start = datetime.fromisoformat(session['start_ts'])
                    sess_date = (
                        date.fromisoformat(session['attendance_date'])
                        if session.get('attendance_date')
                        else shift_policy.attendance_date(sess_start)
                    )
                    if start_dt_req <= sess_date <= end_dt_req and session.get('is_payable', False):
                        dur_sec = session.get('duration_seconds')
                        if dur_sec is None:
                            dur_sec = float(session.get('duration_mins', 0) or 0) * 60.0
                        total_seconds += float(dur_sec)
                        present_dates.add(sess_date)
                except (ValueError, TypeError): continue

        per_day_seconds = defaultdict(float)
        for session in stats.get('sessions', []):
            if not session.get('is_payable', False):
                continue
            try:
                attendance_day = date.fromisoformat(session['attendance_date'])
            except (KeyError, TypeError, ValueError):
                continue
            if start_dt_req <= attendance_day <= end_dt_req:
                per_day_seconds[attendance_day] += float(session.get('duration_seconds') or 0)
        total_hours = round(total_seconds / 3600.0, 2)
        current_salary_version = resolve_salary_version(
            salary_versions_by_person.get(pid, []), end_dt_req
        )
        daily_wage = (current_salary_version or person_info).get('daily_wage') or 0
        wage_result = calculate_versioned_shift_wage(
            salary_versions_by_person.get(pid, []),
            person_info,
            per_day_seconds,
            scheduled_hours,
            overtime_multiplier=overtime_multiplier,
        )
        regular_hours = wage_result['regular_hours']
        overtime_hours = wage_result['overtime_hours']
        base_cost = wage_result['gross_wage']
        
        active_config = current_salary_version or person_info
        allowance = active_config.get('late_allowance_days') if active_config.get('late_allowance_days') is not None else global_allowance
        deduction_amt = active_config.get('late_deduction_amount') if active_config.get('late_deduction_amount') is not None else global_deduction

        # Late penalties follow the version active on each operational shift day.
        total_deduction = 0.0
        for late_index, late_day in enumerate(sorted(late_dates), start=1):
            late_config = resolve_salary_version(
                salary_versions_by_person.get(pid, []), late_day
            ) or person_info
            day_allowance = late_config.get('late_allowance_days')
            if day_allowance is None:
                day_allowance = global_allowance
            day_deduction = late_config.get('late_deduction_amount')
            if day_deduction is None:
                day_deduction = global_deduction
            if late_index > int(day_allowance):
                total_deduction += float(day_deduction or 0)
        total_deduction = round(total_deduction, 2)
        
        # Determine Tenure (Years) for Gratuity Threshold
        tenure_years = 0
        if person_info.get('joining_date'):
            try:
                # Handling both string and date/datetime objects for robustness
                j_raw = person_info['joining_date']
                if isinstance(j_raw, str):
                    jdate = datetime.strptime(j_raw, '%Y-%m-%d').date()
                elif hasattr(j_raw, 'date'):
                    jdate = j_raw.date()
                else:
                    jdate = j_raw
                
                # Historical reports and finalized runs must not change merely
                # because they are opened on a later date.
                tenure_years = max(0, (end_dt_req - jdate).days / 365.25)
            except (ValueError, TypeError, AttributeError):
                pass
        
        # Calculate statutory components inside each effective salary version,
        # then add the immutable version results for the requested period.
        version_groups = wage_result.get('groups') or [{
            'config': active_config,
            'wage': {'gross_wage': base_cost},
        }]
        breakdown = {
            'components': {'basic': 0.0, 'hra': 0.0, 'conveyance': 0.0, 'special_allowance': 0.0},
            'deductions': {'pf': 0.0, 'esi': 0.0, 'pt': 0.0, 'total_statutory': 0.0},
            'provisions': {'gratuity': 0.0},
            'gross': 0.0,
            'net_before_advances': 0.0,
        }
        for group in version_groups:
            group_config = dict(group.get('config') or person_info)
            group_config['tenure_years'] = tenure_years
            group_breakdown = calculate_salary_breakdown(
                float(group.get('wage', {}).get('gross_wage') or 0),
                group_config,
                pf_percent=pf_pct,
                esi_percent=esi_pct,
                gratuity_percent=gratuity_pct,
                gratuity_threshold_years=grat_years_threshold,
            )
            for section in ('components', 'deductions', 'provisions'):
                for key, value in group_breakdown[section].items():
                    breakdown[section][key] = round(
                        float(breakdown[section].get(key) or 0) + float(value or 0), 2
                    )
            breakdown['gross'] = round(breakdown['gross'] + float(group_breakdown['gross'] or 0), 2)
            breakdown['net_before_advances'] = round(
                breakdown['net_before_advances'] + float(group_breakdown['net_before_advances'] or 0), 2
            )
        
        advance_total = advance_totals.get(pid, 0.0)
        
        final_payout = round(breakdown['net_before_advances'] - total_deduction - advance_total, 2)
        
        payroll_data.append({
            "person_id": pid,
            "display_id": person_info.get('display_id') or pid,
            "name": person_info.get('name'),
            "department": person_info.get('department'),
            "designation": person_info.get('designation'),
            "face_image": compact_image_data_url(person_info.get('face_image')),
            "image_url": _payroll_person_image_url(pid, image_versions.get(int(pid)))
                if person_info.get('has_face_image') else None,
            "phone": person_info.get('phone'),
            "daily_wage": daily_wage,
            "salary_version": current_salary_version.get('version_number') if current_salary_version else None,
            "salary_version_id": current_salary_version.get('id') if current_salary_version else None,
            "salary_version_ids_applied": wage_result.get('salary_version_ids', []),
            "salary_rates_applied": sorted({
                float((group.get('config') or {}).get('daily_wage') or 0)
                for group in (wage_result.get('groups') or [])
            }),
            "total_hours": round(total_hours, 2),
            "regular_hours": regular_hours,
            "overtime_hours": overtime_hours,
            "overtime_wage": wage_result['overtime_wage'],
            "scheduled_hours_per_day": round(scheduled_hours, 2),
            "shift": shift_policy.name,
            "total_hours_str": f"{int(total_seconds // 3600)}h {int((total_seconds % 3600) // 60)}m",
            "days_present": len(present_dates),
            "base_cost": base_cost,
            "late_marks_count": late_marks_count,
            "late_deduction": total_deduction,
            "advance_deduction": advance_total,
            "pf_enabled": active_config.get('pf_enabled', 0),
            "esi_enabled": active_config.get('esi_enabled', 0),
            "gratuity_enabled": active_config.get('gratuity_enabled', 0),
            "professional_tax": active_config.get('professional_tax', 0),
            "basic_salary": active_config.get('basic_salary', 0),
            "hra": active_config.get('hra', 0),
            "conveyance": active_config.get('conveyance', 0),
            "special_allowance": active_config.get('special_allowance', 0),
            "joining_date": person_info.get('joining_date'),
            "late_allowance_days": active_config.get('late_allowance_days'),
            "late_deduction_amount": active_config.get('late_deduction_amount'),
            "breakdown": breakdown,
            "final_payout": final_payout,
            "custom_data": json.loads(person_info.get('custom_data') or '{}') if isinstance(person_info.get('custom_data'), str) else person_info.get('custom_data')
        })
    
    response_payload = {
        "payroll": payroll_data,
        "report": {
            "company_name": company_row["name"] if company_row else None,
            "period_start": start_date,
            "period_end": end_date,
            "employee_count": len(payroll_data),
        },
        "global_settings": {
            "allowance": global_allowance, 
            "deduction": global_deduction, 
            "pf_percentage": pf_pct, 
            "esi_percentage": esi_pct, 
            "gratuity_percentage": gratuity_pct,
            "gratuity_threshold_years": grat_years_threshold,
            "overtime_multiplier": overtime_multiplier,
        }
    }

    if request.method == "POST":
        if g.user_role not in MANAGER_ROLES:
            conn.close()
            return jsonify({"error": "Finalizing payroll requires manager access"}), 403
        body = request.get_json(silent=True) or {}
        try:
            consume_reauth_token(
                c, vendor_id, g.username, body.get("reauth_token"), "payroll_finalize"
            )
        except ReauthenticationError as exc:
            conn.rollback()
            conn.close()
            return jsonify({"error": str(exc), "code": "REAUTHENTICATION_FAILED"}), 403

        c.execute(
            """SELECT id FROM payroll_runs
                 WHERE vendor_id = ? AND period_start = ? AND period_end = ?
                   AND status = 'FINALIZED' LIMIT 1""",
            (vendor_id, start_date, end_date),
        )
        existing_run = c.fetchone()
        if existing_run:
            conn.rollback()
            conn.close()
            return jsonify({
                "error": "This payroll period is already finalized",
                "code": "PAYROLL_ALREADY_FINALIZED",
                "run_id": existing_run["id"],
            }), 409

        try:
            c.execute(
                """INSERT INTO payroll_runs
                       (vendor_id, period_start, period_end, status, finalized_by, settings_json)
                   VALUES (?, ?, ?, 'FINALIZED', ?, ?)""",
                (
                    vendor_id, start_date, end_date, g.username,
                    json.dumps(response_payload["global_settings"], sort_keys=True),
                ),
            )
            run_id = c.lastrowid
            for item in payroll_data:
                statutory = float(item.get("breakdown", {}).get("deductions", {}).get("total_statutory") or 0)
                deductions = round(
                    statutory
                    + float(item.get("late_deduction") or 0)
                    + float(item.get("advance_deduction") or 0),
                    2,
                )
                calculation = dict(item)
                calculation.pop("face_image", None)
                calculation.pop("image_url", None)
                c.execute(
                    """INSERT INTO payroll_line_items (
                           payroll_run_id, vendor_id, person_id, salary_version_ids,
                           total_hours, regular_hours, overtime_hours, gross_pay,
                           deductions, net_payout, calculation_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id, vendor_id, item["person_id"],
                        json.dumps(item.get("salary_version_ids_applied") or []),
                        item.get("total_hours") or 0,
                        item.get("regular_hours") or 0,
                        item.get("overtime_hours") or 0,
                        item.get("breakdown", {}).get("gross") or item.get("base_cost") or 0,
                        deductions,
                        item.get("final_payout") or 0,
                        json.dumps(calculation, default=str, sort_keys=True),
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            logger.exception("Could not finalize payroll for vendor %s", vendor_id)
            return jsonify({"error": "Could not finalize payroll"}), 500

        conn.close()
        return jsonify({
            "success": True,
            "run_id": run_id,
            "status": "FINALIZED",
            "period_start": start_date,
            "period_end": end_date,
            "employee_count": len(payroll_data),
        }), 201

    conn.close()
    return jsonify(response_payload)


@attendance_reports_bp.route("/reports/payroll", methods=["GET"])
@attendance_reports_bp.route("/reports/payroll/finalize", methods=["POST"])
@require_feature("payroll", "report_payroll")
@require_auth()
@validate_request(PayrollReportRequest)
def get_payroll_report(valid_data: PayrollReportRequest):
    return _payroll_report_response(valid_data)

def _payroll_payload_for_export(start_date, end_date):
    if not start_date or not end_date:
        return None, (jsonify({"error": "start_date and end_date required"}), 400)
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError):
        return None, (jsonify({"error": "Dates must use YYYY-MM-DD format"}), 400)
    if start > end:
        return None, (jsonify({"error": "start_date must be on or before end_date"}), 400)

    result = _payroll_report_response(
        PayrollReportRequest(
            start_date=start_date,
            end_date=end_date,
            person_type=request.args.get("person_type"),
        ),
        include_images=False,
    )
    if isinstance(result, tuple):
        response = result[0]
        status = result[1] if len(result) > 1 else 500
    else:
        response = result
        status = getattr(response, "status_code", 200)
    payload = response.get_json(silent=True) if hasattr(response, "get_json") else None
    if status >= 400 or not isinstance(payload, dict):
        return None, (response, status)
    return payload, None


@attendance_reports_bp.route("/reports/payroll/export", methods=["GET"])
@attendance_reports_bp.route("/reports/payroll/export-daily", methods=["GET"])
@require_feature("payroll", "report_payroll")
@require_auth()
def export_payroll_summary():
    """Export one consolidated payroll row per employee for the selected period."""
    start_date = request.args.get("start_date")
    end_date = request.args.get("end_date")
    payload, error = _payroll_payload_for_export(start_date, end_date)
    if error:
        return error

    items = payload.get("payroll") or []
    headers = payroll_export_headers(items)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for item in items:
        writer.writerow(payroll_export_values(item, start_date, end_date, headers))

    return output.getvalue(), 200, {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": (
            f"attachment; filename=payroll_summary_{start_date}_{end_date}.csv"
        ),
    }


@attendance_reports_bp.route("/reports/payroll/export-excel", methods=["GET"])
@require_feature("payroll", "report_payroll")
@require_auth()
def export_payroll_excel():
    """Export a formatted period payroll workbook with one row per employee."""
    start_date = request.args.get("start_date")
    end_date = request.args.get("end_date")
    payload, error = _payroll_payload_for_export(start_date, end_date)
    if error:
        return error

    items = payload.get("payroll") or []
    headers = payroll_export_headers(items)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Payroll Summary"
    column_count = len(headers)
    company_name = (payload.get("report") or {}).get("company_name") or "Company"

    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=column_count)
    title = sheet.cell(1, 1, f"{company_name} - Payroll Summary")
    title.font = Font(size=16, bold=True, color="FFFFFF")
    title.fill = PatternFill("solid", fgColor="1E3A8A")
    title.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 28

    sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=column_count)
    period = sheet.cell(2, 1, f"Payroll period: {start_date} to {end_date}")
    period.font = Font(bold=True, color="334155")
    period.alignment = Alignment(horizontal="center")

    header_row = 4
    for column, label in enumerate(headers, start=1):
        cell = sheet.cell(header_row, column, label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2563EB")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.row_dimensions[header_row].height = 34

    for item in items:
        sheet.append(payroll_export_values(item, start_date, end_date, headers))

    first_data_row = header_row + 1
    last_data_row = max(sheet.max_row, first_data_row)
    for row in sheet.iter_rows(min_row=first_data_row, max_row=sheet.max_row):
        for cell in row:
            cell.alignment = Alignment(vertical="center")
        if row[0].row % 2 == 0:
            for cell in row:
                cell.fill = PatternFill("solid", fgColor="EFF6FF")

    decimal_headers = {"Hours Per Day", "Total Working Hours"}
    currency_headers = {
        "Daily Salary", "PF Deduction", "ESI Deduction", "Gratuity",
        "Approved Advance", "Total Deductions", "Net Payroll",
    }
    for column, label in enumerate(headers, start=1):
        if label not in decimal_headers | currency_headers:
            continue
        number_format = "0.00" if label in decimal_headers else '₹#,##0.00'
        for row in range(first_data_row, sheet.max_row + 1):
            sheet.cell(row, column).number_format = number_format

    widths = {
        "Employee Name": 24, "Shift": 16, "Start Date": 14, "End Date": 14,
        "Days Present": 14, "Hours Per Day": 16, "Total Working Hours": 20,
        "Daily Salary": 22, "PF Deduction": 16, "ESI Deduction": 16,
        "Gratuity": 15, "Approved Advance": 18, "Total Deductions": 18,
        "Net Payroll": 18,
    }
    for column, label in enumerate(headers, start=1):
        column_letter = sheet.cell(header_row, column).column_letter
        sheet.column_dimensions[column_letter].width = widths.get(label, 18)
    sheet.freeze_panes = f"A{first_data_row}"
    last_column = sheet.cell(header_row, column_count).column_letter
    sheet.auto_filter.ref = f"A{header_row}:{last_column}{last_data_row}"
    sheet.sheet_view.showGridLines = False

    out = io.BytesIO()
    workbook.save(out)
    out.seek(0)
    return send_file(
        out,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"payroll_summary_{start_date}_{end_date}.xlsx",
    )


@attendance_reports_bp.route("/reports/payroll/import", methods=["POST"])
@require_feature("payroll", "report_payroll")
@require_auth()
def import_payroll_adjustments():
    vendor_id = g.vendor_id
    if g.user_role not in MANAGER_ROLES:
        return jsonify({"error": "Importing payroll changes requires manager access"}), 403
    if 'file' not in request.files:
        return jsonify({"error":"CSV file required"}), 400
    f = request.files['file']
    conn = None
    try:
        content = f.read().decode('utf-8')
        reader = csv.DictReader(io.StringIO(content))
        conn = get_db_connection()
        c = conn.cursor()
        updates = []
        for row in reader:
            pid = row.get('person_id')
            if not pid: continue
            update = {"person_id": pid}
            try:
                if row.get('late_allowance_days') not in (None, ''):
                    update['late_allowance_days'] = int(row['late_allowance_days'])
                if row.get('late_deduction_amount') not in (None, ''):
                    update['late_deduction_amount'] = float(row['late_deduction_amount'])
            except (ValueError, TypeError):
                raise SalaryValidationError(f"Invalid payroll values for employee {pid}")
            if len(update) > 1:
                updates.append(update)
        changed = apply_salary_updates(
            conn,
            c,
            vendor_id=vendor_id,
            username=g.username,
            updates=updates,
            effective_from=request.form.get('effective_from') or date.today().isoformat(),
            reason=request.form.get('change_reason') or "Payroll CSV import",
            reauth_token=request.form.get('reauth_token'),
        )
        conn.commit()
        cache_delete_vendor_prefix(vendor_id)
        return jsonify({"success": True, "updated": len(changed), "changed": changed})
    except SalaryValidationError as exc:
        if conn: conn.rollback()
        return jsonify({"error": str(exc), "code": "INVALID_SALARY_CHANGE"}), 400
    except ReauthenticationError as exc:
        if conn: conn.rollback()
        return jsonify({"error": str(exc), "code": "REAUTHENTICATION_FAILED"}), 403
    except SalaryConflictError as exc:
        if conn: conn.rollback()
        return jsonify({"error": str(exc), "code": "SALARY_VERSION_CONFLICT"}), 409
    except Exception:
        if conn: conn.rollback()
        logger.exception("Could not import payroll adjustments for vendor %s", vendor_id)
        return jsonify({"error": "Could not import payroll adjustments"}), 500
    finally:
        if conn:
            conn.close()

