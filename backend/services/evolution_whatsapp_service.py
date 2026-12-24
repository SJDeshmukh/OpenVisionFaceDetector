import os
import re
import json
import logging
import time
import uuid
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse, urlunparse

from services.student_lifecycle_service import is_active_student

logger = logging.getLogger("evolution_whatsapp")

EVOLUTION_API_URL = os.environ.get("EVOLUTION_API_URL", "http://localhost:8080").rstrip("/")
EVOLUTION_API_KEY = os.environ.get("EVOLUTION_API_KEY", "").strip()

try:
    _configured_workers = int(os.environ.get("WHATSAPP_NOTIFICATION_WORKERS", "4"))
except (TypeError, ValueError):
    _configured_workers = 4
WHATSAPP_NOTIFICATION_WORKERS = max(1, min(_configured_workers, 12))
_NOTIFICATION_EXECUTOR = ThreadPoolExecutor(
    max_workers=WHATSAPP_NOTIFICATION_WORKERS,
    thread_name_prefix="whatsapp-notify",
)


def _headers():
    headers = {"Content-Type": "application/json"}
    if EVOLUTION_API_KEY:
        headers["apikey"] = EVOLUTION_API_KEY
    return headers


def submit_whatsapp_job(worker):
    """Use a bounded worker pool instead of spawning one thread per event."""
    try:
        return _NOTIFICATION_EXECUTOR.submit(worker)
    except RuntimeError:
        logger.exception("WhatsApp notification worker pool is unavailable")
        return None


def get_instance_name(vendor_id):
    """Generates standardized Evolution API instance name per vendor."""
    return f"tapinx_vendor_{vendor_id}"


def clean_phone_number(phone):
    """Sanitizes phone numbers for WhatsApp delivery."""
    if not phone:
        return None
    cleaned = "".join(filter(str.isdigit, str(phone)))
    if not cleaned:
        return None
    # If 10 digits (e.g. Indian mobile number), prepend 91
    if len(cleaned) == 10:
        cleaned = "91" + cleaned
    return cleaned


def get_db():
    from utils import get_db_connection
    return get_db_connection()


def _vendor_has_feature(vendor_id, feature):
    from utils import vendor_has_feature
    return vendor_has_feature(vendor_id, feature)


def get_or_create_settings(vendor_id):
    """Fetches or initializes the vendor_whatsapp_settings record."""
    conn = get_db()
    c = conn.cursor()
    instance_name = get_instance_name(vendor_id)
    try:
        c.execute("""
            SELECT id, vendor_id, instance_name, phone_number, status, 
                   auto_punch_alerts, auto_leave_alerts, auto_advance_alerts, auto_late_alerts, 
                   lecture_parent_alerts, lecture_parent_statuses, lecture_parent_template,
                   last_connected_at 
            FROM vendor_whatsapp_settings 
            WHERE vendor_id = ?
        """, (vendor_id,))
        row = c.fetchone()
        if not row:
            c.execute("""
                INSERT INTO vendor_whatsapp_settings 
                (vendor_id, instance_name, status, auto_punch_alerts, auto_leave_alerts, auto_advance_alerts, auto_late_alerts, created_at, updated_at)
                VALUES (?, ?, 'disconnected', 1, 1, 1, 0, ?, ?)
            """, (vendor_id, instance_name, datetime.utcnow(), datetime.utcnow()))
            conn.commit()
            c.execute("""
                SELECT id, vendor_id, instance_name, phone_number, status, 
                       auto_punch_alerts, auto_leave_alerts, auto_advance_alerts, auto_late_alerts, 
                       lecture_parent_alerts, lecture_parent_statuses, lecture_parent_template,
                       last_connected_at 
                FROM vendor_whatsapp_settings 
                WHERE vendor_id = ?
            """, (vendor_id,))
            row = c.fetchone()
        
        # Convert row to dict
        keys = ['id', 'vendor_id', 'instance_name', 'phone_number', 'status', 
                'auto_punch_alerts', 'auto_leave_alerts', 'auto_advance_alerts', 'auto_late_alerts', 
                'lecture_parent_alerts', 'lecture_parent_statuses', 'lecture_parent_template',
                'last_connected_at']
        if hasattr(row, 'keys'):
            return dict(row)
        return dict(zip(keys, row))
    except Exception as e:
        logger.error(f"Error fetching/creating vendor whatsapp settings: {e}")
        return None
    finally:
        conn.close()


def update_settings(vendor_id, data):
    """Updates operational notification preferences or phone number."""
    conn = get_db()
    c = conn.cursor()
    try:
        fields = []
        params = []
        for key in [
            'phone_number', 'status', 'auto_punch_alerts', 'auto_leave_alerts',
            'auto_advance_alerts', 'auto_late_alerts', 'lecture_parent_alerts',
            'lecture_parent_statuses', 'lecture_parent_template',
        ]:
            if key in data:
                fields.append(f"{key} = ?")
                val = data[key]
                if isinstance(val, bool):
                    val = 1 if val else 0
                params.append(val)
        
        if 'last_connected_at' in data:
            fields.append("last_connected_at = ?")
            params.append(data['last_connected_at'])

        fields.append("updated_at = ?")
        params.append(datetime.utcnow())
        params.append(vendor_id)

        sql = f"UPDATE vendor_whatsapp_settings SET {', '.join(fields)} WHERE vendor_id = ?"
        c.execute(sql, tuple(params))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"Error updating vendor whatsapp settings: {e}")
        return False
    finally:
        conn.close()


# --- Evolution API Operations ---

def ensure_instance(vendor_id):
    """Creates the Baileys instance in Evolution API if it doesn't already exist."""
    instance_name = get_instance_name(vendor_id)
    url = f"{EVOLUTION_API_URL}/instance/create"
    payload = {
        "instanceName": instance_name,
        "token": f"token_{vendor_id}",
        "qrcode": True,
        "integration": "WHATSAPP-BAILEYS"
    }
    try:
        res = requests.post(url, json=payload, headers=_headers(), timeout=10)
        logger.info(f"Evolution API instance creation response for {instance_name}: {res.status_code}")
        return res.json()
    except Exception as e:
        logger.warning(f"Failed to call instance/create (instance may already exist): {e}")
        return {"error": str(e)}


