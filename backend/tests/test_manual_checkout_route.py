import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest


flask = pytest.importorskip("flask")
from flask import Flask, g

from routes import attendance_core
import services.auth_service as auth_service
import utils
from services.attendance_service import calculate_daily_hours


def _connection_factory(database):
    def connect():
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        return connection

    return connect


@pytest.fixture()
def manual_checkout_client(tmp_path, monkeypatch):
    database = tmp_path / "manual-checkout.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE subscriptions (vendor_id INTEGER, features TEXT);
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            custom_data TEXT,
            shift TEXT
        );
        CREATE TABLE companies (vendor_id INTEGER, shifts TEXT);
        CREATE TABLE attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            timestamp DATETIME,
            status TEXT,
            vendor_id INTEGER,
            person_id INTEGER,
            captured_image TEXT,
            activity TEXT,
            is_late INTEGER,
            device_id TEXT,
            attendance_date DATE,
            class_year TEXT,
            division TEXT,
            branch TEXT,
            enrollment_id INTEGER,
            academic_session_id INTEGER,
            program_id INTEGER,
            year_of_study INTEGER,
            semester INTEGER,
            subject TEXT,
            lecture_id INTEGER
        );
        CREATE TABLE attendance_events (
            id TEXT PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            person_id INTEGER NOT NULL,
            legacy_attendance_id INTEGER,
            event_type TEXT NOT NULL,
            event_time_utc DATETIME NOT NULL,
            event_timezone TEXT NOT NULL,
            received_at_utc DATETIME NOT NULL,
            source TEXT NOT NULL,
            source_event_id TEXT NOT NULL,
            device_id TEXT,
            activity_code TEXT,
            verification_method TEXT,
            verification_score REAL,
            captured_image_reference TEXT,
            payload_metadata TEXT,
            ingestion_status TEXT NOT NULL,
            created_at DATETIME NOT NULL,
            UNIQUE(vendor_id, source, source_event_id)
        );
        INSERT INTO subscriptions VALUES (1, '["enable_attendance", "payroll"]');
        INSERT INTO faces VALUES (7, 1, 'Night Worker', '{}', 'Work');
        INSERT INTO companies VALUES (
            1,
            '[{"id":"work","name":"Work","start_time":"06:00","end_time":"05:59","timezone":"Asia/Kolkata"}]'
        );
        INSERT INTO attendance
            (name, timestamp, status, vendor_id, person_id, activity, attendance_date)
        VALUES
            ('Night Worker', '2026-11-19 19:00:00', 'CHECK_IN', 1, 7, 'Work', '2026-11-19');
        """
    )
    connection.commit()
    connection.close()

    connect = _connection_factory(database)

    def authenticate():
        g.user_role = "owner"
        g.username = "owner@example.com"
        g._authenticated_vendor_id = 1
        g._vendor_access_checked = True
        return 1, None

    monkeypatch.setattr(utils, "get_db_connection", connect)
    monkeypatch.setattr(attendance_core, "get_db_connection", connect)
    monkeypatch.setattr(auth_service, "authenticate_vendor_access", authenticate)
    monkeypatch.setattr(attendance_core, "cache_delete_vendor_prefix", lambda _vendor_id: None)
    monkeypatch.setattr(attendance_core, "log_audit", lambda *args, **kwargs: None)
    monkeypatch.setitem(
        sys.modules,
        "app",
        SimpleNamespace(socketio=SimpleNamespace(emit=lambda *args, **kwargs: None)),
    )

    app = Flask(__name__)
    app.config.update(TESTING=True)
    app.register_blueprint(attendance_core.attendance_core_bp, url_prefix="/api")
    return app.test_client(), connect


def test_manual_checkout_persists_overnight_event_on_operational_day(
    manual_checkout_client,
):
    client, connect = manual_checkout_client

    response = client.post(
        "/api/attendance/manual-checkout",
        json={
            "person_id": 7,
            "attendance_date": "2026-11-19",
            "checkout_time": "03:00",
            "source_event_id": "manual-test-1",
        },
    )

    assert response.status_code == 201
    assert response.get_json()["timestamp"].startswith("2026-11-20T03:00:00")

    connection = connect()
    checkout = connection.execute(
        """SELECT timestamp, status, attendance_date, device_id
             FROM attendance WHERE person_id = 7 ORDER BY timestamp DESC LIMIT 1"""
    ).fetchone()
    ledger = connection.execute(
        """SELECT event_type, source, verification_method, payload_metadata
             FROM attendance_events WHERE source_event_id = 'manual-test-1'"""
    ).fetchone()
    connection.close()

    assert tuple(checkout) == (
        "2026-11-20 03:00:00",
        "CHECK_OUT",
        "2026-11-19",
        "MANUAL_ADMIN",
    )
    assert tuple(ledger[:3]) == ("CHECK_OUT", "WEB", "ADMIN_CORRECTION")
    assert json.loads(ledger[3])["correction_type"] == "MISSING_CHECKOUT"


def test_manual_checkout_cannot_close_the_same_shift_twice(manual_checkout_client):
    client, _connect = manual_checkout_client
    first = client.post(
        "/api/attendance/manual-checkout",
        json={
            "person_id": 7,
            "attendance_date": "2026-11-19",
            "checkout_time": "03:00",
            "source_event_id": "manual-test-1",
        },
    )
    assert first.status_code == 201

    duplicate = client.post(
        "/api/attendance/manual-checkout",
        json={
            "person_id": 7,
            "attendance_date": "2026-11-19",
            "checkout_time": "03:15",
            "source_event_id": "manual-test-2",
        },
    )

    assert duplicate.status_code == 409
    assert duplicate.get_json()["code"] == "ALREADY_CHECKED_OUT"


def test_manual_checkout_can_be_corrected_without_erasing_audit_history(
    manual_checkout_client,
):
    client, connect = manual_checkout_client
    created = client.post(
        "/api/attendance/manual-checkout",
        json={
            "person_id": 7,
            "attendance_date": "2026-11-19",
            "checkout_time": "03:00",
            "source_event_id": "manual-test-edit-original",
        },
    )
    assert created.status_code == 201

    connection = connect()
    original_checkout_id = connection.execute(
        "SELECT id FROM attendance WHERE status = 'CHECK_OUT' AND person_id = 7"
    ).fetchone()[0]
    original_ledger = connection.execute(
        """SELECT id, event_time_utc FROM attendance_events
             WHERE legacy_attendance_id = ?""",
        (original_checkout_id,),
    ).fetchone()
    connection.close()

    updated = client.patch(
        f"/api/attendance/manual-checkout/{original_checkout_id}",
        json={"checkout_time": "02:30"},
    )
    assert updated.status_code == 200
    assert updated.get_json()["timestamp"].startswith("2026-11-20T02:30:00")

    connection = connect()
    rows = connection.execute(
        """SELECT id, timestamp, status, device_id FROM attendance
             WHERE person_id = 7 ORDER BY id"""
    ).fetchall()
    ledgers = connection.execute(
        """SELECT id, event_time_utc, ingestion_status, payload_metadata
             FROM attendance_events WHERE person_id = 7 ORDER BY created_at, id"""
    ).fetchall()
    active_records = [
        {"timestamp": row[1], "status": row[2]}
        for row in rows
        if row[2] in {"CHECK_IN", "CHECK_OUT"}
    ]
    connection.close()

    assert [row[2] for row in rows] == ["CHECK_IN", "CHECK_OUT_SUPERSEDED", "CHECK_OUT"]
    assert rows[-1][1] == "2026-11-20 02:30:00"
    assert rows[-1][3] == "MANUAL_ADMIN"
    assert len(ledgers) == 2
    original_after = next(row for row in ledgers if row[0] == original_ledger[0])
    assert original_after[1] == original_ledger[1]
    assert original_after[2] == "SUPERSEDED"
    corrected = next(row for row in ledgers if row[0] != original_ledger[0])
    corrected_metadata = json.loads(corrected[3])
    assert corrected[2] == "ACCEPTED"
    assert corrected_metadata["correction_type"] == "MANUAL_CHECKOUT_EDIT"
    assert corrected_metadata["supersedes_attendance_id"] == original_checkout_id

    hours = calculate_daily_hours(active_records)
    assert hours["total_hours"] == 7.5


def test_device_checkout_cannot_be_edited_as_an_admin_correction(
    manual_checkout_client,
):
    client, connect = manual_checkout_client
    connection = connect()
    cursor = connection.execute(
        """INSERT INTO attendance
           (name, timestamp, status, vendor_id, person_id, activity,
            attendance_date, device_id)
           VALUES ('Night Worker', '2026-11-20 02:00:00', 'CHECK_OUT', 1, 7,
                   'Work', '2026-11-19', 'KIOSK-1')"""
    )
    device_checkout_id = cursor.lastrowid
    connection.commit()
    connection.close()

    response = client.patch(
        f"/api/attendance/manual-checkout/{device_checkout_id}",
        json={"checkout_time": "02:30"},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "CHECKOUT_NOT_EDITABLE"
