import json
import sqlite3
import sys
from types import SimpleNamespace

from flask import Flask, g, request

from routes import parent_reset


def _database(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE vendors (id INTEGER PRIMARY KEY, vertical TEXT, company_name TEXT);
        CREATE TABLE subscriptions (vendor_id INTEGER, features TEXT);
        CREATE TABLE faces (id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT);
        CREATE TABLE parent_users (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER,
            username TEXT,
            student_number TEXT,
            selected_person_id INTEGER,
            face_image TEXT,
            face_template TEXT,
            face_server_template TEXT,
            face_server_model_version TEXT
        );
        CREATE TABLE face_reset_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor_id INTEGER,
            parent_id INTEGER,
            reason TEXT,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.execute("INSERT INTO vendors VALUES (1, 'hostel', 'Test Hostel')")
    conn.execute("INSERT INTO vendors VALUES (2, 'hostel', 'Other Hostel')")
    conn.execute("INSERT INTO subscriptions VALUES (1, ?)", (json.dumps(["parent_login", "leave_management"]),))
    conn.execute("INSERT INTO subscriptions VALUES (2, ?)", (json.dumps(["parent_login"]),))
    conn.execute("INSERT INTO faces VALUES (10, 1, 'Student One')")
    conn.execute(
        "INSERT INTO parent_users VALUES (20, 1, 'parent@example.com', 'ST-1', 10, 'image', 'template', 'server-template', 'v1')"
    )
    conn.execute(
        "INSERT INTO parent_users VALUES (21, 2, 'other@example.com', 'ST-2', NULL, 'image', 'template', 'server-template', 'v1')"
    )
    conn.commit()
    conn.close()


def _app(monkeypatch, database_path):
    app = Flask(__name__)
    app.register_blueprint(parent_reset.parent_reset_bp, url_prefix="/api")

    monkeypatch.setattr(parent_reset, "get_db_connection", lambda: sqlite3.connect(database_path))

    def authenticate():
        role = request.headers.get("X-Test-Role", "parent")
        g.user_role = role
        g.username = request.headers.get("X-Test-Username", "parent@example.com")
        return int(request.headers.get("X-Test-Vendor", "1")), None

    monkeypatch.setattr(parent_reset, "authenticate_vendor_access", authenticate)
    return app


def test_parent_reset_requires_approval_before_reenrollment(tmp_path, monkeypatch):
    database_path = tmp_path / "reset.sqlite"
    _database(database_path)
    app = _app(monkeypatch, database_path)
    queued_emails = []
    monkeypatch.setattr(
        parent_reset,
        "_send_rector_reset_email_async",
        lambda vendor_id, request_id: queued_emails.append((vendor_id, request_id)),
    )
    socket_events = []
    monkeypatch.setitem(
        sys.modules,
        "app",
        SimpleNamespace(socketio=SimpleNamespace(emit=lambda *args, **kwargs: socket_events.append((args, kwargs)))),
    )

    client = app.test_client()
    created = client.post("/api/parents/face-reset-request", json={"reason": "Change guardian"})
    assert created.status_code == 200
    request_id = created.get_json()["request_id"]
    assert queued_emails == [(1, request_id)]

    duplicate = client.post("/api/parents/face-reset-request", json={"reason": "Again"})
    assert duplicate.status_code == 409
    assert duplicate.get_json()["status"] == "pending"

    conn = sqlite3.connect(database_path)
    assert conn.execute("SELECT face_server_template FROM parent_users WHERE id = 20").fetchone()[0] == "server-template"
    conn.close()

    approved = client.post(
        "/api/admin/handle-face-reset",
        json={"request_id": request_id, "action": "approved"},
        headers={"X-Test-Role": "vendor_admin"},
    )
    assert approved.status_code == 200
    assert "register a replacement face" in approved.get_json()["message"]
    assert socket_events

    conn = sqlite3.connect(database_path)
    parent = conn.execute(
        "SELECT face_image, face_template, face_server_template, face_server_model_version FROM parent_users WHERE id = 20"
    ).fetchone()
    status = conn.execute("SELECT status FROM face_reset_requests WHERE id = ?", (request_id,)).fetchone()[0]
    conn.close()
    assert tuple(parent) == (None, None, None, None)
    assert status == "approved"


def test_parent_and_admin_actions_are_tenant_scoped(tmp_path, monkeypatch):
    database_path = tmp_path / "scope.sqlite"
    _database(database_path)
    app = _app(monkeypatch, database_path)
    monkeypatch.setattr(parent_reset, "_send_rector_reset_email_async", lambda *_args: None)
    client = app.test_client()

    wrong_tenant_parent = client.post(
        "/api/parents/face-reset-request",
        headers={"X-Test-Vendor": "2", "X-Test-Username": "parent@example.com"},
    )
    assert wrong_tenant_parent.status_code == 404

    created = client.post("/api/parents/face-reset-request")
    request_id = created.get_json()["request_id"]

    wrong_tenant_admin = client.post(
        "/api/admin/handle-face-reset",
        json={"request_id": request_id, "action": "approved"},
        headers={"X-Test-Role": "vendor_admin", "X-Test-Vendor": "2"},
    )
    assert wrong_tenant_admin.status_code == 404

    parent_cannot_approve = client.post(
        "/api/admin/handle-face-reset",
        json={"request_id": request_id, "action": "approved"},
    )
    assert parent_cannot_approve.status_code == 403


def test_rejected_reset_keeps_existing_parent_face(tmp_path, monkeypatch):
    database_path = tmp_path / "rejected-reset.sqlite"
    _database(database_path)
    app = _app(monkeypatch, database_path)
    monkeypatch.setattr(parent_reset, "_send_rector_reset_email_async", lambda *_args: None)

    client = app.test_client()
    created = client.post("/api/parents/face-reset-request", json={"reason": "Changed my mind"})
    assert created.status_code == 200
    request_id = created.get_json()["request_id"]

    conn = sqlite3.connect(database_path)
    before = conn.execute(
        "SELECT face_image, face_template, face_server_template, face_server_model_version "
        "FROM parent_users WHERE id = 20"
    ).fetchone()
    conn.close()

    rejected = client.post(
        "/api/admin/handle-face-reset",
        json={"request_id": request_id, "action": "rejected"},
        headers={"X-Test-Role": "vendor_admin"},
    )
    assert rejected.status_code == 200
    assert rejected.get_json()["face_registered"] is True

    conn = sqlite3.connect(database_path)
    after = conn.execute(
        "SELECT face_image, face_template, face_server_template, face_server_model_version "
        "FROM parent_users WHERE id = 20"
    ).fetchone()
    status = conn.execute(
        "SELECT status FROM face_reset_requests WHERE id = ?", (request_id,)
    ).fetchone()[0]
    conn.close()

    assert tuple(after) == tuple(before)
    assert status == "rejected"
