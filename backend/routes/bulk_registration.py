import json
import re
import uuid
import csv
import io
import pandas as pd
from flask import Blueprint, request, jsonify, g
from utils import (
    extract_student_number_from_custom_data,
    get_db_connection,
    log_audit,
    vendor_has_feature,
)
from db_factory import get_table_columns
from services.display_id_service import compact_vendor_display_ids
from services.auth_service import require_auth, hash_password, is_valid_login_email, normalize_login_email
from services.tenant_identity_service import (
    find_tenant_account_key,
    tenant_email_exists,
    tenant_username,
)
from services.person_scope_service import is_school_hostel, is_classroom, is_student_vertical, parse_custom_data
from services.spreadsheet_mapping_service import map_spreadsheet_headers
from services.spreadsheet_type_inference import inspect_spreadsheet_fields, clean_cell_value
from services.academic_lifecycle_service import (
    AcademicLifecycleError,
    enroll_student,
    ensure_academic_class,
    ensure_academic_tables,
    validate_enrollment_scope,
)
from services.academic_access_service import (
    branch_admin_can_access_student,
    class_in_academic_actor_scope,
    year_admin_has_active_scope,
)

bulk_registration_bp = Blueprint('bulk_registration_bp', __name__)
MAX_STUDENT_IMPORT_BYTES = 10 * 1024 * 1024


class RowSavepointRecoveryError(RuntimeError):
    """Raised when a failed import row cannot be isolated safely."""

def _requested_header_mapping():
    raw = request.form.get('header_mapping')
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None

def _requested_json_dict(key):
    raw = request.form.get(key)
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except (TypeError, ValueError):
        return {}


def _year_admin_scope_allowed(cursor, vendor_id, username, session_id, program_id, year_of_study):
    cursor.execute(
        """SELECT 1 FROM academic_admin_scopes
           WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
             AND academic_session_id = ? AND program_id = ?
             AND year_of_study = ? AND is_active = 1
           LIMIT 1""",
        (vendor_id, username, session_id, program_id, year_of_study),
    )
    return bool(cursor.fetchone())


def _faculty_provisioning_scope_error():
    """Apply the college hierarchy without imposing it on tuition vendors."""
    conn = get_db_connection()
    try:
        role = str(g.user_role or "").strip().lower()
        if role == "year_admin" and year_admin_has_active_scope(conn, g.vendor_id, g.username):
            return None
        cursor = conn.cursor()
        cursor.execute("SELECT vertical FROM vendors WHERE id = ?", (g.vendor_id,))
        row = cursor.fetchone()
        vertical = str((row[0] if row else "") or "").strip().lower()
        if vertical == "tuition_bulk_attendance" and role in {
            "super_admin", "vendor_admin", "admin", "owner",
        }:
            return None
        if role != "year_admin":
            return jsonify({"error": "Tuition Admin access is required to manage faculty"}), 403
        return jsonify({"error": "An active academic year scope is required to manage faculty"}), 403
    finally:
        conn.close()


def _validate_import_file(file):
    if (request.content_length or 0) > MAX_STUDENT_IMPORT_BYTES:
        return "Import files must be 10 MB or smaller"
    filename = str(file.filename or "")
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if extension not in {'csv', 'xls', 'xlsx'}:
        return "Only CSV and Excel files are supported"
    return None

@bulk_registration_bp.route("/bulk-registration/inspect-file", methods=["POST"])
@require_auth(roles=['super_admin', 'vendor_admin', 'owner', 'year_admin'])
def bulk_registration_inspect_file():
    vendor_id = g.vendor_id
    if not vendor_id:
        return jsonify({"error": "Select a business before inspecting file"}), 400
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files['file']
    filename = file.filename
    if not filename:
        return jsonify({"error": "No file selected"}), 400
    file_error = _validate_import_file(file)
    if file_error:
        return jsonify({"error": file_error}), 400

    ext = filename.split('.')[-1].lower()
    try:
        data = []
        if ext == 'csv':
            content = file.read().decode('utf-8-sig')
            reader = csv.DictReader(io.StringIO(content))
            data = [row for row in reader]
        elif ext in ['xls', 'xlsx']:
            df = pd.read_excel(file)
            df = df.where(pd.notnull(df), None)
            data = df.to_dict(orient='records')
        else:
            return jsonify({"error": f"Unsupported file extension: {ext}"}), 400

        if not data or not isinstance(data, list):
            return jsonify({"error": "File is empty or invalid format"}), 400
        headers = [str(k).strip() for k in data[0].keys() if str(k).strip()]
        if not headers:
            return jsonify({"error": "No columns found in file"}), 400

        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT vertical, registration_config FROM vendors WHERE id = ?", (vendor_id,))
        vendor_row = c.fetchone()
        conn.close()

        vendor_vertical = (
            (vendor_row['vertical'] if hasattr(vendor_row, 'keys') else vendor_row[0])
            if vendor_row else ''
        ) or ''
        school_student_flow = is_student_vertical(vendor_vertical)
        employee_record_flow = (
            not school_student_flow and vendor_vertical != 'bulk_attendance_attendx'
        )
        if g.user_role == 'year_admin' and not school_student_flow:
            return jsonify({"error": "Year Admin imports are available only for student records"}), 403

        mapping_result = map_spreadsheet_headers(
            headers, data, context="employee" if employee_record_flow else "student",
            vendor_id=vendor_id, username=getattr(g, 'username', '')
        )
        header_mapping = mapping_result.get('mapping', {})

        # Auto-match branch header if not mapped
        if 'branch' not in header_mapping:
            for h in headers:
                if str(h).strip().lower() in ('branch', 'stream', 'course'):
                    header_mapping['branch'] = h
                    break

        field_specs = inspect_spreadsheet_fields(headers, data, canonical_mapping=header_mapping)

        # Overlay saved registration_config so custom options, types, and mappings are remembered across edits
        try:
            raw_cfg = (vendor_row['registration_config'] if hasattr(vendor_row, 'keys') else vendor_row[1]) if vendor_row else None
            saved_config = json.loads(raw_cfg) if isinstance(raw_cfg, str) else (raw_cfg or [])
            if isinstance(saved_config, list):
                for spec in field_specs:
                    header_clean = str(spec.get('header') or '').strip().lower()
                    matched_reg = next(
                        (reg for reg in saved_config if str(reg.get('label') or '').strip().lower() == header_clean or str(reg.get('field') or '').strip().lower() == header_clean),
                        None
                    )
                    if matched_reg:
                        if matched_reg.get('type'):
                            spec['type'] = matched_reg['type']
                        if 'required' in matched_reg:
                            spec['required'] = bool(matched_reg['required'])
                        if matched_reg.get('options'):
                            existing_opts = [str(o).strip() for o in matched_reg['options'] if str(o).strip()]
                            spec['options'] = list(dict.fromkeys(existing_opts + (spec.get('options') or [])))
                        if matched_reg.get('field'):
                            spec['role'] = matched_reg['field']
                            header_mapping[matched_reg['field']] = spec['header']
        except Exception as overlay_err:
            logger.warning("Failed to overlay saved registration config: %s", overlay_err)

        return jsonify({
            "success": True,
            "filename": filename,
            "total_rows": len(data),
            "headers": headers,
            "fields": field_specs,
            "suggested_mapping": header_mapping,
            "flow": "employee" if employee_record_flow else "student"
        })
    except Exception as e:
        return jsonify({"error": f"Failed to inspect file: {str(e)}"}), 500

