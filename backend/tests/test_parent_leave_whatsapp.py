import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services import evolution_whatsapp_service as whatsapp


class _GatewayResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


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
            department TEXT, custom_data TEXT, student_status TEXT DEFAULT 'active',
            hostel_status TEXT DEFAULT 'resident', login_enabled INTEGER DEFAULT 1
        );
        CREATE TABLE leave_requests (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, student_id INTEGER,
            leave_type TEXT, reason TEXT, start_date TEXT, end_date TEXT,
            start_time TEXT, end_time TEXT, final_status TEXT,
            cancellation_reason TEXT, cancellation_status TEXT, is_cancellation INTEGER
        );
        CREATE TABLE parent_users (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, contact_phone TEXT,
            selected_person_id INTEGER, preferred_language TEXT DEFAULT 'en'
        );
        CREATE TABLE student_parents (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER,
            parent_id INTEGER
        );
        """
    )
    conn.execute(
        "INSERT INTO faces (id, vendor_id, name, phone, department, custom_data) VALUES (?, ?, ?, ?, ?, ?)",
        (10, 7, "Student One", "9000000001", "Science", "{}"),
    )
    conn.execute(
        "INSERT INTO leave_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (101, 7, 10, "home_leave", "Family *function*", "2026-12-01", "2026-12-03", "09:00", "18:00", "pending", None, None, 0),
    )
    conn.execute(
        "INSERT INTO parent_users VALUES (?, ?, ?, ?, ?)",
        (20, 7, "9000000002", 10, "en"),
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


def test_raised_leave_alert_uses_tenant_configured_template(tmp_path, monkeypatch):
    db_path = tmp_path / "configured-parent-leave-whatsapp.db"
    _create_database(db_path)
    sent = []
    _configure_enabled_dispatch(monkeypatch, db_path, sent)
    monkeypatch.setattr(
        whatsapp,
        "_parent_message_template",
        lambda vendor_id, event, key, default, language="en": (
            "Custom alert for {student_name}: request {request_id} ({leave_type}) {parent_portal_link}"
            if vendor_id == 7 and key == "parent_leave_request_template" else default
        ),
    )

    result = whatsapp.dispatch_leave_event_notification(7, 101, "raised")

    assert result["status"] == "sent"
    assert sent[0][2].startswith("Custom alert for Student One: request 101 (Home Leave)")
    assert "https://www.tapinx.in/parent-login?vendor=7" in sent[0][2]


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


def test_leave_whatsapp_is_skipped_for_graduated_student(tmp_path, monkeypatch):
    db_path = tmp_path / "inactive-parent-leave-whatsapp.db"
    _create_database(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """UPDATE faces
           SET student_status = 'graduated', hostel_status = 'left_hostel', login_enabled = 0
           WHERE id = 10"""
    )
    conn.commit()
    conn.close()
    sent = []
    _configure_enabled_dispatch(monkeypatch, db_path, sent)

    result = whatsapp.dispatch_leave_event_notification(7, 101, "raised")

    assert result == {"status": "skipped", "reason": "Student is not active"}
    assert sent == []


def _configure_enabled_dispatch(monkeypatch, db_path, sent):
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


def test_cancellation_request_alert_goes_to_linked_parent(tmp_path, monkeypatch):
    db_path = tmp_path / "parent-cancellation-whatsapp.db"
    _create_database(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE leave_requests SET cancellation_reason = ?, cancellation_status = ?, is_cancellation = 1 WHERE id = ?",
        ("Trip postponed *by college*", "pending", 101),
    )
    conn.commit()
    conn.close()
    sent = []
    _configure_enabled_dispatch(monkeypatch, db_path, sent)

    result = whatsapp.dispatch_leave_event_notification(7, 101, "cancellation_requested")

    assert result["status"] == "sent"
    assert len(sent) == 1
    vendor_id, phone, message = sent[0]
    assert (vendor_id, phone) == (7, "9000000002")
    assert "Leave Cancellation Requested" in message
    assert "Trip postponed by college" in message
    assert "https://www.tapinx.in/parent-login?vendor=7&redirect=%2Fparent%2Fleaves" in message
    assert "9000000001" not in message


def test_cancellation_decisions_alert_the_student(tmp_path, monkeypatch):
    db_path = tmp_path / "student-cancellation-result-whatsapp.db"
    _create_database(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE leave_requests SET cancellation_reason = ? WHERE id = ?",
        ("Plans changed", 101),
    )
    conn.commit()
    conn.close()
    sent = []
    _configure_enabled_dispatch(monkeypatch, db_path, sent)

    approved = whatsapp.dispatch_leave_event_notification(7, 101, "cancellation_approved")
    rejected = whatsapp.dispatch_leave_event_notification(7, 101, "cancellation_rejected")

    assert approved["status"] == "sent"
    assert rejected["status"] == "sent"
    assert [entry[1] for entry in sent] == ["9000000001", "9000000001"]
    assert "Leave Cancellation Approved" in sent[0][2]
    assert "leave has been cancelled" in sent[0][2]
    assert "Leave Cancellation Rejected" in sent[1][2]
    assert "original leave remains active" in sent[1][2]


def test_transport_retry_reuses_idempotency_key(monkeypatch):
    calls = []
    sleeps = []

    def fake_post(_url, json, headers, timeout):
        calls.append({"json": dict(json), "headers": headers, "timeout": timeout})
        if len(calls) == 1:
            raise whatsapp.requests.ConnectionError("response lost")
        return _GatewayResponse(200, {
            "success": True,
            "status": "SUCCESS",
            "messageId": "message-123",
            "deliveryStatus": "accepted",
        })

    monkeypatch.setattr(whatsapp.requests, "post", fake_post)
    monkeypatch.setattr(whatsapp.time, "sleep", sleeps.append)
    monkeypatch.setattr(whatsapp.uuid, "uuid4", lambda: SimpleNamespace(hex="fixed-request-id"))

    result = whatsapp.send_whatsapp_text(7, "9000000002", "Leave alert")

    assert result["success"] is True
    assert result["messageId"] == "message-123"
    assert len(calls) == 2
    assert calls[0]["json"]["requestId"] == calls[1]["json"]["requestId"] == "fixed-request-id"
    assert sleeps == [1]


def test_transport_does_not_report_gateway_rejection_as_sent(monkeypatch):
    calls = []
    monkeypatch.setattr(
        whatsapp.requests,
        "post",
        lambda *_args, **_kwargs: calls.append(1) or _GatewayResponse(
            400, {"success": False, "error": "Invalid WhatsApp phone number"}
        ),
    )
    monkeypatch.setattr(whatsapp.time, "sleep", lambda _seconds: None)

    result = whatsapp.send_whatsapp_text(7, "9000000002", "Leave alert")

    assert result["success"] is False
    assert result["http_status"] == 400
    assert len(calls) == 1


def test_stale_disconnected_flag_is_refreshed_from_live_gateway(monkeypatch):
    updates = []
    monkeypatch.setattr(
        whatsapp.requests,
        "get",
        lambda *_args, **_kwargs: _GatewayResponse(200, {"instance": {"state": "open"}}),
    )
    monkeypatch.setattr(
        whatsapp,
        "update_settings",
        lambda vendor_id, values: updates.append((vendor_id, values)) or True,
    )

    assert whatsapp.whatsapp_instance_is_connected(7, "disconnected") is True
    assert updates[0][0] == 7
    assert updates[0][1]["status"] == "connected"


def test_leave_approved_completion_skips_incomplete_and_uses_configured_template_and_recipients(tmp_path, monkeypatch):
    db_path = tmp_path / "leave-approved-whatsapp.db"
    _create_database(db_path)
    sent = []
    _configure_enabled_dispatch(monkeypatch, db_path, sent)

    # 1. Incomplete leave (final_status='pending') must not send completion message
    skipped = whatsapp.dispatch_leave_event_notification(7, 101, "approved")
    assert skipped["status"] == "skipped"
    assert sent == []

    # 2. Mark leave approved and test custom template + 'both' recipients (student + parent)
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE leave_requests SET final_status = 'approved' WHERE id = 101")
    conn.commit()
    conn.close()

    monkeypatch.setattr(
        whatsapp,
        "_hostel_alert_settings_safe",
        lambda _vendor_id: {
            "leave_approved_recipient": "both",
            "parent_leave_approved_template": "Custom approved #{request_id} for {student_name} ({leave_type})",
            "parent_message_enabled": {"leave_approved": True},
        },
    )

    result = whatsapp.dispatch_leave_event_notification(7, 101, "approved")
    assert result["status"] == "sent"
    assert [entry[1] for entry in sent] == ["9000000001", "9000000002"]
    assert sent[0][2] == "Custom approved #101 for Student One (Home Leave)"
    assert sent[1][2] == "Custom approved #101 for Student One (Home Leave)"

    # 3. Respect disabled toggle in Hostel Alerts
    sent.clear()
    monkeypatch.setattr(
        whatsapp,
        "_hostel_alert_settings_safe",
        lambda _vendor_id: {
            "leave_approved_recipient": "both",
            "parent_message_enabled": {"leave_approved": False},
        },
    )
    disabled_res = whatsapp.dispatch_leave_event_notification(7, 101, "approved")
    assert disabled_res == {"status": "skipped", "reason": "Leave approval WhatsApp notification is disabled"}
    assert sent == []