def fetch_qr_code(vendor_id):
    """Requests connection QR code from WhatsApp Gateway."""
    ensure_instance(vendor_id)
    instance_name = get_instance_name(vendor_id)
    url = f"{EVOLUTION_API_URL}/instance/connect/{instance_name}"
    try:
        res = requests.get(url, headers=_headers(), timeout=12)
        if res.status_code != 200:
            return {"success": False, "error": f"WhatsApp gateway returned HTTP {res.status_code}: {res.text}"}
        data = res.json()
        qr_b64 = data.get("base64")
        pairing_code = data.get("pairingCode") or data.get("code")
        
        # Also update status to 'connecting'
        update_settings(vendor_id, {"status": "connecting"})
        
        return {
            "success": bool(qr_b64),
            "qr_code": qr_b64,
            "pairing_code": pairing_code,
            "instance_name": instance_name,
            "error": None if qr_b64 else (data.get("message") or "QR code is initializing. Please click Scan QR Code again in a few seconds.")
        }
    except Exception as e:
        logger.error(f"Error fetching QR code from WhatsApp Gateway: {e}")
        return {"success": False, "error": f"Cannot reach WhatsApp gateway at {EVOLUTION_API_URL} ({str(e)}). Please ensure pm2 start server.js is running in whatsapp-service."}


def sync_connection_state(vendor_id):
    """Checks the live instance connection state in Evolution API and updates DB."""
    instance_name = get_instance_name(vendor_id)
    url = f"{EVOLUTION_API_URL}/instance/connectionState/{instance_name}"
    try:
        res = requests.get(url, headers=_headers(), timeout=6)
        if res.status_code == 200:
            data = res.json()
            state = data.get("instance", {}).get("state", "disconnected")
            
            # Map Evolution API states ('open', 'connecting', 'close')
            normalized_status = "connected" if state == "open" else ("connecting" if state == "connecting" else "disconnected")
            updates = {"status": normalized_status}
            
            # If connected, attempt to fetch instance profile to resolve the phone number
            if normalized_status == "connected":
                updates["last_connected_at"] = datetime.utcnow()
                try:
                    fetch_url = f"{EVOLUTION_API_URL}/instance/fetchInstances?instanceName={instance_name}"
                    f_res = requests.get(fetch_url, headers=_headers(), timeout=5)
                    if f_res.status_code == 200:
                        inst_list = f_res.json()
                        inst_data = inst_list[0] if isinstance(inst_list, list) and len(inst_list) > 0 else (inst_list.get("instance", {}) if isinstance(inst_list, dict) else {})
                        owner_jid = (
                            inst_data.get("ownerJid")
                            or inst_data.get("owner")
                            or inst_data.get("number")
                            or ""
                        )
                        if owner_jid:
                            detected_number = owner_jid.split("@")[0]
                            updates["phone_number"] = detected_number
                except Exception as ex:
                    logger.debug(f"Could not resolve instance owner JID: {ex}")

            update_settings(vendor_id, updates)
            settings = get_or_create_settings(vendor_id)
            return {"success": True, "settings": settings}
        else:
            update_settings(vendor_id, {"status": "disconnected"})
            settings = get_or_create_settings(vendor_id)
            return {"success": True, "settings": settings}
    except Exception as e:
        logger.error(f"Error checking Evolution API connection state: {e}")
        settings = get_or_create_settings(vendor_id)
        return {"success": False, "error": str(e), "settings": settings}


def disconnect_instance(vendor_id):
    """Logs out and disconnects the WhatsApp Web instance."""
    instance_name = get_instance_name(vendor_id)
    url = f"{EVOLUTION_API_URL}/instance/logout/{instance_name}"
    try:
        requests.delete(url, headers=_headers(), timeout=8)
    except Exception as e:
        logger.warning(f"Error sending logout to Evolution API: {e}")
    
    update_settings(vendor_id, {
        "status": "disconnected"
    })
    return {"success": True, "message": "WhatsApp instance disconnected"}


def whatsapp_instance_is_connected(vendor_id, cached_status=None):
    """Refresh a stale disconnected flag from the live local gateway."""
    if str(cached_status or "").strip().lower() == "connected":
        return True

    instance_name = get_instance_name(vendor_id)
    url = f"{EVOLUTION_API_URL}/instance/connectionState/{instance_name}"
    try:
        res = requests.get(url, headers=_headers(), timeout=(2, 3))
        if res.status_code != 200:
            return False
        live_state = str(res.json().get("instance", {}).get("state") or "").lower()
        if live_state != "open":
            return False
        update_settings(vendor_id, {
            "status": "connected",
            "last_connected_at": datetime.now(timezone.utc).replace(tzinfo=None),
        })
        logger.info("Refreshed stale WhatsApp connection state for vendor %s", vendor_id)
        return True
    except (requests.RequestException, ValueError, TypeError):
        return False


def send_whatsapp_text(vendor_id, to_phone, message_text):
    """Dispatch a text message with bounded, idempotent transport retries."""
    clean_phone = clean_phone_number(to_phone)
    if not clean_phone:
        logger.warning(f"Cannot send WhatsApp: invalid phone {to_phone}")
        return {"success": False, "error": "Invalid phone number"}

    instance_name = get_instance_name(vendor_id)
    url = f"{EVOLUTION_API_URL}/message/sendText/{instance_name}"
    payload = {
        "number": clean_phone,
        "text": message_text,
        # Reusing this ID across HTTP retries lets the gateway return the
        # original message instead of sending a duplicate when a response is
        # lost after WhatsApp already accepted it.
        "requestId": uuid.uuid4().hex,
    }
    masked_phone = f"***{clean_phone[-4:]}"
    retry_delays = (0, 1, 3)

    for attempt, delay_seconds in enumerate(retry_delays, start=1):
        if delay_seconds:
            time.sleep(delay_seconds)
        try:
            res = requests.post(
                url,
                json=payload,
                headers=_headers(),
                timeout=(3.05, 12),
            )
            try:
                data = res.json()
            except ValueError:
                data = {}

            accepted = (
                200 <= res.status_code < 300
                and isinstance(data, dict)
                and data.get("success") is True
                and bool(data.get("messageId"))
            )
            if accepted:
                logger.info(
                    "WhatsApp gateway accepted message %s to %s (HTTP %s, attempt %s)",
                    data.get("messageId"), masked_phone, res.status_code, attempt,
                )
                return data

            retryable = res.status_code == 429 or res.status_code >= 500
            gateway_error = data.get("error") if isinstance(data, dict) else None
            if retryable and attempt < len(retry_delays):
                logger.warning(
                    "WhatsApp dispatch to %s temporarily failed (HTTP %s, attempt %s); retrying",
                    masked_phone, res.status_code, attempt,
                )
                continue

            logger.error(
                "WhatsApp gateway rejected dispatch to %s (HTTP %s): %s",
                masked_phone, res.status_code, gateway_error or "invalid gateway response",
            )
            return {
                "success": False,
                "error": gateway_error or f"WhatsApp gateway returned HTTP {res.status_code}",
                "http_status": res.status_code,
                "requestId": payload["requestId"],
            }
        except requests.RequestException as exc:
            if attempt < len(retry_delays):
                logger.warning(
                    "WhatsApp gateway request to %s failed on attempt %s; retrying: %s",
                    masked_phone, attempt, exc.__class__.__name__,
                )
                continue
            logger.error(
                "WhatsApp gateway unavailable for %s after %s attempts: %s",
                masked_phone, attempt, exc.__class__.__name__,
            )
            return {
                "success": False,
                "error": "WhatsApp gateway is unavailable",
                "requestId": payload["requestId"],
            }

    return {"success": False, "error": "WhatsApp dispatch failed"}


