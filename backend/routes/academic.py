"""Authenticated academic lifecycle configuration and promotion APIs."""

from datetime import date

from flask import Blueprint, current_app, g, jsonify, request

from db_factory import get_db_connection
from services.academic_lifecycle_service import (
    AcademicLifecycleError,
    create_academic_program,
    create_academic_session,
    enroll_student,
    list_academic_config,
    list_enrollment_history,
    list_enrollments,
    promotion_preview,
    execute_promotions,
    update_academic_program,
    update_academic_session,
)
from services.auth_service import require_auth
from services.person_scope_service import vendor_vertical
from services.login_identity_service import is_valid_login_email, normalize_login_email
from services.tenant_identity_service import (
    find_tenant_account_key,
    tenant_email_exists,
    tenant_username,
)
from services.academic_access_service import (
    ACADEMIC_ACCESS_ROLES,
    INSTITUTION_ADMIN_ROLES,
    assign_faculty,
    copy_academic_session_configuration,
    delete_planned_academic_session,
    delete_academic_subject,
    delete_academic_calendar_event,
    delete_academic_event_type,
    delete_institution_holiday,
    delete_timetable_entry,
    ensure_academic_access_tables,
    list_academic_access,
    list_resolved_academic_schedule,
    remove_faculty_assignment,
    remove_faculty_scope_assignment,
    rename_academic_admin,
    replace_branch_admin_scopes,
    replace_year_admin_scopes,
    branch_admin_can_manage_year_admin,
    branch_admin_can_access_student,
    class_in_academic_actor_scope,
    save_timetable_entry,
    save_timetable_settings,
    save_academic_calendar_event,
    save_academic_event_type,
    save_academic_subject,
    save_institution_holiday,
    update_academic_subject,
    year_admin_has_active_scope,
)
from services.promotion_queue_service import (
    COLLEGE_ADMIN_ROLES,
    PROMOTION_ROLES,
    apply_promotion_batch,
    cancel_promotion_batch,
    create_promotion_batch,
    ensure_promotion_queue_tables,
    list_promotion_batches,
    promotion_options,
    submit_promotion_batch,
    update_promotion_selection,
)
from services.promotion_notification_service import (
    dispatch_promotion_notification,
    get_promotion_notification_settings,
    normalize_optional_whatsapp,
    retry_promotion_notification_delivery,
    update_promotion_notification_settings,
)
from services.practical_group_service import (
    delete_practical,
    delete_practical_group,
    list_practicals,
    replace_practical_group_members,
    save_practical,
    save_practical_group,
)
from services.exam_session_service import (
    EXAM_MANAGER_ROLES,
    delete_exam_session,
    list_exam_sessions,
    preview_exam_candidates,
    save_exam_attendance,
    save_exam_session,
    update_exam_status,
)
from utils import log_audit, require_feature
from services.display_id_service import acquire_vendor_mutation_locks
from services.subscription_capacity_service import SubscriptionCapacityError, assert_capacity


academic_bp = Blueprint("academic_bp", __name__)
MANAGER_ROLES = {"super_admin", "vendor_admin", "admin", "owner"}


def _manager_error():
    if getattr(g, "user_role", None) not in MANAGER_ROLES:
        return jsonify({"error": "Academic configuration permission required", "code": "FORBIDDEN"}), 403
    if not getattr(g, "vendor_id", None):
        return jsonify({"error": "Vendor context is required", "code": "MISSING_VENDOR"}), 400
    return None


def _error(exc):
    if isinstance(exc, AcademicLifecycleError):
        return jsonify({"error": str(exc), "code": exc.code}), exc.status
    if isinstance(exc, SubscriptionCapacityError):
        return jsonify({"error": str(exc), "code": exc.code, "resource": exc.resource}), exc.status
    raise exc


def _institution_admin_error():
    if getattr(g, "user_role", None) not in INSTITUTION_ADMIN_ROLES:
        return jsonify({"error": "Institution Admin permission required", "code": "FORBIDDEN"}), 403
    if not getattr(g, "vendor_id", None):
        return jsonify({"error": "Vendor context is required", "code": "MISSING_VENDOR"}), 400
    return None


def _branch_admin_error():
    if getattr(g, "user_role", None) != "branch_admin":
        return jsonify({"error": "Branch Admin permission required", "code": "FORBIDDEN"}), 403
    if not getattr(g, "vendor_id", None):
        return jsonify({"error": "Vendor context is required", "code": "MISSING_VENDOR"}), 400
    return None


def _year_admin_error():
    if getattr(g, "user_role", None) != "year_admin":
        return jsonify({"error": "Year Admin permission required", "code": "FORBIDDEN"}), 403
    if not getattr(g, "vendor_id", None):
        return jsonify({"error": "Vendor context is required", "code": "MISSING_VENDOR"}), 400
    return None


