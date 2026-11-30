import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services import evolution_whatsapp_service as whatsapp


def _connection_factory(path):
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
    return connect


def _create_database(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT, phone TEXT,
            department TEXT, custom_data TEXT
        );
        CREATE TABLE leave_requests (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, student_id INTEGER,
            leave_type TEXT, reason TEXT, start_date TEXT, end_date TEXT,
            start_time TEXT, end_time TEXT, final_status TEXT
        );
        CREATE TABLE parent_users (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, contact_phone TEXT,
            selected_person_id INTEGER
        );
        CREATE TABLE student_parents (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER,
            parent_id INTEGER
        );
        """
    )
    conn.execute(
        "INSERT INTO faces VALUES (?, ?, ?, ?, ?, ?)",
        (10, 7, "Student One", "9000000001", "Science", "{}"),
    )
    conn.execute(
        "INSERT INTO leave_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (101, 7, 10, "home_leave", "Family *function*", "2026-12-01", "2026-12-03", "09:00", "18:00", "pending"),
    )
    conn.execute(
        "INSERT INTO parent_users VALUES (?, ?, ?, ?)",
        (20, 7, "9000000002", 10),
    )
    conn.execute(
        "INSERT INTO student_parents VALUES (?, ?, ?, ?)",
        (30, 7, 10, 20),
    )
    conn.commit()
    conn.close()


def test_raised_leave_alert_goes_to_linked_parent_with_portal_link(tmp_path, monkeypatch):
    db_path = tmp_path / "parent-leave-whatsapp.db"
    _create_database(db_path)
    sent = []

    monkeypatch.setattr(whatsapp, "get_db", _connection_factory(db_path))
    monkeypatch.setattr(
        whatsapp,
        "get_or_create_settings",
        lambda _vendor_id: {"auto_leave_alerts": 1, "status": "connected"},
    )
    monkeypatch.setattr(
        whatsapp,
        "send_whatsapp_text",
        lambda vendor_id, phone, message: sent.append((vendor_id, phone, message)) or {"success": True},
    )
    monkeypatch.setitem(
        sys.modules,
        "utils",
        SimpleNamespace(
            vendor_has_feature=lambda vendor_id, feature: vendor_id == 7 and feature == "whatsapp_alerts",
            extract_parent_info_from_custom_data=lambda _raw: {"phone": ""},
        ),
    )
    monkeypatch.setenv("TAPINX_PORTAL_URL", "https://tapinx.in")

    result = whatsapp.dispatch_leave_event_notification(7, 101, "raised")

    assert result["status"] == "sent"
    assert len(sent) == 1
    vendor_id, phone, message = sent[0]
    assert (vendor_id, phone) == (7, "9000000002")
    assert "Student One" in message
    assert "Request:* #101" in message
    assert "https://www.tapinx.in/parent-login?vendor=7&redirect=%2Fparent%2Fleaves" in message
    assert "Family function" in message
    assert "9000000001" not in message


def test_raised_leave_alert_uses_safe_default_for_invalid_portal_url(monkeypatch):
    monkeypatch.setenv("TAPINX_PORTAL_URL", "file:///etc/passwd")
    assert whatsapp._parent_portal_leave_link(7) == (
        "https://www.tapinx.in/parent-login?vendor=7&redirect=%2Fparent%2Fleaves"
    )


def test_parent_leave_link_maps_api_apex_to_web_portal(monkeypatch):
    monkeypatch.setenv("TAPINX_PORTAL_URL", "https://tapinx.in")
    assert whatsapp._parent_portal_leave_link(9) == (
        "https://www.tapinx.in/parent-login?vendor=9&redirect=%2Fparent%2Fleaves"
    )


def test_leave_alert_is_skipped_when_tenant_feature_is_disabled(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "utils",
        SimpleNamespace(vendor_has_feature=lambda _vendor_id, _feature: False),
    )
    monkeypatch.setattr(
        whatsapp,
        "get_or_create_settings",
        lambda _vendor_id: (_ for _ in ()).throw(AssertionError("settings should not be loaded")),
    )

    result = whatsapp.dispatch_leave_event_notification(7, 101, "raised")

    assert result == {"status": "skipped", "reason": "WhatsApp alerts are not enabled"}
