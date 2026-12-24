import sqlite3

import pytest

from services.vendor_web_auth_policy_service import (
    WEB_AUTH_BOTH,
    WEB_AUTH_PASSWORD_ONLY,
    WEB_AUTH_SSO_ONLY,
    allows_google_sso,
    allows_google_sso_for_role,
    allows_password_auth,
    allows_password_auth_for_role,
    get_vendor_web_auth_mode,
    normalize_web_auth_mode,
    web_auth_policy_applies_to_role,
)


@pytest.mark.parametrize(
    ("mode", "google_allowed", "password_allowed"),
    [
        (WEB_AUTH_SSO_ONLY, True, False),
        (WEB_AUTH_PASSWORD_ONLY, False, True),
        (WEB_AUTH_BOTH, True, True),
    ],
)
def test_vendor_web_auth_mode_matrix(mode, google_allowed, password_allowed):
    assert allows_google_sso(mode) is google_allowed
    assert allows_password_auth(mode) is password_allowed


def test_vendor_web_auth_mode_rejects_unknown_values():
    with pytest.raises(ValueError):
        normalize_web_auth_mode("unrestricted")


@pytest.mark.parametrize("role", ["student", "faculty", "year_admin", "branch_admin", "staff"])
def test_academic_and_staff_roles_are_not_restricted_by_admin_web_policy(role):
    assert not web_auth_policy_applies_to_role(role)
    assert allows_google_sso_for_role(WEB_AUTH_PASSWORD_ONLY, role)
    assert allows_password_auth_for_role(WEB_AUTH_SSO_ONLY, role)


@pytest.mark.parametrize("role", ["vendor_admin", "admin", "owner"])
def test_administrator_roles_follow_vendor_web_policy(role):
    assert web_auth_policy_applies_to_role(role)
    assert not allows_google_sso_for_role(WEB_AUTH_PASSWORD_ONLY, role)
    assert not allows_password_auth_for_role(WEB_AUTH_SSO_ONLY, role)


def test_legacy_vendor_schema_defaults_to_both():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE vendors (id INTEGER PRIMARY KEY, company_name TEXT)")
    conn.execute("INSERT INTO vendors VALUES (1, 'Legacy Institution')")

    assert get_vendor_web_auth_mode(conn, 1) == WEB_AUTH_BOTH


def test_vendor_web_auth_mode_is_loaded_from_database():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE vendors (id INTEGER PRIMARY KEY, web_auth_mode TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO vendors VALUES (1, ?)", (WEB_AUTH_PASSWORD_ONLY,))

    assert get_vendor_web_auth_mode(conn, 1) == WEB_AUTH_PASSWORD_ONLY


def test_invalid_stored_policy_does_not_fail_open():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE vendors (id INTEGER PRIMARY KEY, web_auth_mode TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO vendors VALUES (1, 'unrestricted')")

    with pytest.raises(ValueError):
        get_vendor_web_auth_mode(conn, 1)
