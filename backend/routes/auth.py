import os
import re
import secrets
import string
from flask import Blueprint, request, jsonify, make_response, g
from datetime import datetime, date, timedelta
from services.auth_service import authenticate_vendor_access, verify_password, generate_token, check_vendor_status, verify_token, hash_password, generate_token_with_claims, extract_token, is_valid_login_email, normalize_login_email, WEB_TOKEN_TTL
from services.login_identity_service import (
    is_designated_kiosk_account,
    is_student_profile,
    kiosk_vendor_id_for_username,
)
from services.login_policy_service import can_use_password_login, uses_passwordless_web_login
from services.person_scope_service import is_student_vertical, person_type_for
from services.phone_utils import (
    digits_only as _phone_digits,
    is_valid_phone_digits,
    normalize_phone_storage,
    phone_search_tail,
    phones_match,
    sql_strip_phone_expr,
)
from services.tenant_identity_service import tenant_email_exists, tenant_username
from services.academic_access_service import FACULTY_CAPABLE_ROLES
from services.vendor_web_auth_policy_service import (
    allows_password_auth,
    allows_password_auth_for_role,
    get_vendor_web_auth_mode,
)
from services.login_email_otp_service import (
    EmailOtpCooldownError,
    EmailOtpError,
    OTP_TTL_MINUTES,
    cancel_email_otp,
    create_email_otp,
    verify_email_otp,
)
from middleware.handlers import rate_limit, get_client_ip
from origin_policy import get_allowed_web_origins
import json
import base64
import sqlite3
import logging
import time
import hashlib
from db_factory import get_table_columns
from services.display_id_service import acquire_vendor_mutation_locks
from services.subscription_capacity_service import (
    STAFF_ROLES,
    SubscriptionCapacityError,
    assert_capacity,
)
from utils import error_logger, log_audit

logger = logging.getLogger(__name__)

# We will need the app's db connection temporarily until we refactor database access
# We also need check_vendor_status, so we will import it locally inside functions or at the top


auth_bp = Blueprint('auth_bp', __name__)

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TEMPORARY_PASSWORD_ALPHABET = string.ascii_uppercase + string.digits
PARENT_LOGIN_MAX_BYTES = 16_384


def _parent_login_rate_key(scope="identity"):
    """Rate-limit a parent login without storing its email in the Redis key."""
    client_ip = get_client_ip()
    if scope == "ip":
        return f"parent-login:ip:{client_ip}"

    content_length = request.content_length
    if content_length is None or content_length > PARENT_LOGIN_MAX_BYTES:
        return f"parent-login:identity:{client_ip}:unknown"
    try:
        data = request.get_json(silent=True)
    except Exception:
        data = None
    identifier = ""
    if isinstance(data, dict):
        identifier = str(data.get("student_email") or data.get("student_id") or "").strip().lower()
    identity_hash = hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:20]
    return f"parent-login:identity:{client_ip}:{identity_hash}"


def _temporary_password(length=5):
    if length < 2:
        raise ValueError("Temporary password length must be at least two")
    characters = [secrets.choice(string.ascii_uppercase), secrets.choice(string.digits)]
    characters.extend(secrets.choice(TEMPORARY_PASSWORD_ALPHABET) for _ in range(length - 2))
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def _masked_email(value):
    local, separator, domain = str(value or "").strip().partition("@")
    if not separator:
        return "your registered email"
    visible = local[:2] if len(local) > 2 else local[:1]
    return f"{visible}{'*' * max(3, len(local) - len(visible))}@{domain}"


@auth_bp.route("/auth/forgot-password", methods=["POST"])
@rate_limit(limit=3, window=900)
@error_logger
def forgot_password():
    """Send a one-time sign-in code, or reset a legacy administrator password."""
    from app import get_db_connection
    from services.email_service import send_email

    data = request.json or {}
    email = str(data.get("email") or "").strip().lower()
    device_id = str(data.get("device_id") or "").strip()
    platform = str(data.get("platform") or "web").strip().lower()
    if not EMAIL_PATTERN.fullmatch(email):
        return jsonify({"error": "Enter a valid registered email address"}), 400

    conn = get_db_connection()
    try:
        c = conn.cursor()
        is_pg = getattr(conn, "_is_pg", False)
        placeholder = "%s" if is_pg else "?"

        # Academic users never receive or store a password. Google is the
        # primary sign-in method; this short-lived code is the recovery path.
        c.execute(
            f"""SELECT username, role, vendor_id FROM system_users
                WHERE LOWER(TRIM(COALESCE(NULLIF(login_email, ''), username))) = LOWER(TRIM({placeholder}))
                  AND LOWER(role) IN ('student', 'faculty', 'year_admin', 'branch_admin')
                LIMIT 1""",
            (email,),
        )
        passwordless_account = c.fetchone()
        if passwordless_account:
            if platform != "web":
                return jsonify({
                    "error": "One-time email sign-in is available on the web app only",
                    "code": "WEB_ONLY_SIGN_IN_CODE",
                }), 403
            if not device_id:
                return jsonify({
                    "error": "A browser identifier is required to request a sign-in code",
                    "code": "DEVICE_ID_REQUIRED",
                }), 400
            username = passwordless_account["username"] if hasattr(passwordless_account, "keys") else passwordless_account[0]
            vendor_id = passwordless_account["vendor_id"] if hasattr(passwordless_account, "keys") else passwordless_account[2]
            try:
                challenge_id, verification_code = create_email_otp(
                    conn, username, vendor_id, device_id
                )
            except EmailOtpCooldownError as exc:
                return jsonify({
                    "status": "verification_required",
                    "message": "A sign-in code was sent recently.",
                    "requires_email_otp": True,
                    "challenge_id": exc.challenge_id,
                    "masked_email": _masked_email(username),
                    "expires_in": OTP_TTL_MINUTES * 60,
                    "resend_in": exc.retry_after,
                }), 202

            subject = "Your TapInX one-time sign-in code"
            body = (
                f"Your TapInX sign-in code is: {verification_code}\n\n"
                f"This code expires in {OTP_TTL_MINUTES} minutes and can be used only once.\n\n"
                "If you did not request this code, do not share it and contact your administrator."
            )
            try:
                send_email(
                    subject,
                    body,
                    email,
                    vendor_id=vendor_id,
                    email_type="authentication",
                )
            except Exception:
                cancel_email_otp(conn, challenge_id)
                logger.exception("Unable to deliver passwordless sign-in code username=%s", username)
                return jsonify({
                    "error": "The sign-in code could not be delivered. Please try again later.",
                    "code": "EMAIL_OTP_DELIVERY_FAILED",
                }), 503

            return jsonify({
                "status": "verification_required",
                "message": "A one-time sign-in code was sent to your registered email.",
                "requires_email_otp": True,
                "challenge_id": challenge_id,
                "masked_email": _masked_email(username),
                "expires_in": OTP_TTL_MINUTES * 60,
                "resend_in": 60,
            }), 202

        # Preserve the established password-reset flow for vendor and system
        # administrators. Parent authentication is implemented separately.
        c.execute(
            f"""SELECT username, role, vendor_id FROM system_users
                WHERE LOWER(TRIM(username)) = LOWER(TRIM({placeholder}))
                  AND role IN ('super_admin', 'vendor_admin', 'admin', 'owner')
                LIMIT 1""",
            (email,),
        )
        account = c.fetchone()

        # Vendor administrators may use a non-email username while the email is
        # stored on the vendor record.
        if not account:
            c.execute(
                f"""SELECT su.username, su.role, su.vendor_id
                    FROM system_users su
                    JOIN vendors v ON v.id = su.vendor_id
                    WHERE LOWER(TRIM(v.email)) = LOWER(TRIM({placeholder}))
                      AND su.role IN ('vendor_admin', 'admin', 'owner')
                    ORDER BY CASE WHEN su.role = 'vendor_admin' THEN 0 ELSE 1 END
                    LIMIT 1""",
                (email,),
            )
            account = c.fetchone()

        if not account:
            return jsonify({"error": "No web-login account is registered with this email"}), 404

        username = account["username"] if hasattr(account, "keys") else account[0]
        account_vendor_id = account["vendor_id"] if hasattr(account, "keys") else account[2]
        if platform == "web" and account_vendor_id is not None:
            web_auth_mode = get_vendor_web_auth_mode(conn, account_vendor_id)
            if not allows_password_auth(web_auth_mode):
                return jsonify({
                    "error": "This institution requires Google SSO for web sign-in.",
                    "code": "WEB_PASSWORD_AUTH_DISABLED",
                }), 403
        login_email = normalize_login_email(email)
        c.execute(
            f"""SELECT username FROM system_users
                WHERE LOWER(username) = LOWER({placeholder})
                  AND username <> {placeholder}
                LIMIT 1""",
            (login_email, username),
        )
        if c.fetchone():
            return jsonify({"error": "This email is already assigned to another login account"}), 409

        temporary_password = _temporary_password()
        # This also migrates a legacy administrator username to its verified
        # email address so subsequent web logins use one stable identity.
        c.execute(f"DELETE FROM active_sessions WHERE username = {placeholder}", (username,))
        c.execute(
            f"""UPDATE system_users
                SET username = {placeholder}, password = {placeholder}, password_plain = NULL,
                    has_set_password = 0, force_password_change = 1
                WHERE username = {placeholder}""",
            (login_email, hash_password(temporary_password), username),
        )
        if c.rowcount != 1:
            conn.rollback()
            return jsonify({"error": "Unable to reset this account"}), 409

        username = login_email

        subject = "Your TapInX temporary password"
        body = (
            "A password reset was requested for your TapInX account.\n\n"
            f"Username: {username}\n"
            f"Temporary password: {temporary_password}\n\n"
            "Sign in using this temporary password. You will be required to create "
            "a new password immediately. If you did not request this reset, contact "
            "your administrator."
        )
        try:
            send_email(subject, body, email)
        except Exception:
            conn.rollback()
            logger.exception("Unable to deliver forgot-password email")
            return jsonify({"error": "Password reset email could not be delivered. Please try again later."}), 503

        conn.commit()
        return jsonify({"status": "success", "message": "A temporary password was sent to your registered email."})
    finally:
        conn.close()


@auth_bp.route("/auth/change-password", methods=["POST"])
@error_logger
def change_password():
    """Replace a temporary/current password for the authenticated web account."""
    from app import get_db_connection

    token = extract_token(request.headers.get("Authorization")) or request.cookies.get("token")
    token_data = verify_token(token) if token else None
    if not token_data or not token_data.get("username"):
        return jsonify({"error": "Authentication required"}), 401

    new_password = str((request.json or {}).get("password") or "")
    if len(new_password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if len(new_password) > 128:
        return jsonify({"error": "Password must be 128 characters or fewer"}), 400

    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT password, role, has_set_password, force_password_change FROM system_users WHERE username = ?",
            (token_data["username"],),
        )
        account = c.fetchone()
        if not account:
            return jsonify({"error": "Account not found"}), 404
        stored_password = account["password"] if hasattr(account, "keys") else account[0]
        role = account["role"] if hasattr(account, "keys") else account[1]
        has_set_password = account["has_set_password"] if hasattr(account, "keys") else account[2]
        force_change = account["force_password_change"] if hasattr(account, "keys") else account[3]
        if uses_passwordless_web_login(role, "web"):
            return jsonify({
                "error": "This account is passwordless. Use Google or a one-time email code.",
                "code": "PASSWORDLESS_ACCOUNT",
            }), 403
        is_required_change = force_change == 1 or (role in {"user", "student", "faculty", "year_admin", "branch_admin"} and has_set_password != 1)
        current_password = str((request.json or {}).get("current_password") or "")
        if not is_required_change and not verify_password(current_password, stored_password):
            return jsonify({"error": "Current password is required"}), 403

        c.execute(
            """UPDATE system_users
               SET password = ?, password_plain = NULL,
                   has_set_password = 1, force_password_change = 0
               WHERE username = ?""",
            (hash_password(new_password), token_data["username"]),
        )
        if c.rowcount != 1:
            conn.rollback()
            return jsonify({"error": "Account not found"}), 404
        conn.commit()
        return jsonify({"status": "success"})
    finally:
        conn.close()


@auth_bp.route("/auth/me", methods=["GET"])
def get_current_user():
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    
    auth_header = request.headers.get('Authorization')
    token = extract_token(auth_header) or request.cookies.get('token')
    data = verify_token(token)
    if not data:
        return jsonify({"error": "Invalid token"}), 401
    
    username = data['username']
    conn = get_db_connection()
    try:
        if not getattr(conn, "_is_pg", False):
            conn.row_factory = sqlite3.Row
    except Exception:
        pass
    c = conn.cursor()
    if data.get("role") == "parent":
        c.execute(
            """SELECT vendor_id, student_number, selected_person_id, session_version
               FROM parent_users WHERE username = ?""",
            (username,),
        )
        parent = c.fetchone()
        if not parent:
            conn.close()
            return jsonify({"error": "User not found"}), 404
        parent_dict = dict(parent) if hasattr(parent, "keys") else {
            "vendor_id": parent[0], "student_number": parent[1],
            "selected_person_id": parent[2], "session_version": parent[3],
        }
        try:
            token_session_version = int(data.get("sv"))
        except (TypeError, ValueError):
            token_session_version = None
        if token_session_version != int(parent_dict.get("session_version") or 1):
            conn.close()
            return jsonify({"error": "Session expired", "code": "UNAUTHORIZED"}), 401
        user_dict = {
            "username": username,
            "role": "parent",
            "vendor_id": parent_dict.get("vendor_id"),
            "person_id": parent_dict.get("selected_person_id"),
            "student_number": parent_dict.get("student_number"),
        }
    else:
        c.execute("SELECT * FROM system_users WHERE username = ?", (username,))
        user = c.fetchone()
        if not user:
            conn.close()
            return jsonify({"error": "User not found"}), 404
        user_dict = dict(user)
    # Remove password
    if 'password' in user_dict: del user_dict['password']
    # Get Vendor Details
    vendor_id = user_dict.get('vendor_id')
    features = []
    frontend_bundle_id = 'default_attendance'
    backend_service_id = 'default_api'
    vendor_config = []
    vendor_vertical = None
    tuition_attendance_mode = 'lecture_wise'
    web_login_enabled = 1
    company_id = None
    
    if vendor_id:
        c.execute("SELECT web_login_enabled, frontend_bundle_id, backend_service_id, registration_config, vertical FROM vendors WHERE id = ?", (vendor_id,))
        v_row = c.fetchone()
        if v_row:
            web_login_enabled = v_row[0]
            frontend_bundle_id = v_row[1] or 'default_attendance'
            backend_service_id = (v_row[2] if len(v_row) > 2 and v_row[2] else None) or 'default_api'
            config_raw = json.loads(v_row[3]) if v_row[3] else []
            if not config_raw:
                try:
                    c.execute("SELECT fields FROM bulk_attendance_config WHERE vendor_id = ?", (vendor_id,))
                    b_row = c.fetchone()
                    if b_row and b_row[0]:
                        b_fields = json.loads(b_row[0])
                        for f in b_fields:
                            fname = f.get('name') or f.get('field')
                            if fname:
                                config_raw.append({
                                    "field": fname,
                                    "name": fname,
                                    "label": f.get('label', fname),
                                    "type": f.get('type', 'text'),
                                    "required": bool(f.get('required', False)),
                                    "options": f.get('options', []),
                                    "enabled": True
                                })
                except Exception:
                    pass
            for item in config_raw:
                if isinstance(item, dict):
                    f_val = item.get('field') or item.get('name')
                    if f_val:
                        item['field'] = f_val
                        item['name'] = f_val
            from services.config_utils import hydrate_registration_config
            vendor_config = hydrate_registration_config(vendor_id, config_raw, conn=conn)
            vendor_vertical = v_row[4]
            try:
                c.execute("SELECT tuition_attendance_mode FROM vendors WHERE id = ?", (vendor_id,))
                m_row = c.fetchone()
                if m_row and m_row[0] in ('daily', 'lecture_wise'):
                    tuition_attendance_mode = m_row[0]
            except Exception:
                pass
            
        c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
        s_row = c.fetchone()
        if s_row and s_row[0]:
            try:
                features = json.loads(s_row[0])
            except (json.JSONDecodeError, ValueError):
                features = []
        c.execute("SELECT id FROM companies WHERE vendor_id = ? LIMIT 1", (vendor_id,))
        company_row = c.fetchone()
        company_id = company_row[0] if company_row else None
                
    conn.close()
    
    return jsonify({
        "username": user_dict.get("login_email") or username,
        "role": user_dict['role'],
        "vendor_id": vendor_id,
        "company_id": company_id,
        "person_id": user_dict.get('person_id'),
        "frontend_bundle_id": frontend_bundle_id,
        "backend_service_id": backend_service_id,
        "vendor_config": vendor_config,
        "features": features,
        "vertical": vendor_vertical,
        "tuition_attendance_mode": tuition_attendance_mode,
        "web_login_enabled": web_login_enabled,
        "student_number": user_dict.get("student_number"),
    })