def _message_field(value, default="", max_length=180):
    """Keep database/user text from breaking the WhatsApp message structure."""
    cleaned = re.sub(r"[\x00-\x1f\x7f*_~`]", " ", str(value or default))
    return re.sub(r"\s+", " ", cleaned).strip()[:max_length] or default


DEFAULT_PARENT_LEAVE_REQUEST_TEMPLATE = (
    "📣 *New Leave Request Raised*\n\nDear Parent/Guardian,\n"
    "Your ward *{student_name}* has submitted a leave request.\n\n"
    "🆔 *Request:* #{request_id}\n📝 *Type:* {leave_type}\n"
    "📅 *Dates:* {start_date} to {end_date}\n🕒 *Time:* {start_time} to {end_time}\n"
    "📄 *Reason:* {reason}\n\n"
    "Open TapInX to review the request, follow its approval status, and approve it when it reaches the parent stage:\n"
    "{parent_portal_link}\n\n"
    "Sign in using the student's email address and your registered mobile number.\n\n"
    "_TapInX Attendance & Leave Portal · Powered by OpenVisionX_"
)

DEFAULT_PARENT_LEAVE_CANCELLATION_TEMPLATE = (
    "🚫 *Leave Cancellation Requested*\n\nDear Parent/Guardian,\n"
    "Your ward *{student_name}* has requested to cancel a leave.\n\n"
    "🆔 *Request:* #{request_id}\n📝 *Original Leave:* {leave_type}\n"
    "📅 *Dates:* {start_date} to {end_date}\n"
    "📄 *Cancellation Reason:* {cancellation_reason}\n\n"
    "Open TapInX to review and approve or reject this cancellation request:\n"
    "{parent_portal_link}\n\n"
    "Sign in using the student's email address and your registered mobile number.\n\n"
    "_TapInX Attendance & Leave Portal · Powered by OpenVisionX_"
)

DEFAULT_LEAVE_APPROVED_TEMPLATE = (
    "✅ *Leave Approved*\n\nHello *{student_name}*,\n"
    "Your leave approval cycle is complete and your leave has been approved.\n\n"
    "🆔 *Request:* #{request_id}\n📝 *Type:* {leave_type}\n"
    "📅 *Dates:* {start_date} to {end_date}\n🕒 *Time:* {start_time} to {end_time}\n"
    "📄 *Reason:* {reason}\n\n"
    "_TapInX Attendance & Leave Portal · Powered by OpenVisionX_"
)


def _render_configured_message(template, values):
    rendered = str(template or "")[:4000]
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", str(value))
    return rendered.strip()


def _hostel_alert_settings_safe(vendor_id):
    try:
        from services.hostel_alert_service import get_settings as get_hostel_alert_settings
        return get_hostel_alert_settings(vendor_id) or {}
    except Exception:
        logger.debug("Unable to load hostel alert settings for vendor %s", vendor_id, exc_info=True)
        return {}


def _parent_message_template(vendor_id, event, setting_key, default, preferred_language="en", alert_settings=None):
    try:
        from services.hostel_alert_service import (
            get_settings as get_hostel_alert_settings,
            resolve_parent_message,
        )

        settings_obj = alert_settings if alert_settings is not None else get_hostel_alert_settings(vendor_id)
        return resolve_parent_message(
            settings_obj,
            event,
            setting_key,
            default,
            preferred_language,
        )
    except Exception:
        logger.warning("Unable to load configured parent WhatsApp template", exc_info=True)
        return default


def _parent_portal_leave_link(vendor_id):
    """Build a trusted public parent-portal link without accepting request input."""
    # The apex domain currently serves the API; the web dashboard is hosted on
    # www. Using the apex path makes mobile browsers download the API's plain
    # text response instead of opening the React parent portal.
    fallback = "https://www.tapinx.in"
    configured = str(
        os.environ.get("TAPINX_PORTAL_URL")
        or os.environ.get("FRONTEND_URL")
        or fallback
    ).strip().rstrip("/")
    parsed = urlparse(configured)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        configured = fallback
        parsed = urlparse(configured)
    hostname = str(parsed.hostname or "").lower()
    if hostname == "openvisionx.in" or hostname.endswith(".openvisionx.in"):
        configured = fallback
    elif hostname == "tapinx.in":
        configured = fallback
    else:
        configured = urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))
    query = urlencode({"vendor": int(vendor_id), "redirect": "/parent/leaves"})
    return f"{configured}/parent-login?{query}"


def _row_value(row, index, key):
    if row is None:
        return None
    try:
        return row[key]
    except (KeyError, TypeError, IndexError):
        try:
            return row[index]
        except (TypeError, IndexError):
            return None


def _linked_parent_contact(cursor, vendor_id, person_id, custom_data):
    """Resolve a tenant-scoped parent phone and preferred message language."""
    queries = (
        (
            """SELECT pu.contact_phone, COALESCE(pu.preferred_language, 'en') AS preferred_language
                 FROM student_parents sp
                 JOIN parent_users pu ON pu.id = sp.parent_id AND pu.vendor_id = sp.vendor_id
                WHERE sp.vendor_id = ? AND sp.person_id = ?
                  AND pu.contact_phone IS NOT NULL AND TRIM(pu.contact_phone) <> ''
                ORDER BY pu.id ASC LIMIT 1""",
            (vendor_id, person_id),
        ),
        (
            """SELECT contact_phone, COALESCE(preferred_language, 'en') AS preferred_language FROM parent_users
                WHERE vendor_id = ? AND selected_person_id = ?
                  AND contact_phone IS NOT NULL AND TRIM(contact_phone) <> ''
                ORDER BY id ASC LIMIT 1""",
            (vendor_id, person_id),
        ),
    )
    for query, params in queries:
        try:
            cursor.execute(query, params)
            row = cursor.fetchone()
            phone = _row_value(row, 0, "contact_phone")
            if clean_phone_number(phone):
                language = _row_value(row, 1, "preferred_language") or "en"
                return phone, language
        except Exception:
            logger.debug("Unable to resolve linked parent phone", exc_info=True)

    try:
        from utils import extract_parent_info_from_custom_data
        phone = extract_parent_info_from_custom_data(custom_data).get("phone")
        return (phone, "en") if clean_phone_number(phone) else (None, "en")
    except Exception:
        return None, "en"


