"""Tenant-scoped, transaction-owned storage for hostel evening rounds.

Callers must authenticate the device, validate the event timestamp, and commit
or roll back the transaction. Configuration is versioned for offline replay.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.hostel_evening_window import evening_round_date, _parse_time


def _utc_naive(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware UTC event timestamp is required")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def save_schedule(cursor, vendor_id, enabled, start, end, timezone_name, actor, effective_at):
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    start_time, end_time = _parse_time(start), _parse_time(end)
    if start_time == end_time:
        raise ValueError("Start and end times must differ")
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError("Invalid time zone") from exc
    if not vendor_id or not str(actor or '').strip():
        raise ValueError("Vendor and administrator are required")
    cursor.execute(
        """INSERT INTO hostel_evening_config_versions
           (vendor_id, enabled, start_time, end_time, timezone, effective_from_utc, changed_by)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (vendor_id, enabled, start, end, timezone_name, _utc_naive(effective_at), str(actor).strip()),
    )


def schedule_at(cursor, vendor_id, instant):
    cursor.execute(
        """SELECT id, enabled, start_time, end_time, timezone, effective_from_utc
           FROM hostel_evening_config_versions
           WHERE vendor_id = ? AND effective_from_utc <= ?
           ORDER BY effective_from_utc DESC, id DESC LIMIT 1""",
        (vendor_id, _utc_naive(instant)),
    )
    row = cursor.fetchone()
    if not row:
        return None
    keys = ("id", "enabled", "start_time", "end_time", "timezone", "effective_from_utc")
    if isinstance(row, dict):
        return {key: row.get(key) for key in keys}
    if hasattr(row, "keys"):
        return {key: row[key] for key in keys}
    return dict(zip(keys, row))


def record_verification(cursor, vendor_id, person_id, scan_time, received_at, source_event_id, device_id=None):
    """Record one verification per resident/round; never alter gate movement."""
    source_event_id = str(source_event_id or '').strip()
    if not vendor_id or not person_id or not source_event_id or len(source_event_id) > 255:
        raise ValueError("Vendor, resident and a valid scan identifier are required")
    cursor.execute("SELECT 1 FROM faces WHERE vendor_id = ? AND id = ?", (vendor_id, person_id))
    if cursor.fetchone() is None:
        raise ValueError("Resident is not registered to this hostel")
    config = schedule_at(cursor, vendor_id, scan_time)
    if not config or not config["enabled"]:
        raise ValueError("Evening attendance was not configured at scan time")
    round_date = evening_round_date(scan_time, config["start_time"], config["end_time"], config["timezone"])
    if round_date is None:
        raise ValueError("Scan is outside the evening attendance window")
    cursor.execute(
        """INSERT INTO hostel_evening_verifications
           (vendor_id, person_id, config_id, round_date, verified_at_utc, received_at_utc, device_id, source_event_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
        (vendor_id, person_id, config["id"], round_date.isoformat(), _utc_naive(scan_time),
         _utc_naive(received_at), device_id, source_event_id),
    )
    recorded = cursor.rowcount == 1
    if not recorded:
        cursor.execute(
            "SELECT person_id, round_date FROM hostel_evening_verifications WHERE vendor_id = ? AND source_event_id = ?",
            (vendor_id, source_event_id),
        )
        existing = cursor.fetchone()
        if existing and (str(existing[0]) != str(person_id) or str(existing[1]) != round_date.isoformat()):
            raise ValueError("Scan identifier is already assigned to another verification")
        if not existing:
            cursor.execute(
                "SELECT 1 FROM hostel_evening_verifications WHERE vendor_id = ? AND person_id = ? AND round_date = ?",
                (vendor_id, person_id, round_date.isoformat()),
            )
            if cursor.fetchone() is None:
                raise ValueError("Unable to record evening verification")
    return {"recorded": recorded, "round_date": round_date.isoformat(), "config_id": config["id"]}
