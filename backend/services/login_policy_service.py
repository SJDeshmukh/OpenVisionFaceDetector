WEB_PASSWORD_ADMIN_ROLES = frozenset({
    "super_admin",
    "vendor_admin",
    "admin",
    "owner",
})

PASSWORDLESS_WEB_ROLES = frozenset({
    "student",
    "faculty",
    "year_admin",
    "branch_admin",
})


def uses_passwordless_web_login(role, platform):
    """Return whether this account must use Google or an emailed one-time code."""
    normalized_platform = str(platform or "web").strip().lower()
    normalized_role = str(role or "").strip().lower()
    return normalized_platform == "web" and normalized_role in PASSWORDLESS_WEB_ROLES


def can_use_password_login(role, platform):
    """Keep legacy mobile/kiosk credentials while limiting web passwords to admins."""
    normalized_platform = str(platform or "web").strip().lower()
    normalized_role = str(role or "").strip().lower()
    return normalized_platform != "web" or normalized_role in WEB_PASSWORD_ADMIN_ROLES
