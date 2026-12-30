import sqlite3
import sys
import types

import pytest

from services import firebase_auth_service


def _redirect_for(role, vertical, features, staff=None):
    pytest.importorskip("flask")
    from routes.firebase_auth import _web_redirect_for_account

    return _web_redirect_for_account(role, vertical, features, staff=staff)


def _resolve_account(conn, identity):
    pytest.importorskip("flask")
    from routes.firebase_auth import _resolve_account as resolver

    return resolver(conn, identity)


def _firebase_module(decoded):
    module = types.ModuleType("firebase_admin")
    module.auth = types.SimpleNamespace(
        verify_id_token=lambda token, app=None, check_revoked=False: decoded,
    )
    return module


def test_google_token_requires_verified_google_provider(monkeypatch):
    decoded = {
        "uid": "google-subject-1",
        "email": "Student@Example.com",
        "email_verified": True,
        "firebase": {"sign_in_provider": "google.com"},
    }
    monkeypatch.setitem(sys.modules, "firebase_admin", _firebase_module(decoded))
    monkeypatch.setattr(firebase_auth_service, "_firebase_app", lambda: object())

    identity = firebase_auth_service.verify_google_firebase_token("valid-token")

    assert identity == {
        "subject": "google-subject-1",
        "email": "student@example.com",
        "name": "",
        "picture": "",
    }


@pytest.mark.parametrize(
    "provider,verified",
    [("password", True), ("google.com", False)],
)
def test_google_token_rejects_wrong_provider_or_unverified_email(monkeypatch, provider, verified):
    decoded = {
        "uid": "subject",
        "email": "person@example.com",
        "email_verified": verified,
        "firebase": {"sign_in_provider": provider},
    }
    monkeypatch.setitem(sys.modules, "firebase_admin", _firebase_module(decoded))
    monkeypatch.setattr(firebase_auth_service, "_firebase_app", lambda: object())

    with pytest.raises(firebase_auth_service.FirebaseAuthTokenError):
        firebase_auth_service.verify_google_firebase_token("valid-token")


def test_google_token_uses_public_certificates_without_admin_credentials(monkeypatch):
    decoded = {
        "sub": "google-subject-2",
        "email": "resident@example.com",
        "email_verified": True,
        "firebase": {"sign_in_provider": "google.com"},
    }
    monkeypatch.setitem(sys.modules, "firebase_admin", _firebase_module(decoded))
    monkeypatch.setattr(
        firebase_auth_service,
        "_firebase_app",
        lambda: (_ for _ in ()).throw(
            firebase_auth_service.FirebaseAuthConfigurationError("missing key")
        ),
    )
    monkeypatch.setattr(
        firebase_auth_service,
        "_verify_with_public_certificates",
        lambda token: decoded,
    )

    identity = firebase_auth_service.verify_google_firebase_token("valid-token")

    assert identity["subject"] == "google-subject-2"
    assert identity["email"] == "resident@example.com"


def test_public_certificate_claims_require_firebase_issuer_and_auth_time():
    valid = {
        "iss": "https://securetoken.google.com/tapinx-e6718",
        "sub": "firebase-user-1",
        "auth_time": 1_700_000_000,
    }
    firebase_auth_service._validate_public_certificate_claims(
        valid,
        "tapinx-e6718",
        now=1_700_000_010,
    )

    invalid_issuer = {**valid, "iss": "https://securetoken.google.com/other-project"}
    with pytest.raises(firebase_auth_service.FirebaseAuthTokenError, match="issuer"):
        firebase_auth_service._validate_public_certificate_claims(
            invalid_issuer,
            "tapinx-e6718",
            now=1_700_000_010,
        )

    future_auth = {**valid, "auth_time": 1_700_000_100}
    with pytest.raises(firebase_auth_service.FirebaseAuthTokenError, match="not active"):
        firebase_auth_service._validate_public_certificate_claims(
            future_auth,
            "tapinx-e6718",
            now=1_700_000_010,
        )


@pytest.mark.parametrize("subject", ["", "x" * 129])
def test_public_certificate_claims_reject_invalid_subject(subject):
    with pytest.raises(firebase_auth_service.FirebaseAuthTokenError, match="identifier"):
        firebase_auth_service._validate_public_certificate_claims(
            {
                "iss": "https://securetoken.google.com/tapinx-e6718",
                "sub": subject,
                "auth_time": 1_700_000_000,
            },
            "tapinx-e6718",
            now=1_700_000_010,
        )


def test_public_certificate_verifier_pins_project_audience(monkeypatch):
    calls = {}

    class FakeGoogleIdToken:
        @staticmethod
        def verify_firebase_token(token, request, **kwargs):
            calls.update({"token": token, "request": request, **kwargs})
            return {
                "iss": "https://securetoken.google.com/tapinx-e6718",
                "sub": "firebase-user-2",
                "auth_time": 1,
                "email": "resident@example.com",
                "email_verified": True,
                "firebase": {"sign_in_provider": "google.com"},
            }

    google_module = types.ModuleType("google")
    oauth2_module = types.ModuleType("google.oauth2")
    oauth2_module.id_token = FakeGoogleIdToken
    google_module.oauth2 = oauth2_module
    monkeypatch.setitem(sys.modules, "google", google_module)
    monkeypatch.setitem(sys.modules, "google.oauth2", oauth2_module)
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "tapinx-e6718")
    monkeypatch.setattr(firebase_auth_service, "_public_certificate_request", lambda: "request")

    decoded = firebase_auth_service._verify_with_public_certificates("signed-token")

    assert decoded["sub"] == "firebase-user-2"
    assert calls == {
        "token": "signed-token",
        "request": "request",
        "audience": "tapinx-e6718",
        "clock_skew_in_seconds": 60,
    }


