import pytest
import sqlite3
from datetime import date

pytest.importorskip("flask")
from flask import Flask, g

from routes import leave_routes


@pytest.mark.parametrize("role,allowed", [
    ("vendor_admin", True), ("admin", True), ("owner", True),
    ("super_admin", True), ("faculty", False), ("staff", False),
    ("student", False),
])
def test_workflow_write_requires_vendor_administrator(monkeypatch, role, allowed):
    app = Flask(__name__)
    calls = []

    class Connection:
        def close(self):
            pass

        def rollback(self):
            pass

    def authenticate():
        g.user_role = role
        g.username = "test@example.com"
        return 42, None

    def replace(conn, vendor_id, name, stages, actor):
        calls.append((vendor_id, name, actor))
        return {"name": name, "version": 2, "stages": stages}

    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    monkeypatch.setattr(leave_routes, "get_db_connection", Connection)
    monkeypatch.setattr(leave_routes, "get_active_workflow", lambda conn, vendor_id: {
        "stages": [{"actor_type": "staff", "role_key": "rector"}],
    })
    monkeypatch.setattr(leave_routes, "replace_workflow", replace)
    monkeypatch.setattr(leave_routes, "log_audit", lambda *args, **kwargs: None)

    with app.test_request_context("/admin/workflow", method="PUT", json={"name": "Hostel", "stages": [
        {"display_name": "Rector", "actor_type": "staff", "role_key": "rector"},
    ]}):
        result = leave_routes.manage_leave_workflow.__wrapped__()
    status = result[1] if isinstance(result, tuple) else result.status_code
    assert status == (200 if allowed else 403)
    assert calls == ([(42, "Hostel", "test@example.com")] if allowed else [])


def test_branch_matching_accepts_common_aliases():
    row = {"student_custom_data": '{"branch":"CSE"}'}
    assert leave_routes._student_matches_department(row, "Computer Science")
    assert not leave_routes._student_matches_department(row, "Mechanical")


def test_configured_branch_names_and_codes_are_vendor_scoped_and_ambiguous_names_fail_closed():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE hostel_branches (id INTEGER, vendor_id INTEGER, name TEXT, code TEXT)")
    conn.executemany("INSERT INTO hostel_branches VALUES (?, ?, ?, ?)", [
        (1, 7, "Software Engineering", "SW"),
        (2, 8, "Mechanical", "SW"),
    ])
    keys = leave_routes._configured_branch_keys(conn, 7)
    assert leave_routes._student_matches_department({"student_dept": "SW"}, "Software Engineering", keys)
    assert not leave_routes._student_matches_department({"student_dept": "Mechanical"}, "Software Engineering", keys)
    conn.execute("INSERT INTO hostel_branches VALUES (3, 7, 'Other', 'SW')")
    keys = leave_routes._configured_branch_keys(conn, 7)
    assert not leave_routes._student_matches_department({"student_dept": "SW"}, "Software Engineering", keys)
    conn.close()


