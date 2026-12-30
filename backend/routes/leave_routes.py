from flask import Blueprint, request, jsonify, g, Response
import base64
import os
import re
import json
import hashlib
import html
import secrets
import logging
import numpy as np
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from services.auth_service import authenticate_vendor_access, generate_token_with_claims, hash_password, verify_token, require_auth, login_email_from_profile
from services.login_identity_service import is_valid_login_email
from services.mobile_face_template import (
    decode_face_template as _decode_face_template,
    encode_face_template as _encode_face_template,
    FID1_FAMILY,
)
from services.parent_face_inference import (
    MATCH_THRESHOLD as PARENT_FACE_MATCH_THRESHOLD,
    PIPELINE_VERSION as PARENT_FACE_PIPELINE_VERSION,
    ParentFaceError,
    decode_capture as _decode_parent_capture,
    get_parent_face_inference,
)
from services.leave_workflow_service import (
    attach_approval_steps,
    current_stage,
    decide_current_stage,
    get_active_workflow,
    normalize_stages,
    replace_workflow,
    snapshot_request,
)
from services.staff_navigation_service import (
    load_staff_nav_items_for_features,
    normalize_staff_nav_items,
    serialize_staff_nav_items_for_features,
)
from services.attendance_query_service import build_operational_date_filter, resolve_operational_date
from services.attendance_shift_service import load_person_shift_policy
from services.manual_attendance_action_service import normalize_manual_action
from services.leave_time_validation import (
    parse_leave_date,
    resolve_leave_timezone,
    validate_leave_start_time,
)
from storage import compact_image_data_url, presigned_url_for_key
from utils import get_db_connection, log_audit, parse_db_datetime, require_feature
from middleware.handlers import get_client_ip, rate_limit
from origin_policy import get_allowed_web_origins

leave_bp = Blueprint('leave_bp', __name__)
logger = logging.getLogger(__name__)

ALLOWED_LEAVE_ACTIONS = {"approved", "rejected"}
PARENT_FACE_MAX_REQUEST_BYTES = int(os.environ.get("PARENT_FACE_MAX_REQUEST_BYTES", "8000000"))


class ParentFacePayloadTooLarge(ParentFaceError):
    pass


def _leave_date_value(value):
    """Serialize database date values without an artificial midnight timestamp."""
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    iso_match = re.match(r"^(\d{4}-\d{2}-\d{2})", raw)
    return iso_match.group(1) if iso_match else raw


def _leave_time_value(value, default=""):
    """Return a strict HH:MM value suitable for web and Android clients."""
    if value in (None, ""):
        value = default
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, datetime_time):
        return value.strftime("%H:%M")
    raw = str(value or "").strip()
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d(?:\.\d+)?)?", raw)
    if not match:
        raise ValueError("Leave time must use 24-hour HH:MM format")
    return f"{match.group(1)}:{match.group(2)}"


def _parent_leave_payload(row):
    """Normalize a leave row for stable parent web/mobile API contracts."""
    item = dict(row)
    item["start_date"] = _leave_date_value(item.get("start_date"))
    item["end_date"] = _leave_date_value(item.get("end_date"))
    item["start_time"] = _leave_time_value(item.get("start_time"), "10:00")
    item["end_time"] = _leave_time_value(item.get("end_time"), "18:00")
    # Descriptive aliases let newer mobile builds avoid guessing what start/end mean.
    item["reporting_time"] = item["start_time"]
    item["expected_return_time"] = item["end_time"]
    visible_stage_fields = (
        "id", "stage_key", "display_name", "actor_type", "role_key",
        "sequence", "status", "decided_at",
    )
    if isinstance(item.get("approval_steps"), list):
        item["approval_steps"] = [
            {field: stage.get(field) for field in visible_stage_fields}
            for stage in item["approval_steps"] if isinstance(stage, dict)
        ]
    current = item.get("current_stage")
    if isinstance(current, dict):
        item["current_stage"] = {
            field: current.get(field) for field in visible_stage_fields
        }
    return item


def _parent_visible_image(value):
    """Return a browser-safe thumbnail without exposing private storage keys."""
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        value = "data:image/jpeg;base64," + base64.b64encode(value).decode("ascii")
    if not isinstance(value, str) or not value.strip():
        return None
    if value.startswith("s3://"):
        try:
            return presigned_url_for_key(value)
        except Exception:
            logger.warning("Unable to sign a parent attendance image", exc_info=True)
            return None
    return compact_image_data_url(value, max_size=320, quality=70)

def get_row_dict(row):
    if row is None: return None
    # If it's a DictRow (Postgres) or sqlite3.Row, it supports dict()
    try:
        return dict(row)
    except (TypeError, ValueError):
        # Fallback for other row types if necessary
        return row


def _require_role(*allowed_roles):
    """Return a 403 response unless the authenticated principal has an allowed role."""
    if getattr(g, "user_role", None) not in allowed_roles:
        return jsonify({"error": "Forbidden", "code": "FORBIDDEN"}), 403
    return None


def _vendor_subscription_features(cursor, vendor_id):
    cursor.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
    row = cursor.fetchone()
    if not row:
        return []
    if hasattr(row, "keys"):
        return row["features"]
    return row[0]


