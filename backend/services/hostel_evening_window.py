"""Time-window calculation for hostel evening verification.

This is intentionally independent of gate movement and device ingestion. A
round belongs to the local date on which it starts, including overnight rounds.
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _parse_time(value):
    if (not isinstance(value, str) or len(value) != 5 or value[2] != ":"
            or not value[:2].isascii() or not value[:2].isdigit()
            or not value[3:].isascii() or not value[3:].isdigit()):
        raise ValueError("Time must use HH:MM format")
    try:
        hour, minute = int(value[:2]), int(value[3:])
        return time(hour, minute)
    except (TypeError, ValueError) as exc:
        raise ValueError("Time must use HH:MM format") from exc


def evening_round_date(instant, start, end, timezone_name):
    """Return the round's local start date when instant is in [start, end).

    The caller supplies an aware instant; naive device times must first be
    resolved using the event's trusted source timezone.
    """
    if not isinstance(instant, datetime) or instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("An aware event timestamp is required")
    start_time, end_time = _parse_time(start), _parse_time(end)
    if start_time == end_time:
        raise ValueError("Start and end times must differ")
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ValueError("Invalid time zone") from exc
    local = instant.astimezone(zone)
    current = local.time().replace(tzinfo=None)
    if start_time < end_time:
        return local.date() if start_time <= current < end_time else None
    if current >= start_time:
        return local.date()
    if current < end_time:
        return local.date() - timedelta(days=1)
    return None
