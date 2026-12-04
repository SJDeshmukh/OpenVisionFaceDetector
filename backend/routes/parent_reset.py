from flask import Blueprint, g, jsonify, request
import html
import json
import logging
import os
import sqlite3
import threading

from db_factory import get_db_connection
from services.auth_service import authenticate_vendor_access, verify_token


logger = logging.getLogger(__name__)
parent_reset_bp = Blueprint("parent_reset_bp", __name__)

_FACE_RESET_DISABLED_VERTICALS = {"daily_wages", "wages", "factory", "enterprise"}
_FACE_RESET_ADMIN_ROLES = {"super_admin", "vendor_admin", "admin", "owner"}


def _row_value(row, key, index):
    return row[key] if hasattr(row, "keys") else row[index]


def _ensure_face_reset_supported(cursor, vendor_id):
    if not vendor_id:
        return None
    cursor.execute("SELECT vertical FROM vendors WHERE id = ?", (vendor_id,))
    row = cursor.fetchone()
    vertical = str(row[0] if row else "").strip().lower()
    if vertical in _FACE_RESET_DISABLED_VERTICALS:
        return jsonify({"error": "Face reset is not available for this business type"}), 404
    cursor.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
    row = cursor.fetchone()
    try:
        raw_features = row[0] if row else []
        features = raw_features if isinstance(raw_features, (list, tuple, set)) else json.loads(raw_features or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        features = []

    is_supported_vertical = vertical in {"hostel", "school", "education", "college", "university"}
    has_feature = any(feature in features for feature in ("parent_login", "face_reset", "leave_management"))
    if not (is_supported_vertical or has_feature):
        return jsonify({"error": "Face reset is not enabled for this business"}), 404
    return None


def _require_face_reset_admin(vendor_id):
    if getattr(g, "user_role", None) not in _FACE_RESET_ADMIN_ROLES:
        return jsonify({"error": "Only an authorized administrator can manage parent face resets"}), 403
    staff_token = request.headers.get("X-Leave-Staff-Token")
    if staff_token:
        staff_data = verify_token(staff_token)
        if (
            not staff_data
            or staff_data.get("role") != "leave_staff"
            or str(staff_data.get("vendor_id")) != str(vendor_id)
            or str(staff_data.get("staff_role") or "").strip().lower() != "rector"
        ):
            return jsonify({"error": "Rector approval is required for parent face resets"}), 403

        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT role FROM leave_staff WHERE id = ? AND vendor_id = ?",
                (staff_data.get("staff_id"), vendor_id),
            )
            staff_row = cursor.fetchone()
            if not staff_row or str(_row_value(staff_row, "role", 0) or "").strip().lower() != "rector":
                return jsonify({"error": "This rector session is no longer valid"}), 403
        finally:
            conn.close()
    return None