@auth_bp.route("/auth/login", methods=["POST"])
@rate_limit(key_func=lambda: f"login:{get_client_ip()}:{str((request.json or {}).get('username', '')).strip().lower()}", limit=60, window=60)
@error_logger
def login():
    login_started = time.perf_counter()
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    data = request.json or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", "")).strip()
    device_id = str(data.get("device_id") or "").strip()
    platform = str(data.get("platform", "web") or "web").strip()
    challenge_id = str(data.get("email_challenge_id") or "").strip()
    verification_code = str(data.get("email_code") or "").strip()
    has_email_code = bool(challenge_id and verification_code)
    requested_vendor_id = data.get("vendor_id")
    features = []

    if not username or (not password and not has_email_code):
        return jsonify({"error": "Enter your email and sign-in credential"}), 400
    login_identity = normalize_login_email(username) if is_valid_login_email(username) else username

    conn = get_db_connection()
    # If it's our PostgresConnectionWrapper, it won't have row_factory attribute like sqlite3.Connection
    # But it will return PostgresCursorWrapper which handles DictCursor
    try:
        if not getattr(conn, "_is_pg", False):
            conn.row_factory = sqlite3.Row
    except Exception:
        pass
        
    c = conn.cursor()
    try:
        if is_valid_login_email(login_identity):
            c.execute(
                """SELECT su.*, v.company_name, v.vertical
                     FROM system_users su LEFT JOIN vendors v ON v.id = su.vendor_id
                    WHERE LOWER(COALESCE(NULLIF(su.login_email, ''), su.username)) = LOWER(?)
                       OR (LOWER(su.username) = LOWER(?) AND su.role = 'user' AND su.person_id IS NULL)
                    ORDER BY v.company_name, su.vendor_id""",
                (login_identity, login_identity),
            )
            candidates = c.fetchall() or []
            candidate_dicts = [dict(row) if hasattr(row, "keys") else row for row in candidates]
            if requested_vendor_id not in (None, ""):
                try:
                    selected_vendor_id = int(requested_vendor_id)
                except (TypeError, ValueError):
                    conn.close()
                    return jsonify({"error": "Invalid organization selection"}), 400
                candidate_dicts = [
                    row for row in candidate_dicts
                    if isinstance(row, dict) and int(row.get("vendor_id") or 0) == selected_vendor_id
                ]
            elif len(candidate_dicts) > 1:
                # Never disclose tenant memberships merely because someone knows
                # an email address.  Offer the organization chooser only after
                # the supplied password has authenticated at least two accounts.
                authenticated = [
                    row for row in candidate_dicts
                    if isinstance(row, dict) and password and verify_password(password, row.get("password"))
                ]
                if len(authenticated) > 1:
                    accounts = [{
                        "vendor_id": row.get("vendor_id"),
                        "organization": row.get("company_name") or f"Organization {row.get('vendor_id')}",
                        "vertical": row.get("vertical"),
                        "role": row.get("role"),
                    } for row in authenticated]
                    conn.close()
                    return jsonify({
                        "error": "Select the organization you want to open",
                        "code": "ACCOUNT_SELECTION_REQUIRED",
                        "accounts": accounts,
                    }), 409
                candidate_dicts = authenticated
            user = candidate_dicts[0] if candidate_dicts else None
        else:
            c.execute("SELECT * FROM system_users WHERE LOWER(username) = LOWER(?)", (login_identity,))
            user = c.fetchone()
    except Exception as e:
        # Fallback for uninitialized DB or other errors
        logger.error(f"Initial login query failed: {e}")
        try:
            from app import init_db
            init_db()
        except Exception:
            pass
        try:
            # Re-fetch cursor after potential init_db
            c = conn.cursor()
            c.execute("SELECT * FROM system_users WHERE LOWER(username) = LOWER(?)", (login_identity,))
            user = c.fetchone()
        except Exception:
            user = None
    
    # Handle demo admin fallback
    if not user and is_testing() and username in ("admin", "vendor_admin"):
        try:
            # Check for demo vendor
            c.execute("SELECT id FROM vendors WHERE company_name = ?", ("Demo Company",))
            vrow = c.fetchone()
            if not vrow:
                c.execute("INSERT INTO vendors (company_name, contact_person, phone, email, status) VALUES (?, ?, ?, ?, ?)",
                           ("Demo Company", "Demo Admin", "0000000000", "demo@example.com", "active"))
                conn.commit()
                c.execute("SELECT id FROM vendors WHERE company_name = ?", ("Demo Company",))
                vrow = c.fetchone()
            
            vendor_id = vrow[0] if vrow and not hasattr(vrow, 'keys') else (vrow['id'] if vrow else None)
            
            if vendor_id:
                # Ensure subscription exists
                c.execute("SELECT id FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
                srow = c.fetchone()
                if not srow:
                    start_date = date.today()
                    end_date = start_date + timedelta(days=365)
                    c.execute("""INSERT INTO subscriptions (vendor_id, plan_type, start_date, end_date, grace_period_days, features)
                                  VALUES (?, ?, ?, ?, ?, ?)""",
                               (vendor_id, "basic", start_date.isoformat(), end_date.isoformat(), 30, json.dumps(['reports','mobile_app','payroll','shifts'])))
                    conn.commit()
                
                c.execute("INSERT OR IGNORE INTO system_users (username, password, role, vendor_id) VALUES (?, ?, ?, ?)",
                           (username, hash_password(password or "admin123"), "vendor_admin", vendor_id))
                conn.commit()
                c.execute("SELECT * FROM system_users WHERE username = ?", (username,))
                user = c.fetchone()
        except Exception as e:
            logger.error(f"Failed to auto-create demo admin: {e}")
                
    if not user and is_testing() and username.startswith("admin_"):
        try:
            parts = username.split("_")
            vid = int(parts[1]) if len(parts) > 1 else None
            default_pw = password or "default123"
            c.execute("""INSERT OR IGNORE INTO system_users (username, password, role, vendor_id)
                          VALUES (?, ?, 'vendor_admin', ?)""", (username, hash_password(default_pw), vid))
            conn.commit()
            c.execute("SELECT * FROM system_users WHERE username = ?", (username,))
            user = c.fetchone()
        except Exception:
            pass

    # Kiosk credentials have one purpose: opening the attendance kiosk app.
    # Resolve that purpose before profile auto-provisioning so a matching face
    # email can never turn a kiosk login into a student web session.
    kiosk_vendor_id = None
    try:
        if "kiosk_username" in get_table_columns(conn, "vendors"):
            kiosk_vendor_id = kiosk_vendor_id_for_username(conn, login_identity)
    except Exception as exc:
        logger.warning("Unable to resolve kiosk login purpose: %s", exc)

    if platform.lower() == "web" and kiosk_vendor_id is not None:
        conn.close()
        return jsonify({
            "error": (
                "Kiosk credentials can only be used in the TapInX attendance app. "
                "Use the Admin Login email for the web dashboard."
            ),
            "code": "KIOSK_WEB_LOGIN_FORBIDDEN",
        }), 403

    def normalize_phone(p):
        if not p: return ""
        p = str(p).strip().replace("+91", "").replace(" ", "").replace("-", "")
        if p.startswith("0") and len(p) > 10: p = p[1:]
        return p

    # Handle employee/student login auto-creation by registered email only.
    if not user and kiosk_vendor_id is None and is_valid_login_email(username):
        try:
            is_pg = getattr(conn, "_is_pg", False)
            if is_pg:
                c.execute(
                    """SELECT id, name, phone, vendor_id, custom_data, designation FROM faces
                       WHERE LOWER(COALESCE(
                           custom_data::jsonb->>'email',
                           custom_data::jsonb->>'Email',
                           custom_data::jsonb->>'employee_email',
                           custom_data::jsonb->>'student_email'
                       )) = LOWER(%s)""",
                    (login_identity,),
                )
            else:
                c.execute(
                    """SELECT id, name, phone, vendor_id, custom_data, designation FROM faces
                       WHERE LOWER(COALESCE(
                           json_extract(custom_data, '$.email'),
                           json_extract(custom_data, '$.Email'),
                           json_extract(custom_data, '$.employee_email'),
                           json_extract(custom_data, '$.student_email')
                       )) = LOWER(?)""",
                    (login_identity,),
                )
            
            face = c.fetchone()
            if face:
                face_row = dict(face) if hasattr(face, 'keys') else dict(zip(['id', 'name', 'phone', 'vendor_id', 'custom_data', 'designation'], face))
                student_phone = face_row.get('phone')
                
                # FALLBACK: If phone column is empty, check custom_data for student_phone or phone
                if not student_phone and face_row.get('custom_data'):
                    try:
                        custom = face_row['custom_data']
                        if isinstance(custom, str):
                            custom = json.loads(custom)
                        student_phone = custom.get('student_phone') or custom.get('phone') or custom.get('contact_phone')
                    except (json.JSONDecodeError, ValueError): pass

                if student_phone and (str(password) == str(student_phone) or normalize_phone(password) == normalize_phone(student_phone)):
                    # SECURE HASHING: Store the normalized phone so that any
                    # format (+91, spaces, leading 0) matches on subsequent logins.
                    normalized_pw = normalize_phone(password)
                    sys_cols = get_table_columns(conn, "system_users")
                    is_kiosk_field = ", is_kiosk" if "is_kiosk" in sys_cols else ""
                    is_kiosk_val = ", 0" if "is_kiosk" in sys_cols else ""
                    login_role = "student" if is_student_profile(
                        face_row.get("designation"), face_row.get("custom_data")
                    ) else "user"
                    if login_role == "student":
                        c.execute(
                            f"""INSERT INTO system_users
                                   (username, password, password_plain, role, vendor_id, person_id,
                                    has_set_password, force_password_change{is_kiosk_field})
                               VALUES (?, NULL, NULL, ?, ?, ?, 0, 0{is_kiosk_val})""",
                            (login_identity, login_role, face_row['vendor_id'], face_row['id'])
                        )
                    elif is_pg:
                        c.execute(
                            f"INSERT INTO system_users (username, password, password_plain, role, vendor_id, person_id{is_kiosk_field}) VALUES (%s, %s, NULL, %s, %s, %s{is_kiosk_val})",
                            (login_identity, hash_password(normalized_pw), login_role, face_row['vendor_id'], face_row['id'])
                        )
                    else:
                        c.execute(
                            f"INSERT INTO system_users (username, password, password_plain, role, vendor_id, person_id{is_kiosk_field}) VALUES (?, ?, NULL, ?, ?, ?{is_kiosk_val})",
                            (login_identity, hash_password(normalized_pw), login_role, face_row['vendor_id'], face_row['id'])
                        )
                    conn.commit()
                    c.execute("SELECT * FROM system_users WHERE LOWER(username) = LOWER(?)", (login_identity,))
                    user = c.fetchone()
                    if user:
                        # Ensure user is a dict for the next steps
                        user = dict(user) if not isinstance(user, dict) else user
                        user['force_password_change'] = login_role != "student"
        except Exception as e:
            logger.error(f"Failed student auto-login check: {e}")

    conn.close()

    if not user:
        return jsonify({"error": "Invalid username or password"}), 401

    # Convert to dict for easier access
    if hasattr(user, 'keys'):
        user = dict(user)
    elif not isinstance(user, dict):
        # Fallback if it's a tuple/list from a different cursor type
        return jsonify({"error": "Internal database error"}), 500

    if user.get('role') != 'super_admin' and not is_valid_login_email(username):
        return jsonify({
            "error": "Please sign in using your registered email address"
        }), 400
    username = str(user.get('username') or login_identity)

    if (
        platform.lower() == "web"
        and user.get("role") != "super_admin"
        and user.get("vendor_id") is not None
    ):
        policy_conn = get_db_connection()
        try:
            web_auth_mode = get_vendor_web_auth_mode(policy_conn, user.get("vendor_id"))
        finally:
            policy_conn.close()
        if not allows_password_auth_for_role(web_auth_mode, user.get("role")):
            return jsonify({
                "error": "This institution requires Google SSO for web sign-in.",
                "code": "WEB_PASSWORD_AUTH_DISABLED",
            }), 403

    passwordless_web_login = uses_passwordless_web_login(user.get("role"), platform)
    passwordless_authenticated = False

    if passwordless_web_login:
        if not has_email_code or not device_id:
            return jsonify({
                "error": "Use Continue with Google or request a one-time sign-in code.",
                "code": "PASSWORDLESS_SIGN_IN_REQUIRED",
            }), 403
        verification_conn = get_db_connection()
        try:
            try:
                verify_email_otp(
                    verification_conn,
                    challenge_id,
                    verification_code,
                    username,
                    user.get("vendor_id"),
                    device_id,
                )
            except EmailOtpError as exc:
                return jsonify({
                    "error": str(exc),
                    "code": "EMAIL_OTP_INVALID",
                    "requires_email_otp": True,
                    "challenge_id": challenge_id,
                    "masked_email": _masked_email(username),
                }), 401
        finally:
            verification_conn.close()
        pass_condition = True
        passwordless_authenticated = True
        is_student = user.get("role") == "student"
        has_set_password = False
    elif username == "superadmin" and is_testing():
        pass_condition = True
        is_student = False
        has_set_password = False
    else:
        stored_pw = user.get("password")
        stored_plain = user.get("password_plain")
        
        # Check if student is using their "base" mobile number but has a custom password set
        is_student = user.get('role') in ('user', 'student')
        stored_pw = user.get("password")
        stored_plain = user.get("password_plain")
        
        # PROACTIVE FIX: If stored_plain is missing for student, try to resolve it from faces
        if is_student and not stored_plain:
            try:
                person_id = user.get('person_id')
                if person_id:
                    conn_f = get_db_connection()
                    cf = conn_f.cursor()
                    cf.execute("SELECT phone FROM faces WHERE id = ?", (person_id,))
                    frow = cf.fetchone()
                    if frow:
                        stored_plain = frow[0]
                        logger.debug("Resolved legacy student default credential from face record")
                    conn_f.close()
            except Exception as e:
                logger.error(f"Error restoring student plain password: {e}")

        normalized_input = normalize_phone(password)
        normalized_stored = normalize_phone(stored_plain)
        
        # Identity verification logic:
        # If they enter their custom password (matching the hash), let them in directly.
        # If they enter their mobile number (matching stored_plain) AND have a custom password, trigger modal.
        
        is_entering_mobile = stored_plain and (password == stored_plain or normalized_input == normalized_stored)
        has_set_password = user.get('has_set_password') == 1
        
        logger.info(f"Login trace for {username}: is_student={is_student}, has_set_password={has_set_password}, stored_plain_exists={bool(stored_plain)}")
        
        # 1. Try verifiable password (Hash) FIRST
        if verify_password(password, stored_pw):
            pass_condition = True
        # 2. If it didn't match hash, check if it's the mobile number and they HAVE a custom password set
        elif is_student and is_entering_mobile and has_set_password:
            if not can_use_password_login(user.get("role"), platform):
                conn.close()
                return jsonify({
                    "error": (
                        "Email and password web login is available to administrators only. "
                        "Students and staff should use Continue with Google."
                    ),
                    "code": "WEB_PASSWORD_ADMIN_ONLY",
                }), 403
            # They entered ID + Mobile, but they have a custom password.
            # Check if they also provided the secondary password
            secondary_password = request.json.get('secondary_password')
            if not secondary_password:
                logger.info(f"Triggering student password modal for {username}")
                return jsonify({
                    "status": "success",
                    "needs_student_password": True,
                    "username": username,
                    "role": "user",
                    "vendor_id": user.get('vendor_id')
                })
            
            # Verify secondary password (modal input)
            if verify_password(secondary_password, stored_pw):
                pass_condition = True
            else:
                return jsonify({"error": "Invalid custom password"}), 401
        
        # 3. Fallback for non-modal cases (e.g. first login with mobile number).
        #    The stored hash is of the raw phone number at creation time, so also
        #    try the normalized form of whatever the user typed (+91, spaces,
        #    leading zeros, surrounding whitespace) to avoid spurious failures.
        else:
            pass_condition = (
                verify_password(password, stored_pw)
                or verify_password(normalize_phone(password), stored_pw)
                # Legacy accounts still using the default phone credential may
                # have been hashed from a differently formatted number
                # (+91, spaces, leading 0). Accept it when the user supplied
                # that number and no custom password has been set yet.
                or (is_student and is_entering_mobile and not has_set_password)
            )
        
    if pass_condition:
        if not passwordless_authenticated and not can_use_password_login(user.get("role"), platform):
            conn.close()
            return jsonify({
                "error": (
                    "Email and password web login is available to administrators only. "
                    "Students and staff should use Continue with Google."
                ),
                "code": "WEB_PASSWORD_ADMIN_ONLY",
            }), 403

        is_student_mobile_login = user.get("role") in {"student", "resident"}
        app_type = (data.get('app_type', '') if data else '').strip().lower()
        login_role = str(user.get("role") or "").strip().lower()
        _is_kiosk_request = (
            platform.lower() == "kiosk"
            or (app_type == "tapinx" and login_role not in FACULTY_CAPABLE_ROLES)
        )
        if (
            not is_student_mobile_login
            and user.get("role") in {"user", "student", "resident"}
            and user.get("person_id")
            and (platform.lower() in {"mobile", "kiosk"} or _is_kiosk_request)
        ):
            student_conn = get_db_connection()
            try:
                student_cursor = student_conn.cursor()
                student_cursor.execute(
                    "SELECT designation, custom_data FROM faces WHERE id = ? AND vendor_id = ?",
                    (user.get("person_id"), user.get("vendor_id")),
                )
                profile = student_cursor.fetchone()
                if profile:
                    designation = profile[0] if not hasattr(profile, "keys") else profile["designation"]
                    custom_data = profile[1] if not hasattr(profile, "keys") else profile["custom_data"]
                    is_student_mobile_login = is_student_profile(designation, custom_data)
            finally:
                student_conn.close()
        if (_is_kiosk_request or platform.lower() in {"mobile", "kiosk"}) and is_student_mobile_login:
            return jsonify({"error": "Student and resident accounts are not permitted to log in at the kiosk level."}), 403

        # Student Lifecycle verification: check if account has been deactivated
        if user.get("role") in {"user", "student", "resident"} and user.get("person_id"):
            lifecycle_conn = get_db_connection()
            try:
                l_cur = lifecycle_conn.cursor()
                l_cur.execute(
                    "SELECT student_status, hostel_status, login_enabled, exit_reason FROM faces WHERE id = ? AND vendor_id = ?",
                    (user.get("person_id"), user.get("vendor_id")),
                )
                l_row = l_cur.fetchone()
                if l_row:
                    l_s_status = str(l_row[0] or "active").lower()
                    l_h_status = str(l_row[1] or "not_applicable").lower()
                    l_enabled = l_row[2] if l_row[2] is not None else 1
                    l_reason = l_row[3] or ""
                    if l_s_status in ("left_college", "suspended") or l_enabled == 0:
                        status_str = l_s_status.replace("_", " ").title()
                        err_msg = f"Your student account is deactivated ({status_str}). Login is disabled."
                        if l_reason:
                            err_msg += f" Reason: {l_reason}."
                        err_msg += " Please contact your institution administration."
                        return jsonify({"error": err_msg, "code": "ACCOUNT_DEACTIVATED", "status": l_s_status}), 403
            finally:
                lifecycle_conn.close()

        # Hostel kiosk security: on the kiosk platform or TapinX kiosk app, only accounts that are
        # explicitly designated as kiosk accounts or administrators may proceed. This prevents
        # students or unauthorized accounts from logging into the kiosk
        # via a direct API call even if the front-end hides the option.
        # The actual kiosk-designation check is performed below, after the
        # vendor row has been fetched and kiosk_username is known.
        _needs_kiosk_validation = _is_kiosk_request

        # Retain legacy password-change behavior outside the passwordless web
        # roles. A one-time email code never becomes a stored password.
        is_faculty = user.get('role') == 'faculty'
        is_kiosk_account = (
            str(user.get("role") or "").strip().lower() == "user"
            and (bool(user.get("is_kiosk")) or user.get("person_id") in (None, "", 0, "0"))
        )
        reset_requires_change = user.get('force_password_change') == 1
        if not passwordless_authenticated and (
            reset_requires_change
            or ((is_student or is_faculty) and not is_kiosk_account and not has_set_password)
        ):
            user['force_password_change'] = True
            logger.info(f"Forcing password set for {username} role={user.get('role')} (first login or reset)")
        elif passwordless_authenticated:
            user['force_password_change'] = False

        vendor_vertical = None
        tuition_attendance_mode = 'lecture_wise'
        user_vendor_id = user.get('vendor_id')
        frontend_bundle_id = 'default_attendance'
        backend_service_id = 'default_api'
        vendor_config = []
        features = []
        is_kiosk_login = False
        
        if user_vendor_id:
            is_allowed, reason = check_vendor_status(user_vendor_id)
            if not is_allowed and reason != "Subscription Expired":
                return jsonify({"error": f"Access Denied: {reason}"}), 403
            
            # Use separate variable for is_pg to avoid re-calculating or using outdated ones
            is_pg = getattr(conn, "_is_pg", False)
            
            conn = get_db_connection()
            c = conn.cursor()
            vcols = get_table_columns(conn, "vendors")
            reg_select = "registration_config" if "registration_config" in vcols else "NULL AS registration_config"
            kiosk_select = "kiosk_username" if "kiosk_username" in vcols else "NULL AS kiosk_username"
            c.execute(f"SELECT web_login_enabled, frontend_bundle_id, backend_service_id, {reg_select}, vertical, {kiosk_select} FROM vendors WHERE id = ?", (user_vendor_id,))
            row = c.fetchone()
            web_login_enabled = row[0] if row else 1
            frontend_bundle_id = row[1] if row and len(row) > 1 and row[1] else 'default_attendance'
            backend_service_id = row[2] if row and len(row) > 2 and row[2] else 'default_api'
            config_raw = json.loads(row[3]) if row and len(row) > 3 and row[3] else []
            vendor_vertical = row[4] if row and len(row) > 4 else None
            try:
                c.execute("SELECT tuition_attendance_mode FROM vendors WHERE id = ?", (user_vendor_id,))
                tm_row = c.fetchone()
                if tm_row and tm_row[0] in ('daily', 'lecture_wise'):
                    tuition_attendance_mode = tm_row[0]
            except Exception:
                pass
            kiosk_username = row[5] if row and len(row) > 5 else None
            is_kiosk_login = is_designated_kiosk_account(user, kiosk_username)

            # ---- Kiosk platform: enforce authorised-account-only access ----
            # For all business types, a kiosk login must ONLY be permitted for
            # the designated operational account(s) configured by the Super Admin.
            # Students and other person-linked accounts are blocked here at the
            # API layer so the restriction cannot be bypassed by calling the API
            # directly.
            if locals().get('_needs_kiosk_validation') and not is_kiosk_login:
                # Allow vendor_admin and super_admin through on kiosk platform
                # (they may need to access settings or reconfigure the device).
                _kiosk_role = str(user.get('role') or '').strip().lower()
                if _kiosk_role not in {'vendor_admin', 'super_admin', 'admin', 'owner'}:
                    conn.close()
                    return jsonify({
                        'error': (
                            'This account is not authorised to log in to the kiosk. '
                            'Only designated kiosk operator accounts are permitted.'
                        )
                    }), 403
            if not config_raw:
                try:
                    c.execute("SELECT fields FROM bulk_attendance_config WHERE vendor_id = ?", (user_vendor_id,))
                    b_row = c.fetchone()
                    if b_row and b_row[0]:
                        b_fields = json.loads(b_row[0])
                        for f in b_fields:
                            fname = f.get('name') or f.get('field')
                            if fname:
                                config_raw.append({
                                    "field": fname,
                                    "name": fname,
                                    "label": f.get('label', fname),
                                    "type": f.get('type', 'text'),
                                    "required": bool(f.get('required', False)),
                                    "options": f.get('options', []),
                                    "enabled": True
                                })
                except Exception:
                    pass
            for item in config_raw:
                if isinstance(item, dict):
                    f_val = item.get('field') or item.get('name')
                    if f_val:
                        item['field'] = f_val
                        item['name'] = f_val
            from services.config_utils import hydrate_registration_config
            vendor_config = hydrate_registration_config(user_vendor_id, config_raw, conn=conn)
            
            # Brand segregation: reject cross-brand logins
            # (TapInX app must not access AttendX vendors and vice versa)
            app_brand = (request.headers.get('X-App-Brand') or '').strip().lower()
            if app_brand and vendor_vertical:
                attendx_verticals = {
                    'bulk_attendance_attendx', 'school_college_bulk_attendance',
                    'tuition_bulk_attendance', 'attendx',
                }
                tapinx_verticals  = {'school', 'hostel', 'daily_wages', 'tapinx', 'wages', 'factory', 'enterprise'}
                v_lower = vendor_vertical.lower()
                # A teaching-capable account may use the attendance workflow
                # without losing its primary administrator role. This also
                # permits the TapInX-branded mobile client for attendance-only
                # institution verticals.
                faculty_attendance_mobile = (
                    str(user.get('role') or '').lower() in FACULTY_CAPABLE_ROLES
                    and platform == 'mobile'
                    and (app_brand == 'attendx' or v_lower in attendx_verticals)
                )
                if not faculty_attendance_mobile:
                    if app_brand == 'attendx' and v_lower not in attendx_verticals:
                        conn.close()
                        return jsonify({"error": "This business is not registered on AttendX"}), 403
                    if app_brand == 'tapinx' and v_lower in attendx_verticals:
                        conn.close()
                        return jsonify({"error": "This business is not registered on TapInX"}), 403

            try:
                c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (user['vendor_id'],))
                sub_row = c.fetchone()
                if sub_row:
                    try:
                        raw = sub_row[0] if not hasattr(sub_row, "keys") else dict(sub_row).get("features")
                    except Exception:
                        raw = sub_row[0]
                    if raw:
                        try:
                            features = json.loads(raw) if isinstance(raw, str) else list(raw)
                        except Exception:
                            features = []
            except Exception:
                pass
            
            if platform == 'web':
                try:
                    c.execute("DELETE FROM active_sessions WHERE username = ? AND platform = 'web' AND (device_id IS NULL OR device_id = '')", (username,))
                    # Faculty: single-session across ALL platforms — new login invalidates everything
                    if user.get('role') == 'faculty':
                        c.execute("DELETE FROM active_sessions WHERE username = ?", (username,))
                    conn.commit()
                except Exception:
                    pass
            elif platform == 'mobile':
                # Teaching-capable logins may use either institution-branded
                # mobile client; non-attendance clients remain rejected.
                if str(user.get('role') or '').lower() in FACULTY_CAPABLE_ROLES:
                    app_type = (data.get('app_type', '') if data else '').lower()
                    if app_type not in {'attendx', 'tapinx'}:
                        conn.close()
                        return jsonify({"error": "Faculty attendance requires the institution mobile app."}), 403
                    # Preserve administrator web sessions. Dedicated faculty
                    # accounts retain the existing single-session behavior.
                    if user['role'] == 'faculty':
                        try:
                            c.execute("DELETE FROM active_sessions WHERE username = ?", (username,))
                            conn.commit()
                        except Exception:
                            pass

                # Owner mobile access requires the wages feature
                if user['role'] == 'owner':
                    c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (user['vendor_id'],))
                    sub_row = c.fetchone()
                    sub_features = []
                    try:
                        sub_features = json.loads(sub_row[0]) if sub_row and sub_row[0] else []
                    except Exception:
                        pass
                    if not ({'wages', 'payroll', 'report_payroll'} & set(sub_features)):
                        conn.close()
                        return jsonify({"error": "Owner mobile access requires the Wages feature to be enabled."}), 403

                if user['role'] in ['vendor_admin', 'user', 'owner']:
                    c.execute("SELECT max_mobile_devices FROM subscriptions WHERE vendor_id = ?", (user['vendor_id'],))
                    sub = c.fetchone()
                    # if limit is None or missing, default to 1
                    max_devs = sub[0] if sub and sub[0] is not None else 1

                    if device_id:
                        c.execute("SELECT id FROM vendor_devices WHERE vendor_id = ? AND device_id = ?", (user['vendor_id'], device_id))
                        existing_device = c.fetchone()

                        if existing_device:
                            c.execute("UPDATE vendor_devices SET last_login_at = ? WHERE id = ?", (datetime.now(), existing_device[0]))
                            conn.commit()
                        else:
                            c.execute("SELECT COUNT(*) FROM vendor_devices WHERE vendor_id = ?", (user['vendor_id'],))
                            registered_count = c.fetchone()[0]

                            if registered_count >= max_devs:
                                conn.close()
                                return jsonify({"error": f"Mobile device limit reached ({max_devs}). Contact Admin to register new device."}), 403

                            # Another login request for the same phone can arrive
                            # between the SELECT above and this write. Use one
                            # atomic upsert so that race updates the existing
                            # device instead of aborting the PostgreSQL transaction.
                            c.execute(
                                """INSERT INTO vendor_devices
                                       (vendor_id, device_id, device_name, last_login_at)
                                   VALUES (?, ?, ?, ?)
                                   ON CONFLICT (vendor_id, device_id) DO UPDATE SET
                                       last_login_at = EXCLUDED.last_login_at""",
                                (user['vendor_id'], device_id, f"Device {device_id[:8]}", datetime.now()),
                            )
                            conn.commit()
                    else:
                        conn.close()
                        return jsonify({"error": "Device ID required for mobile login"}), 400
                else:
                    # Allow parent and other roles on mobile without consuming vendor device slots
                    pass

            conn.close()

            if not is_allowed:
                if reason == "Subscription Expired" and web_login_enabled:
                     token = generate_token(user['username'], user['role'], user.get('vendor_id'), platform=platform)
                     return jsonify({
                        "status": "success",
                        "role": user["role"],
                        "username": user.get("login_email") or user["username"],
                        "token": token,
                        "redirect_url": "/recharge",
                        "warning": "Subscription Expired",
                        "frontend_bundle_id": frontend_bundle_id,
                        "backend_service_id": backend_service_id,
                        "vendor_config": vendor_config,
                        "features": features
                    })

                error_msg = f"Access Denied: {reason}"
                if reason == "Subscription Expired":
                    error_msg = "Access Denied: Recharge the plan"
                return jsonify({"error": error_msg}), 403
            
            if not web_login_enabled and platform == 'web':
                 return jsonify({"error": "Access Denied: Web Login Disabled for this vendor"}), 403
        else:
            frontend_bundle_id = 'enterprise_custom_ui'
            backend_service_id = 'default_api'
            vendor_config = {}
            features = ALL_FEATURES

        token = generate_token(user['username'], user['role'], user.get('vendor_id'), platform=platform)

        company_id = None
        if user_vendor_id:
            conn = get_db_connection()
            c = conn.cursor()
            c.execute("SELECT id FROM companies WHERE vendor_id = ? LIMIT 1", (user_vendor_id,))
            row = c.fetchone()
            if row:
                company_id = row[0]
            
            device_slot_required = False
            available_slots = []
            assigned_device_name = None
            try:
                if platform == 'mobile':
                    c.execute("""
                        CREATE TABLE IF NOT EXISTS vendor_device_slots (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            vendor_id INTEGER,
                            slot_name TEXT,
                            assigned_device_id TEXT,
                            assigned_at DATETIME,
                            UNIQUE(vendor_id, slot_name)
                        )
                    """)
                    if device_id:
                        c.execute("SELECT slot_name FROM vendor_device_slots WHERE vendor_id = ? AND assigned_device_id = ? LIMIT 1", (user_vendor_id, device_id))
                        assigned_row = c.fetchone()
                        if assigned_row:
                            assigned_device_name = assigned_row[0] if not hasattr(assigned_row, 'keys') else assigned_row['slot_name']
                        else:
                            c.execute("SELECT slot_name FROM vendor_device_slots WHERE vendor_id = ? AND (assigned_device_id IS NULL OR assigned_device_id = '') ORDER BY id ASC", (user_vendor_id,))
                            available_rows = c.fetchall() or []
                            available_slots = [r[0] if not hasattr(r, 'keys') else (r['slot_name']) for r in available_rows]
                            if len(available_slots) > 0:
                                device_slot_required = True
            except Exception as _e:
                device_slot_required = False
                available_slots = []
            
            if platform == 'web' and user['role'] == 'vendor_admin':
                # When bulk_image_attendance/classes is enabled, faculty logins are unlimited — lift the cap for all web sessions
                has_bulk_attendance = 'bulk_image_attendance' in features or 'classes' in features
                max_web = 1
                if not has_bulk_attendance:
                    try:
                        c.execute("SELECT max_web_sessions FROM subscriptions WHERE vendor_id = ?", (user_vendor_id,))
                        mw = c.fetchone()
                        max_web = mw[0] if mw else 1
                    except Exception:
                        max_web = 1
                    try:
                        max_web = int(max_web)
                    except Exception:
                        max_web = 1
                    if max_web < 1:
                        max_web = 1
                    try:
                        c.execute("DELETE FROM active_sessions WHERE username = ? AND platform = 'web' AND (device_id IS NULL OR device_id = '')", (username,))
                        active_cutoff = datetime.now() - timedelta(hours=1)
                        c.execute("SELECT COUNT(DISTINCT device_id) FROM active_sessions WHERE username = ? AND platform = 'web' AND device_id IS NOT NULL AND device_id != '' AND last_active >= ?", (username, active_cutoff))
                        existing_count = c.fetchone()[0] or 0
                        if existing_count >= max_web:
                            if device_id:
                                c.execute("SELECT COUNT(*) FROM active_sessions WHERE username = ? AND platform = 'web' AND device_id = ? AND last_active >= ?", (username, device_id, active_cutoff))
                                same = c.fetchone()[0]
                                if same == 0:
                                    conn.close()
                                    return jsonify({"error": f"Web session limit reached ({max_web})."}), 403
                            else:
                                conn.close()
                                return jsonify({"error": f"Web session limit reached ({max_web})."}), 403
                    except Exception:
                        pass

            # Device-Centric Restriction: 
            # Ensure this specific device only has ONE active session at a time in the database,
            # regardless of which user is logging in now vs who was there before.
            try:
                c.execute("DELETE FROM active_sessions WHERE platform = ? AND device_id = ?", (platform, device_id))
            except Exception:
                pass

            try:
                c.execute("CREATE TABLE IF NOT EXISTS active_sessions (token TEXT PRIMARY KEY, username TEXT, vendor_id INTEGER, device_id TEXT, platform TEXT, last_active DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
            except Exception:
                pass
            
            # Create NEW session for this login
            c.execute("INSERT INTO active_sessions (token, username, vendor_id, device_id, platform, last_active) VALUES (?, ?, ?, ?, ?, ?)",
                      (token, username, user_vendor_id, device_id, platform, datetime.now()))
            conn.commit()
            conn.close()

        # For faculty on mobile, include their display name (Name or Email instead of ID)
        faculty_display_name = None
        if user.get("role") == "faculty":
            p_id = user.get("person_id")
            if p_id:
                try:
                    conn_f = get_db_connection()
                    cf = conn_f.cursor()
                    cf.execute("SELECT name, custom_data FROM faces WHERE id = ?", (p_id,))
                    f_prof = cf.fetchone()
                    if f_prof:
                        f_name = f_prof[0] if not hasattr(f_prof, 'keys') else f_prof['name']
                        f_cd = f_prof[1] if not hasattr(f_prof, 'keys') else f_prof['custom_data']
                        f_email = None
                        if f_cd:
                            try:
                                cd = json.loads(f_cd) if isinstance(f_cd, str) else f_cd
                                f_email = cd.get('email') or cd.get('Email') or cd.get('username')
                            except: pass
                        # Priority: Email > Name > Username
                        faculty_display_name = f_email or f_name or user.get("username")
                    conn_f.close()
                except Exception as e:
                    logger.error(f"Error fetching faculty profile: {e}")
            
            if not faculty_display_name:
                faculty_display_name = user.get("username")

        resp = make_response(jsonify({
            "status": "success",
            "role": user["role"],
            "username": user.get("login_email") or user["username"],
            "token": token,  # kept for mobile / backward compat
            "vendor_id": user_vendor_id,
            "person_id": user.get("person_id"),
            "company_id": company_id,
            "frontend_bundle_id": frontend_bundle_id,
            "backend_service_id": backend_service_id,
            "vendor_config": vendor_config,
            "features": features,
            "has_bulk_attendance": (
                "bulk_image_attendance" in features or "classes" in features
            ),
            "vertical": vendor_vertical,
            "tuition_attendance_mode": tuition_attendance_mode,
            "device_slot_required": bool(locals().get('device_slot_required', False)),
            "available_slots": locals().get('available_slots', []),
            "device_name": locals().get('assigned_device_name'),
            "force_password_change": user.get('force_password_change', False),
            "faculty_display_name": faculty_display_name,
            "kiosk_pin": str(user.get("kiosk_pin") or "8888"),
            "is_kiosk": is_kiosk_login,
        }))

        # For web logins: set an httpOnly cookie so the token is not accessible
        # to JavaScript (XSS protection). Mobile clients use the Bearer token above.
        if platform == 'web':
            is_secure = os.environ.get('PROTOCOL', 'http').lower() == 'https'
            resp.set_cookie(
                'token', token,
                httponly=True,
                secure=is_secure,
                samesite='Lax',
                max_age=WEB_TOKEN_TTL,
                path='/'
            )

        elapsed_ms = (time.perf_counter() - login_started) * 1000.0
        resp.headers["Server-Timing"] = f"login;dur={elapsed_ms:.1f}"
        logger.info("Login completed username=%s platform=%s duration_ms=%.1f", username, platform, elapsed_ms)

        return resp
    else:
        return jsonify({"error": "Invalid credentials"}), 401

@auth_bp.route("/auth/register", methods=["POST"])
def register_user():
    """Create a system-access account inside the authenticated vendor."""
    from app import get_db_connection
    caller_vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in ['super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin']:
        return jsonify({"error": "Account provisioning permission required"}), 403

    data = request.json or {}
    username = normalize_login_email(data.get("username"))
    password = str(data.get("password") or "")
    role = str(data.get("role") or "user").strip().lower()
    if role not in {"user", "faculty", "owner", "vendor_admin", "admin"}:
        return jsonify({"error": "Invalid account role"}), 400
    if g.user_role == "year_admin" and role != "faculty":
        return jsonify({"error": "Year Admins can only register faculty accounts"}), 403
    if not is_valid_login_email(username):
        return jsonify({"error": "A valid email address is required for login"}), 400
    if role != "faculty" and len(password) < 8:
        return jsonify({"error": "Password must contain at least 8 characters"}), 400
    if role != "faculty" and len(password) > 128:
        return jsonify({"error": "Password must be 128 characters or fewer"}), 400

    target_vendor_id = caller_vendor_id
    if not target_vendor_id and g.user_role == "super_admin":
        try:
            target_vendor_id = int(data.get("vendor_id"))
        except (TypeError, ValueError):
            return jsonify({"error": "Select a company first"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        acquire_vendor_mutation_locks(conn, [target_vendor_id])
        if role == "faculty" and g.user_role != "year_admin":
            c.execute("SELECT vertical FROM vendors WHERE id = ?", (target_vendor_id,))
            vendor_row = c.fetchone()
            vertical = str((vendor_row[0] if vendor_row else "") or "").strip().lower()
            if vertical != "tuition_bulk_attendance" or g.user_role not in {
                "super_admin", "vendor_admin", "admin", "owner",
            }:
                return jsonify({"error": "Faculty accounts must be created by an assigned Year Admin"}), 403
        if g.user_role == "year_admin":
            from services.academic_access_service import year_admin_has_active_scope
            if not year_admin_has_active_scope(conn, target_vendor_id, g.username):
                return jsonify({"error": "An active academic year scope is required to create faculty"}), 403
        if tenant_email_exists(conn, target_vendor_id, username):
            return jsonify({"error": "Email address is already registered for this institution"}), 409
        account_key = tenant_username(conn, target_vendor_id, username)
        if role in STAFF_ROLES:
            assert_capacity(conn, target_vendor_id, "staff_users")
        if role == "faculty":
            c.execute(
                """INSERT INTO system_users
                       (username, login_email, password, password_plain, role, vendor_id,
                        has_set_password, force_password_change)
                   VALUES (?, ?, NULL, NULL, ?, ?, 0, 0)""",
                (account_key, username, role, target_vendor_id),
            )
        else:
            c.execute(
                "INSERT INTO system_users (username, login_email, password, password_plain, role, vendor_id) VALUES (?, ?, ?, NULL, ?, ?)",
                (account_key, username, hash_password(password), role, target_vendor_id),
            )
        conn.commit()
        log_audit(
            "faculty_login_created" if role == "faculty" else "system_user_created",
            {"username": username, "role": role, "created_by_role": g.user_role},
            target_vendor_id=target_vendor_id,
        )
        return jsonify({"status": "success", "message": "User created"}), 201
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"error": "Email address is already registered"}), 409
    except SubscriptionCapacityError as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": exc.code, "resource": exc.resource}), exc.status
    except Exception as e:
        conn.rollback()
        logger.exception("System access registration failed for vendor %s", target_vendor_id)
        return jsonify({"error": "Unable to create this account"}), 500
    finally:
        conn.close()

@auth_bp.route("/parents/register", methods=["POST"])
def register_parent():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    caller_vendor_id, error = authenticate_vendor_access()
    if error: return error
    auth_header = request.headers.get('Authorization')
    token = auth_header.split(" ")[1]
    
    user_data = verify_token(token)
    if user_data['role'] not in ['super_admin', 'vendor_admin']:
        return jsonify({"error": "Access Denied: Admin privileges required"}), 403
    data = request.json
    username = data.get("username")
    password = data.get("password")
    contact_email = data.get("contact_email")
    contact_phone = data.get("contact_phone")
    target_vendor_id = caller_vendor_id or data.get("vendor_id")
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute(
            "INSERT INTO parent_users (vendor_id, username, password, contact_email, contact_phone) VALUES (?, ?, ?, ?, ?)",
            (target_vendor_id, username, hash_password(password), contact_email, contact_phone),
        )
        conn.commit()
        return jsonify({"status": "success"})
    except sqlite3.IntegrityError:
        return jsonify({"error": "Parent username already exists"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@auth_bp.route("/parents/login", methods=["POST"])
@rate_limit(
    key_func=lambda: _parent_login_rate_key("ip"),
    limit=60,
    window=15,
)
@rate_limit(
    key_func=_parent_login_rate_key,
    limit=8,
    window=15,
)
def parent_login():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    if request.content_length is not None and request.content_length > PARENT_LOGIN_MAX_BYTES:
        return jsonify({"error": "Login request is too large"}), 413
    if request.content_length is None:
        raw_request = request.stream.read(PARENT_LOGIN_MAX_BYTES + 1)
    else:
        # The identity-scoped limiter safely parsed and cached this small body.
        raw_request = request.get_data(cache=True)
    if len(raw_request) > PARENT_LOGIN_MAX_BYTES:
        return jsonify({"error": "Login request is too large"}), 413
    try:
        data = json.loads(raw_request.decode("utf-8")) if raw_request else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return jsonify({"error": "Invalid parent login request"}), 400
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid parent login request"}), 400
    login_identifier = str(data.get("student_email") or data.get("student_id") or "").strip()
    student_id = login_identifier
    mobile_number = str(data.get("mobile_number") or "").strip()
    country_code = str(data.get("country_code") or "").strip()
    device_id = str(data.get("device_id") or "").strip()
    vendor_id = data.get("vendor_id")
    fcm_token = data.get("fcm_token")
    platform = str(data.get("platform") or "parent").strip().lower()
    
    if not login_identifier or not mobile_number or not device_id:
        identity_label = "Student email" if platform == "web" else "Student ID or email"
        return jsonify({"error": f"{identity_label} and parent mobile number are required"}), 400
    if len(login_identifier) > 255 or len(device_id) > 255 or platform not in {"parent", "web"}:
        return jsonify({"error": "Invalid parent login request"}), 400
    if platform == "web" and not is_valid_login_email(login_identifier):
        return jsonify({"error": "Enter a valid student email address"}), 400
    if vendor_id not in (None, ""):
        try:
            vendor_id = int(vendor_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid parent login request"}), 400
        if vendor_id <= 0:
            return jsonify({"error": "Invalid parent login request"}), 400
    if platform == "web":
        origin = str(request.headers.get("Origin") or "").rstrip("/")
        same_origin = str(request.host_url or "").rstrip("/")
        if not origin or (origin != same_origin and origin not in set(get_allowed_web_origins())):
            return jsonify({"error": "Untrusted parent portal request"}), 403
    conn = get_db_connection()
    try:
        conn.row_factory = sqlite3.Row
    except Exception:
        pass
    c = conn.cursor()
    try:
        # Block parent login for business types that do not support it (e.g. daily wages).
        try:
            _is_pg_chk = getattr(conn, "_is_pg", False)
            if _is_pg_chk:
                c.execute("SELECT vertical FROM vendors WHERE id = %s", (vendor_id,))
            else:
                c.execute("SELECT vertical FROM vendors WHERE id = ?", (vendor_id,))
            _vchk = c.fetchone()
            if _vchk:
                _vvert = _vchk[0] if isinstance(_vchk, (list, tuple)) else _vchk.get('vertical')
                _NO_PARENT_LOGIN_VERTICALS = {'daily_wages', 'factory', 'enterprise'}
                if str(_vvert or '').lower() in _NO_PARENT_LOGIN_VERTICALS:
                    conn.close()
                    return jsonify({"error": "Parent login is not available for this business type"}), 403
        except Exception:
            pass

        def _digits(s):
            return _phone_digits(s)
        if not is_valid_phone_digits(mobile_number):
            conn.close()
            return jsonify({"error": "Enter a valid registered mobile number"}), 400
        mobile_tail = phone_search_tail(mobile_number, country_code=country_code)
        normalized_mobile = normalize_phone_storage(mobile_number, country_code=country_code) or mobile_number
        def _row_get(r, idx, key):
            if r is None:
                return None
            try:
                return r[key]
            except Exception:
                try:
                    return r[idx]
                except Exception:
                    return None
        row = None
        actual_vendor_id = None
        resolved_person_id = None
        from utils import extract_parent_info_from_custom_data, extract_student_number_from_custom_data

        def _student_email_matches(email, vendor_to_check=None):
            """Resolve an exact student/resident email + registered-parent-phone pair."""
            normalized_email = normalize_login_email(email)
            is_pg = getattr(conn, "_is_pg", False)
            if is_pg:
                query = """SELECT f.id, f.vendor_id, f.custom_data, f.designation, v.vertical
                             FROM faces f
                             LEFT JOIN vendors v ON v.id = f.vendor_id
                            WHERE (f.student_status IS NULL OR f.student_status <> 'deleted')
                              AND (
                                  LOWER(TRIM(COALESCE(f.custom_data::jsonb->>'email', ''))) = ? OR
                                  LOWER(TRIM(COALESCE(f.custom_data::jsonb->>'Email', ''))) = ? OR
                                  LOWER(TRIM(COALESCE(f.custom_data::jsonb->>'student_email', ''))) = ? OR
                                  LOWER(TRIM(COALESCE(f.custom_data::jsonb->>'resident_email', ''))) = ?
                              )"""
            else:
                query = """SELECT f.id, f.vendor_id, f.custom_data, f.designation, v.vertical
                             FROM faces f
                             LEFT JOIN vendors v ON v.id = f.vendor_id
                            WHERE (f.student_status IS NULL OR f.student_status <> 'deleted')
                              AND json_valid(f.custom_data) = 1
                              AND (
                                  LOWER(TRIM(COALESCE(json_extract(f.custom_data, '$.email'), ''))) = ? OR
                                  LOWER(TRIM(COALESCE(json_extract(f.custom_data, '$.Email'), ''))) = ? OR
                                  LOWER(TRIM(COALESCE(json_extract(f.custom_data, '$.student_email'), ''))) = ? OR
                                  LOWER(TRIM(COALESCE(json_extract(f.custom_data, '$.resident_email'), ''))) = ?
                              )"""
            params = [normalized_email, normalized_email, normalized_email, normalized_email]
            if vendor_to_check not in (None, ""):
                query += " AND f.vendor_id = ?"
                params.append(vendor_to_check)
            query += " LIMIT 100"
            c.execute(query, tuple(params))

            non_student_designations = {
                "faculty", "teacher", "staff", "warden", "rector", "admin", "employee",
            }
            matches = []
            for candidate in c.fetchall() or []:
                profile_raw = _row_get(candidate, 2, "custom_data")
                try:
                    profile = json.loads(profile_raw) if isinstance(profile_raw, str) else (profile_raw or {})
                except (TypeError, ValueError):
                    continue
                if not isinstance(profile, dict):
                    continue
                designation_raw = _row_get(candidate, 3, "designation")
                vertical_raw = _row_get(candidate, 4, "vertical")
                designation_norm = str(designation_raw or "").strip().lower()
                is_eligible = is_student_profile(designation_raw, profile) or (
                    designation_norm not in non_student_designations
                    and is_student_vertical(vertical_raw)
                    and person_type_for(profile, None, vertical_raw) == "student"
                )
                if not is_eligible:
                    continue
                profile_emails = {
                    normalize_login_email(profile.get(key))
                    for key in ("email", "Email", "student_email", "resident_email")
                    if profile.get(key)
                }
                if normalized_email not in profile_emails:
                    continue
                parent_phone = extract_parent_info_from_custom_data(profile).get("phone")
                if not parent_phone or not phones_match(mobile_number, parent_phone, country_code=country_code):
                    continue
                student_number = extract_student_number_from_custom_data(profile)
                if not student_number:
                    continue
                matches.append((
                    int(_row_get(candidate, 0, "id")),
                    int(_row_get(candidate, 1, "vendor_id")),
                    student_number,
                ))
            return list({match for match in matches})

        # The web portal uses an exact student email + registered parent phone.
        # A vendor link narrows the lookup; the shared portal accepts the pair
        # only when it resolves to one active student across all tenants.
        if is_valid_login_email(login_identifier):
            email_matches = _student_email_matches(login_identifier, vendor_id)
            if len(email_matches) != 1:
                conn.close()
                return jsonify({"error": "No identity found"}), 404
            resolved_person_id, vendor_id, student_id = email_matches[0]
        elif not vendor_id:
            is_pg = getattr(conn, "_is_pg", False)
            phone_sql = sql_strip_phone_expr("phone", is_pg)
            custom_sql = sql_strip_phone_expr("custom_data::text" if is_pg else "custom_data", is_pg)
            if is_pg:
                c.execute(
                    f"""SELECT id, vendor_id, phone, custom_data FROM faces
                       WHERE (student_status IS NULL OR student_status <> 'deleted')
                         AND custom_data::text LIKE %s
                         AND ({phone_sql} LIKE %s OR {custom_sql} LIKE %s)
                       LIMIT 100""",
                    (f"%{student_id}%", f"%{mobile_tail}%", f"%{mobile_tail}%"),
                )
            else:
                c.execute(
                    f"""SELECT id, vendor_id, phone, custom_data FROM faces
                       WHERE (student_status IS NULL OR student_status <> 'deleted')
                         AND custom_data LIKE ?
                         AND ({phone_sql} LIKE ? OR {custom_sql} LIKE ?)
                       LIMIT 100""",
                    (f"%{student_id}%", f"%{mobile_tail}%", f"%{mobile_tail}%"),
                )
            matches = []
            for candidate in c.fetchall() or []:
                profile_raw = _row_get(candidate, 3, "custom_data")
                candidate_number = extract_student_number_from_custom_data(profile_raw)
                if candidate_number.lower() != student_id.lower():
                    continue
                parent_info = extract_parent_info_from_custom_data(profile_raw)
                try:
                    profile = json.loads(profile_raw) if isinstance(profile_raw, str) else (profile_raw or {})
                except (TypeError, ValueError):
                    profile = {}
                registered_parent_phone = parent_info.get("phone")
                phone_values = [registered_parent_phone] if registered_parent_phone else [_row_get(candidate, 2, "phone")]
                if not registered_parent_phone and isinstance(profile, dict):
                    phone_values.extend(profile.get(key) for key in (
                        "student_phone", "mobile_number", "phone",
                    ))
                if any(phones_match(mobile_number, value, country_code=country_code) for value in phone_values if value):
                    matches.append((_row_get(candidate, 0, "id"), _row_get(candidate, 1, "vendor_id")))
            unique_matches = {(int(person_id), int(candidate_vendor)) for person_id, candidate_vendor in matches}
            if len(unique_matches) != 1:
                conn.close()
                return jsonify({"error": "No identity found"}), 404
            resolved_person_id, vendor_id = next(iter(unique_matches))

        # Apply the business-type restriction after a shared-portal identity
        # resolves its tenant. The pre-check above only covers vendor links.
        c.execute("SELECT vertical FROM vendors WHERE id = ?", (vendor_id,))
        resolved_vendor = c.fetchone()
        resolved_vertical = _row_get(resolved_vendor, 0, "vertical") if resolved_vendor else None
        if str(resolved_vertical or "").lower() in {'daily_wages', 'factory', 'enterprise'}:
            conn.close()
            return jsonify({"error": "Parent login is not available for this business type"}), 403

        def _find_student_person_id(vendor_to_check):
            # Search both faces.phone and custom_data (school/hostel may store phone
            # as 'student_phone' inside custom_data rather than the core phone column).
            is_pg = getattr(conn, "_is_pg", False)
            phone_sql = sql_strip_phone_expr("phone", is_pg)
            custom_sql = sql_strip_phone_expr("custom_data::text" if is_pg else "custom_data", is_pg)
            try:
                if is_pg:
                    c.execute(
                        f"SELECT id, phone, custom_data FROM faces WHERE vendor_id = %s AND ({phone_sql} LIKE %s OR {custom_sql} LIKE %s)",
                        (vendor_to_check, f"%{mobile_tail}%", f"%{mobile_tail}%")
                    )
                else:
                    c.execute(
                        f"SELECT id, phone, custom_data FROM faces WHERE vendor_id = ? AND ({phone_sql} LIKE ? OR {custom_sql} LIKE ?)",
                        (vendor_to_check, f"%{mobile_tail}%", f"%{mobile_tail}%")
                    )
                candidates2 = c.fetchall() or []
                for st in candidates2:
                    try:
                        pid2 = _row_get(st, 0, "id")
                        c_data2 = _row_get(st, 2, "custom_data")
                        sn2 = extract_student_number_from_custom_data(c_data2, search_term=student_id)
                        if sn2.lower() == str(student_id).strip().lower():
                            return int(pid2) if pid2 is not None else None
                    except Exception:
                        continue
            except Exception:
                pass
            return None
        # Case-insensitive search for student_number in parent_users
        c.execute(
            """SELECT id, vendor_id, device_id, contact_phone, session_version, face_template,
                      face_server_template, face_image
               FROM parent_users
               WHERE LOWER(student_number) = LOWER(?) AND vendor_id = ?""",
            (str(student_id).strip(), vendor_id),
        )
        candidates = c.fetchall() or []
        for r in candidates:
            cp = _row_get(r, 3, "contact_phone")
            if cp and phones_match(mobile_number, cp, country_code=country_code):
                row = r
                actual_vendor_id = _row_get(r, 1, "vendor_id")
                break
        if row and actual_vendor_id:
            try:
                is_pg = getattr(conn, "_is_pg", False)
                phone_sql = sql_strip_phone_expr("phone", is_pg)
                custom_sql = sql_strip_phone_expr("custom_data::text" if is_pg else "custom_data", is_pg)
                if is_pg:
                    c.execute(f"""
                        SELECT id, custom_data, phone FROM faces 
                        WHERE vendor_id = %s AND (student_status IS NULL OR student_status <> 'deleted')
                          AND (
                              custom_data::jsonb->>'student_id' ILIKE %s OR 
                              custom_data::jsonb->>'id_number' ILIKE %s OR
                              {phone_sql} LIKE %s OR 
                              {custom_sql} LIKE %s
                          )
                    """, (actual_vendor_id, str(student_id).strip(), str(student_id).strip(), f"%{mobile_tail}%", f"%{mobile_tail}%"))
                else:
                    c.execute(f"""
                        SELECT id, custom_data, phone FROM faces 
                        WHERE vendor_id = ? AND (student_status IS NULL OR student_status <> 'deleted')
                          AND (
                              json_extract(custom_data, '$.student_id') LIKE ? OR
                              json_extract(custom_data, '$.id_number') LIKE ? OR
                              {phone_sql} LIKE ? OR 
                              {custom_sql} LIKE ?
                          )
                    """, (actual_vendor_id, str(student_id).strip(), str(student_id).strip(), f"%{mobile_tail}%", f"%{mobile_tail}%"))
                rows = c.fetchall() or []
                exists = False
                for st in rows:
                    try:
                        c_data = _row_get(st, 1, "custom_data")
                        if not c_data:
                            continue
                        sn = extract_student_number_from_custom_data(c_data, search_term=student_id)
                        if sn and sn.lower() == str(student_id).strip().lower():
                            exists = True
                            resolved_person_id = _row_get(st, 0, "id")
                            break
                    except Exception:
                        continue
                if not exists:
                    stale_parent_id = _row_get(row, 0, "id")
                    c.execute("DELETE FROM parent_tokens WHERE vendor_id = ? AND LOWER(student_number) = LOWER(?)", (actual_vendor_id, str(student_id).strip()))
                    c.execute("DELETE FROM student_parents WHERE vendor_id = ? AND parent_id = ?", (actual_vendor_id, stale_parent_id))
                    c.execute("DELETE FROM parent_users WHERE id = ?", (stale_parent_id,))
                    conn.commit()
                    row = None
                    actual_vendor_id = None
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
        if row and vendor_id and actual_vendor_id and str(actual_vendor_id) != str(vendor_id):
            try:
                is_pg = getattr(conn, "_is_pg", False)
                phone_sql = sql_strip_phone_expr("phone", is_pg)
                custom_sql = sql_strip_phone_expr("custom_data::text" if is_pg else "custom_data", is_pg)
                if is_pg:
                    c.execute(f"""
                        SELECT id, custom_data FROM faces 
                        WHERE vendor_id = %s AND (student_status IS NULL OR student_status <> 'deleted')
                          AND (
                              custom_data::jsonb->>'student_id' ILIKE %s OR 
                              custom_data::jsonb->>'id_number' ILIKE %s OR
                              {phone_sql} LIKE %s OR 
                              {custom_sql} LIKE %s
                          )
                    """, (vendor_id, str(student_id).strip(), str(student_id).strip(), f"%{mobile_tail}%", f"%{mobile_tail}%"))
                else:
                    c.execute(f"""
                        SELECT id, custom_data FROM faces 
                        WHERE vendor_id = ? AND (student_status IS NULL OR student_status <> 'deleted')
                          AND (
                              json_extract(custom_data, '$.student_id') LIKE ? OR
                              json_extract(custom_data, '$.id_number') LIKE ? OR
                              {phone_sql} LIKE ? OR 
                              {custom_sql} LIKE ?
                          )
                    """, (vendor_id, str(student_id).strip(), str(student_id).strip(), f"%{mobile_tail}%", f"%{mobile_tail}%"))
                vv = c.fetchall() or []
                ok = False
                for st in vv:
                    try:
                        cd = _row_get(st, 1, "custom_data")
                        sn = extract_student_number_from_custom_data(cd, search_term=student_id)
                        if sn and sn.lower() == str(student_id).strip().lower():
                            ok = True
                            resolved_person_id = _row_get(st, 0, "id")
                            break
                    except Exception:
                        continue
                if ok:
                    pid_tmp = _row_get(row, 0, "id")
                    try:
                        new_username = f"parent_{vendor_id}_{student_id}"
                        c.execute("UPDATE parent_users SET vendor_id = %s, username = %s WHERE id = %s" if getattr(conn, "_is_pg", False) else "UPDATE parent_users SET vendor_id = ?, username = ? WHERE id = ?", (vendor_id, new_username, pid_tmp))
                        conn.commit()
                        actual_vendor_id = vendor_id
                    except Exception:
                        actual_vendor_id = vendor_id
                        pass
                else:
                    row = None
                    actual_vendor_id = None
            except Exception:
                row = None
                actual_vendor_id = None
        if not row:
            if resolved_person_id and vendor_id:
                potential_students = [(resolved_person_id, vendor_id)]
            else:
                is_pg = getattr(conn, "_is_pg", False)
                phone_sql = sql_strip_phone_expr("phone", is_pg)
                custom_sql = sql_strip_phone_expr("custom_data::text" if is_pg else "custom_data", is_pg)
                # Search faces with the provided vendor_id strictly
                # Search both phone column and custom_data JSON (ignoring spaces/hyphens)
                if is_pg:
                    c.execute(f"""
                        SELECT id, vendor_id, phone, custom_data FROM faces 
                        WHERE vendor_id = %s AND (
                            {phone_sql} LIKE %s OR 
                            {custom_sql} LIKE %s
                        )
                    """, (vendor_id, f"%{mobile_tail}%", f"%{mobile_tail}%"))
                else:
                    c.execute(f"""
                        SELECT id, vendor_id, phone, custom_data FROM faces 
                        WHERE vendor_id = ? AND (
                            {phone_sql} LIKE ? OR 
                            {custom_sql} LIKE ?
                        )
                    """, (vendor_id, f"%{mobile_tail}%", f"%{mobile_tail}%"))
                potential_students = c.fetchall() or []

                def _check_student_match(st_row):
                    try:
                        c_data_raw = _row_get(st_row, 3, 'custom_data')
                        if not c_data_raw: return False
                        sn = extract_student_number_from_custom_data(c_data_raw, search_term=student_id)
                        if sn.lower() != str(student_id).strip().lower():
                            return False
                        parent_phone = extract_parent_info_from_custom_data(c_data_raw).get("phone")
                        if parent_phone:
                            return phones_match(mobile_number, parent_phone, country_code=country_code)
                        try:
                            profile = json.loads(c_data_raw) if isinstance(c_data_raw, str) else (c_data_raw or {})
                        except (TypeError, ValueError):
                            profile = {}
                        phone_values = [_row_get(st_row, 2, "phone")]
                        if isinstance(profile, dict):
                            phone_values.extend(profile.get(key) for key in ("student_phone", "mobile_number", "phone"))
                        return any(phones_match(mobile_number, value, country_code=country_code) for value in phone_values if value)
                    except Exception as e:
                        import logging
                        logging.getLogger(__name__).error(f"Error checking student match: {e}")
                        return False

                potential_students = [s for s in potential_students if _check_student_match(s)]
            
            if potential_students:
                try:
                    s = potential_students[0]
                    actual_vendor_id = _row_get(s, 1, "vendor_id")
                    resolved_person_id = int(_row_get(s, 0, "id"))
                    username = f"parent_{actual_vendor_id}_{student_id}"
                    
                    # Ensure parent_users record exists for this vendor/student combo
                    c.execute("INSERT OR IGNORE INTO parent_users (vendor_id, username, student_number, contact_phone, created_at) VALUES (?, ?, ?, ?, ?)", 
                              (actual_vendor_id, username, student_id, normalized_mobile, datetime.now()))
                    conn.commit()
                    
                    # Fetch the newly created or existing record
                    c.execute("""SELECT id, vendor_id, device_id, contact_phone, session_version, face_template,
                                        face_server_template, face_image
                                 FROM parent_users WHERE LOWER(student_number) = LOWER(?) AND vendor_id = ?""",
                              (str(student_id).strip(), actual_vendor_id))
                    row = c.fetchone()
                except Exception as e:
                    logger.error(f"Error creating parent record: {e}")
                    row = None
        if not row:
            conn.close()
            return jsonify({"error": "No identity found"}), 404
        parent_id = _row_get(row, 0, "id")
        actual_vendor_id = _row_get(row, 1, "vendor_id") or actual_vendor_id or vendor_id
        stored_device_id = _row_get(row, 2, "device_id")
        stored_mobile = _row_get(row, 3, "contact_phone")
        session_version = _row_get(row, 4, "session_version") or 1
        face_template = _row_get(row, 5, "face_template")
        face_server_template = _row_get(row, 6, "face_server_template")
        face_image = _row_get(row, 7, "face_image")
        if not phones_match(mobile_number, stored_mobile, country_code=country_code):
            if resolved_person_id:
                c.execute(
                    "UPDATE parent_users SET contact_phone = ? WHERE id = ? AND vendor_id = ?",
                    (normalized_mobile, parent_id, actual_vendor_id),
                )
                conn.commit()
            else:
                conn.close()
                return jsonify({"error": "Mobile number mismatch"}), 401
        if resolved_person_id is None:
            resolved_person_id = _find_student_person_id(actual_vendor_id)
        
        if resolved_person_id:
            try:
                c.execute("UPDATE parent_users SET selected_person_id = ? WHERE id = ?", (resolved_person_id, parent_id))
                c.execute("INSERT OR IGNORE INTO student_parents (vendor_id, person_id, parent_id) VALUES (?, ?, ?)", (actual_vendor_id, resolved_person_id, parent_id))
                conn.commit()
            except Exception as _e:
                try: conn.rollback()
                except Exception: pass

        c.execute(
            "SELECT username FROM parent_users WHERE id = ? AND vendor_id = ?",
            (parent_id, actual_vendor_id),
        )
        username_row = c.fetchone()
        token_username = (
            _row_get(username_row, 0, "username")
            or f"parent_{actual_vendor_id}_{student_id}"
        )
        token = generate_token_with_claims(
            token_username,
            "parent",
            {
                "sv": int(session_version),
                "vendor_id": actual_vendor_id,
                "student_number": student_id,
                "student_id": student_id,
            },
            platform="web" if platform == "web" else "parent",
        )

        # Fetch vendor vertical, bundle, and feature flags for the app to adapt its UI
        vendor_vertical = None
        has_bulk_attendance = False
        frontend_bundle_id = None
        app_mode = None
        try:
            c.execute("SELECT vertical, frontend_bundle_id FROM vendors WHERE id = ?", (actual_vendor_id,))
            vrow = c.fetchone()
            if vrow:
                if hasattr(vrow, 'keys'):
                    vendor_vertical = vrow['vertical']
                    frontend_bundle_id = vrow['frontend_bundle_id']
                else:
                    vendor_vertical = vrow[0]
                    frontend_bundle_id = vrow[1] if len(vrow) > 1 else None
            c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (actual_vendor_id,))
            srow = c.fetchone()
            if srow:
                raw = srow['features'] if hasattr(srow, 'keys') else srow[0]
                feats = json.loads(raw) if isinstance(raw, str) else (list(raw) if raw else [])
                has_bulk_attendance = 'bulk_image_attendance' in feats
            if frontend_bundle_id in {
                'attendx_bulk_ui', 'attendx_academic_bulk_ui', 'attendx_tuition_bulk_ui',
            }:
                app_mode = 'attendx'
            elif frontend_bundle_id == 'tapinx_ui':
                app_mode = 'tapinx'
        except Exception:
            pass

        conn.close()
        response_payload = {
            "status": "success",
            "student_id": student_id,
            "role": "parent",
            "vendor_id": actual_vendor_id,
            "parent_id": parent_id,
            "person_id": resolved_person_id,
            "face_registered": bool(face_template or face_server_template or face_image),
            "vertical": vendor_vertical,
            "has_bulk_attendance": has_bulk_attendance,
            "frontend_bundle_id": frontend_bundle_id,
            "app_mode": app_mode
        }
        # Android still needs its local FID1 template. Web clients must never
        # receive stored biometric material and authenticate through HttpOnly.
        if platform != "web":
            response_payload["token"] = token
            response_payload["face_template"] = face_template
        response = make_response(jsonify(response_payload))
        if platform == "web":
            is_secure = os.environ.get('PROTOCOL', 'http').lower() == 'https'
            response.set_cookie(
                'token', token, httponly=True, secure=is_secure,
                samesite='Lax', max_age=WEB_TOKEN_TTL, path='/'
            )
        return response
    except Exception as e:
        conn.close()
        return jsonify({"error": str(e)}), 500

@auth_bp.route("/parents/login/whatsapp-otp/send", methods=["POST"])
@rate_limit(key_func=lambda: _parent_login_rate_key("ip"), limit=40, window=15)
def parent_whatsapp_otp_send():
    """Send a 6-digit login OTP to the parent's WhatsApp from the vendor's connected WhatsApp number."""
    from app import get_db_connection
    from services.parent_whatsapp_otp_service import (
        OTP_RESEND_COOLDOWN_SECONDS,
        OTP_TTL_MINUTES,
        ParentOtpCooldownError,
        ParentOtpError,
        cancel_parent_whatsapp_otp,
        create_parent_whatsapp_otp,
        mask_phone_for_display,
    )
    from services.evolution_whatsapp_service import (
        get_or_create_settings,
        send_whatsapp_text,
        whatsapp_instance_is_connected,
    )
    from utils import extract_parent_info_from_custom_data, extract_student_number_from_custom_data

    data = request.get_json(silent=True) or {}
    mobile_number = str(data.get("mobile_number") or "").strip()
    country_code = str(data.get("country_code") or "").strip()
    device_id = str(data.get("device_id") or "").strip()
    platform = str(data.get("platform") or "web").strip().lower()
    raw_vendor_id = data.get("vendor_id")

    if not mobile_number or not device_id:
        return jsonify({"error": "Parent mobile number is required"}), 400
    if len(device_id) > 255 or platform not in {"parent", "web"}:
        return jsonify({"error": "Invalid OTP request"}), 400
    if not is_valid_phone_digits(mobile_number):
        return jsonify({"error": "Enter a valid registered mobile number"}), 400

    vendor_id = None
    if raw_vendor_id not in (None, ""):
        try:
            vendor_id = int(raw_vendor_id)
            if vendor_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid institution selected"}), 400

    if platform == "web":
        origin = str(request.headers.get("Origin") or "").rstrip("/")
        same_origin = str(request.host_url or "").rstrip("/")
        if origin and origin != same_origin and origin not in set(get_allowed_web_origins()):
            return jsonify({"error": "Untrusted parent portal request"}), 403

    mobile_tail = phone_search_tail(mobile_number, country_code=country_code)
    normalized_mobile = normalize_phone_storage(mobile_number, country_code=country_code) or mobile_number
    no_parent_verticals = {"daily_wages", "factory", "enterprise"}

    conn = get_db_connection()
    try:
        conn.row_factory = sqlite3.Row
    except Exception:
        pass
    c = conn.cursor()
    try:
        is_pg = bool(getattr(conn, "_is_pg", False))
        custom_sql = sql_strip_phone_expr("f.custom_data::text" if is_pg else "f.custom_data", is_pg)
        phone_sql = sql_strip_phone_expr("f.phone", is_pg)
        params = []
        vendor_clause = ""
        if vendor_id is not None:
            vendor_clause = " AND f.vendor_id = ?"
            params.append(vendor_id)
        params.extend([f"%{mobile_tail}%", f"%{mobile_tail}%"])
        c.execute(
            f"""SELECT f.id, f.vendor_id, f.custom_data, f.designation, v.vertical, v.company_name
                  FROM faces f
                  LEFT JOIN vendors v ON v.id = f.vendor_id
                 WHERE (f.student_status IS NULL OR f.student_status <> 'deleted')
                   {vendor_clause}
                   AND ({custom_sql} LIKE ? OR {phone_sql} LIKE ?)
                 LIMIT 200""",
            tuple(params),
        )
        matched_by_vendor = {}
        non_student_designations = {"faculty", "teacher", "staff", "warden", "rector", "admin", "employee"}
        for raw in c.fetchall() or []:
            pid = raw["id"] if hasattr(raw, "keys") else raw[0]
            vid = raw["vendor_id"] if hasattr(raw, "keys") else raw[1]
            c_raw = raw["custom_data"] if hasattr(raw, "keys") else raw[2]
            desig = raw["designation"] if hasattr(raw, "keys") else raw[3]
            vert = raw["vertical"] if hasattr(raw, "keys") else raw[4]
            comp = raw["company_name"] if hasattr(raw, "keys") else raw[5]
            if not vid or str(vert or "").strip().lower() in no_parent_verticals:
                continue
            try:
                profile = json.loads(c_raw) if isinstance(c_raw, str) else (c_raw or {})
            except (TypeError, ValueError):
                continue
            if not isinstance(profile, dict):
                continue
            if str(desig or "").strip().lower() in non_student_designations and not is_student_profile(desig, profile):
                continue
            parent_phone = extract_parent_info_from_custom_data(profile).get("phone")
            if not parent_phone or not phones_match(mobile_number, parent_phone, country_code=country_code):
                continue
            sn = extract_student_number_from_custom_data(profile) or str(pid)
            matched_by_vendor.setdefault(int(vid), {
                "vendor_id": int(vid),
                "institution_name": str(comp or "Institution"),
                "person_id": int(pid),
                "student_number": sn,
                "target_phone": normalize_phone_storage(parent_phone, country_code=country_code) or normalized_mobile,
            })

        # Fallback: also match already-linked parent_users records
        if not matched_by_vendor:
            pu_phone_sql = sql_strip_phone_expr("pu.contact_phone", is_pg)
            pu_params = []
            pu_vendor_clause = ""
            if vendor_id is not None:
                pu_vendor_clause = " AND pu.vendor_id = ?"
                pu_params.append(vendor_id)
            pu_params.append(f"%{mobile_tail}%")
            c.execute(
                f"""SELECT pu.vendor_id, pu.selected_person_id, pu.student_number, pu.contact_phone, v.company_name, v.vertical
                      FROM parent_users pu
                      LEFT JOIN vendors v ON v.id = pu.vendor_id
                     WHERE pu.contact_phone IS NOT NULL
                       {pu_vendor_clause}
                       AND {pu_phone_sql} LIKE ?
                     LIMIT 50""",
                tuple(pu_params),
            )
            for raw in c.fetchall() or []:
                vid = raw["vendor_id"] if hasattr(raw, "keys") else raw[0]
                pid = raw["selected_person_id"] if hasattr(raw, "keys") else raw[1]
                sn = raw["student_number"] if hasattr(raw, "keys") else raw[2]
                ph = raw["contact_phone"] if hasattr(raw, "keys") else raw[3]
                comp = raw["company_name"] if hasattr(raw, "keys") else raw[4]
                vert = raw["vertical"] if hasattr(raw, "keys") else raw[5]
                if not vid or str(vert or "").strip().lower() in no_parent_verticals:
                    continue
                if not ph or not phones_match(mobile_number, ph, country_code=country_code):
                    continue
                if pid or sn:
                    matched_by_vendor.setdefault(int(vid), {
                        "vendor_id": int(vid),
                        "institution_name": str(comp or "Institution"),
                        "person_id": int(pid) if pid else 0,
                        "student_number": str(sn or pid),
                        "target_phone": normalize_phone_storage(ph, country_code=country_code) or normalized_mobile,
                    })

        if not matched_by_vendor:
            return jsonify({"error": "No student record is linked to this parent mobile number."}), 404

        if len(matched_by_vendor) > 1 and vendor_id is None:
            return jsonify({
                "status": "select_institution",
                "error": "This mobile number is registered with multiple institutions. Select yours to continue.",
                "vendors": [
                    {"id": info["vendor_id"], "name": info["institution_name"]}
                    for info in matched_by_vendor.values()
                ],
            }), 409

        chosen = next(iter(matched_by_vendor.values()))
        target_vendor_id = chosen["vendor_id"]
        target_phone = chosen["target_phone"]

        wa_settings = get_or_create_settings(target_vendor_id)
        if not wa_settings or not whatsapp_instance_is_connected(target_vendor_id, wa_settings.get("status")):
            return jsonify({
                "error": "Institution WhatsApp is not connected right now. Please contact your hostel/college administrator.",
                "code": "WHATSAPP_DISCONNECTED",
            }), 503

        try:
            challenge_id, otp_code = create_parent_whatsapp_otp(
                conn,
                target_vendor_id,
                chosen["person_id"] or 1,
                chosen["student_number"],
                normalized_mobile,
                device_id,
            )
        except ParentOtpCooldownError as exc:
            return jsonify({
                "error": str(exc),
                "code": "OTP_COOLDOWN",
                "challenge_id": exc.challenge_id,
                "resend_in": exc.retry_after,
            }), 429
        except ParentOtpError as exc:
            return jsonify({"error": str(exc)}), 400

        message = (
            "🔐 *TapInX Parent Portal Login Code*\n\n"
            f"Your one-time verification code is: *{otp_code}*\n\n"
            f"This code expires in {OTP_TTL_MINUTES} minutes and can be used only once.\n"
            "Do not share this code with anyone.\n\n"
            f"_{chosen['institution_name']} · Powered by OpenVisionX_"
        )
        send_res = send_whatsapp_text(target_vendor_id, target_phone, message)
        if not send_res or send_res.get("error") or send_res.get("success") is False:
            cancel_parent_whatsapp_otp(conn, challenge_id)
            return jsonify({
                "error": "Unable to send WhatsApp OTP right now. Please check your WhatsApp number or try again shortly.",
                "code": "WHATSAPP_OTP_DELIVERY_FAILED",
            }), 503

        return jsonify({
            "status": "otp_sent",
            "challenge_id": challenge_id,
            "vendor_id": target_vendor_id,
            "institution_name": chosen["institution_name"],
            "masked_phone": mask_phone_for_display(target_phone),
            "expires_in": OTP_TTL_MINUTES * 60,
            "resend_in": OTP_RESEND_COOLDOWN_SECONDS,
        })
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.exception("parent_whatsapp_otp_send failed: %s", exc)
        return jsonify({"error": "Unable to send WhatsApp OTP right now"}), 500
    finally:
        conn.close()


@auth_bp.route("/parents/login/whatsapp-otp/verify", methods=["POST"])
@rate_limit(key_func=lambda: _parent_login_rate_key("ip"), limit=60, window=15)
def parent_whatsapp_otp_verify():
    """Verify the WhatsApp OTP and sign the parent into the Attendance & Leave Portal."""
    from app import get_db_connection
    from services.parent_whatsapp_otp_service import ParentOtpError, verify_parent_whatsapp_otp
    from utils import extract_parent_info_from_custom_data

    data = request.get_json(silent=True) or {}
    challenge_id = str(data.get("challenge_id") or "").strip()
    code = str(data.get("code") or "").strip()
    device_id = str(data.get("device_id") or "").strip()
    platform = str(data.get("platform") or "web").strip().lower()

    if not challenge_id or not code or not device_id:
        return jsonify({"error": "Verification code is required"}), 400
    if platform not in {"parent", "web"}:
        return jsonify({"error": "Invalid verification request"}), 400

    conn = get_db_connection()
    try:
        conn.row_factory = sqlite3.Row
    except Exception:
        pass
    c = conn.cursor()
    try:
        try:
            verified = verify_parent_whatsapp_otp(conn, challenge_id, code, device_id)
        except ParentOtpError as exc:
            return jsonify({"error": str(exc), "code": "OTP_INVALID"}), 401

        actual_vendor_id = verified["vendor_id"]
        resolved_person_id = verified["person_id"]
        student_id = verified["student_number"]
        normalized_mobile = verified["mobile_number"]

        def _val(r, idx, key):
            if r is None:
                return None
            try:
                return r[key]
            except Exception:
                return r[idx] if idx < len(r) else None

        username = f"parent_{actual_vendor_id}_{student_id}"
        c.execute(
            """SELECT id, session_version, face_template, face_server_template, face_image
                 FROM parent_users
                WHERE vendor_id = ? AND LOWER(student_number) = LOWER(?)
                LIMIT 1""",
            (actual_vendor_id, student_id),
        )
        p_row = c.fetchone()
        if not p_row:
            c.execute(
                """INSERT OR IGNORE INTO parent_users (vendor_id, username, student_number, contact_phone, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (actual_vendor_id, username, student_id, normalized_mobile, datetime.now()),
            )
            conn.commit()
            c.execute(
                """SELECT id, session_version, face_template, face_server_template, face_image
                     FROM parent_users
                    WHERE vendor_id = ? AND LOWER(student_number) = LOWER(?)
                    LIMIT 1""",
                (actual_vendor_id, student_id),
            )
            p_row = c.fetchone()
        if not p_row:
            return jsonify({"error": "Unable to initialize parent account"}), 500

        parent_id = int(_val(p_row, 0, "id"))
        session_version = int(_val(p_row, 1, "session_version") or 1)
        face_template = _val(p_row, 2, "face_template")
        face_server_template = _val(p_row, 3, "face_server_template")
        face_image = _val(p_row, 4, "face_image")

        # Keep contact_phone fresh & link all active children matching this parent mobile number in this vendor
        c.execute(
            "UPDATE parent_users SET contact_phone = ?, selected_person_id = ? WHERE id = ? AND vendor_id = ?",
            (normalized_mobile, resolved_person_id, parent_id, actual_vendor_id),
        )
        c.execute(
            "INSERT OR IGNORE INTO student_parents (vendor_id, person_id, parent_id) VALUES (?, ?, ?)",
            (actual_vendor_id, resolved_person_id, parent_id),
        )
        try:
            c.execute(
                "SELECT id, custom_data FROM faces WHERE vendor_id = ? AND (student_status IS NULL OR student_status <> 'deleted')",
                (actual_vendor_id,),
            )
            for sibling in c.fetchall() or []:
                s_pid = int(_val(sibling, 0, "id"))
                s_cd = _val(sibling, 1, "custom_data")
                s_phone = extract_parent_info_from_custom_data(s_cd).get("phone")
                if s_phone and phones_match(normalized_mobile, s_phone):
                    c.execute(
                        "INSERT OR IGNORE INTO student_parents (vendor_id, person_id, parent_id) VALUES (?, ?, ?)",
                        (actual_vendor_id, s_pid, parent_id),
                    )
        except Exception:
            pass
        conn.commit()

        c.execute(
            "SELECT username FROM parent_users WHERE id = ? AND vendor_id = ?",
            (parent_id, actual_vendor_id),
        )
        u_row = c.fetchone()
        token_username = _val(u_row, 0, "username") or username
        token = generate_token_with_claims(
            token_username,
            "parent",
            {
                "sv": session_version,
                "vendor_id": actual_vendor_id,
                "student_number": student_id,
                "student_id": student_id,
            },
            platform="web" if platform == "web" else "parent",
        )

        vendor_vertical = None
        frontend_bundle_id = None
        has_bulk_attendance = False
        app_mode = None
        try:
            c.execute("SELECT vertical, frontend_bundle_id FROM vendors WHERE id = ?", (actual_vendor_id,))
            vrow = c.fetchone()
            if vrow:
                vendor_vertical = _val(vrow, 0, "vertical")
                frontend_bundle_id = _val(vrow, 1, "frontend_bundle_id")
            c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (actual_vendor_id,))
            srow = c.fetchone()
            if srow:
                raw_f = _val(srow, 0, "features")
                feats = json.loads(raw_f) if isinstance(raw_f, str) else (list(raw_f) if raw_f else [])
                has_bulk_attendance = "bulk_image_attendance" in feats
            if frontend_bundle_id in {"attendx_bulk_ui", "attendx_academic_bulk_ui", "attendx_tuition_bulk_ui"}:
                app_mode = "attendx"
            elif frontend_bundle_id == "tapinx_ui":
                app_mode = "tapinx"
        except Exception:
            pass

        response_payload = {
            "status": "success",
            "student_id": student_id,
            "role": "parent",
            "vendor_id": actual_vendor_id,
            "parent_id": parent_id,
            "person_id": resolved_person_id,
            "face_registered": bool(face_template or face_server_template or face_image),
            "vertical": vendor_vertical,
            "has_bulk_attendance": has_bulk_attendance,
            "frontend_bundle_id": frontend_bundle_id,
            "app_mode": app_mode,
        }
        if platform != "web":
            response_payload["token"] = token
            response_payload["face_template"] = face_template
        response = make_response(jsonify(response_payload))
        if platform == "web":
            is_secure = os.environ.get("PROTOCOL", "http").lower() == "https"
            response.set_cookie(
                "token", token, httponly=True, secure=is_secure,
                samesite="Lax", max_age=WEB_TOKEN_TTL, path="/",
            )
        return response
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.exception("parent_whatsapp_otp_verify failed: %s", exc)
        return jsonify({"error": "Unable to verify OTP right now"}), 500
    finally:
        conn.close()


@auth_bp.route("/parents/update-fcm-token", methods=["POST"])
def parent_update_fcm_token():
    from app import get_db_connection
    auth_header = request.headers.get('Authorization')
    if not auth_header:
        return jsonify({"error": "Unauthorized"}), 401
    token = extract_token(auth_header)
    if not token:
        return jsonify({"error": "Invalid token"}), 401
    data_jwt = verify_token(token)
    if not data_jwt:
        return jsonify({"error": "Unauthorized"}), 401
    fcm_token = (request.get_json(silent=True) or {}).get('fcm_token', '')
    if not fcm_token:
        return jsonify({"error": "fcm_token required"}), 400
    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        ph = "%s" if is_pg else "?"
        if data_jwt.get('role') == 'parent':
            c.execute(f"UPDATE parent_users SET fcm_token = {ph} WHERE username = {ph}", (fcm_token, data_jwt['username']))
        else:
            vendor_id = data_jwt.get('vendor_id')
            if vendor_id:
                device_id = (request.get_json(silent=True) or {}).get('device_id')
                if is_pg:
                    c.execute(
                        """INSERT INTO vendor_device_tokens (vendor_id, device_id, fcm_token, updated_at)
                           VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                           ON CONFLICT (vendor_id, fcm_token)
                           DO UPDATE SET device_id = EXCLUDED.device_id, updated_at = CURRENT_TIMESTAMP""",
                        (vendor_id, device_id, fcm_token)
                    )
                else:
                    c.execute(
                        """INSERT INTO vendor_device_tokens (vendor_id, device_id, fcm_token, updated_at)
                           VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                           ON CONFLICT(vendor_id, fcm_token)
                           DO UPDATE SET device_id = excluded.device_id, updated_at = CURRENT_TIMESTAMP""",
                        (vendor_id, device_id, fcm_token)
                    )
        conn.commit()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@auth_bp.route("/parents/logout", methods=["POST"])
def parent_logout():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    auth_header = request.headers.get('Authorization')
    if not auth_header:
        return jsonify({"error": "Missing Authorization Header"}), 401
    token = extract_token(auth_header)
    if not token:
        return jsonify({"error": "Invalid Token Format"}), 401
    data = verify_token(token)
    if not data or data.get('role') != 'parent':
        return jsonify({"error": "Invalid or Expired Token"}), 401
    conn = get_db_connection()
    c = conn.cursor()
    try:
        token_sv = data.get("sv")
        if token_sv is None:
            return jsonify({"error": "Invalid or Expired Token"}), 401
        c.execute("UPDATE parent_users SET device_id = NULL, fcm_token = NULL, session_version = COALESCE(session_version, 1) + 1 WHERE username = ? AND COALESCE(session_version, 1) = ?", (data['username'], int(token_sv)))
        if getattr(c, "rowcount", 0) == 0:
            return jsonify({"error": "Invalid or Expired Token"}), 401
        conn.commit()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@auth_bp.route("/parents/attendance", methods=["GET"])
def get_parent_attendance():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    auth_header = request.headers.get('Authorization')
    if not auth_header:
        return jsonify({"error": "Missing Authorization Header"}), 401
    try:
        token = extract_token(auth_header)
        if not token:
            return jsonify({"error": "Invalid Token Format"}), 401
        data = verify_token(token)
        if not data or data.get('role') != 'parent':
            return jsonify({"error": "Invalid or Expired Token"}), 401
        conn = get_db_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT id, vendor_id, session_version FROM parent_users WHERE username = ?", (data['username'],))
        pu = c.fetchone()
        if not pu:
            conn.close()
            return jsonify({"error": "Parent not found"}), 404
        token_sv = data.get("sv")
        pu_sv = pu["session_version"] if "session_version" in pu.keys() else 1
        if token_sv is None or int(token_sv) != int(pu_sv or 1):
            conn.close()
            return jsonify({"error": "Invalid or Expired Token"}), 401
        parent_id = pu['id']
        vendor_id = pu['vendor_id']
        limit = int(request.args.get('limit', 100))
        start_date = (request.args.get('start_date') or request.args.get('date') or "").strip()
        end_date = (request.args.get('end_date') or "").strip()
        
        person_id = pu.get('selected_person_id')
        if not person_id:
            c.execute("SELECT person_id FROM student_parents WHERE parent_id = ? LIMIT 1", (parent_id,))
            sp = c.fetchone()
            person_id = sp[0] if sp else None

        if not person_id:
            conn.close()
            return jsonify({"error": "No student linked to this parent account"}), 404

        params = [vendor_id, person_id]
        
        query = """
            SELECT a.id, a.name, a.timestamp, a.status, a.activity, a.is_late, a.person_id 
            FROM attendance a
            WHERE a.vendor_id = %s AND a.person_id = %s
        """ if getattr(conn, "_is_pg", False) else """
            SELECT a.id, a.name, a.timestamp, a.status, a.activity, a.is_late, a.person_id 
            FROM attendance a
            WHERE a.vendor_id = ? AND a.person_id = ?
        """
        
        if end_date and start_date:
            if getattr(conn, "_is_pg", False):
                query += " AND date(a.timestamp) >= %s AND date(a.timestamp) <= %s"
            else:
                query += " AND date(a.timestamp) >= ? AND date(a.timestamp) <= ?"
            params.extend([start_date, end_date])
        elif start_date:
            if getattr(conn, "_is_pg", False):
                query += " AND date(a.timestamp) = %s"
            else:
                query += " AND date(a.timestamp) = ?"
            params.append(start_date)
            
        if getattr(conn, "_is_pg", False):
            query += " ORDER BY a.timestamp DESC LIMIT %s"
        else:
            query += " ORDER BY a.timestamp DESC LIMIT ?"
        params.append(limit)
        
        c.execute(query, tuple(params))
        rows = c.fetchall() or []
        conn.close()
        
        formatted_attendance = []
        for r in rows:
            d = dict(r)
            ts = d.get('timestamp')
            if ts and not isinstance(ts, str):
                try: d['timestamp'] = ts.strftime("%Y-%m-%d %H:%M:%S")
                except (AttributeError, TypeError): pass
            elif ts and isinstance(ts, str) and 'T' in ts:
                d['timestamp'] = ts.replace('T', ' ')
            formatted_attendance.append(d)

        return jsonify({"attendance": formatted_attendance, "start_date": start_date, "end_date": end_date})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@auth_bp.route("/parents/student-day", methods=["GET"])
def parent_student_day():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    auth_header = request.headers.get('Authorization')
    if not auth_header:
        return jsonify({"error": "Missing Authorization Header"}), 401
    token = extract_token(auth_header)
    if not token:
        return jsonify({"error": "Invalid Token Format"}), 401
    data = verify_token(token)
    if not data or data.get('role') != 'parent':
        return jsonify({"error": "Invalid or Expired Token"}), 401

    start_date = (request.args.get("start_date") or request.args.get("date") or "").strip()
    end_date = (request.args.get("end_date") or "").strip()
    
    if not start_date:
        start_date = datetime.now().strftime("%Y-%m-%d")

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    try:
        c.execute("SELECT id, vendor_id, student_number, selected_person_id, contact_phone, session_version FROM parent_users WHERE username = %s" if getattr(conn, "_is_pg", False) else "SELECT id, vendor_id, student_number, selected_person_id, contact_phone, session_version FROM parent_users WHERE username = ?", (data['username'],))
        pu = c.fetchone()
        if not pu:
            conn.close()
            return jsonify({"error": "Parent not found"}), 404
        
        token_sv = data.get("sv")
        pu_sv = (pu[5] if isinstance(pu, (list, tuple)) else pu.get("session_version")) or 1
        if token_sv is None or int(token_sv) != int(pu_sv):
            conn.close()
            return jsonify({"error": "Invalid or Expired Token"}), 401

        parent_id = pu[0] if isinstance(pu, (list, tuple)) else pu["id"]
        vendor_id = pu[1] if isinstance(pu, (list, tuple)) else pu["vendor_id"]
        student_number = str((pu[2] if isinstance(pu, (list, tuple)) else pu["student_number"]) or "").strip()
        person_id = pu[3] if isinstance(pu, (list, tuple)) else pu["selected_person_id"]
        contact_phone = pu[4] if isinstance(pu, (list, tuple)) else pu["contact_phone"]

        if not person_id:
            c.execute("SELECT person_id FROM student_parents WHERE vendor_id = %s AND parent_id = %s ORDER BY id DESC LIMIT 1" if getattr(conn, "_is_pg", False) else "SELECT person_id FROM student_parents WHERE vendor_id = ? AND parent_id = ? ORDER BY id DESC LIMIT 1", (vendor_id, parent_id))
            r = c.fetchone()
            if r:
                person_id = r[0] if isinstance(r, (list, tuple)) else r["person_id"]

        student_row = None
        if person_id:
            c.execute("SELECT id, name, phone, department, designation, custom_data, face_image FROM faces WHERE vendor_id = %s AND id = %s" if getattr(conn, "_is_pg", False) else "SELECT id, name, phone, department, designation, custom_data, face_image FROM faces WHERE vendor_id = ? AND id = ?", (vendor_id, person_id))
            student_row = c.fetchone()

        if not student_row:
            phone_digits = "".join(ch for ch in str(contact_phone or "") if ch.isdigit())
            phone_tail = phone_digits[-10:] if len(phone_digits) >= 10 else phone_digits
            c.execute("SELECT id, name, phone, department, designation, custom_data, face_image FROM faces WHERE vendor_id = %s AND phone LIKE %s" if getattr(conn, "_is_pg", False) else "SELECT id, name, phone, department, designation, custom_data, face_image FROM faces WHERE vendor_id = ? AND phone LIKE ?", (vendor_id, f"%{phone_tail}%"))
            candidates = c.fetchall() or []
            for r in candidates:
                cd_raw = r["custom_data"]
                sn = ""
                try:
                    cd = json.loads(cd_raw) if cd_raw else {}
                    if isinstance(cd, dict):
                        sn = str(cd.get("student_number") or cd.get("student number") or cd.get("id_number") or cd.get("id number") or cd.get("roll_number") or cd.get("roll number") or cd.get("enrollment_number") or cd.get("enrollment number") or cd.get("student_id") or "").strip()
                except Exception:
                    sn = ""
                if student_number and sn.lower() == student_number.lower():
                    student_row = r
                    person_id = r["id"]
                    break
            if not student_row and not student_number:
                if candidates:
                    student_row = candidates[0]
                    person_id = candidates[0]["id"]

        if not student_row:
            return jsonify({"error": "No identity found"}), 404

        query = """
            SELECT id, name, timestamp, status, activity, is_late, person_id
            FROM attendance
            WHERE vendor_id = ? AND person_id = ?
        """
        params = [vendor_id, person_id]
        
        if end_date:
            query += " AND date(timestamp) >= ? AND date(timestamp) <= ?"
            params.extend([start_date, end_date])
        else:
            query += " AND date(timestamp) = ?"
            params.append(start_date)
            
        query += " ORDER BY timestamp ASC"
        
        c.execute(query, tuple(params))
        rows = c.fetchall() or []
        attendance = []
        for r in rows:
            d = dict(r)
            ts = d.get('timestamp')
            if ts and not isinstance(ts, str):
                try: d['timestamp'] = ts.strftime("%Y-%m-%d %H:%M:%S")
                except (AttributeError, TypeError): pass
            elif ts and isinstance(ts, str) and 'T' in ts:
                d['timestamp'] = ts.replace('T', ' ')
            attendance.append(d)

        check_in = None
        check_out = None
        last_status = None
        for r in attendance:
            st = r.get("status")
            if st:
                last_status = st
            if st == "CHECK_IN" and not check_in:
                check_in = r.get("timestamp")
            if st == "CHECK_OUT":
                check_out = r.get("timestamp")

        student_custom = {}
        try:
            student_custom = json.loads(student_row["custom_data"]) if student_row["custom_data"] else {}
        except Exception:
            student_custom = {}

        return jsonify({
            "start_date": start_date,
            "end_date": end_date,
            "vendor_id": vendor_id,
            "student": {
                "person_id": student_row["id"],
                "name": student_row["name"],
                "phone": student_row["phone"],
                "department": student_row["department"] if "department" in (student_row.keys() if hasattr(student_row, 'keys') else []) else None,
                "designation": student_row["designation"] if "designation" in (student_row.keys() if hasattr(student_row, 'keys') else []) else None,
                "student_number": str(student_custom.get("student_number") or student_custom.get("student number") or student_custom.get("id_number") or student_custom.get("id number") or student_custom.get("roll_number") or student_custom.get("roll number") or student_custom.get("enrollment_number") or student_custom.get("enrollment number") or student_custom.get("student_id") or student_number).strip(),
            "face_image": (student_row["face_image"] if isinstance(student_row["face_image"], str) else base64.b64encode(student_row["face_image"]).decode('utf-8')) if student_row["face_image"] else None,
                "custom_data": student_custom,
            },
            "check_in": check_in,
            "check_out": check_out,
            "last_status": last_status,
            "attendance": attendance,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        try:
            conn.close()
        except Exception:
            pass

@auth_bp.route("/parents/select-student", methods=["POST"])
def parent_select_student():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    auth_header = request.headers.get('Authorization')
    if not auth_header:
        return jsonify({"error": "Missing Authorization Header"}), 401
    try:
        from services.auth_service import extract_token, verify_token
        token = extract_token(auth_header)
        if not token:
            return jsonify({"error": "Invalid Token Format"}), 401
        data = verify_token(token)
        if not data or data.get('role') != 'parent':
            return jsonify({"error": "Invalid or Expired Token"}), 401
        body = request.json or {}
        student_number = body.get("student_number")
        if not student_number:
            return jsonify({"error": "student_number required"}), 400
        conn = get_db_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT id, vendor_id, session_version FROM parent_users WHERE username = ?", (data['username'],))
        pu = c.fetchone()
        if not pu:
            conn.close()
            return jsonify({"error": "Parent not found"}), 404
        token_sv = data.get("sv")
        pu_sv = pu["session_version"] if "session_version" in pu.keys() else 1
        if token_sv is None or int(token_sv) != int(pu_sv or 1):
            conn.close()
            return jsonify({"error": "Invalid or Expired Token"}), 401
        parent_id = pu['id']
        vendor_id = pu['vendor_id']
        
        c.execute("SELECT id, name, custom_data FROM faces WHERE vendor_id = ? AND custom_data IS NOT NULL", (vendor_id,))
        rows = c.fetchall()
        selected = None
        for r in rows:
            try:
                cd = json.loads(r['custom_data'])
                if str(cd.get('student_id') or cd.get('id_number') or '').strip() == str(student_number).strip():
                    selected = r
                    break
            except Exception:
                pass
        if not selected:
            conn.close()
            return jsonify({"error": "Student not found"}), 404
        person_id = selected['id']
        c.execute("UPDATE parent_users SET student_number = ?, selected_person_id = ? WHERE id = ?", (student_number, person_id, parent_id))
        c.execute("DELETE FROM student_parents WHERE parent_id = ? AND vendor_id = ?", (parent_id, vendor_id))
        c.execute("INSERT OR IGNORE INTO student_parents (vendor_id, person_id, parent_id) VALUES (?, ?, ?)", (vendor_id, person_id, parent_id))
        conn.commit()
        conn.close()
        return jsonify({"status": "success", "person_id": person_id, "name": selected['name'], "student_number": student_number})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@auth_bp.route("/auth/logout", methods=["POST"])
def logout():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    # Accept token from Authorization header OR httpOnly cookie (web sessions)
    auth_header = request.headers.get('Authorization')
    token = None
    if auth_header:
        try:
            token = auth_header.split(" ")[1]
        except (IndexError, AttributeError):
            pass
    if not token:
        token = request.cookies.get('token')

    data = request.json or {}
    username = data.get("username")
    device_id = data.get("device_id")

    if not token and not (username and device_id):
        return jsonify({"error": "Token or credentials required"}), 400

    conn = get_db_connection()
    c = conn.cursor()

    try:
        if token:
            c.execute("DELETE FROM active_sessions WHERE token = ?", (token,))
            token_data = verify_token(token)
            if token_data and token_data.get("role") == "parent":
                try:
                    token_version = int(token_data.get("sv"))
                except (TypeError, ValueError):
                    token_version = None
                if token_version is not None:
                    c.execute(
                        """UPDATE parent_users
                           SET session_version = COALESCE(session_version, 1) + 1
                           WHERE username = ? AND COALESCE(session_version, 1) = ?""",
                        (token_data.get("username"), token_version),
                    )

        if username and device_id:
            c.execute("DELETE FROM active_sessions WHERE username = ? AND device_id = ?", (username, device_id))

        conn.commit()
        conn.close()
        resp = make_response(jsonify({"status": "success", "message": "Logged out"}))
        resp.delete_cookie('token', path='/')
        return resp
    except Exception as e:
        conn.close()
        return jsonify({"error": str(e)}), 500
@auth_bp.route("/student/verify-password", methods=["POST"])
def verify_student_password():
    from app import get_db_connection
    data = request.json
    username = data.get("username")
    password = data.get("password")
    
    if not username or not password:
        return jsonify({"error": "Missing credentials"}), 400
        
    conn = get_db_connection()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        placeholder = "%s" if is_pg else "?"
        c = conn.cursor()
        c.execute(f"SELECT * FROM system_users WHERE username = {placeholder} AND role = 'user'", (username,))
        user = c.fetchone()
        if not user:
            return jsonify({"error": "User not found"}), 404
            
        user_dict = dict(user)
        stored_pw = user_dict.get("password")
        
        from services.auth_service import verify_password, generate_token
        if verify_password(password, stored_pw):
            # Student PIN/Password verified. Return full login response including token.
            token = generate_token(username, user_dict.get('role', 'user'), user_dict.get('vendor_id'))
            
            # Record activation or update session
            device_id = request.json.get('device_id', 'web-student')
            
            try:
                is_pg = getattr(conn, "_is_pg", False)
                placeholder = "%s" if is_pg else "?"
                c.execute(f"DELETE FROM active_sessions WHERE username = {placeholder} AND platform = 'web' AND device_id = {placeholder}", (username, device_id))
                
                # Cleanup web sessions beyond the one-hour policy.
                if is_pg:
                    c.execute(f"DELETE FROM active_sessions WHERE platform = 'web' AND last_active < (NOW() - INTERVAL '1 hour')")
                else:
                    c.execute(f"DELETE FROM active_sessions WHERE platform = 'web' AND last_active < datetime('now','-1 hour')")
                
                c.execute(
                    f"INSERT INTO active_sessions (token, username, vendor_id, device_id, platform, last_active) VALUES ({placeholder}, {placeholder}, {placeholder}, {placeholder}, 'web', {placeholder})",
                    (token, username, user_dict.get('vendor_id'), device_id, datetime.now())
                )
                conn.commit()
            except Exception as e:
                logger.error(f"Failed to record session in verify_password: {e}")

            return jsonify({
                "status": "success",
                "username": username,
                "role": user_dict.get('role'),
                "token": token,
                "vendor_id": user_dict.get('vendor_id'),
                "person_id": user_dict.get('person_id'),
                "message": "Login successful"
            })
        else:
            return jsonify({"error": "Invalid custom password"}), 401
    finally:
        conn.close()

@auth_bp.route("/auth/student/reset-to-default", methods=["POST"])
def reset_student_password_to_default():
    from app import get_db_connection

    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if getattr(g, "user_role", None) not in ("user", "student"):
        return jsonify({"error": "Student access required", "code": "FORBIDDEN"}), 403

    username = getattr(g, "username", None)
    if not username or not vendor_id:
        return jsonify({"error": "Authenticated student account is incomplete"}), 401

    conn = get_db_connection()
    try:
        if not getattr(conn, "_is_pg", False):
            conn.row_factory = sqlite3.Row
        c = conn.cursor()
        
        # 1. Get student's person_id from system_users
        c.execute(
            """SELECT person_id FROM system_users
               WHERE username = ? AND vendor_id = ? AND role IN ('user', 'student')""",
            (username, vendor_id),
        )
        user_row = c.fetchone()
        if not user_row:
            return jsonify({"error": "User record not found"}), 404
        
        user_dict = dict(user_row)
        person_id = user_dict.get('person_id')
        
        if not person_id:
            return jsonify({"error": "Student profile not linked. Contact Admin."}), 400
            
        # 2. Get registered mobile number from faces table
        c.execute("SELECT phone, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
        face_row = c.fetchone()
        if not face_row:
            return jsonify({"error": "Student identity profile not found"}), 404

        face_dict = dict(face_row)
        phone = str(face_dict.get('phone') or '').strip()
        if not phone:
            try:
                custom_data = json.loads(face_dict.get('custom_data') or '{}')
            except (TypeError, ValueError):
                custom_data = {}
            phone = str(next(
                (custom_data.get(key) for key in ('phone', 'mobile', 'mobile_number', 'phone_number') if custom_data.get(key)),
                '',
            )).strip()
        if not phone:
            return jsonify({"error": "No mobile number found in your profile"}), 400

        # 3. Reset password back to the mobile number
        hashed_pw = hash_password(phone)
        c.execute(
            """UPDATE system_users
               SET password = ?, password_plain = NULL, has_set_password = 0
               WHERE username = ? AND vendor_id = ? AND role IN ('user', 'student')""",
            (hashed_pw, username, vendor_id),
        )
        c.execute("DELETE FROM active_sessions WHERE username = ? AND vendor_id = ?", (username, vendor_id))
        conn.commit()

        logger.info("Student password reset to default: username=%s vendor=%s", username, vendor_id)
        response = make_response(jsonify({
            "status": "success",
            "message": "Password reset to registered mobile number. Please login again.",
        }))
        response.delete_cookie('token', path='/')
        return response
    except Exception as e:
        logger.error(f"Error resetting student password: {e}")
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()
