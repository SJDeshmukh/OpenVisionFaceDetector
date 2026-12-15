"""Timezone-aware validation for leave departure times."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = "Asia/Kolkata"
SAME_DAY_TIME_ERROR = (
    "For a leave starting today, choose a start time later than the current time."
)


def parse_leave_date(value, field_name):
    """Parse an API date without accepting timestamps or ambiguous formats."""
    try:
        return date.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must use YYYY-MM-DD format") from exc


def parse_leave_time(value, field_name="Start time"):
    """Parse the normalized HH:MM values stored by the leave API."""
    try:
        return time.fromisoformat(str(value or "").strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must use 24-hour HH:MM format") from exc


def validate_leave_start_time(start_date, start_time, timezone_name=None, now=None):
    """Reject same-day departure times that are not strictly in the future."""
    start_day = parse_leave_date(start_date, "Start date")
    start_clock = parse_leave_time(start_time)
    try:
        tenant_timezone = ZoneInfo(str(timezone_name or DEFAULT_TIMEZONE))
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        tenant_timezone = ZoneInfo(DEFAULT_TIMEZONE)

    current = now or datetime.now(tenant_timezone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=tenant_timezone)
    else:
        current = current.astimezone(tenant_timezone)

    requested = datetime.combine(start_day, start_clock, tzinfo=tenant_timezone)
    if start_day == current.date() and requested <= current:
        raise ValueError(SAME_DAY_TIME_ERROR)
    return requested


def resolve_leave_timezone(cursor, vendor_id):
    """Use the hostel timezone when configured, otherwise use the product default."""
    cursor.execute(
        "SELECT timezone FROM hostel_alert_settings WHERE vendor_id = ?",
        (vendor_id,),
    )
    row = cursor.fetchone()
    if not row:
        return DEFAULT_TIMEZONE
    if hasattr(row, "keys"):
        return row["timezone"] or DEFAULT_TIMEZONE
    return row[0] or DEFAULT_TIMEZONE
