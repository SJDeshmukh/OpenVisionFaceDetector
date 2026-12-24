"""Vendor-scoped authentication policy for the web application."""


WEB_AUTH_SSO_ONLY = "sso_only"
WEB_AUTH_PASSWORD_ONLY = "password_only"
WEB_AUTH_BOTH = "both"

WEB_AUTH_MODES = frozenset({
    WEB_AUTH_SSO_ONLY,
    WEB_AUTH_PASSWORD_ONLY,
    WEB_AUTH_BOTH,
})

# This vendor setting configures the institution's administrative web portal.
# Academic identities remain passwordless and always retain Google plus the
# short-lived email-code recovery flow. Parent and mobile/kiosk authentication
# are implemented by separate endpoints and policies.
WEB_AUTH_POLICY_ROLES = frozenset({"vendor_admin", "admin", "owner"})


def normalize_web_auth_mode(value, *, default=WEB_AUTH_BOTH):
    """Return a supported policy value or raise for an invalid explicit value."""
    normalized = str(value or "").strip().lower()
    if not normalized:
        return default
    if normalized not in WEB_AUTH_MODES:
        raise ValueError("Web authentication mode must be SSO only, password only, or both")
    return normalized


def allows_google_sso(mode):
    return normalize_web_auth_mode(mode) in {WEB_AUTH_SSO_ONLY, WEB_AUTH_BOTH}


def allows_password_auth(mode):
    return normalize_web_auth_mode(mode) in {WEB_AUTH_PASSWORD_ONLY, WEB_AUTH_BOTH}


def web_auth_policy_applies_to_role(role):
    return str(role or "").strip().lower() in WEB_AUTH_POLICY_ROLES


def allows_google_sso_for_role(mode, role):
    return not web_auth_policy_applies_to_role(role) or allows_google_sso(mode)


def allows_password_auth_for_role(mode, role):
    return not web_auth_policy_applies_to_role(role) or allows_password_auth(mode)


def get_vendor_web_auth_mode(conn, vendor_id):
    """Read a vendor policy, preserving legacy behavior before the migration runs."""
    from db_factory import get_table_columns

    if vendor_id is None:
        return WEB_AUTH_BOTH
    if "web_auth_mode" not in get_table_columns(conn, "vendors"):
        return WEB_AUTH_BOTH
    cursor = conn.cursor()
    cursor.execute("SELECT web_auth_mode FROM vendors WHERE id = ?", (vendor_id,))
    row = cursor.fetchone()
    if not row:
        return WEB_AUTH_BOTH
    value = row["web_auth_mode"] if hasattr(row, "keys") else row[0]
    return normalize_web_auth_mode(value)
