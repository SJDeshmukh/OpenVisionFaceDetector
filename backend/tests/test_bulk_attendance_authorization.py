import sys
from pathlib import Path

import pytest


flask = pytest.importorskip("flask")
from flask import Flask, g  # noqa: E402


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from routes import bulk_attendance  # noqa: E402


def _unwrapped_mark_lecture_attendance():
    handler = bulk_attendance.mark_lecture_attendance
    while hasattr(handler, "__wrapped__"):
        handler = handler.__wrapped__
    return handler


def test_platform_super_admin_cannot_mark_bulk_lecture_attendance():
    role = "super_admin"
    app = Flask(__name__)
    with app.test_request_context(
        "/bulk-attendance/lectures/42/mark",
        method="POST",
        json={"person_id": 7, "status": "present"},
    ):
        g.vendor_id = 3
        g.username = f"{role}@example.edu"
        g.user_role = role

        response, status = _unwrapped_mark_lecture_attendance()(42)

    assert status == 403
    assert response.get_json() == {
        "error": "Only the assigned faculty member can mark attendance"
    }


def test_academic_administrators_are_faculty_capable():
    assert {
        "faculty", "year_admin", "branch_admin", "vendor_admin", "admin", "owner",
    } == bulk_attendance.FACULTY_ATTENDANCE_ROLES
