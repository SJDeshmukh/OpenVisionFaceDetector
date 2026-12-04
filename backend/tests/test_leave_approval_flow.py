import json
import sqlite3
from datetime import date, time

from flask import Flask, g

from routes import leave_routes


def test_parent_face_rate_limit_is_scoped_to_verified_parent(monkeypatch):
    app = Flask(__name__)
    monkeypatch.setattr(
        leave_routes,
        "verify_token",
        lambda token: {"role": "parent", "username": "Parent@Example.com"}
        if token == "signed-parent-token" else None,
    )

    with app.test_request_context(
        "/",
        headers={
            "Authorization": "Bearer signed-parent-token",
            "X-Forwarded-For": "203.0.113.10",
        },
    ):
        assert leave_routes._parent_rate_key("parent-face-frame") == (
            "parent-face-frame:parent:parent@example.com"
        )


def test_parent_face_rate_limit_falls_back_to_ip_for_unverified_request(monkeypatch):
    app = Flask(__name__)
    monkeypatch.setattr(leave_routes, "verify_token", lambda _token: None)

    with app.test_request_context(
        "/",
        headers={
            "Authorization": "Bearer invalid-token",
            "X-Forwarded-For": "203.0.113.11",
        },
    ):
        assert leave_routes._parent_rate_key("parent-face-frame") == (
            "parent-face-frame:ip:203.0.113.11"
        )


def test_parent_registration_capture_validates_then_consumes_challenge(monkeypatch):
    calls = []

    class Connection:
        def commit(self):
            calls.append("commit")

    class Inference:
        def analyze_capture(self, frames, action):
            calls.append(("analyze", frames, action))
            return type("Capture", (), {
                "quality": {"sufficient": True},
                "embedding": [1.0],
                "live_score": 0.99,
                "moire_score": 0.01,
            })()

    def validate(cursor, *, challenge_id, vendor_id, parent_id, purpose, leave_request_id=None):
        calls.append(("validate", challenge_id, vendor_id, parent_id, purpose, leave_request_id))
        return {"action": "straight_face"}

    def consume(conn, cursor, **kwargs):
        calls.append(("consume", kwargs))

    monkeypatch.setattr(leave_routes, "_parent_token_platform", lambda: "web")
    monkeypatch.setattr(leave_routes, "_require_trusted_parent_origin", lambda: None)
    monkeypatch.setattr(leave_routes, "_valid_parent_face_challenge", validate)
    monkeypatch.setattr(leave_routes, "_consume_parent_face_challenge", consume)
    monkeypatch.setattr(leave_routes, "get_parent_face_inference", lambda: Inference())

    capture = leave_routes._verify_parent_capture(
        Connection(), object(),
        data={"challenge_id": "challenge-1", "captured_frames": ["frame-1", "frame-2"]},
        parent={"id": 20}, vendor_id=1, purpose="enrollment", primary_key="face_image",
    )

    assert capture.live_score == 0.99
    assert calls[0] == ("validate", "challenge-1", 1, 20, "enrollment", None)
    assert calls[1] == "commit"
    assert calls[2] == ("analyze", ["frame-1", "frame-2"], "straight_face")
    assert calls[3][0] == "consume"


def _connection_factory(db_path):
    def connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn
    return connect


