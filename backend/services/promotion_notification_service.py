"""Configurable, idempotent notifications for academic promotion approvals."""

from __future__ import annotations

import logging
import re
from datetime import datetime

from services.academic_lifecycle_service import AcademicLifecycleError
from services.email_service import send_email
from services.evolution_whatsapp_service import (
    clean_phone_number,
    get_or_create_settings as get_whatsapp_settings,
    send_whatsapp_text,
    submit_whatsapp_job,
    whatsapp_instance_is_connected,
)


logger = logging.getLogger(__name__)

COLLEGE_ADMIN_ROLES = {"vendor_admin", "admin", "owner"}
EVENTS = {"YEAR_SUBMITTED", "SUBMITTED", "APPLIED", "REJECTED"}
TEMPLATE_FIELDS = {
    "queue_id", "program", "source_session", "target_session", "year",
    "class_name", "selected_count", "promoted_count", "completed_count",
    "actor", "reason", "review_url",
}
FIELD_RE = re.compile(r"\{([a-z_]+)\}")
PHONE_RE = re.compile(r"^[0-9]{10,15}$")
DEFAULT_TEMPLATES = {
    "YEAR_SUBMITTED": (
        "Promotion queue #{queue_id} for {program} · Year {year} was submitted by {actor}.\n"
        "Students selected: {selected_count}. Review: {review_url}"
    ),
    "SUBMITTED": (
        "Promotion queue #{queue_id} for {program} · Year {year} was approved by the Branch Admin {actor}.\n"
        "Students selected: {selected_count}. Final approval: {review_url}"
    ),
    "APPLIED": (
        "Promotion queue #{queue_id} has been approved and applied by {actor}.\n"
        "Promoted: {promoted_count}; Program Completed: {completed_count}."
    ),
    "REJECTED": (
        "Promotion queue #{queue_id} for {program} · Year {year} was rejected by {actor}.\n"
        "Reason: {reason}. Review: {review_url}"
    ),
}
EVENT_SUBJECTS = {
    "YEAR_SUBMITTED": "Promotion queue awaiting Branch Admin review",
    "SUBMITTED": "Promotion queue awaiting College Admin approval",
    "APPLIED": "Promotion queue approved and applied",
    "REJECTED": "Promotion queue rejected",
}


def _get_db_connection():
    from db_factory import get_db_connection

    return get_db_connection()


def _is_pg(conn):
    return bool(getattr(conn, "_is_pg", False)) or "psycopg" in str(type(conn)).lower()


def _dict(row, columns):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip(columns, row))


def ensure_promotion_notification_tables(conn):
    """Create notification tables only for isolated SQLite/test databases."""
    if _is_pg(conn):
        return
    cursor = conn.cursor()
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS academic_promotion_notification_settings (
               vendor_id INTEGER PRIMARY KEY, email_enabled INTEGER NOT NULL DEFAULT 1,
               whatsapp_enabled INTEGER NOT NULL DEFAULT 0,
               year_submitted_template TEXT NOT NULL,
               branch_submitted_template TEXT NOT NULL,
               applied_template TEXT NOT NULL, rejected_template TEXT NOT NULL,
               updated_by TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
               updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS academic_promotion_notification_deliveries (
               id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL,
               batch_id INTEGER NOT NULL, event_type TEXT NOT NULL,
               recipient_username TEXT NOT NULL, channel TEXT NOT NULL,
               recipient_address TEXT, status TEXT NOT NULL DEFAULT 'queued',
               attempts INTEGER NOT NULL DEFAULT 0, message_id TEXT, error TEXT,
               created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, attempted_at TIMESTAMP,
               sent_at TIMESTAMP,
               UNIQUE(vendor_id, batch_id, event_type, recipient_username, channel))"""
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_promotion_notification_delivery "
        "ON academic_promotion_notification_deliveries(vendor_id, batch_id, created_at)"
    )
    conn.commit()


def _settings_row(conn, vendor_id):
    ensure_promotion_notification_tables(conn)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT vendor_id, email_enabled, whatsapp_enabled,
                  year_submitted_template, branch_submitted_template,
                  applied_template, rejected_template, updated_by, updated_at
             FROM academic_promotion_notification_settings WHERE vendor_id = ?""",
        (vendor_id,),
    )
    row = cursor.fetchone()
    if not row:
        cursor.execute(
            """INSERT INTO academic_promotion_notification_settings
                  (vendor_id, email_enabled, whatsapp_enabled,
                   year_submitted_template, branch_submitted_template,
                   applied_template, rejected_template)
               VALUES (?, 1, 0, ?, ?, ?, ?)""",
            (
                vendor_id, DEFAULT_TEMPLATES["YEAR_SUBMITTED"],
                DEFAULT_TEMPLATES["SUBMITTED"], DEFAULT_TEMPLATES["APPLIED"],
                DEFAULT_TEMPLATES["REJECTED"],
            ),
        )
        conn.commit()
        return _settings_row(conn, vendor_id)
    return _dict(row, [
        "vendor_id", "email_enabled", "whatsapp_enabled",
        "year_submitted_template", "branch_submitted_template",
        "applied_template", "rejected_template", "updated_by", "updated_at",
    ])