def _account_database():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE system_users (
            username TEXT PRIMARY KEY,
            password TEXT,
            password_plain TEXT,
            role TEXT,
            vendor_id INTEGER,
            person_id INTEGER,
            has_set_password INTEGER DEFAULT 0,
            force_password_change INTEGER DEFAULT 0
        );
        CREATE TABLE external_auth_identities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            provider_subject TEXT NOT NULL,
            username TEXT NOT NULL,
            vendor_id INTEGER,
            email TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(provider, provider_subject),
            UNIQUE(provider, username)
        );
        CREATE TABLE leave_staff (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER,
            name TEXT,
            email TEXT,
            role TEXT,
            department TEXT,
            navbar_items TEXT
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY,
            name TEXT,
            vendor_id INTEGER,
            custom_data TEXT,
            designation TEXT,
            student_status TEXT DEFAULT 'active',
            login_enabled INTEGER DEFAULT 1
        );
        """
    )
    return conn


def test_registered_leave_staff_gets_linked_staff_account():
    conn = _account_database()
    conn.execute(
        "INSERT INTO leave_staff VALUES (4, 8, 'Rector', 'rector@example.com', 'rector', NULL, '[\"leave_management\"]')"
    )

    account = _resolve_account(
        conn,
        {"subject": "google-staff-4", "email": "rector@example.com"},
    )

    assert account["role"] == "staff"
    assert account["vendor_id"] == 8
    link = conn.execute(
        "SELECT provider_subject, username FROM external_auth_identities"
    ).fetchone()
    assert tuple(link) == ("google-staff-4", "rector@example.com")


def test_registered_resident_gets_linked_student_account():
    conn = _account_database()
    conn.execute(
        """INSERT INTO faces
               (id, name, vendor_id, custom_data, designation, student_status, login_enabled)
             VALUES (20, 'Aditi', 8, '{"student_email":"aditi@example.com","person_type":"student"}',
                     'Student', 'active', 1)"""
    )

    account = _resolve_account(
        conn,
        {"subject": "google-student-20", "email": "aditi@example.com"},
    )

    assert account["role"] == "student"
    assert account["person_id"] == 20


def test_unknown_google_email_is_not_auto_registered():
    conn = _account_database()

    with pytest.raises(LookupError, match="not registered"):
        _resolve_account(
            conn,
            {"subject": "unknown-subject", "email": "unknown@example.com"},
        )


def test_tuition_student_redirects_to_own_attendance_without_leave_management():
    assert _redirect_for(
        "student", "tuition_bulk_attendance", ["parent_login", "bulk_image_attendance"],
    ) == "/attendance"


def test_tuition_faculty_redirects_to_bulk_attendance():
    assert _redirect_for(
        "faculty", "tuition_bulk_attendance", ["bulk_image_attendance"],
    ) == "/bulk-image-attendance"


def test_non_tuition_student_uses_leave_only_when_feature_is_enabled():
    assert _redirect_for("student", "school", ["parent_login"]) == "/attendance"
    assert _redirect_for("student", "school", ["leave_management"]) == "/leave-management"


def test_staff_session_does_not_land_on_disabled_leave_management():
    staff = {"navbar_items": ["dashboard"]}
    assert _redirect_for("admin", "hostel", ["parent_login"], staff=staff) == "/dashboard"


@pytest.mark.parametrize("role", ["vendor_admin", "admin", "owner", "super_admin"])
def test_google_vendor_admin_is_not_automatically_switched_to_staff(role):
    from routes.firebase_auth import _staff_session

    class NoStaffLookup:
        def execute(self, *args):
            pytest.fail("An administrator should not be switched to a staff session")

    assert _staff_session(NoStaffLookup(), {"role": role}, "admin@example.com", ["leave_management"]) is None


def test_google_staff_keeps_scoped_staff_session(monkeypatch):
    from routes import firebase_auth

    class StaffLookup:
        def execute(self, query, params):
            assert params[0] == 8

        def fetchall(self):
            return [(4, "Staff member", "staff@example.com", "warden", "CSE", '["leave_management"]')]

    monkeypatch.setattr(firebase_auth, "load_staff_nav_items_for_features", lambda items, features: ["leave_management"])
    monkeypatch.setattr(firebase_auth, "generate_token_with_claims", lambda *args, **kwargs: "staff-token")
    staff = firebase_auth._staff_session(StaffLookup(), {"role": "staff", "vendor_id": 8, "username": "staff@example.com"}, "staff@example.com", ["leave_management"])
    assert staff["role"] == "warden"
    assert staff["department"] == "CSE"
    assert staff["access_token"] == "staff-token"
