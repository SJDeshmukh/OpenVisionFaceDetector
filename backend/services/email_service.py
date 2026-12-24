"""Provider-neutral email adapter supporting AWS SES and standard SMTP."""

import os
import smtplib
import logging
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

logger = logging.getLogger(__name__)


class EmailConfigurationError(RuntimeError):
    pass


def smtp_is_configured():
    username = (os.environ.get("SMTP_USERNAME") or os.environ.get("MAIL_SMTP_USERNAME") or "").strip()
    password = (os.environ.get("SMTP_PASSWORD") or os.environ.get("MAIL_SMTP_APP_PASSWORD") or "").strip()
    return bool(username and password)


def _log_vendor_email(vendor_id, recipient, subject, email_type="general", status="sent", error_message=None):
    if not vendor_id:
        return
    try:
        from utils import get_db_connection
        conn = get_db_connection()
        c = conn.cursor()
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute("""
                INSERT INTO vendor_email_logs (vendor_id, recipient, subject, email_type, status, error_message, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            """, (vendor_id, recipient, subject, email_type, status, error_message))
        else:
            c.execute("""
                INSERT INTO vendor_email_logs (vendor_id, recipient, subject, email_type, status, error_message, created_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (vendor_id, recipient, subject, email_type, status, error_message))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"Failed to log vendor email: {e}")


def send_email(subject, text_body, recipient, attachments=None, html_body=None, vendor_id=None, email_type="general"):
    username = (os.environ.get("SMTP_USERNAME") or os.environ.get("MAIL_SMTP_USERNAME") or "").strip()
    password = (os.environ.get("SMTP_PASSWORD") or os.environ.get("MAIL_SMTP_APP_PASSWORD") or "").strip()
    host = (os.environ.get("SMTP_HOST") or os.environ.get("MAIL_SMTP_HOST") or "email-smtp.us-east-1.amazonaws.com").strip()
    port = int(os.environ.get("SMTP_PORT") or os.environ.get("MAIL_SMTP_PORT") or "587")
    sender = (os.environ.get("SMTP_FROM_EMAIL") or os.environ.get("MAIL_FROM_ADDRESS") or "noreply@openvisionx.in").strip()
    sender_name = os.environ.get("MAIL_FROM_NAME", "TapInX Alerts").strip()

    if not username or not password:
        err_msg = "SMTP is not configured. Set SMTP_USERNAME and SMTP_PASSWORD."
        logger.error(
            "Email delivery configuration missing email_type=%s vendor_id=%s recipient=%s username_configured=%s password_configured=%s",
            email_type,
            vendor_id,
            recipient,
            bool(username),
            bool(password),
        )
        _log_vendor_email(vendor_id, recipient, subject, email_type, status="failed", error_message=err_msg)
        raise EmailConfigurationError(err_msg)

    # Check vendor subscription feature if vendor_id is provided
    if vendor_id:
        try:
            from utils import get_db_connection
            conn = get_db_connection()
            c = conn.cursor()
            is_pg = getattr(conn, "_is_pg", False)
            try:
                if is_pg:
                    c.execute("SELECT features FROM subscriptions WHERE vendor_id = %s", (vendor_id,))
                else:
                    c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
                row = c.fetchone()
            finally:
                conn.close()

            features = (row["features"] if hasattr(row, "keys") else row[0]) if row else None
            if features:
                features_str = str(features or "")
                # Parent face-reset approval is part of the parent/leave security
                # workflow, even when general email alerts are not enabled.
                is_leave_alert = email_type in {
                    "leave_stage_notification",
                    "leave_completion_notification",
                }
                is_parent_face_reset = (email_type == "parent_face_reset")
                is_invoice = (email_type == "invoice")
                # Login verification is a security control, not an optional
                # notification feature, so it must work for every tenant.
                is_authentication = (email_type == "authentication")
                is_academic_approval = (email_type == "promotion_approval")
                has_perm = (
                    "email_notifications" in features_str
                    or "automated_email_reports" in features_str
                    or is_invoice
                    or is_authentication
                    or (is_academic_approval and any(feature in features_str for feature in ("academic_management", "classes")))
                    or (is_leave_alert and "leave_management" in features_str)
                    or (
                        is_parent_face_reset
                        and any(feature in features_str for feature in ("parent_login", "face_reset", "leave_management"))
                    )
                )
                if not has_perm:
                    logger.info(f"Skipping email to {recipient} for vendor {vendor_id}: email_notifications feature is not enabled")
                    return None
        except Exception as ex:
            logger.warning(f"Could not check vendor features for email: {ex}")

    import uuid

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((sender_name, sender))
    message["To"] = recipient
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=sender.split("@")[-1] if "@" in sender else None)
    # Ensure separate email conversation threads in Gmail / Outlook
    message["X-Entity-Ref-ID"] = f"leave-{vendor_id or 'ovx'}-{uuid.uuid4().hex}"
    message["Thread-Topic"] = subject
    message.set_content(text_body)

    if html_body:
        message.add_alternative(html_body, subtype="html")

    for item in attachments or []:
        payload = item["content"]
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        maintype, subtype = item.get("mimetype", "application/octet-stream").split("/", 1)
        message.add_attachment(payload, maintype=maintype, subtype=subtype, filename=item["filename"])

    logger.info(
        "SMTP delivery starting email_type=%s vendor_id=%s recipient=%s host=%s port=%s sender=%s attachments=%s",
        email_type,
        vendor_id,
        recipient,
        host,
        port,
        sender,
        len(attachments or []),
    )
    try:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(username, password)
            refused = server.send_message(message)
            if refused:
                raise smtplib.SMTPRecipientsRefused(refused)
        _log_vendor_email(vendor_id, recipient, subject, email_type, status="sent")
        logger.info("SMTP delivery succeeded email_type=%s vendor_id=%s recipient=%s", email_type, vendor_id, recipient)
    except Exception as e:
        _log_vendor_email(vendor_id, recipient, subject, email_type, status="failed", error_message=str(e))
        logger.exception(
            "SMTP delivery failed email_type=%s vendor_id=%s recipient=%s host=%s port=%s error=%s",
            email_type,
            vendor_id,
            recipient,
            host,
            port,
            e,
        )
        raise

    return message["Message-ID"]
