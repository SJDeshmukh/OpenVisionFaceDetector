"""Google sign-in through Firebase Authentication for the TapInX web portal."""

import json
import logging
import os
import secrets
import sqlite3
import time
from datetime import datetime

from flask import Blueprint, jsonify, make_response, request

from db_factory import get_db_connection, get_table_columns
from middleware.handlers import get_client_ip, rate_limit
from services.auth_service import (
    WEB_TOKEN_TTL,
    check_vendor_status,
    generate_token,
    generate_token_with_claims,
    hash_password,
)
from services.firebase_auth_service import (
    FirebaseAuthConfigurationError,
    FirebaseAuthTokenError,
    verify_google_firebase_token,
)
from services.login_identity_service import (
    is_student_profile,
    is_valid_login_email,
    normalize_login_email,
)
from services.staff_navigation_service import load_staff_nav_items_for_features
from services.display_id_service import acquire_vendor_mutation_locks
from services.subscription_capacity_service import SubscriptionCapacityError, assert_capacity
from services.tenant_identity_service import supports_login_email, tenant_username
from services.vendor_web_auth_policy_service import (
    allows_google_sso_for_role,
    get_vendor_web_auth_mode,
)


logger = logging.getLogger(__name__)
firebase_auth_bp = Blueprint("firebase_auth_bp", __name__)
PROVIDER = "firebase_google"


class AccountSelectionRequired(Exception):
    def __init__(self, accounts):
        super().__init__("Select the organization you want to open")
        self.accounts = accounts


def _web_redirect_for_account(role, vertical, features, staff=None):
    """Choose only a page the authenticated role and enabled bundle can open."""
    normalized_role = str(role or "").strip().lower()
    normalized_vertical = str(vertical or "").strip().lower()
    enabled = {str(feature).strip().lower() for feature in (features or [])}
    if staff:
        allowed = set(staff.get("navbar_items") or [])
        if "leave_management" in enabled and "leave_management" in allowed:
            return "/leave-management"
        for key, path in (
            ("dashboard", "/dashboard"),
            ("attendance", "/attendance"),
            ("bulk_image_attendance", "/bulk-image-attendance"),
            ("reports", "/reports"),
            ("people", "/people"),
            ("faces", "/faces"),
            ("classes", "/classes"),
            ("academic_management", "/resident-academic-setup"),
            ("timetable", "/timetable"),
            ("wages", "/wages"),
            ("live_attendance", "/live-attendance"),
            ("cameras", "/cameras"),
            ("settings", "/settings"),
            ("face_reset_requests", "/face-reset-requests"),
            ("hostel_alerts", "/hostel-alerts"),
            ("hostel_allocation", "/hostel-allocation"),
        ):
            if key in allowed:
                return path
        return "/dashboard"
    if normalized_role == "staff":
        return "/leave-management" if "leave_management" in enabled else "/attendance"
    if normalized_role == "faculty":
        return "/bulk-image-attendance" if "bulk_image_attendance" in enabled else "/faculty-dashboard"
    if normalized_role in {"student", "user"}:
        if normalized_vertical == "tuition_bulk_attendance":
            return "/attendance"
        return "/leave-management" if "leave_management" in enabled else "/attendance"
    if normalized_role in {"year_admin", "branch_admin"}:
        return "/branch-classes"
    return "/dashboard"


def _row_dict(row, columns=None):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns or [], row))