@bulk_registration_bp.route("/bulk-registration/upload", methods=["POST"])
@require_auth(roles=['super_admin', 'vendor_admin', 'owner', 'year_admin'])
def bulk_registration_upload():
    vendor_id = g.vendor_id
    if not vendor_id:
        return jsonify({"error": "Select a business before uploading"}), 400
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    
    file = request.files['file']
    filename = file.filename
    if not filename:
        return jsonify({"error": "No file selected"}), 400
    file_error = _validate_import_file(file)
    if file_error:
        return jsonify({"error": file_error}), 400

    ext = filename.split('.')[-1].lower()
    conn = None

    try:
        data = []
        if ext == 'csv':
            content = file.read().decode('utf-8-sig') # handle BOM
            reader = csv.DictReader(io.StringIO(content))
            data = [row for row in reader]
        elif ext in ['xls', 'xlsx']:
            df = pd.read_excel(file)
            # Convert NaN to None for JSON compatibility
            df = df.where(pd.notnull(df), None)
            data = df.to_dict(orient='records')
        else:
            return jsonify({"error": f"Unsupported file extension: {ext}"}), 400

        if not data or not isinstance(data, list):
            return jsonify({"error": "File is empty or invalid format"}), 400
        # Optional Class Scope from request (Class-Specific Upload)
        req_class_id = request.form.get('class_id')
        req_class_year = (request.form.get('academic_year') or request.form.get('selected_year') or '').strip() or None
        req_division = None
        req_branch = (request.form.get('branch') or request.form.get('selected_branch') or '').strip() or None
        req_academic_payload = None

        # Field types, options, and requirement mappings from user review
        requested_field_types = _requested_json_dict('field_types')
        requested_field_options = _requested_json_dict('field_options')
        requested_field_required = _requested_json_dict('field_required')

        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT vertical FROM vendors WHERE id = ?", (vendor_id,))
        vendor_row = c.fetchone()
        vendor_vertical = (
            (vendor_row['vertical'] if hasattr(vendor_row, 'keys') else vendor_row[0])
            if vendor_row else ''
        ) or ''
        school_student_flow = is_student_vertical(vendor_vertical)
        employee_record_flow = (
            not school_student_flow and vendor_vertical != 'bulk_attendance_attendx'
        )
        if g.user_role == 'year_admin' and not school_student_flow:
            return jsonify({"error": "Year Admin imports are available only for student records"}), 403

        headers = list(data[0].keys())
        mapping_result = map_spreadsheet_headers(
            headers, data, context="employee" if employee_record_flow else "student",
            manual_mapping=_requested_header_mapping(),
            vendor_id=vendor_id, username=getattr(g, 'username', ''),
        )
        header_mapping = mapping_result['mapping']
        name_key = header_mapping.get('name')
        phone_key = header_mapping.get('phone')
        email_key = header_mapping.get('email')
        id_key = header_mapping.get('person_id')
        excel_class_id_key = header_mapping.get('class_id')
        department_key = header_mapping.get('department')
        designation_key = header_mapping.get('designation')
        shift_key = header_mapping.get('shift')
        class_year_key = header_mapping.get('class_year')
        division_key = header_mapping.get('division')
        branch_key = header_mapping.get('branch')
        academic_session_key = header_mapping.get('academic_session')
        program_code_key = header_mapping.get('program_code')
        year_of_study_key = header_mapping.get('year_of_study')
        semester_key = header_mapping.get('semester')
        roll_number_key = header_mapping.get('roll_number')
        parent_name_key = header_mapping.get('parent_name')
        parent_phone_key = header_mapping.get('parent_phone')

        if not name_key:
            return jsonify({
                "error": "Could not safely identify the person name column.",
                "code": "HEADER_MAPPING_REQUIRED",
                "headers": [str(header) for header in headers],
                "suggested_mapping": {key: str(value) for key, value in header_mapping.items()},
            }), 400

        # Treat class metadata from the browser as untrusted. Resolve the class
        # exclusively inside the authenticated vendor before any preview/import
        # data is processed.
        if req_class_id:
            c.execute(
                """SELECT class_year, division, branch, academic_session_id, program_id,
                          year_of_study, semester, status
                   FROM classes WHERE id = ? AND vendor_id = ?""",
                (req_class_id, vendor_id),
            )
            class_row = c.fetchone()
            if not class_row:
                return jsonify({"error": "The selected class does not belong to this business"}), 400
            if g.user_role == 'year_admin' and not class_in_academic_actor_scope(
                conn, vendor_id, g.username, g.user_role, req_class_id,
            ):
                return jsonify({"error": "The selected class is outside your assigned academic year"}), 403
            if class_row[3] and str(class_row[7] or '').upper() != 'ACTIVE':
                return jsonify({"error": "The selected class is no longer active"}), 409
            req_class_year, req_division, req_branch = class_row[0], class_row[1], class_row[2]
            if class_row[3] and class_row[4]:
                req_academic_payload = {
                    "academic_session_id": class_row[3],
                    "program_id": class_row[4],
                    "year_of_study": class_row[5] or class_row[0],
                    "semester": class_row[6],
                    "division": class_row[1],
                }

        if vendor_vertical in ('hostel', 'tuition_bulk_attendance') and (req_branch or req_class_year):
            from services.hostel_branch_service import _branch_map, _parse_year_int
            if req_class_year:
                parsed_yr = _parse_year_int(req_class_year)
                if parsed_yr is None:
                    return jsonify({"error": "Selected Academic Year must be a number between 1 and 12"}), 400
                req_class_year = str(parsed_yr)
                if req_branch:
                    if vendor_vertical == 'hostel':
                        b_info = _branch_map(conn, vendor_id).get(req_branch.casefold())
                        if b_info and parsed_yr > int(b_info["duration_years"]):
                            return jsonify({
                                "error": f"Year {parsed_yr} exceeds {b_info['name']}'s configured duration ({b_info['duration_years']} years)"
                            }), 400
                    else:
                        from services.tuition_promotion_service import _programs_lookup
                        _, _, p_by_key = _programs_lookup(conn, vendor_id)
                        p_info = p_by_key.get(req_branch.casefold())
                        if p_info and parsed_yr > int(p_info.get("duration_years") or 1):
                            return jsonify({
                                "error": f"Year {parsed_yr} exceeds {p_info.get('name') or p_info.get('code')}'s configured duration ({p_info['duration_years']} years)"
                            }), 400

        # Persist the uploaded identity under the business-appropriate key.
        # The legacy unsplit AttendX vertical retains its shared number key.
        if vendor_vertical == 'bulk_attendance_attendx':
            person_id_custom_key = 'student_number'
        elif school_student_flow:
            person_id_custom_key = 'student_id'
        else:
            person_id_custom_key = 'employee_id'

        mixed_academic_columns = bool(
            academic_session_key
            and (program_code_key or branch_key)
            and (year_of_study_key or class_year_key)
            and division_key
        )
        academic_lifecycle_requested = bool(req_academic_payload or mixed_academic_columns)
        if is_classroom(vendor_vertical) and not req_class_id and not excel_class_id_key and not mixed_academic_columns:
            return jsonify({
                "error": (
                    "Class allocation is required. Select a class, include class_id, or include "
                    "academic_session, program_code, year_of_study and division columns."
                )
            }), 400
        if academic_lifecycle_requested and not id_key:
            return jsonify({
                "error": "Admission number is required for academic imports so students can be promoted without duplicate face records.",
                "code": "ADMISSION_NUMBER_REQUIRED",
            }), 400

        if academic_lifecycle_requested:
            ensure_academic_tables(conn)

        student_by_identifier = {}
        existing_custom_by_person = {}
        if not employee_record_flow:
            c.execute("SELECT id, custom_data FROM faces WHERE vendor_id = ?", (vendor_id,))
            for existing_row in c.fetchall() or []:
                existing_id = existing_row[0]
                existing_custom = parse_custom_data(existing_row[1])
                existing_custom_by_person[int(existing_id)] = existing_custom
                identifier = extract_student_number_from_custom_data(existing_custom)
                if identifier:
                    student_by_identifier[str(identifier).strip().casefold()] = int(existing_id)

        # Get features for automated login creation ("Inking")
        c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
        s_row = c.fetchone()
        features = json.loads(s_row[0] or '[]') if s_row else []
        inking_enabled = 'leave_management' in features or 'mobile_app' in features

        hostel_branches = {}

        def remember_hostel_branch(value):
            cleaned = str(value or '').strip()
            if cleaned:
                # Deduplicate without changing the spelling supplied by the
                # configuration or spreadsheet (for example, keep "CSE").
                hostel_branches.setdefault(cleaned.casefold(), cleaned)

        if vendor_vertical == 'hostel':
            c.execute("SELECT DISTINCT branch FROM classes WHERE vendor_id = ? AND branch IS NOT NULL AND branch <> ''", (vendor_id,))
            for br in c.fetchall() or []:
                remember_hostel_branch(br[0])
            c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
            v_dept_row = c.fetchone()
            if v_dept_row and v_dept_row[0]:
                try:
                    d_list = json.loads(v_dept_row[0]) if isinstance(v_dept_row[0], str) else v_dept_row[0]
                    for d in d_list:
                        remember_hostel_branch(d)
                except Exception:
                    pass
            for opts in (requested_field_options or {}).values():
                if isinstance(opts, list):
                    for o in opts:
                        remember_hostel_branch(o)

        success_count = 0
        created_count = 0
        updated_count = 0
        enrollment_created_count = 0
        enrollment_updated_count = 0
        unchanged_count = 0
        skipped_count = 0
        errors = []
        observed_scope_fields = set()

        # Track existing dynamic fields for bulk_attendance_config
        c.execute("SELECT fields FROM bulk_attendance_config WHERE vendor_id = ?", (vendor_id,))
        bulk_row = c.fetchone()
        
        # Check if 0 users remain, then clear config to start fresh
        c.execute("SELECT COUNT(*) FROM faces WHERE vendor_id = ?", (vendor_id,))
        if c.fetchone()[0] == 0:
            existing_fields = []
        else:
            existing_fields = json.loads(bulk_row[0] or '[]') if bulk_row else []
        for row_idx, row in enumerate(data):
            savepoint_name = f"bulk_import_row_{row_idx}"
            c.execute(f"SAVEPOINT {savepoint_name}")
            row_error = None
            row_enrollment_result = None
            row_completed = False
            release_savepoint = True
            try:
                name = str(row.get(name_key) or "").strip()
                if not name:
                    skipped_count += 1
                    continue

                stable_identifier = str(row.get(id_key) or '').strip() if id_key else ''
                if academic_lifecycle_requested and not stable_identifier:
                    errors.append(f"Row {row_idx + 2}: admission number is required")
                    skipped_count += 1
                    continue
                identifier_key = stable_identifier.casefold() if stable_identifier else ''
                existing_person_id = student_by_identifier.get(identifier_key) if identifier_key else None
                if g.user_role == 'year_admin' and existing_person_id is not None and not branch_admin_can_access_student(
                    conn, vendor_id, g.username, existing_person_id, g.user_role,
                ):
                    errors.append(f"Row {row_idx + 2}: admission number belongs to a student outside your assigned academic year")
                    skipped_count += 1
                    continue

                row_class_id = req_class_id
                row_class_year = req_class_year or (str(row.get(class_year_key) or '').strip() if class_year_key else None)
                row_division = req_division or (str(row.get(division_key) or '').strip() if division_key else None)
                row_branch = req_branch or (str(row.get(branch_key) or '').strip() if branch_key else None)
                if not row_branch:
                    for fb_key in [program_code_key, department_key, 'branch', 'Branch', 'BRANCH', 'department', 'Department']:
                        if fb_key and row.get(fb_key):
                            row_branch = str(row.get(fb_key)).strip()
                            break

                if vendor_vertical == 'hostel':
                    if not row_branch or not str(row_branch).strip():
                        errors.append(f"Row {row_idx + 2}: Branch is mandatory for hostel resident registration")
                        skipped_count += 1
                        continue
                    remember_hostel_branch(row_branch)
                row_academic_payload = dict(req_academic_payload) if req_academic_payload else None
                if not row_class_id and excel_class_id_key:
                    row_class_id = str(row.get(excel_class_id_key) or '').strip()
                    if row_class_id:
                        c.execute(
                            """SELECT class_year, division, branch, academic_session_id, program_id,
                                      year_of_study, semester, status
                               FROM classes WHERE id = ? AND vendor_id = ?""",
                            (row_class_id, vendor_id),
                        )
                        row_class = c.fetchone()
                        if not row_class:
                            errors.append(f"Row {row_idx + 2}: class_id does not belong to this business")
                            skipped_count += 1
                            continue
                        if g.user_role == 'year_admin' and not class_in_academic_actor_scope(
                            conn, vendor_id, g.username, g.user_role, row_class_id,
                        ):
                            errors.append(f"Row {row_idx + 2}: class_id is outside your assigned academic year")
                            skipped_count += 1
                            continue
                        if row_class[3] and str(row_class[7] or '').upper() != 'ACTIVE':
                            errors.append(f"Row {row_idx + 2}: class_id is no longer active")
                            skipped_count += 1
                            continue
                        row_class_year, row_division, row_branch = row_class[0], row_class[1], row_class[2]
                        if row_class[3] and row_class[4]:
                            row_academic_payload = {
                                "academic_session_id": row_class[3],
                                "program_id": row_class[4],
                                "year_of_study": row_class[5] or row_class[0],
                                "semester": row_class[6],
                                "division": row_class[1],
                            }

                if not row_class_id and mixed_academic_columns:
                    row_academic_payload = {
                        "academic_session": str(row.get(academic_session_key) or '').strip(),
                        "program_code": str(row.get(program_code_key) or '').strip() if program_code_key else row_branch,
                        "year_of_study": str(row.get(year_of_study_key) or '').strip() if year_of_study_key else row_class_year,
                        "semester": str(row.get(semester_key) or '').strip() if semester_key else None,
                        "division": row_division,
                        "roll_number": str(row.get(roll_number_key) or '').strip() if roll_number_key else None,
                    }
                    academic_scope = validate_enrollment_scope(
                        conn, vendor_id, row_academic_payload, ensure_schema=False,
                    )
                    if g.user_role == 'year_admin' and not _year_admin_scope_allowed(
                        c, vendor_id, g.username,
                        academic_scope["session"]["id"], academic_scope["program"]["id"],
                        academic_scope["year_of_study"],
                    ):
                        errors.append(f"Row {row_idx + 2}: academic scope is outside your assigned academic year")
                        skipped_count += 1
                        continue
                    row_class_id = ensure_academic_class(conn, vendor_id, academic_scope)
                    row_class_year = str(academic_scope["year_of_study"])
                    row_division = academic_scope["division"]
                    row_branch = academic_scope["program"]["code"]
                    row_academic_payload.update({
                        "academic_session_id": academic_scope["session"]["id"],
                        "program_id": academic_scope["program"]["id"],
                        "year_of_study": academic_scope["year_of_study"],
                        "semester": academic_scope["semester"],
                        "division": academic_scope["division"],
                        "effective_from": academic_scope["session"]["start_date"],
                    })

                if row_academic_payload and roll_number_key and not row_academic_payload.get("roll_number"):
                    row_academic_payload["roll_number"] = str(row.get(roll_number_key) or '').strip() or None

                if is_classroom(vendor_vertical) and not row_class_id:
                    errors.append(f"Row {row_idx + 2}: class allocation is required for students")
                    skipped_count += 1
                    continue

                phone = str(row.get(phone_key) or "").strip() if phone_key else ""
                parent_name = str(row.get(parent_name_key) or "").strip() if parent_name_key else ""
                parent_phone = str(row.get(parent_phone_key) or "").strip() if parent_phone_key else ""
                parent_phone_digits = re.sub(r"\D", "", parent_phone)
                if parent_phone and not (7 <= len(parent_phone_digits) <= 15):
                    errors.append(f"Row {row_idx + 2}: invalid parent/guardian mobile number")
                    skipped_count += 1
                    continue
                raw_login_email = str(row.get(email_key) or "").strip() if email_key else ""
                login_email = normalize_login_email(raw_login_email)
                if raw_login_email and not is_valid_login_email(login_email):
                    errors.append(f"Row {row_idx + 2}: invalid email address")
                    skipped_count += 1
                    continue
                if login_email:
                    c.execute(
                        """SELECT vendor_id, person_id FROM system_users
                            WHERE vendor_id = ?
                              AND LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?)""",
                        (vendor_id, login_email),
                    )
                    login_owner = c.fetchone()
                    if login_owner and (
                        existing_person_id is None
                        or int(login_owner[0] or 0) != int(vendor_id)
                        or int(login_owner[1] or 0) != int(existing_person_id)
                    ):
                        errors.append(f"Row {row_idx + 2}: email is already used by another login")
                        skipped_count += 1
                        continue
                    if getattr(conn, "_is_pg", False):
                        c.execute(
                            """SELECT id FROM faces
                               WHERE LOWER(COALESCE(
                                   custom_data::jsonb->>'email',
                                   custom_data::jsonb->>'Email',
                                   custom_data::jsonb->>'employee_email',
                                   custom_data::jsonb->>'student_email',
                                   custom_data::jsonb->>'faculty_email',
                                   ''
                               )) = LOWER(%s) AND vendor_id = %s
                               LIMIT 1""",
                            (login_email, vendor_id),
                        )
                    else:
                        c.execute(
                            """SELECT id FROM faces
                               WHERE LOWER(COALESCE(
                                   json_extract(custom_data, '$.email'),
                                   json_extract(custom_data, '$.Email'),
                                   json_extract(custom_data, '$.employee_email'),
                                   json_extract(custom_data, '$.student_email'),
                                   json_extract(custom_data, '$.faculty_email'),
                                   ''
                               )) = LOWER(?) AND vendor_id = ?
                               LIMIT 1""",
                            (login_email, vendor_id),
                        )
                    email_owner = c.fetchone()
                    if email_owner and (
                        existing_person_id is None or int(email_owner[0]) != int(existing_person_id)
                    ):
                        errors.append(f"Row {row_idx + 2}: email is already registered to another person")
                        skipped_count += 1
                        continue

                # Duplicate detection is student-scoped. A faculty profile with the
                # same name/phone must never block or absorb a student registration.
                duplicate_person_id = None
                if existing_person_id is None and phone:
                    c.execute(
                        """SELECT f.id FROM faces f
                           WHERE f.vendor_id = ? AND LOWER(f.name) = LOWER(?) AND f.phone = ?
                             AND NOT EXISTS (
                                 SELECT 1 FROM system_users su
                                 WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                   AND LOWER(su.role) = 'faculty'
                             )""",
                        (vendor_id, name, phone),
                    )
                    duplicate_row = c.fetchone()
                    duplicate_person_id = duplicate_row[0] if duplicate_row else None
                elif existing_person_id is None and row_class_id:
                    if getattr(conn, "_is_pg", False):
                        c.execute(
                            """SELECT f.id FROM faces f
                               WHERE f.vendor_id = ? AND LOWER(f.name) = LOWER(?)
                                 AND f.custom_data::jsonb->>'class_id' = ?
                                 AND NOT EXISTS (
                                     SELECT 1 FROM system_users su
                                     WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                       AND LOWER(su.role) = 'faculty'
                                 )""",
                            (vendor_id, name, str(row_class_id)),
                        )
                    else:
                        c.execute(
                            """SELECT f.id FROM faces f
                               WHERE f.vendor_id = ? AND LOWER(f.name) = LOWER(?)
                                 AND json_extract(f.custom_data, '$.class_id') = ?
                                 AND NOT EXISTS (
                                     SELECT 1 FROM system_users su
                                     WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                       AND LOWER(su.role) = 'faculty'
                                 )""",
                            (vendor_id, name, str(row_class_id)),
                        )
                    duplicate_row = c.fetchone()
                    duplicate_person_id = duplicate_row[0] if duplicate_row else None
                elif existing_person_id is None:
                    c.execute(
                        """SELECT f.id FROM faces f
                           WHERE f.vendor_id = ? AND LOWER(f.name) = LOWER(?)
                             AND NOT EXISTS (
                                 SELECT 1 FROM system_users su
                                 WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                   AND LOWER(su.role) = 'faculty'
                             )""",
                        (vendor_id, name),
                    )
                    duplicate_row = c.fetchone()
                    duplicate_person_id = duplicate_row[0] if duplicate_row else None
                if duplicate_person_id:
                    skipped_count += 1
                    continue

                # Build custom_data; exclude name and phone (stored in core columns)
                custom_dict = dict(existing_custom_by_person.get(int(existing_person_id), {})) if existing_person_id else {}
                custom_dict["person_type"] = "employee" if employee_record_flow else "student"
                if login_email:
                    custom_dict["email"] = login_email
                if parent_name:
                    custom_dict["parent_name"] = parent_name
                if parent_phone:
                    custom_dict["parent_phone"] = parent_phone
                canonical_by_header = {header: canonical for canonical, header in header_mapping.items()}
                core_keys = {key for key in (
                    name_key, phone_key, email_key, id_key, department_key,
                    designation_key, shift_key, excel_class_id_key,
                    parent_name_key, parent_phone_key,
                    academic_session_key, program_code_key, year_of_study_key,
                    semester_key, roll_number_key, class_year_key, division_key, branch_key,
                ) if key is not None}
                for k, v in row.items():
                    if k in core_keys:
                        continue
                    if v is not None:
                        cell_str = clean_cell_value(v)
                        if cell_str != "":
                            col_type = requested_field_types.get(k) or requested_field_types.get(str(k).strip())
                            target_key = canonical_by_header.get(k, str(k).strip())
                            if col_type == 'number':
                                try:
                                    if '.' in cell_str:
                                        custom_dict[target_key] = float(cell_str)
                                    else:
                                        custom_dict[target_key] = int(cell_str)
                                except ValueError:
                                    custom_dict[target_key] = cell_str
                            else:
                                custom_dict[target_key] = cell_str

                # Always store student ID in custom_data under the normalised key so
                # the parent login lookup (_extract_student_number_from_custom_data)
                # can find it regardless of what the Excel column was named.
                if stable_identifier:
                    custom_dict[person_id_custom_key] = stable_identifier
                    if academic_lifecycle_requested:
                        custom_dict['admission_number'] = stable_identifier

                # Inject Class Scope if provided via Class Cards flow
                if row_class_id: custom_dict['class_id'] = str(row_class_id)
                if row_class_year:
                    custom_dict['class_year'] = str(row_class_year)
                    if vendor_vertical in ('hostel', 'tuition_bulk_attendance'):
                        custom_dict['academic_year'] = str(row_class_year)
                        custom_dict['year'] = str(row_class_year)
                    if vendor_vertical == 'tuition_bulk_attendance':
                        custom_dict['year_of_study'] = str(row_class_year)
                    if not academic_lifecycle_requested:
                        observed_scope_fields.add('class_year')
                if row_division:
                    custom_dict['division'] = row_division
                    if not academic_lifecycle_requested:
                        observed_scope_fields.add('division')
                if row_branch:
                    custom_dict['branch'] = row_branch
                    if not academic_lifecycle_requested:
                        observed_scope_fields.add('branch')

                custom_data_str = json.dumps(custom_dict, separators=(',', ':'))

                department = str(row.get(department_key) or '').strip() if department_key else ''
                # Hostel branch is the resident's authoritative organizational
                # scope. Keep the core column aligned with custom_data.branch so
                # leave routing, filters, and manual edits all use the Excel
                # Branch value rather than creating a second parallel field.
                if vendor_vertical == 'hostel' and row_branch:
                    department = str(row_branch).strip()
                designation = str(row.get(designation_key) or '').strip() if designation_key else ''
                shift = str(row.get(shift_key) or '').strip() if shift_key else ''
                if existing_person_id:
                    c.execute(
                        """UPDATE faces SET name = ?,
                               phone = CASE WHEN ? <> '' THEN ? ELSE phone END,
                               department = CASE WHEN ? <> '' THEN ? ELSE department END,
                               designation = CASE WHEN ? <> '' THEN ? ELSE designation END,
                               shift = CASE WHEN ? <> '' THEN ? ELSE shift END,
                               custom_data = ?
                           WHERE id = ? AND vendor_id = ?""",
                        (name, phone, phone, department, department, designation, designation,
                         shift, shift, custom_data_str, existing_person_id, vendor_id),
                    )
                    if c.rowcount != 1:
                        raise AcademicLifecycleError("Existing student could not be updated", "STUDENT_NOT_FOUND", 404)
                    person_id = int(existing_person_id)
                    row_created = False
                else:
                    c.execute("SELECT COALESCE(MAX(display_id), 0) + 1 FROM faces WHERE vendor_id = ?", (vendor_id,))
                    next_display_id = c.fetchone()[0]
                    c.execute("""
                        INSERT INTO faces (name, phone, department, designation, shift, vendor_id, custom_data, display_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (name, phone or None, department, designation, shift, vendor_id, custom_data_str, next_display_id))
                    person_id = c.lastrowid
                    row_created = True

                if row_academic_payload:
                    enrollment, enrollment_result = enroll_student(
                        conn, vendor_id, person_id, row_academic_payload,
                        getattr(g, 'username', '') or 'bulk_import', source='BULK_IMPORT',
                        ensure_schema=False, commit=False,
                    )
                    row_enrollment_result = enrollment_result

                # Optional: Automated Login Creation ("Inking")
                if inking_enabled and is_valid_login_email(login_email) and (school_student_flow or phone):
                    if not tenant_email_exists(conn, vendor_id, login_email):
                        account_key = tenant_username(conn, vendor_id, login_email)
                        login_role = 'student' if school_student_flow else 'user'
                        sys_cols = get_table_columns(conn, "system_users")
                        is_kiosk_field = ", is_kiosk" if "is_kiosk" in sys_cols else ""
                        is_kiosk_val = ", 0" if "is_kiosk" in sys_cols else ""
                        if login_role == 'student':
                            c.execute(f"""
                                INSERT INTO system_users
                                    (username, login_email, password, password_plain, role, vendor_id,
                                     person_id, has_set_password, force_password_change{is_kiosk_field})
                                VALUES (?, ?, NULL, NULL, ?, ?, ?, 0, 0{is_kiosk_val})
                            """, (account_key, login_email, login_role, vendor_id, person_id))
                        else:
                            c.execute(f"""
                                INSERT INTO system_users (username, login_email, password, password_plain, role, vendor_id, person_id{is_kiosk_field})
                                VALUES (?, ?, ?, NULL, ?, ?, ?{is_kiosk_val})
                            """, (account_key, login_email, hash_password(phone), login_role, vendor_id, person_id))

                if identifier_key:
                    student_by_identifier[identifier_key] = int(person_id)
                c.execute("SELECT custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
                refreshed_custom = c.fetchone()
                existing_custom_by_person[int(person_id)] = parse_custom_data(refreshed_custom[0] if refreshed_custom else custom_data_str)
                if row_created:
                    created_count += 1
                else:
                    updated_count += 1
                # Update response/audit counters only after every operation for
                # this row has succeeded. A later login error rolls the database
                # back to the savepoint and must not leave inflated counters.
                if row_enrollment_result == 'created':
                    enrollment_created_count += 1
                elif row_enrollment_result == 'updated':
                    enrollment_updated_count += 1
                elif row_enrollment_result == 'unchanged':
                    unchanged_count += 1
                success_count += 1
                row_completed = True
            except Exception as e:
                row_error = e
                try:
                    c.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name}")
                except Exception as recovery_error:
                    release_savepoint = False
                    raise RowSavepointRecoveryError(
                        f"Could not recover from row {row_idx + 2} error: {e}"
                    ) from recovery_error
                skipped_count += 1
                errors.append(f"Row {row_idx + 2}: {str(e)}")
            finally:
                if release_savepoint:
                    if row_error is None and not row_completed:
                        try:
                            c.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name}")
                        except Exception as recovery_error:
                            raise RowSavepointRecoveryError(
                                f"Could not discard skipped row {row_idx + 2}"
                            ) from recovery_error
                    try:
                        c.execute(f"RELEASE SAVEPOINT {savepoint_name}")
                    except Exception as release_error:
                        if row_error is not None:
                            raise RowSavepointRecoveryError(
                                f"Could not finalize recovery from row {row_idx + 2} error: {row_error}"
                            ) from release_error
                        raise

        if success_count == 0 and errors:
            conn.rollback()
            return jsonify({
                "error": (
                    f"No {'employees' if employee_record_flow else 'students'} were imported. "
                    f"{errors[0]}"
                ),
                "errors": errors[:10],
            }), 400

        # CRITICAL: Strictly synchronize registration config with CURRENT Excel headers
        # This replaces all previous dynamic fields with the ones in the current Excel.
        new_sync_fields = []
        
        for h in headers:
            field_name = str(h).strip()
            if not field_name:
                continue
            mapped_name = next((canonical for canonical, header in header_mapping.items() if header == h), None)
            # Session/program/year/term/division are represented by the
            # authoritative class selector during normal registration. They
            # remain valid import columns but should not create duplicate text
            # inputs in the web/mobile registration form.
            if academic_lifecycle_requested and mapped_name in {
                'academic_session', 'program_code', 'year_of_study', 'semester',
                'class_year', 'division', 'branch',
            }:
                continue
            canonical_name = person_id_custom_key if mapped_name == 'person_id' else (mapped_name or field_name)
            existing_f = next((f for f in existing_fields if str(f.get('label') or '').strip().lower() == field_name.lower() or str(f.get('name') or '').strip().lower() == canonical_name.lower()), None)

            # Determine type from requested_field_types or fallback
            chosen_type = (
                requested_field_types.get(h) or 
                requested_field_types.get(field_name) or 
                (existing_f or {}).get("type") or 
                "text"
            )
            if chosen_type == 'dropdown':
                chosen_type = 'select'

            # Determine options from requested_field_options or fallback
            chosen_options = (
                requested_field_options.get(h) or 
                requested_field_options.get(field_name) or 
                (existing_f or {}).get("options") or 
                []
            )
            if not isinstance(chosen_options, list):
                chosen_options = []

            # If chosen_type is select but options is empty, populate from spreadsheet unique values
            if chosen_type == 'select' and not chosen_options:
                col_vals = [clean_cell_value(r.get(h)) for r in data if clean_cell_value(r.get(h))]
                chosen_options = sorted(list(set(col_vals)))

            # Determine required
            if h in requested_field_required:
                is_req = bool(requested_field_required[h])
            elif field_name in requested_field_required:
                is_req = bool(requested_field_required[field_name])
            elif existing_f and 'required' in existing_f:
                is_req = bool(existing_f.get('required'))
            else:
                is_req = (h == name_key)

            field_config = {
                **(existing_f or {}),
                "name": canonical_name,
                "label": field_name, # Use EXACT label from Excel
                "type": chosen_type,
                "options": chosen_options,
                "required": is_req,
                "default": False,
                "is_name": canonical_name == 'name',
                "is_phone": canonical_name == 'phone',
                "is_id": mapped_name == 'person_id',
            }
                
            new_sync_fields.append(field_config)

        # Class cards can supply scope outside the spreadsheet columns. Record
        # only scope fields actually used by this upload so Reports can expose
        # them without injecting class filters into unrelated vendors.
        scope_labels = {
            'class_year': 'Class / Year',
            'division': 'Division / Section',
            'branch': 'Branch / Department',
        }
        configured_names = {str(field.get('name') or '').strip().lower() for field in new_sync_fields}
        for scope_name in ('class_year', 'division', 'branch'):
            if scope_name in observed_scope_fields and scope_name not in configured_names:
                new_sync_fields.append({
                    'name': scope_name,
                    'label': scope_labels[scope_name],
                    'type': 'text',
                    'options': [],
                    'required': False,
                    'default': False,
                    'is_name': False,
                    'is_phone': False,
                    'is_id': False,
                })

        # Spreadsheet synchronization must not remove the authoritative class
        # selector from School/College registration.
        if is_classroom(vendor_vertical):
            class_config = next(
                (field for field in new_sync_fields if str(field.get('name') or '').strip().lower() == 'class_id'),
                None,
            )
            if class_config:
                class_config.update({'type': 'class_select', 'required': True})
            else:
                new_sync_fields.append({
                    'name': 'class_id',
                    'label': 'Class / Section',
                    'type': 'class_select',
                    'options': [],
                    'required': True,
                    'default': False,
                    'is_name': False,
                    'is_phone': False,
                    'is_id': False,
                })

        # Update strictly
        fields_json = json.dumps(new_sync_fields, separators=(',', ':'))
        c.execute("""
            INSERT INTO bulk_attendance_config (vendor_id, fields)
            VALUES (?, ?)
            ON CONFLICT (vendor_id) DO UPDATE SET fields = EXCLUDED.fields, updated_at = CURRENT_TIMESTAMP
        """, (vendor_id, fields_json))
        
        # Sync with vendors.registration_config to reflect in People Management UI
        c.execute("SELECT registration_config FROM vendors WHERE id = ?", (vendor_id,))
        v_row = c.fetchone()
        old_reg_config = json.loads(v_row[0] or '[]') if v_row else []
        
        new_reg_config = []
        for f in new_sync_fields:
            # Preserve existing manual tweaks if available
            existing_reg = next((reg for reg in old_reg_config if str(reg.get('field') or '').strip().lower() == str(f['name']).strip().lower() or str(reg.get('label') or '').strip().lower() == str(f['label']).strip().lower()), None)
            
            field_type = 'class_select' if f['name'] == 'class_id' else (f.get('type') or (existing_reg or {}).get('type') or 'text')
            field_options = f.get('options') if f.get('options') is not None else ((existing_reg or {}).get('options') or [])
            field_required = True if (f['name'] == 'class_id' and is_classroom(vendor_vertical)) else bool(f.get('required', (existing_reg or {}).get('required', False)))

            reg_item = {
                **(existing_reg or {}),
                "field": f['name'],
                "label": f['label'],
                "type": field_type,
                "options": field_options,
                "enabled": True,
                "required": field_required,
                "is_name": f.get('is_name', False),
                "is_phone": f.get('is_phone', False),
                "is_id": f.get('is_id', False),
            }
            new_reg_config.append(reg_item)
        
        c.execute("UPDATE vendors SET registration_config = ? WHERE id = ?", (json.dumps(new_reg_config, separators=(',', ':')), vendor_id))

        if hostel_branches:
            try:
                c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
                cur_v_row = c.fetchone()
                cur_depts = []
                if cur_v_row and cur_v_row[0]:
                    cur_depts = json.loads(cur_v_row[0]) if isinstance(cur_v_row[0], str) else cur_v_row[0]
                merged_depts = []
                seen_departments = set()
                for branch in list(cur_depts) + list(hostel_branches.values()):
                    cleaned = str(branch or '').strip()
                    identity = cleaned.casefold()
                    if cleaned and identity not in seen_departments:
                        seen_departments.add(identity)
                        merged_depts.append(cleaned)
                c.execute("UPDATE vendors SET departments = ? WHERE id = ?", (json.dumps(merged_depts), vendor_id))
            except Exception as dept_sync_err:
                logger.warning("Failed to sync departments: %s", dept_sync_err)

        try:
            from app import socketio
            if socketio:
                socketio.emit('registration_config_updated', {'vendor_id': vendor_id, 'config': new_reg_config})
        except Exception:
            pass

        conn.commit()
        log_audit('bulk_registration', details={
            "success_count": success_count, "created_count": created_count,
            "updated_count": updated_count, "enrollment_created_count": enrollment_created_count,
            "enrollment_updated_count": enrollment_updated_count, "unchanged_count": unchanged_count,
            "skipped_count": skipped_count, "filename": filename,
            "mapping_method": mapping_result['method'],
        }, target_vendor_id=vendor_id)

        return jsonify({
            "success": True,
            "message": (
                f"Successfully registered {success_count} employees."
                if employee_record_flow else
                f"Successfully processed {success_count} students "
                f"({created_count} new, {updated_count} existing)."
            ),
            "created": created_count,
            "updated": updated_count,
            "enrollments_created": enrollment_created_count,
            "enrollments_updated": enrollment_updated_count,
            "unchanged": unchanged_count,
            "skipped": skipped_count,
            "errors": errors[:10],
            "header_mapping": {key: str(value) for key, value in header_mapping.items()},
            "mapping_method": mapping_result['method'],
            "mapping_warning": mapping_result.get('warning'),
        })

    except Exception as e:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return jsonify({"error": f"Import failed: {str(e)}"}), 500

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


EMAIL_RE = re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}')

@bulk_registration_bp.route("/bulk-registration/faculty", methods=["POST"])
@require_auth(roles=['super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'])
def create_faculty_single():
    """Create a single faculty login account."""
    scope_error = _faculty_provisioning_scope_error()
    if scope_error:
        return scope_error
    vendor_id = g.vendor_id
    data = request.json or {}

    email = str(data.get('email') or '').strip().lower()
    name = str(data.get('name') or '').strip()
    phone = str(data.get('phone') or '').strip()
    designation = str(data.get('designation') or '').strip() or 'Faculty'
    if not email or not EMAIL_RE.match(email):
        return jsonify({"error": "A valid email address is required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        existing_key = find_tenant_account_key(conn, vendor_id, email)
        existing_user = None
        if existing_key:
            c.execute("SELECT username, vendor_id, role FROM system_users WHERE username = ?", (existing_key,))
            existing_user = c.fetchone()
        if existing_user:
            existing_vendor_id = existing_user["vendor_id"] if hasattr(existing_user, "keys") else existing_user[1]
            existing_role = (existing_user["role"] if hasattr(existing_user, "keys") else existing_user[2]) or ""
            if existing_vendor_id == vendor_id and str(existing_role).strip().lower() in ("hod", "staff", "warden", "faculty"):
                return jsonify({
                    "success": True,
                    "message": f"{email} is already configured ({existing_role}) and available for subject mapping with their existing login.",
                })
            return jsonify({"error": "A faculty account with this email already exists"}), 409

        name_val = name or email.split('@')[0]
        c.execute(
            "INSERT INTO faces (name, phone, designation, vendor_id, custom_data) VALUES (?, ?, ?, ?, ?)",
            (name_val, phone, designation, vendor_id, json.dumps({"person_type": "faculty"}))
        )
        person_id = c.lastrowid

        account_key = tenant_username(conn, vendor_id, email)
        c.execute("""
            INSERT INTO system_users
                (username, login_email, password, password_plain, role, vendor_id,
                 has_set_password, force_password_change, person_id)
            VALUES (?, ?, NULL, NULL, 'faculty', ?, 0, 0, ?)
        """, (account_key, email, vendor_id, person_id))
        conn.commit()

        log_audit('faculty_created_single', details={"email": email}, target_vendor_id=vendor_id)
        return jsonify({"success": True, "message": f"Faculty {email} created."})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@bulk_registration_bp.route("/bulk-registration/upload-faculty", methods=["POST"])
@require_auth(roles=['super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'])
def bulk_registration_upload_faculty():
    """Extract faculty logins and metadata (Name, Phone, Designation) from Excel/CSV."""
    scope_error = _faculty_provisioning_scope_error()
    if scope_error:
        return scope_error
    vendor_id = g.vendor_id

    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files['file']
    if not file.filename:
        return jsonify({"error": "No file selected"}), 400

    ext = file.filename.rsplit('.', 1)[-1].lower()
    try:
        data = []
        if ext == 'csv':
            content = file.read().decode('utf-8-sig')
            reader = csv.DictReader(io.StringIO(content))
            data = [row for row in reader]
        elif ext in ['xls', 'xlsx']:
            df = pd.read_excel(file)
            df = df.where(pd.notnull(df), None)
            data = df.to_dict(orient='records')
        else:
            return jsonify({"error": f"Unsupported file type: {ext}"}), 400

        if not data:
            return jsonify({"error": "File is empty"}), 400

        # Map headers once. Raw faculty rows are not sent to the model.
        headers = list(data[0].keys())
        mapping_result = map_spreadsheet_headers(
            headers, data, context="faculty",
            manual_mapping=_requested_header_mapping(),
            vendor_id=vendor_id, username=getattr(g, 'username', ''),
        )
        header_mapping = mapping_result['mapping']
        email_key = header_mapping.get('email')
        name_key = header_mapping.get('name')
        phone_key = header_mapping.get('phone')
        desig_key = header_mapping.get('designation')

        if not email_key:
            # Fallback to searching all cells if no explicit email column
            emails_to_process = []
            for row in data:
                for val in row.values():
                    if val is None: continue
                    matches = EMAIL_RE.findall(str(val))
                    for m in matches:
                        emails_to_process.append({
                            'email': m.lower().strip(),
                            'name': None,
                            'phone': None,
                            'designation': None
                        })
        else:
            emails_to_process = []
            for row in data:
                email = str(row.get(email_key) or "").strip().lower()
                if not email or not EMAIL_RE.match(email): continue
                emails_to_process.append({
                    'email': email,
                    'name': str(row.get(name_key) or "").strip() if name_key else None,
                    'phone': str(row.get(phone_key) or "").strip() if phone_key else None,
                    'designation': str(row.get(desig_key) or "").strip() if desig_key else None
                })

        if not emails_to_process:
            return jsonify({"error": "No valid email addresses found in the file."}), 400

        conn = get_db_connection()
        c = conn.cursor()
        created = 0
        skipped = 0
        created_accounts = []

        for item in emails_to_process:
            email = item['email']
            if tenant_email_exists(conn, vendor_id, email):
                skipped += 1
                continue
            
            # Create a Face record for metadata
            name_val = item['name']
            if not name_val and email:
                name_val = email.split('@')[0]
            elif not name_val:
                name_val = "Faculty"

            c.execute("""
                INSERT INTO faces (name, phone, designation, vendor_id, custom_data)
                VALUES (?, ?, ?, ?, ?)
            """, (
                name_val, item['phone'] or '', item['designation'] or 'Faculty', vendor_id,
                json.dumps({"person_type": "faculty"}),
            ))
            person_id = c.lastrowid

            # Create SystemUser
            account_key = tenant_username(conn, vendor_id, email)
            c.execute("""
                INSERT INTO system_users
                    (username, login_email, password, password_plain, role, vendor_id,
                     has_set_password, force_password_change, person_id)
                VALUES (?, ?, NULL, NULL, 'faculty', ?, 0, 0, ?)
            """, (account_key, email, vendor_id, person_id))
            created_accounts.append({"email": email})
            created += 1

        conn.commit()
        conn.close()

        log_audit('faculty_upload', details={"created": created, "skipped": skipped, "filename": file.filename, "mapping_method": mapping_result['method']}, target_vendor_id=vendor_id)

        return jsonify({
            "success": True,
            "message": f"Created {created} faculty login(s). {skipped} already existed.",
            "created": created,
            "skipped": skipped,
            "created_accounts": created_accounts,
            "header_mapping": {key: str(value) for key, value in header_mapping.items()},
            "mapping_method": mapping_result['method'],
            "mapping_warning": mapping_result.get('warning'),
        })

    except Exception as e:
        return jsonify({"error": f"Faculty upload failed: {str(e)}"}), 500


@bulk_registration_bp.route("/bulk-registration/faculty-logins", methods=["GET"])
@require_auth(roles=['super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'])
def list_faculty_logins():
    """Vendor-scoped endpoint to list all faculty accounts with metadata."""
    vendor_id = g.vendor_id
    conn = get_db_connection()
    c = conn.cursor()
    try:
        # Join with faces to get Name, Phone, Designation
        c.execute("""
            SELECT COALESCE(NULLIF(u.login_email, ''), u.username) AS username,
                   u.last_active_at, u.has_set_password,
                   f.name, f.phone, f.designation, u.role
            FROM system_users u
            LEFT JOIN faces f ON u.person_id = f.id
            WHERE u.vendor_id = ? AND LOWER(u.role) IN ('faculty', 'hod', 'staff', 'warden')
            ORDER BY u.username ASC
        """, (vendor_id,))
        rows = c.fetchall()
        logins = []
        for row in rows:
            try:
                r = dict(row)
            except Exception:
                r = {
                    "username": row[0], "last_active_at": row[1],
                    "has_set_password": row[2], "name": row[3], "phone": row[4], "designation": row[5], "role": row[6]
                }
            logins.append({
                "email": r.get("username"),
                "last_login": r.get("last_active_at"),
                "status": "PASSWORDLESS",
                "authentication": "Google or one-time email code",
                "name": r.get("name") or "",
                "phone": r.get("phone") or "",
                "designation": r.get("designation") or (r.get("role") or "").upper()
            })
        return jsonify({"success": True, "logins": logins})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@bulk_registration_bp.route("/bulk-registration/faculty/<username>", methods=["DELETE"])
@require_auth(roles=['super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'])
def delete_faculty_login(username):
    """Delete a specific faculty login and its linked face record."""
    scope_error = _faculty_provisioning_scope_error()
    if scope_error:
        return scope_error
    vendor_id = g.vendor_id
    conn = get_db_connection()
    c = conn.cursor()
    try:
        # Get person_id before deleting
        account_key = find_tenant_account_key(conn, vendor_id, username, "faculty")
        c.execute("SELECT person_id FROM system_users WHERE username = ? AND vendor_id = ?", (account_key, vendor_id))
        row = c.fetchone()
        person_id = row[0] if row else None

        # 1. Clear sessions
        c.execute("DELETE FROM active_sessions WHERE username = ? AND vendor_id = ?", (account_key, vendor_id))
        
        # 2. Delete the user
        c.execute("DELETE FROM system_users WHERE username = ? AND vendor_id = ? AND role = 'faculty'", (account_key, vendor_id))
        
        # 3. Delete the linked face record if exists
        if person_id:
            c.execute("DELETE FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
        
        if c.rowcount == 0 and not person_id:
            return jsonify({"error": "Faculty user not found"}), 404
            
        conn.commit()
        from app import socketio
        socketio.emit('persons_updated', {'vendor_id': vendor_id, 'target': 'faculty'}, room=f"vendor_{vendor_id}")
        
        log_audit('faculty_deleted', details={"username": username}, target_vendor_id=vendor_id)
        return jsonify({"success": True, "message": f"Faculty {username} deleted."})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@bulk_registration_bp.route("/bulk-registration/faculty/<username>", methods=["PUT"])
@require_auth(roles=['super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'])
def update_faculty_login(username):
    """Update metadata for a specific passwordless faculty login."""
    scope_error = _faculty_provisioning_scope_error()
    if scope_error:
        return scope_error
    vendor_id = g.vendor_id
    data = request.json or {}
    
    new_name = data.get("name")
    new_phone = data.get("phone")
    new_designation = data.get("designation")
    new_email = data.get("email") # New username

    conn = get_db_connection()
    c = conn.cursor()
    try:
        # Get person_id
        account_key = find_tenant_account_key(conn, vendor_id, username, "faculty")
        c.execute("SELECT person_id FROM system_users WHERE username = ? AND vendor_id = ?", (account_key, vendor_id))
        row = c.fetchone()
        if not row:
            return jsonify({"error": "Faculty user not found"}), 404
        person_id = row[0]

        # 1. Update system_users
        c.execute(
            """UPDATE system_users
                  SET password = NULL, password_plain = NULL,
                      has_set_password = 0, force_password_change = 0
                WHERE username = ? AND vendor_id = ? AND LOWER(role) = 'faculty'""",
            (account_key, vendor_id),
        )
        if new_email and normalize_login_email(new_email) != normalize_login_email(username):
            new_email = normalize_login_email(new_email)
            if tenant_email_exists(conn, vendor_id, new_email, exclude_username=account_key):
                return jsonify({"error": "Username already taken"}), 409
            c.execute("UPDATE system_users SET login_email = ? WHERE username = ? AND vendor_id = ?", (new_email, account_key, vendor_id))
            username = new_email

        # 2. Update faces record
        if person_id:
            c.execute("SELECT custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
            face_row = c.fetchone()
            faculty_custom = parse_custom_data(face_row[0] if face_row else None)
            faculty_custom["person_type"] = "faculty"
            c.execute("""
                UPDATE faces 
                SET name = COALESCE(?, name), 
                    phone = COALESCE(?, phone), 
                    designation = COALESCE(?, designation),
                    custom_data = ?
                WHERE id = ? AND vendor_id = ?
            """, (new_name, new_phone, new_designation, json.dumps(faculty_custom), person_id, vendor_id))
        elif new_name or new_phone or new_designation:
            # Create Face record if it somehow didn't exist
            c.execute("""
                INSERT INTO faces (name, phone, designation, vendor_id, custom_data)
                VALUES (?, ?, ?, ?, ?)
            """, (
                new_name or username.split('@')[0], new_phone or '', new_designation or 'Faculty',
                vendor_id, json.dumps({"person_type": "faculty"}),
            ))
            new_person_id = c.lastrowid
            c.execute("UPDATE system_users SET person_id = ? WHERE username = ? AND vendor_id = ?", (new_person_id, account_key, vendor_id))
            
        conn.commit()
        log_audit('faculty_updated', details={"username": username}, target_vendor_id=vendor_id)
        return jsonify({"success": True, "message": f"Faculty {username} updated.", "new_username": username})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()
