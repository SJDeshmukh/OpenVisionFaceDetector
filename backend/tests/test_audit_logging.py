import json
import sqlite3
import sys
from pathlib import Path

from flask import Flask, g, jsonify


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import utils
from middleware.handlers import setup_middleware


def test_log_audit_uses_existing_connection_and_request_identity(tmp_path, monkeypatch):
    database = tmp_path / "audit.db"
    monkeypatch.setattr(utils, "get_db_connection", lambda: sqlite3.connect(database))
    utils.ensure_audit_logs_table()
    app = Flask(__name__)

    with app.test_request_context("/api/academic/subjects", method="DELETE", environ_base={"REMOTE_ADDR": "10.0.0.7"}):
        g.username = "admin@example.com"
        g.user_role = "vendor_admin"
        g.vendor_id = 8
        utils.log_audit("subject_deleted", {"subject_id": 17})

    conn = sqlite3.connect(database)
    row = conn.execute(
        "SELECT actor_username, actor_role, target_vendor_id, action, details, ip, timestamp FROM audit_logs"
    ).fetchone()
    conn.close()
    assert row[:4] == ("admin@example.com", "vendor_admin", 8, "subject_deleted")
    assert json.loads(row[4]) == {"status": "success", "subject_id": 17}
    assert row[5] == "10.0.0.7"
    assert row[6]


def test_mutation_fallback_records_only_route_metadata(monkeypatch):
    captured = []
    monkeypatch.setattr(utils, "log_audit", lambda action, details, **kwargs: captured.append((action, details, kwargs)))
    app = Flask(__name__)
    setup_middleware(app)

    @app.patch("/api/student/<int:person_id>")
    def update_student(person_id):
        g.username = "branch@example.com"
        g.user_role = "branch_admin"
        g.vendor_id = 8
        return jsonify({"success": True, "person_id": person_id})

    response = app.test_client().patch(
        "/api/student/42",
        json={"password": "must-not-be-logged", "face_image": "data:image/png;base64,secret"},
    )
    assert response.status_code == 200
    assert len(captured) == 1
    action, details, kwargs = captured[0]
    assert action == "update_student_updated"
    assert details == {
        "heading": "Student Updated",
        "http_method": "PATCH",
        "route": "/api/student/<int:person_id>",
        "response_status": 200,
    }
    assert kwargs["target_vendor_id"] == 8
    assert "password" not in json.dumps(captured)
    assert "face_image" not in json.dumps(captured)