def test_tracking_uses_configured_branch_alias_and_tenant_scope(tmp_path, monkeypatch):
    database = tmp_path / "tracking.db"
    conn = sqlite3.connect(database)
    conn.executescript("""
        CREATE TABLE faces (id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT, department TEXT, custom_data TEXT);
        CREATE TABLE leave_requests (id INTEGER PRIMARY KEY, vendor_id INTEGER, student_id INTEGER, final_status TEXT, start_date TEXT, end_date TEXT);
        CREATE TABLE hostel_branches (id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT, code TEXT);
        CREATE TABLE attendance (person_id INTEGER, timestamp TEXT);
        INSERT INTO hostel_branches VALUES (1, 7, 'Software Engineering', 'SW');
        INSERT INTO faces VALUES (1, 7, 'Student A', 'SW', '{}');
        INSERT INTO faces VALUES (2, 8, 'Other Vendor', 'SW', '{}');
    """)
    today = date.today().isoformat()
    conn.executemany("INSERT INTO leave_requests VALUES (?, ?, ?, 'approved', ?, ?)", [
        (10, 7, 1, today, today), (20, 8, 2, today, today),
    ])
    conn.commit()
    conn.close()

    def connect():
        result = sqlite3.connect(database)
        result.row_factory = sqlite3.Row
        return result

    def authenticate():
        g.user_role = "staff"
        return 7, None

    def steps(conn, rows):
        for row in rows:
            row["approval_steps"] = [{"actor_type": "staff", "role_key": "hod", "department_scoped": 1}]

    monkeypatch.setattr(leave_routes, "get_db_connection", connect)
    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    monkeypatch.setattr(leave_routes, "_authenticated_leave_staff", lambda vendor, role: {"role": "hod", "department": "Software Engineering"})
    monkeypatch.setattr(leave_routes, "attach_approval_steps", steps)
    app = Flask(__name__)
    with app.test_request_context("/admin/tracking?role=hod"):
        response = leave_routes.get_leave_tracking.__wrapped__()
    assert response.status_code == 200
    assert [item["id"] for item in response.get_json()["tracking"]] == [10]


def test_workflow_cannot_remove_approver_needed_by_pending_request(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE leave_requests (id INTEGER, vendor_id INTEGER, final_status TEXT);
        CREATE TABLE leave_request_stages (request_id INTEGER, vendor_id INTEGER, actor_type TEXT, role_key TEXT, status TEXT);
        INSERT INTO leave_requests VALUES (1, 7, 'pending');
        INSERT INTO leave_request_stages VALUES (1, 7, 'staff', 'hod', 'pending');
    """)

    class Connection:
        def cursor(self):
            return conn.cursor()
        def close(self):
            pass
        def rollback(self):
            conn.rollback()

    def authenticate():
        g.user_role = "vendor_admin"
        g.username = "admin"
        return 7, None

    monkeypatch.setattr(leave_routes, "get_db_connection", Connection)
    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    monkeypatch.setattr(leave_routes, "get_active_workflow", lambda connection, vendor: {
        "stages": [{"actor_type": "staff", "role_key": "hod"}],
    })
    app = Flask(__name__)
    with app.test_request_context("/admin/workflow", method="PUT", json={"stages": [
        {"actor_type": "staff", "role_key": "rector", "display_name": "Rector"},
    ]}):
        response, status = leave_routes.manage_leave_workflow.__wrapped__()
    assert status == 409
    assert "hod" in response.get_json()["error"]
    conn.close()


def test_pending_requests_keep_a_matching_branch_approver():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE leave_staff (id INTEGER, vendor_id INTEGER, role TEXT, department TEXT);
        CREATE TABLE faces (id INTEGER, vendor_id INTEGER, department TEXT, custom_data TEXT);
        CREATE TABLE leave_requests (id INTEGER, vendor_id INTEGER, student_id INTEGER, final_status TEXT);
        CREATE TABLE leave_request_stages (request_id INTEGER, vendor_id INTEGER, actor_type TEXT, role_key TEXT, status TEXT, department_scoped INTEGER);
        INSERT INTO leave_staff VALUES (1, 7, 'hod', 'Computer Science');
        INSERT INTO leave_staff VALUES (2, 7, 'hod', 'Mechanical');
        INSERT INTO faces VALUES (10, 7, 'CSE', '{}');
        INSERT INTO leave_requests VALUES (20, 7, 10, 'pending');
        INSERT INTO leave_request_stages VALUES (20, 7, 'staff', 'hod', 'pending', 1);
    """)
    assert leave_routes._uncovered_pending_approvals(conn, 7, 1, "hod", "Computer Science", {}) == 1
    assert leave_routes._uncovered_pending_approvals(conn, 7, 2, "hod", "Mechanical", {}) == 0
    conn.execute("INSERT INTO leave_staff VALUES (3, 7, 'hod', 'CSE')")
    assert leave_routes._uncovered_pending_approvals(conn, 7, 1, "hod", "Computer Science", {}) == 0
    conn.close()