def _send_rector_reset_email_async(vendor_id, request_id):
    """Send after commit so an email outage never delays or rolls back the request."""
    def _worker():
        conn = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT fr.reason, fr.created_at, pu.username, pu.student_number,
                       f.name, v.company_name
                FROM face_reset_requests fr
                JOIN parent_users pu ON pu.id = fr.parent_id AND pu.vendor_id = fr.vendor_id
                LEFT JOIN faces f ON f.id = pu.selected_person_id AND f.vendor_id = fr.vendor_id
                LEFT JOIN vendors v ON v.id = fr.vendor_id
                WHERE fr.id = ? AND fr.vendor_id = ?
                """,
                (request_id, vendor_id),
            )
            request_row = cursor.fetchone()
            if not request_row:
                return

            cursor.execute(
                """
                SELECT name, email
                FROM leave_staff
                WHERE vendor_id = ?
                  AND LOWER(TRIM(role)) = 'rector'
                  AND email IS NOT NULL AND TRIM(email) <> ''
                ORDER BY id
                """,
                (vendor_id,),
            )
            recipients = [
                {
                    "name": _row_value(row, "name", 0) or "Rector",
                    "email": str(_row_value(row, "email", 1) or "").strip(),
                }
                for row in (cursor.fetchall() or [])
            ]

            # Some tenants use the vendor administrator as rector without a
            # separate leave_staff record. Keep that safe operational fallback.
            if not recipients:
                cursor.execute(
                    """
                    SELECT username
                    FROM system_users
                    WHERE vendor_id = ?
                      AND LOWER(TRIM(role)) IN ('vendor_admin', 'admin', 'owner')
                      AND username LIKE '%@%'
                    ORDER BY CASE WHEN LOWER(TRIM(role)) = 'vendor_admin' THEN 0 ELSE 1 END, username
                    """,
                    (vendor_id,),
                )
                recipients = [
                    {"name": "Administrator", "email": str(_row_value(row, "username", 0)).strip()}
                    for row in (cursor.fetchall() or [])
                ]

            reason = str(_row_value(request_row, "reason", 0) or "Parent requested a face replacement")
            created_at = str(_row_value(request_row, "created_at", 1) or "")
            parent_username = str(_row_value(request_row, "username", 2) or "Parent")
            student_number = str(_row_value(request_row, "student_number", 3) or "Not available")
            student_name = str(_row_value(request_row, "name", 4) or "Student")
            vendor_name = str(_row_value(request_row, "company_name", 5) or "TapInX")
        except Exception:
            logger.exception("Unable to prepare rector email for parent face reset request %s", request_id)
            return
        finally:
            if conn is not None:
                conn.close()

        if not recipients:
            logger.warning("No rector or administrator email is configured for vendor %s", vendor_id)
            return

        portal_url = (
            os.environ.get("TAPINX_PORTAL_URL")
            or os.environ.get("FRONTEND_URL")
            or "https://tapinx.in"
        ).strip().rstrip("/")
        if "openvisionx.in" in portal_url:
            portal_url = "https://tapinx.in"
        portal_link = f"{portal_url}/?redirect=/face-reset-requests"
        subject = f"Parent face reset request #{request_id} · {student_name}"

        from services.email_service import send_email

        for recipient in recipients:
            text_body = f"""Hello {recipient['name']},

A parent has requested permission to replace the registered face used for leave approvals.

Student: {student_name}
Student ID: {student_number}
Parent login: {parent_username}
Reason: {reason}
Requested on: {created_at}

Review the request in TapInX:
{portal_link}

The existing face remains active until an authorized administrator approves this request. After approval, the parent must complete a new live face registration before approving or rejecting leave requests.