DEFAULT_LECTURE_PARENT_TEMPLATE = (
    "🏫 *Lecture Attendance Update*\n\n"
    "Dear Parent/Guardian,\n"
    "Attendance for *{student_name}* has been marked *{status}* for "
    "*{subject}*.\n\n"
    "📅 *Date:* {lecture_date}\n"
    "🕒 *Time:* {lecture_time}\n"
    "🎓 *Class:* {class_name}\n"
    "👩‍🏫 *Faculty:* {faculty_name}\n\n"
    "_This is an automated notification from {college_name} via TapInX._"
)

DEFAULT_EXAM_PARENT_TEMPLATE = (
    "📝 *Examination Attendance Update*\n\n"
    "Dear Parent/Guardian,\n"
    "Attendance for *{student_name}* has been marked *{status}* for "
    "*{subject}*.\n\n"
    "📅 *Date:* {lecture_date}\n"
    "🕒 *Time:* {lecture_time}\n"
    "🏫 *Examination room:* {class_name}\n"
    "👩‍🏫 *Invigilator:* {faculty_name}\n\n"
    "_This is an automated notification from {college_name} via TapInX._"
)


def _lecture_notification_statuses(settings):
    raw = (settings or {}).get("lecture_parent_statuses")
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        values = []
    return {str(value).strip().lower() for value in (values or []) if str(value).strip().lower() in {"present", "absent"}}


def _claim_lecture_delivery(cursor, conn, vendor_id, lecture_id, person_id, attendance_status, phone):
    """Atomically claim a retryable delivery; sent/active rows are never duplicated."""
    cursor.execute(
        """INSERT INTO lecture_whatsapp_deliveries
           (vendor_id, lecture_id, person_id, attendance_status, recipient_phone, status, attempts)
           VALUES (?, ?, ?, ?, ?, 'queued', 0)
           ON CONFLICT(vendor_id, lecture_id, person_id, attendance_status) DO NOTHING""",
        (vendor_id, lecture_id, person_id, attendance_status, clean_phone_number(phone)),
    )
    conn.commit()
    cursor.execute(
        """UPDATE lecture_whatsapp_deliveries
           SET status = 'processing', attempts = attempts + 1,
               attempted_at = CURRENT_TIMESTAMP, recipient_phone = ?, error = NULL
           WHERE vendor_id = ? AND lecture_id = ? AND person_id = ?
             AND attendance_status = ? AND status IN ('queued', 'failed') AND attempts < 3""",
        (clean_phone_number(phone), vendor_id, lecture_id, person_id, attendance_status),
    )
    claimed = int(cursor.rowcount or 0) == 1
    conn.commit()
    return claimed


def dispatch_lecture_parent_notifications(vendor_id, lecture_id, attendance_entries):
    """Send configured, idempotent parent WhatsApp notifications for one lecture."""
    if not _vendor_has_feature(vendor_id, "bulk_image_attendance"):
        return {"status": "skipped", "reason": "Bulk attendance is not enabled"}
    settings = get_or_create_settings(vendor_id)
    enabled_statuses = _lecture_notification_statuses(settings)
    if not settings or not settings.get("lecture_parent_alerts") or not enabled_statuses:
        return {"status": "skipped", "reason": "Lecture parent notifications are disabled"}
    if not whatsapp_instance_is_connected(vendor_id, settings.get("status")):
        return {"status": "skipped", "reason": "WhatsApp is disconnected"}

    normalized_entries = {}
    for entry in attendance_entries or []:
        try:
            person_id = int(entry.get("person_id"))
            status = str(entry.get("status") or "present").strip().lower()
        except (AttributeError, TypeError, ValueError):
            continue
        if person_id > 0 and status in enabled_statuses:
            normalized_entries[person_id] = status
    if not normalized_entries:
        return {"status": "skipped", "reason": "No configured attendance statuses were marked"}

    conn = get_db()
    sent = failed = skipped = 0
    try:
        c = conn.cursor()
        c.execute(
            """SELECT l.subject, l.class_year, l.division, l.branch, l.lecture_date,
                      l.start_time, l.teacher, v.company_name
                 FROM lectures l
                 JOIN vendors v ON v.id = l.vendor_id
                WHERE l.id = ? AND l.vendor_id = ?""",
            (lecture_id, vendor_id),
        )
        lecture = c.fetchone()
        if not lecture:
            return {"status": "skipped", "reason": "Lecture was not found"}

        subject = _row_value(lecture, 0, "subject")
        class_year = _row_value(lecture, 1, "class_year")
        division = _row_value(lecture, 2, "division")
        branch = _row_value(lecture, 3, "branch")
        lecture_date = _row_value(lecture, 4, "lecture_date")
        lecture_time = _row_value(lecture, 5, "start_time")
        faculty_name = _row_value(lecture, 6, "teacher")
        college_name = _row_value(lecture, 7, "company_name")
        class_name = " · ".join(
            value for value in (
                _message_field(branch, "", 80),
                _message_field(class_year, "", 50),
                _message_field(division, "", 50),
            ) if value
        ) or "Class"
        template = str(settings.get("lecture_parent_template") or DEFAULT_LECTURE_PARENT_TEMPLATE)[:4000]

        for person_id, requested_status in normalized_entries.items():
            c.execute(
                """SELECT la.status, f.name, f.custom_data, f.student_status, f.login_enabled
                     FROM lecture_attendance la
                     JOIN faces f ON f.id = la.person_id AND f.vendor_id = la.vendor_id
                    WHERE la.vendor_id = ? AND la.lecture_id = ? AND la.person_id = ?""",
                (vendor_id, lecture_id, person_id),
            )
            student = c.fetchone()
            current_status = str(_row_value(student, 0, "status") or "").lower()
            if (
                not student
                or current_status != requested_status
                or not is_active_student(
                    _row_value(student, 3, "student_status"),
                    _row_value(student, 4, "login_enabled"),
                )
            ):
                skipped += 1
                continue

            student_name = _row_value(student, 1, "name")
            custom_data = _row_value(student, 2, "custom_data")
            parent_phone, _ = _linked_parent_contact(c, vendor_id, person_id, custom_data)
            if not parent_phone or not _claim_lecture_delivery(
                c, conn, vendor_id, lecture_id, person_id, current_status, parent_phone,
            ):
                skipped += 1
                continue

            message = _render_configured_message(template, {
                "student_name": _message_field(student_name, "Student", 100),
                "status": current_status.title(),
                "subject": _message_field(subject, "Lecture", 120),
                "lecture_date": _message_field(lecture_date, "-", 30),
                "lecture_time": _message_field(lecture_time, "-", 30),
                "class_name": class_name,
                "faculty_name": _message_field(faculty_name, "Faculty", 100),
                "college_name": _message_field(college_name, "College", 140),
            })
            result = send_whatsapp_text(vendor_id, parent_phone, message)
            was_sent = bool(result and result.get("success") is True and result.get("messageId"))
            c.execute(
                """UPDATE lecture_whatsapp_deliveries
                   SET status = ?, message_id = ?, error = ?,
                       sent_at = CASE WHEN ? = 'sent' THEN CURRENT_TIMESTAMP ELSE sent_at END
                   WHERE vendor_id = ? AND lecture_id = ? AND person_id = ?
                     AND attendance_status = ? AND status = 'processing'""",
                (
                    "sent" if was_sent else "failed",
                    str((result or {}).get("messageId") or "")[:255] or None,
                    None if was_sent else str((result or {}).get("error") or "Delivery failed")[:500],
                    "sent" if was_sent else "failed",
                    vendor_id, lecture_id, person_id, current_status,
                ),
            )
            conn.commit()
            if was_sent:
                sent += 1
            else:
                failed += 1
        return {"status": "completed", "sent": sent, "failed": failed, "skipped": skipped}
    finally:
        conn.close()