def _create_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            name TEXT,
            department TEXT,
            custom_data TEXT,
            face_image TEXT,
            shift TEXT,
            designation TEXT,
            display_id TEXT,
            student_status TEXT DEFAULT 'active',
            hostel_status TEXT DEFAULT 'active',
            login_enabled INTEGER DEFAULT 1
        );
        CREATE TABLE parent_users (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            student_number TEXT NOT NULL,
            selected_person_id INTEGER,
            face_template TEXT,
            device_id TEXT,
            face_image TEXT,
            face_server_template TEXT,
            face_server_model_version TEXT,
            session_version INTEGER DEFAULT 1
        );
        CREATE TABLE leave_staff (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            department TEXT
        );
        CREATE TABLE system_users (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            role TEXT NOT NULL,
            person_id INTEGER
        );
        CREATE TABLE companies (
            vendor_id INTEGER PRIMARY KEY,
            shifts TEXT
        );
        CREATE TABLE attendance (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            person_id INTEGER NOT NULL,
            name TEXT,
            timestamp TEXT,
            status TEXT,
            activity TEXT,
            is_late INTEGER DEFAULT 0,
            captured_image TEXT,
            device_id TEXT,
            attendance_date TEXT
        );
        CREATE TABLE leave_requests (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            leave_type TEXT,
            reason TEXT,
            start_date TEXT,
            end_date TEXT,
            start_time TEXT,
            end_time TEXT,
            parent_status TEXT DEFAULT 'pending',
            rector_status TEXT DEFAULT 'pending',
            hod_status TEXT DEFAULT 'pending',
            final_status TEXT DEFAULT 'pending',
            is_cancellation INTEGER DEFAULT 0,
            cancellation_reason TEXT,
            cancellation_status TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE leave_workflows (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL,
            name TEXT NOT NULL, version INTEGER NOT NULL, is_active INTEGER NOT NULL,
            created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, version)
        );
        CREATE TABLE leave_workflow_stages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id INTEGER NOT NULL,
            stage_key TEXT NOT NULL, display_name TEXT NOT NULL, actor_type TEXT NOT NULL,
            role_key TEXT, sequence INTEGER NOT NULL, department_scoped INTEGER NOT NULL,
            auth_method TEXT NOT NULL, UNIQUE(workflow_id, sequence), UNIQUE(workflow_id, stage_key)
        );
        CREATE TABLE leave_request_stages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER NOT NULL,
            vendor_id INTEGER NOT NULL, workflow_id INTEGER, workflow_version INTEGER NOT NULL,
            stage_key TEXT NOT NULL, display_name TEXT NOT NULL, actor_type TEXT NOT NULL,
            role_key TEXT, sequence INTEGER NOT NULL, department_scoped INTEGER NOT NULL,
            auth_method TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', actor_id TEXT,
            actor_name TEXT, decided_at TEXT, decision_metadata TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(request_id, sequence)
        );
        CREATE TABLE parent_face_registration_requests (
            request_hash TEXT PRIMARY KEY, vendor_id INTEGER, parent_id INTEGER,
            challenge_hash TEXT, status TEXT, response_json TEXT,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE parent_security_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, parent_id INTEGER,
            leave_request_id INTEGER, event_type TEXT, session_version INTEGER,
            client_ip TEXT, user_agent TEXT, similarity REAL, details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.execute(
        """INSERT INTO faces
           (id, vendor_id, name, department, custom_data, face_image, shift, designation, display_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            10, 1, "Student One", "Science",
            json.dumps({"student_id": "STU-1", "department": "Science"}),
            "data:image/jpeg;base64,YXVkaXQtaW1hZ2U=", "Hostel", "Student", "STU-1",
        ),
    )
    conn.execute(
        "INSERT INTO companies (vendor_id, shifts) VALUES (?, ?)",
        (1, json.dumps([{
            "id": "hostel", "name": "Hostel", "start_time": "06:00",
            "end_time": "05:59", "active": True,
        }])),
    )
    conn.execute(
        """INSERT INTO parent_users
           (id, vendor_id, username, student_number, selected_person_id, face_template,
            device_id, face_image, face_server_template, face_server_model_version)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (20, 1, "parent_1_STU-1", "STU-1", 10, "registered-template", "device-1", "audit-image", "server-template", "android-onnx-parent-face-v1"),
    )
    conn.executemany(
        "INSERT INTO leave_staff VALUES (?, ?, ?, ?)",
        [(30, 1, "rector", None), (31, 1, "hod", "Science")],
    )
    conn.execute(
        "INSERT INTO system_users VALUES (?, ?, ?, ?, ?)",
        (40, 1, "student@example.com", "student", 10),
    )
    conn.execute(
        """INSERT INTO leave_requests
           (id, vendor_id, student_id, leave_type, reason, start_date, end_date, start_time, end_time)
           VALUES (100, 1, 10, 'home', 'Family', '2026-09-12', '2026-09-13', '09:15:00', '18:45:00')"""
    )
    conn.commit()
    conn.close()


def test_registration_request_replay_returns_original_success(tmp_path):
    db_path = tmp_path / "registration-idempotency.db"
    _create_db(db_path)
    conn = _connection_factory(db_path)()
    request_id = "registration-request-1"
    challenge_id = "challenge-1"
    expected = {"status": "success", "registration_request_id": request_id}
    conn.execute(
        """INSERT INTO parent_face_registration_requests
           (request_hash, vendor_id, parent_id, challenge_hash, status, response_json)
           VALUES (?, ?, ?, ?, 'completed', ?)""",
        (
            leave_routes._registration_request_hash(request_id), 1, 20,
            leave_routes._challenge_hash(challenge_id), json.dumps(expected),
        ),
    )
    conn.commit()

    replay = leave_routes._completed_registration_response(
        conn.cursor(), request_id=request_id, vendor_id=1, parent_id=20,
        challenge_id=challenge_id,
    )
    conn.close()

    assert replay == {**expected, "idempotent_replay": True}


def test_third_parent_face_mismatch_revokes_session_and_records_security_alert(tmp_path, monkeypatch):
    db_path = tmp_path / "parent-face-strikes.db"
    _create_db(db_path)
    conn = _connection_factory(db_path)()
    monkeypatch.setattr(leave_routes, "_parent_token_payload", lambda: {"sv": 1})
    app = Flask(__name__)
    outcomes = []
    with app.test_request_context(
        "/parent/approve",
        headers={"User-Agent": "Test Browser", "X-Forwarded-For": "203.0.113.25"},
    ):
        for _ in range(3):
            outcomes.append(leave_routes._record_parent_face_mismatch(
                conn, conn.cursor(), vendor_id=1, parent={"id": 20},
                leave_request_id=100, similarity=0.2,
            ))

    session_version = conn.execute(
        "SELECT session_version FROM parent_users WHERE id = 20"
    ).fetchone()[0]
    events = conn.execute(
        "SELECT event_type, client_ip FROM parent_security_events ORDER BY id"
    ).fetchall()
    conn.close()

    assert outcomes == [(1, 2, False), (2, 1, False), (3, 0, True)]
    assert session_version == 2
    assert [row[0] for row in events] == [
        "face_mismatch", "face_mismatch", "face_mismatch", "session_locked",
    ]
    assert all(row[1] == "203.0.113.25" for row in events)


def _json(result):
    response = result[0] if isinstance(result, tuple) else result
    return response.get_json()


def test_parent_leave_payload_uses_iso_dates_and_submitted_times():
    payload = leave_routes._parent_leave_payload({
        "id": 100,
        "start_date": date(2026, 9, 12),
        "end_date": date(2026, 9, 13),
        "start_time": time(9, 15, 30),
        "end_time": "18:45:00",
    })
    assert payload["start_date"] == "2026-09-12"
    assert payload["end_date"] == "2026-09-13"
    assert payload["start_time"] == "09:15"
    assert payload["end_time"] == "18:45"
    assert payload["reporting_time"] == "09:15"
    assert payload["expected_return_time"] == "18:45"


def _submit_overlapping_student_leave(db_path, monkeypatch):
    monkeypatch.setattr(leave_routes, "get_db_connection", _connection_factory(db_path))
    monkeypatch.setattr(leave_routes, "snapshot_request", lambda *_args, **_kwargs: [])

    import services.evolution_whatsapp_service as whatsapp_service
    monkeypatch.setattr(whatsapp_service, "notify_leave_event_async", lambda *_args: None)

    def authenticate():
        g.user_role = "student"
        g.username = "student@example.com"
        return 1, None

    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    app = Flask(__name__)
    with app.test_request_context(
        "/request",
        method="POST",
        json={
            "student_id": "10",
            "leave_type": "home",
            "reason": "New family visit",
            "start_date": "2026-09-12",
            "end_date": "2026-09-13",
            "start_time": "10:00",
            "end_time": "18:00",
        },
    ):
        result = leave_routes.create_leave_request.__wrapped__()
        response = result[0] if isinstance(result, tuple) else result
        status = result[1] if isinstance(result, tuple) else response.status_code
        return response.get_json(), status


def test_parent_approved_cancellation_releases_dates_for_new_leave(tmp_path, monkeypatch):
    db_path = tmp_path / "cancelled-leave-overlap.db"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    # Protect against legacy/partially synchronized rows as well: an approved
    # cancellation is authoritative even if final_status was not yet normalized.
    conn.execute(
        """UPDATE leave_requests
           SET final_status = 'approved', cancellation_status = 'approved', is_cancellation = 0
           WHERE id = 100"""
    )
    conn.commit()
    conn.close()

    payload, status = _submit_overlapping_student_leave(db_path, monkeypatch)

    assert status == 200
    assert payload["status"] == "success"
    conn = sqlite3.connect(db_path)
    count = conn.execute("SELECT COUNT(*) FROM leave_requests").fetchone()[0]
    conn.close()
    assert count == 2


def test_active_approved_leave_still_blocks_overlapping_dates(tmp_path, monkeypatch):
    db_path = tmp_path / "active-leave-overlap.db"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """UPDATE leave_requests
           SET final_status = 'approved', cancellation_status = 'rejected', is_cancellation = 0
           WHERE id = 100"""
    )
    conn.commit()
    conn.close()

    payload, status = _submit_overlapping_student_leave(db_path, monkeypatch)

    assert status == 409
    assert payload["error_code"] == "LEAVE_OVERLAP"


