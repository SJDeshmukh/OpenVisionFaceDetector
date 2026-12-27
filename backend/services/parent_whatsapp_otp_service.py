"""Short-lived WhatsApp OTP challenges for TapInX / AttendX Parent Portal login.

Only a keyed HMAC-SHA256 digest of the 6-digit code is persisted. Codes are
bound to the requesting browser/device_id, expire after 5 minutes, enforce a
60-second resend cooldown, limit attempts, and are consumed exactly once.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import re
import secrets
import uuid


OTP_TTL_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SECONDS = 60


class ParentOtpError(ValueError):
    """Safe, user-facing OTP validation failure."""


class ParentOtpCooldownError(ParentOtpError):
    def __init__(self, retry_after: int, challenge_id: str):
        super().__init__("A WhatsApp OTP was sent recently. Please wait before requesting another.")
        self.retry_after = max(1, int(retry_after))
        self.challenge_id = str(challenge_id)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _db_ts(value: datetime) -> str:
    return value.isoformat(sep=" ", timespec="microseconds")


def _as_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    text = str(value or "").strip().replace("Z", "+00:00")
    return datetime.fromisoformat(text).replace(tzinfo=None)


def _secret() -> bytes:
    value = os.environ.get("SECRET_KEY") or os.environ.get("FLASK_SECRET_KEY")
    if not value:
        raise RuntimeError("SECRET_KEY must be configured")
    return value.encode("utf-8")


def _digest(challenge_id: str, code: str) -> str:
    payload = f"parent-whatsapp-otp:{challenge_id}:{code}".encode("utf-8")
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()


def _digits(value: str | None) -> str:
    return re.sub(r"\D", "", str(value or ""))


def mask_phone_for_display(phone: str | None) -> str:
    raw = str(phone or "").strip()
    d = _digits(raw)
    if len(d) <= 4:
        return "****"
    tail = d[-4:]
    prefix = "+" if raw.startswith("+") else ""
    if raw.startswith("+") and len(d) > 10:
        cc = d[: len(d) - 10]
        return f"{prefix}{cc} ******{tail}"
    return f"{prefix}{'*' * max(4, len(d) - 4)}{tail}"


def ensure_parent_whatsapp_otp_table(conn):
    c = conn.cursor()
    c.execute(
        """CREATE TABLE IF NOT EXISTS parent_whatsapp_otp_challenges (
               id TEXT PRIMARY KEY,
               vendor_id INTEGER NOT NULL,
               person_id INTEGER NOT NULL,
               student_number TEXT NOT NULL,
               mobile_number TEXT NOT NULL,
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


def create_parent_whatsapp_otp(
    conn,
    vendor_id: int,
    person_id: int,
    student_number: str,
    mobile_number: str,
    device_id: str,
) -> tuple[str, str]:
    ensure_parent_whatsapp_otp_table(conn)
    norm_device = str(device_id or "").strip()
    norm_phone = str(mobile_number or "").strip()
    norm_student = str(student_number or "").strip()
    if not vendor_id or not person_id or not norm_student or not norm_phone or not norm_device:
        raise ParentOtpError("Parent mobile number and browser identifier are required")

    now = _now()
    c = conn.cursor()
    # Enforce per-phone + vendor resend cooldown
    c.execute(
        """SELECT id, created_at
             FROM parent_whatsapp_otp_challenges
            WHERE vendor_id = ? AND mobile_number = ? AND consumed_at IS NULL
            ORDER BY created_at DESC LIMIT 1""",
        (int(vendor_id), norm_phone),
    )
    recent = c.fetchone()
    if recent:
        rec_id = recent["id"] if hasattr(recent, "keys") else recent[0]
        rec_created = recent["created_at"] if hasattr(recent, "keys") else recent[1]
        try:
            elapsed = (now - _as_dt(rec_created)).total_seconds()
            if 0 <= elapsed < OTP_RESEND_COOLDOWN_SECONDS:
                raise ParentOtpCooldownError(OTP_RESEND_COOLDOWN_SECONDS - elapsed, rec_id)
        except ParentOtpCooldownError:
            raise
        except Exception:
            pass

    # Invalidate prior unconsumed challenges for this phone + vendor + device
    c.execute(
        """UPDATE parent_whatsapp_otp_challenges
              SET consumed_at = ?
            WHERE vendor_id = ? AND mobile_number = ? AND device_id = ? AND consumed_at IS NULL""",
        (_db_ts(now), int(vendor_id), norm_phone, norm_device),
    )

    challenge_id = uuid.uuid4().hex
    code = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = now + timedelta(minutes=OTP_TTL_MINUTES)
    c.execute(
        """INSERT INTO parent_whatsapp_otp_challenges
              (id, vendor_id, person_id, student_number, mobile_number, device_id,
               code_hash, attempts, max_attempts, expires_at, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)""",
        (
            challenge_id,
            int(vendor_id),
            int(person_id),
            norm_student,
            norm_phone,
            norm_device,
            _digest(challenge_id, code),
            OTP_MAX_ATTEMPTS,
            _db_ts(expires_at),
            _db_ts(now),
        ),
    )
    conn.commit()
    return challenge_id, code


def verify_parent_whatsapp_otp(conn, challenge_id: str, code: str, device_id: str) -> dict:
    ensure_parent_whatsapp_otp_table(conn)
    cid = str(challenge_id or "").strip()
    norm_code = re.sub(r"\s+", "", str(code or ""))
    norm_device = str(device_id or "").strip()
    if not cid or not norm_device or not re.fullmatch(r"\d{6}", norm_code):
        raise ParentOtpError("Enter the 6-digit verification code sent on WhatsApp.")

    c = conn.cursor()
    c.execute(
        """SELECT id, vendor_id, person_id, student_number, mobile_number, device_id,
                  code_hash, attempts, max_attempts, expires_at, consumed_at
             FROM parent_whatsapp_otp_challenges
            WHERE id = ?""",
        (cid,),
    )
    row = c.fetchone()
    if not row:
        raise ParentOtpError("Verification session not found. Please request a new OTP.")

    def _val(idx, key):
        return row[key] if hasattr(row, "keys") else row[idx]

    if _val(10, "consumed_at") is not None:
        raise ParentOtpError("This OTP has already been used. Please request a new OTP.")
    if str(_val(5, "device_id") or "") != norm_device:
        raise ParentOtpError("This OTP must be verified in the same browser that requested it.")

    now = _now()
    if now > _as_dt(_val(9, "expires_at")):
        c.execute("UPDATE parent_whatsapp_otp_challenges SET consumed_at = ? WHERE id = ?", (_db_ts(now), cid))
        conn.commit()
        raise ParentOtpError("This OTP has expired. Please request a new one.")

    attempts = int(_val(7, "attempts") or 0)
    max_attempts = int(_val(8, "max_attempts") or OTP_MAX_ATTEMPTS)
    if attempts >= max_attempts:
        c.execute("UPDATE parent_whatsapp_otp_challenges SET consumed_at = ? WHERE id = ?", (_db_ts(now), cid))
        conn.commit()
        raise ParentOtpError("Too many incorrect attempts. Please request a new OTP.")

    expected_hash = str(_val(6, "code_hash") or "")
    actual_hash = _digest(cid, norm_code)
    if not hmac.compare_digest(expected_hash, actual_hash):
        new_attempts = attempts + 1
        if new_attempts >= max_attempts:
            c.execute(
                "UPDATE parent_whatsapp_otp_challenges SET attempts = ?, consumed_at = ? WHERE id = ?",
                (new_attempts, _db_ts(now), cid),
            )
            conn.commit()
            raise ParentOtpError("Too many incorrect attempts. Please request a new OTP.")
        c.execute(
            "UPDATE parent_whatsapp_otp_challenges SET attempts = ? WHERE id = ?",
            (new_attempts, cid),
        )
        conn.commit()
        remaining = max_attempts - new_attempts
        raise ParentOtpError(f"Incorrect OTP. {remaining} attempt{'s' if remaining == 1 else ''} remaining.")

    c.execute(
        "UPDATE parent_whatsapp_otp_challenges SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
        (_db_ts(now), cid),
    )
    if c.rowcount == 0:
        conn.commit()
        raise ParentOtpError("This OTP has already been used. Please request a new OTP.")
    conn.commit()

    return {
        "vendor_id": int(_val(1, "vendor_id")),
        "person_id": int(_val(2, "person_id")),
        "student_number": str(_val(3, "student_number")),
        "mobile_number": str(_val(4, "mobile_number")),
    }


def cancel_parent_whatsapp_otp(conn, challenge_id: str) -> None:
    if not challenge_id:
        return
    try:
        c = conn.cursor()
        c.execute(
            "DELETE FROM parent_whatsapp_otp_challenges WHERE id = ?",
            (str(challenge_id).strip(),),
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