def _authenticated_parent(cursor, vendor_id):
    """Resolve the parent and linked student from the signed parent username."""
    if getattr(g, "user_role", None) != "parent" or not getattr(g, "username", None):
        return None
    cursor.execute(
        """SELECT id, student_number, selected_person_id, face_template, device_id,
                  face_image, face_server_template, face_server_model_version
           FROM parent_users WHERE vendor_id = ? AND username = ?""",
        (vendor_id, g.username),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    mapped = get_row_dict(row)
    if isinstance(mapped, dict):
        return mapped
    return {
        "id": row[0],
        "student_number": row[1],
        "selected_person_id": row[2],
        "face_template": row[3],
        "device_id": row[4],
        "face_image": row[5],
        "face_server_template": row[6],
        "face_server_model_version": row[7],
    }


def _parent_token_platform():
    payload = _parent_token_payload()
    return str((payload or {}).get("platform") or "")


def _parent_token_payload():
    token = None
    header = request.headers.get("Authorization", "")
    parts = header.split()
    if len(parts) == 2 and parts[0].lower() in {"bearer", "token"}:
        token = parts[1]
    if not token:
        token = request.cookies.get("token")
    return verify_token(token) if token else None


def _parent_rate_key(scope):
    """Rate-limit authenticated parents independently, including behind shared NAT."""
    payload = _parent_token_payload() or {}
    username = str(payload.get("username") or "").strip().lower()
    if payload.get("role") == "parent" and username:
        return f"{scope}:parent:{username}"
    return f"{scope}:ip:{get_client_ip()}"


def _require_trusted_parent_origin():
    if _parent_token_platform() != "web":
        return
    origin = str(request.headers.get("Origin") or "").rstrip("/")
    same_origin = str(request.host_url or "").rstrip("/")
    allowed = set(get_allowed_web_origins())
    if not origin or (origin != same_origin and origin not in allowed):
        raise ParentFaceError("Untrusted parent portal request")


def _challenge_hash(challenge_id):
    return hashlib.sha256(str(challenge_id).encode("utf-8")).hexdigest()


def _registration_request_hash(request_id):
    return hashlib.sha256(str(request_id).encode("utf-8")).hexdigest()


def _completed_registration_response(cursor, *, request_id, vendor_id, parent_id, challenge_id):
    if not request_id:
        return None
    cursor.execute(
        """SELECT status, response_json, challenge_hash
             FROM parent_face_registration_requests
            WHERE request_hash = ? AND vendor_id = ? AND parent_id = ?""",
        (_registration_request_hash(request_id), vendor_id, parent_id),
    )
    row = cursor.fetchone()
    if not row:
        raise ParentFaceError("Registration request is invalid or expired")
    item = get_row_dict(row)
    if not isinstance(item, dict):
        item = {"status": row[0], "response_json": row[1], "challenge_hash": row[2]}
    if item.get("challenge_hash") != _challenge_hash(challenge_id):
        raise ParentFaceError("Registration request does not match this secure capture")
    if item.get("status") != "completed":
        return None
    try:
        response = json.loads(item.get("response_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        response = {}
    response["idempotent_replay"] = True
    return response


def _record_parent_face_mismatch(conn, cursor, *, vendor_id, parent, leave_request_id, similarity):
    """Persist a tenant-scoped strike and revoke the parent session at three strikes."""
    cursor.execute(
        "SELECT COALESCE(session_version, 1) FROM parent_users WHERE id = ? AND vendor_id = ?",
        (parent["id"], vendor_id),
    )
    session_row = cursor.fetchone()
    database_session_version = int((session_row[0] if session_row else 1) or 1)
    try:
        session_version = int((_parent_token_payload() or {}).get("sv"))
    except (TypeError, ValueError):
        session_version = database_session_version
    client_ip = str(get_client_ip() or "unknown")[:64]
    user_agent = str(request.headers.get("User-Agent") or "Unknown device")[:255]
    cursor.execute(
        """INSERT INTO parent_security_events
               (vendor_id, parent_id, leave_request_id, event_type, session_version,
                client_ip, user_agent, similarity, details)
             VALUES (?, ?, ?, 'face_mismatch', ?, ?, ?, ?, ?)""",
        (
            vendor_id, parent["id"], leave_request_id, session_version,
            client_ip, user_agent, float(similarity),
            json.dumps({"threshold": PARENT_FACE_MATCH_THRESHOLD}, separators=(",", ":")),
        ),
    )
    cursor.execute(
        """SELECT COUNT(*) FROM parent_security_events
            WHERE vendor_id = ? AND parent_id = ? AND session_version = ?
              AND event_type = 'face_mismatch'""",
        (vendor_id, parent["id"], session_version),
    )
    count_row = cursor.fetchone()
    attempts_used = int((count_row[0] if count_row else 1) or 1)
    locked = attempts_used >= 3
    if locked:
        cursor.execute(
            """UPDATE parent_users
                  SET session_version = COALESCE(session_version, 1) + 1,
                      device_id = NULL, fcm_token = NULL
                WHERE id = ? AND vendor_id = ? AND COALESCE(session_version, 1) = ?""",
            (parent["id"], vendor_id, session_version),
        )
        if getattr(cursor, "rowcount", 0) == 1:
            cursor.execute(
                """INSERT INTO parent_security_events
                       (vendor_id, parent_id, leave_request_id, event_type, session_version,
                        client_ip, user_agent, similarity, details)
                     VALUES (?, ?, ?, 'session_locked', ?, ?, ?, ?, ?)""",
                (
                    vendor_id, parent["id"], leave_request_id, session_version,
                    client_ip, user_agent, float(similarity),
                    json.dumps({"reason": "three_face_mismatches"}, separators=(",", ":")),
                ),
            )
    conn.commit()
    try:
        from app import socketio
        socketio.emit(
            "notification_updated",
            {"category": "security", "vendor_id": vendor_id},
            room=f"vendor_{vendor_id}",
        )
    except Exception:
        logger.debug("Parent security socket notification skipped", exc_info=True)
    return attempts_used, max(0, 3 - attempts_used), locked


def _valid_parent_face_challenge(
    cursor, *, challenge_id, vendor_id, parent_id, purpose, leave_request_id=None
):
    now = datetime.now(timezone.utc)
    cursor.execute(
        """SELECT purpose, leave_request_id, action, expires_at, used_at
           FROM parent_face_challenges
           WHERE challenge_hash = ? AND vendor_id = ? AND parent_id = ?""",
        (_challenge_hash(challenge_id), vendor_id, parent_id),
    )
    row = cursor.fetchone()
    if not row:
        raise ParentFaceError("Face challenge is invalid or expired")
    item = get_row_dict(row)
    if not isinstance(item, dict):
        item = {
            "purpose": row[0], "leave_request_id": row[1], "action": row[2],
            "expires_at": row[3], "used_at": row[4],
        }
    expires_raw = item.get("expires_at")
    if isinstance(expires_raw, str):
        try:
            expires_at = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ParentFaceError("Face challenge is invalid or expired") from exc
    else:
        expires_at = expires_raw
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    expected_request = int(leave_request_id) if leave_request_id is not None else None
    stored_request = int(item["leave_request_id"]) if item.get("leave_request_id") is not None else None
    if (
        item.get("used_at") is not None
        or not expires_at
        or expires_at <= now
        or item.get("purpose") != purpose
        or stored_request != expected_request
    ):
        raise ParentFaceError("Face challenge is invalid or expired")
    return item


def _consume_parent_face_challenge(
    conn, cursor, *, challenge_id, vendor_id, parent_id, purpose, leave_request_id=None,
    commit=True,
):
    now = datetime.now(timezone.utc)
    item = _valid_parent_face_challenge(
        cursor,
        challenge_id=challenge_id,
        vendor_id=vendor_id,
        parent_id=parent_id,
        purpose=purpose,
        leave_request_id=leave_request_id,
    )
    cursor.execute(
        """UPDATE parent_face_challenges SET used_at = ?
           WHERE challenge_hash = ? AND vendor_id = ? AND parent_id = ?
             AND used_at IS NULL AND expires_at > ?""",
        (now.isoformat(), _challenge_hash(challenge_id), vendor_id, parent_id, now.isoformat()),
    )
    if getattr(cursor, "rowcount", 0) != 1:
        conn.rollback()
        raise ParentFaceError("Face challenge was already used")
    if commit:
        conn.commit()
    return str(item.get("action") or "")


def _capture_frames(data, primary_key):
    frames = data.get("captured_frames")
    if isinstance(frames, list):
        values = [item for item in frames if isinstance(item, str) and item.strip()]
    else:
        value = data.get(primary_key)
        values = [value] if isinstance(value, str) and value.strip() else []
    if not values:
        raise ParentFaceError("Live camera frames are required")
    return values


def _registration_quality_error(quality):
    quality = quality if isinstance(quality, dict) else {}
    if quality.get("sufficient"):
        return None
    scores = {
        "lighting": float(quality.get("lighting") or 0.0),
        "sharpness": float(quality.get("sharpness") or 0.0),
        "face_size": float(quality.get("face_size") or 0.0),
        "pose": float(quality.get("pose") or 0.0),
    }
    weakest = min(scores, key=scores.get)
    return {
        "lighting": "Improve the lighting on your face and avoid strong backlight",
        "sharpness": "Hold the phone steady and clean the camera lens",
        "face_size": "Move a little closer while keeping your whole face inside the oval",
        "pose": "Look straight at the camera with your face level",
    }[weakest]


def _parent_face_json():
    length = request.content_length
    if length is not None and length > PARENT_FACE_MAX_REQUEST_BYTES:
        raise ParentFacePayloadTooLarge("Face verification request is too large")
    raw = request.stream.read(PARENT_FACE_MAX_REQUEST_BYTES + 1)
    if len(raw) > PARENT_FACE_MAX_REQUEST_BYTES:
        raise ParentFacePayloadTooLarge("Face verification request is too large")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParentFaceError("Face verification request is invalid") from exc
    if not isinstance(parsed, dict):
        raise ParentFaceError("Face verification request is invalid")
    return parsed


def _verify_parent_capture(
    conn, cursor, *, data, parent, vendor_id, purpose, primary_key, leave_request_id=None
):
    frames = _capture_frames(data, primary_key)
    challenge_id = str(data.get("challenge_id") or "").strip()
    is_web = _parent_token_platform() == "web"
    if is_web and not challenge_id:
        raise ParentFaceError("Start a new live face challenge and try again")
    if is_web:
        _require_trusted_parent_origin()
    if challenge_id:
        # Validate first, then run the CPU-heavy models, and consume the
        # challenge only after inference succeeds. A crashed worker or a
        # transient model failure therefore does not destroy the browser's
        # still-valid in-memory capture. The final conditional UPDATE remains
        # the single-use gate if two submissions race.
        item = _valid_parent_face_challenge(
            cursor,
            challenge_id=challenge_id,
            vendor_id=vendor_id,
            parent_id=parent["id"],
            purpose=purpose,
            leave_request_id=leave_request_id,
        )
        action = str(item.get("action") or "")
        conn.commit()
        capture = get_parent_face_inference().analyze_capture(frames, action)
        if purpose == "enrollment":
            quality_error = _registration_quality_error(capture.quality)
            if quality_error:
                raise ParentFaceError(quality_error)
        _consume_parent_face_challenge(
            conn,
            cursor,
            challenge_id=challenge_id,
            vendor_id=vendor_id,
            parent_id=parent["id"],
            purpose=purpose,
            leave_request_id=leave_request_id,
        )
        return capture
    # Backward-compatible Android path. It remains server-authoritative: local
    # templates, liveness flags and similarity scores are deliberately ignored.
    frame = get_parent_face_inference().analyze_frame(frames[0])
    from services.parent_face_inference import CaptureAnalysis
    return CaptureAnalysis(frame.embedding, frame.live_score, frame.moire_score, True, frame.quality)


@leave_bp.route("/parent/face-challenge", methods=["POST"])
@rate_limit(
    key_func=lambda: _parent_rate_key("parent-face-challenge"),
    limit=12,
    window=300,
)
def create_parent_face_challenge():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    try:
        data = _parent_face_json()
    except ParentFacePayloadTooLarge as exc:
        return jsonify({"error": str(exc)}), 413
    except ParentFaceError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        _require_trusted_parent_origin()
    except ParentFaceError as exc:
        return jsonify({"error": str(exc)}), 403
    purpose = str(data.get("purpose") or "").strip().lower()
    if purpose not in {"enrollment", "approval"}:
        return jsonify({"error": "Purpose must be enrollment or approval"}), 400
    try:
        leave_request_id = int(data.get("request_id")) if purpose == "approval" else None
    except (TypeError, ValueError):
        return jsonify({"error": "A valid leave request is required"}), 400

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        parent = _authenticated_parent(cursor, vendor_id)
        if not parent:
            return jsonify({"error": "Parent access required"}), 403
        if purpose == "enrollment":
            if parent.get("face_server_template") or parent.get("face_image") or parent.get("face_template"):
                return jsonify({"error": "Face is already registered. Request a face reset first"}), 409
        else:
            cursor.execute(
                """SELECT * FROM leave_requests
                   WHERE id = ? AND vendor_id = ? AND student_id = ? AND final_status = 'pending'""",
                (leave_request_id, vendor_id, parent.get("selected_person_id")),
            )
            request_row = cursor.fetchone()
            if not request_row:
                return jsonify({"error": "Leave request is not awaiting this parent"}), 409
            steps = snapshot_request(conn, vendor_id, leave_request_id, get_row_dict(request_row))
            stage = current_stage(steps)
            if not stage or stage.get("actor_type") != "parent":
                return jsonify({"error": "Leave request is awaiting another approval stage"}), 409

        challenge_id = secrets.token_urlsafe(32)
        registration_request_id = secrets.token_urlsafe(24) if purpose == "enrollment" else None
        required_frames = 7 if purpose == "enrollment" else 3
        action = "straight_face" if purpose == "enrollment" else "straight_face_3"
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=5)
        cursor.execute(
            "DELETE FROM parent_face_challenges WHERE expires_at < ?",
            ((now - timedelta(days=1)).isoformat(),),
        )
        cursor.execute(
            "DELETE FROM parent_face_registration_requests WHERE created_at < ?",
            ((now - timedelta(days=7)).isoformat(),),
        )
        cursor.execute(
            """INSERT INTO parent_face_challenges
               (challenge_hash, vendor_id, parent_id, purpose, leave_request_id, action, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                _challenge_hash(challenge_id), vendor_id, parent["id"], purpose,
                leave_request_id, action, expires_at.isoformat(),
            ),
        )
        if registration_request_id:
            cursor.execute(
                """INSERT INTO parent_face_registration_requests
                       (request_hash, vendor_id, parent_id, challenge_hash, status, created_at, updated_at)
                     VALUES (?, ?, ?, ?, 'pending', ?, ?)""",
                (
                    _registration_request_hash(registration_request_id), vendor_id, parent["id"],
                    _challenge_hash(challenge_id), now.isoformat(), now.isoformat(),
                ),
            )
        conn.commit()
        return jsonify({
            "challenge_id": challenge_id,
            "action": action,
            "instruction": "Look straight and keep your whole face inside the oval",
            "required_frames": required_frames,
            "expires_at": expires_at.isoformat(),
            "registration_request_id": registration_request_id,
        })
    finally:
        conn.close()


@leave_bp.route("/parent/face-frame-check", methods=["POST"])
@rate_limit(
    key_func=lambda: _parent_rate_key("parent-face-frame"),
    limit=60,
    window=300,
)
def check_parent_face_frame():
    """Count only server-verified, in-guide frames toward web enrollment."""
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    try:
        data = _parent_face_json()
    except ParentFacePayloadTooLarge as exc:
        return jsonify({"error": str(exc)}), 413
    except ParentFaceError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        _require_trusted_parent_origin()
    except ParentFaceError as exc:
        return jsonify({"error": str(exc)}), 403

    purpose = str(data.get("purpose") or "").strip().lower()
    challenge_id = str(data.get("challenge_id") or "").strip()
    frame = data.get("frame")
    if purpose not in {"enrollment", "approval"} or not challenge_id or not isinstance(frame, str):
        return jsonify({"error": "Invalid face frame request"}), 400
    try:
        leave_request_id = int(data.get("request_id")) if purpose == "approval" else None
    except (TypeError, ValueError):
        return jsonify({"error": "A valid leave request is required"}), 400

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        parent = _authenticated_parent(cursor, vendor_id)
        if not parent:
            return jsonify({"error": "Parent access required"}), 403
        try:
            _valid_parent_face_challenge(
                cursor,
                challenge_id=challenge_id,
                vendor_id=vendor_id,
                parent_id=parent["id"],
                purpose=purpose,
                leave_request_id=leave_request_id,
            )
        except ParentFaceError as exc:
            return jsonify({"error": str(exc), "code": "INVALID_CHALLENGE"}), 409
    finally:
        conn.close()

    try:
        analysis = get_parent_face_inference().analyze_frame(frame, require_guide=True)
    except ParentFaceError as exc:
        return jsonify({"error": str(exc), "code": "INVALID_FRAME"}), 422
    except RuntimeError:
        logger.exception("Parent face frame validation is unavailable")
        return jsonify({"error": "Face verification is temporarily unavailable"}), 503
    if purpose == "enrollment":
        quality_error = _registration_quality_error(analysis.quality)
        if quality_error:
            return jsonify({
                "error": quality_error,
                "code": "INVALID_FRAME",
                "quality": analysis.quality or {},
            }), 422
    return jsonify({
        "valid": True,
        "live_score": round(float(analysis.live_score), 4),
        "moire_score": round(float(analysis.moire_score), 4),
        "quality": analysis.quality or {},
    })


def _authenticated_leave_staff(vendor_id, required_role=None):
    """Validate the short-lived, signed staff session issued after PIN verification."""
    token = request.headers.get("X-Leave-Staff-Token")
    data = verify_token(token) if token else None
    if not data or data.get("role") != "leave_staff" or str(data.get("vendor_id")) != str(vendor_id):
        return None
    if required_role and data.get("staff_role") != required_role:
        return None

    conn = get_db_connection()
    try:
        c = conn.cursor()
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute("SELECT id, name, role, department, navbar_items FROM leave_staff WHERE id = %s AND vendor_id = %s", (data.get("staff_id"), vendor_id))
        else:
            c.execute("SELECT id, name, role, department, navbar_items FROM leave_staff WHERE id = ? AND vendor_id = ?", (data.get("staff_id"), vendor_id))
        row = c.fetchone()
        if not row:
            return {
                "id": data.get("staff_id"),
                "name": data.get("sub", "Staff"),
                "role": data.get("staff_role", required_role),
                "department": data.get("department"),
                "navbar_items": ["leave_management"],
            }
        name = row["name"] if hasattr(row, "keys") else row[1]
        role = row["role"] if hasattr(row, "keys") else row[2]
        department = (row["department"] if hasattr(row, "keys") else row[3]) or data.get("department")
        navbar_raw = row["navbar_items"] if hasattr(row, "keys") else row[4]
        if role != data.get("staff_role") or (required_role and role != required_role):
            return None
        navbar_items = load_staff_nav_items_for_features(
            navbar_raw, _vendor_subscription_features(c, vendor_id),
        )
        if "leave_management" not in navbar_items:
            return None
        return {"id": data.get("staff_id"), "name": name, "role": role, "department": department, "navbar_items": navbar_items}
    except Exception:
        # Staff authorization must fail closed if the current database record
        # cannot be checked. A previously issued token alone must never restore
        # permissions after a staff account was changed or removed.
        return None
    finally:
        conn.close()


def _normalize_dept_key(val):
    if not val:
        return ""
    s = str(val).strip().lower()
    s = re.sub(r'[^a-z0-9]', '', s)
    aliases = {
        "it": "it",
        "informationtechnology": "it",
        "infotech": "it",
        "cs": "computer",
        "cse": "computer",
        "comp": "computer",
        "computer": "computer",
        "computerscience": "computer",
        "computerscienceandengineering": "computer",
        "computerscienceengineering": "computer",
        "mech": "mechanical",
        "mechanical": "mechanical",
        "mechanicalengineering": "mechanical",
        "civil": "civil",
        "civilengineering": "civil",
        "entc": "entc",
        "extc": "entc",
        "electronicstelecommunication": "entc",
        "electronicsandtelecommunication": "entc",
        "electrical": "electrical",
        "electricalengineering": "electrical",
        "aids": "aids",
        "ai": "aids",
        "aiml": "aiml",
    }
    return aliases.get(s, s)


def _student_branch(row):
    raw = row.get("student_custom_data") or row.get("custom_data")
    custom = {}
    if raw:
        try:
            custom = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception:
            custom = {}
    return (
        custom.get("branch")
        or custom.get("Branch")
        or row.get("student_branch")
        or row.get("student_dept")
        or row.get("department")
        or custom.get("department")
        or custom.get("Department")
        or custom.get("stream")
        or custom.get("Stream")
        or ""
    ).strip()


def _configured_branch_keys(conn, vendor_id):
    """Resolve configured names and codes to vendor-local branch identities.

    Ambiguous aliases deliberately resolve to None rather than guessing.
    Legacy installations without the hostel branch table keep text matching.
    """
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id, name, code FROM hostel_branches WHERE vendor_id = ?", (vendor_id,))
        rows = cursor.fetchall() or []
    except Exception as exc:
        if not getattr(conn, "_is_pg", False) and "no such table" in str(exc).lower():
            return {}
        raise
    aliases = {}
    for row in rows:
        branch_id, name, code = row[0], row[1], row[2]
        for value in (name, code):
            key = _normalize_dept_key(value)
            if not key:
                continue
            if key in aliases and aliases[key] != branch_id:
                aliases[key] = None
            else:
                aliases[key] = branch_id
    return aliases


def _departments_match(left, right, branch_keys=None):
    left_key, right_key = _normalize_dept_key(left), _normalize_dept_key(right)
    if not left_key or not right_key:
        return False
    keys = branch_keys or {}
    if (left_key in keys and keys[left_key] is None) or (right_key in keys and keys[right_key] is None):
        return False
    if left_key in keys and right_key in keys:
        return keys[left_key] == keys[right_key]
    return left_key == right_key


def _student_matches_department(request_row, department, branch_keys=None):
    if not department:
        return False
    target = _normalize_dept_key(department)
    if not target:
        return False

    student_br = _student_branch(request_row)
    if student_br and _departments_match(student_br, department, branch_keys):
        return True

    for key in ("student_dept", "student_branch", "department", "branch"):
        val = request_row.get(key)
        if val and _departments_match(val, department, branch_keys):
            return True

    raw = request_row.get("student_custom_data") or request_row.get("custom_data")
    if raw:
        try:
            custom = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception:
            custom = {}
        for ckey in ("branch", "Branch", "department", "Department", "stream", "Stream"):
            val = custom.get(ckey)
            if val and _departments_match(val, department, branch_keys):
                return True
    return False


def _notify_parent_when_current(conn, vendor_id, request_row):
    """Notify the linked parent exactly when a request reaches a Parent stage."""
    stages = snapshot_request(conn, vendor_id, request_row["id"], request_row)
    stage = current_stage(stages)
    if not stage or stage.get("actor_type") != "parent":
        return
    try:
        details = dict(request_row)
        required = {"start_date", "end_date", "start_time", "end_time", "leave_type"}
        if not required.issubset(details):
            c = conn.cursor()
            is_pg = getattr(conn, "_is_pg", False)
            if is_pg:
                c.execute(
                    """SELECT lr.start_date, lr.end_date, lr.start_time, lr.end_time, lr.leave_type,
                              COALESCE(f.name, 'Your student') AS student_name
                       FROM leave_requests lr LEFT JOIN faces f ON f.id = lr.student_id
                       WHERE lr.id = %s AND lr.vendor_id = %s""",
                    (request_row["id"], vendor_id),
                )
            else:
                c.execute(
                    """SELECT lr.start_date, lr.end_date, lr.start_time, lr.end_time, lr.leave_type,
                              COALESCE(f.name, 'Your student') AS student_name
                       FROM leave_requests lr LEFT JOIN faces f ON f.id = lr.student_id
                       WHERE lr.id = ? AND lr.vendor_id = ?""",
                    (request_row["id"], vendor_id),
                )
            fetched = c.fetchone()
            if fetched:
                details.update(get_row_dict(fetched))

        start_date = _leave_date_value(details.get("start_date"))
        end_date = _leave_date_value(details.get("end_date"))
        start_time = _leave_time_value(details.get("start_time"), "10:00")
        end_time = _leave_time_value(details.get("end_time"), "18:00")
        student_name = details.get("student_name") or "Your student"
        leave_type = str(details.get("leave_type") or "Leave").replace("_", " ").title()
        from notifications import notify_parent_async
        notify_parent_async(
            request_row["student_id"],
            vendor_id,
            "Leave request awaiting your approval",
            f"{student_name}: {leave_type} from {start_date} at {start_time} to {end_date} at {end_time}.",
            {
                "type": "leave_approval",
                "request_id": str(request_row["id"]),
                "stage": str(stage.get("stage_key") or "parent"),
                "start_date": start_date,
                "end_date": end_date,
                "start_time": start_time,
                "end_time": end_time,
                "reporting_time": start_time,
                "expected_return_time": end_time,
            },
        )
    except Exception:
        # Notification delivery must never roll back an approval transaction.
        pass


def _send_leave_stage_email_async(vendor_id, request_id, stage):
    """Notify the assigned staff member(s) via automated email when a request reaches their stage."""
    if not stage or stage.get("actor_type") != "staff":
        return

    import threading
    import logging
    logger = logging.getLogger(__name__)

    def _worker():
        try:
            from utils import get_db_connection
            conn = get_db_connection()
            c = conn.cursor()
            is_pg = getattr(conn, "_is_pg", False)

            # 1. Fetch leave request details
            try:
                if is_pg:
                    c.execute("""
                        SELECT lr.id, lr.leave_type, lr.reason, lr.start_date, lr.end_date, lr.start_time, lr.end_time,
                               f.name as student_name, f.department as student_dept, f.custom_data, v.company_name as vendor_name
                        FROM leave_requests lr
                        LEFT JOIN faces f ON lr.student_id = f.id
                        LEFT JOIN vendors v ON lr.vendor_id = v.id
                        WHERE lr.id = %s AND lr.vendor_id = %s
                    """, (request_id, vendor_id))
                else:
                    c.execute("""
                        SELECT lr.id, lr.leave_type, lr.reason, lr.start_date, lr.end_date, lr.start_time, lr.end_time,
                               f.name as student_name, f.department as student_dept, f.custom_data, v.company_name as vendor_name
                        FROM leave_requests lr
                        LEFT JOIN faces f ON lr.student_id = f.id
                        LEFT JOIN vendors v ON lr.vendor_id = v.id
                        WHERE lr.id = ? AND lr.vendor_id = ?
                    """, (request_id, vendor_id))
                row = c.fetchone()
                if not row:
                    return
                req = get_row_dict(row)

                student_name = req.get("student_name") or "Student"
                student_dept = req.get("student_dept") or ""
                if not student_dept and req.get("custom_data"):
                    try:
                        cd = json.loads(req["custom_data"]) if isinstance(req["custom_data"], str) else req["custom_data"]
                        student_dept = cd.get("department") or cd.get("branch") or ""
                    except Exception:
                        pass

                vendor_name = req.get("vendor_name") or "TapInX"
                leave_type = str(req.get("leave_type") or "Leave").replace("_", " ").title()
                start_date = str(req.get("start_date") or "")
                end_date = str(req.get("end_date") or "")
                reason = str(req.get("reason") or "No reason provided")
                stage_name = stage.get("display_name") or stage.get("role_key") or "Staff"
                role_key = stage.get("role_key")
                dept_scoped = bool(stage.get("department_scoped"))

                # 2. Fetch staff approvers with valid emails
                if is_pg:
                    c.execute("""
                        SELECT name, email, department FROM leave_staff
                        WHERE vendor_id = %s AND LOWER(TRIM(role)) = LOWER(TRIM(%s)) AND email IS NOT NULL AND email <> ''
                    """, (vendor_id, role_key))
                else:
                    c.execute("""
                        SELECT name, email, department FROM leave_staff
                        WHERE vendor_id = ? AND LOWER(TRIM(role)) = LOWER(TRIM(?)) AND email IS NOT NULL AND email <> ''
                    """, (vendor_id, role_key))
                raw_approvers = c.fetchall() or []
                approvers = []
                branch_keys = _configured_branch_keys(conn, vendor_id) if dept_scoped else {}
                for s_row in raw_approvers:
                    s_dict = get_row_dict(s_row)
                    s_name = s_dict.get("name") if isinstance(s_dict, dict) else s_row[0]
                    s_email = s_dict.get("email") if isinstance(s_dict, dict) else s_row[1]
                    s_dept = s_dict.get("department") if isinstance(s_dict, dict) else (s_row[2] if len(s_row) > 2 else None)
                    if not s_email:
                        continue
                    if dept_scoped:
                        if s_dept and _student_matches_department(req, s_dept, branch_keys):
                            approvers.append({"name": s_name, "email": s_email})
                    else:
                        approvers.append({"name": s_name, "email": s_email})
            finally:
                conn.close()

            if not approvers:
                logger.warning(f"No staff email found for stage '{stage_name}' (role={role_key}) in vendor {vendor_id}. Ensure an administrator has configured the approver's email.")
                return

            from services.email_service import send_email

            portal_url = (
                os.environ.get("TAPINX_PORTAL_URL")
                or os.environ.get("FRONTEND_URL")
                or "https://tapinx.in"
            ).strip().rstrip("/")
            if "openvisionx.in" in portal_url:
                portal_url = "https://tapinx.in"
            portal_link = f"{portal_url}/?redirect=/leave-management"
            badge_url = f"{portal_url}/api/leave/requests/{request_id}/status-badge.png"

            # Distinct subject with request ID to guarantee separate email threads in Gmail/Outlook
            subject = f"Leave Request #{request_id} · {student_name} ({leave_type}) · {stage_name}"
            for staff_row in approvers:
                staff_dict = get_row_dict(staff_row)
                staff_name = staff_dict.get("name") if isinstance(staff_dict, dict) else staff_row[0]
                staff_email = staff_dict.get("email") if isinstance(staff_dict, dict) else staff_row[1]
                if not staff_email:
                    continue

                text_body = f"""Hello {staff_name},

A new leave request is awaiting your review and approval for stage: {stage_name}.

Request ID: #{request_id}
Student: {student_name}
Department / Branch: {student_dept or 'N/A'}
Leave Type: {leave_type}
Duration: {start_date} to {end_date}
Reason: {reason}

Review & Approve Request:
{portal_link}

Regards,
{vendor_name} Leave Management System
"""

                html_body = f"""
                <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 600px; margin: 0 auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px; background: #ffffff;">
                    <div style="border-bottom: 2px solid #2563eb; padding-bottom: 12px; margin-bottom: 20px;">
                        <h2 style="color: #1e293b; margin: 0; font-size: 20px;">TapInX | Leave Approval Request</h2>
                        <p style="color: #64748b; margin: 4px 0 0 0; font-size: 13px;">Stage: <strong>{stage_name}</strong> · Request #{request_id} · Vendor: {vendor_name}</p>
                    </div>

                    <p style="color: #334155; font-size: 15px; margin-bottom: 16px;">
                        Hello <strong>{staff_name}</strong>,
                    </p>
                    <p style="color: #475569; font-size: 14px; margin-bottom: 20px; line-height: 1.5;">
                        A student leave request (<strong>#{request_id}</strong>) has advanced to your stage and is awaiting your review and authorization.
                    </p>

                    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 24px;">
                        <table style="width: 100%; border-collapse: collapse; font-size: 13px; color: #334155;">
                            <tr>
                                <td style="padding: 6px 0; color: #64748b; width: 140px;">Request ID:</td>
                                <td style="padding: 6px 0; font-weight: 600; color: #2563eb;">#{request_id}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Student Name:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{student_name}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Department:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{student_dept or 'N/A'}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Leave Type:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{leave_type}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Duration:</td>
                                <td style="padding: 6px 0; font-weight: 600; color: #2563eb;">{start_date} &rarr; {end_date}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b; vertical-align: top;">Reason:</td>
                                <td style="padding: 6px 0; font-style: italic; color: #1e293b;">"{reason}"</td>
                            </tr>
                        </table>
                    </div>

                    <div style="text-align: center; margin: 28px 0 16px 0;">
                        <a href="{portal_link}" style="background: #2563eb; color: #ffffff; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; font-size: 14px; display: inline-block;">
                            Open Staff Portal & Review Request
                        </a>
                    </div>

                    <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 24px 0 16px 0;" />
                    <p style="color: #94a3b8; font-size: 11px; text-align: center; margin: 0;">
                        This is an automated operational notification generated by TapInX on behalf of {vendor_name}.
                    </p>
                </div>
                """

                try:
                    send_email(
                        subject=subject,
                        text_body=text_body,
                        recipient=staff_email,
                        html_body=html_body,
                        vendor_id=vendor_id,
                        email_type="leave_stage_notification",
                    )
                    logger.info(f"Leave stage email sent to {staff_email} for stage {stage_name}")
                except Exception as ex:
                    logger.warning(f"Failed to send leave email to {staff_email}: {ex}")

        except Exception as e:
            logger.warning(f"Error in _send_leave_stage_email_async worker: {e}")

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()


def _send_student_leave_approved_email_async(vendor_id, request_id):
    """Email the student once the complete approval workflow has succeeded."""
    import threading

    def _worker():
        conn = None
        try:
            conn = get_db_connection()
            c = conn.cursor()
            c.execute(
                """SELECT lr.student_id, lr.leave_type, lr.reason, lr.start_date,
                          lr.end_date, lr.start_time, lr.end_time, lr.final_status,
                          f.name AS student_name, f.custom_data,
                          v.company_name AS vendor_name
                   FROM leave_requests lr
                   LEFT JOIN faces f ON f.id = lr.student_id AND f.vendor_id = lr.vendor_id
                   LEFT JOIN vendors v ON v.id = lr.vendor_id
                   WHERE lr.id = ? AND lr.vendor_id = ?""",
                (request_id, vendor_id),
            )
            row = c.fetchone()
            if not row:
                return
            leave = get_row_dict(row)
            if str(leave.get("final_status") or "").strip().lower() != "approved":
                return

            c.execute(
                """SELECT username FROM system_users
                   WHERE vendor_id = ? AND person_id = ?
                     AND role IN ('user', 'student')
                   ORDER BY username LIMIT 1""",
                (vendor_id, leave.get("student_id")),
            )
            account = c.fetchone()
            student_email = account[0] if account else ""
            if not is_valid_login_email(student_email):
                student_email = login_email_from_profile(leave.get("custom_data"))
            if not is_valid_login_email(student_email):
                logger.warning(
                    "No valid student email for approved leave request %s (vendor %s)",
                    request_id,
                    vendor_id,
                )
                return

            student_name = str(leave.get("student_name") or "Student").strip()
            vendor_name = str(leave.get("vendor_name") or "TapInX").strip()
            leave_type = str(leave.get("leave_type") or "Leave").replace("_", " ").title()
            start_date = _leave_date_value(leave.get("start_date"))
            end_date = _leave_date_value(leave.get("end_date"))
            start_time = _leave_time_value(leave.get("start_time"), "10:00")
            end_time = _leave_time_value(leave.get("end_time"), "18:00")
            reason = str(leave.get("reason") or "Not provided").strip()
            subject = f"Leave Approved · Request #{request_id} · {leave_type}"

            # A stable subject and delivery type make the completion notification
            # idempotent if a caller retries after the workflow has committed.
            c.execute(
                """SELECT 1 FROM vendor_email_logs
                   WHERE vendor_id = ? AND recipient = ? AND subject = ?
                     AND email_type = 'leave_completion_notification' AND status = 'sent'
                   LIMIT 1""",
                (vendor_id, student_email, subject),
            )
            if c.fetchone():
                return
        except Exception:
            logger.exception(
                "Unable to prepare student approval email for request %s",
                request_id,
            )
            return
        finally:
            if conn is not None:
                conn.close()

        portal_url = (
            os.environ.get("TAPINX_PORTAL_URL")
            or os.environ.get("FRONTEND_URL")
            or "https://tapinx.in"
        ).strip().rstrip("/")
        if "openvisionx.in" in portal_url:
            portal_url = "https://tapinx.in"
        portal_link = f"{portal_url}/?redirect=/leave-management%3Ftab%3Dhistory"

        text_body = f"""Hello {student_name},

Your leave approval cycle is complete and your leave has been approved.

Request ID: #{request_id}
Leave Type: {leave_type}
Departure: {start_date} at {start_time}
Expected Return: {end_date} at {end_time}
Reason: {reason}

View your leave history:
{portal_link}

Regards,
{vendor_name} Leave Management System
"""
        safe = {key: html.escape(value) for key, value in {
            "student_name": student_name,
            "vendor_name": vendor_name,
            "leave_type": leave_type,
            "start_date": start_date,
            "end_date": end_date,
            "start_time": start_time,
            "end_time": end_time,
            "reason": reason,
            "portal_link": portal_link,
        }.items()}
        html_body = f"""
        <div style="font-family:Arial,sans-serif;max-width:600px;margin:auto;padding:24px;border:1px solid #dbeafe;border-radius:12px;background:#ffffff">
          <h2 style="margin:0 0 8px;color:#166534">Leave Approved</h2>
          <p style="color:#475569">Hello <strong>{safe['student_name']}</strong>,</p>
          <p style="color:#334155">Your complete approval cycle has finished and your leave is approved.</p>
          <div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:16px;color:#334155">
            <p><strong>Request:</strong> #{request_id}</p>
            <p><strong>Leave type:</strong> {safe['leave_type']}</p>
            <p><strong>Departure:</strong> {safe['start_date']} at {safe['start_time']}</p>
            <p><strong>Expected return:</strong> {safe['end_date']} at {safe['end_time']}</p>
            <p><strong>Reason:</strong> {safe['reason']}</p>
          </div>
          <p style="margin-top:24px"><a href="{safe['portal_link']}" style="background:#16a34a;color:#fff;padding:11px 18px;text-decoration:none;border-radius:8px;font-weight:bold">View Leave History</a></p>
          <p style="margin-top:24px;color:#64748b;font-size:12px">Sent automatically by {safe['vendor_name']} through TapInX.</p>
        </div>
        """
        try:
            from services.email_service import send_email
            send_email(
                subject=subject,
                text_body=text_body,
                recipient=student_email,
                html_body=html_body,
                vendor_id=vendor_id,
                email_type="leave_completion_notification",
            )
            logger.info(
                "Student leave approval email sent for request %s",
                request_id,
            )
        except Exception:
            logger.exception(
                "Unable to send student approval email for request %s",
                request_id,
            )

    threading.Thread(target=_worker, daemon=True).start()


def _send_cancellation_email_async(vendor_id, request_id):
    """Notify all assigned staff members via email when a leave cancellation is approved by parent."""
    import threading
    import logging
    logger = logging.getLogger(__name__)

    def _worker():
        try:
            from utils import get_db_connection
            conn = get_db_connection()
            c = conn.cursor()
            is_pg = getattr(conn, "_is_pg", False)

            try:
                if is_pg:
                    c.execute("""
                        SELECT lr.id, lr.leave_type, lr.reason, lr.cancellation_reason, lr.start_date, lr.end_date, lr.start_time, lr.end_time,
                               f.name as student_name, f.department as student_dept, f.custom_data, v.company_name as vendor_name
                        FROM leave_requests lr
                        LEFT JOIN faces f ON lr.student_id = f.id
                        LEFT JOIN vendors v ON lr.vendor_id = v.id
                        WHERE lr.id = %s AND lr.vendor_id = %s
                    """, (request_id, vendor_id))
                else:
                    c.execute("""
                        SELECT lr.id, lr.leave_type, lr.reason, lr.cancellation_reason, lr.start_date, lr.end_date, lr.start_time, lr.end_time,
                               f.name as student_name, f.department as student_dept, f.custom_data, v.company_name as vendor_name
                        FROM leave_requests lr
                        LEFT JOIN faces f ON lr.student_id = f.id
                        LEFT JOIN vendors v ON lr.vendor_id = v.id
                        WHERE lr.id = ? AND lr.vendor_id = ?
                    """, (request_id, vendor_id))
                row = c.fetchone()
                if not row:
                    return
                req = get_row_dict(row)

                student_name = req.get("student_name") or "Student"
                student_dept = req.get("student_dept") or ""
                if not student_dept and req.get("custom_data"):
                    try:
                        cd = json.loads(req["custom_data"]) if isinstance(req["custom_data"], str) else req["custom_data"]
                        student_dept = cd.get("department") or cd.get("branch") or ""
                    except Exception:
                        pass

                vendor_name = req.get("vendor_name") or "TapInX"
                leave_type = str(req.get("leave_type") or "Leave").replace("_", " ").title()
                start_date = str(req.get("start_date") or "")
                end_date = str(req.get("end_date") or "")
                reason = str(req.get("reason") or "No reason provided")
                cancellation_reason = str(req.get("cancellation_reason") or "Student requested cancellation")

                # Fetch all staff approvers with valid emails for this vendor
                if is_pg:
                    c.execute("""
                        SELECT DISTINCT name, email, role FROM leave_staff
                        WHERE vendor_id = %s AND email IS NOT NULL AND email <> ''
                    """, (vendor_id,))
                else:
                    c.execute("""
                        SELECT DISTINCT name, email, role FROM leave_staff
                        WHERE vendor_id = ? AND email IS NOT NULL AND email <> ''
                    """, (vendor_id,))
                approvers = c.fetchall() or []
            finally:
                conn.close()

            if not approvers:
                logger.warning(f"No staff emails found to notify about cancellation of request #{request_id} in vendor {vendor_id}.")
                return

            from services.email_service import send_email

            portal_url = (
                os.environ.get("TAPINX_PORTAL_URL")
                or os.environ.get("FRONTEND_URL")
                or "https://tapinx.in"
            ).strip().rstrip("/")
            if "openvisionx.in" in portal_url:
                portal_url = "https://tapinx.in"
            portal_link = f"{portal_url}/?redirect=/leave-management"
            badge_url = f"{portal_url}/api/leave/requests/{request_id}/status-badge.png"

            subject = f"Leave Cancellation Approved · Request #{request_id} · {student_name} ({leave_type})"
            for staff_row in approvers:
                staff_dict = get_row_dict(staff_row)
                staff_name = staff_dict.get("name") if isinstance(staff_dict, dict) else staff_row[0]
                staff_email = staff_dict.get("email") if isinstance(staff_dict, dict) else staff_row[1]
                if not staff_email:
                    continue

                text_body = f"""Hello {staff_name},

NOTICE: Leave Request #{request_id} for {student_name} has been CANCELLED and approved by parent.

Request ID: #{request_id}
Student: {student_name}
Department / Branch: {student_dept or 'N/A'}
Original Leave Type: {leave_type}
Dates: {start_date} to {end_date}
Cancellation Reason: {cancellation_reason}
Parent Approval: Verified & Approved with Face Scan
Status: CANCELLED

ATTENDANCE NOTICE:
The student's attendance will continue to be marked regularly as normal. The student may now apply for leave again on these dates if needed.

Staff Portal:
{portal_link}

Regards,
{vendor_name} Leave Management System
"""

                html_body = f"""
                <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 600px; margin: 0 auto; padding: 24px; border: 1px solid #fecaca; border-radius: 12px; background: #ffffff;">
                    <div style="border-bottom: 2px solid #ef4444; padding-bottom: 12px; margin-bottom: 20px;">
                        <span style="background: #fee2e2; color: #b91c1c; font-size: 11px; font-weight: bold; padding: 4px 10px; border-radius: 12px; text-transform: uppercase; letter-spacing: 0.5px;">
                            Cancellation Approved
                        </span>
                        <h2 style="color: #1e293b; margin: 8px 0 0 0; font-size: 20px;">TapInX | Leave Cancellation Notice</h2>
                        <p style="color: #64748b; margin: 4px 0 0 0; font-size: 13px;">Request #{request_id} · Vendor: {vendor_name}</p>
                    </div>

                    <p style="color: #334155; font-size: 15px; margin-bottom: 14px;">
                        Hello <strong>{staff_name}</strong>,
                    </p>
                    <p style="color: #475569; font-size: 14px; margin-bottom: 20px; line-height: 1.5;">
                        Student <strong>{student_name}</strong> requested to cancel their leave request (<strong>#{request_id}</strong>). The cancellation has been <strong>verified and approved by the parent</strong> via mobile face authentication.
                    </p>

                    <div style="background: #fff1f2; border: 1px solid #fecdd3; border-radius: 8px; padding: 14px 16px; margin-bottom: 20px;">
                        <p style="margin: 0; color: #9f1239; font-size: 13px; font-weight: 600;">
                            &#9888; Attendance Notice:
                        </p>
                        <p style="margin: 4px 0 0 0; color: #881337; font-size: 13px; line-height: 1.4;">
                            The student is <strong>no longer on leave</strong>. Regular attendance marking applies as normal. The student may also re-apply for leave during these dates without restriction.
                        </p>
                    </div>

                    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 24px;">
                        <table style="width: 100%; border-collapse: collapse; font-size: 13px; color: #334155;">
                            <tr>
                                <td style="padding: 6px 0; color: #64748b; width: 140px;">Request ID:</td>
                                <td style="padding: 6px 0; font-weight: 600; color: #2563eb;">#{request_id}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Student Name:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{student_name}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Department:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{student_dept or 'N/A'}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Leave Type:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{leave_type}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Duration:</td>
                                <td style="padding: 6px 0; font-weight: 600;">{start_date} &rarr; {end_date}</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b; vertical-align: top;">Original Reason:</td>
                                <td style="padding: 6px 0; font-style: italic; color: #64748b;">"{reason}"</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #b91c1c; vertical-align: top; font-weight: 600;">Cancellation Reason:</td>
                                <td style="padding: 6px 0; font-weight: 600; color: #b91c1c;">"{cancellation_reason}"</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #047857; font-weight: 600;">Parent Approval:</td>
                                <td style="padding: 6px 0; font-weight: 600; color: #047857;">&#10004; Verified & Approved with Mobile Face Scan</td>
                            </tr>
                            <tr>
                                <td style="padding: 6px 0; color: #64748b;">Final Status:</td>
                                <td style="padding: 6px 0;"><span style="background: #fee2e2; color: #991b1b; padding: 2px 8px; border-radius: 4px; font-weight: bold; font-size: 11px;">CANCELLED</span></td>
                            </tr>
                        </table>
                    </div>

                    <div style="text-align: center; margin: 24px 0 16px 0;">
                        <a href="{portal_link}" style="background: #0f172a; color: #ffffff; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; font-size: 14px; display: inline-block;">
                            Open Staff Portal
                        </a>
                    </div>

                    <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 24px 0 16px 0;" />
                    <p style="color: #94a3b8; font-size: 11px; text-align: center; margin: 0;">
                        This is an automated operational notification generated by TapInX on behalf of {vendor_name}.
                    </p>
                </div>
                """

                try:
                    send_email(
                        subject=subject,
                        text_body=text_body,
                        recipient=staff_email,
                        html_body=html_body,
                        vendor_id=vendor_id,
                        email_type="leave_cancellation_notification",
                    )
                    logger.info(f"Leave cancellation email sent to {staff_email} for request #{request_id}")
                except Exception as ex:
                    logger.warning(f"Failed to send cancellation email to {staff_email}: {ex}")

        except Exception as e:
            logger.warning(f"Error in _send_cancellation_email_async worker: {e}")

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()


@leave_bp.route("/request", methods=["POST"])
@require_feature("leave_management")
def create_leave_request():
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    role_error = _require_role("user", "student", "parent")
    if role_error: return role_error
    
    data = request.get_json(silent=True) or {}
    student_id = data.get("student_id")
    leave_type = data.get("leave_type")
    reason = data.get("reason")
    start_date = data.get("start_date")
    end_date = data.get("end_date")
    try:
        start_time = _leave_time_value(data.get("start_time"), "10:00")
        end_time = _leave_time_value(data.get("end_time"), "18:00")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    
    if not all([student_id, leave_type, reason, start_date, end_date]):
        return jsonify({"error": "Missing required fields"}), 400

    try:
        parsed_start_date = parse_leave_date(start_date, "Start date")
        parsed_end_date = parse_leave_date(end_date, "End date")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if parsed_start_date > parsed_end_date:
        return jsonify({"error": "Start date cannot be after end date"}), 400
        
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        try:
            validate_leave_start_time(
                parsed_start_date,
                start_time,
                resolve_leave_timezone(c, vendor_id),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc), "error_code": "LEAVE_START_TIME_PASSED"}), 400
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f"Creating leave request for student_id={student_id}, vendor_id={vendor_id}")

        # Authenticate and resolve caller identity (parent vs student/user)
        is_parent_caller = getattr(g, "user_role", None) == "parent"
        parent_account = None

        if is_parent_caller:
            parent_account = _authenticated_parent(c, vendor_id)
            if not parent_account:
                return jsonify({"error": "Parent account not found or session invalid"}), 403

            # Parent must only submit leave for students linked to their account
            linked_person_ids = set()
            if parent_account.get("selected_person_id"):
                linked_person_ids.add(int(parent_account["selected_person_id"]))
            try:
                c.execute(
                    "SELECT person_id FROM student_parents WHERE vendor_id = ? AND parent_id = ?",
                    (vendor_id, parent_account["id"]),
                )
                for r in c.fetchall() or []:
                    pid_val = r[0] if not hasattr(r, "keys") else r["person_id"]
                    if pid_val is not None:
                        linked_person_ids.add(int(pid_val))
            except Exception:
                pass

            resolved_student_id = None
            if student_id:
                if str(student_id).isdigit() and int(student_id) in linked_person_ids:
                    resolved_student_id = int(student_id)
                elif str(student_id).strip().lower() == str(parent_account.get("student_number", "")).strip().lower():
                    resolved_student_id = parent_account.get("selected_person_id")
                else:
                    c.execute("""SELECT id FROM faces WHERE vendor_id = ? AND (
                                    CAST(id AS TEXT) = ? OR
                                    LOWER(TRIM(json_extract(custom_data, '$.student_id'))) = LOWER(TRIM(?)) OR
                                    LOWER(TRIM(json_extract(custom_data, '$.id_number'))) = LOWER(TRIM(?))
                                 )""", (vendor_id, str(student_id), str(student_id), str(student_id)))
                    row = c.fetchone()
                    if row:
                        cand_id = int(row[0] if not hasattr(row, "keys") else row["id"])
                        if cand_id in linked_person_ids:
                            resolved_student_id = cand_id

            if resolved_student_id is None:
                resolved_student_id = parent_account.get("selected_person_id")

            if not resolved_student_id or (linked_person_ids and resolved_student_id not in linked_person_ids):
                return jsonify({"error": "This parent account is not linked to that student"}), 403
            student_id = resolved_student_id

            # Validate student lifecycle status for parent leave request
            c.execute(
                "SELECT student_status, hostel_status, login_enabled FROM faces WHERE id = ? AND vendor_id = ?",
                (int(student_id), vendor_id),
            )
            l_chk = c.fetchone()
            if l_chk:
                st_stat = str(l_chk[0] or "active").lower()
                h_stat = str(l_chk[1] or "not_applicable").lower()
                l_en = l_chk[2] if l_chk[2] is not None else 1
                if st_stat in ("graduated", "left_college", "suspended") or l_en == 0 or h_stat == "left_hostel":
                    conn.close()
                    return jsonify({
                        "error": f"Leave requests cannot be submitted for deactivated students ({st_stat.replace('_', ' ').title()})"
                    }), 400
        else:
            # Never trust a body-supplied student ID. Resolve the student from the
            # authenticated account and only use the body field as a consistency check.
            if is_pg:
                c.execute(
                    "SELECT person_id FROM system_users WHERE vendor_id = %s AND username = %s AND role IN ('user', 'student')",
                    (vendor_id, g.username),
                )
            else:
                c.execute(
                    "SELECT person_id FROM system_users WHERE vendor_id = ? AND username = ? AND role IN ('user', 'student')",
                    (vendor_id, g.username),
                )
            authenticated_student = c.fetchone()
            authenticated_person_id = authenticated_student[0] if authenticated_student else None
            if authenticated_person_id is not None:
                student_id = authenticated_person_id
            elif isinstance(student_id, str) and student_id.strip().lower() == str(g.username).strip().lower():
                # Compatibility fallback for older student accounts without person_id.
                student_id = g.username
            else:
                return jsonify({"error": "Student account is not linked to a face record"}), 409

        # Resolve the authenticated username to faces.id for legacy accounts.
        if isinstance(student_id, str):
            if is_pg:
                c.execute("""
                    SELECT id FROM faces 
                    WHERE vendor_id = %s AND (
                        id::text = %s OR
                        LOWER(TRIM(custom_data::jsonb->>'student_id')) = LOWER(TRIM(%s)) OR
                        LOWER(TRIM(custom_data::jsonb->>'id_number')) = LOWER(TRIM(%s)) OR
                        LOWER(TRIM(custom_data::jsonb->>'employee_id')) = LOWER(TRIM(%s))
                    )
                """, (vendor_id, student_id, student_id, student_id, student_id))
            else:
                c.execute("""
                    SELECT id FROM faces 
                    WHERE vendor_id = ? AND (
                        CAST(id AS TEXT) = ? OR
                        LOWER(TRIM(json_extract(custom_data, '$.student_id'))) = LOWER(TRIM(?)) OR
                        LOWER(TRIM(json_extract(custom_data, '$.id_number'))) = LOWER(TRIM(?)) OR
                        LOWER(TRIM(json_extract(custom_data, '$.employee_id'))) = LOWER(TRIM(?))
                    )
                """, (vendor_id, student_id, student_id, student_id, student_id))
            
            row = c.fetchone()
            
            # --- Robust Fallback: Check system_users table if faces lookup failed ---
            if not row:
                logger.info(f"Faces lookup failed for {student_id}, trying system_users fallback...")
                if is_pg:
                    c.execute("SELECT person_id FROM system_users WHERE vendor_id = %s AND username = %s AND person_id IS NOT NULL", (vendor_id, student_id))
                else:
                    c.execute("SELECT person_id FROM system_users WHERE vendor_id = ? AND username = ? AND person_id IS NOT NULL", (vendor_id, student_id))
                row = c.fetchone()
            if row:
                if hasattr(row, 'keys') and 'id' in row.keys():
                    student_id = row['id']
                else:
                    student_id = row[0]
                logger.info(f"Resolved student_number {data.get('student_id')} to faces.id={student_id}")
            else:
                # If we couldn't resolve it and it's not numeric, it's definitely missing
                if not student_id.isdigit():
                    logger.error(f"Student {student_id} not found in faces table")
                    return jsonify({"error": f"Student with ID {student_id} not found in face records"}), 404
                return jsonify({"error": "Student account is not linked to a face record"}), 409

        # Verify student lifecycle status before inserting leave request
        c.execute(
            "SELECT student_status, hostel_status, login_enabled FROM faces WHERE id = ? AND vendor_id = ?",
            (int(student_id), vendor_id),
        )
        s_chk = c.fetchone()
        if s_chk:
            st_stat = str(s_chk[0] or "active").lower()
            h_stat = str(s_chk[1] or "not_applicable").lower()
            l_en = s_chk[2] if s_chk[2] is not None else 1
            if st_stat in ("graduated", "left_college", "suspended") or l_en == 0 or h_stat == "left_hostel":
                conn.close()
                return jsonify({
                    "error": f"Leave requests cannot be submitted for deactivated students ({st_stat.replace('_', ' ').title()})"
                }), 400

        # Check for overlapping leave requests for this student (active/pending/approved, not rejected or cancelled)
        if is_pg:
            c.execute("""
                SELECT id, leave_type, start_date, end_date, final_status
                FROM leave_requests
                WHERE vendor_id = %s AND student_id = %s
                  AND LOWER(TRIM(COALESCE(final_status, 'pending')))
                      NOT IN ('rejected', 'cancelled', 'completed')
                  AND LOWER(TRIM(COALESCE(cancellation_status, '')))
                      NOT IN ('approved', 'cancelled')
                  AND start_date <= %s AND end_date >= %s
                ORDER BY start_date ASC
                LIMIT 1
            """, (vendor_id, student_id, end_date, start_date))
        else:
            c.execute("""
                SELECT id, leave_type, start_date, end_date, final_status
                FROM leave_requests
                WHERE vendor_id = ? AND student_id = ?
                  AND LOWER(TRIM(COALESCE(final_status, 'pending')))
                      NOT IN ('rejected', 'cancelled', 'completed')
                  AND LOWER(TRIM(COALESCE(cancellation_status, '')))
                      NOT IN ('approved', 'cancelled')
                  AND start_date <= ? AND end_date >= ?
                ORDER BY start_date ASC
                LIMIT 1
            """, (vendor_id, student_id, end_date, start_date))

        overlap_row = c.fetchone()
        if overlap_row:
            overlap_data = get_row_dict(overlap_row)
            o_type = overlap_data.get("leave_type") if isinstance(overlap_data, dict) else overlap_row[1]
            o_start = overlap_data.get("start_date") if isinstance(overlap_data, dict) else overlap_row[2]
            o_end = overlap_data.get("end_date") if isinstance(overlap_data, dict) else overlap_row[3]
            o_stat = overlap_data.get("final_status") if isinstance(overlap_data, dict) else overlap_row[4]
            return jsonify({
                "error": f"You already have a leave request ({o_type}) from {o_start} to {o_end} (Status: {o_stat}). Overlapping leave dates are not permitted.",
                "error_code": "LEAVE_OVERLAP",
                "overlap": {
                    "leave_type": o_type,
                    "start_date": str(o_start),
                    "end_date": str(o_end),
                    "final_status": str(o_stat),
                }
            }), 409

        if is_pg:
            c.execute("""
                INSERT INTO leave_requests 
                (vendor_id, student_id, leave_type, reason, start_date, end_date, start_time, end_time) 
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
            """, (vendor_id, student_id, leave_type, reason, start_date, end_date, start_time, end_time))
            inserted = c.fetchone()
            request_id = inserted["id"] if hasattr(inserted, "keys") else inserted[0]
        else:
            c.execute("""
                INSERT INTO leave_requests 
                (vendor_id, student_id, leave_type, reason, start_date, end_date, start_time, end_time) 
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (vendor_id, student_id, leave_type, reason, start_date, end_date, start_time, end_time))
            request_id = c.lastrowid
        
        conn.commit()
        steps = snapshot_request(conn, vendor_id, request_id) if request_id else []
        if request_id:
            if not is_parent_caller:
                try:
                    from services.evolution_whatsapp_service import notify_leave_event_async
                    notify_leave_event_async(vendor_id, request_id, "raised")
                except Exception:
                    logger.warning(
                        "Unable to queue parent WhatsApp alert for leave request %s",
                        request_id,
                        exc_info=True,
                    )
            st1 = current_stage(steps)
            if st1 and st1.get("actor_type") == "parent":
                _notify_parent_when_current(conn, vendor_id, {
                    "id": request_id,
                    "vendor_id": vendor_id,
                    "student_id": student_id,
                })
            elif st1 and st1.get("actor_type") == "staff":
                _send_leave_stage_email_async(vendor_id, request_id, st1)
        return jsonify({"status": "success", "request_id": request_id, "approval_steps": steps})
    except Exception as e:
        if is_pg: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/request/<int:request_id>", methods=["PUT"])
@require_feature("leave_management")
def update_leave_request(request_id):
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    role_error = _require_role("user", "student", "parent", "super_admin")
    if role_error: return role_error

    data = request.json or {}
    new_leave_type = data.get("leave_type")
    new_reason = data.get("reason")
    new_start_date = data.get("start_date")
    new_end_date = data.get("end_date")
    try:
        new_start_time = _leave_time_value(data.get("start_time"), "10:00")
        new_end_time = _leave_time_value(data.get("end_time"), "18:00")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not all([new_leave_type, new_reason, new_start_date, new_end_date]):
        return jsonify({"error": "Missing required fields"}), 400

    try:
        parsed_start_date = parse_leave_date(new_start_date, "Start date")
        parsed_end_date = parse_leave_date(new_end_date, "End date")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if parsed_start_date > parsed_end_date:
        return jsonify({"error": "Start date cannot be after end date"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        try:
            validate_leave_start_time(
                parsed_start_date,
                new_start_time,
                resolve_leave_timezone(c, vendor_id),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc), "error_code": "LEAVE_START_TIME_PASSED"}), 400

        # 1. Fetch existing request
        if is_pg:
            c.execute("SELECT * FROM leave_requests WHERE id = %s AND vendor_id = %s", (request_id, vendor_id))
        else:
            c.execute("SELECT * FROM leave_requests WHERE id = ? AND vendor_id = ?", (request_id, vendor_id))
        row = c.fetchone()
        if not row:
            return jsonify({"error": "Leave request not found"}), 404
        req_row = get_row_dict(row)
        student_id = req_row["student_id"]

        # 2. Authorization check
        caller_role = getattr(g, "user_role", None)
        if caller_role in ("user", "student"):
            # Resolve caller's person_id
            if is_pg:
                c.execute("SELECT person_id FROM system_users WHERE vendor_id = %s AND username = %s AND role IN ('user', 'student')", (vendor_id, g.username))
            else:
                c.execute("SELECT person_id FROM system_users WHERE vendor_id = ? AND username = ? AND role IN ('user', 'student')", (vendor_id, g.username))
            u_row = c.fetchone()
            caller_person_id = (get_row_dict(u_row).get("person_id") if u_row and hasattr(u_row, "keys") else (u_row[0] if u_row else None))
            if caller_person_id is None:
                # Fallback to faces check
                if is_pg:
                    c.execute("""SELECT id FROM faces WHERE vendor_id = %s AND (
                        id::text = %s OR
                        LOWER(TRIM(custom_data::jsonb->>'student_id')) = LOWER(TRIM(%s)) OR
                        LOWER(TRIM(custom_data::jsonb->>'id_number')) = LOWER(TRIM(%s)) OR
                        LOWER(TRIM(custom_data::jsonb->>'employee_id')) = LOWER(TRIM(%s))
                    )""", (vendor_id, str(g.username), str(g.username), str(g.username), str(g.username)))
                else:
                    c.execute("""SELECT id FROM faces WHERE vendor_id = ? AND (
                        CAST(id AS TEXT) = ? OR
                        LOWER(TRIM(json_extract(custom_data, '$.student_id'))) = LOWER(TRIM(?)) OR
                        LOWER(TRIM(json_extract(custom_data, '$.id_number'))) = LOWER(TRIM(?)) OR
                        LOWER(TRIM(json_extract(custom_data, '$.employee_id'))) = LOWER(TRIM(?))
                    )""", (vendor_id, str(g.username), str(g.username), str(g.username), str(g.username)))
                f_row = c.fetchone()
                if f_row:
                    caller_person_id = f_row["id"] if hasattr(f_row, "keys") else f_row[0]
            if caller_person_id is None or int(caller_person_id) != int(student_id):
                return jsonify({"error": "You are not authorized to edit this leave request"}), 403

        elif caller_role == "parent":
            parent_account = _authenticated_parent(c, vendor_id)
            if not parent_account:
                return jsonify({"error": "Parent account not found or session invalid"}), 403
            linked_person_ids = set()
            if parent_account.get("selected_person_id"):
                linked_person_ids.add(int(parent_account["selected_person_id"]))
            try:
                c.execute("SELECT person_id FROM student_parents WHERE vendor_id = ? AND parent_id = ?", (vendor_id, parent_account["id"]))
                for r in c.fetchall() or []:
                    pid_val = r[0] if not hasattr(r, "keys") else r["person_id"]
                    if pid_val is not None: linked_person_ids.add(int(pid_val))
            except Exception:
                pass
            if int(student_id) not in linked_person_ids:
                return jsonify({"error": "You are not authorized to edit leave for this student"}), 403

        # 3. Check if any approval or rejection has already arrived
        final_status = str(req_row.get("final_status") or "pending").lower()
        if final_status != "pending":
            return jsonify({"error": f"Leave request cannot be edited because it is already {final_status}."}), 400

        stages = snapshot_request(conn, vendor_id, request_id, req_row)
        approved_stage = next((s for s in stages if str(s.get("status") or "").lower() == "approved"), None)
        if approved_stage:
            return jsonify({
                "error": f"Leave request cannot be edited once an approval has been granted ({approved_stage.get('display_name', 'Stage')})."
            }), 400

        rejected_stage = next((s for s in stages if str(s.get("status") or "").lower() == "rejected"), None)
        if rejected_stage:
            return jsonify({"error": "Leave request cannot be edited because it has been rejected."}), 400

        if int(req_row.get("is_cancellation") or 0) == 1:
            return jsonify({"error": "Cannot edit a leave request with an active or pending cancellation."}), 400

        for col in ("rector_status", "hod_status", "parent_status"):
            if str(req_row.get(col) or "").lower() == "approved":
                return jsonify({"error": "Leave request cannot be edited once an approval has been granted."}), 400

        # 4. Check for overlapping leave requests with other leaves
        if is_pg:
            c.execute("""
                SELECT id, leave_type, start_date, end_date, final_status
                FROM leave_requests
                WHERE vendor_id = %s AND student_id = %s
                  AND id != %s
                  AND LOWER(TRIM(COALESCE(final_status, 'pending')))
                      NOT IN ('rejected', 'cancelled', 'completed')
                  AND LOWER(TRIM(COALESCE(cancellation_status, '')))
                      NOT IN ('approved', 'cancelled')
                  AND start_date <= %s AND end_date >= %s
                ORDER BY start_date ASC
                LIMIT 1
            """, (vendor_id, student_id, request_id, new_end_date, new_start_date))
        else:
            c.execute("""
                SELECT id, leave_type, start_date, end_date, final_status
                FROM leave_requests
                WHERE vendor_id = ? AND student_id = ?
                  AND id != ?
                  AND LOWER(TRIM(COALESCE(final_status, 'pending')))
                      NOT IN ('rejected', 'cancelled', 'completed')
                  AND LOWER(TRIM(COALESCE(cancellation_status, '')))
                      NOT IN ('approved', 'cancelled')
                  AND start_date <= ? AND end_date >= ?
                ORDER BY start_date ASC
                LIMIT 1
            """, (vendor_id, student_id, request_id, new_end_date, new_start_date))

        overlap_row = c.fetchone()
        if overlap_row:
            overlap_data = get_row_dict(overlap_row)
            o_type = overlap_data.get("leave_type") if isinstance(overlap_data, dict) else overlap_row[1]
            o_start = overlap_data.get("start_date") if isinstance(overlap_data, dict) else overlap_row[2]
            o_end = overlap_data.get("end_date") if isinstance(overlap_data, dict) else overlap_row[3]
            o_stat = overlap_data.get("final_status") if isinstance(overlap_data, dict) else overlap_row[4]
            return jsonify({
                "error": f"You already have another leave request ({o_type}) from {o_start} to {o_end} (Status: {o_stat}). Overlapping leave dates are not permitted.",
                "error_code": "LEAVE_OVERLAP",
                "overlap": {
                    "leave_type": o_type,
                    "start_date": str(o_start),
                    "end_date": str(o_end),
                    "final_status": str(o_stat),
                }
            }), 409

        # 5. Execute Update
        if is_pg:
            c.execute("""
                UPDATE leave_requests
                SET leave_type = %s, reason = %s, start_date = %s, end_date = %s, start_time = %s, end_time = %s
                WHERE id = %s AND vendor_id = %s
            """, (new_leave_type, new_reason, new_start_date, new_end_date, new_start_time, new_end_time, request_id, vendor_id))
        else:
            c.execute("""
                UPDATE leave_requests
                SET leave_type = ?, reason = ?, start_date = ?, end_date = ?, start_time = ?, end_time = ?
                WHERE id = ? AND vendor_id = ?
            """, (new_leave_type, new_reason, new_start_date, new_end_date, new_start_time, new_end_time, request_id, vendor_id))

        conn.commit()
        return jsonify({
            "status": "success",
            "message": "Leave request updated successfully",
            "request_id": request_id
        })
    except Exception as e:
        if is_pg: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@leave_bp.route("/parent/pending", methods=["GET"])
@leave_bp.route("/parent/requests", methods=["GET"])
@leave_bp.route("/parent/history", methods=["GET"])
@require_feature("leave_management")
def get_parent_pending_requests():
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        parent = _authenticated_parent(c, vendor_id)
        if not parent:
            return jsonify({"error": "Parent access required"}), 403

        requested_student = request.args.get("student_number")
        if requested_student and requested_student.strip().lower() != str(parent["student_number"]).strip().lower():
            return jsonify({"error": "This parent account is not linked to that student"}), 403

        student_id = parent.get("selected_person_id")
        if student_id is None:
            # Compatibility for old parent rows created before selected_person_id.
            if is_pg:
                c.execute("SELECT person_id FROM system_users WHERE vendor_id = %s AND username = %s", (vendor_id, parent["student_number"]))
            else:
                c.execute("SELECT person_id FROM system_users WHERE vendor_id = ? AND username = ?", (vendor_id, parent["student_number"]))
            row = c.fetchone()
            student_id = row[0] if row else None
        if student_id is None:
            return jsonify({"requests": []})

        status_param = request.args.get("status")
        include_all = request.args.get("all") in ("1", "true") or request.path.endswith(("/requests", "/history"))

        def _format_for_parent(item_list):
            normalized = []
            for source in item_list:
                r = _parent_leave_payload(source)
                if int(r.get("is_cancellation") or 0) == 1:
                    orig_type = str(r.get("leave_type") or "Leave").replace("_", " ").title()
                    c_reason = r.get("cancellation_reason") or "Cancellation requested by student"
                    orig_reason = r.get("reason") or "No reason provided"
                    r["leave_type"] = f"Cancellation: {orig_type}"
                    r["reason"] = f"[CANCELLATION REQUEST] {c_reason} (Original: {orig_reason})"
                normalized.append(r)
            return normalized

        if include_all or status_param:
            if status_param and status_param != "all":
                c.execute("""SELECT * FROM leave_requests
                             WHERE student_id = ? AND vendor_id = ? AND final_status = ?
                             ORDER BY created_at DESC""", (student_id, vendor_id, status_param))
            else:
                c.execute("""SELECT * FROM leave_requests
                             WHERE student_id = ? AND vendor_id = ?
                             ORDER BY created_at DESC""", (student_id, vendor_id))
            rows = [get_row_dict(r) for r in c.fetchall()]
            attach_approval_steps(conn, rows)
            formatted = _format_for_parent(rows)
            return jsonify({"requests": formatted, "history": formatted})

        c.execute("""SELECT * FROM leave_requests
                     WHERE student_id = ? AND vendor_id = ? AND final_status = 'pending'
                     ORDER BY created_at DESC""", (student_id, vendor_id))
        rows = [get_row_dict(r) for r in c.fetchall()]
        attach_approval_steps(conn, rows)
        pending = [
            row for row in rows
            if row.get("current_stage") and row["current_stage"].get("actor_type") == "parent"
        ]
        return jsonify({"requests": _format_for_parent(pending)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@leave_bp.route("/parent/attendance", methods=["GET"])
@rate_limit(key_func=lambda: _parent_rate_key("parent-attendance"), limit=120, window=300)
def get_parent_student_attendance():
    """Return one shift-aware attendance day for the authenticated parent's student."""
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error

    requested_date = str(request.args.get("date") or "").strip() or date.today().isoformat()
    try:
        attendance_day = date.fromisoformat(requested_date)
    except ValueError:
        return jsonify({"error": "Date must use YYYY-MM-DD format"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        parent = _authenticated_parent(c, vendor_id)
        if not parent:
            return jsonify({"error": "Parent access required"}), 403

        person_id = parent.get("selected_person_id")
        if person_id is None:
            c.execute(
                "SELECT person_id FROM system_users WHERE vendor_id = ? AND username = ?",
                (vendor_id, parent.get("student_number")),
            )
            linked = c.fetchone()
            person_id = linked[0] if linked else None
        if person_id is None:
            return jsonify({"error": "No student is linked to this parent account"}), 404

        c.execute(
            """SELECT id, name, face_image, shift, department, designation, display_id
               FROM faces WHERE id = ? AND vendor_id = ? LIMIT 1""",
            (person_id, vendor_id),
        )
        student_row = c.fetchone()
        if not student_row:
            return jsonify({"error": "The linked student record was not found"}), 404
        student = get_row_dict(student_row)

        shift_policy = load_person_shift_policy(c, vendor_id, person_id)
        operational_filter, operational_params = build_operational_date_filter(
            requested_date,
            requested_date,
        )
        c.execute(
            f"""SELECT a.id, a.name, a.timestamp, a.status, a.activity, a.is_late,
                       a.captured_image, a.device_id, a.attendance_date
                  FROM attendance a
                 WHERE a.vendor_id = ? AND a.person_id = ?{operational_filter}
                 ORDER BY a.timestamp ASC, a.id ASC""",
            (vendor_id, person_id, *operational_params),
        )

        records = []
        for row in c.fetchall() or []:
            item = get_row_dict(row)
            timestamp = parse_db_datetime(item.get("timestamp"))
            operational_date = resolve_operational_date(
                item.get("attendance_date"), timestamp, shift_policy,
            )
            if operational_date != attendance_day:
                continue
            normalized_status = normalize_manual_action(item.get("status"))
            records.append({
                "id": item.get("id"),
                "timestamp": timestamp.isoformat(sep=" ", timespec="seconds")
                    if timestamp else str(item.get("timestamp") or ""),
                "time": timestamp.strftime("%I:%M %p") if timestamp else "",
                "status": normalized_status or str(item.get("status") or ""),
                "activity": item.get("activity"),
                "is_late": bool(item.get("is_late")),
                "device_id": item.get("device_id"),
                "captured_image": _parent_visible_image(item.get("captured_image")),
            })

        check_ins = [item for item in records if item["status"] == "CHECK_IN"]
        check_outs = [item for item in records if item["status"] == "CHECK_OUT"]
        response = jsonify({
            "date": requested_date,
            "student": {
                "id": student.get("id"),
                "display_id": student.get("display_id") or parent.get("student_number"),
                "student_number": parent.get("student_number"),
                "name": student.get("name"),
                "department": student.get("department"),
                "designation": student.get("designation"),
                "face_image": _parent_visible_image(student.get("face_image")),
            },
            "shift": {
                "name": shift_policy.name,
                "start_time": shift_policy.start_time,
                "end_time": shift_policy.end_time,
                "crosses_midnight": shift_policy.is_cross_midnight,
            },
            "summary": {
                "check_in_count": len(check_ins),
                "check_out_count": len(check_outs),
                "first_check_in": check_ins[0]["time"] if check_ins else None,
                "last_check_out": check_outs[-1]["time"] if check_outs else None,
                "current_status": records[-1]["status"] if records else None,
            },
            "attendance": records,
        })
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except Exception:
        logger.exception("Unable to load parent student attendance")
        return jsonify({"error": "Unable to load student attendance"}), 500
    finally:
        conn.close()

@leave_bp.route("/parent/face-status", methods=["GET"])
def parent_face_status():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    conn = get_db_connection()
    c = conn.cursor()
    try:
        parent = _authenticated_parent(c, vendor_id)
        if not parent:
            conn.close()
            return jsonify({"error": "Parent access required"}), 403
        face_registered = bool(
            parent.get("face_server_template") or parent.get("face_template") or parent.get("face_image")
        )
        c.execute(
            """
            SELECT id, status, created_at
            FROM face_reset_requests
            WHERE parent_id = ? AND vendor_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (parent["id"], vendor_id),
        )
        reset_row = c.fetchone()
        reset_request = None
        if reset_row:
            reset_request = {
                "id": reset_row["id"] if hasattr(reset_row, "keys") else reset_row[0],
                "status": reset_row["status"] if hasattr(reset_row, "keys") else reset_row[1],
                "created_at": reset_row["created_at"] if hasattr(reset_row, "keys") else reset_row[2],
            }
        conn.close()
        response = jsonify({
            "status": "success",
            "face_registered": face_registered,
            "face_reset_request": reset_request,
        })
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except Exception:
        conn.close()
        logger.exception("Unable to load parent face status")
        return jsonify({"error": "Unable to load parent face status"}), 500


@leave_bp.route("/parent/register-face", methods=["POST"])
@rate_limit(key_func=lambda: _parent_rate_key("parent-face-register"), limit=10, window=300)
def parent_register_face():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    
    try:
        data = _parent_face_json()
    except ParentFacePayloadTooLarge as exc:
        return jsonify({"error": str(exc)}), 413
    except ParentFaceError as exc:
        return jsonify({"error": str(exc)}), 400
    student_number = str(data.get("student_number") or "").strip()
    challenge_id = str(data.get("challenge_id") or "").strip()
    registration_request_id = str(data.get("registration_request_id") or "").strip()
    face_image = data.get("face_image")
    captured_frames = data.get("captured_frames")
    if not face_image and isinstance(captured_frames, list) and captured_frames:
        face_image = captured_frames[0]
    
    if not student_number or not face_image:
        return jsonify({"error": "student_number and live camera frames are required"}), 400
    if _parent_token_platform() == "web" and (not challenge_id or not registration_request_id):
        return jsonify({"error": "A secure registration request ID is required"}), 400

    conn = get_db_connection()
    c = conn.cursor()

    parent = _authenticated_parent(c, vendor_id)
    if not parent:
        conn.close()
        return jsonify({"error": "Parent access required"}), 403
    if student_number.strip().lower() != str(parent["student_number"]).strip().lower():
        conn.close()
        return jsonify({"error": "This parent account is not linked to that student"}), 403

    try:
        completed_response = _completed_registration_response(
            c,
            request_id=registration_request_id,
            vendor_id=vendor_id,
            parent_id=parent["id"],
            challenge_id=challenge_id,
        )
    except ParentFaceError as exc:
        conn.close()
        return jsonify({"error": str(exc)}), 409
    if completed_response is not None:
        conn.close()
        return jsonify(completed_response)

    # If this parent already has a registered face, flag it immediately instead
    # of silently overwriting. Re-registration must go through the face-reset flow.
    if parent.get("face_server_template") or parent.get("face_template") or parent.get("face_image"):
        conn.close()
        return jsonify({
            "status": "already_registered",
            "message": "Face is already registered for this parent account",
        }), 200

    try:
        is_pg = getattr(conn, "_is_pg", False)
        try:
            capture = _verify_parent_capture(
                conn,
                c,
                data=data,
                parent=parent,
                vendor_id=vendor_id,
                purpose="enrollment",
                primary_key="face_image",
            )
            server_template = _encode_face_template(capture.embedding)
        except ParentFaceError as exc:
            return jsonify({"error": str(exc)}), 401
        except RuntimeError:
            logger.exception("Parent face inference is unavailable")
            return jsonify({"error": "Face verification is temporarily unavailable"}), 503

        # Cross-entity vector duplicate check:
        # A parent CANNOT have the same face as any active student, or any other parent account.
        from services.face_duplicate_service import (
            check_parent_face_duplicate,
            extract_vectors_from_payload,
        )
        candidate_vecs = extract_vectors_from_payload(server_template)

        is_dup, dup_err = check_parent_face_duplicate(
            conn=conn,
            vendor_id=vendor_id,
            parent_id=parent["id"],
            candidate_vectors=candidate_vecs,
            candidate_image=face_image,
        )
        if is_dup:
            conn.close()
            return jsonify({"error": dup_err}), 409

        if is_pg:
            c.execute("UPDATE parent_users SET face_image = %s, face_template = %s, face_server_template = %s, face_server_model_version = %s WHERE id = %s AND vendor_id = %s AND COALESCE(face_image, '') = '' AND COALESCE(face_template, '') = '' AND COALESCE(face_server_template, '') = ''",
                      (face_image, server_template, server_template, PARENT_FACE_PIPELINE_VERSION, parent["id"], vendor_id))
        else:
            c.execute("UPDATE parent_users SET face_image = ?, face_template = ?, face_server_template = ?, face_server_model_version = ? WHERE id = ? AND vendor_id = ? AND COALESCE(face_image, '') = '' AND COALESCE(face_template, '') = '' AND COALESCE(face_server_template, '') = ''",
                      (face_image, server_template, server_template, PARENT_FACE_PIPELINE_VERSION, parent["id"], vendor_id))
        if c.rowcount == 0:
            conn.rollback()
            return jsonify({
                "status": "already_registered",
                "error": "Another secure registration has already completed for this parent account.",
            }), 409
        response_payload = {
            "status": "success",
            "server_verification_ready": True,
            "live_score": round(float(capture.live_score), 4),
            "quality": capture.quality or {},
            "registration_request_id": registration_request_id or None,
        }
        if registration_request_id:
            c.execute(
                """UPDATE parent_face_registration_requests
                      SET status = 'completed', response_json = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE request_hash = ? AND vendor_id = ? AND parent_id = ?
                      AND challenge_hash = ? AND status = 'pending'""",
                (
                    json.dumps(response_payload, separators=(",", ":")),
                    _registration_request_hash(registration_request_id), vendor_id, parent["id"],
                    _challenge_hash(challenge_id),
                ),
            )
            if c.rowcount != 1:
                conn.rollback()
                return jsonify({"error": "Registration request was already processed"}), 409
        conn.commit()
        try:
            from services.parent_security_notification_service import notify_parent_security_event_async
            notify_parent_security_event_async(vendor_id, parent["id"], "registration_succeeded")
        except Exception:
            logger.warning("Unable to queue parent registration notification", exc_info=True)
        return jsonify(response_payload)
    except Exception:
        conn.rollback()
        logger.exception("Unable to register parent face")
        return jsonify({"error": "Unable to register face"}), 500
    finally:
        conn.close()

@leave_bp.route("/parent/approve", methods=["POST"])
@require_feature("leave_management")
@rate_limit(key_func=lambda: _parent_rate_key("parent-leave-approve"), limit=30, window=300)
def parent_approve_request():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    
    try:
        data = _parent_face_json()
    except ParentFacePayloadTooLarge as exc:
        return jsonify({"error": str(exc)}), 413
    except ParentFaceError as exc:
        return jsonify({"error": str(exc)}), 400
    request_id = data.get("request_id")
    student_number = data.get("student_number")
    captured_face = data.get("captured_face")
    captured_frames = data.get("captured_frames")
    if not captured_face and isinstance(captured_frames, list) and captured_frames:
        captured_face = captured_frames[0]
    action = data.get("action")
    
    if not all([request_id, student_number, action]):
        return jsonify({"error": "Missing fields"}), 400
    if action not in ALLOWED_LEAVE_ACTIONS:
        return jsonify({"error": "Action must be approved or rejected"}), 400
    if not captured_face:
        return jsonify({"error": "Missing captured_face"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        parent = _authenticated_parent(c, vendor_id)
        if not parent:
            return jsonify({"error": "Parent access required"}), 403
        if student_number.strip().lower() != str(parent["student_number"]).strip().lower():
            return jsonify({"error": "This parent account is not linked to that student"}), 403
        student_id = parent.get("selected_person_id")
        if student_id is None:
            return jsonify({"error": "Parent account is not linked to a student record"}), 409

        c.execute("""SELECT * FROM leave_requests
                     WHERE id = ? AND vendor_id = ? AND student_id = ?
                       AND final_status = 'pending'""", (request_id, vendor_id, student_id))
        request_row_raw = c.fetchone()
        if not request_row_raw:
            return jsonify({"error": "Leave request is not awaiting this parent's decision"}), 409
        request_row = get_row_dict(request_row_raw)
        steps = snapshot_request(conn, vendor_id, request_id, request_row)
        stage = current_stage(steps)
        if not stage or stage.get("actor_type") != "parent":
            waiting_for = stage.get("display_name") if stage else "another stage"
            return jsonify({"error": f"Leave request is awaiting {waiting_for} approval"}), 409

        if not parent or not (parent.get('face_server_template') or parent.get('face_image') or parent.get('face_template')):
            return jsonify({"error": "Parent face not registered"}), 400

        try:
            capture = _verify_parent_capture(
                conn,
                c,
                data=data,
                parent=parent,
                vendor_id=vendor_id,
                purpose="approval",
                primary_key="captured_face",
                leave_request_id=request_id,
            )
            live_embedding = capture.embedding
            stored_server_template = parent.get("face_server_template")
            stored_embedding = None
            if (
                stored_server_template
                and parent.get("face_server_model_version") == PARENT_FACE_PIPELINE_VERSION
            ):
                try:
                    decoded, family = _decode_face_template(stored_server_template)
                    if family == FID1_FAMILY:
                        stored_embedding = decoded
                except ValueError:
                    stored_embedding = None

            # Migrate older server-template families using the audited enrollment
            # image. The live probe is never compared with a client assertion.
            if stored_embedding is None and parent.get("face_image"):
                enrolled = get_parent_face_inference().analyze_frame(parent["face_image"])
                stored_embedding = enrolled.embedding
                stored_server_template = _encode_face_template(stored_embedding)
                c.execute(
                    """UPDATE parent_users
                       SET face_server_template = ?, face_server_model_version = ?
                       WHERE id = ? AND vendor_id = ?""",
                    (
                        stored_server_template,
                        PARENT_FACE_PIPELINE_VERSION,
                        parent["id"],
                        vendor_id,
                    ),
                )
                conn.commit()
            if stored_embedding is None:
                return jsonify({"error": "Parent face must be registered again"}), 409
            similarity = float(np.dot(live_embedding, stored_embedding))
            verified = similarity >= PARENT_FACE_MATCH_THRESHOLD
            verification_method = "server_challenge_face_match"
        except ParentFaceError as exc:
            return jsonify({"error": str(exc)}), 401
        except RuntimeError:
            logger.exception("Parent face inference is unavailable")
            return jsonify({"error": "Face verification is temporarily unavailable"}), 503

        if not verified:
            attempts_used, attempts_remaining, locked = _record_parent_face_mismatch(
                conn,
                c,
                vendor_id=vendor_id,
                parent=parent,
                leave_request_id=request_id,
                similarity=similarity,
            )
            if locked:
                return jsonify({
                    "error": "Face verification failed three times. This parent session has been signed out for security.",
                    "code": "UNAUTHORIZED",
                    "reason_code": "PARENT_FACE_SESSION_LOCKED",
                    "attempts_used": attempts_used,
                    "attempts_remaining": 0,
                }), 401
            return jsonify({
                "error": f"Face did not match the registered parent. {attempts_remaining} attempt{'s' if attempts_remaining != 1 else ''} remaining.",
                "code": "FACE_MISMATCH",
                "attempts_used": attempts_used,
                "attempts_remaining": attempts_remaining,
            }), 401

        capture_digest = hashlib.sha256(_decode_parent_capture(captured_face)).hexdigest()

        # Check if this request is a cancellation request
        if int(request_row.get("is_cancellation") or 0) == 1:
            if action == "approved":
                meta_json = json.dumps({
                    "face_similarity": similarity,
                    "verification": verification_method,
                    "device_id": parent.get("device_id"),
                    "ip": request.remote_addr,
                    "capture_sha256": capture_digest,
                    "live_score": round(float(capture.live_score), 4),
                    "moire_score": round(float(capture.moire_score), 4),
                    "cancellation_approval": True,
                }, separators=(",", ":"))
                now_iso = datetime.now(timezone.utc).isoformat()

                if is_pg:
                    # 1. Update the parent stage directly in leave_request_stages with verified face capture
                    c.execute("""
                        UPDATE leave_request_stages
                        SET status = 'approved',
                            actor_id = %s,
                            actor_name = %s,
                            decided_at = %s,
                            decision_metadata = %s
                        WHERE request_id = %s AND vendor_id = %s AND actor_type = 'parent'
                    """, (str(parent["id"]), parent["student_number"], now_iso, meta_json, request_id, vendor_id))
                    # 2. Skip any remaining pending stages
                    c.execute("""
                        UPDATE leave_request_stages
                        SET status = 'skipped'
                        WHERE request_id = %s AND vendor_id = %s AND actor_type != 'parent' AND status = 'pending'
                    """, (request_id, vendor_id))
                    # 3. Mark final_status = 'cancelled', parent_status = 'approved', cancellation_status = 'approved', is_cancellation = 0
                    c.execute("""
                        UPDATE leave_requests
                        SET final_status = 'cancelled',
                            parent_status = 'approved',
                            cancellation_status = 'approved',
                            is_cancellation = 0
                        WHERE id = %s AND vendor_id = %s
                    """, (request_id, vendor_id))
                else:
                    c.execute("""
                        UPDATE leave_request_stages
                        SET status = 'approved',
                            actor_id = ?,
                            actor_name = ?,
                            decided_at = ?,
                            decision_metadata = ?
                        WHERE request_id = ? AND vendor_id = ? AND actor_type = 'parent'
                    """, (str(parent["id"]), parent["student_number"], now_iso, meta_json, request_id, vendor_id))
                    c.execute("""
                        UPDATE leave_request_stages
                        SET status = 'skipped'
                        WHERE request_id = ? AND vendor_id = ? AND actor_type != 'parent' AND status = 'pending'
                    """, (request_id, vendor_id))
                    c.execute("""
                        UPDATE leave_requests
                        SET final_status = 'cancelled',
                            parent_status = 'approved',
                            cancellation_status = 'approved',
                            is_cancellation = 0
                        WHERE id = ? AND vendor_id = ?
                    """, (request_id, vendor_id))
                conn.commit()

                try:
                    from services.evolution_whatsapp_service import notify_leave_event_async
                    notify_leave_event_async(vendor_id, request_id, "cancellation_approved")
                except Exception:
                    logger.warning(
                        "Unable to queue cancellation approval WhatsApp alert for request %s",
                        request_id,
                        exc_info=True,
                    )

                # Automated notification email to all staff members
                _send_cancellation_email_async(vendor_id, request_id)

                # Send FCM push notification to student / parent
                try:
                    from notifications import notify_parent_async
                    notify_parent_async(
                        student_id,
                        vendor_id,
                        "Leave Cancellation Approved",
                        "The leave request has been successfully cancelled and all staff members have been notified.",
                        {"type": "leave_cancelled", "request_id": str(request_id)},
                    )
                except Exception:
                    pass

                return jsonify({
                    "status": "success",
                    "message": "Leave cancelled successfully!",
                    "similarity": similarity,
                    "method": verification_method,
                })
            else:
                # Parent rejected cancellation
                if is_pg:
                    c.execute("""
                        UPDATE leave_requests
                        SET is_cancellation = 0,
                            cancellation_status = 'rejected',
                            final_status = 'approved'
                        WHERE id = %s AND vendor_id = %s
                    """, (request_id, vendor_id))
                else:
                    c.execute("""
                        UPDATE leave_requests
                        SET is_cancellation = 0,
                            cancellation_status = 'rejected',
                            final_status = 'approved'
                        WHERE id = ? AND vendor_id = ?
                    """, (request_id, vendor_id))
                conn.commit()
                try:
                    from services.evolution_whatsapp_service import notify_leave_event_async
                    notify_leave_event_async(vendor_id, request_id, "cancellation_rejected")
                except Exception:
                    logger.warning(
                        "Unable to queue cancellation rejection WhatsApp alert for request %s",
                        request_id,
                        exc_info=True,
                    )
                return jsonify({
                    "status": "success",
                    "message": "Leave cancellation was rejected. Original leave request remains active.",
                    "similarity": similarity,
                    "method": verification_method,
                })

        try:
            decide_current_stage(
                conn,
                vendor_id,
                request_row,
                action,
                actor_type="parent",
                role_key="parent",
                actor_id=parent["id"],
                actor_name=parent["student_number"],
                metadata={
                    "face_similarity": similarity,
                    "verification": verification_method,
                    "device_id": parent.get("device_id"),
                    "ip": request.remote_addr,
                    "capture_sha256": capture_digest,
                    "live_score": round(float(capture.live_score), 4),
                    "moire_score": round(float(capture.moire_score), 4),
                },
            )
        except (ValueError, RuntimeError):
            conn.rollback()
            return jsonify({"error": "Leave request was already processed"}), 409
        if action == "approved":
            new_steps = snapshot_request(conn, vendor_id, request_id)
            nxt_st = current_stage(new_steps)
            if nxt_st and nxt_st.get("actor_type") == "staff":
                _send_leave_stage_email_async(vendor_id, request_id, nxt_st)
            elif nxt_st is None:
                _send_student_leave_approved_email_async(vendor_id, request_id)
                try:
                    from services.evolution_whatsapp_service import notify_leave_event_async
                    notify_leave_event_async(vendor_id, request_id, "approved")
                except Exception:
                    pass
        return jsonify({"status": "success", "similarity": similarity, "method": verification_method})
    finally:
        conn.close()

@leave_bp.route("/admin/tracking", methods=["GET"])
@require_feature("leave_management")
def get_leave_tracking():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin", "staff")
    if role_error: return role_error
    
    role = request.args.get("role", "")
    staff = _authenticated_leave_staff(vendor_id, role)
    caller_role = getattr(g, "user_role", None)
    is_vendor_admin = caller_role in ("vendor_admin", "admin", "owner", "super_admin") and not request.headers.get("X-Leave-Staff-Token")
    if not staff:
        if is_vendor_admin:
            staff = {"id": None, "name": getattr(g, "username", "Admin"), "role": role or "admin", "department": None}
        else:
            return jsonify({"error": "A valid staff PIN session is required"}), 403
    dept = (staff.get("department") if staff else None) or (request.args.get("department") if is_vendor_admin else None)
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        today = datetime.now().date()
        
        # Base query for approved leaves
        query = """
            SELECT lr.*, f.name as student_name, f.department as student_dept,
                   f.custom_data as student_custom_data
            FROM leave_requests lr
            LEFT JOIN faces f ON lr.student_id = f.id
            WHERE lr.vendor_id = ? AND lr.final_status = 'approved'
            AND (lr.end_date >= ? OR lr.end_date < ?) -- Show upcoming and past due
        """
        params = [vendor_id, today - timedelta(days=1), today]
        
        if is_pg:
            query = query.replace('?', '%s')
            
        c.execute(query, tuple(params))
        requests = [get_row_dict(r) for r in c.fetchall()]
        attach_approval_steps(conn, requests)
        branch_keys = _configured_branch_keys(conn, vendor_id)
        
        tracking_data = []
        for req in requests:
            matching = [step for step in req.get("approval_steps", [])
                        if step.get("actor_type") == "staff" and step.get("role_key") == role]
            if not is_vendor_admin and not matching:
                continue
            scoped = any(step.get("department_scoped") for step in matching)
            if scoped:
                if not dept and not is_vendor_admin:
                    continue
                if dept and not _student_matches_department(req, dept, branch_keys):
                    continue
            student_id = req['student_id']
            end_date = req['end_date']
            if isinstance(end_date, str):
                from utils import parse_db_date
                end_date = parse_db_date(end_date)
            
            # Check if student has arrived since leave started
            # We look for any attendance record after start_date
            start_date = req['start_date']
            if isinstance(start_date, str):
                from utils import parse_db_date
                start_date = parse_db_date(start_date)

            if is_pg:
                c.execute("SELECT timestamp FROM attendance WHERE person_id = %s AND timestamp >= %s ORDER BY timestamp ASC LIMIT 1", 
                          (student_id, start_date))
            else:
                c.execute("SELECT timestamp FROM attendance WHERE person_id = ? AND timestamp >= ? ORDER BY timestamp ASC LIMIT 1", 
                          (student_id, start_date))
            
            arrival = c.fetchone()
            has_arrived = arrival is not None
            
            status_text = "On Leave"
            status_color = "blue"
            
            if has_arrived:
                status_text = "Arrived"
                status_color = "green"
            else:
                diff = (end_date - today).days
                if diff == 0:
                    status_text = "Will Arrive Today"
                    status_color = "orange"
                elif diff == 1:
                    status_text = "Will Arrive Tomorrow"
                    status_color = "blue"
                elif diff < 0:
                    status_text = "Has Not Arrived"
                    status_color = "red"
            
            req['tracking_status'] = status_text
            req['tracking_color'] = status_color
            req['arrival_time'] = get_row_dict(arrival)['timestamp'] if has_arrived else None
            tracking_data.append(req)
            
        return jsonify({"tracking": tracking_data})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/admin/pending", methods=["GET"])
@require_feature("leave_management")
def get_admin_pending_requests():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin", "staff")
    if role_error: return role_error
    
    role = request.args.get("role", "")
    staff = _authenticated_leave_staff(vendor_id, role)
    caller_role = getattr(g, "user_role", None)
    is_vendor_admin = caller_role in ("vendor_admin", "admin", "owner", "super_admin") and not request.headers.get("X-Leave-Staff-Token")
    if not staff:
        if is_vendor_admin:
            staff = {"id": None, "name": getattr(g, "username", "Admin"), "role": role or "admin", "department": None}
        else:
            return jsonify({"error": "A valid staff PIN session is required"}), 403
    dept = (staff.get("department") if staff else None) or (request.args.get("department") if is_vendor_admin else None)
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute("""
                SELECT lr.*, f.name AS student_name, f.department AS student_dept,
                       f.custom_data AS student_custom_data
                FROM leave_requests lr
                LEFT JOIN faces f ON lr.student_id = f.id
                WHERE lr.vendor_id = %s AND lr.final_status = 'pending'
                ORDER BY lr.created_at ASC
            """, (vendor_id,))
        else:
            c.execute("""
                SELECT lr.*, f.name AS student_name, f.department AS student_dept,
                       f.custom_data AS student_custom_data
                FROM leave_requests lr
                LEFT JOIN faces f ON lr.student_id = f.id
                WHERE lr.vendor_id = ? AND lr.final_status = 'pending'
                ORDER BY lr.created_at ASC
            """, (vendor_id,))
        rows = [get_row_dict(r) for r in c.fetchall()]
        attach_approval_steps(conn, rows)

        # Retrieve all configured approvers for workflow-specific warnings.
        if is_pg:
            c.execute("SELECT role, department FROM leave_staff WHERE vendor_id = %s", (vendor_id,))
        else:
            c.execute("SELECT role, department FROM leave_staff WHERE vendor_id = ?", (vendor_id,))
        configured_approvers = [(r[0], r[1]) for r in (c.fetchall() or [])]
        branch_keys = _configured_branch_keys(conn, vendor_id)

        pending = []
        for row in rows:
            stage = row.get("current_stage")
            if not stage or stage.get("actor_type") != "staff":
                continue
            student_br = _student_branch(row)
            row["student_branch"] = student_br

            stage_role = stage.get("role_key")
            is_scoped = bool(stage.get("department_scoped"))
            has_approver = any(
                str(assigned_role or '').lower() == str(stage_role or '').lower()
                and (not is_scoped or _student_matches_department(row, branch, branch_keys))
                for assigned_role, branch in configured_approvers
            )
            if not has_approver:
                row["no_approver_configured"] = True
                row["approver_warning"] = f"No {stage.get('display_name') or 'approver'} configured" + (f" for branch '{student_br or 'Unassigned'}'" if is_scoped else '')

            if not is_vendor_admin or (role and role not in ("vendor_admin", "admin", "owner", "super_admin", "all")):
                if stage.get("role_key") != role:
                    continue

            is_hod_or_scoped = bool(stage.get("department_scoped"))
            if is_hod_or_scoped:
                if dept:
                    if not _student_matches_department(row, dept, branch_keys):
                        continue
                elif not is_vendor_admin:
                    continue
            pending.append(row)
        return jsonify({"requests": pending})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/admin/history", methods=["GET"])
@require_feature("leave_management")
def get_admin_leave_history():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin", "staff")
    if role_error: return role_error
    
    role = request.args.get("role")
    status = request.args.get("status", "all")
    
    if not role:
        return jsonify({"error": "Role required"}), 400
    staff = _authenticated_leave_staff(vendor_id, role)
    caller_role = getattr(g, "user_role", None)
    is_vendor_admin = caller_role in ("vendor_admin", "admin", "owner", "super_admin") and not request.headers.get("X-Leave-Staff-Token")
    if not staff:
        if is_vendor_admin:
            staff = {"id": None, "name": getattr(g, "username", "Admin"), "role": role or "admin", "department": None}
        else:
            return jsonify({"error": "A valid staff PIN session is required"}), 403
    dept = (staff.get("department") if staff else None) or (request.args.get("department") if is_vendor_admin else None)
        
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f"Admin leave history fetch: role={role}, dept={dept}, status={status}, vendor_id={vendor_id}")

        query = """
            SELECT lr.*, f.name as student_name 
            FROM leave_requests lr
            JOIN faces f ON lr.student_id = f.id
            WHERE lr.vendor_id = ?
        """
        params = [vendor_id]

        if status != "all":
            query += " AND lr.final_status = ?"
            params.append(status)
        
        # Invert parameters if Postgres
        if is_pg:
            query = query.replace('?', '%s')

        c.execute(query, tuple(params))
        rows = [get_row_dict(r) for r in c.fetchall()]
        attach_approval_steps(conn, rows)
        filtered = []
        branch_keys = _configured_branch_keys(conn, vendor_id)
        for row in rows:
            matching = [step for step in row.get("approval_steps", []) if step.get("role_key") == role]
            if not matching and role not in ("vendor_admin", "admin", "owner", "super_admin", "all"):
                continue
            is_scoped = any(step.get("department_scoped") for step in matching)
            if is_scoped and not dept and not is_vendor_admin:
                continue
            if is_scoped and dept:
                # History follows the scope captured with the request, including
                # requests from an older workflow version.
                if is_pg:
                    c.execute("SELECT department, custom_data FROM faces WHERE id = %s", (row["student_id"],))
                else:
                    c.execute("SELECT department, custom_data FROM faces WHERE id = ?", (row["student_id"],))
                person = c.fetchone()
                person_data = get_row_dict(person) if person else {}
                row["student_dept"] = person_data.get("department") if isinstance(person_data, dict) else (person[0] if person else None)
                row["student_custom_data"] = person_data.get("custom_data") if isinstance(person_data, dict) else (person[1] if person else None)
                if not _student_matches_department(row, dept, branch_keys):
                    continue
            filtered.append(row)
        rows = filtered
        return jsonify({"history": rows})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/admin/approve", methods=["POST"])
@require_feature("leave_management")
def admin_approve_request():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin", "staff")
    if role_error: return role_error
    
    data = request.json
    request_id = data.get("request_id")
    role = data.get("role")
    action = data.get("action")
    
    if not all([request_id, role, action]):
        return jsonify({"error": "Missing fields"}), 400
    if action not in ALLOWED_LEAVE_ACTIONS:
        return jsonify({"error": "Action must be approved or rejected"}), 400
    staff = _authenticated_leave_staff(vendor_id, role)
    caller_role = getattr(g, "user_role", None)
    is_vendor_admin = caller_role in ("vendor_admin", "admin", "owner", "super_admin") and not request.headers.get("X-Leave-Staff-Token")
    if not staff:
        if is_vendor_admin:
            staff = {"id": None, "name": getattr(g, "username", "Admin"), "role": role or "admin", "department": None}
        else:
            return jsonify({"error": "A valid staff PIN session is required"}), 403

    dept = (staff.get("department") if staff else None) or ((data.get("department") or request.args.get("department")) if is_vendor_admin else None)

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute("""
                SELECT lr.*, COALESCE(f.name, 'Resident') AS student_name, f.department AS student_dept,
                       f.custom_data AS student_custom_data
                FROM leave_requests lr LEFT JOIN faces f ON lr.student_id = f.id
                WHERE lr.id = %s AND lr.vendor_id = %s AND lr.final_status = 'pending'
            """, (request_id, vendor_id))
        else:
            c.execute("""
                SELECT lr.*, COALESCE(f.name, 'Resident') AS student_name, f.department AS student_dept,
                       f.custom_data AS student_custom_data
                FROM leave_requests lr LEFT JOIN faces f ON lr.student_id = f.id
                WHERE lr.id = ? AND lr.vendor_id = ? AND lr.final_status = 'pending'
            """, (request_id, vendor_id))
        row = c.fetchone()
        if not row:
            return jsonify({"error": "Leave request is no longer awaiting approval"}), 409
        request_row = get_row_dict(row)
        stages = snapshot_request(conn, vendor_id, request_id, request_row)
        stage = current_stage(stages)
        if not stage or (stage.get("actor_type") != "staff" and not is_vendor_admin):
            waiting_for = stage.get("display_name") if stage else "another stage"
            return jsonify({"error": f"Leave request is awaiting {waiting_for} approval"}), 409
        if not is_vendor_admin and stage.get("role_key") != role:
            waiting_for = stage.get("display_name") if stage else "another stage"
            return jsonify({"error": f"Leave request is awaiting {waiting_for} approval"}), 409
        is_hod_or_scoped = bool(stage.get("department_scoped"))
        if is_hod_or_scoped and not dept and not is_vendor_admin:
            return jsonify({"error": "Your staff account has no assigned branch"}), 403
        branch_keys = _configured_branch_keys(conn, vendor_id) if is_hod_or_scoped else {}
        if is_hod_or_scoped and dept and not _student_matches_department(request_row, dept, branch_keys):
            student_b = _student_branch(request_row) or "another branch"
            return jsonify({"error": f"This request is for branch '{student_b}' and outside your assigned branch '{dept}'"}), 403

        is_override = stage.get("actor_type") != "staff" and is_vendor_admin
        decide_current_stage(
            conn,
            vendor_id,
            request_row,
            action,
            actor_type="staff" if not is_override else stage.get("actor_type"),
            role_key=role if not is_override else stage.get("role_key"),
            actor_id=staff.get("id"),
            actor_name=f"{staff.get('name') or role} (Admin override)" if is_override else (staff.get("name") or role),
            metadata={"ip": request.remote_addr, "department": staff.get("department"), "override": is_override},
            expected_stage_id=data.get("expected_stage_id"),
        )
        _notify_parent_when_current(conn, vendor_id, request_row)
        next_stage = None
        if action == "approved":
            new_steps = snapshot_request(conn, vendor_id, request_id)
            nxt_st = current_stage(new_steps)
            next_stage = nxt_st
            if nxt_st and nxt_st.get("actor_type") == "staff":
                _send_leave_stage_email_async(vendor_id, request_id, nxt_st)
            elif nxt_st and nxt_st.get("actor_type") == "parent":
                _notify_parent_when_current(conn, vendor_id, request_row)
            elif nxt_st is None:
                _send_student_leave_approved_email_async(vendor_id, request_id)
                try:
                    from services.evolution_whatsapp_service import notify_leave_event_async
                    notify_leave_event_async(vendor_id, request_id, "approved")
                except Exception:
                    pass
        elif action == "rejected":
            try:
                from services.evolution_whatsapp_service import notify_leave_event_async
                notify_leave_event_async(vendor_id, request_id, action)
            except Exception:
                pass
        return jsonify({"status": "success", "decided_stage": stage.get("display_name"),
                        "next_stage": next_stage.get("display_name") if next_stage else None})
    except (PermissionError, ValueError) as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 409
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/admin/generate-logins", methods=["POST"])
@require_feature("leave_management")
def generate_student_logins():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
    if role_error: return role_error
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        # Get all faces for this vendor
        if is_pg:
            c.execute("SELECT id, name, phone, custom_data FROM faces WHERE vendor_id = %s", (vendor_id,))
        else:
            c.execute("SELECT id, name, phone, custom_data FROM faces WHERE vendor_id = ?", (vendor_id,))
        faces = c.fetchall()
        
        created_count = 0
        skipped_count = 0
        
        for f in faces:
            row = get_row_dict(f)
            cd = json.loads(row.get('custom_data') or '{}')
            login_email = login_email_from_profile(cd)
            
            if not login_email:
                skipped_count += 1
                continue
                
            # Check if user already exists
            if is_pg:
                c.execute("SELECT username FROM system_users WHERE LOWER(username) = LOWER(%s)", (login_email,))
            else:
                c.execute("SELECT username FROM system_users WHERE LOWER(username) = LOWER(?)", (login_email,))
            if c.fetchone():
                skipped_count += 1
                continue
                
            # Student accounts are passwordless. Google is primary and the web
            # recovery path sends a browser-bound, single-use email code.
            if is_pg:
                c.execute(
                    """INSERT INTO system_users
                           (username, password, password_plain, role, vendor_id, person_id,
                            has_set_password, force_password_change)
                       VALUES (%s, NULL, NULL, 'student', %s, %s, 0, 0)""",
                    (login_email, vendor_id, row.get('id'))
                )
            else:
                c.execute(
                    """INSERT INTO system_users
                           (username, password, password_plain, role, vendor_id, person_id,
                            has_set_password, force_password_change)
                       VALUES (?, NULL, NULL, 'student', ?, ?, 0, 0)""",
                    (login_email, vendor_id, row.get('id'))
                )
            created_count += 1
            
        conn.commit()
        return jsonify({
            "status": "success", 
            "created": created_count, 
            "skipped": skipped_count,
            "message": f"Successfully created {created_count} email-based student logins."
        })
    except Exception as e:
        if is_pg: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/admin/verify-pin", methods=["POST"])
def verify_staff_pin():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
    if role_error: return role_error
    
    data = request.json
    pin = data.get("pin")
    
    if not pin:
        return jsonify({"error": "PIN required"}), 400
        
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute("SELECT id, name, role, department, navbar_items FROM leave_staff WHERE vendor_id = %s AND pin = %s", (vendor_id, pin))
        else:
            c.execute("SELECT id, name, role, department, navbar_items FROM leave_staff WHERE vendor_id = ? AND pin = ?", (vendor_id, pin))
        staff = c.fetchone()
        if staff:
            res = get_row_dict(staff)
            if not isinstance(res, dict):
                res = {"id": staff[0], "name": staff[1], "role": staff[2], "department": staff[3], "navbar_items": staff[4]}
            res["navbar_items"] = load_staff_nav_items_for_features(
                res.get("navbar_items"), _vendor_subscription_features(c, vendor_id),
            )
            if "leave_management" not in res["navbar_items"]:
                return jsonify({"error": "Leave management is not enabled for this vendor"}), 403
            res["access_token"] = generate_token_with_claims(
                f"leave_staff_{res['id']}",
                "leave_staff",
                {
                    "vendor_id": vendor_id,
                    "staff_id": res["id"],
                    "staff_role": res["role"],
                    "department": res.get("department"),
                },
                platform="web",
            )
            return jsonify({"status": "success", "staff": res})
        return jsonify({"error": "Invalid PIN"}), 401
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@leave_bp.route("/admin/staff-session", methods=["GET"])
def get_staff_session():
    """Return fresh staff permissions without asking for the PIN again."""
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin", "staff")
    if role_error:
        return role_error
    staff = _authenticated_leave_staff(vendor_id)
    if not staff:
        return jsonify({"error": "Staff session is invalid or no longer active", "code": "STAFF_SESSION_INVALID"}), 403
    return jsonify({"status": "success", "staff": staff})


def _uncovered_pending_approvals(conn, vendor_id, staff_id, role, department, branch_keys):
    """Count pending requests that would lose their last matching approver."""
    cursor = conn.cursor()
    cursor.execute(
        """SELECT department FROM leave_staff
             WHERE vendor_id = ? AND LOWER(TRIM(role)) = LOWER(TRIM(?)) AND id <> ?""",
        (vendor_id, role, staff_id),
    )
    alternatives = [row[0] for row in cursor.fetchall()]
    cursor.execute(
        """SELECT s.department_scoped, f.department, f.custom_data
             FROM leave_request_stages s
             JOIN leave_requests r ON r.id = s.request_id AND r.vendor_id = s.vendor_id
             LEFT JOIN faces f ON f.id = r.student_id AND f.vendor_id = r.vendor_id
            WHERE s.vendor_id = ? AND r.final_status = 'pending'
              AND s.actor_type = 'staff' AND s.status = 'pending'
              AND LOWER(TRIM(s.role_key)) = LOWER(TRIM(?))""",
        (vendor_id, role),
    )
    uncovered = 0
    for scoped, student_dept, custom_data in cursor.fetchall():
        scoped = bool(scoped)
        student = {"student_dept": student_dept, "student_custom_data": custom_data}
        if scoped and not _student_matches_department(student, department, branch_keys):
            continue
        if not scoped and alternatives:
            continue
        if scoped and any(_student_matches_department(student, alt, branch_keys) for alt in alternatives):
            continue
        uncovered += 1
    return uncovered


@leave_bp.route("/admin/staff", methods=["GET", "POST", "PUT", "DELETE"], strict_slashes=False)
def manage_staff():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if not vendor_id:
        return jsonify({"error": "Vendor context is required"}), 400
    if request.headers.get("X-Leave-Staff-Token"):
        return jsonify({"error": "Exit the staff session to manage approvers"}), 403
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
    if role_error: return role_error
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        vendor_features = _vendor_subscription_features(c, vendor_id)
        if request.method == "GET":
            if is_pg:
                c.execute("SELECT id, name, email, role, pin, department, navbar_items FROM leave_staff WHERE vendor_id = %s ORDER BY name, id", (vendor_id,))
            else:
                c.execute("SELECT id, name, email, role, pin, department, navbar_items FROM leave_staff WHERE vendor_id = ? ORDER BY name, id", (vendor_id,))
            staff = c.fetchall()
            payload = []
            for row in staff:
                item = get_row_dict(row)
                if not isinstance(item, dict):
                    item = {"id": row[0], "name": row[1], "email": row[2], "role": row[3], "pin": row[4], "department": row[5], "navbar_items": row[6]}
                item["navbar_items"] = load_staff_nav_items_for_features(
                    item.get("navbar_items"), vendor_features,
                )
                payload.append(item)
            return jsonify({"staff": payload})
            
        elif request.method == "POST":
            data = request.json or {}
            name = str(data.get("name") or "").strip()
            email = str(data.get("email") or "").strip() or None
            role = str(data.get("role") or "").strip()
            pin = str(data.get("pin") or "").strip()
            department = str(data.get("department") or "").strip() or None
            try:
                navbar_items = serialize_staff_nav_items_for_features(
                    data.get("navbar_items"), vendor_features,
                )
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            
            if not all([name, role, pin]):
                return jsonify({"error": "Missing required fields"}), 400
            if not pin.isdigit() or len(pin) != 4:
                return jsonify({"error": "PIN must contain exactly 4 digits"}), 400
                
            workflow = get_active_workflow(conn, vendor_id)
            matching_stages = [
                stage for stage in workflow["stages"]
                if stage.get("actor_type") == "staff" and stage.get("role_key") == role
            ]
            if not matching_stages:
                return jsonify({"error": "Role is not part of the active approval workflow"}), 400

            # Department-scoped roles require one approver per department.
            if any(stage.get("department_scoped") for stage in matching_stages):
                if not department:
                    return jsonify({"error": "Department required for this role"}), 400
                if is_pg:
                    c.execute("SELECT id, department FROM leave_staff WHERE vendor_id = %s AND LOWER(TRIM(role)) = LOWER(TRIM(%s))", (vendor_id, role))
                else:
                    c.execute("SELECT id, department FROM leave_staff WHERE vendor_id = ? AND LOWER(TRIM(role)) = LOWER(TRIM(?))", (vendor_id, role))
                branch_keys = _configured_branch_keys(conn, vendor_id)
                if any(_departments_match(row[1], department, branch_keys) for row in c.fetchall()):
                    return jsonify({"error": f"An approver for this role is already assigned to {department}"}), 409
            else:
                department = None

            # Check for duplicate PIN
            if is_pg:
                c.execute("SELECT id FROM leave_staff WHERE vendor_id = %s AND pin = %s", (vendor_id, pin))
            else:
                c.execute("SELECT id FROM leave_staff WHERE vendor_id = ? AND pin = ?", (vendor_id, pin))
            if c.fetchone():
                return jsonify({"error": "This PIN is already assigned to someone else"}), 409

            if is_pg:
                c.execute(
                    "INSERT INTO leave_staff (vendor_id, name, email, role, pin, department, navbar_items) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (vendor_id, name, email, role, pin, department, navbar_items)
                )
            else:
                c.execute(
                    "INSERT INTO leave_staff (vendor_id, name, email, role, pin, department, navbar_items) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (vendor_id, name, email, role, pin, department, navbar_items)
                )
            conn.commit()
            log_audit(
                "leave_staff_created",
                {"name": name, "email": email, "role": role, "department": department, "navbar_items": normalize_staff_nav_items(navbar_items)},
                target_vendor_id=vendor_id,
                actor=getattr(g, "username", None),
            )
            return jsonify({"status": "success", "message": "Staff added successfully"})

        elif request.method == "PUT":
            data = request.get_json(silent=True) or {}
            if not isinstance(data, dict):
                return jsonify({"error": "Invalid staff update"}), 400
            staff_id = data.get("id")
            if not staff_id:
                return jsonify({"error": "Staff id is required"}), 400

            if is_pg:
                c.execute(
                    "SELECT id, name, email, role, pin, department, navbar_items FROM leave_staff WHERE id = %s AND vendor_id = %s",
                    (staff_id, vendor_id),
                )
            else:
                c.execute(
                    "SELECT id, name, email, role, pin, department, navbar_items FROM leave_staff WHERE id = ? AND vendor_id = ?",
                    (staff_id, vendor_id),
                )
            current_row = c.fetchone()
            if not current_row:
                return jsonify({"error": "Staff member not found"}), 404
            current = get_row_dict(current_row)
            if not isinstance(current, dict):
                current = {
                    "id": current_row[0],
                    "name": current_row[1],
                    "email": current_row[2],
                    "role": current_row[3],
                    "pin": current_row[4],
                    "department": current_row[5],
                    "navbar_items": current_row[6],
                }

            name = str(data.get("name", current.get("name")) or "").strip()
            email = str(data.get("email", current.get("email")) or "").strip() or None
            role = str(data.get("role", current.get("role")) or "").strip()
            pin = str(data.get("pin", current.get("pin")) or "").strip()
            department = str(data.get("department", current.get("department")) or "").strip()
            if not all((name, role, pin)):
                return jsonify({"error": "Name, role, and PIN are required"}), 400
            profile_update = any(
                field in data for field in ("name", "role", "pin", "department")
            )
            if profile_update and (not pin.isdigit() or len(pin) != 4):
                return jsonify({"error": "PIN must contain exactly 4 digits"}), 400

            if profile_update:
                workflow = get_active_workflow(conn, vendor_id)
                matching_stages = [
                    stage for stage in workflow["stages"]
                    if stage.get("actor_type") == "staff" and stage.get("role_key") == role
                ]
                if not matching_stages:
                    return jsonify({"error": "Role is not part of the active approval workflow"}), 400

                department_scoped = any(stage.get("department_scoped") for stage in matching_stages)
                if department_scoped and not department:
                    return jsonify({"error": "Department required for this role"}), 400
                if not department_scoped:
                    department = None

            if profile_update and department_scoped:
                if is_pg:
                    c.execute(
                        "SELECT id, department FROM leave_staff WHERE vendor_id = %s AND LOWER(TRIM(role)) = LOWER(TRIM(%s)) AND id <> %s",
                        (vendor_id, role, staff_id),
                    )
                else:
                    c.execute(
                        "SELECT id, department FROM leave_staff WHERE vendor_id = ? AND LOWER(TRIM(role)) = LOWER(TRIM(?)) AND id <> ?",
                        (vendor_id, role, staff_id),
                    )
                branch_keys = _configured_branch_keys(conn, vendor_id)
                if any(_departments_match(row[1], department, branch_keys) for row in c.fetchall()):
                    return jsonify({"error": f"An approver for this role is already assigned to {department}"}), 409

            previous_role = current.get("role")
            previous_department = current.get("department")
            branch_keys = _configured_branch_keys(conn, vendor_id)
            scope_changed = (str(previous_role).lower() != role.lower() or
                             bool(previous_department) != bool(department) or
                             (previous_department and department and not _departments_match(previous_department, department, branch_keys)))
            if profile_update and scope_changed:
                uncovered = _uncovered_pending_approvals(conn, vendor_id, staff_id, previous_role, previous_department, branch_keys)
                if uncovered:
                    return jsonify({"error": f"This change would leave {uncovered} pending request(s) without an approver. Keep this role and branch or resolve those requests first."}), 409

            if profile_update:
                if is_pg:
                    c.execute(
                        "SELECT id FROM leave_staff WHERE vendor_id = %s AND pin = %s AND id <> %s",
                        (vendor_id, pin, staff_id),
                    )
                else:
                    c.execute(
                        "SELECT id FROM leave_staff WHERE vendor_id = ? AND pin = ? AND id <> ?",
                        (vendor_id, pin, staff_id),
                    )
                if c.fetchone():
                    return jsonify({"error": "This PIN is already assigned to someone else"}), 409

            try:
                navbar_items = serialize_staff_nav_items_for_features(
                    data.get("navbar_items", current.get("navbar_items")), vendor_features,
                )
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400

            if is_pg:
                c.execute(
                    "UPDATE leave_staff SET name = %s, email = %s, role = %s, pin = %s, department = %s, navbar_items = %s WHERE id = %s AND vendor_id = %s",
                    (name, email, role, pin, department, navbar_items, staff_id, vendor_id),
                )
            else:
                c.execute(
                    "UPDATE leave_staff SET name = ?, email = ?, role = ?, pin = ?, department = ?, navbar_items = ? WHERE id = ? AND vendor_id = ?",
                    (name, email, role, pin, department, navbar_items, staff_id, vendor_id),
                )
            if not c.rowcount:
                return jsonify({"error": "Staff member not found"}), 404
            conn.commit()
            normalized_items = normalize_staff_nav_items(navbar_items)
            log_audit(
                "leave_staff_updated",
                {
                    "staff_id": staff_id,
                    "previous_name": current.get("name"),
                    "previous_email": current.get("email"),
                    "previous_role": current.get("role"),
                    "previous_department": current.get("department"),
                    "name": name,
                    "email": email,
                    "role": role,
                    "department": department,
                    "navbar_items": normalized_items,
                },
                target_vendor_id=vendor_id,
                actor=getattr(g, "username", None),
            )
            return jsonify({
                "status": "success",
                "staff": {
                    "id": staff_id,
                    "name": name,
                    "email": email,
                    "role": role,
                    "pin": pin,
                    "department": department,
                    "navbar_items": normalized_items,
                },
            })
            
        elif request.method == "DELETE":
            staff_id = request.args.get("id")
            c.execute("SELECT role, department FROM leave_staff WHERE id = ? AND vendor_id = ?", (staff_id, vendor_id))
            existing = c.fetchone()
            if not existing:
                return jsonify({"error": "Staff member not found"}), 404
            branch_keys = _configured_branch_keys(conn, vendor_id)
            uncovered = _uncovered_pending_approvals(conn, vendor_id, staff_id, existing[0], existing[1], branch_keys)
            if uncovered:
                return jsonify({"error": f"Cannot remove the last approver for {uncovered} pending request(s). Resolve them or assign another approver first."}), 409
            if is_pg:
                c.execute("DELETE FROM leave_staff WHERE id = %s AND vendor_id = %s", (staff_id, vendor_id))
            else:
                c.execute("DELETE FROM leave_staff WHERE id = ? AND vendor_id = ?", (staff_id, vendor_id))
            conn.commit()
            log_audit(
                "leave_staff_deleted",
                {"staff_id": staff_id},
                target_vendor_id=vendor_id,
                actor=getattr(g, "username", None),
            )
            return jsonify({"status": "success"})
    finally:
        conn.close()


@leave_bp.route("/admin/workflow", methods=["GET", "PUT"])
@require_feature("leave_management")
def manage_leave_workflow():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if not vendor_id:
        return jsonify({"error": "Vendor context is required"}), 400
    conn = get_db_connection()
    try:
        if request.method == "GET":
            return jsonify({"workflow": get_active_workflow(conn, vendor_id)})

        role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
        if role_error:
            return role_error
        if request.headers.get("X-Leave-Staff-Token"):
            return jsonify({"error": "Exit the staff session to configure the workflow"}), 403

        payload = request.get_json(silent=True) or {}
        try:
            stages = normalize_stages(payload.get("stages"))
            old = get_active_workflow(conn, vendor_id)
            old_roles = {stage["role_key"] for stage in old["stages"] if stage.get("actor_type") == "staff"}
            new_roles = {stage["role_key"] for stage in stages if stage.get("actor_type") == "staff"}
            removed_roles = old_roles - new_roles
            if removed_roles:
                cursor = conn.cursor()
                cursor.execute(
                    """SELECT DISTINCT s.role_key FROM leave_request_stages s
                         JOIN leave_requests r ON r.id = s.request_id AND r.vendor_id = s.vendor_id
                        WHERE s.vendor_id = ? AND r.final_status = 'pending'
                          AND s.actor_type = 'staff' AND s.status = 'pending'""",
                    (vendor_id,),
                )
                blocked = sorted(removed_roles.intersection(row[0] for row in cursor.fetchall()))
                if blocked:
                    return jsonify({"error": "Cannot remove workflow roles with pending leave requests: " + ", ".join(blocked)}), 409
            workflow = replace_workflow(
                conn,
                vendor_id,
                payload.get("name") or "Leave Approval",
                stages,
                getattr(g, "username", None) or "administrator",
            )
        except ValueError as exc:
            conn.rollback()
            return jsonify({"error": str(exc)}), 400
        log_audit(
            "leave_workflow_updated",
            {"name": workflow.get("name"), "version": workflow.get("version"), "stages": workflow.get("stages")},
            target_vendor_id=vendor_id,
            actor=getattr(g, "username", None),
        )
        return jsonify({
            "status": "success",
            "workflow": workflow,
            "message": "Workflow saved. Existing leave requests keep their original approval path.",
        })
    finally:
        conn.close()


@leave_bp.route("/student/workflow", methods=["GET"])
@require_feature("leave_management")
def get_student_leave_workflow():
    """Return the active approval path without exposing approver credentials."""
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    role_error = _require_role("user", "student")
    if role_error:
        return role_error

    conn = get_db_connection()
    try:
        workflow = get_active_workflow(conn, vendor_id)
        return jsonify({
            "workflow": {
                "name": workflow.get("name"),
                "version": workflow.get("version"),
                "stages": [
                    {
                        "stage_key": stage.get("stage_key"),
                        "display_name": stage.get("display_name"),
                        "sequence": stage.get("sequence"),
                        "department_scoped": bool(stage.get("department_scoped")),
                    }
                    for stage in workflow.get("stages", [])
                ],
            }
        })
    finally:
        conn.close()

@leave_bp.route("/admin/departments", methods=["GET", "POST", "DELETE"], strict_slashes=False)
def manage_departments():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if request.headers.get("X-Leave-Staff-Token"):
        return jsonify({"error": "Exit the staff session to manage branches"}), 403
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
    if role_error: return role_error
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if request.method == "GET":
            if is_pg:
                c.execute("SELECT departments FROM vendors WHERE id = %s", (vendor_id,))
            else:
                c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
            res = c.fetchone()
            depts = json.loads(res[0] or '[]') if res and res[0] else []
            return jsonify({"departments": depts})
            
        elif request.method == "POST":
            dept_name = request.json.get("name")
            if not dept_name: return jsonify({"error": "Name required"}), 400
            
            if is_pg:
                c.execute("SELECT departments FROM vendors WHERE id = %s", (vendor_id,))
            else:
                c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
            res = c.fetchone()
            depts = json.loads(res[0] or '[]') if res and res[0] else []
            
            if dept_name in depts:
                return jsonify({"error": "Department already exists"}), 409
                
            depts.append(dept_name)
            if is_pg:
                c.execute("UPDATE vendors SET departments = %s WHERE id = %s", (json.dumps(depts), vendor_id))
            else:
                c.execute("UPDATE vendors SET departments = ? WHERE id = ?", (json.dumps(depts), vendor_id))
            conn.commit()
            return jsonify({"status": "success", "departments": depts})
            
        elif request.method == "DELETE":
            dept_name = request.args.get("name")
            if is_pg:
                c.execute("SELECT departments FROM vendors WHERE id = %s", (vendor_id,))
            else:
                c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
            res = c.fetchone()
            depts = json.loads(res[0] or '[]') if res and res[0] else []
            
            if dept_name in depts:
                depts.remove(dept_name)
                if is_pg:
                    c.execute("UPDATE vendors SET departments = %s WHERE id = %s", (json.dumps(depts), vendor_id))
                    # Also clean up staff associated with this department
                    c.execute("DELETE FROM leave_staff WHERE vendor_id = %s AND department = %s", (vendor_id, dept_name))
                else:
                    c.execute("UPDATE vendors SET departments = ? WHERE id = ?", (json.dumps(depts), vendor_id))
                    # Also clean up staff associated with this department
                    c.execute("DELETE FROM leave_staff WHERE vendor_id = ? AND department = ?", (vendor_id, dept_name))
                conn.commit()
            return jsonify({"status": "success", "departments": depts})
    finally:
        conn.close()

@leave_bp.route("/student/change-password", methods=["POST"])
def student_change_password():
    # Students and faculty on first login call this to set their own password
    auth_header = request.headers.get("Authorization")
    if not auth_header: return jsonify({"error": "Missing token"}), 401
    token = auth_header.split(" ")[1]
    user_data = verify_token(token)
    if not user_data or user_data['role'] not in ['user', 'faculty']:
        return jsonify({"error": "Student or faculty access required"}), 403
        
    data = request.json
    new_password = data.get("password")
    if not new_password: return jsonify({"error": "Password required"}), 400
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute(
            "UPDATE system_users SET password = ?, password_plain = NULL, has_set_password = 1 WHERE username = ?",
            (hash_password(new_password), user_data['username'])
        )
        conn.commit()
        return jsonify({"status": "success", "message": "Password updated successfully"})
    finally:
        conn.close()

@leave_bp.route('/admin/vendors/<int:vendor_id>/student-logins', methods=['GET'])
@require_auth(roles=['super_admin'])
def get_vendor_student_logins(vendor_id):
    # This is for SuperAdmin to see student passwords
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            # PostgreSQL uses ->> operator for JSONB
            c.execute("""
                SELECT u.username, u.last_active_at, f.name, u.has_set_password
                FROM system_users u
                LEFT JOIN faces f ON (
                    LOWER(TRIM(f.custom_data::jsonb->>'student_id')) = LOWER(TRIM(u.username)) OR
                    LOWER(TRIM(f.custom_data::jsonb->>'id_number')) = LOWER(TRIM(u.username))
                ) AND f.vendor_id = u.vendor_id
                WHERE u.vendor_id = %s AND u.role = 'user'
            """, (vendor_id,))
        else:
            # SQLite uses json_extract
            c.execute("""
                SELECT u.username, u.last_active_at, f.name, u.has_set_password
                FROM system_users u
                LEFT JOIN faces f ON (
                    LOWER(TRIM(json_extract(f.custom_data, '$.student_id'))) = LOWER(TRIM(u.username)) OR
                    LOWER(TRIM(json_extract(f.custom_data, '$.id_number'))) = LOWER(TRIM(u.username))
                ) AND f.vendor_id = u.vendor_id
                WHERE u.vendor_id = ? AND u.role = 'user'
            """, (vendor_id,))
            
        rows = c.fetchall()
        logins = []
        for row in rows:
            r = get_row_dict(row)
            logins.append({
                "username": r.get('username'),
                "last_login": r.get('last_active_at'),
                "full_name": r.get('name') or "Unknown Student",
                "status": "CHANGED" if r.get('has_set_password') == 1 else "DEFAULT"
            })
            
        return jsonify({"status": "success", "logins": logins})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route('/admin/vendors/<int:vendor_id>/faculty-logins', methods=['GET'])
@require_auth(roles=['super_admin'])
def get_vendor_faculty_logins(vendor_id):
    """SuperAdmin endpoint to view faculty credentials for a vendor."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("""
            SELECT username, last_active_at, has_set_password
            FROM system_users
            WHERE vendor_id = ? AND role = 'faculty'
            ORDER BY username ASC
        """, (vendor_id,))
        rows = c.fetchall()
        logins = []
        for row in rows:
            r = get_row_dict(row)
            logins.append({
                "username": r.get('username'),
                "last_login": r.get('last_active_at'),
                "status": "CHANGED" if r.get('has_set_password') == 1 else "DEFAULT"
            })
        return jsonify({"status": "success", "logins": logins})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@leave_bp.route('/admin/vendors/<int:vendor_id>/parents', methods=['GET'])
@require_auth(roles=['super_admin'])
def get_vendor_parents(vendor_id):
    # This is for SuperAdmin to see registered parents
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            # PostgreSQL uses ->> operator for JSONB
            c.execute("""
                SELECT p.id, p.username, p.student_number, p.contact_phone, p.face_image, p.created_at, f.name as student_name
                FROM parent_users p
                LEFT JOIN faces f ON (
                    LOWER(f.custom_data::jsonb->>'student_id') = LOWER(p.student_number) OR
                    LOWER(f.custom_data::jsonb->>'id_number') = LOWER(p.student_number)
                ) AND f.vendor_id = p.vendor_id
                WHERE p.vendor_id = %s AND p.face_image IS NOT NULL
            """, (vendor_id,))
        else:
            # SQLite uses json_extract
            c.execute("""
                SELECT p.id, p.username, p.student_number, p.contact_phone, p.face_image, p.created_at, f.name as student_name
                FROM parent_users p
                LEFT JOIN faces f ON (
                    LOWER(json_extract(f.custom_data, '$.student_id')) = LOWER(p.student_number) OR
                    LOWER(json_extract(f.custom_data, '$.id_number')) = LOWER(p.student_number)
                ) AND f.vendor_id = p.vendor_id
                WHERE p.vendor_id = ? AND p.face_image IS NOT NULL
            """, (vendor_id,))
        rows = c.fetchall()
        return jsonify({"status": "success", "parents": [get_row_dict(r) for r in rows]})
    except Exception as e:
        # Final fallback: just get parents without joining student names if anything else fails
        try:
            if is_pg:
                c.execute("SELECT * FROM parent_users WHERE vendor_id = %s AND face_image IS NOT NULL", (vendor_id,))
            else:
                c.execute("SELECT * FROM parent_users WHERE vendor_id = ? AND face_image IS NOT NULL", (vendor_id,))
            rows = c.fetchall()
            return jsonify({"status": "success", "parents": [get_row_dict(r) for r in rows]})
        except Exception as e2:
            return jsonify({"error": str(e2)}), 500
    finally:
        conn.close()

@leave_bp.route("/parent-faces", methods=["GET"])
def get_parent_faces():
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
    if role_error: return role_error
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            # Join with faces to get student name
            c.execute("""
                SELECT p.id, p.username, p.student_number, p.contact_phone, p.face_image, p.created_at, f.name as student_name
                FROM public.parent_users p
                LEFT JOIN faces f ON (f.custom_data::jsonb->>'student_id' = p.student_number OR f.custom_data::jsonb->>'id_number' = p.student_number) AND f.vendor_id = p.vendor_id
                WHERE p.vendor_id = %s AND p.face_image IS NOT NULL
            """, (vendor_id,))
        else:
            # Fallback for SQLite
            c.execute("""
                SELECT p.id, p.username, p.student_number, p.contact_phone, p.face_image, p.created_at, f.name as student_name
                FROM parent_users p
                LEFT JOIN faces f ON (json_extract(f.custom_data, '$.student_id') = p.student_number OR json_extract(f.custom_data, '$.id_number') = p.student_number) AND f.vendor_id = p.vendor_id
                WHERE p.vendor_id = ? AND p.face_image IS NOT NULL
            """, (vendor_id,))
        rows = c.fetchall()
        return jsonify({"parents": [get_row_dict(r) for r in rows]})
    except Exception as e:
        # Final fallback: just get parents without joining student names if anything else fails
        try:
            if is_pg:
                c.execute("SELECT * FROM parent_users WHERE vendor_id = %s AND face_image IS NOT NULL", (vendor_id,))
            else:
                c.execute("SELECT * FROM parent_users WHERE vendor_id = ? AND face_image IS NOT NULL", (vendor_id,))
            rows = c.fetchall()
            return jsonify({"parents": [get_row_dict(r) for r in rows]})
        except Exception as e2:
            return jsonify({"error": str(e2)}), 500
    finally:
        conn.close()

@leave_bp.route("/parent-faces/<int:parent_id>", methods=["DELETE"])
def delete_parent_face(parent_id):
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    role_error = _require_role("vendor_admin", "admin", "owner", "super_admin")
    if role_error: return role_error
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT student_number FROM parent_users WHERE id = ? AND vendor_id = ?", (parent_id, vendor_id))
        row = c.fetchone()
        if not row:
            return jsonify({"error": "Parent record not found"}), 404
        sn = row[0] if not hasattr(row, 'keys') else row['student_number']
        c.execute("DELETE FROM student_parents WHERE parent_id = ? AND vendor_id = ?", (parent_id, vendor_id))
        if sn:
            c.execute("DELETE FROM parent_tokens WHERE student_number = ? AND vendor_id = ?", (str(sn).strip(), vendor_id))
        c.execute("DELETE FROM parent_users WHERE id = ? AND vendor_id = ?", (parent_id, vendor_id))
        conn.commit()
        return jsonify({"status": "success", "message": "Parent account and face registration deleted."})
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@leave_bp.route("/student/history", methods=["GET"])
@require_feature("leave_management")
def get_student_history():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    role_error = _require_role("user", "student")
    if role_error:
        return role_error

    student_number = getattr(g, "username", None)
    import logging
    logger = logging.getLogger(__name__)
    logger.info("History fetch: user=%s, vendor=%s", student_number, vendor_id)

    if not student_number or not vendor_id:
        return jsonify({"error": "Authenticated student account is incomplete"}), 401

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)

        # The account-to-person link is authoritative. It prevents a student
        # from reading another student's history by changing request data.
        if is_pg:
            c.execute(
                """SELECT person_id FROM system_users
                   WHERE vendor_id = %s AND username = %s
                     AND role IN ('user', 'student') AND person_id IS NOT NULL""",
                (vendor_id, student_number),
            )
        else:
            c.execute(
                """SELECT person_id FROM system_users
                   WHERE vendor_id = ? AND username = ?
                     AND role IN ('user', 'student') AND person_id IS NOT NULL""",
                (vendor_id, student_number),
            )
        account_row = c.fetchone()
        if account_row:
            account_data = get_row_dict(account_row)
            person_id = account_data.get("person_id") if isinstance(account_data, dict) else account_row[0]
        else:
            person_id = None

        # Compatibility fallback for accounts created before person_id was
        # persisted on system_users.
        if person_id is None and is_pg:
            c.execute("""
                SELECT id FROM faces 
                WHERE vendor_id = %s AND (
                    id::text = %s OR
                    LOWER(TRIM(custom_data::jsonb->>'student_id')) = LOWER(TRIM(%s)) OR
                    LOWER(TRIM(custom_data::jsonb->>'id_number')) = LOWER(TRIM(%s)) OR
                    LOWER(TRIM(custom_data::jsonb->>'employee_id')) = LOWER(TRIM(%s))
                )
            """, (vendor_id, student_number, student_number, student_number, student_number))
        elif person_id is None:
            c.execute("""
                SELECT id FROM faces 
                WHERE vendor_id = ? AND (
                    CAST(id AS TEXT) = ? OR
                    LOWER(TRIM(json_extract(custom_data, '$.student_id'))) = LOWER(TRIM(?)) OR
                    LOWER(TRIM(json_extract(custom_data, '$.id_number'))) = LOWER(TRIM(?)) OR
                    LOWER(TRIM(json_extract(custom_data, '$.employee_id'))) = LOWER(TRIM(?))
                )
            """, (vendor_id, student_number, student_number, student_number, student_number))

        if person_id is None:
            face_row = c.fetchone()
            if face_row:
                face_data = get_row_dict(face_row)
                person_id = face_data.get("id") if isinstance(face_data, dict) else face_row[0]

        if person_id is None:
            logger.warning("Student history account is not linked: user=%s vendor=%s", student_number, vendor_id)
            return jsonify({"error": "Student account is not linked to a resident record"}), 409

        logger.info("Resolved history user=%s to person_id=%s", student_number, person_id)

        # Now fetch all requests for this person_id with student name
        if is_pg:
            c.execute("""
                SELECT lr.*, f.name as student_name 
                FROM leave_requests lr
                LEFT JOIN faces f ON lr.student_id = f.id AND f.vendor_id = lr.vendor_id
                WHERE lr.student_id = %s AND lr.vendor_id = %s 
                ORDER BY lr.created_at DESC
            """, (person_id, vendor_id))
        else:
            c.execute("""
                SELECT lr.*, f.name as student_name 
                FROM leave_requests lr
                LEFT JOIN faces f ON lr.student_id = f.id AND f.vendor_id = lr.vendor_id
                WHERE lr.student_id = ? AND lr.vendor_id = ? 
                ORDER BY lr.created_at DESC
            """, (person_id, vendor_id))
            
        rows = [get_row_dict(r) for r in c.fetchall()]
        attach_approval_steps(conn, rows)
        return jsonify({"status": "success", "requests": rows})
    finally:
        conn.close()


@leave_bp.route("/student/cancel-request", methods=["POST"])
@leave_bp.route("/cancel-request", methods=["POST"])
@require_feature("leave_management")
def cancel_leave_request():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    role_error = _require_role("user", "student", "parent")
    if role_error:
        return role_error

    data = request.json or {}
    request_id = data.get("request_id")
    cancellation_reason = (data.get("cancellation_reason") or "").strip()

    if not request_id:
        return jsonify({"error": "Missing request_id"}), 400
    if not cancellation_reason:
        return jsonify({"error": "Please provide a reason for cancelling this leave"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        caller_role = getattr(g, "user_role", None)

        # 1. Resolve student ID
        person_id = None
        if caller_role == "parent":
            parent = _authenticated_parent(c, vendor_id)
            if not parent:
                return jsonify({"error": "Parent access required"}), 403
            person_id = parent.get("selected_person_id")
        else:
            username = getattr(g, "username", None)
            if not username:
                return jsonify({"error": "Student account required"}), 401
            if is_pg:
                c.execute(
                    "SELECT person_id FROM system_users WHERE vendor_id = %s AND username = %s AND person_id IS NOT NULL",
                    (vendor_id, username),
                )
            else:
                c.execute(
                    "SELECT person_id FROM system_users WHERE vendor_id = ? AND username = ? AND person_id IS NOT NULL",
                    (vendor_id, username),
                )
            acct = c.fetchone()
            if acct:
                person_id = acct["person_id"] if hasattr(acct, "keys") else acct[0]
            if person_id is None:
                if is_pg:
                    c.execute("""SELECT id FROM faces WHERE vendor_id = %s AND (
                        id::text = %s OR
                        LOWER(TRIM(custom_data::jsonb->>'student_id')) = LOWER(TRIM(%s)) OR
                        LOWER(TRIM(custom_data::jsonb->>'id_number')) = LOWER(TRIM(%s)) OR
                        LOWER(TRIM(custom_data::jsonb->>'employee_id')) = LOWER(TRIM(%s))
                    )""", (vendor_id, username, username, username, username))
                else:
                    c.execute("""SELECT id FROM faces WHERE vendor_id = ? AND (
                        CAST(id AS TEXT) = ? OR
                        LOWER(TRIM(json_extract(custom_data, '$.student_id'))) = LOWER(TRIM(?)) OR
                        LOWER(TRIM(json_extract(custom_data, '$.id_number'))) = LOWER(TRIM(?)) OR
                        LOWER(TRIM(json_extract(custom_data, '$.employee_id'))) = LOWER(TRIM(?))
                    )""", (vendor_id, username, username, username, username))
                fc = c.fetchone()
                if fc:
                    person_id = fc["id"] if hasattr(fc, "keys") else fc[0]

        if person_id is None:
            return jsonify({"error": "Could not identify student record"}), 404

        # 2. Fetch the target leave request
        if is_pg:
            c.execute("""
                SELECT lr.*, f.name as student_name
                FROM leave_requests lr
                LEFT JOIN faces f ON lr.student_id = f.id
                WHERE lr.id = %s AND lr.vendor_id = %s AND lr.student_id = %s
            """, (request_id, vendor_id, person_id))
        else:
            c.execute("""
                SELECT lr.*, f.name as student_name
                FROM leave_requests lr
                LEFT JOIN faces f ON lr.student_id = f.id
                WHERE lr.id = ? AND lr.vendor_id = ? AND lr.student_id = ?
            """, (request_id, vendor_id, person_id))
        req_row = c.fetchone()
        if not req_row:
            return jsonify({"error": "Leave request not found or does not belong to you"}), 404

        req = get_row_dict(req_row)
        current_final = str(req.get("final_status") or "").lower()
        if current_final == "cancelled":
            return jsonify({"error": "This leave request has already been cancelled"}), 400
        if current_final == "rejected":
            return jsonify({"error": "Cannot cancel an already rejected leave request"}), 400
        if int(req.get("is_cancellation") or 0) == 1 and req.get("cancellation_status") == "pending":
            return jsonify({"error": "A cancellation request is already pending parent approval"}), 400

        # 3. Update leave_requests with cancellation intent
        if is_pg:
            c.execute("""
                UPDATE leave_requests
                SET is_cancellation = 1,
                    cancellation_reason = %s,
                    cancellation_status = 'pending',
                    final_status = 'pending',
                    parent_status = 'pending'
                WHERE id = %s AND vendor_id = %s
            """, (cancellation_reason, request_id, vendor_id))
        else:
            c.execute("""
                UPDATE leave_requests
                SET is_cancellation = 1,
                    cancellation_reason = ?,
                    cancellation_status = 'pending',
                    final_status = 'pending',
                    parent_status = 'pending'
                WHERE id = ? AND vendor_id = ?
            """, (cancellation_reason, request_id, vendor_id))

        # 4. In leave_request_stages, ensure stages exist and reset parent stage to pending
        snapshot_request(conn, vendor_id, request_id, req)
        if is_pg:
            c.execute("""
                UPDATE leave_request_stages
                SET status = 'pending', decided_at = NULL, actor_id = NULL, actor_name = NULL, decision_metadata = NULL
                WHERE request_id = %s AND vendor_id = %s AND actor_type = 'parent'
            """, (request_id, vendor_id))
        else:
            c.execute("""
                UPDATE leave_request_stages
                SET status = 'pending', decided_at = NULL, actor_id = NULL, actor_name = NULL, decision_metadata = NULL
                WHERE request_id = ? AND vendor_id = ? AND actor_type = 'parent'
            """, (request_id, vendor_id))

        conn.commit()

        if caller_role != "parent":
            try:
                from services.evolution_whatsapp_service import notify_leave_event_async
                notify_leave_event_async(vendor_id, request_id, "cancellation_requested")
            except Exception:
                logger.warning(
                    "Unable to queue parent WhatsApp alert for cancellation request %s",
                    request_id,
                    exc_info=True,
                )

        # 5. Send FCM push notification to parent
        try:
            from notifications import notify_parent_async
            student_name = req.get("student_name") or "Your student"
            orig_type = str(req.get("leave_type") or "leave").replace("_", " ").title()
            notify_parent_async(
                person_id,
                vendor_id,
                "Leave Cancellation awaiting your approval",
                f"{student_name} requested to cancel their leave ({orig_type}). Please review and approve with face verification.",
                {
                    "type": "leave_approval",
                    "request_id": str(request_id),
                    "stage": "parent",
                },
            )
        except Exception as ex:
            import logging
            logging.getLogger(__name__).warning("Could not send cancellation FCM: %s", ex)

        return jsonify({
            "status": "success",
            "message": "Leave cancellation request submitted successfully. Awaiting parent face approval."
        })
    finally:
        conn.close()


# ==============================================================================
# LIVE DYNAMIC STATUS BADGE (FOR EMAILS)
# ==============================================================================

def _generate_status_badge_png(status_key):
    """
    Generate an anti-aliased high-DPI (2x) PNG status pill badge.
    Works with Pillow ImageDraw.
    """
    import io
    import os
    from PIL import Image, ImageDraw, ImageFont

    width, height = 520, 72
    corner_radius = height // 2

    config = {
        "pending": {
            "bg": (239, 246, 255, 255),         # #eff6ff
            "border": (147, 197, 253, 255),     # #93c5fd
            "dot": (37, 99, 235, 255),          # #2563eb
            "text_color": (29, 78, 216, 255),   # #1d4ed8
            "label": "Action Required · Pending Review",
        },
        "approved": {
            "bg": (241, 245, 249, 255),         # #f1f5f9
            "border": (203, 213, 225, 255),     # #cbd5e1
            "dot": (16, 185, 129, 255),         # #10b981
            "text_color": (71, 85, 105, 255),   # #475569
            "label": "Completed · Already Approved",
        },
        "completed": {
            "bg": (236, 253, 245, 255),
            "border": (167, 243, 208, 255),
            "dot": (5, 150, 105, 255),
            "text_color": (6, 95, 70, 255),
            "label": "Leave Over · Resident Returned",
        },
        "cancelled": {
            "bg": (248, 250, 252, 255),         # #f8fafc
            "border": (226, 232, 240, 255),     # #e2e8f0
            "dot": (148, 163, 184, 255),        # #94a3b8
            "text_color": (100, 116, 139, 255), # #64748b
            "label": "Cancelled · Request Withdrawn",
        },
        "rejected": {
            "bg": (254, 242, 242, 255),         # #fef2f2
            "border": (254, 202, 202, 255),     # #fecaca
            "dot": (239, 68, 68, 255),          # #ef4444
            "text_color": (153, 27, 27, 255),   # #991b1b
            "label": "Closed · Request Rejected",
        },
    }

    style = config.get(status_key, config["pending"])

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    try:
        draw.rounded_rectangle(
            [(2, 2), (width - 3, height - 3)],
            radius=corner_radius,
            fill=style["bg"],
            outline=style["border"],
            width=3,
        )
    except AttributeError:
        draw.rectangle(
            [(2, 2), (width - 3, height - 3)],
            fill=style["bg"],
            outline=style["border"],
            width=3,
        )

    # Indicator circle
    dot_radius = 11
    dot_cx = 44
    dot_cy = height // 2
    draw.ellipse(
        [
            (dot_cx - dot_radius, dot_cy - dot_radius),
            (dot_cx + dot_radius, dot_cy + dot_radius),
        ],
        fill=style["dot"],
    )

    # Font setup
    font = None
    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "C:\\Windows\\Fonts\\arialbd.ttf",
        "C:\\Windows\\Fonts\\arial.ttf",
    ]
    for p in font_paths:
        try:
            if os.path.exists(p):
                font = ImageFont.truetype(p, 23)
                break
        except Exception:
            continue
    if font is None:
        try:
            font = ImageFont.load_default()
        except Exception:
            pass

    text_x = 72
    try:
        bbox = font.getbbox(style["label"])
        text_h = bbox[3] - bbox[1]
        text_y = (height - text_h) // 2 - bbox[1]
    except Exception:
        text_y = (height // 2) - 12

    draw.text((text_x, text_y), style["label"], fill=style["text_color"], font=font)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _generate_status_badge_svg(status_key):
    """Fallback vector SVG badge."""
    config = {
        "pending": ("#eff6ff", "#93c5fd", "#2563eb", "#1d4ed8", "Action Required · Pending Review"),
        "approved": ("#f1f5f9", "#cbd5e1", "#10b981", "#475569", "Completed · Already Approved"),
        "completed": ("#ecfdf5", "#a7f3d0", "#059669", "#065f46", "Leave Over · Resident Returned"),
        "cancelled": ("#f8fafc", "#e2e8f0", "#94a3b8", "#64748b", "Cancelled · Request Withdrawn"),
        "rejected": ("#fef2f2", "#fecaca", "#ef4444", "#991b1b", "Closed · Request Rejected"),
    }
    bg, border, dot, text_color, label = config.get(status_key, config["pending"])
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="260" height="36" viewBox="0 0 260 36">
  <rect x="0.5" y="0.5" width="259" height="35" rx="18" fill="{bg}" stroke="{border}" stroke-width="1.5"/>
  <circle cx="20" cy="18" r="5" fill="{dot}"/>
  <text x="34" y="22" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif" font-size="12" font-weight="600" fill="{text_color}">{label}</text>
</svg>"""


@leave_bp.route("/requests/<int:request_id>/status-badge.png", methods=["GET"])
@leave_bp.route("/requests/<int:request_id>/status-badge.svg", methods=["GET"])
@leave_bp.route("/requests/<int:request_id>/status-badge", methods=["GET"])
def get_leave_status_badge(request_id):
    """
    Public dynamic status badge for email clients.
    Re-evaluates leave status in real-time every time the email is opened.
    Disables browser & mail proxy caching via strict headers.
    """
    from flask import Response
    from utils import get_db_connection

    status_key = "pending"
    try:
        conn = get_db_connection()
        c = conn.cursor()
        is_pg = getattr(conn, "_is_pg", False)
        try:
            if is_pg:
                c.execute("""
                    SELECT final_status, cancellation_status, is_cancellation
                    FROM leave_requests
                    WHERE id = %s
                """, (request_id,))
            else:
                c.execute("""
                    SELECT final_status, cancellation_status, is_cancellation
                    FROM leave_requests
                    WHERE id = ?
                """, (request_id,))
            row = c.fetchone()
            if row:
                final_status = str(row[0] or "").lower()
                cancellation_status = str(row[1] or "").lower()

                if final_status == "cancelled" or cancellation_status == "approved":
                    status_key = "cancelled"
                elif final_status == "rejected":
                    status_key = "rejected"
                elif final_status == "completed":
                    status_key = "completed"
                elif final_status == "approved":
                    status_key = "approved"
                else:
                    status_key = "pending"
        finally:
            conn.close()
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("Error fetching leave badge status for #%s: %s", request_id, e)
        status_key = "pending"

    is_svg_requested = request.path.endswith(".svg") or "svg" in request.headers.get("Accept", "")

    if is_svg_requested:
        svg_content = _generate_status_badge_svg(status_key)
        resp = Response(svg_content, mimetype="image/svg+xml")
    else:
        try:
            png_bytes = _generate_status_badge_png(status_key)
            resp = Response(png_bytes, mimetype="image/png")
        except Exception as ex:
            import logging
            logging.getLogger(__name__).warning("PNG badge generation failed, falling back to SVG: %s", ex)
            svg_content = _generate_status_badge_svg(status_key)
            resp = Response(svg_content, mimetype="image/svg+xml")

    # Anti-caching headers for email proxies (Gmail Image Proxy, Yahoo, Outlook)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0, post-check=0, pre-check=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp

