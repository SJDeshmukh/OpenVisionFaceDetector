import sqlite3

import pytest

from services.vendor_web_auth_policy_service import (
    WEB_AUTH_BOTH,
    WEB_AUTH_PASSWORD_ONLY,
    WEB_AUTH_SSO_ONLY,
    allows_google_sso,
    allows_password_auth,
    get_vendor_web_auth_mode,
    normalize_web_auth_mode,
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