Regards,
{vendor_name}
"""
            html_body = f"""
            <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:600px;margin:0 auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;background:#fff;color:#1e293b">
              <h2 style="margin:0 0 8px">TapInX · Parent face reset request</h2>
              <p style="margin:0 0 20px;color:#64748b">A parent is asking to replace the face used for leave approvals.</p>
              <table style="width:100%;border-collapse:collapse;background:#f8fafc;border-radius:8px">
                <tr><td style="padding:10px;color:#64748b">Student</td><td style="padding:10px;font-weight:600">{html.escape(student_name)}</td></tr>
                <tr><td style="padding:10px;color:#64748b">Student ID</td><td style="padding:10px;font-weight:600">{html.escape(student_number)}</td></tr>
                <tr><td style="padding:10px;color:#64748b">Parent login</td><td style="padding:10px">{html.escape(parent_username)}</td></tr>
                <tr><td style="padding:10px;color:#64748b">Reason</td><td style="padding:10px">{html.escape(reason)}</td></tr>
              </table>
              <p style="margin:20px 0;color:#475569">The current face stays active until you approve this request. Approval removes it and requires a new live registration.</p>
              <p style="text-align:center;margin:24px 0 8px"><a href="{html.escape(portal_link, quote=True)}" style="display:inline-block;background:#6d28d9;color:#fff;text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:700">Review face reset request</a></p>
            </div>
            """
            try:
                send_email(
                    subject=subject,
                    text_body=text_body,
                    recipient=recipient["email"],
                    html_body=html_body,
                    vendor_id=vendor_id,
                    email_type="parent_face_reset",
                )
            except Exception:
                logger.exception("Unable to send parent face reset email to %s", recipient["email"])

    threading.Thread(target=_worker, daemon=True).start()


@parent_reset_bp.route("/parents/face-reset-request", methods=["POST"])
def request_face_reset():
    token_vendor_id, auth_error = authenticate_vendor_access()
    if auth_error:
        return auth_error
    if getattr(g, "user_role", None) != "parent":
        return jsonify({"error": "Parent access is required"}), 401

    request_data = request.get_json(silent=True) or {}
    reason = str(request_data.get("reason") or "").strip() or "Parent requested a face replacement from the web portal"
    if len(reason) > 500:
        return jsonify({"error": "Please keep the reason under 500 characters"}), 400

    username = str(getattr(g, "username", "") or "").strip()
    if not username or not token_vendor_id:
        return jsonify({"error": "Your parent session is incomplete. Please sign in again."}), 401

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        parent_query = """
            SELECT id, vendor_id, student_number, selected_person_id,
                   face_image, face_template, face_server_template
            FROM parent_users
            WHERE username = ? AND vendor_id = ?
        """
        if is_pg:
            parent_query += " FOR UPDATE"
        cursor.execute(parent_query, (username, token_vendor_id))
        parent_row = cursor.fetchone()

        if not parent_row:
            return jsonify({"error": "Parent account was not found"}), 404

        parent_id = _row_value(parent_row, "id", 0)
        vendor_id = _row_value(parent_row, "vendor_id", 1)
        face_registered = any(_row_value(parent_row, key, index) for key, index in (
            ("face_image", 4), ("face_template", 5), ("face_server_template", 6)
        ))
        if not face_registered:
            return jsonify({"error": "No registered parent face needs to be reset"}), 409

        unsupported = _ensure_face_reset_supported(cursor, vendor_id)
        if unsupported:
            return unsupported

        cursor.execute(
            "SELECT id, created_at FROM face_reset_requests WHERE parent_id = ? AND vendor_id = ? AND status = 'pending'",
            (parent_id, vendor_id),
        )
        pending_row = cursor.fetchone()
        if pending_row:
            return jsonify({
                "status": "pending",
                "request_id": _row_value(pending_row, "id", 0),
                "message": "Your face reset request is already waiting for rector approval.",
            }), 409

        cursor.execute(
            "INSERT INTO face_reset_requests (vendor_id, parent_id, reason, status) VALUES (?, ?, ?, 'pending')",
            (vendor_id, parent_id, reason),
        )
        request_id = cursor.lastrowid
        if not request_id:
            cursor.execute(
                "SELECT id FROM face_reset_requests WHERE parent_id = ? AND vendor_id = ? AND status = 'pending' ORDER BY created_at DESC LIMIT 1",
                (parent_id, vendor_id),
            )
            created_row = cursor.fetchone()
            request_id = _row_value(created_row, "id", 0) if created_row else None
        conn.commit()
        if request_id:
            _send_rector_reset_email_async(vendor_id, request_id)
        try:
            from services.parent_security_notification_service import notify_parent_security_event_async
            notify_parent_security_event_async(vendor_id, parent_id, "reset_requested")
        except Exception:
            logger.warning("Unable to queue parent reset acknowledgement", exc_info=True)
        return jsonify({
            "status": "success",
            "request_id": request_id,
            "message": "Request sent to the rector. Your current face remains active until approval.",
        })
    except Exception:
        conn.rollback()
        logger.exception("Unable to submit parent face reset request")
        return jsonify({"error": "Unable to send the face reset request. Please try again."}), 500
    finally:
        conn.close()


@parent_reset_bp.route("/admin/face-reset-requests", methods=["GET"])
def list_face_reset_requests():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    role_error = _require_face_reset_admin(vendor_id)
    if role_error:
        return role_error

    conn = get_db_connection()
    try:
        if not getattr(conn, "_is_pg", False):
            conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        unsupported = _ensure_face_reset_supported(cursor, vendor_id)
        if unsupported:
            return unsupported

        cursor.execute(
            """
            SELECT fr.*, pu.username AS parent_username, pu.student_number,
                   f.name AS student_name
            FROM face_reset_requests fr
            JOIN parent_users pu ON fr.parent_id = pu.id AND fr.vendor_id = pu.vendor_id
            LEFT JOIN faces f ON f.id = pu.selected_person_id AND f.vendor_id = fr.vendor_id
            WHERE fr.vendor_id = ? AND fr.status = 'pending'
            ORDER BY fr.created_at DESC
            """,
            (vendor_id,),
        )
        return jsonify({"status": "success", "requests": [dict(row) for row in cursor.fetchall()]})
    except Exception:
        logger.exception("Unable to fetch parent face reset requests")
        return jsonify({"error": "Unable to load face reset requests"}), 500
    finally:
        conn.close()


@parent_reset_bp.route("/admin/handle-face-reset", methods=["POST"])
def handle_face_reset():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    role_error = _require_face_reset_admin(vendor_id)
    if role_error:
        return role_error

    data = request.get_json(silent=True) or {}
    request_id = data.get("request_id")
    action = data.get("action")
    if not request_id or action not in {"approved", "rejected"}:
        return jsonify({"error": "Choose either approve or reject"}), 400

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        unsupported = _ensure_face_reset_supported(cursor, vendor_id)
        if unsupported:
            return unsupported

        lookup_query = "SELECT parent_id FROM face_reset_requests WHERE id = ? AND vendor_id = ? AND status = 'pending'"
        if getattr(conn, "_is_pg", False):
            lookup_query += " FOR UPDATE"
        cursor.execute(lookup_query, (request_id, vendor_id))
        row = cursor.fetchone()
        if not row:
            return jsonify({"error": "This request was not found or has already been processed"}), 404
        parent_id = _row_value(row, "parent_id", 0)

        parent_query = """
            SELECT face_image, face_template, face_server_template, face_server_model_version
            FROM parent_users
            WHERE id = ? AND vendor_id = ?
        """
        if getattr(conn, "_is_pg", False):
            parent_query += " FOR UPDATE"
        cursor.execute(parent_query, (parent_id, vendor_id))
        parent_row = cursor.fetchone()
        if not parent_row:
            conn.rollback()
            return jsonify({"error": "The linked parent account was not found"}), 404

        face_registered_before = any(
            _row_value(parent_row, key, index)
            for key, index in (
                ("face_image", 0),
                ("face_template", 1),
                ("face_server_template", 2),
            )
        )

        if action == "approved":
            cursor.execute(
                """
                UPDATE parent_users
                SET face_image = NULL, face_template = NULL,
                    face_server_template = NULL, face_server_model_version = NULL
                WHERE id = ? AND vendor_id = ?
                """,
                (parent_id, vendor_id),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                return jsonify({"error": "The linked parent account was not found"}), 404

        cursor.execute(
            "UPDATE face_reset_requests SET status = ? WHERE id = ? AND vendor_id = ? AND status = 'pending'",
            (action, request_id, vendor_id),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return jsonify({"error": "This request has already been processed"}), 409
        conn.commit()

        try:
            from services.parent_security_notification_service import notify_parent_security_event_async
            notify_parent_security_event_async(vendor_id, parent_id, f"reset_{action}")
        except Exception:
            logger.warning("Unable to queue parent reset decision notification", exc_info=True)

        if action == "approved":
            try:
                from app import socketio
                socketio.emit(
                    "parent_face_reset",
                    {"parent_id": parent_id, "status": "approved"},
                    room=f"vendor_{vendor_id}",
                )
            except Exception as socket_error:
                logger.warning("Parent face reset socket notification skipped: %s", socket_error)
            return jsonify({
                "status": "success",
                "message": "Face reset approved. The parent can now register a replacement face.",
            })

        return jsonify({
            "status": "success",
            "face_registered": bool(face_registered_before),
            "message": "Face reset request rejected. The existing face remains active.",
        })
    except Exception:
        conn.rollback()
        logger.exception("Unable to process parent face reset request")
        return jsonify({"error": "Unable to process the face reset request"}), 500
    finally:
        conn.close()