def notify_lecture_parent_attendance_async(vendor_id, lecture_id, attendance_entries):
    """Queue parent messages without delaying the faculty attendance response."""
    entries_snapshot = [
        {"person_id": entry.get("person_id"), "status": entry.get("status", "present")}
        for entry in (attendance_entries or []) if isinstance(entry, dict)
    ]

    def worker():
        try:
            result = dispatch_lecture_parent_notifications(vendor_id, lecture_id, entries_snapshot)
            logger.info(
                "Lecture parent WhatsApp result vendor_id=%s lecture_id=%s status=%s sent=%s failed=%s skipped=%s reason=%s",
                vendor_id,
                lecture_id,
                (result or {}).get("status"),
                (result or {}).get("sent", 0),
                (result or {}).get("failed", 0),
                (result or {}).get("skipped", 0),
                (result or {}).get("reason", ""),
            )
        except Exception:
            logger.exception("Lecture parent WhatsApp notification failed for lecture %s", lecture_id)

    submit_whatsapp_job(worker)


def _claim_exam_delivery(cursor, conn, vendor_id, exam_session_id, person_id, attendance_status, phone):
    """Atomically claim one exam-status notification without duplicate sends."""
    cursor.execute(
        """INSERT INTO exam_whatsapp_deliveries
           (vendor_id, exam_session_id, person_id, attendance_status, recipient_phone, status, attempts)
           VALUES (?, ?, ?, ?, ?, 'queued', 0)
           ON CONFLICT(vendor_id, exam_session_id, person_id, attendance_status) DO NOTHING""",
        (vendor_id, exam_session_id, person_id, attendance_status, clean_phone_number(phone)),
    )
    conn.commit()
    cursor.execute(
        """UPDATE exam_whatsapp_deliveries
           SET status = 'processing', attempts = attempts + 1,
               attempted_at = CURRENT_TIMESTAMP, recipient_phone = ?, error = NULL
           WHERE vendor_id = ? AND exam_session_id = ? AND person_id = ?
             AND attendance_status = ? AND status IN ('queued', 'failed') AND attempts < 3""",
        (clean_phone_number(phone), vendor_id, exam_session_id, person_id, attendance_status),
    )
    claimed = int(cursor.rowcount or 0) == 1
    conn.commit()
    return claimed