def get_promotion_notification_settings(conn, vendor_id, include_deliveries=False):
    settings = _settings_row(conn, vendor_id)
    whatsapp = get_whatsapp_settings(vendor_id) or {}
    result = {
        **settings,
        "email_enabled": bool(settings.get("email_enabled")),
        "whatsapp_enabled": bool(settings.get("whatsapp_enabled")),
        "gateway_status": whatsapp.get("status") or "disconnected",
        "gateway_phone": whatsapp.get("phone_number"),
        "template_fields": sorted(TEMPLATE_FIELDS),
    }
    if include_deliveries:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT id, batch_id, event_type, recipient_username, channel,
                      recipient_address, status, attempts, error, created_at, sent_at
                 FROM academic_promotion_notification_deliveries
                WHERE vendor_id = ? ORDER BY created_at DESC, id DESC LIMIT 100""",
            (vendor_id,),
        )
        columns = [
            "id", "batch_id", "event_type", "recipient_username", "channel",
            "recipient_address", "status", "attempts", "error", "created_at", "sent_at",
        ]
        result["deliveries"] = [_dict(row, columns) for row in (cursor.fetchall() or [])]
    return result


def _validate_template(value, label):
    template = str(value or "").strip()
    if not template:
        raise AcademicLifecycleError(f"{label} template is required")
    if len(template) > 4000:
        raise AcademicLifecycleError(f"{label} template must be 4000 characters or fewer")
    unknown = sorted(set(FIELD_RE.findall(template)) - TEMPLATE_FIELDS)
    if unknown:
        raise AcademicLifecycleError(f"{label} template contains unsupported fields: {', '.join(unknown)}")
    return template


def update_promotion_notification_settings(conn, vendor_id, payload, actor):
    current = _settings_row(conn, vendor_id)
    values = {
        "email_enabled": 1 if bool(payload.get("email_enabled", current["email_enabled"])) else 0,
        "whatsapp_enabled": 1 if bool(payload.get("whatsapp_enabled", current["whatsapp_enabled"])) else 0,
        "year_submitted_template": _validate_template(
            payload.get("year_submitted_template", current["year_submitted_template"]), "Year-to-Branch"
        ),
        "branch_submitted_template": _validate_template(
            payload.get("branch_submitted_template", current["branch_submitted_template"]), "Branch-to-College"
        ),
        "applied_template": _validate_template(
            payload.get("applied_template", current["applied_template"]), "Final approval"
        ),
        "rejected_template": _validate_template(
            payload.get("rejected_template", current["rejected_template"]), "Rejection"
        ),
    }
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE academic_promotion_notification_settings
              SET email_enabled = ?, whatsapp_enabled = ?, year_submitted_template = ?,
                  branch_submitted_template = ?, applied_template = ?, rejected_template = ?,
                  updated_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE vendor_id = ?""",
        (
            values["email_enabled"], values["whatsapp_enabled"],
            values["year_submitted_template"], values["branch_submitted_template"],
            values["applied_template"], values["rejected_template"], actor, vendor_id,
        ),
    )
    conn.commit()
    return get_promotion_notification_settings(conn, vendor_id, include_deliveries=True)


def normalize_optional_whatsapp(value):
    if value in (None, ""):
        return None
    phone = clean_phone_number(value)
    if not phone or not PHONE_RE.fullmatch(phone):
        raise AcademicLifecycleError("Official WhatsApp number must contain 10-15 digits")
    return phone