@academic_bp.route("/academic/exam-sessions", methods=["GET", "POST"])
@require_auth()
@require_feature("academic_management", "classes", "bulk_image_attendance")
def academic_exam_sessions():
    role = str(g.user_role or "").lower()
    if role not in EXAM_MANAGER_ROLES | {"faculty"}:
        return jsonify({"error": "Examination-room access is unavailable for this role", "code": "FORBIDDEN"}), 403
    if request.method == "POST" and role not in EXAM_MANAGER_ROLES:
        return jsonify({"error": "Exam-room configuration permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        if request.method == "GET":
            sessions = list_exam_sessions(conn, g.vendor_id, g.username, role)
            return jsonify({"success": True, "exam_sessions": sessions})
        exam_id = save_exam_session(
            conn, g.vendor_id, g.username, role, request.get_json(silent=True) or {},
        )
        conn.commit()
        log_audit(
            "academic_exam_room_saved", {"exam_session_id": exam_id},
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "id": exam_id}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/exam-sessions/preview", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes", "bulk_image_attendance")
def academic_exam_session_preview():
    role = str(g.user_role or "").lower()
    if role not in EXAM_MANAGER_ROLES:
        return jsonify({"error": "Exam-room configuration permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        result = preview_exam_candidates(
            conn, g.vendor_id, g.username, role, request.get_json(silent=True) or {},
        )
        return jsonify({"success": True, **result})
    except Exception as exc:
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/exam-sessions/<int:exam_session_id>", methods=["GET", "DELETE"])
@require_auth()
@require_feature("academic_management", "classes", "bulk_image_attendance")
def academic_exam_session_detail(exam_session_id):
    role = str(g.user_role or "").lower()
    if role not in EXAM_MANAGER_ROLES | {"faculty"}:
        return jsonify({"error": "Examination-room access is unavailable for this role", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        if request.method == "GET":
            rows = list_exam_sessions(
                conn, g.vendor_id, g.username, role, exam_session_id=exam_session_id,
            )
            if not rows:
                return jsonify({"error": "Examination room not found", "code": "NOT_FOUND"}), 404
            return jsonify({"success": True, "exam_session": rows[0]})
        if role not in EXAM_MANAGER_ROLES:
            return jsonify({"error": "Exam-room configuration permission required", "code": "FORBIDDEN"}), 403
        delete_exam_session(conn, g.vendor_id, g.username, role, exam_session_id)
        conn.commit()
        log_audit(
            "academic_exam_room_deleted", {"exam_session_id": exam_session_id},
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/exam-sessions/<int:exam_session_id>/status", methods=["PUT", "PATCH"])
@require_auth()
@require_feature("academic_management", "classes", "bulk_image_attendance")
def academic_exam_session_status(exam_session_id):
    role = str(g.user_role or "").lower()
    if role not in EXAM_MANAGER_ROLES | {"faculty"}:
        return jsonify({"error": "Examination-room access is unavailable for this role", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        status = update_exam_status(
            conn, g.vendor_id, g.username, role, exam_session_id,
            (request.get_json(silent=True) or {}).get("status"),
        )
        conn.commit()
        log_audit(
            "academic_exam_room_status_changed",
            {"exam_session_id": exam_session_id, "status": status},
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "status": status})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/exam-sessions/<int:exam_session_id>/attendance", methods=["POST"])
@require_auth()
@require_feature("bulk_image_attendance", "academic_management", "classes")
def academic_exam_session_attendance(exam_session_id):
    data = request.get_json(silent=True) or {}
    entries = data.get("entries")
    if entries is None:
        entries = [{
            "person_id": data.get("person_id"),
            "status": data.get("status", "present"),
            "image": data.get("image", ""),
        }]
    if not isinstance(entries, list) or not entries:
        return jsonify({"error": "At least one attendance entry is required"}), 400
    if len(entries) > 1000:
        return jsonify({"error": "A maximum of 1000 attendance entries can be submitted at once"}), 413
    conn = get_db_connection()
    try:
        marked = save_exam_attendance(
            conn, g.vendor_id, g.username, str(g.user_role or "").lower(),
            exam_session_id, entries,
        )
        conn.commit()
        try:
            from services.evolution_whatsapp_service import notify_exam_parent_attendance_async
            notify_exam_parent_attendance_async(g.vendor_id, exam_session_id, entries)
        except Exception:
            # Attendance is authoritative. A notification-provider failure must
            # never roll back or misreport the committed examination record.
            current_app.logger.exception(
                "Could not queue exam parent WhatsApp notifications for exam %s",
                exam_session_id,
            )
        log_audit(
            "academic_exam_attendance_marked",
            {"exam_session_id": exam_session_id, "marked": marked},
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "marked": marked})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/practicals", methods=["GET", "POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_practicals():
    if g.user_role not in {"year_admin", "branch_admin"}:
        return jsonify({"error": "Academic administrator permission required", "code": "FORBIDDEN"}), 403
    if request.method == "POST":
        role_error = _year_admin_error()
        if role_error:
            return role_error
    conn = get_db_connection()
    try:
        if request.method == "GET":
            return jsonify({"success": True, "practicals": list_practicals(
                conn, g.vendor_id, g.username, g.user_role,
            )})
        practical_id = save_practical(
            conn, g.vendor_id, g.username, request.get_json(silent=True) or {}, g.user_role,
        )
        conn.commit()
        log_audit("academic_practical_saved", {"practical_id": practical_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": practical_id}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/practicals/<int:practical_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_practical_delete(practical_id):
    role_error = _year_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        delete_practical(conn, g.vendor_id, g.username, practical_id, g.user_role)
        conn.commit()
        log_audit("academic_practical_deleted", {"practical_id": practical_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/practical-groups", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_practical_group_save():
    role_error = _year_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        group_id = save_practical_group(
            conn, g.vendor_id, g.username, request.get_json(silent=True) or {}, g.user_role,
        )
        conn.commit()
        return jsonify({"success": True, "id": group_id}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/practical-groups/<int:group_id>/members", methods=["PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_practical_group_members_save(group_id):
    role_error = _year_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        count = replace_practical_group_members(
            conn, g.vendor_id, g.username, group_id,
            (request.get_json(silent=True) or {}).get("person_ids") or [],
            g.user_role,
        )
        conn.commit()
        log_audit("academic_practical_members_saved", {"group_id": group_id, "student_count": count}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "student_count": count})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/practical-groups/<int:group_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_practical_group_delete(group_id):
    role_error = _year_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        delete_practical_group(conn, g.vendor_id, g.username, group_id, g.user_role)
        conn.commit()
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/access", methods=["GET"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_access_list():
    if g.user_role not in ACADEMIC_ACCESS_ROLES:
        return jsonify({"error": "Academic access permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        result = list_academic_access(conn, g.vendor_id, g.username, g.user_role)
        return jsonify({"success": True, **result})
    finally:
        conn.close()


@academic_bp.route("/academic/year-admins", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_year_admin_create():
    role_error = _branch_admin_error()
    if role_error:
        return role_error
    data = request.get_json(silent=True) or {}
    username = normalize_login_email(data.get("username"))
    if not is_valid_login_email(username):
        return jsonify({"error": "A valid Year Admin email is required"}), 400
    try:
        contact_phone = normalize_optional_whatsapp(data.get("contact_phone"))
    except Exception as exc:
        return _error(exc)
    conn = get_db_connection()
    try:
        acquire_vendor_mutation_locks(conn, [g.vendor_id])
        ensure_academic_access_tables(conn)
        cursor = conn.cursor()
        if tenant_email_exists(conn, g.vendor_id, username):
            return jsonify({"error": "Email address is already registered for this institution"}), 409
        account_key = tenant_username(conn, g.vendor_id, username)
        assert_capacity(conn, g.vendor_id, "staff_users")
        cursor.execute(
            """INSERT INTO system_users
               (username, login_email, password, password_plain, role, vendor_id, contact_phone, has_set_password, force_password_change)
               VALUES (?, ?, NULL, NULL, 'year_admin', ?, ?, 0, 0)""",
            (account_key, username, g.vendor_id, contact_phone),
        )
        replace_year_admin_scopes(conn, g.vendor_id, account_key, data.get("scopes"), g.username, g.user_role)
        conn.commit()
        log_audit("year_admin_created", {"username": username, "scope_count": len(data.get("scopes") or [])}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "username": username}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/year-admins/<path:username>/scopes", methods=["PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_year_admin_scope_update(username):
    role_error = _branch_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        normalized = normalize_login_email(username)
        data = request.get_json(silent=True) or {}
        new_username = normalize_login_email(data.get("username") or normalized)
        if not is_valid_login_email(new_username):
            return jsonify({"error": "A valid Year Admin email is required"}), 400
        contact_phone = normalize_optional_whatsapp(data.get("contact_phone"))
        ensure_academic_access_tables(conn)
        account_key = find_tenant_account_key(conn, g.vendor_id, normalized, "year_admin")
        if not account_key or not branch_admin_can_manage_year_admin(conn, g.vendor_id, g.username, account_key):
            return jsonify({"error": "Year Admin is outside your assigned branch", "code": "FORBIDDEN"}), 403
        new_username = rename_academic_admin(conn, g.vendor_id, account_key, new_username, "year_admin")
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE system_users
                  SET password = NULL, password_plain = NULL, contact_phone = ?,
                      has_set_password = 0, force_password_change = 0
                WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
                  AND LOWER(role) = 'year_admin'""",
            (contact_phone, g.vendor_id, new_username),
        )
        replace_year_admin_scopes(conn, g.vendor_id, new_username, data.get("scopes"), g.username, g.user_role)
        conn.commit()
        log_audit("year_admin_updated", {"previous_username": normalized, "username": new_username}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "username": normalize_login_email(data.get("username") or normalized)})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/year-admins/<path:username>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_year_admin_delete(username):
    role_error = _branch_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        acquire_vendor_mutation_locks(conn, [g.vendor_id])
        ensure_academic_access_tables(conn)
        normalized = normalize_login_email(username)
        account_key = find_tenant_account_key(conn, g.vendor_id, normalized, "year_admin")
        if not account_key or not branch_admin_can_manage_year_admin(conn, g.vendor_id, g.username, account_key):
            return jsonify({"error": "Year Admin is outside your assigned branch", "code": "FORBIDDEN"}), 403
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = 'year_admin'",
            (account_key, g.vendor_id),
        )
        if not cursor.fetchone():
            return jsonify({"error": "Year Admin account not found"}), 404
        cursor.execute("DELETE FROM active_sessions WHERE LOWER(username) = LOWER(?) AND vendor_id = ?", (account_key, g.vendor_id))
        cursor.execute("DELETE FROM academic_admin_scopes WHERE LOWER(username) = LOWER(?) AND vendor_id = ?", (account_key, g.vendor_id))
        cursor.execute(
            "DELETE FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = 'year_admin'",
            (account_key, g.vendor_id),
        )
        conn.commit()
        log_audit("year_admin_deleted", {"username": normalized}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@academic_bp.route("/academic/branch-admins", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_branch_admin_create():
    role_error = _institution_admin_error()
    if role_error:
        return role_error
    data = request.get_json(silent=True) or {}
    username = normalize_login_email(data.get("username"))
    if not is_valid_login_email(username):
        return jsonify({"error": "A valid Branch Admin email is required"}), 400
    try:
        contact_phone = normalize_optional_whatsapp(data.get("contact_phone"))
    except Exception as exc:
        return _error(exc)
    conn = get_db_connection()
    try:
        acquire_vendor_mutation_locks(conn, [g.vendor_id])
        ensure_academic_access_tables(conn)
        cursor = conn.cursor()
        if tenant_email_exists(conn, g.vendor_id, username):
            return jsonify({"error": "Email address is already registered for this institution"}), 409
        account_key = tenant_username(conn, g.vendor_id, username)
        assert_capacity(conn, g.vendor_id, "staff_users")
        cursor.execute(
            """INSERT INTO system_users
               (username, login_email, password, password_plain, role, vendor_id, contact_phone, has_set_password, force_password_change)
               VALUES (?, ?, NULL, NULL, 'branch_admin', ?, ?, 0, 0)""",
            (account_key, username, g.vendor_id, contact_phone),
        )
        replace_branch_admin_scopes(conn, g.vendor_id, account_key, data.get("scopes"), g.username)
        conn.commit()
        log_audit("branch_admin_created", {"username": username}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "username": username}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/branch-admins/<path:username>/scopes", methods=["PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_branch_admin_scope_update(username):
    role_error = _institution_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        normalized = normalize_login_email(username)
        data = request.get_json(silent=True) or {}
        new_username = normalize_login_email(data.get("username") or normalized)
        if not is_valid_login_email(new_username):
            return jsonify({"error": "A valid Branch Admin email is required"}), 400
        contact_phone = normalize_optional_whatsapp(data.get("contact_phone"))
        ensure_academic_access_tables(conn)
        new_username = rename_academic_admin(conn, g.vendor_id, normalized, new_username, "branch_admin")
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE system_users
                  SET password = NULL, password_plain = NULL, contact_phone = ?,
                      has_set_password = 0, force_password_change = 0
                WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
                  AND LOWER(role) = 'branch_admin'""",
            (contact_phone, g.vendor_id, new_username),
        )
        replace_branch_admin_scopes(conn, g.vendor_id, new_username, data.get("scopes"), g.username)
        conn.commit()
        log_audit("branch_admin_updated", {"previous_username": normalized, "username": new_username}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "username": normalize_login_email(data.get("username") or normalized)})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/branch-admins/<path:username>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_branch_admin_delete(username):
    role_error = _institution_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        normalized = normalize_login_email(username)
        ensure_academic_access_tables(conn)
        cursor = conn.cursor()
        account_key = find_tenant_account_key(conn, g.vendor_id, normalized, "branch_admin")
        if not account_key:
            return jsonify({"error": "Branch Admin account not found"}), 404
        cursor.execute(
            "SELECT 1 FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = 'branch_admin'",
            (account_key, g.vendor_id),
        )
        if not cursor.fetchone():
            return jsonify({"error": "Branch Admin account not found"}), 404
        cursor.execute("DELETE FROM active_sessions WHERE LOWER(username) = LOWER(?) AND vendor_id = ?", (account_key, g.vendor_id))
        cursor.execute("DELETE FROM academic_branch_admin_scopes WHERE LOWER(username) = LOWER(?) AND vendor_id = ?", (account_key, g.vendor_id))
        cursor.execute(
            "DELETE FROM system_users WHERE LOWER(username) = LOWER(?) AND vendor_id = ? AND LOWER(role) = 'branch_admin'",
            (account_key, g.vendor_id),
        )
        conn.commit()
        log_audit("branch_admin_deleted", {"username": normalized}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@academic_bp.route("/academic/timetable", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_timetable_save():
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic timetable permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_academic_access_tables(conn)
        entry_id = save_timetable_entry(conn, g.vendor_id, g.username, g.user_role, request.get_json(silent=True) or {})
        conn.commit()
        log_audit("academic_timetable_saved", {"entry_id": entry_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": entry_id})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/timetable-settings", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_timetable_settings_save():
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic timetable permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        settings = save_timetable_settings(
            conn,
            g.vendor_id,
            g.username,
            g.user_role,
            request.get_json(silent=True) or {},
        )
        conn.commit()
        log_audit(
            "academic_timetable_settings_saved",
            settings,
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "settings": settings})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/timetable/<int:entry_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_timetable_delete(entry_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic timetable permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_academic_access_tables(conn)
        delete_timetable_entry(conn, g.vendor_id, g.username, g.user_role, entry_id)
        conn.commit()
        log_audit("academic_timetable_deleted", {"entry_id": entry_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/event-types", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_event_type_save():
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic calendar permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        event_type_id = save_academic_event_type(
            conn, g.vendor_id, g.username, g.user_role, request.get_json(silent=True) or {},
        )
        conn.commit()
        log_audit("academic_event_type_saved", {"event_type_id": event_type_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": event_type_id})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/event-types/<int:event_type_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_event_type_delete(event_type_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic calendar permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_academic_access_tables(conn)
        delete_academic_event_type(conn, g.vendor_id, g.username, g.user_role, event_type_id)
        conn.commit()
        log_audit("academic_event_type_deleted", {"event_type_id": event_type_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/calendar-events", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_calendar_event_save():
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic calendar permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        event_id = save_academic_calendar_event(
            conn, g.vendor_id, g.username, g.user_role, request.get_json(silent=True) or {},
        )
        conn.commit()
        log_audit("academic_calendar_event_saved", {"event_id": event_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": event_id})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/calendar-events/<int:event_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_calendar_event_delete(event_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic calendar permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_academic_access_tables(conn)
        delete_academic_calendar_event(conn, g.vendor_id, g.username, g.user_role, event_id)
        conn.commit()
        log_audit("academic_calendar_event_deleted", {"event_id": event_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/schedule", methods=["GET"])
@require_auth()
@require_feature("academic_management", "classes", "bulk_image_attendance")
def academic_schedule_list():
    if g.user_role not in (ACADEMIC_ACCESS_ROLES | {"faculty"}):
        return jsonify({"error": "Academic schedule permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        items = list_resolved_academic_schedule(
            conn, g.vendor_id, g.username, g.user_role,
            request.args.get("date") or date.today().isoformat(),
            request.args.get("class_id"),
            assigned_to_me=request.args.get("assigned_to_me") == "1",
        )
        return jsonify({"success": True, "date": request.args.get("date") or date.today().isoformat(), "items": items})
    except Exception as exc:
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/institution-holidays", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_institution_holiday_save():
    role_error = _institution_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        holiday_id = save_institution_holiday(conn, g.vendor_id, g.username, request.get_json(silent=True) or {})
        conn.commit()
        log_audit("academic_institution_holiday_saved", {"holiday_id": holiday_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": holiday_id})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/institution-holidays/<int:holiday_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_institution_holiday_delete(holiday_id):
    role_error = _institution_admin_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        delete_institution_holiday(conn, g.vendor_id, holiday_id)
        conn.commit()
        log_audit("academic_institution_holiday_deleted", {"holiday_id": holiday_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/subjects", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_subject_save():
    if g.user_role != "year_admin":
        return jsonify({"error": "Year Admin permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        save_academic_subject(
            conn, g.vendor_id, g.username, request.get_json(silent=True) or {}, g.user_role,
        )
        conn.commit()
        log_audit("academic_subject_saved", {}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/subjects/<int:subject_id>", methods=["PATCH", "PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_subject_update(subject_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Year Admin permission required", "code": "FORBIDDEN"}), 403
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Subject name is required"}), 400
    conn = get_db_connection()
    try:
        update_academic_subject(
            conn, g.vendor_id, g.username, g.user_role, subject_id, name,
        )
        conn.commit()
        log_audit("academic_subject_updated", {"subject_id": subject_id, "name": name}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/subjects/<int:subject_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_subject_delete(subject_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Year Admin permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        delete_academic_subject(conn, g.vendor_id, g.username, subject_id, g.user_role)
        conn.commit()
        log_audit("academic_subject_deleted", {"subject_id": subject_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/faculty-assignments", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_faculty_assignment_create():
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic access permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        payload = request.get_json(silent=True) or {}
        assign_faculty(conn, g.vendor_id, g.username, g.user_role, payload)
        conn.commit()
        log_audit("faculty_academic_assignment_created", payload, target_vendor_id=g.vendor_id)
        return jsonify({"success": True}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/faculty-assignments/<int:assignment_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_faculty_assignment_delete(assignment_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic access permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        remove_faculty_assignment(conn, g.vendor_id, g.username, g.user_role, assignment_id)
        conn.commit()
        log_audit("faculty_academic_assignment_deleted", {"assignment_id": assignment_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/faculty-scope-assignments/<int:assignment_id>", methods=["PATCH", "PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_faculty_scope_assignment_update(assignment_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic access permission required", "code": "FORBIDDEN"}), 403
    data = request.get_json(silent=True) or {}
    conn = get_db_connection()
    try:
        remove_faculty_scope_assignment(
            conn, g.vendor_id, g.username, g.user_role, assignment_id,
        )
        assign_faculty(conn, g.vendor_id, g.username, g.user_role, data)
        conn.commit()
        log_audit("faculty_scope_assignment_updated", {"assignment_id": assignment_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/faculty-logins/<path:username>", methods=["PATCH", "PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_faculty_login_update(username):
    if g.user_role != "year_admin":
        return jsonify({"error": "Year Admin permission required", "code": "FORBIDDEN"}), 403
    data = request.get_json(silent=True) or {}
    new_username = normalize_login_email(data.get("username"))
    if new_username and not is_valid_login_email(new_username):
        return jsonify({"error": "A valid faculty email is required"}), 400
    conn = get_db_connection()
    try:
        if not year_admin_has_active_scope(conn, g.vendor_id, g.username):
            return jsonify({"error": "An active academic year scope is required", "code": "FORBIDDEN"}), 403
        with conn.cursor() as cur:
            if new_username and new_username != username.lower():
                cur.execute(
                    "UPDATE system_users SET username = %s WHERE LOWER(username) = LOWER(%s) AND vendor_id = %s AND LOWER(role) = 'faculty'",
                    (new_username, username, g.vendor_id),
                )
            cur.execute(
                """UPDATE system_users
                      SET password = NULL, password_plain = NULL,
                          has_set_password = 0, force_password_change = 0
                    WHERE LOWER(username) = LOWER(%s) AND vendor_id = %s
                      AND LOWER(role) = 'faculty'""",
                (new_username or username, g.vendor_id),
            )
        conn.commit()
        log_audit("faculty_login_updated", {"username": new_username or username}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/faculty-logins/<path:username>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_faculty_login_delete(username):
    if g.user_role != "year_admin":
        return jsonify({"error": "Year Admin permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        if not year_admin_has_active_scope(conn, g.vendor_id, g.username):
            return jsonify({"error": "An active academic year scope is required", "code": "FORBIDDEN"}), 403
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM system_users WHERE LOWER(username) = LOWER(%s) AND vendor_id = %s AND LOWER(role) = 'faculty'",
                (username, g.vendor_id),
            )
            if cur.rowcount == 0:
                return jsonify({"error": "Faculty login not found"}), 404
        conn.commit()
        log_audit("faculty_login_deleted", {"username": username}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/faculty-scope-assignments/<int:assignment_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_faculty_scope_assignment_delete(assignment_id):
    if g.user_role != "year_admin":
        return jsonify({"error": "Academic access permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        remove_faculty_scope_assignment(conn, g.vendor_id, g.username, g.user_role, assignment_id)
        conn.commit()
        log_audit("faculty_scope_assignment_deleted", {"assignment_id": assignment_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-queue", methods=["GET", "POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_queue():
    if g.user_role not in PROMOTION_ROLES:
        return jsonify({"error": "Promotion queue permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        if request.method == "GET":
            return jsonify({
                "success": True,
                "options": promotion_options(conn, g.vendor_id, g.username, g.user_role),
                "batches": list_promotion_batches(conn, g.vendor_id, g.username, g.user_role),
            })
        batch_id = create_promotion_batch(
            conn, g.vendor_id, g.username, g.user_role, request.get_json(silent=True) or {},
        )
        log_audit("promotion_queue_created", {"batch_id": batch_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": batch_id}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-notification-settings", methods=["GET", "PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_notification_settings():
    if g.user_role not in COLLEGE_ADMIN_ROLES:
        return jsonify({"error": "College Admin permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        if request.method == "GET":
            settings = get_promotion_notification_settings(conn, g.vendor_id, include_deliveries=True)
            return jsonify({"success": True, "settings": settings})
        settings = update_promotion_notification_settings(
            conn, g.vendor_id, request.get_json(silent=True) or {}, g.username,
        )
        log_audit("promotion_notification_settings_updated", {
            "email_enabled": settings["email_enabled"],
            "whatsapp_enabled": settings["whatsapp_enabled"],
        }, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "settings": settings})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-notification-deliveries/<int:delivery_id>/retry", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_notification_retry(delivery_id):
    if g.user_role not in COLLEGE_ADMIN_ROLES:
        return jsonify({"error": "College Admin permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        result = retry_promotion_notification_delivery(
            conn, g.vendor_id, delivery_id, g.username,
        )
        log_audit("promotion_notification_delivery_retried", {
            "delivery_id": delivery_id, **result,
        }, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, **result})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-queue/<int:batch_id>", methods=["PUT"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_queue_update(batch_id):
    if g.user_role not in PROMOTION_ROLES:
        return jsonify({"error": "Promotion queue permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        update_promotion_selection(
            conn, g.vendor_id, batch_id, g.username, g.user_role,
            request.get_json(silent=True) or {},
        )
        log_audit("promotion_queue_updated", {"batch_id": batch_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-queue/<int:batch_id>/submit", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_queue_submit(batch_id):
    if g.user_role not in PROMOTION_ROLES:
        return jsonify({"error": "Promotion queue permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        status = submit_promotion_batch(conn, g.vendor_id, batch_id, g.username, g.user_role)
        log_audit("promotion_queue_submitted", {"batch_id": batch_id, "status": status}, target_vendor_id=g.vendor_id)
        dispatch_promotion_notification(g.vendor_id, batch_id, status, g.username)
        return jsonify({"success": True, "status": status})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-queue/<int:batch_id>/cancel", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_queue_cancel(batch_id):
    if g.user_role not in PROMOTION_ROLES:
        return jsonify({"error": "Promotion queue permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        payload = request.get_json(silent=True) or {}
        reason = str(payload.get("reason") or "").strip()
        previous_status = cancel_promotion_batch(
            conn, g.vendor_id, batch_id, g.username, g.user_role, reason,
        )
        log_audit("promotion_queue_cancelled", {
            "batch_id": batch_id, "previous_status": previous_status,
            "reason": reason or None,
        }, target_vendor_id=g.vendor_id)
        if previous_status in {"YEAR_SUBMITTED", "SUBMITTED"}:
            dispatch_promotion_notification(
                g.vendor_id, batch_id, "REJECTED", g.username, reason=reason,
            )
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotion-queue/<int:batch_id>/apply", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_promotion_queue_apply(batch_id):
    if g.user_role not in COLLEGE_ADMIN_ROLES:
        return jsonify({"error": "College Admin approval is required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        results = apply_promotion_batch(conn, g.vendor_id, batch_id, g.username)
        graduated_count = sum(1 for item in results if item.get("action") == "graduate")
        log_audit(
            "promotion_queue_applied", {
                "batch_id": batch_id,
                "student_count": len(results),
                "promoted_count": len(results) - graduated_count,
                "graduated_count": graduated_count,
            },
            target_vendor_id=g.vendor_id,
        )
        dispatch_promotion_notification(
            g.vendor_id, batch_id, "APPLIED", g.username, results=results,
        )
        return jsonify({"success": True, "results": results})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/config", methods=["GET"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_config():
    if g.user_role not in (MANAGER_ROLES | {"year_admin", "branch_admin"}):
        return jsonify({"error": "Academic configuration permission required", "code": "FORBIDDEN"}), 403
    if not g.vendor_id:
        return jsonify({"error": "Vendor context is required", "code": "MISSING_VENDOR"}), 400
    conn = get_db_connection()
    try:
        config = list_academic_config(conn, g.vendor_id)
        if g.user_role == "year_admin":
            ensure_academic_access_tables(conn)
            cursor = conn.cursor()
            cursor.execute(
                """SELECT academic_session_id, program_id FROM academic_admin_scopes
                   WHERE vendor_id = ? AND LOWER(username) = LOWER(?) AND is_active = 1""",
                (g.vendor_id, g.username),
            )
            rows = cursor.fetchall() or []
            session_ids = {int(row[0]) for row in rows}
            all_programs = any(row[1] is None for row in rows)
            program_ids = {int(row[1]) for row in rows if row[1] is not None}
            config["sessions"] = [item for item in config["sessions"] if int(item["id"]) in session_ids]
            if not all_programs:
                config["programs"] = [item for item in config["programs"] if int(item["id"]) in program_ids]
        elif g.user_role == "branch_admin":
            ensure_academic_access_tables(conn)
            cursor = conn.cursor()
            cursor.execute(
                """SELECT academic_session_id, program_id FROM academic_branch_admin_scopes
                   WHERE vendor_id = ? AND LOWER(username) = LOWER(?) AND is_active = 1""",
                (g.vendor_id, g.username),
            )
            rows = cursor.fetchall() or []
            session_ids = {int(row[0]) for row in rows}
            program_ids = {int(row[1]) for row in rows}
            config["sessions"] = [item for item in config["sessions"] if int(item["id"]) in session_ids]
            config["programs"] = [item for item in config["programs"] if int(item["id"]) in program_ids]
        visible_session_ids = {int(item["id"]) for item in config["sessions"]}
        for program in config["programs"]:
            program["session_usage"] = [
                usage for usage in program.get("session_usage", [])
                if int(usage["id"]) in visible_session_ids
            ]
        return jsonify({"success": True, **config})
    finally:
        conn.close()

@academic_bp.route("/academic/sessions", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_session_create():
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        payload = request.get_json(silent=True) or {}
        copy_from = payload.get("copy_from_session_id")
        ensure_academic_access_tables(conn)
        if (
            copy_from in (None, "")
            and payload.get("copy_previous_setup", True) is not False
        ):
            cursor = conn.cursor()
            if vendor_vertical(cursor, g.vendor_id).strip().lower() == "tuition_bulk_attendance":
                cursor.execute(
                    "SELECT id FROM academic_sessions WHERE vendor_id = ? "
                    "AND status IN ('ACTIVE', 'CLOSED') "
                    "ORDER BY CASE status WHEN 'ACTIVE' THEN 0 ELSE 1 END, start_date DESC, id DESC LIMIT 1",
                    (g.vendor_id,),
                )
                previous = cursor.fetchone()
                if previous:
                    copy_from = int(previous[0])
                    payload["copy_from_session_id"] = copy_from
        if copy_from not in (None, "") and str(payload.get("status") or "PLANNED").strip().upper() != "PLANNED":
            raise AcademicLifecycleError(
                "Create the copied session as Planned, review it, and then activate it",
                "SESSION_COPY_REQUIRES_PLANNED",
                409,
            )
        session_id = create_academic_session(
            conn, g.vendor_id, payload, g.username, commit=False,
        )
        copied = None
        if copy_from not in (None, ""):
            copied = copy_academic_session_configuration(
                conn, g.vendor_id, copy_from, session_id, g.username, ensure=False,
            )
        conn.commit()
        log_audit(
            "academic_session_created",
            {"session_id": session_id, "copy_from_session_id": copy_from, "copied": copied},
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "id": session_id, "copied": copied}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/sessions/<int:session_id>", methods=["PATCH"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_session_update(session_id):
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        payload = request.get_json(silent=True) or {}
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id FROM academic_sessions WHERE vendor_id = ? AND status = 'ACTIVE' AND id <> ?",
            (g.vendor_id, session_id),
        )
        source_row = cursor.fetchone()
        source_session_id = int(source_row[0]) if source_row else None
        activating = str(payload.get("status") or "").strip().upper() == "ACTIVE"
        tuition_rollover = (
            activating
            and source_session_id is not None
            and vendor_vertical(cursor, g.vendor_id).strip().lower() == "tuition_bulk_attendance"
            and payload.get("auto_promote", True) is not False
        )
        update_academic_session(conn, g.vendor_id, session_id, payload, commit=not tuition_rollover)
        promotion_results = []
        if tuition_rollover:
            preview = promotion_preview(conn, g.vendor_id, source_session_id, session_id)
            decisions = [
                {
                    "person_id": row["person_id"],
                    "action": row["suggested_action"],
                    "reason": "Automatic academic-year rollover",
                }
                for row in preview
            ]
            promotion_results = execute_promotions(
                conn, g.vendor_id, source_session_id, session_id, decisions, g.username,
            )
        log_audit(
            "academic_session_updated",
            {
                "session_id": session_id,
                "automatic_rollover": tuition_rollover,
                "promoted": sum(1 for row in promotion_results if row.get("action") == "promote"),
                "graduated": sum(1 for row in promotion_results if row.get("action") == "graduate"),
            },
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "promotion_results": promotion_results})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/sessions/<int:session_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_session_delete(session_id):
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        cur = conn.cursor()
        cur.execute(
            """SELECT COUNT(*) FROM academic_promotion_batches
               WHERE vendor_id = ? AND (source_session_id = ? OR target_session_id = ?)""",
            (g.vendor_id, session_id, session_id),
        )
        if int(cur.fetchone()[0] or 0):
            return jsonify({"error": "This session is used by a promotion queue and cannot be deleted"}), 409
        deleted = delete_planned_academic_session(conn, g.vendor_id, session_id)
        conn.commit()
        log_audit("academic_session_deleted", {"session_id": session_id, **deleted}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/programs", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_program_create():
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        program_id = create_academic_program(
            conn, g.vendor_id, request.get_json(silent=True) or {}, g.username,
        )
        log_audit("academic_program_created", {"program_id": program_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, "id": program_id}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/programs/<int:program_id>", methods=["PATCH"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_program_update(program_id):
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        update_academic_program(conn, g.vendor_id, program_id, request.get_json(silent=True) or {})
        log_audit("academic_program_updated", {"program_id": program_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/programs/<int:program_id>", methods=["DELETE"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_program_delete(program_id):
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        ensure_promotion_queue_tables(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM academic_promotion_batches WHERE vendor_id = %s AND program_id = %s",
                (g.vendor_id, program_id),
            )
            if int(cur.fetchone()[0] or 0):
                return jsonify({"error": "This program is used by a promotion queue and cannot be deleted"}), 409
            cur.execute(
                "SELECT COUNT(*) FROM academic_branch_admin_scopes WHERE vendor_id = %s AND program_id = %s",
                (g.vendor_id, program_id),
            )
            if int(cur.fetchone()[0] or 0):
                return jsonify({"error": "Remove Branch Admin scopes for this program before deleting it"}), 409
            cur.execute(
                "SELECT COUNT(*) FROM classes WHERE vendor_id = %s AND program_id = %s",
                (g.vendor_id, program_id),
            )
            if int(cur.fetchone()[0] or 0):
                return jsonify({"error": "Remove this program's classes before deleting it"}), 409
            cur.execute(
                "DELETE FROM academic_event_types WHERE vendor_id = %s AND program_id = %s",
                (g.vendor_id, program_id),
            )
            cur.execute(
                "DELETE FROM academic_subjects WHERE vendor_id = %s AND program_id = %s",
                (g.vendor_id, program_id),
            )
            cur.execute(
                "DELETE FROM academic_programs WHERE id = %s AND vendor_id = %s",
                (program_id, g.vendor_id),
            )
            if cur.rowcount == 0:
                return jsonify({"error": "Academic program not found"}), 404
        conn.commit()
        log_audit("academic_program_deleted", {"program_id": program_id}, target_vendor_id=g.vendor_id)
        return jsonify({"success": True})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/enrollments", methods=["GET", "POST"])
@require_auth()
@require_feature("academic_management", "classes")
def academic_enrollments():
    role_error = _manager_error()
    if role_error:
        return role_error
    conn = get_db_connection()
    try:
        if request.method == "GET":
            person_id = request.args.get("person_id", type=int)
            session_id = request.args.get("session_id", type=int)
            active_only = request.args.get("active_only") in {"1", "true", "yes"}
            return jsonify({
                "success": True,
                "enrollments": list_enrollments(conn, g.vendor_id, person_id, session_id, active_only),
            })
        data = request.get_json(silent=True) or {}
        person_id = data.get("person_id")
        if person_id is None:
            raise AcademicLifecycleError("person_id is required")
        enrollment, result = enroll_student(
            conn, g.vendor_id, int(person_id), data, g.username, source="MANUAL",
        )
        log_audit(
            "student_enrollment_saved",
            {"person_id": int(person_id), "enrollment_id": enrollment["id"], "result": result},
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "result": result, "enrollment": enrollment}), 201 if result == "created" else 200
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/enrollments/transfer", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def transfer_student_enrollment():
    """Move a student to a new academic class without rewriting history."""
    if g.user_role not in (INSTITUTION_ADMIN_ROLES | {"year_admin"}):
        return jsonify({"error": "Student transfer permission required", "code": "FORBIDDEN"}), 403
    data = request.get_json(silent=True) or {}
    try:
        person_id = int(data.get("person_id"))
        class_id = int(data.get("class_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "A valid student and target class are required", "code": "VALIDATION_ERROR"}), 400
    reason = " ".join(str(data.get("change_reason") or "").strip().split())
    if len(reason) < 5 or len(reason) > 255:
        return jsonify({"error": "Enter a transfer reason between 5 and 255 characters", "code": "VALIDATION_ERROR"}), 400
    try:
        effective_from = date.fromisoformat(str(data.get("effective_from") or "")[:10]).isoformat()
    except ValueError:
        return jsonify({"error": "A valid transfer effective date is required", "code": "VALIDATION_ERROR"}), 400

    conn = get_db_connection()
    try:
        if g.user_role == "year_admin":
            if not branch_admin_can_access_student(
                conn, g.vendor_id, g.username, person_id, g.user_role,
            ):
                return jsonify({"error": "The student is outside your assigned academic year", "code": "FORBIDDEN"}), 403
            if not class_in_academic_actor_scope(
                conn, g.vendor_id, g.username, g.user_role, class_id,
            ):
                return jsonify({"error": "The target class is outside your assigned academic year", "code": "FORBIDDEN"}), 403

        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, class_id, academic_session_id FROM student_enrollments "
            "WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
            (g.vendor_id, person_id),
        )
        current = cursor.fetchone()
        if not current:
            raise AcademicLifecycleError("The student has no active enrollment to transfer", "ACTIVE_ENROLLMENT_NOT_FOUND", 409)
        if current[1] is not None and int(current[1]) == class_id:
            raise AcademicLifecycleError("Select a different target class", "TRANSFER_TARGET_UNCHANGED", 409)
        cursor.execute(
            "SELECT c.academic_session_id, c.program_id, c.year_of_study, c.semester, c.division "
            "FROM classes c WHERE c.id = ? AND c.vendor_id = ? AND COALESCE(c.status, 'ACTIVE') = 'ACTIVE'",
            (class_id, g.vendor_id),
        )
        target = cursor.fetchone()
        if not target:
            raise AcademicLifecycleError("The target class was not found", "CLASS_NOT_FOUND", 404)
        if int(current[2]) != int(target[0]):
            raise AcademicLifecycleError(
                "Use the Promotion Queue to move a student into another academic session",
                "PROMOTION_QUEUE_REQUIRED",
                409,
            )
        payload = {
            "academic_session_id": target[0],
            "program_id": target[1],
            "year_of_study": target[2],
            "semester": target[3],
            "division": target[4],
            "class_id": class_id,
            "roll_number": data.get("roll_number"),
            "effective_from": effective_from,
            "change_reason": reason,
        }
        enrollment, result = enroll_student(
            conn, g.vendor_id, person_id, payload, g.username,
            source="TRANSFER", previous_status="TRANSFERRED", force_transition=True,
        )
        log_audit(
            "student_transferred",
            {
                "heading": "Student transferred",
                "person_id": person_id,
                "target_class_id": class_id,
                "enrollment_id": enrollment["id"],
                "effective_from": enrollment["effective_from"],
                "reason": reason,
            },
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "result": result, "enrollment": enrollment}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/students/<int:person_id>/enrollment-history", methods=["GET"])
@require_auth()
@require_feature("academic_management", "classes")
def student_enrollment_history(person_id):
    """Show every academic home and correction without rewriting old rows."""
    if g.user_role not in (INSTITUTION_ADMIN_ROLES | {"branch_admin", "year_admin"}):
        return jsonify({"error": "Student history permission required", "code": "FORBIDDEN"}), 403
    conn = get_db_connection()
    try:
        if g.user_role in {"branch_admin", "year_admin"} and not branch_admin_can_access_student(
            conn, g.vendor_id, g.username, person_id, g.user_role,
        ):
            return jsonify({"error": "The student is outside your assigned academic scope", "code": "FORBIDDEN"}), 403
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name FROM faces WHERE id = ? AND vendor_id = ?",
            (person_id, g.vendor_id),
        )
        person = cursor.fetchone()
        if not person:
            return jsonify({"error": "Student was not found", "code": "STUDENT_NOT_FOUND"}), 404
        history = list_enrollment_history(conn, g.vendor_id, person_id)
        return jsonify({
            "success": True,
            "student": {"id": int(person[0]), "name": person[1]},
            **history,
        })
    finally:
        conn.close()


@academic_bp.route("/academic/enrollments/correct", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def correct_student_enrollment():
    """Replace an incorrect active enrollment while preserving it as CORRECTED."""
    if g.user_role not in (INSTITUTION_ADMIN_ROLES | {"year_admin"}):
        return jsonify({"error": "Enrollment correction permission required", "code": "FORBIDDEN"}), 403
    data = request.get_json(silent=True) or {}
    try:
        person_id = int(data.get("person_id"))
        class_id = int(data.get("class_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "A valid student and corrected class are required", "code": "VALIDATION_ERROR"}), 400
    reason = " ".join(str(data.get("change_reason") or "").strip().split())
    if len(reason) < 10 or len(reason) > 255:
        return jsonify({"error": "Enter a correction reason between 10 and 255 characters", "code": "VALIDATION_ERROR"}), 400
    try:
        effective_from = date.fromisoformat(str(data.get("effective_from") or "")[:10]).isoformat()
    except ValueError:
        return jsonify({"error": "A valid correction effective date is required", "code": "VALIDATION_ERROR"}), 400

    conn = get_db_connection()
    try:
        if g.user_role == "year_admin":
            if not branch_admin_can_access_student(
                conn, g.vendor_id, g.username, person_id, g.user_role,
            ):
                return jsonify({"error": "The student is outside your assigned academic year", "code": "FORBIDDEN"}), 403
            if not class_in_academic_actor_scope(
                conn, g.vendor_id, g.username, g.user_role, class_id,
            ):
                return jsonify({"error": "The corrected class is outside your assigned academic year", "code": "FORBIDDEN"}), 403

        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, class_id, academic_session_id, program_id, year_of_study, semester, division, "
            "roll_number, status, effective_from, effective_to FROM student_enrollments "
            "WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
            (g.vendor_id, person_id),
        )
        current = cursor.fetchone()
        if not current:
            raise AcademicLifecycleError(
                "The student has no active enrollment to correct",
                "ACTIVE_ENROLLMENT_NOT_FOUND", 409,
            )
        before_columns = [
            "id", "class_id", "academic_session_id", "program_id", "year_of_study",
            "semester", "division", "roll_number", "status", "effective_from", "effective_to",
        ]
        before = dict(zip(before_columns, current))
        cursor.execute(
            "SELECT academic_session_id, program_id, year_of_study, semester, division "
            "FROM classes WHERE id = ? AND vendor_id = ? AND COALESCE(status, 'ACTIVE') = 'ACTIVE'",
            (class_id, g.vendor_id),
        )
        target = cursor.fetchone()
        if not target:
            raise AcademicLifecycleError("The corrected class was not found", "CLASS_NOT_FOUND", 404)
        payload = {
            "academic_session_id": target[0], "program_id": target[1],
            "year_of_study": target[2], "semester": target[3], "division": target[4],
            "class_id": class_id, "roll_number": data.get("roll_number"),
            "effective_from": effective_from, "change_reason": reason,
        }
        enrollment, result = enroll_student(
            conn, g.vendor_id, person_id, payload, g.username,
            source="CORRECTION", previous_status="CORRECTED", force_transition=True,
        )
        log_audit(
            "student_enrollment_corrected",
            {
                "heading": "Student enrollment corrected",
                "module": "student_enrollment",
                "person_id": person_id,
                "reason": reason,
                "before": before,
                "after": enrollment,
            },
            target_vendor_id=g.vendor_id,
        )
        return jsonify({"success": True, "result": result, "enrollment": enrollment}), 201
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotions/preview", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def promotions_preview():
    role_error = _manager_error()
    if role_error:
        return role_error
    data = request.get_json(silent=True) or {}
    conn = get_db_connection()
    try:
        source = int(data.get("source_session_id"))
        target = int(data.get("target_session_id"))
        return jsonify({
            "success": True,
            "students": promotion_preview(conn, g.vendor_id, source, target),
        })
    except (TypeError, ValueError):
        return jsonify({"error": "source_session_id and target_session_id are required", "code": "VALIDATION_ERROR"}), 400
    except Exception as exc:
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/promotions/execute", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def promotions_execute():
    role_error = _manager_error()
    if role_error:
        return role_error
    return jsonify({
        "error": "Direct promotion is disabled. Prepare and approve a Promotion Queue instead.",
        "code": "PROMOTION_QUEUE_REQUIRED",
    }), 409


# ---------------------------------------------------------------------------
# Tuition Bulk Attendance: Program-Wise Bulk Update, Preview, Promote & Undo
# ---------------------------------------------------------------------------

def _tuition_only_error(conn):
    cursor = conn.cursor()
    if vendor_vertical(cursor, g.vendor_id).strip().lower() != "tuition_bulk_attendance":
        return jsonify({
            "error": "This endpoint is available for Tuition Bulk Attendance vendors only.",
            "code": "TUITION_ONLY",
        }), 403
    return None


@academic_bp.route("/academic/tuition/programs-summary", methods=["GET"])
@require_auth()
@require_feature("academic_management", "classes")
def tuition_programs_summary():
    if not getattr(g, "vendor_id", None):
        return jsonify({"error": "Vendor context is required", "code": "FORBIDDEN"}), 403
    from services.tuition_promotion_service import list_programs_with_counts
    conn = get_db_connection()
    try:
        v_err = _tuition_only_error(conn)
        if v_err:
            return v_err
        return jsonify({"success": True, "programs": list_programs_with_counts(conn, g.vendor_id)})
    except Exception as exc:
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/tuition/students/bulk-update", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def tuition_students_bulk_update():
    role_error = _manager_error()
    if role_error:
        return role_error
    from services.tuition_promotion_service import bulk_update_students_program_year
    conn = get_db_connection()
    try:
        v_err = _tuition_only_error(conn)
        if v_err:
            return v_err
        payload = request.get_json(silent=True) or {}
        result = bulk_update_students_program_year(
            conn,
            g.vendor_id,
            payload.get("person_ids") or [],
            program_id=payload.get("program_id"),
            branch=payload.get("branch"),
            academic_year=payload.get("academic_year"),
        )
        log_audit("tuition_students_bulk_updated", {
            "count": result["updated_count"],
            "program_id": payload.get("program_id"),
            "branch": payload.get("branch"),
            "academic_year": payload.get("academic_year"),
        }, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, **result})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/tuition/promotions/preview", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def tuition_promotions_preview():
    role_error = _manager_error()
    if role_error:
        return role_error
    from services.tuition_promotion_service import preview_tuition_promotion
    conn = get_db_connection()
    try:
        v_err = _tuition_only_error(conn)
        if v_err:
            return v_err
        payload = request.get_json(silent=True) or {}
        preview = preview_tuition_promotion(
            conn,
            g.vendor_id,
            payload.get("academic_cycle"),
            program_id=payload.get("program_id"),
        )
        return jsonify({"success": True, **preview})
    except Exception as exc:
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/tuition/promotions/execute", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def tuition_promotions_execute():
    role_error = _manager_error()
    if role_error:
        return role_error
    from services.tuition_promotion_service import (
        execute_tuition_promotion,
        list_tuition_promotion_batches,
    )
    conn = get_db_connection()
    try:
        v_err = _tuition_only_error(conn)
        if v_err:
            return v_err
        payload = request.get_json(silent=True) or {}
        result = execute_tuition_promotion(
            conn,
            g.vendor_id,
            payload.get("academic_cycle"),
            program_id=payload.get("program_id"),
            actor=getattr(g, "username", "admin"),
            notes=payload.get("notes"),
        )
        log_audit("tuition_year_promotion_executed", result, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, **result, "batches": list_tuition_promotion_batches(conn, g.vendor_id)})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/tuition/promotions/history", methods=["GET"])
@require_auth()
@require_feature("academic_management", "classes")
def tuition_promotions_history():
    if not getattr(g, "vendor_id", None):
        return jsonify({"error": "Vendor context is required", "code": "FORBIDDEN"}), 403
    from services.tuition_promotion_service import list_tuition_promotion_batches
    conn = get_db_connection()
    try:
        v_err = _tuition_only_error(conn)
        if v_err:
            return v_err
        return jsonify({"success": True, "batches": list_tuition_promotion_batches(conn, g.vendor_id)})
    except Exception as exc:
        return _error(exc)
    finally:
        conn.close()


@academic_bp.route("/academic/tuition/promotions/<int:batch_id>/undo", methods=["POST"])
@require_auth()
@require_feature("academic_management", "classes")
def tuition_promotions_undo(batch_id):
    role_error = _manager_error()
    if role_error:
        return role_error
    from services.tuition_promotion_service import (
        list_tuition_promotion_batches,
        undo_tuition_promotion_batch,
    )
    conn = get_db_connection()
    try:
        v_err = _tuition_only_error(conn)
        if v_err:
            return v_err
        result = undo_tuition_promotion_batch(conn, g.vendor_id, batch_id, actor=getattr(g, "username", "admin"))
        log_audit("tuition_year_promotion_reverted", result, target_vendor_id=g.vendor_id)
        return jsonify({"success": True, **result, "batches": list_tuition_promotion_batches(conn, g.vendor_id)})
    except Exception as exc:
        conn.rollback()
        return _error(exc)
    finally:
        conn.close()
