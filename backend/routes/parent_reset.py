from flask import Blueprint, request, jsonify
from datetime import datetime
import json
import sqlite3
import logging
from db_factory import get_db_connection
from services.auth_service import authenticate_vendor_access, verify_token, extract_token

logger = logging.getLogger(__name__)
parent_reset_bp = Blueprint('parent_reset_bp', __name__)

_FACE_RESET_DISABLED_VERTICALS = {'daily_wages', 'wages', 'factory', 'enterprise'}

def _ensure_face_reset_supported(cursor, vendor_id):
    if not vendor_id:
        return None
    cursor.execute("SELECT vertical FROM vendors WHERE id = ?", (vendor_id,))
    row = cursor.fetchone()
    vertical = str(row[0] if row else '').strip().lower()
    if vertical in _FACE_RESET_DISABLED_VERTICALS:
        return jsonify({"error": "Face reset is not available for this business type"}), 404
    cursor.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
    row = cursor.fetchone()
    try:
        features = json.loads(row[0] or '[]') if row else []
    except (TypeError, ValueError, json.JSONDecodeError):
        features = []

    # In hostel and school/education verticals, parent login & face reset are supported capabilities.
    # Also support if 'parent_login', 'face_reset', or 'leave_management' is in features.
    is_supported_vertical = vertical in {'hostel', 'school', 'education', 'college', 'university'}
    has_feature = any(f in features for f in ('parent_login', 'face_reset', 'leave_management'))
    if not (is_supported_vertical or has_feature):
        return jsonify({"error": "Face reset is not enabled for this business"}), 404
    return None

@parent_reset_bp.route("/parents/face-reset-request", methods=["POST"])
def request_face_reset():
    auth_header = request.headers.get('Authorization')
    token = extract_token(auth_header) or request.cookies.get('token')
    data = verify_token(token)
    
    if not data or data.get('role') != 'parent':
        return jsonify({"error": "Unauthorized: Parent access required"}), 401
    
    req_data = request.json or {}
    reason = req_data.get("reason", "Parent requested face reset from mobile app")
    username = data.get('username')
    vendor_id = data.get('vendor_id')
    student_number = data.get('student_number')
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        # Resolve parent from username if vendor_id or student_number was missing
        parent_row = None
        if username:
            c.execute(
                "SELECT id, vendor_id, student_number, selected_person_id FROM parent_users WHERE username = ?",
                (username,)
            )
            parent_row = c.fetchone()
        
        if not parent_row and vendor_id and student_number:
            c.execute(
                "SELECT id, vendor_id, student_number, selected_person_id FROM parent_users WHERE vendor_id = ? AND student_number = ?",
                (vendor_id, student_number)
            )
            parent_row = c.fetchone()
            
        if not parent_row:
            return jsonify({"error": "Parent record not found"}), 404
            
        parent_id = parent_row[0]
        vendor_id = parent_row[1]
        student_number = parent_row[2]
        associated_person_id = parent_row[3]

        unsupported = _ensure_face_reset_supported(c, vendor_id)
        if unsupported:
            return unsupported
        
        # Check if a pending request already exists
        c.execute("SELECT id FROM face_reset_requests WHERE parent_id = ? AND status = 'pending'", (parent_id,))
        if c.fetchone():
            return jsonify({"error": "A reset request is already pending approval"}), 400
            
        c.execute(
            "INSERT INTO face_reset_requests (vendor_id, parent_id, reason, status) VALUES (?, ?, ?, 'pending')",
            (vendor_id, parent_id, reason)
        )
        conn.commit()
        return jsonify({"status": "success", "message": "Face reset request submitted to admin"})
    except Exception as e:
        logger.error(f"Error submitting face reset request: {e}")
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@parent_reset_bp.route("/admin/face-reset-requests", methods=["GET"])
def list_face_reset_requests():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    
    conn = get_db_connection()
    try:
        if not getattr(conn, "_is_pg", False):
            conn.row_factory = sqlite3.Row
        c = conn.cursor()
        unsupported = _ensure_face_reset_supported(c, vendor_id)
        if unsupported:
            return unsupported
        
        query = """
            SELECT fr.*, pu.username as parent_username, pu.student_number 
            FROM face_reset_requests fr
            JOIN parent_users pu ON fr.parent_id = pu.id
            WHERE fr.vendor_id = ? AND fr.status = 'pending'
            ORDER BY fr.created_at DESC
        """
        c.execute(query, (vendor_id,))
        rows = c.fetchall()
        
        requests = []
        for r in rows:
            requests.append(dict(r))
            
        return jsonify({"status": "success", "requests": requests})
    except Exception as e:
        logger.error(f"Error fetching face reset requests: {e}")
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@parent_reset_bp.route("/admin/handle-face-reset", methods=["POST"])
def handle_face_reset():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    
    data = request.json or {}
    request_id = data.get("request_id")
    action = data.get("action") # 'approved' or 'rejected'
    
    if not request_id or action not in ['approved', 'rejected']:
        return jsonify({"error": "Invalid request parameters"}), 400
        
    conn = get_db_connection()
    c = conn.cursor()
    try:
        unsupported = _ensure_face_reset_supported(c, vendor_id)
        if unsupported:
            return unsupported
        # Get request details
        c.execute("SELECT parent_id FROM face_reset_requests WHERE id = ? AND vendor_id = ?", (request_id, vendor_id))
        row = c.fetchone()
        if not row:
            return jsonify({"error": "Request not found"}), 404
            
        parent_id = row[0]
        
        if action == 'approved':
            # 1. Clear parent face data
            c.execute(
                """UPDATE parent_users
                   SET face_image = NULL, face_template = NULL,
                       face_server_template = NULL, face_server_model_version = NULL
                   WHERE id = ? AND vendor_id = ?""",
                (parent_id, vendor_id)
            )
            # 2. Update request status
            c.execute("UPDATE face_reset_requests SET status = 'approved' WHERE id = ?", (request_id,))
            conn.commit()

            # 3. Notify parent app via socketio
            try:
                from app import socketio
                socketio.emit(
                    "parent_face_reset",
                    {"parent_id": parent_id, "status": "approved"},
                    room=f"vendor_{vendor_id}"
                )
            except Exception as _sock_err:
                logger.warning(f"Socket emit parent_face_reset skipped: {_sock_err}")

            return jsonify({"status": "success", "message": "Parent face reset approved. They can now register a new face."})
        else:
            # Reject request
            c.execute("UPDATE face_reset_requests SET status = 'rejected' WHERE id = ?", (request_id,))
            conn.commit()
            return jsonify({"status": "success", "message": "Reset request rejected"})
            
    except Exception as e:
        logger.error(f"Error handling face reset: {e}")
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()