def _batch_context(conn, vendor_id, batch_id, actor, reason="", results=None):
    cursor = conn.cursor()
    cursor.execute(
        """SELECT b.id, b.source_session_id, b.target_session_id, b.program_id,
                  b.source_year_of_study AS year, b.created_by, b.submitted_by, b.reviewed_by,
                  c.label AS class_label, c.division, ss.code AS source_session,
                  ts.code AS target_session, p.code AS program_code, p.name AS program_name,
                  COALESCE(SUM(CASE WHEN i.selected = 1 THEN 1 ELSE 0 END), 0) AS selected_count,
                  COALESCE(SUM(CASE WHEN i.selected = 1 AND i.action = 'PROMOTE' THEN 1 ELSE 0 END), 0) AS queued_promoted_count,
                  COALESCE(SUM(CASE WHEN i.selected = 1 AND i.action = 'GRADUATE' THEN 1 ELSE 0 END), 0) AS queued_completed_count
             FROM academic_promotion_batches b
             JOIN classes c ON c.id = b.source_class_id AND c.vendor_id = b.vendor_id
             JOIN academic_sessions ss ON ss.id = b.source_session_id AND ss.vendor_id = b.vendor_id
             JOIN academic_sessions ts ON ts.id = b.target_session_id AND ts.vendor_id = b.vendor_id
             JOIN academic_programs p ON p.id = b.program_id AND p.vendor_id = b.vendor_id
             LEFT JOIN academic_promotion_items i ON i.batch_id = b.id AND i.vendor_id = b.vendor_id
            WHERE b.vendor_id = ? AND b.id = ?
            GROUP BY b.id, b.source_session_id, b.target_session_id, b.program_id,
                     b.source_year_of_study, b.created_by, b.submitted_by, b.reviewed_by,
                     c.label, c.division, ss.code, ts.code, p.code, p.name""",
        (vendor_id, batch_id),
    )
    row = cursor.fetchone()
    if not row:
        raise AcademicLifecycleError("Promotion queue was not found", "PROMOTION_NOT_FOUND", 404)
    data = _dict(row, [
        "id", "source_session_id", "target_session_id", "program_id", "year",
        "created_by", "submitted_by", "reviewed_by", "class_label", "division",
        "source_session", "target_session", "program_code", "program_name", "selected_count",
        "queued_promoted_count", "queued_completed_count",
    ])
    results = results or []
    data.update({
        "queue_id": data["id"],
        "program": f"{data['program_code']} — {data['program_name']}",
        "class_name": data.get("class_label") or data.get("division") or "Class",
        "promoted_count": sum(1 for item in results if item.get("action") == "promote") if results else data["queued_promoted_count"],
        "completed_count": sum(1 for item in results if item.get("action") == "graduate") if results else data["queued_completed_count"],
        "actor": actor,
        "reason": str(reason or "Not provided").strip(),
        "review_url": "https://www.tapinx.in/promotion-queue",
    })
    return data


def _recipient_usernames(conn, vendor_id, event_type, context):
    cursor = conn.cursor()
    if event_type == "YEAR_SUBMITTED":
        cursor.execute(
            """SELECT DISTINCT username FROM academic_branch_admin_scopes
                WHERE vendor_id = ? AND academic_session_id = ? AND program_id = ? AND is_active = 1""",
            (vendor_id, context["source_session_id"], context["program_id"]),
        )
        usernames = [row[0] for row in (cursor.fetchall() or [])]
    elif event_type == "SUBMITTED":
        marks = ",".join("?" for _ in COLLEGE_ADMIN_ROLES)
        cursor.execute(
            f"SELECT username FROM system_users WHERE vendor_id = ? AND LOWER(role) IN ({marks})",
            (vendor_id, *sorted(COLLEGE_ADMIN_ROLES)),
        )
        usernames = [row[0] for row in (cursor.fetchall() or [])]
    else:
        usernames = [context.get("created_by"), context.get("reviewed_by")]
    return list(dict.fromkeys(str(value).strip() for value in usernames if str(value or "").strip()))


def _recipient_profiles(conn, vendor_id, usernames):
    if not usernames:
        return []
    marks = ",".join("?" for _ in usernames)
    cursor = conn.cursor()
    cursor.execute(
        f"""SELECT u.username, u.contact_phone, f.phone
              FROM system_users u LEFT JOIN faces f ON f.id = u.person_id AND f.vendor_id = u.vendor_id
             WHERE u.vendor_id = ? AND LOWER(u.username) IN ({marks})""",
        (vendor_id, *(value.lower() for value in usernames)),
    )
    rows = [_dict(row, ["username", "contact_phone", "profile_phone"]) for row in (cursor.fetchall() or [])]
    found = {str(row["username"]).lower(): row for row in rows}
    return [found.get(value.lower(), {"username": value, "contact_phone": None, "profile_phone": None}) for value in usernames]


def _render(template, context):
    return FIELD_RE.sub(lambda match: str(context.get(match.group(1), "")), template)


def _template_for(settings, event_type):
    return settings[{
        "YEAR_SUBMITTED": "year_submitted_template",
        "SUBMITTED": "branch_submitted_template",
        "APPLIED": "applied_template",
        "REJECTED": "rejected_template",
    }[event_type]]


def _reserve_delivery(conn, vendor_id, batch_id, event_type, username, channel, address):
    cursor = conn.cursor()
    try:
        cursor.execute(
            """INSERT INTO academic_promotion_notification_deliveries
                  (vendor_id, batch_id, event_type, recipient_username, channel,
                   recipient_address, status, attempts, attempted_at)
               VALUES (?, ?, ?, ?, ?, ?, 'processing', 1, CURRENT_TIMESTAMP)""",
            (vendor_id, batch_id, event_type, username, channel, address),
        )
        conn.commit()
        return True
    except Exception as exc:
        conn.rollback()
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            return False
        raise


