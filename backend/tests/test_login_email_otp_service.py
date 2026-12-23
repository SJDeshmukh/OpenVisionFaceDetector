import sqlite3

import pytest

from services.login_email_otp_service import (
    EmailOtpCooldownError,
    EmailOtpError,
    OTP_TTL_MINUTES,
    create_email_otp,
    requires_email_otp,
    verify_email_otp,
)


@pytest.fixture()
def otp_db(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-login-email-otp-secret")
    connection = sqlite3.connect(":memory:")
    yield connection
    connection.close()


def test_expected_web_roles_require_email_otp():
    for role in ("student", "faculty", "year_admin", "branch_admin"):
        assert requires_email_otp(role, "web") is True
    for role in ("vendor_admin", "admin", "owner"):
        assert requires_email_otp(role, "web") is False
    assert requires_email_otp("super_admin", "web") is False
    assert requires_email_otp("parent", "web") is False
    assert requires_email_otp("faculty", "mobile") is False
    assert OTP_TTL_MINUTES == 5


def test_code_is_single_use_and_bound_to_browser(otp_db):
    challenge_id, code = create_email_otp(
        otp_db, "faculty@example.edu", 7, "browser-one"
    )
    stored = otp_db.execute(
        "SELECT code_hash FROM login_email_challenges WHERE id = ?", (challenge_id,)
    ).fetchone()[0]
    assert stored != code

    with pytest.raises(EmailOtpError, match="invalid or has expired"):
        verify_email_otp(
            otp_db, challenge_id, code, "faculty@example.edu", 7, "browser-two"
        )

    assert verify_email_otp(
        otp_db, challenge_id, code, "faculty@example.edu", 7, "browser-one"
    ) is True
    with pytest.raises(EmailOtpError, match="invalid or has expired"):
        verify_email_otp(
            otp_db, challenge_id, code, "faculty@example.edu", 7, "browser-one"
        )


def test_incorrect_codes_have_limited_attempts(otp_db):
    challenge_id, _code = create_email_otp(
        otp_db, "student@example.edu", 8, "student-browser"
    )
    for remaining in (4, 3, 2, 1):
        with pytest.raises(EmailOtpError, match=f"{remaining} attempt"):
            verify_email_otp(
                otp_db, challenge_id, "000000", "student@example.edu", 8, "student-browser"
            )
    with pytest.raises(EmailOtpError, match="Too many incorrect attempts"):
        verify_email_otp(
            otp_db, challenge_id, "000000", "student@example.edu", 8, "student-browser"
        )


def test_expired_code_cannot_be_used(otp_db):
    challenge_id, code = create_email_otp(
        otp_db, "year-admin@example.edu", 10, "year-admin-browser"
    )
    otp_db.execute(
        "UPDATE login_email_challenges SET expires_at = ? WHERE id = ?",
        ("2000-01-01 00:00:00", challenge_id),
    )
    otp_db.commit()

    with pytest.raises(EmailOtpError, match="invalid or has expired"):
        verify_email_otp(
            otp_db,
            challenge_id,
            code,
            "year-admin@example.edu",
            10,
            "year-admin-browser",
        )


def test_repeat_request_reuses_recent_challenge_without_sending_another_code(otp_db):
    challenge_id, _code = create_email_otp(
        otp_db, "admin@example.edu", 9, "admin-browser"
    )
    with pytest.raises(EmailOtpCooldownError) as caught:
        create_email_otp(otp_db, "admin@example.edu", 9, "admin-browser")
    assert caught.value.challenge_id == challenge_id
    assert caught.value.retry_after > 0

