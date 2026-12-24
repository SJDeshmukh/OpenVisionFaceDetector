"""Tenant-scoped login identities backed by legacy ``system_users`` rows.

``system_users.username`` is referenced by many academic tables and historically
served as both a primary key and an email address.  ``login_email`` separates
those concerns: username remains an opaque, globally unique account key while
the email is unique only inside a vendor.
"""

import hashlib

from services.login_identity_service import normalize_login_email


def supports_login_email(conn):
    cursor = conn.cursor()
    try:
        if getattr(conn, "_is_pg", False):
            cursor.execute(
                """SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'system_users'
                      AND column_name = 'login_email'"""
            )
            return bool(cursor.fetchone())
        cursor.execute("PRAGMA table_info(system_users)")
        return any(str(row[1]).lower() == "login_email" for row in (cursor.fetchall() or []))
    except Exception:
        return False


def account_email_sql(alias="system_users"):
    prefix = f"{alias}." if alias else ""
    return f"COALESCE(NULLIF({prefix}login_email, ''), {prefix}username)"


def tenant_username(conn, vendor_id, email):
    """Allocate a stable account key without exposing another tenant's record."""
    normalized = normalize_login_email(email)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM system_users WHERE LOWER(username) = LOWER(?)", (normalized,))
    if not cursor.fetchone():
        return normalized

    digest = hashlib.sha256(f"{int(vendor_id)}\0{normalized}".encode("utf-8")).hexdigest()[:24]
    base = f"tenant:{int(vendor_id)}:{digest}"
    candidate = base
    suffix = 1
    while True:
        cursor.execute("SELECT 1 FROM system_users WHERE username = ?", (candidate,))
        if not cursor.fetchone():
            return candidate
        suffix += 1
        candidate = f"{base}:{suffix}"


def find_tenant_account_key(conn, vendor_id, email_or_key, role=None):
    """Resolve a public email or internal key inside exactly one tenant."""
    value = str(email_or_key or "").strip()
    params = [vendor_id, value, value]
    role_sql = ""
    if role:
        role_sql = " AND LOWER(role) = LOWER(?)"
        params.append(role)
    cursor = conn.cursor()
    if supports_login_email(conn):
        cursor.execute(
            f"""SELECT username FROM system_users
                 WHERE vendor_id = ?
                   AND (LOWER(username) = LOWER(?)
                        OR LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?))
                   {role_sql}
                 LIMIT 1""",
            tuple(params),
        )
    else:
        legacy_params = [vendor_id, value]
        if role:
            legacy_params.append(role)
        cursor.execute(
            f"SELECT username FROM system_users WHERE vendor_id = ? AND LOWER(username) = LOWER(?) {role_sql} LIMIT 1",
            tuple(legacy_params),
        )
    row = cursor.fetchone()
    if not row:
        return None
    return str(row["username"] if hasattr(row, "keys") else row[0])


def tenant_email_exists(conn, vendor_id, email, exclude_username=None):
    params = [vendor_id, normalize_login_email(email)]
    exclude_sql = ""
    if exclude_username:
        exclude_sql = " AND LOWER(username) <> LOWER(?)"
        params.append(exclude_username)
    cursor = conn.cursor()
    email_expr = "COALESCE(NULLIF(login_email, ''), username)" if supports_login_email(conn) else "username"
    cursor.execute(
        f"""SELECT 1 FROM system_users
             WHERE vendor_id = ? AND LOWER({email_expr}) = LOWER(?)
               {exclude_sql} LIMIT 1""",
        tuple(params),
    )
    return bool(cursor.fetchone())


def public_login_email(row):
    if not row:
        return ""
    getter = row.get if hasattr(row, "get") else None
    if getter:
        return str(getter("login_email") or getter("username") or "")
    return ""