def _finish_delivery(conn, vendor_id, batch_id, event_type, username, channel, status, message_id=None, error=None):
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE academic_promotion_notification_deliveries
              SET status = ?, message_id = ?, error = ?,
                  sent_at = CASE WHEN ? = 'sent' THEN CURRENT_TIMESTAMP ELSE sent_at END
            WHERE vendor_id = ? AND batch_id = ? AND event_type = ?
              AND recipient_username = ? AND channel = ?""",
        (status, message_id, str(error or "")[:1000] or None, status, vendor_id, batch_id, event_type, username, channel),
    )
    conn.commit()


def dispatch_promotion_notification(vendor_id, batch_id, event_type, actor, reason="", results=None):
    """Deliver one transition asynchronously and at most once per recipient/channel."""
    if event_type not in EVENTS:
        return None

    def worker():
        conn = _get_db_connection()
        try:
            ensure_promotion_notification_tables(conn)
            settings = _settings_row(conn, vendor_id)
            context = _batch_context(conn, vendor_id, batch_id, actor, reason, results)
            recipients = _recipient_profiles(
                conn, vendor_id, _recipient_usernames(conn, vendor_id, event_type, context)
            )
            message = _render(_template_for(settings, event_type), context)
            subject = f"{EVENT_SUBJECTS[event_type]} · Queue #{batch_id}"
            whatsapp = get_whatsapp_settings(vendor_id) or {}
            whatsapp_ready = bool(settings.get("whatsapp_enabled")) and whatsapp_instance_is_connected(
                vendor_id, whatsapp.get("status")
            )
            for recipient in recipients:
                username = str(recipient.get("username") or "").strip()
                if settings.get("email_enabled") and "@" in username:
                    if _reserve_delivery(conn, vendor_id, batch_id, event_type, username, "email", username):
                        try:
                            message_id = send_email(
                                subject, message, username, vendor_id=vendor_id,
                                email_type="promotion_approval",
                            )
                            status = "sent" if message_id else "skipped"
                            _finish_delivery(conn, vendor_id, batch_id, event_type, username, "email", status, message_id)
                        except Exception as exc:
                            logger.exception("Promotion email delivery failed")
                            _finish_delivery(conn, vendor_id, batch_id, event_type, username, "email", "failed", error=exc)
                phone = clean_phone_number(recipient.get("contact_phone") or recipient.get("profile_phone"))
                if whatsapp_ready and phone and PHONE_RE.fullmatch(phone):
                    if _reserve_delivery(conn, vendor_id, batch_id, event_type, username, "whatsapp", phone):
                        result = send_whatsapp_text(vendor_id, phone, message)
                        sent = bool(result and result.get("success"))
                        _finish_delivery(
                            conn, vendor_id, batch_id, event_type, username, "whatsapp",
                            "sent" if sent else "failed",
                            (result or {}).get("messageId"), (result or {}).get("error"),
                        )
        except Exception:
            logger.exception(
                "Promotion notification worker failed vendor_id=%s batch_id=%s event_type=%s",
                vendor_id, batch_id, event_type,
            )
        finally:
            conn.close()

    return submit_whatsapp_job(worker)


def retry_promotion_notification_delivery(conn, vendor_id, delivery_id, actor):
    ensure_promotion_notification_tables(conn)
    cursor = conn.cursor()
    cursor.execute(
        """SELECT batch_id, event_type, status
             FROM academic_promotion_notification_deliveries
            WHERE id = ? AND vendor_id = ?""",
        (delivery_id, vendor_id),
    )
    row = cursor.fetchone()
    delivery = _dict(row, ["batch_id", "event_type", "status"])
    if not delivery:
        raise AcademicLifecycleError("Notification delivery was not found", "DELIVERY_NOT_FOUND", 404)
    if delivery["status"] not in {"failed", "skipped"}:
        raise AcademicLifecycleError("Only failed or skipped deliveries can be retried", "DELIVERY_NOT_RETRYABLE", 409)
    cursor.execute(
        "SELECT cancellation_reason FROM academic_promotion_batches WHERE id = ? AND vendor_id = ?",
        (delivery["batch_id"], vendor_id),
    )
    batch = cursor.fetchone()
    reason = (batch[0] if batch else None) or ""
    cursor.execute(
        "DELETE FROM academic_promotion_notification_deliveries WHERE id = ? AND vendor_id = ?",
        (delivery_id, vendor_id),
    )
    conn.commit()
    dispatch_promotion_notification(
        vendor_id, delivery["batch_id"], delivery["event_type"], actor, reason=reason,
    )
    return {"batch_id": delivery["batch_id"], "event_type": delivery["event_type"]}

