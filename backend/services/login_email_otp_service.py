"""Password-login email verification challenges.

The password remains the first factor.  This module creates a short-lived,
single-use email code that must be verified before a web session is issued.
Only a keyed digest is persisted; the six-digit code is never stored.
"""

import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone


EMAIL_OTP_ROLES = frozenset({
    "student",
    "faculty",
    "year_admin",
    "branch_admin",
})
OTP_TTL_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SECONDS = 60


class EmailOtpError(ValueError):
    """A safe, user-facing OTP validation failure."""


class EmailOtpCooldownError(EmailOtpError):
    def __init__(self, retry_after, challenge_id):
        super().__init__("A verification code was sent recently. Please wait before requesting another.")
        self.retry_after = max(1, int(retry_after))
        self.challenge_id = str(challenge_id)


def requires_email_otp(role, platform):
    return (
        str(platform or "web").strip().lower() == "web"
        and str(role or "").strip().lower() in EMAIL_OTP_ROLES
    )


def _now():
    # Existing database timestamps are naive UTC-compatible values.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _db_timestamp(value):
    return value.isoformat(sep=" ", timespec="microseconds")


def _secret():
    value = os.environ.get("SECRET_KEY")
    if not value:
        raise RuntimeError("SECRET_KEY must be configured")
    return value.encode("utf-8")


def _code_digest(challenge_id, code):
    payload = f"login-email-otp:{challenge_id}:{code}".encode("utf-8")
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()


def _as_datetime(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    text = str(value or "").strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed.replace(tzinfo=None)


def ensure_email_otp_table(conn):
    cursor = conn.cursor()
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS login_email_challenges (
               id TEXT PRIMARY KEY,
               username TEXT NOT NULL,
               vendor_id INTEGER,
               device_id TEXT NOT NULL,
               code_hash TEXT NOT NULL,
               attempts INTEGER NOT NULL DEFAULT 0,
               max_attempts INTEGER NOT NULL DEFAULT 5,
               expires_at TIMESTAMP NOT NULL,
               consumed_at TIMESTAMP,
               created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
           )"""
    )
    conn.commit()


def create_email_otp(conn, username, vendor_id, device_id):
    ensure_email_otp_table(conn)
    normalized_username = str(username or "").strip().lower()
    normalized_device = str(device_id or "").strip()
    if not normalized_username or not normalized_device:
        raise EmailOtpError("A registered email and browser identifier are required")

    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, created_at FROM login_email_challenges
             WHERE LOWER(username) = LOWER(?) AND device_id = ? AND consumed_at IS NULL
             ORDER BY created_at DESC LIMIT 1""",
        (normalized_username, normalized_device),
    )
    recent = cursor.fetchone()
    if recent:
        recent_id = recent[0] if not hasattr(recent, "keys") else recent["id"]
        created_at = recent[1] if not hasattr(recent, "keys") else recent["created_at"]
        age = (_now() - _as_datetime(created_at)).total_seconds()
        if age < OTP_RESEND_COOLDOWN_SECONDS:
            raise EmailOtpCooldownError(OTP_RESEND_COOLDOWN_SECONDS - age, recent_id)

    now = _now()
    cursor.execute(
        """UPDATE login_email_challenges SET consumed_at = ?
             WHERE LOWER(username) = LOWER(?) AND consumed_at IS NULL""",
        (_db_timestamp(now), normalized_username),
    )
    challenge_id = str(uuid.uuid4())
    code = f"{secrets.randbelow(1_000_000):06d}"
    cursor.execute(
        """INSERT INTO login_email_challenges
               (id, username, vendor_id, device_id, code_hash, attempts,
                max_attempts, expires_at, created_at)
           VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)""",
        (
            challenge_id,
            normalized_username,
            vendor_id,
            normalized_device,
            _code_digest(challenge_id, code),
            OTP_MAX_ATTEMPTS,
            _db_timestamp(now + timedelta(minutes=OTP_TTL_MINUTES)),
            _db_timestamp(now),
        ),
    )
    conn.commit()
    return challenge_id, code


def cancel_email_otp(conn, challenge_id):
    ensure_email_otp_table(conn)
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE login_email_challenges SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
        (_db_timestamp(_now()), str(challenge_id or "")),
    )
    conn.commit()


def verify_email_otp(conn, challenge_id, code, username, vendor_id, device_id):
    ensure_email_otp_table(conn)
    challenge_id = str(challenge_id or "").strip()
    code = str(code or "").strip()
    if not challenge_id or len(code) != 6 or not code.isdigit():
        raise EmailOtpError("Enter the six-digit verification code")

    cursor = conn.cursor()
    cursor.execute(
        """SELECT username, vendor_id, device_id, code_hash, attempts,
                  max_attempts, expires_at, consumed_at
             FROM login_email_challenges WHERE id = ?""",
        (challenge_id,),
    )
    row = cursor.fetchone()
    if not row:
        raise EmailOtpError("This verification code is invalid or has expired")
    values = dict(row) if hasattr(row, "keys") else dict(zip(
        ["username", "vendor_id", "device_id", "code_hash", "attempts", "max_attempts", "expires_at", "consumed_at"],
        row,
    ))

    same_identity = hmac.compare_digest(
        str(values.get("username") or "").lower(), str(username or "").strip().lower()
    )
    same_device = hmac.compare_digest(
        str(values.get("device_id") or ""), str(device_id or "").strip()
    )
    same_vendor = str(values.get("vendor_id") or "") == str(vendor_id or "")
    attempts = int(values.get("attempts") or 0)
    max_attempts = int(values.get("max_attempts") or OTP_MAX_ATTEMPTS)
    expired = _as_datetime(values.get("expires_at")) <= _now()
    if values.get("consumed_at") or expired or attempts >= max_attempts or not (same_identity and same_device and same_vendor):
        raise EmailOtpError("This verification code is invalid or has expired")

    supplied_hash = _code_digest(challenge_id, code)
    if not hmac.compare_digest(supplied_hash, str(values.get("code_hash") or "")):
        cursor.execute(
            """UPDATE login_email_challenges SET attempts = attempts + 1
                 WHERE id = ? AND consumed_at IS NULL""",
            (challenge_id,),
        )
        conn.commit()
        remaining = max_attempts - attempts - 1
        if remaining <= 0:
            raise EmailOtpError("Too many incorrect attempts. Request a new verification code")
        raise EmailOtpError(f"Incorrect verification code. {remaining} attempt{'s' if remaining != 1 else ''} remaining")

    cursor.execute(
        """UPDATE login_email_challenges SET consumed_at = ?
             WHERE id = ? AND consumed_at IS NULL AND attempts < max_attempts""",
        (_db_timestamp(_now()), challenge_id),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        raise EmailOtpError("This verification code is invalid or has expired")
    conn.commit()
    return True