def _json_object(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _profile_email(custom_data):
    profile = _json_object(custom_data)
    for key in (
        "email", "Email", "employee_email", "student_email", "faculty_email",
        "login_email", "username",
    ):
        value = normalize_login_email(profile.get(key))
        if is_valid_login_email(value):
            return value
    return ""


def _find_face_matches(cursor, conn, email):
    face_columns = get_table_columns(conn, "faces")
    student_status = (
        "student_status" if "student_status" in face_columns
        else "'active' AS student_status"
    )
    login_enabled = (
        "login_enabled" if "login_enabled" in face_columns
        else "1 AS login_enabled"
    )
    # Candidate filtering avoids database JSON casts so one malformed legacy
    # custom_data value cannot break Google login for every registered user.
    cursor.execute(
        f"""SELECT id, name, vendor_id, custom_data, designation,
                   {student_status}, {login_enabled}
              FROM faces
             WHERE LOWER(COALESCE(custom_data, '')) LIKE LOWER(?)""",
        (f"%{email}%",),
    )
    columns = [
        "id", "name", "vendor_id", "custom_data", "designation",
        "student_status", "login_enabled",
    ]
    return [
        item
        for item in (_row_dict(row, columns) for row in (cursor.fetchall() or []))
        if _profile_email(item.get("custom_data")) == email
    ]


def _find_staff_matches(cursor, email):
    cursor.execute(
        """SELECT id, vendor_id, name, email, role, department, navbar_items
             FROM leave_staff
            WHERE LOWER(TRIM(email)) = LOWER(TRIM(?))""",
        (email,),
    )
    columns = ["id", "vendor_id", "name", "email", "role", "department", "navbar_items"]
    return [_row_dict(row, columns) for row in (cursor.fetchall() or [])]


def _find_system_user(cursor, username):
    cursor.execute(
        """SELECT * FROM system_users
             WHERE LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?)""",
        (username,),
    )
    return _row_dict(cursor.fetchone())


def _registered_accounts(cursor, email):
    cursor.execute(
        """SELECT su.*, v.company_name, v.vertical
             FROM system_users su
             LEFT JOIN vendors v ON v.id = su.vendor_id
            WHERE LOWER(COALESCE(NULLIF(su.login_email, ''), su.username)) = LOWER(?)
              AND LOWER(COALESCE(su.role, '')) <> 'super_admin'
            ORDER BY v.company_name, su.vendor_id""",
        (email,),
    )
    return [_row_dict(row) for row in (cursor.fetchall() or [])]


def _resolve_account(conn, identity, requested_vendor_id=None):
    """Resolve a verified Google identity to one pre-registered TapInX account."""
    cursor = conn.cursor()
    cursor.execute(
        """SELECT su.*
             FROM external_auth_identities e
             JOIN system_users su ON LOWER(su.username) = LOWER(e.username)
            WHERE e.provider = ? AND e.provider_subject = ?
              AND (? IS NULL OR su.vendor_id = ?)""",
        (PROVIDER, identity["subject"], requested_vendor_id, requested_vendor_id),
    )
    linked = _row_dict(cursor.fetchone())
    if linked and requested_vendor_id is not None:
        cursor.execute(
            """UPDATE external_auth_identities
                  SET email = ?, last_login_at = ?
                WHERE provider = ? AND provider_subject = ?""",
            (identity["email"], datetime.now(), PROVIDER, identity["subject"]),
        )
        return linked

    email = identity["email"]
    registered = _registered_accounts(cursor, email)
    staff_matches = _find_staff_matches(cursor, email)
    face_matches = _find_face_matches(cursor, conn, email)

    if requested_vendor_id is not None:
        registered = [
            row for row in registered
            if row.get("vendor_id") is not None and int(row["vendor_id"]) == int(requested_vendor_id)
        ]
        staff_matches = [row for row in staff_matches if int(row.get("vendor_id") or 0) == int(requested_vendor_id)]
        face_matches = [row for row in face_matches if int(row.get("vendor_id") or 0) == int(requested_vendor_id)]
        if not registered and not staff_matches and not face_matches:
            raise LookupError("This Google email is not registered for the selected organization.")
    else:
        org_choices = []
        seen_vendors = set()
        for row in registered:
            vid = row.get("vendor_id")
            if vid is not None:
                seen_vendors.add(int(vid))
            org_choices.append({
                "vendor_id": vid,
                "organization": row.get("company_name") or f"Organization {vid}",
                "vertical": row.get("vertical"),
                "role": row.get("role"),
            })
        extra_vids = {
            int(row["vendor_id"])
            for row in (staff_matches + face_matches)
            if row.get("vendor_id") is not None and int(row["vendor_id"]) not in seen_vendors
        }
        if extra_vids:
            ph = ", ".join("?" for _ in extra_vids)
            cursor.execute(f"SELECT id, company_name, vertical FROM vendors WHERE id IN ({ph})", tuple(sorted(extra_vids)))
            vmap = {}
            for vrow in cursor.fetchall() or []:
                vd = _row_dict(vrow, ["id", "company_name", "vertical"])
                vmap[int(vd["id"])] = vd
            for row in staff_matches:
                vid = int(row["vendor_id"]) if row.get("vendor_id") is not None else None
                if vid is not None and vid not in seen_vendors:
                    seen_vendors.add(vid)
                    vinfo = vmap.get(vid, {})
                    org_choices.append({
                        "vendor_id": vid,
                        "organization": vinfo.get("company_name") or f"Organization {vid}",
                        "vertical": vinfo.get("vertical"),
                        "role": row.get("role") or "staff",
                    })
            for row in face_matches:
                vid = int(row["vendor_id"]) if row.get("vendor_id") is not None else None
                if vid is not None and vid not in seen_vendors:
                    seen_vendors.add(vid)
                    vinfo = vmap.get(vid, {})
                    inferred_role = "student" if is_student_profile(row.get("designation"), row.get("custom_data")) else "user"
                    org_choices.append({
                        "vendor_id": vid,
                        "organization": vinfo.get("company_name") or f"Organization {vid}",
                        "vertical": vinfo.get("vertical"),
                        "role": inferred_role,
                    })
        if len(org_choices) > 1:
            raise AccountSelectionRequired(org_choices)

    account = registered[0] if registered else None
    selected_vendor_id = account.get("vendor_id") if account else requested_vendor_id
    if selected_vendor_id is not None:
        staff_matches = [row for row in staff_matches if int(row.get("vendor_id") or 0) == int(selected_vendor_id)]
        face_matches = [row for row in face_matches if int(row.get("vendor_id") or 0) == int(selected_vendor_id)]

    staff_vendor_ids = {int(row["vendor_id"]) for row in staff_matches if row.get("vendor_id") is not None}
    face_vendor_ids = {int(row["vendor_id"]) for row in face_matches if row.get("vendor_id") is not None}
    if len(staff_matches) > 1 or len(face_matches) > 1:
        raise ValueError("This email is assigned to multiple profiles. Contact your administrator.")
    if staff_matches and face_matches:
        raise ValueError(
            "This email is assigned to both a student and a staff profile. "
            "Use separate institutional email addresses."
        )
    if staff_vendor_ids and face_vendor_ids and staff_vendor_ids != face_vendor_ids:
        raise ValueError("This email is assigned across multiple institutions. Contact support.")

    if account:
        account_vendor_id = account.get("vendor_id")
        matching_vendor_ids = staff_vendor_ids | face_vendor_ids
        if matching_vendor_ids and (
            account_vendor_id is None or int(account_vendor_id) not in matching_vendor_ids
        ):
            raise ValueError("This Google email does not match the registered institution account.")
        account_role = str(account.get("role") or "").lower()
        if staff_matches and account_role in {"student", "user", "faculty"}:
            raise ValueError(
                "This email is already used by a non-staff login. Contact your administrator."
            )
        if face_matches and account_role not in {"student", "user", "faculty"}:
            raise ValueError(
                "This email is already used by a staff or administrator login. "
                "Contact your administrator."
            )
    elif staff_matches:
        staff = staff_matches[0]
        acquire_vendor_mutation_locks(conn, [staff["vendor_id"]])
        assert_capacity(conn, staff["vendor_id"], "staff_users")
        account_key = tenant_username(conn, staff["vendor_id"], email)
        if supports_login_email(conn):
            cursor.execute(
                """INSERT INTO system_users
                       (username, login_email, password, password_plain, role, vendor_id, person_id,
                        has_set_password, force_password_change)
                   VALUES (?, ?, ?, NULL, 'staff', ?, NULL, 1, 0)""",
                (account_key, email, hash_password(secrets.token_urlsafe(48)), staff["vendor_id"]),
            )
        else:
            cursor.execute(
                """INSERT INTO system_users
                       (username, password, password_plain, role, vendor_id, person_id,
                        has_set_password, force_password_change)
                   VALUES (?, ?, NULL, 'staff', ?, NULL, 1, 0)""",
                (account_key, hash_password(secrets.token_urlsafe(48)), staff["vendor_id"]),
            )
        cursor.execute("SELECT * FROM system_users WHERE LOWER(username) = LOWER(?) LIMIT 1", (account_key,))
        account = _row_dict(cursor.fetchone())
    elif face_matches:
        face = face_matches[0]
        role = "student" if is_student_profile(face.get("designation"), face.get("custom_data")) else "user"
        account_key = tenant_username(conn, face["vendor_id"], email)
        has_le = supports_login_email(conn)
        if role == "student":
            if has_le:
                cursor.execute(
                    """INSERT INTO system_users
                           (username, login_email, password, password_plain, role, vendor_id, person_id,
                            has_set_password, force_password_change)
                       VALUES (?, ?, NULL, NULL, ?, ?, ?, 0, 0)""",
                    (account_key, email, role, face["vendor_id"], face["id"]),
                )
            else:
                cursor.execute(
                    """INSERT INTO system_users
                           (username, password, password_plain, role, vendor_id, person_id,
                            has_set_password, force_password_change)
                       VALUES (?, NULL, NULL, ?, ?, ?, 0, 0)""",
                    (account_key, role, face["vendor_id"], face["id"]),
                )
        else:
            if has_le:
                cursor.execute(
                    """INSERT INTO system_users
                           (username, login_email, password, password_plain, role, vendor_id, person_id,
                            has_set_password, force_password_change)
                       VALUES (?, ?, ?, NULL, ?, ?, ?, 1, 0)""",
                    (
                        account_key,
                        email,
                        hash_password(secrets.token_urlsafe(48)),
                        role,
                        face["vendor_id"],
                        face["id"],
                    ),
                )
            else:
                cursor.execute(
                    """INSERT INTO system_users
                           (username, password, password_plain, role, vendor_id, person_id,
                            has_set_password, force_password_change)
                       VALUES (?, ?, NULL, ?, ?, ?, 1, 0)""",
                    (
                        account_key,
                        hash_password(secrets.token_urlsafe(48)),
                        role,
                        face["vendor_id"],
                        face["id"],
                    ),
                )
        cursor.execute("SELECT * FROM system_users WHERE LOWER(username) = LOWER(?) LIMIT 1", (account_key,))
        account = _row_dict(cursor.fetchone())
    else:
        raise LookupError(
            "This Google email is not registered in TapInX. Contact your institution administrator."
        )

    if not account or account.get("role") == "super_admin":
        raise ValueError("This account cannot use Google sign-in here.")

    cursor.execute(
        """SELECT provider_subject FROM external_auth_identities
            WHERE provider = ? AND LOWER(username) = LOWER(?) AND vendor_id = ?""",
        (PROVIDER, account["username"], account.get("vendor_id")),
    )
    existing_link = cursor.fetchone()
    if existing_link:
        existing_subject = existing_link[0] if not hasattr(existing_link, "keys") else existing_link["provider_subject"]
        if str(existing_subject) != identity["subject"]:
            raise ValueError("This TapInX account is linked to another Google account.")
    else:
        cursor.execute(
            "SELECT 1 FROM external_auth_identities WHERE provider = ? AND provider_subject = ?",
            (PROVIDER, identity["subject"]),
        )
        subject_already_linked = bool(cursor.fetchone())
    if not existing_link and not subject_already_linked:
        cursor.execute(
            """INSERT INTO external_auth_identities
                   (provider, provider_subject, username, vendor_id, email, last_login_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                PROVIDER,
                identity["subject"],
                account["username"],
                account.get("vendor_id"),
                email,
                datetime.now(),
            ),
        )
    return account


def _subscription_features(cursor, vendor_id):
    cursor.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
    row = cursor.fetchone()
    raw = None if not row else (row["features"] if hasattr(row, "keys") else row[0])
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw or "[]")
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _staff_session(cursor, account, identity_email, features):
    # A vendor administrator signs in as themselves, even if their email also
    # appears on an approver profile. Staff accounts keep their scoped session.
    if account.get("role") in {"student", "user", "faculty", "vendor_admin", "admin", "owner", "super_admin"}:
        return None
    cursor.execute(
        """SELECT id, name, email, role, department, navbar_items
             FROM leave_staff
            WHERE vendor_id = ? AND LOWER(TRIM(email)) IN (LOWER(TRIM(?)), LOWER(TRIM(?)))""",
        (account["vendor_id"], account["username"], identity_email),
    )
    rows = cursor.fetchall() or []
    if not rows:
        if account.get("role") == "staff":
            raise ValueError("The linked staff profile no longer exists.")
        return None
    if len(rows) > 1:
        raise ValueError("Multiple staff profiles use this email. Contact your administrator.")
    staff = _row_dict(rows[0], ["id", "name", "email", "role", "department", "navbar_items"])
    staff["navbar_items"] = load_staff_nav_items_for_features(staff.get("navbar_items"), features)
    if not staff["navbar_items"]:
        if account.get("role") == "staff":
            raise ValueError("No enabled web modules are assigned to this staff account.")
        return None
    staff["access_token"] = generate_token_with_claims(
        f"leave_staff_{staff['id']}",
        "leave_staff",
        {
            "vendor_id": account["vendor_id"],
            "staff_id": staff["id"],
            "staff_role": staff["role"],
            "department": staff.get("department"),
        },
        platform="web",
    )
    return staff


@firebase_auth_bp.route("/auth/google", methods=["POST"])
@rate_limit(key_func=lambda: f"google-login:{get_client_ip()}", limit=30, window=60)
def google_login():
    started = time.perf_counter()
    payload = request.get_json(silent=True) or {}
    device_id = str(payload.get("device_id") or "").strip()[:255]
    if not device_id:
        return jsonify({"error": "Browser device identifier is required"}), 400

    try:
        identity = verify_google_firebase_token(payload.get("id_token"))
    except FirebaseAuthConfigurationError:
        logger.exception("Firebase Authentication is not configured")
        return jsonify({"error": "Google sign-in is temporarily unavailable"}), 503
    except FirebaseAuthTokenError as exc:
        return jsonify({"error": str(exc)}), 401

    conn = get_db_connection()
    try:
        try:
            if not getattr(conn, "_is_pg", False):
                conn.row_factory = sqlite3.Row
        except Exception:
            pass
        cursor = conn.cursor()
        try:
            requested_vendor_id = payload.get("vendor_id")
            if requested_vendor_id not in (None, ""):
                try:
                    requested_vendor_id = int(requested_vendor_id)
                except (TypeError, ValueError):
                    return jsonify({"error": "Invalid organization selection"}), 400
            else:
                requested_vendor_id = None
            account = _resolve_account(conn, identity, requested_vendor_id=requested_vendor_id)
        except AccountSelectionRequired as exc:
            conn.rollback()
            return jsonify({
                "error": str(exc),
                "code": "ACCOUNT_SELECTION_REQUIRED",
                "accounts": exc.accounts,
            }), 409
        except LookupError as exc:
            conn.rollback()
            return jsonify({"error": str(exc), "code": "GOOGLE_ACCOUNT_NOT_REGISTERED"}), 403
        except ValueError as exc:
            conn.rollback()
            return jsonify({"error": str(exc), "code": "GOOGLE_ACCOUNT_CONFLICT"}), 409
        except SubscriptionCapacityError as exc:
            conn.rollback()
            return jsonify({"error": str(exc), "code": exc.code, "resource": exc.resource}), exc.status

        vendor_id = account.get("vendor_id")
        if not vendor_id:
            conn.rollback()
            return jsonify({"error": "This account has no institution assigned"}), 403

        web_auth_mode = get_vendor_web_auth_mode(conn, vendor_id)
        if not allows_google_sso_for_role(web_auth_mode, account.get("role")):
            conn.rollback()
            return jsonify({
                "error": "Google SSO is disabled for this institution.",
                "code": "GOOGLE_SSO_DISABLED",
            }), 403

        allowed, reason = check_vendor_status(vendor_id)
        if not allowed:
            conn.rollback()
            return jsonify({"error": f"Access Denied: {reason}"}), 403

        vendor_columns = get_table_columns(conn, "vendors")
        vertical_select = "vertical" if "vertical" in vendor_columns else "NULL AS vertical"
        cursor.execute(
            f"SELECT web_login_enabled, {vertical_select} FROM vendors WHERE id = ?",
            (vendor_id,),
        )
        vendor = cursor.fetchone()
        web_login_enabled = (vendor[0] if not hasattr(vendor, "keys") else vendor["web_login_enabled"]) if vendor else 0
        vertical = (vendor[1] if not hasattr(vendor, "keys") else vendor["vertical"]) if vendor else None
        if int(web_login_enabled or 0) != 1:
            conn.rollback()
            return jsonify({"error": "Web login is disabled for this institution"}), 403

        if account.get("person_id"):
            face_columns = get_table_columns(conn, "faces")
            lifecycle_select = [
                "student_status" if "student_status" in face_columns else "'active' AS student_status",
                "login_enabled" if "login_enabled" in face_columns else "1 AS login_enabled",
            ]
            cursor.execute(
                f"SELECT {', '.join(lifecycle_select)} FROM faces WHERE id = ? AND vendor_id = ?",
                (account["person_id"], vendor_id),
            )
            profile = cursor.fetchone()
            if not profile:
                conn.rollback()
                return jsonify({"error": "The linked student profile no longer exists"}), 403
            student_status = str(profile[0] or "active").lower()
            login_enabled = profile[1] if profile[1] is not None else 1
            if student_status in {"graduated", "left_college", "suspended"} or int(login_enabled) != 1:
                conn.rollback()
                return jsonify({"error": "This account is deactivated. Contact your institution."}), 403

        features = _subscription_features(cursor, vendor_id)
        try:
            staff = _staff_session(cursor, account, identity["email"], features)
        except ValueError as exc:
            conn.rollback()
            return jsonify({"error": str(exc), "code": "GOOGLE_STAFF_CONFLICT"}), 409

        token = generate_token(account["username"], account["role"], vendor_id, platform="web")
        cursor.execute(
            "DELETE FROM active_sessions WHERE platform = 'web' AND device_id = ?",
            (device_id,),
        )
        if account.get("role") == "faculty":
            cursor.execute("DELETE FROM active_sessions WHERE username = ?", (account["username"],))
        cursor.execute(
            """INSERT INTO active_sessions
                   (token, username, vendor_id, device_id, platform, last_active)
               VALUES (?, ?, ?, ?, 'web', ?)""",
            (token, account["username"], vendor_id, device_id, datetime.now()),
        )
        conn.commit()

        response = make_response(jsonify({
            "status": "success",
            "username": account.get("login_email") or account["username"],
            "role": account["role"],
            "vendor_id": vendor_id,
            "person_id": account.get("person_id"),
            "staff_session": staff,
            "redirect_url": _web_redirect_for_account(
                account.get("role"), vertical, features, staff=staff,
            ),
        }))
        response.set_cookie(
            "token",
            token,
            httponly=True,
            secure=os.environ.get("PROTOCOL", "http").lower() == "https",
            samesite="Lax",
            max_age=WEB_TOKEN_TTL,
            path="/",
        )
        response.headers["Server-Timing"] = f"google-login;dur={(time.perf_counter() - started) * 1000:.1f}"
        logger.info(
            "Google login completed username=%s vendor_id=%s role=%s",
            account["username"], vendor_id, account["role"],
        )
        return response
    except Exception:
        conn.rollback()
        logger.exception("Google login failed after token verification")
        return jsonify({"error": "Unable to complete Google sign-in"}), 500
    finally:
        conn.close()
