"""Short, tenant-configurable kiosk greetings for hostel leave movements."""

from datetime import datetime, time


DEFAULT_DEPARTURE_VOICE = "Safe journey, {student_name}."
DEFAULT_RETURN_VOICE = "Welcome back, {student_name}."
MAX_VOICE_TEMPLATE_LENGTH = 80


def validate_voice_template(value, default):
    text = str(value or "").strip() or default
    if len(text) > MAX_VOICE_TEMPLATE_LENGTH:
        raise ValueError(f"Voice greetings must be {MAX_VOICE_TEMPLATE_LENGTH} characters or fewer")
    unknown = text.replace("{student_name}", "")
    if "{" in unknown or "}" in unknown:
        raise ValueError("Voice greetings support only the {student_name} field")
    return text


def _render(template, student_name):
    name = str(student_name or "Student").strip()[:60] or "Student"
    return str(template).replace("{student_name}", name)[:140]


def resolve_hostel_leave_voice(cursor, vendor_id, person_id, student_name,
                               event_time, event_status, completed_leave_id=None):
    """Return ``(event, message)`` only for confirmed approved-leave movement."""
    if not vendor_id or not person_id or not isinstance(event_time, datetime):
        return None, None
    cursor.execute(
        """SELECT leave_checkout_voice_enabled, leave_checkout_voice_template,
                  leave_return_voice_enabled, leave_return_voice_template
           FROM hostel_alert_settings WHERE vendor_id = ?""",
        (vendor_id,),
    )
    row = cursor.fetchone()
    if not row:
        return None, None
    values = dict(row) if hasattr(row, "keys") else {
        "leave_checkout_voice_enabled": row[0],
        "leave_checkout_voice_template": row[1],
        "leave_return_voice_enabled": row[2],
        "leave_return_voice_template": row[3],
    }
    status = str(event_status or "").upper()
    if status == "CHECK_IN" and completed_leave_id:
        if not values.get("leave_return_voice_enabled"):
            return None, None
        template = values.get("leave_return_voice_template") or DEFAULT_RETURN_VOICE
        return "leave_return", _render(template, student_name)
    if status != "CHECK_OUT" or not values.get("leave_checkout_voice_enabled"):
        return None, None

    event_date = event_time.date().isoformat()
    cursor.execute(
        """SELECT id, start_date, start_time, end_date, end_time FROM leave_requests
           WHERE vendor_id = ? AND student_id = ?
             AND LOWER(TRIM(COALESCE(final_status, ''))) = 'approved'
             AND SUBSTR(CAST(start_date AS TEXT), 1, 10) <= ?
             AND SUBSTR(CAST(end_date AS TEXT), 1, 10) >= ?
           ORDER BY start_date DESC, id DESC LIMIT 1""",
        (vendor_id, person_id, event_date, event_date),
    )
    leave = cursor.fetchone()
    if not leave:
        return None, None
    start_date = leave[1] if not hasattr(leave, "keys") else leave["start_date"]
    start_time = leave[2] if not hasattr(leave, "keys") else leave["start_time"]
    try:
        start_day = datetime.fromisoformat(str(start_date)[:10]).date()
        start_clock = time.fromisoformat(str(start_time or "00:00")[:8])
        if event_time.replace(tzinfo=None) < datetime.combine(start_day, start_clock):
            return None, None
    except (TypeError, ValueError):
        return None, None
    template = values.get("leave_checkout_voice_template") or DEFAULT_DEPARTURE_VOICE
    return "leave_departure", _render(template, student_name)