def dispatch_exam_parent_notifications(vendor_id, exam_session_id, attendance_entries):
    """Send configured, idempotent parent WhatsApp notifications for an exam."""
    if not _vendor_has_feature(vendor_id, "bulk_image_attendance"):
        return {"status": "skipped", "reason": "Bulk attendance is not enabled"}
    settings = get_or_create_settings(vendor_id)
    enabled_statuses = _lecture_notification_statuses(settings)
    if not settings or not settings.get("lecture_parent_alerts") or not enabled_statuses:
        return {"status": "skipped", "reason": "Parent attendance notifications are disabled"}
    if not whatsapp_instance_is_connected(vendor_id, settings.get("status")):
        return {"status": "skipped", "reason": "WhatsApp is disconnected"}

    normalized_entries = {}
    for entry in attendance_entries or []:
        try:
            person_id = int(entry.get("person_id"))
            status = str(entry.get("status") or "present").strip().lower()
        except (AttributeError, TypeError, ValueError):
            continue
        if person_id > 0 and status in enabled_statuses:
            normalized_entries[person_id] = status
    if not normalized_entries:
        return {"status": "skipped", "reason": "No configured attendance statuses were marked"}

    conn = get_db()
    sent = failed = skipped = 0
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT e.paper_name, e.exam_name, e.exam_date, e.start_time, e.room,
                      e.invigilator_username, v.company_name
                 FROM academic_exam_sessions e
                 JOIN vendors v ON v.id = e.vendor_id
                WHERE e.id = ? AND e.vendor_id = ?""",
            (exam_session_id, vendor_id),
        )
        exam = cursor.fetchone()
        if not exam:
            return {"status": "skipped", "reason": "Examination room was not found"}

        paper_name = _row_value(exam, 0, "paper_name")
        exam_name = _row_value(exam, 1, "exam_name")
        exam_date = _row_value(exam, 2, "exam_date")
        exam_time = _row_value(exam, 3, "start_time")
        room = _row_value(exam, 4, "room")
        invigilator = _row_value(exam, 5, "invigilator_username")
        college_name = _row_value(exam, 6, "company_name")
        configured_template = str(settings.get("lecture_parent_template") or "")[:4000]
        template = (
            DEFAULT_EXAM_PARENT_TEMPLATE
            if not configured_template or configured_template == DEFAULT_LECTURE_PARENT_TEMPLATE
            else configured_template
        )

        for person_id, requested_status in normalized_entries.items():
            cursor.execute(
                """SELECT a.status, f.name, f.custom_data, f.student_status, f.login_enabled
                     FROM academic_exam_attendance a
                     JOIN faces f ON f.id = a.person_id AND f.vendor_id = a.vendor_id
                    WHERE a.vendor_id = ? AND a.exam_session_id = ? AND a.person_id = ?""",
                (vendor_id, exam_session_id, person_id),
            )
            student = cursor.fetchone()
            current_status = str(_row_value(student, 0, "status") or "").lower()
            if (
                not student
                or current_status != requested_status
                or not is_active_student(
                    _row_value(student, 3, "student_status"),
                    _row_value(student, 4, "login_enabled"),
                )
            ):
                skipped += 1
                continue

            student_name = _row_value(student, 1, "name")
            custom_data = _row_value(student, 2, "custom_data")
            parent_phone, _ = _linked_parent_contact(cursor, vendor_id, person_id, custom_data)
            if not parent_phone or not _claim_exam_delivery(
                cursor, conn, vendor_id, exam_session_id, person_id, current_status, parent_phone,
            ):
                skipped += 1
                continue

            message = _render_configured_message(template, {
                "student_name": _message_field(student_name, "Student", 100),
                "status": current_status.title(),
                "subject": _message_field(paper_name or exam_name, "Examination", 120),
                "lecture_date": _message_field(exam_date, "-", 30),
                "lecture_time": _message_field(exam_time, "-", 30),
                "class_name": _message_field(room, "Examination room", 100),
                "faculty_name": _message_field(invigilator, "Invigilator", 100),
                "college_name": _message_field(college_name, "College", 140),
            })
            result = send_whatsapp_text(vendor_id, parent_phone, message)
            was_sent = bool(result and result.get("success") is True and result.get("messageId"))
            cursor.execute(
                """UPDATE exam_whatsapp_deliveries
                   SET status = ?, message_id = ?, error = ?,
                       sent_at = CASE WHEN ? = 'sent' THEN CURRENT_TIMESTAMP ELSE sent_at END
                   WHERE vendor_id = ? AND exam_session_id = ? AND person_id = ?
                     AND attendance_status = ? AND status = 'processing'""",
                (
                    "sent" if was_sent else "failed",
                    str((result or {}).get("messageId") or "")[:255] or None,
                    None if was_sent else str((result or {}).get("error") or "Delivery failed")[:500],
                    "sent" if was_sent else "failed",
                    vendor_id, exam_session_id, person_id, current_status,
                ),
            )
            conn.commit()
            if was_sent:
                sent += 1
            else:
                failed += 1
        return {"status": "completed", "sent": sent, "failed": failed, "skipped": skipped}
    finally:
        conn.close()


def notify_exam_parent_attendance_async(vendor_id, exam_session_id, attendance_entries):
    """Queue exam parent messages after the attendance transaction commits."""
    entries_snapshot = [
        {"person_id": entry.get("person_id"), "status": entry.get("status", "present")}
        for entry in (attendance_entries or []) if isinstance(entry, dict)
    ]

    def worker():
        try:
            result = dispatch_exam_parent_notifications(vendor_id, exam_session_id, entries_snapshot)
            logger.info(
                "Exam parent WhatsApp result vendor_id=%s exam_session_id=%s status=%s sent=%s failed=%s skipped=%s reason=%s",
                vendor_id,
                exam_session_id,
                (result or {}).get("status"),
                (result or {}).get("sent", 0),
                (result or {}).get("failed", 0),
                (result or {}).get("skipped", 0),
                (result or {}).get("reason", ""),
            )
        except Exception:
            logger.exception(
                "Exam parent WhatsApp notification failed for examination room %s",
                exam_session_id,
            )

    return submit_whatsapp_job(worker)


def dispatch_leave_event_notification(vendor_id, leave_request_id, status_update):
    """Send one configured WhatsApp leave notification synchronously."""
    from utils import vendor_has_feature
    if not vendor_has_feature(vendor_id, "whatsapp_alerts"):
        return {"status": "skipped", "reason": "WhatsApp alerts are not enabled"}

    settings = get_or_create_settings(vendor_id)
    if not settings or not settings.get("auto_leave_alerts"):
        return {"status": "skipped", "reason": "Automatic leave alerts are disabled"}
    if not whatsapp_instance_is_connected(vendor_id, settings.get("status")):
        return {"status": "skipped", "reason": "WhatsApp is disconnected"}

    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("""
            SELECT lr.leave_type, lr.start_date, lr.end_date, lr.reason, lr.final_status,
                   f.name, f.phone, f.department, f.custom_data, lr.student_id,
                   lr.start_time, lr.end_time, lr.cancellation_reason, lr.cancellation_status,
                   f.id AS face_id, f.student_status, f.login_enabled
            FROM leave_requests lr
            LEFT JOIN faces f ON f.id = lr.student_id AND f.vendor_id = lr.vendor_id
            WHERE lr.id = ? AND lr.vendor_id = ?
        """, (leave_request_id, vendor_id))
        row = c.fetchone()
        if not row:
            return {"status": "skipped", "reason": "Leave request was not found"}

        leave_type = _row_value(row, 0, "leave_type")
        start_date = _row_value(row, 1, "start_date")
        end_date = _row_value(row, 2, "end_date")
        reason = _row_value(row, 3, "reason")
        final_status = _row_value(row, 4, "final_status")
        student_name = _row_value(row, 5, "name")
        student_phone = _row_value(row, 6, "phone")
        custom_data = _row_value(row, 8, "custom_data")
        person_id = _row_value(row, 9, "student_id")
        start_time = _row_value(row, 10, "start_time")
        end_time = _row_value(row, 11, "end_time")
        cancellation_reason = _row_value(row, 12, "cancellation_reason")
        face_id = _row_value(row, 14, "face_id")
        student_status = _row_value(row, 15, "student_status")
        login_enabled = _row_value(row, 16, "login_enabled")
        if face_id is None or not is_active_student(student_status, login_enabled):
            return {"status": "skipped", "reason": "Student is not active"}
        status_label = re.sub(r"[\s-]+", "_", str(status_update or "").strip().upper())

        if status_label == "RAISED":
            parent_phone, parent_language = _linked_parent_contact(c, vendor_id, person_id, custom_data)
            if not parent_phone:
                return {"status": "skipped", "reason": "No linked parent WhatsApp number"}
            template = _parent_message_template(
                vendor_id,
                "leave_request",
                "parent_leave_request_template",
                DEFAULT_PARENT_LEAVE_REQUEST_TEMPLATE,
                parent_language,
            )
            if template is None:
                return {"status": "skipped", "reason": "Parent leave-request WhatsApp notification is disabled"}
            message = _render_configured_message(
                template,
                {
                    "student_name": _message_field(student_name, "Student", 100),
                    "request_id": int(leave_request_id),
                    "leave_type": _message_field(str(leave_type or "Leave").replace("_", " ").title(), "Leave", 80),
                    "start_date": _message_field(start_date, "-", 20),
                    "end_date": _message_field(end_date, "-", 20),
                    "start_time": _message_field(start_time, "10:00", 20),
                    "end_time": _message_field(end_time, "18:00", 20),
                    "reason": _message_field(reason, "Not provided"),
                    "parent_portal_link": _parent_portal_leave_link(vendor_id),
                },
            )
            result = send_whatsapp_text(vendor_id, parent_phone, message)
            return {
                "status": "sent" if result and not result.get("error") and result.get("success", True) is not False else "failed",
                "recipient": clean_phone_number(parent_phone),
                "result": result,
            }

        if status_label == "CANCELLATION_REQUESTED":
            parent_phone, parent_language = _linked_parent_contact(c, vendor_id, person_id, custom_data)
            if not parent_phone:
                return {"status": "skipped", "reason": "No linked parent WhatsApp number"}
            template = _parent_message_template(
                vendor_id,
                "leave_cancellation",
                "parent_leave_cancellation_template",
                DEFAULT_PARENT_LEAVE_CANCELLATION_TEMPLATE,
                parent_language,
            )
            if template is None:
                return {"status": "skipped", "reason": "Parent leave-cancellation WhatsApp notification is disabled"}
            message = _render_configured_message(
                template,
                {
                    "student_name": _message_field(student_name, "Student", 100),
                    "request_id": int(leave_request_id),
                    "leave_type": _message_field(str(leave_type or "Leave").replace("_", " ").title(), "Leave", 80),
                    "start_date": _message_field(start_date, "-", 20),
                    "end_date": _message_field(end_date, "-", 20),
                    "cancellation_reason": _message_field(cancellation_reason, "Not provided"),
                    "parent_portal_link": _parent_portal_leave_link(vendor_id),
                },
            )
            result = send_whatsapp_text(vendor_id, parent_phone, message)
            return {
                "status": "sent" if result and not result.get("error") and result.get("success", True) is not False else "failed",
                "recipient": clean_phone_number(parent_phone),
                "result": result,
            }

        if status_label in {"CANCELLATION_APPROVED", "CANCELLATION_REJECTED"}:
            if not student_phone:
                return {"status": "skipped", "reason": "Student phone is unavailable"}
            approved = status_label == "CANCELLATION_APPROVED"
            message = (
                f"{'✅' if approved else '❌'} *Leave Cancellation {'Approved' if approved else 'Rejected'}*\n\n"
                f"Dear {_message_field(student_name, 'Student', 100)},\n"
                f"Your request to cancel leave request *#{int(leave_request_id)}* has been "
                f"*{'approved' if approved else 'rejected'}* by your parent/guardian.\n\n"
                f"📝 *Leave:* {_message_field(str(leave_type or 'Leave').replace('_', ' ').title(), 'Leave', 80)}\n"
                f"📅 *Dates:* {_message_field(start_date, '-', 20)} to {_message_field(end_date, '-', 20)}\n"
                f"📄 *Cancellation Reason:* {_message_field(cancellation_reason, 'Not provided')}\n"
                f"📊 *Result:* {'The leave has been cancelled.' if approved else 'The original leave remains active.'}\n\n"
                "_TapInX Attendance & Leave Portal · Powered by OpenVisionX_"
            )
            result = send_whatsapp_text(vendor_id, student_phone, message)
            return {
                "status": "sent" if result and not result.get("error") and result.get("success", True) is not False else "failed",
                "recipient": clean_phone_number(student_phone),
                "result": result,
            }

        if status_label in {"APPROVED", "LEAVE_APPROVED"}:
            if str(final_status or "").strip().lower() != "approved":
                return {"status": "skipped", "reason": "Leave approval cycle is not complete"}
            alert_settings = _hostel_alert_settings_safe(vendor_id)
            recipient_mode = str(alert_settings.get("leave_approved_recipient") or "both").strip().lower()
            if recipient_mode not in {"student", "parent", "both"}:
                recipient_mode = "both"

            targets = []
            seen_digits = set()

            def _add_target(phone_val, language_code):
                cleaned = clean_phone_number(phone_val)
                if cleaned and cleaned not in seen_digits:
                    seen_digits.add(cleaned)
                    targets.append((phone_val, language_code))

            if recipient_mode in {"student", "both"}:
                _add_target(student_phone, "en")
            if recipient_mode in {"parent", "both"}:
                parent_phone, parent_language = _linked_parent_contact(c, vendor_id, person_id, custom_data)
                _add_target(parent_phone, parent_language)

            if not targets:
                return {"status": "skipped", "reason": "No recipient WhatsApp number available"}

            values = {
                "student_name": _message_field(student_name, "Student", 100),
                "request_id": int(leave_request_id),
                "leave_type": _message_field(str(leave_type or "Leave").replace("_", " ").title(), "Leave", 80),
                "start_date": _message_field(start_date, "-", 20),
                "end_date": _message_field(end_date, "-", 20),
                "start_time": _message_field(start_time, "10:00", 20),
                "end_time": _message_field(end_time, "18:00", 20),
                "reason": _message_field(reason, "Not provided"),
            }
            sent_recipients = []
            last_result = None
            disabled = False
            for phone_val, lang in targets:
                template = _parent_message_template(
                    vendor_id,
                    "leave_approved",
                    "parent_leave_approved_template",
                    DEFAULT_LEAVE_APPROVED_TEMPLATE,
                    lang,
                    alert_settings=alert_settings or None,
                )
                if template is None:
                    disabled = True
                    continue
                message = _render_configured_message(template, values)
                res = send_whatsapp_text(vendor_id, phone_val, message)
                last_result = res
                if res and not res.get("error") and res.get("success", True) is not False:
                    sent_recipients.append(clean_phone_number(phone_val))

            if disabled and not sent_recipients and last_result is None:
                return {"status": "skipped", "reason": "Leave approval WhatsApp notification is disabled"}
            return {
                "status": "sent" if sent_recipients else "failed",
                "recipient": sent_recipients[0] if len(sent_recipients) == 1 else (sent_recipients or clean_phone_number(targets[0][0])),
                "recipients": sent_recipients,
                "result": last_result,
            }

        status_icon = "❌" if status_label == "REJECTED" else "ℹ️"
        message = (
            f"{status_icon} *Leave Request Update: {status_label}*\n\n"
            f"👤 *Employee / Student:* {_message_field(student_name, 'Student', 100)}\n"
            f"📝 *Type:* {_message_field(str(leave_type or 'Leave').replace('_', ' ').title(), 'Leave', 80)}\n"
            f"📅 *Duration:* {_message_field(start_date, '-', 20)} to {_message_field(end_date, '-', 20)}\n"
            f"📊 *Status:* {status_label}\n\n"
            "_TapInX Workforce Portal._"
        )
        if not student_phone:
            return {"status": "skipped", "reason": "Student phone is unavailable"}
        result = send_whatsapp_text(vendor_id, student_phone, message)
        return {
            "status": "sent" if result and not result.get("error") and result.get("success", True) is not False else "failed",
            "recipient": clean_phone_number(student_phone),
            "result": result,
        }
    finally:
        conn.close()


# --- Automated Operational Event Dispatchers (Async Background Threads) ---

def notify_punch_event_async(vendor_id, person_id, punch_type, timestamp, is_late=0, location="Kiosk"):
    """Background thread worker to send attendance punch alert."""
    def worker():
        try:
            from utils import vendor_has_feature
            if not vendor_has_feature(vendor_id, "whatsapp_alerts"):
                return

            settings = get_or_create_settings(vendor_id)
            if (
                not settings
                or not settings.get('auto_punch_alerts')
                or not whatsapp_instance_is_connected(vendor_id, settings.get('status'))
            ):
                return

            conn = get_db()
            c = conn.cursor()
            c.execute("""
                SELECT name, phone, department,
                       student_status, login_enabled
                FROM faces WHERE id = ? AND vendor_id = ?
            """, (person_id, vendor_id))
            person = c.fetchone()
            if not person:
                conn.close()
                return

            if not is_active_student(
                person[3] if not hasattr(person, 'keys') else person['student_status'],
                person[4] if not hasattr(person, 'keys') else person['login_enabled'],
            ):
                conn.close()
                return
            
            p_name = person[0] if not hasattr(person, 'keys') else person['name']
            p_phone = person[1] if not hasattr(person, 'keys') else person['phone']
            p_dept = person[2] if not hasattr(person, 'keys') else person['department']

            # Format timestamp nicely
            if isinstance(timestamp, str):
                try:
                    dt = datetime.fromisoformat(timestamp.replace('Z', ''))
                    ts_label = dt.strftime('%I:%M %p, %d-%b-%Y')
                except Exception:
                    ts_label = timestamp
            elif hasattr(timestamp, 'strftime'):
                ts_label = timestamp.strftime('%I:%M %p, %d-%b-%Y')
            else:
                ts_label = str(timestamp)

            action_label = "Checked In" if str(punch_type).upper() in ("CHECK_IN", "IN", "PUNCH IN") else "Checked Out"
            late_text = "\n⚠️ *Notice: Late mark recorded.*" if is_late else ""

            msg = (
                f"✅ *TapInX Attendance Verified*\n\n"
                f"👤 *Person:* {p_name}\n"
                f"🏢 *Department:* {p_dept or 'General'}\n"
                f"🕒 *Time:* {ts_label}\n"
                f"📍 *Status:* {action_label}{late_text}\n\n"
                f"_Automated notification from TapInX Biometric System._"
            )

            # 1. Send to Employee
            if p_phone:
                send_whatsapp_text(vendor_id, p_phone, msg)

            # 2. Check if Parent Alert is needed (Student/Campus vertical)
            try:
                c.execute("""
                    SELECT pu.contact_phone 
                    FROM student_parents sp
                    JOIN parent_users pu ON sp.parent_id = pu.id
                    WHERE sp.person_id = ? AND sp.vendor_id = ?
                    LIMIT 1
                """, (person_id, vendor_id))
                parent_row = c.fetchone()
                if parent_row:
                    parent_phone = parent_row[0] if not hasattr(parent_row, 'keys') else parent_row['contact_phone']
                    if parent_phone:
                        parent_msg = (
                            f"🏫 *Campus Attendance Alert*\n\n"
                            f"Dear Parent,\n"
                            f"Your ward *{p_name}* has {action_label.lower()} at *{ts_label}*.\n\n"
                            f"_TapInX Campus Safety Monitoring._"
                        )
                        send_whatsapp_text(vendor_id, parent_phone, parent_msg)
            except Exception as e:
                logger.warning(f"Failed to query student_parents for WhatsApp: {e}")

            conn.close()
        except Exception as e:
            logger.error(f"Error in notify_punch_event_async worker: {e}", exc_info=True)

    submit_whatsapp_job(worker)


def notify_leave_event_async(vendor_id, leave_request_id, status_update):
    """Background thread worker for leave & gate-pass updates."""
    def worker():
        try:
            dispatch_leave_event_notification(vendor_id, leave_request_id, status_update)
        except Exception as e:
            logger.error(f"Error in notify_leave_event_async worker: {e}", exc_info=True)

    submit_whatsapp_job(worker)


def notify_advance_event_async(vendor_id, advance_id, status_update):
    """Background thread worker for Owner Advance updates."""
    def worker():
        try:
            from utils import vendor_has_feature
            if not vendor_has_feature(vendor_id, "whatsapp_alerts"):
                return

            settings = get_or_create_settings(vendor_id)
            if (
                not settings
                or not settings.get('auto_advance_alerts')
                or not whatsapp_instance_is_connected(vendor_id, settings.get('status'))
            ):
                return

            conn = get_db()
            c = conn.cursor()
            c.execute("""
                SELECT a.amount, a.reason, a.status, f.name, f.phone
                FROM advances a
                LEFT JOIN faces f ON f.id = a.person_id
                WHERE a.id = ? AND a.vendor_id = ?
            """, (advance_id, vendor_id))
            row = c.fetchone()
            if not row:
                conn.close()
                return

            amount = row[0] if not hasattr(row, 'keys') else row['amount']
            reason = row[1] if not hasattr(row, 'keys') else row['reason']
            p_name = row[3] if not hasattr(row, 'keys') else row['name']
            p_phone = row[4] if not hasattr(row, 'keys') else row['phone']

            status_label = str(status_update).upper()
            status_icon = "💰" if status_label == "APPROVED" else "ℹ️"

            msg = (
                f"{status_icon} *Salary Advance Request: {status_label}*\n\n"
                f"👤 *Employee:* {p_name}\n"
                f"💵 *Amount:* ₹{amount:,.2f}\n"
                f"📝 *Note:* {reason or 'Personal advance'}\n"
                f"📊 *Status:* {status_label}\n\n"
                f"_TapInX Executive Finance Management._"
            )

            if p_phone:
                send_whatsapp_text(vendor_id, p_phone, msg)

            conn.close()
        except Exception as e:
            logger.error(f"Error in notify_advance_event_async worker: {e}", exc_info=True)

    submit_whatsapp_job(worker)
