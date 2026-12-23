import sqlite3
import sys
from pathlib import Path

import pytest


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.academic_lifecycle_service import AcademicLifecycleError  # noqa: E402
from services.exam_session_service import (  # noqa: E402
    can_access_exam_session,
    list_exam_sessions,
    save_exam_attendance,
    save_exam_session,
    update_exam_status,
)


@pytest.fixture()
def exam_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE academic_sessions (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, code TEXT
        );
        CREATE TABLE academic_programs (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, code TEXT, name TEXT
        );
        CREATE TABLE classes (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, academic_session_id INTEGER,
            program_id INTEGER, year_of_study INTEGER, semester INTEGER,
            division TEXT, class_year TEXT, branch TEXT, label TEXT, status TEXT
        );
        CREATE TABLE academic_branch_admin_scopes (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, username TEXT,
            academic_session_id INTEGER, program_id INTEGER, is_active INTEGER
        );
        CREATE TABLE academic_admin_scopes (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, username TEXT,
            academic_session_id INTEGER, program_id INTEGER,
            year_of_study INTEGER, is_active INTEGER
        );
        CREATE TABLE system_users (
            username TEXT, vendor_id INTEGER, role TEXT, person_id INTEGER
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT,
            display_id TEXT, student_status TEXT
        );
        CREATE TABLE student_enrollments (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER,
            class_id INTEGER, academic_session_id INTEGER, program_id INTEGER,
            year_of_study INTEGER, semester INTEGER, division TEXT,
            roll_number TEXT, status TEXT
        );
        CREATE TABLE academic_exam_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER,
            academic_session_id INTEGER, scope_type TEXT, exam_name TEXT,
            paper_code TEXT, paper_name TEXT, exam_date TEXT,
            start_time TEXT, end_time TEXT, room TEXT,
            invigilator_username TEXT, status TEXT, created_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE academic_exam_session_classes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER,
            exam_session_id INTEGER, class_id INTEGER, added_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, exam_session_id, class_id)
        );
        CREATE TABLE academic_exam_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER,
            exam_session_id INTEGER, person_id INTEGER, enrollment_id INTEGER,
            class_id INTEGER, academic_session_id INTEGER, program_id INTEGER,
            year_of_study INTEGER, semester INTEGER, division TEXT,
            roll_number TEXT, source TEXT, is_active INTEGER, added_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, exam_session_id, person_id)
        );
        CREATE TABLE academic_exam_attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER,
            exam_session_id INTEGER, person_id INTEGER, status TEXT,
            marked_at TEXT, marked_by TEXT, evidence_image TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, exam_session_id, person_id)
        );

        INSERT INTO academic_sessions VALUES (1, 8, '2026-2027');
        INSERT INTO academic_programs VALUES
            (2, 8, 'CSE', 'Computer Science'),
            (3, 8, 'IT', 'Information Technology');
        INSERT INTO classes VALUES
            (10, 8, 1, 2, 1, 1, 'A', '1', 'CSE', 'CSE Year 1 A', 'ACTIVE'),
            (20, 8, 1, 3, 2, 3, 'B', '2', 'IT', 'IT Year 2 B', 'ACTIVE');
        INSERT INTO academic_branch_admin_scopes VALUES
            (1, 8, 'cse-admin@example.edu', 1, 2, 1),
            (2, 8, 'it-admin@example.edu', 1, 3, 1);
        INSERT INTO academic_admin_scopes VALUES
            (1, 8, 'cse-year@example.edu', 1, 2, 1, 1);
        INSERT INTO system_users VALUES
            ('faculty@example.edu', 8, 'faculty', NULL),
            ('other-faculty@example.edu', 8, 'faculty', NULL);
        INSERT INTO faces VALUES
            (101, 8, 'CSE Student', 'CSE-101', 'active'),
            (202, 8, 'IT Student', 'IT-202', 'active');
        INSERT INTO student_enrollments VALUES
            (1001, 8, 101, 10, 1, 2, 1, 1, 'A', '01', 'ACTIVE'),
            (2002, 8, 202, 20, 1, 3, 2, 3, 'B', '02', 'ACTIVE');
        """
    )
    yield conn
    conn.close()


def _payload(**overrides):
    value = {
        "scope_type": "COLLEGE",
        "exam_name": "End Semester Examination",
        "paper_code": "MATH-101",
        "paper_name": "Engineering Mathematics",
        "exam_date": "2026-12-28",
        "start_time": "10:00",
        "end_time": "13:00",
        "room": "Central Hall 1",
        "invigilator_username": "faculty@example.edu",
        "status": "READY",
        "class_ids": [10, 20],
    }
    value.update(overrides)
    return value


def test_college_admin_builds_one_room_from_multiple_branches(exam_db):
    exam_id = save_exam_session(exam_db, 8, "college@example.edu", "vendor_admin", _payload())
    exam_db.commit()

    room = list_exam_sessions(exam_db, 8, "college@example.edu", "vendor_admin")[0]

    assert room["id"] == exam_id
    assert {item["program_code"] for item in room["classes"]} == {"CSE", "IT"}
    assert {item["person_id"] for item in room["candidates"]} == {101, 202}
    assert room["candidate_count"] == 2


def test_branch_admin_cannot_create_cross_branch_room(exam_db):
    with pytest.raises(AcademicLifecycleError) as forbidden:
        save_exam_session(
            exam_db, 8, "cse-admin@example.edu", "branch_admin", _payload()
        )

    assert forbidden.value.code == "FORBIDDEN"


def test_assigned_faculty_marks_only_snapshotted_candidates(exam_db):
    exam_id = save_exam_session(exam_db, 8, "college@example.edu", "vendor_admin", _payload())
    assert can_access_exam_session(
        exam_db, 8, "faculty@example.edu", "faculty", exam_id, write=True
    )

    assert save_exam_attendance(
        exam_db,
        8,
        "faculty@example.edu",
        "faculty",
        exam_id,
        [{"person_id": 101, "status": "present"}],
    ) == 1
    assert exam_db.execute(
        "SELECT status FROM academic_exam_sessions WHERE id = ?", (exam_id,)
    ).fetchone()[0] == "ACTIVE"

    with pytest.raises(AcademicLifecycleError) as invalid:
        save_exam_attendance(
            exam_db,
            8,
            "faculty@example.edu",
            "faculty",
            exam_id,
            [{"person_id": 999, "status": "present"}],
        )
    assert invalid.value.code == "INVALID_CANDIDATE"


def test_ready_transition_rechecks_room_conflicts(exam_db):
    draft_id = save_exam_session(
        exam_db,
        8,
        "college@example.edu",
        "vendor_admin",
        _payload(
            status="DRAFT",
            class_ids=[10],
            candidate_ids=[101],
            room="Central Hall 1",
            invigilator_username="other-faculty@example.edu",
        ),
    )
    save_exam_session(exam_db, 8, "college@example.edu", "vendor_admin", _payload())

    with pytest.raises(AcademicLifecycleError) as conflict:
        update_exam_status(
            exam_db, 8, "college@example.edu", "vendor_admin", draft_id, "READY"
        )

    assert conflict.value.code == "ROOM_CONFLICT"


def test_branch_admin_sees_only_its_part_of_college_room(exam_db):
    save_exam_session(exam_db, 8, "college@example.edu", "vendor_admin", _payload())

    room = list_exam_sessions(
        exam_db, 8, "cse-admin@example.edu", "branch_admin"
    )[0]

    assert [item["id"] for item in room["classes"]] == [10]
    assert [item["person_id"] for item in room["candidates"]] == [101]
    assert room["candidate_count"] == 1