def test_parent_attendance_is_linked_shift_aware_and_includes_capture_faces(tmp_path, monkeypatch):
    db_path = tmp_path / "parent-attendance.db"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.executemany(
        """INSERT INTO attendance
           (id, vendor_id, person_id, name, timestamp, status, activity, captured_image,
            device_id, attendance_date)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, 1, 10, "Student One", "2026-09-12 19:00:00", "CHECK_OUT", "Hostel", "data:image/jpeg;base64,Y2hlY2tvdXQ=", "gate-1", "2026-09-12"),
            (2, 1, 10, "Student One", "2026-09-13 03:00:00", "CHECK_IN", "Hostel", "data:image/jpeg;base64,Y2hlY2tpbg==", "gate-1", "2026-09-12"),
            (3, 1, 10, "Student One", "2026-09-13 07:00:00", "CHECK_OUT", "Hostel", None, "gate-1", "2026-09-13"),
        ],
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(leave_routes, "get_db_connection", _connection_factory(db_path))

    def authenticate():
        g.user_role = "parent"
        g.username = "parent_1_STU-1"
        return 1, None

    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    app = Flask(__name__)
    with app.test_request_context("/parent/attendance?date=2026-09-12"):
        payload = _json(leave_routes.get_parent_student_attendance())

    assert payload["student"]["id"] == 10
    assert payload["student"]["face_image"]
    assert payload["shift"] == {
        "name": "Hostel", "start_time": "06:00", "end_time": "05:59",
        "crosses_midnight": True,
    }
    assert [record["id"] for record in payload["attendance"]] == [1, 2]
    assert all(record["captured_image"] for record in payload["attendance"])
    assert payload["summary"]["first_check_in"] == "03:00 AM"
    assert payload["summary"]["last_check_out"] == "07:00 PM"
    assert payload["summary"]["current_status"] == "CHECK_IN"


def test_student_rector_hod_parent_is_the_only_valid_order(tmp_path, monkeypatch):
    db_path = tmp_path / "leave-flow.db"
    _create_db(db_path)
    monkeypatch.setattr(leave_routes, "get_db_connection", _connection_factory(db_path))

    principal = {"role": "vendor_admin", "username": "vendor-admin"}

    def authenticate():
        g.user_role = principal["role"]
        g.username = principal["username"]
        return 1, None

    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    monkeypatch.setattr(
        leave_routes,
        "_authenticated_leave_staff",
        lambda vendor_id, required_role=None: {
            "id": 30 if required_role == "rector" else 31,
            "role": required_role,
            "department": None if required_role == "rector" else "Science",
        },
    )
    import tasks
    import services.task_payload_service as task_payload_service

    class _Result:
        def get(self, timeout=None):
            return {"faces": [{"emb_vec": "verified-live-template"}]}

    class _Task:
        def apply_async(self, *args, **kwargs):
            return _Result()

    monkeypatch.setattr(tasks, "detect_faces_task", _Task())
    monkeypatch.setattr(task_payload_service, "store_image_payload", lambda payload: payload)
    monkeypatch.setattr(
        leave_routes,
        "_decode_face_template",
        lambda template: (__import__("numpy").array([1.0]), "test-model"),
    )
    monkeypatch.setattr(
        leave_routes,
        "_verify_parent_capture",
        lambda *args, **kwargs: type("Capture", (), {
            "embedding": __import__("numpy").array([1.0]),
            "live_score": 0.99,
            "moire_score": 0.01,
        })(),
    )
    monkeypatch.setattr(leave_routes, "FID1_FAMILY", "test-model")

    app = Flask(__name__)

    principal.update(role="parent", username="parent_1_STU-1")
    with app.test_request_context("/parent/pending?student_number=STU-1"):
        assert _json(leave_routes.get_parent_pending_requests())["requests"] == []

    principal.update(role="vendor_admin", username="vendor-admin")
    with app.test_request_context("/admin/pending?role=rector"):
        assert [r["id"] for r in _json(leave_routes.get_admin_pending_requests.__wrapped__())["requests"]] == [100]
    with app.test_request_context(
        "/admin/approve",
        method="POST",
        json={"request_id": 100, "role": "rector", "action": "approved"},
    ):
        assert _json(leave_routes.admin_approve_request.__wrapped__())["status"] == "success"

    principal.update(role="parent", username="parent_1_STU-1")
    with app.test_request_context("/parent/pending?student_number=STU-1"):
        assert _json(leave_routes.get_parent_pending_requests())["requests"] == []

    principal.update(role="vendor_admin", username="vendor-admin")
    with app.test_request_context("/admin/pending?role=hod"):
        assert [r["id"] for r in _json(leave_routes.get_admin_pending_requests.__wrapped__())["requests"]] == [100]
    with app.test_request_context(
        "/admin/approve",
        method="POST",
        json={"request_id": 100, "role": "hod", "action": "approved"},
    ):
        assert _json(leave_routes.admin_approve_request.__wrapped__())["status"] == "success"

    principal.update(role="parent", username="parent_1_STU-1")
    with app.test_request_context("/parent/pending?student_number=STU-1"):
        parent_requests = _json(leave_routes.get_parent_pending_requests())["requests"]
        assert [r["id"] for r in parent_requests] == [100]
        assert parent_requests[0]["start_time"] == "09:15"
        assert parent_requests[0]["end_time"] == "18:45"
        assert all(
            "decision_metadata" not in stage and "auth_method" not in stage
            for stage in parent_requests[0]["approval_steps"]
        )
    with app.test_request_context(
        "/parent/approve",
        method="POST",
        json={
            "request_id": 100,
            "student_number": "STU-1",
            "action": "approved",
            "captured_face": "data:image/jpeg;base64,YXVkaXQtaW1hZ2U=",
        },
    ):
        assert _json(leave_routes.parent_approve_request())["status"] == "success"

    conn = sqlite3.connect(db_path)
    statuses = conn.execute(
        "SELECT rector_status, hod_status, parent_status, final_status FROM leave_requests WHERE id = 100"
    ).fetchone()
    conn.close()
    assert statuses == ("approved", "approved", "approved", "approved")


def test_rector_rejection_stops_the_flow(tmp_path, monkeypatch):
    db_path = tmp_path / "leave-rejection.db"
    _create_db(db_path)
    monkeypatch.setattr(leave_routes, "get_db_connection", _connection_factory(db_path))

    def authenticate():
        g.user_role = "vendor_admin"
        g.username = "vendor-admin"
        return 1, None

    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    monkeypatch.setattr(
        leave_routes,
        "_authenticated_leave_staff",
        lambda vendor_id, required_role=None: {"id": 30, "role": "rector", "department": None},
    )
    app = Flask(__name__)

    with app.test_request_context(
        "/admin/approve",
        method="POST",
        json={"request_id": 100, "role": "rector", "action": "rejected"},
    ):
        assert _json(leave_routes.admin_approve_request.__wrapped__())["status"] == "success"

    conn = sqlite3.connect(db_path)
    statuses = conn.execute(
        "SELECT rector_status, hod_status, parent_status, final_status FROM leave_requests WHERE id = 100"
    ).fetchone()
    conn.close()
    assert statuses == ("rejected", "pending", "pending", "rejected")


def test_student_cookie_session_can_read_workflow_and_history(tmp_path, monkeypatch):
    db_path = tmp_path / "student-leave-history.db"
    _create_db(db_path)
    monkeypatch.setattr(leave_routes, "get_db_connection", _connection_factory(db_path))

    def authenticate():
        g.user_role = "student"
        g.username = "student@example.com"
        return 1, None

    monkeypatch.setattr(leave_routes, "authenticate_vendor_access", authenticate)
    app = Flask(__name__)

    # No Authorization header is supplied: the shared authentication helper
    # represents the secure web cookie session used by the dashboard.
    with app.test_request_context("/student/workflow"):
        workflow = _json(leave_routes.get_student_leave_workflow.__wrapped__())["workflow"]
    assert [stage["display_name"] for stage in workflow["stages"]] == ["Rector", "HOD", "Parent"]
    assert all("auth_method" not in stage for stage in workflow["stages"])

    with app.test_request_context("/student/history"):
        history = _json(leave_routes.get_student_history.__wrapped__())["requests"]
    assert [request["id"] for request in history] == [100]
    assert [stage["display_name"] for stage in history[0]["approval_steps"]] == ["Rector", "HOD", "Parent"]
