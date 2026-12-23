"""Vendor-scoped authentication policy for the web application."""

from db_factory import get_table_columns


WEB_AUTH_SSO_ONLY = "sso_only"
WEB_AUTH_PASSWORD_ONLY = "password_only"
WEB_AUTH_BOTH = "both"

WEB_AUTH_MODES = frozenset({
    WEB_AUTH_SSO_ONLY,
    WEB_AUTH_PASSWORD_ONLY,
    WEB_AUTH_BOTH,
})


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


def get_vendor_web_auth_mode(conn, vendor_id):
    """Read a vendor policy, preserving legacy behavior before the migration runs."""
    if vendor_id is None:
        return WEB_AUTH_BOTH
    try:
        if "web_auth_mode" not in get_table_columns(conn, "vendors"):
            return WEB_AUTH_BOTH
        cursor = conn.cursor()
        cursor.execute("SELECT web_auth_mode FROM vendors WHERE id = ?", (vendor_id,))
        row = cursor.fetchone()
        if not row:
            return WEB_AUTH_BOTH
        value = row["web_auth_mode"] if hasattr(row, "keys") else row[0]
        return normalize_web_auth_mode(value)
    except ValueError:
        # A malformed legacy value must fail safely without locking out the
        # institution. Super Admin will overwrite it on the next save.
        return WEB_AUTH_BOTH
    except Exception:
        return WEB_AUTH_BOTH
