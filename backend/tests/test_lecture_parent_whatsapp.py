import json
import sqlite3
import sys
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services import evolution_whatsapp_service as whatsapp


def _connection(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def test_lecture_parent_message_is_configurable_and_idempotent(tmp_path, monkeypatch):
    db_path = tmp_path / "lecture-whatsapp.sqlite"
    conn = _connection(db_path)
    conn.executescript(
        """
        CREATE TABLE vendors (id INTEGER PRIMARY KEY, company_name TEXT);
        CREATE TABLE vendor_whatsapp_settings (
            id INTEGER PRIMARY KEY, vendor_id INTEGER UNIQUE, instance_name TEXT,
            phone_number TEXT, status TEXT, auto_punch_alerts INTEGER,
            auto_leave_alerts INTEGER, auto_advance_alerts INTEGER, auto_late_alerts INTEGER,
            lecture_parent_alerts INTEGER, lecture_parent_statuses TEXT,
            lecture_parent_template TEXT, last_connected_at TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE lectures (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, subject TEXT, class_year TEXT,
            division TEXT, branch TEXT, lecture_date TEXT, start_time TEXT, teacher TEXT
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT, custom_data TEXT,
            student_status TEXT, login_enabled INTEGER
        );
        CREATE TABLE lecture_attendance (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, lecture_id INTEGER,
            person_id INTEGER, status TEXT
        );
        CREATE TABLE parent_users (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, contact_phone TEXT,
            preferred_language TEXT, selected_person_id INTEGER
        );
        CREATE TABLE student_parents (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER, parent_id INTEGER
        );
        CREATE TABLE lecture_whatsapp_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, lecture_id INTEGER,
            person_id INTEGER, attendance_status TEXT, recipient_phone TEXT,
            status TEXT, attempts INTEGER, error TEXT, message_id TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, attempted_at TEXT, sent_at TEXT,
            UNIQUE(vendor_id, lecture_id, person_id, attendance_status)
        );
        INSERT INTO vendors VALUES (1, 'KBT College');
        INSERT INTO vendor_whatsapp_settings VALUES (
            1, 1, 'tapinx_vendor_1', '919999999999', 'connected', 0, 0, 0, 0,
            1, '["absent"]',
            'Hello, {student_name} was {status} for {subject} in {class_name} at {lecture_time}. - {college_name}',
            NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        );
        INSERT INTO lectures VALUES (10, 1, 'Mathematics', 'Year 1', 'A', 'CSE', '2026-12-21', '10:30', 'Prof. Manisha');
        INSERT INTO faces VALUES (20, 1, 'Jayant Patil', '{"parent_phone":"9876543210"}', 'active', 1);
        INSERT INTO lecture_attendance VALUES (30, 1, 10, 20, 'absent');
        INSERT INTO parent_users VALUES (40, 1, '9876543210', 'en', 20);
        INSERT INTO student_parents VALUES (50, 1, 20, 40);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(whatsapp, "get_db", lambda: _connection(db_path))
    monkeypatch.setattr(whatsapp, "whatsapp_instance_is_connected", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(whatsapp, "_vendor_has_feature", lambda vendor_id, feature: vendor_id == 1 and feature == "bulk_image_attendance")
    sent_messages = []

    def fake_send(vendor_id, phone, message):
        sent_messages.append((vendor_id, phone, message))
        return {"success": True, "messageId": "message-1"}

    monkeypatch.setattr(whatsapp, "send_whatsapp_text", fake_send)
    entry = [{"person_id": 20, "status": "absent"}]

    first = whatsapp.dispatch_lecture_parent_notifications(1, 10, entry)
    second = whatsapp.dispatch_lecture_parent_notifications(1, 10, entry)

    assert first == {"status": "completed", "sent": 1, "failed": 0, "skipped": 0}
    assert second == {"status": "completed", "sent": 0, "failed": 0, "skipped": 1}
    assert len(sent_messages) == 1
    assert sent_messages[0][1] == "9876543210"
    assert "Jayant Patil was Absent for Mathematics" in sent_messages[0][2]
    assert "CSE · Year 1 · A" in sent_messages[0][2]
    assert "KBT College" in sent_messages[0][2]

    check = _connection(db_path)
    delivery = check.execute(
        "SELECT status, attempts, message_id FROM lecture_whatsapp_deliveries"
    ).fetchone()
    check.close()
    assert dict(delivery) == {"status": "sent", "attempts": 1, "message_id": "message-1"}


def test_unconfigured_attendance_status_is_not_sent(tmp_path, monkeypatch):
    settings = {"lecture_parent_alerts": 1, "lecture_parent_statuses": json.dumps(["absent"]), "status": "connected"}
    monkeypatch.setattr(whatsapp, "get_or_create_settings", lambda _vendor_id: settings)
    monkeypatch.setattr(whatsapp, "_vendor_has_feature", lambda *_args: True)
    monkeypatch.setattr(whatsapp, "whatsapp_instance_is_connected", lambda *_args, **_kwargs: True)

    result = whatsapp.dispatch_lecture_parent_notifications(
        1, 10, [{"person_id": 20, "status": "present"}],
    )

    assert result["status"] == "skipped"
    assert "No configured attendance statuses" in result["reason"]


def test_exam_parent_message_uses_committed_status_and_is_idempotent(tmp_path, monkeypatch):
    db_path = tmp_path / "exam-whatsapp.sqlite"
    conn = _connection(db_path)
    conn.executescript(
        """
        CREATE TABLE vendors (id INTEGER PRIMARY KEY, company_name TEXT);
        CREATE TABLE vendor_whatsapp_settings (
            id INTEGER PRIMARY KEY, vendor_id INTEGER UNIQUE, instance_name TEXT,
            phone_number TEXT, status TEXT, auto_punch_alerts INTEGER,
            auto_leave_alerts INTEGER, auto_advance_alerts INTEGER, auto_late_alerts INTEGER,
            lecture_parent_alerts INTEGER, lecture_parent_statuses TEXT,
            lecture_parent_template TEXT, last_connected_at TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE academic_exam_sessions (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, paper_name TEXT, exam_name TEXT,
            exam_date TEXT, start_time TEXT, room TEXT, invigilator_username TEXT
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT, custom_data TEXT,
            student_status TEXT, login_enabled INTEGER
        );
        CREATE TABLE academic_exam_attendance (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, exam_session_id INTEGER,
            person_id INTEGER, status TEXT
        );
        CREATE TABLE parent_users (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, contact_phone TEXT,
            preferred_language TEXT, selected_person_id INTEGER
        );
        CREATE TABLE student_parents (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER, parent_id INTEGER
        );
        CREATE TABLE exam_whatsapp_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, exam_session_id INTEGER,
            person_id INTEGER, attendance_status TEXT, recipient_phone TEXT,
            status TEXT, attempts INTEGER, error TEXT, message_id TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, attempted_at TEXT, sent_at TEXT,
            UNIQUE(vendor_id, exam_session_id, person_id, attendance_status)
        );
        INSERT INTO vendors VALUES (1, 'KBT College');
        INSERT INTO vendor_whatsapp_settings VALUES (
            1, 1, 'tapinx_vendor_1', '919999999999', 'connected', 0, 0, 0, 0,
            1, '["present"]', NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        );
        INSERT INTO academic_exam_sessions VALUES (
            11, 1, 'Data Structures', 'In-semester Exam', '2026-12-24',
            '15:21', '101', 'faculty@example.edu'
        );
        INSERT INTO faces VALUES (
            20, 1, 'Jayant Patil', '{"parent_phone":"9876543210"}', 'active', 1
        );
        INSERT INTO academic_exam_attendance VALUES (31, 1, 11, 20, 'present');
        INSERT INTO parent_users VALUES (40, 1, '9876543210', 'en', 20);
        INSERT INTO student_parents VALUES (50, 1, 20, 40);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(whatsapp, "get_db", lambda: _connection(db_path))
    monkeypatch.setattr(whatsapp, "whatsapp_instance_is_connected", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(whatsapp, "_vendor_has_feature", lambda vendor_id, feature: vendor_id == 1 and feature == "bulk_image_attendance")
    sent_messages = []

    def fake_send(vendor_id, phone, message):
        sent_messages.append((vendor_id, phone, message))
        return {"success": True, "messageId": "exam-message-1"}

    monkeypatch.setattr(whatsapp, "send_whatsapp_text", fake_send)
    entry = [{"person_id": 20, "status": "present"}]

    first = whatsapp.dispatch_exam_parent_notifications(1, 11, entry)
    second = whatsapp.dispatch_exam_parent_notifications(1, 11, entry)

    assert first == {"status": "completed", "sent": 1, "failed": 0, "skipped": 0}
    assert second == {"status": "completed", "sent": 0, "failed": 0, "skipped": 1}
    assert len(sent_messages) == 1
    assert sent_messages[0][1] == "9876543210"
    assert "Examination Attendance Update" in sent_messages[0][2]
    assert "Data Structures" in sent_messages[0][2]
    assert "101" in sent_messages[0][2]

    check = _connection(db_path)
    delivery = check.execute(
        "SELECT status, attempts, message_id FROM exam_whatsapp_deliveries"
    ).fetchone()
    check.close()
    assert dict(delivery) == {
        "status": "sent", "attempts": 1, "message_id": "exam-message-1",
    }
