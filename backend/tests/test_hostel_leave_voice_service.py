import sqlite3
from datetime import datetime

import pytest

from services.hostel_leave_voice_service import (
    DEFAULT_DEPARTURE_VOICE,
    DEFAULT_RETURN_VOICE,
    resolve_hostel_leave_voice,
    validate_voice_template,
)


def _database():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE hostel_alert_settings (
        vendor_id INTEGER PRIMARY KEY,
        leave_checkout_voice_enabled INTEGER,
        leave_checkout_voice_template TEXT,
        leave_return_voice_enabled INTEGER,
        leave_return_voice_template TEXT
    )""")
    conn.execute("""CREATE TABLE leave_requests (
        id INTEGER PRIMARY KEY, vendor_id INTEGER, student_id INTEGER,
        start_date TEXT, start_time TEXT, end_date TEXT, end_time TEXT, final_status TEXT
    )""")
    conn.execute(
        "INSERT INTO hostel_alert_settings VALUES (1, 1, ?, 1, ?)",
        (DEFAULT_DEPARTURE_VOICE, DEFAULT_RETURN_VOICE),
    )
    return conn


def test_approved_leave_checkout_uses_short_configured_greeting():
    conn = _database()
    conn.execute("INSERT INTO leave_requests VALUES (10, 1, 5, '2026-12-15', '17:00', '2026-12-16', '08:00', 'approved')")
    event, message = resolve_hostel_leave_voice(
        conn.cursor(), 1, 5, "Aarav", datetime(2026, 12, 15, 18, 0), "CHECK_OUT"
    )
    assert event == "leave_departure"
    assert message == "Safe journey, Aarav."


def test_return_greeting_requires_completed_leave_transition():
    conn = _database()
    assert resolve_hostel_leave_voice(
        conn.cursor(), 1, 5, "Aarav", datetime(2026, 12, 15, 18, 0), "CHECK_IN"
    ) == (None, None)
    assert resolve_hostel_leave_voice(
        conn.cursor(), 1, 5, "Aarav", datetime(2026, 12, 15, 18, 0), "CHECK_IN", 10
    ) == ("leave_return", "Welcome back, Aarav.")


def test_non_leave_checkout_keeps_normal_attendance_greeting():
    conn = _database()
    assert resolve_hostel_leave_voice(
        conn.cursor(), 1, 5, "Aarav", datetime(2026, 12, 15, 18, 0), "CHECK_OUT"
    ) == (None, None)


def test_checkout_before_approved_leave_start_keeps_normal_greeting():
    conn = _database()
    conn.execute("INSERT INTO leave_requests VALUES (10, 1, 5, '2026-12-15', '18:30', '2026-12-16', '08:00', 'approved')")
    assert resolve_hostel_leave_voice(
        conn.cursor(), 1, 5, "Aarav", datetime(2026, 12, 15, 18, 0), "CHECK_OUT"
    ) == (None, None)


def test_voice_template_is_short_and_supports_only_student_name():
    assert validate_voice_template("Hi {student_name}.", DEFAULT_DEPARTURE_VOICE) == "Hi {student_name}."
    with pytest.raises(ValueError, match="80 characters"):
        validate_voice_template("x" * 81, DEFAULT_DEPARTURE_VOICE)
    with pytest.raises(ValueError, match="only the"):
        validate_voice_template("Hi {unknown}.", DEFAULT_DEPARTURE_VOICE)
