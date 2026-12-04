"""Best-effort parent notifications for biometric security lifecycle events."""

from __future__ import annotations

import logging
import re


logger = logging.getLogger(__name__)


_EVENT_COPY = {
    "reset_requested": (
        "Parent face reset requested",
        "We received your request to replace the registered parent face. The current face remains active until the rector reviews it.",
        "parent_face_reset_requested_template",
        "face_reset_requested",
    ),
    "reset_approved": (
        "Parent face reset approved",
        "The rector approved your face reset. Sign in to the TapInX Parent Portal and register the replacement face before reviewing leave requests.",
        "parent_face_reset_approved_template",
        "face_reset_approved",
    ),
    "reset_rejected": (
        "Parent face reset not approved",
        "The rector did not approve your face reset request. Your existing registered face remains active.",
        "parent_face_reset_rejected_template",
        "face_reset_rejected",
    ),
    "registration_succeeded": (
        "Parent face registered successfully",
        "Your parent face was registered successfully and is now ready for secure leave approvals.",
        "parent_face_registration_template",
        "face_registration",
    ),
}

_DEFAULT_WHATSAPP_TEMPLATES = {
    "reset_requested": (
        "🔐 *Parent Face Reset Requested*\n\n"
        "We received your request to replace the registered parent face. The current face remains active until the rector reviews it.\n\n"
        "*Linked student:* {student_name}\n*Student ID:* {student_id}\n\n_{organization} · Parent Security_"
    ),
    "reset_approved": (
        "🔐 *Parent Face Reset Approved*\n\n"
        "The rector approved your face reset. Sign in to the TapInX Parent Portal and register the replacement face before reviewing leave requests.\n\n"
        "*Linked student:* {student_name}\n*Student ID:* {student_id}\n\n_{organization} · Parent Security_"
    ),
    "reset_rejected": (
        "🔐 *Parent Face Reset Not Approved*\n\n"
        "The rector did not approve your face reset request. Your existing registered face remains active.\n\n"
        "*Linked student:* {student_name}\n*Student ID:* {student_id}\n\n_{organization} · Parent Security_"
    ),
    "registration_succeeded": (
        "🔐 *Parent Face Registered Successfully*\n\n"
        "Your parent face was registered successfully and is now ready for secure leave approvals.\n\n"
        "*Linked student:* {student_name}\n*Student ID:* {student_id}\n\n_{organization} · Parent Security_"
    ),
}


def _safe_message_field(value, fallback):
    cleaned = re.sub(r"[\x00-\x1f\x7f*_~`]", " ", str(value or fallback))
    return re.sub(r"\s+", " ", cleaned).strip()[:120] or fallback


def _render_whatsapp_template(template, values):
    """Replace only documented tags; unknown text remains ordinary WhatsApp text."""
    rendered = str(template or "")[:4000]
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", str(value))
    return rendered.strip()


def _deliver_parent_security_event(vendor_id, parent_id, event_type):
    copy = _EVENT_COPY.get(event_type)
    if not copy:
        return

    from utils import get_db_connection, vendor_has_feature

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT pu.contact_email, pu.contact_phone, pu.student_number,
                      COALESCE(pu.preferred_language, 'en') AS preferred_language,
                      f.name AS student_name, v.company_name
                 FROM parent_users pu
                 LEFT JOIN faces f ON f.id = pu.selected_person_id AND f.vendor_id = pu.vendor_id
                 LEFT JOIN vendors v ON v.id = pu.vendor_id
                WHERE pu.id = ? AND pu.vendor_id = ?""",
            (parent_id, vendor_id),
        )
        row = cursor.fetchone()
        if not row:
            return
        item = dict(row) if hasattr(row, "keys") else {
            "contact_email": row[0], "contact_phone": row[1], "student_number": row[2],
            "preferred_language": row[3], "student_name": row[4], "company_name": row[5],
        }
    finally:
        conn.close()

    subject, message, template_key, notification_event = copy
    student = _safe_message_field(item.get("student_name") or item.get("student_number"), "your student")
    student_id = _safe_message_field(item.get("student_number"), "Not available")
    organization = _safe_message_field(item.get("company_name"), "TapInX")
    body = f"{message}\n\nLinked student: {student}\n\nRegards,\n{organization}"

    email = str(item.get("contact_email") or "").strip()
    if email and "@" in email:
        try:
            from services.email_service import send_email

            send_email(
                subject=f"TapInX · {subject}",
                text_body=body,
                recipient=email,
                vendor_id=vendor_id,
                email_type="parent_face_reset",
            )
        except Exception:
            logger.warning("Unable to send parent security email", exc_info=True)

    phone = str(item.get("contact_phone") or "").strip()
    if phone and vendor_has_feature(vendor_id, "whatsapp_alerts"):
        try:
            from services.evolution_whatsapp_service import (
                get_or_create_settings,
                send_whatsapp_text,
                whatsapp_instance_is_connected,
            )

            settings = get_or_create_settings(vendor_id)
            if settings and whatsapp_instance_is_connected(vendor_id, settings.get("status")):
                configured_template = _DEFAULT_WHATSAPP_TEMPLATES[event_type]
                try:
                    from services.hostel_alert_service import (
                        get_settings as get_hostel_alert_settings,
                        resolve_parent_message,
                    )

                    configured_template = resolve_parent_message(
                        get_hostel_alert_settings(vendor_id),
                        notification_event,
                        template_key,
                        _DEFAULT_WHATSAPP_TEMPLATES[event_type],
                        item.get("preferred_language"),
                    )
                except Exception:
                    logger.warning(
                        "Unable to load configurable parent security WhatsApp template",
                        exc_info=True,
                    )
                if configured_template is None:
                    return
                whatsapp_body = _render_whatsapp_template(
                    configured_template,
                    {
                        "student_name": student,
                        "student_id": student_id,
                        "organization": organization,
                    },
                )
                send_whatsapp_text(vendor_id, phone, whatsapp_body)
        except Exception:
            logger.warning("Unable to send parent security WhatsApp alert", exc_info=True)


def notify_parent_security_event_async(vendor_id, parent_id, event_type):
    """Queue notification I/O outside the request transaction."""
    from services.evolution_whatsapp_service import submit_whatsapp_job

    return submit_whatsapp_job(
        lambda: _deliver_parent_security_event(int(vendor_id), int(parent_id), str(event_type))
    )
