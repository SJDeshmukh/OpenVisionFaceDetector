import json
import sqlite3

import pytest

from services.academic_lifecycle_service import AcademicLifecycleError
from services.practical_group_service import (
    ensure_practical_group_tables,
    list_practicals,
    replace_practical_group_members,
    save_practical,
)


@pytest.fixture()
def practical_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE classes (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, academic_session_id INTEGER,
            program_id INTEGER, year_of_study INTEGER, semester INTEGER,
            class_year TEXT, division TEXT, branch TEXT, label TEXT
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
        CREATE TABLE academic_sessions (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, code TEXT, start_date DATE
        );
        CREATE TABLE academic_programs (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, code TEXT
        );
        CREATE TABLE academic_subjects (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, academic_session_id INTEGER,
            program_id INTEGER, year_of_study INTEGER, semester INTEGER,
            name TEXT, is_active INTEGER
        );
        CREATE TABLE system_users (
            username TEXT, vendor_id INTEGER, role TEXT, person_id INTEGER
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, name TEXT, custom_data TEXT
        );
        CREATE TABLE student_enrollments (
            id INTEGER PRIMARY KEY, vendor_id INTEGER, person_id INTEGER,
            class_id INTEGER, status TEXT
        );
        INSERT INTO classes VALUES
            (10, 8, 1, 2, 2, 3, '2', 'A', 'CSE', 'CSE Year 2 A'),
            (20, 8, 1, 3, 2, 3, '2', 'A', 'IT', 'IT Year 2 A');
        INSERT INTO academic_branch_admin_scopes VALUES (1, 8, 'branch@example.edu', 1, 2, 1);
        INSERT INTO academic_admin_scopes VALUES (1, 8, 'year@example.edu', 1, 2, 2, 1);
        INSERT INTO academic_sessions VALUES (1, 8, '2026-2027', '2026-06-01');
        INSERT INTO academic_programs VALUES (2, 8, 'CSE');
        INSERT INTO academic_programs VALUES (3, 8, 'IT');
        INSERT INTO academic_subjects VALUES (1, 8, 1, 2, 2, 3, 'Data Structures', 1);
        INSERT INTO system_users VALUES ('faculty@example.edu', 8, 'faculty', NULL);
        """
    )
    for person_id in range(1, 6):
        custom = json.dumps({
            "person_type": "student", "class_id": "10", "class_year": "2",
            "division": "A", "branch": "CSE", "roll_number": str(person_id),
        })
        conn.execute("INSERT INTO faces VALUES (?, 8, ?, ?)", (person_id, f"Student {person_id}", custom))
        conn.execute("INSERT INTO student_enrollments VALUES (?, 8, ?, 10, 'ACTIVE')", (person_id, person_id))
    ensure_practical_group_tables(conn)
    return conn


def _base_payload(**overrides):
    payload = {
        "class_id": 10,
        "name": "Data Structures Lab",
        "subject_name": "Data Structures",
        "session_type": "Practical/Lab",
        "faculty_username": "faculty@example.edu",
        "room": "Lab 2",
        "status": "DRAFT",
        "creation_mode": "EQUAL_BATCHES",
        "factor": 2,
        "use_all_students": True,
    }
    payload.update(overrides)
    return payload


def test_equal_split_balances_all_class_students(practical_db):
    practical_id = save_practical(practical_db, 8, "year@example.edu", _base_payload())
    practical_db.commit()

    practical = list_practicals(practical_db, 8, "branch@example.edu")[0]

    assert practical["id"] == practical_id
    assert "session_start_date" not in practical
    assert [group["student_count"] for group in practical["groups"]] == [3, 2]
    assert practical["student_count"] == 5


def test_optional_practical_can_contain_only_selected_students(practical_db):
    save_practical(practical_db, 8, "year@example.edu", _base_payload(
        name="Optional AI Lab",
        creation_mode="MANUAL",
        use_all_students=False,
        student_ids=[2, 5],
    ))
    practical_db.commit()

    practical = list_practicals(practical_db, 8, "branch@example.edu")[0]

    assert practical["student_count"] == 2
    assert {member["person_id"] for member in practical["groups"][0]["members"]} == {2, 5}


def test_replacing_members_moves_student_between_groups(practical_db):
    save_practical(practical_db, 8, "year@example.edu", _base_payload())
    practical_db.commit()
    practical = list_practicals(practical_db, 8, "branch@example.edu")[0]
    first, second = practical["groups"]

    replace_practical_group_members(
        practical_db, 8, "year@example.edu", second["id"],
        [member["person_id"] for member in second["members"]] + [first["members"][0]["person_id"]],
    )
    practical_db.commit()
    updated = list_practicals(practical_db, 8, "branch@example.edu")[0]

    assert updated["groups"][0]["student_count"] == 2
    assert updated["groups"][1]["student_count"] == 3


def test_year_admin_cannot_create_practical_outside_scope(practical_db):
    with pytest.raises(AcademicLifecycleError) as exc:
        save_practical(practical_db, 8, "year@example.edu", _base_payload(class_id=20))

    assert exc.value.code == "FORBIDDEN"


def test_class_change_is_blocked_while_students_are_mapped(practical_db):
    practical_id = save_practical(practical_db, 8, "year@example.edu", _base_payload())
    practical_db.execute("INSERT INTO academic_admin_scopes VALUES (2, 8, 'year@example.edu', 1, 3, 2, 1)")
    practical_db.execute("INSERT INTO academic_subjects VALUES (2, 8, 1, 3, 2, 3, 'Data Structures', 1)")

    with pytest.raises(AcademicLifecycleError) as exc:
        save_practical(practical_db, 8, "year@example.edu", _base_payload(id=practical_id, class_id=20))

    assert exc.value.code == "PRACTICAL_CLASS_IN_USE"
