import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.academic_access_service import (
    assign_faculty,
    branch_admin_can_access_student,
    branch_admin_can_manage_year_admin,
    class_in_branch_admin_scope,
    class_in_year_admin_scope,
    copy_academic_session_configuration,
    delete_planned_academic_session,
    delete_academic_calendar_event,
    delete_timetable_entry,
    ensure_academic_access_tables,
    faculty_can_access_student,
    faculty_can_use_class_subject,
    list_faculty_assigned_classes,
    list_academic_access,
    list_resolved_academic_schedule,
    remove_faculty_assignment,
    rename_academic_admin,
    replace_branch_admin_scopes,
    replace_year_admin_scopes,
    save_timetable_entry,
    save_timetable_settings,
    save_academic_calendar_event,
    save_academic_event_type,
    save_academic_subject,
    save_institution_holiday,
    year_admin_has_active_scope,
)
from services.academic_lifecycle_service import AcademicLifecycleError, create_academic_program, create_academic_session


@pytest.fixture()
def access_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE system_users (
            username TEXT PRIMARY KEY, password TEXT, password_plain TEXT, role TEXT, vendor_id INTEGER,
            person_id INTEGER, has_set_password INTEGER DEFAULT 0,
            force_password_change INTEGER DEFAULT 0
        );
        CREATE TABLE external_auth_identities (
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, email TEXT, vendor_id INTEGER
        );
        CREATE TABLE active_sessions (
            token TEXT PRIMARY KEY, username TEXT, vendor_id INTEGER
        );
        CREATE TABLE login_email_challenges (
            id TEXT PRIMARY KEY, username TEXT, vendor_id INTEGER
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL,
            name TEXT, phone TEXT, designation TEXT, custom_data TEXT DEFAULT '{}'
        );
        CREATE TABLE classes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL,
            class_year TEXT, division TEXT, branch TEXT, label TEXT,
            mapped_subjects TEXT DEFAULT '[]', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL
        );
        CREATE TABLE lectures (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER);
        INSERT INTO faces (id, vendor_id, name, designation) VALUES (1, 8, 'Ada Faculty', 'Faculty');
        INSERT INTO system_users (username, role, vendor_id, person_id) VALUES
            ('institution@example.edu', 'vendor_admin', 8, NULL),
            ('year1@example.edu', 'year_admin', 8, NULL),
            ('branch@example.edu', 'branch_admin', 8, NULL),
            ('faculty@example.edu', 'faculty', 8, 1),
            ('other@example.edu', 'faculty', 9, NULL);
        """
    )
    ensure_academic_access_tables(conn)
    yield conn
    conn.close()


def _structure(conn):
    session = create_academic_session(conn, 8, {
        "code": "2026-27", "name": "2026-27", "start_date": "2026-06-01",
        "end_date": "2027-05-31", "status": "ACTIVE",
    }, "institution@example.edu")
    program = create_academic_program(conn, 8, {
        "code": "BE-CSE", "name": "B.E. Computer Science", "duration_years": 4,
        "structure": "SEMESTER", "semesters_per_year": 2,
    }, "institution@example.edu")
    other_program = create_academic_program(conn, 8, {
        "code": "BSC", "name": "B.Sc.", "duration_years": 3,
        "structure": "SEMESTER", "semesters_per_year": 2,
    }, "institution@example.edu")
    conn.execute(
        """INSERT INTO classes
           (vendor_id, class_year, division, branch, label, mapped_subjects,
            academic_session_id, program_id, year_of_study, semester, status)
           VALUES (8, '1', 'A', 'CSE', 'BE CSE Year 1 A', '[]', ?, ?, 1, 1, 'ACTIVE')""",
        (session, program),
    )
    allowed_class = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        """INSERT INTO classes
           (vendor_id, class_year, division, branch, label, mapped_subjects,
            academic_session_id, program_id, year_of_study, semester, status)
           VALUES (8, '2', 'A', 'CSE', 'BE CSE Year 2 A', '[]', ?, ?, 2, 3, 'ACTIVE')""",
        (session, program),
    )
    denied_class = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    replace_year_admin_scopes(conn, 8, "year1@example.edu", [
        {"academic_session_id": session, "program_id": program, "year_of_study": 1},
        {"academic_session_id": session, "program_id": program, "year_of_study": 2},
    ], "institution@example.edu")
    conn.commit()
    return session, program, other_program, allowed_class, denied_class


def test_year_admin_scope_filters_classes(access_db):
    session, program, _, allowed, denied = _structure(access_db)
    replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
        "academic_session_id": session, "program_id": program, "year_of_study": 1,
    }], "institution@example.edu")
    access_db.commit()

    assert class_in_year_admin_scope(access_db, 8, "year1@example.edu", allowed)
    assert not class_in_year_admin_scope(access_db, 8, "year1@example.edu", denied)
    result = list_academic_access(access_db, 8, "year1@example.edu", "year_admin")
    assert [item["id"] for item in result["classes"]] == [allowed]
    assert result["classes"][0]["class_status"] == "ACTIVE"
    assert result["classes"][0]["session_status"] == "ACTIVE"
    assert result["scopes"][0]["program_code"] == "BE-CSE"
    assert result["branch_scopes"][0]["program_code"] == "BE-CSE"


def test_faculty_provisioning_requires_an_active_year_admin_scope(access_db):
    assert not year_admin_has_active_scope(access_db, 8, "year1@example.edu")

    _structure(access_db)

    assert year_admin_has_active_scope(access_db, 8, "year1@example.edu")
    assert not year_admin_has_active_scope(access_db, 8, "branch@example.edu")


def test_branch_admin_cannot_mutate_year_owned_academic_data(access_db):
    session, program, _, allowed, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")

    with pytest.raises(AcademicLifecycleError) as forbidden:
        assign_faculty(access_db, 8, "branch@example.edu", "branch_admin", {
            "faculty_username": "faculty@example.edu", "class_id": allowed,
            "subject_name": "Data Structures",
        })

    assert forbidden.value.status == 403


def test_branch_admin_can_create_year_admin_only_inside_its_branch(access_db):
    session, program, other_program, _, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")

    replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
        "academic_session_id": session, "program_id": program, "year_of_study": 1,
    }], "branch@example.edu", "branch_admin")
    assert branch_admin_can_manage_year_admin(
        access_db, 8, "branch@example.edu", "year1@example.edu"
    )
    branch_view = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    assert [scope["username"] for scope in branch_view["scopes"]] == ["year1@example.edu"]
    assert len(branch_view["oversight"]["branches"]) == 1
    assert branch_view["oversight"]["branches"][0]["program_id"] == program
    assert branch_view["oversight"]["branches"][0]["year_admins"][0]["username"] == "year1@example.edu"

    with pytest.raises(AcademicLifecycleError) as forbidden:
        replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
            "academic_session_id": session, "program_id": other_program, "year_of_study": 1,
        }], "branch@example.edu", "branch_admin")
    assert forbidden.value.status == 403


def test_academic_admin_email_can_change_without_losing_scope(access_db):
    session, program, _, allowed, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    access_db.execute(
        "INSERT INTO active_sessions (token, username, vendor_id) VALUES ('old-token', 'branch@example.edu', 8)"
    )
    access_db.execute(
        "INSERT INTO login_email_challenges (id, username, vendor_id) VALUES ('challenge', 'branch@example.edu', 8)"
    )
    access_db.execute(
        "INSERT INTO external_auth_identities (username, email, vendor_id) VALUES ('branch@example.edu', 'branch@example.edu', 8)"
    )

    renamed = rename_academic_admin(
        access_db, 8, "branch@example.edu", "new.branch@example.edu", "branch_admin"
    )
    access_db.commit()

    assert renamed == "new.branch@example.edu"
    assert class_in_branch_admin_scope(access_db, 8, renamed, allowed)
    assert access_db.execute(
        "SELECT 1 FROM system_users WHERE username = 'branch@example.edu'"
    ).fetchone() is None
    assert access_db.execute(
        "SELECT email FROM external_auth_identities WHERE username = ?", (renamed,)
    ).fetchone()[0] == renamed
    assert access_db.execute("SELECT COUNT(*) FROM active_sessions").fetchone()[0] == 0
    assert access_db.execute("SELECT COUNT(*) FROM login_email_challenges").fetchone()[0] == 0


def test_academic_admin_email_rejects_existing_identity(access_db):
    with pytest.raises(AcademicLifecycleError) as duplicate:
        rename_academic_admin(
            access_db, 8, "branch@example.edu", "year1@example.edu", "branch_admin"
        )
    assert duplicate.value.status == 409


def test_scope_rejects_wrong_tenant_and_invalid_year(access_db):
    session, program, _, _, _ = _structure(access_db)
    with pytest.raises(AcademicLifecycleError, match="between 1 and 4"):
        replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
            "academic_session_id": session, "program_id": program, "year_of_study": 5,
        }], "institution@example.edu")

    other_session = create_academic_session(access_db, 9, {
        "code": "2026-27", "name": "Other", "start_date": "2026-06-01",
        "end_date": "2027-05-31", "status": "ACTIVE",
    }, "other@example.edu")
    with pytest.raises(AcademicLifecycleError, match="session not found"):
        replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
            "academic_session_id": other_session, "program_id": program, "year_of_study": 1,
        }], "institution@example.edu")


def test_faculty_assignment_is_scoped_and_keeps_class_mapping_in_sync(access_db):
    session, program, _, allowed, denied = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": allowed, "name": "Data Structures"})
    access_db.commit()

    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "class_id": allowed,
        "subject_name": "Data Structures",
    })
    access_db.commit()
    assignment = access_db.execute(
        "SELECT id FROM faculty_academic_assignments WHERE class_id = ?", (allowed,)
    ).fetchone()
    assert assignment
    mapped = json.loads(access_db.execute("SELECT mapped_subjects FROM classes WHERE id = ?", (allowed,)).fetchone()[0])
    assert mapped == [{"subject": "Data Structures", "faculty": "faculty@example.edu"}]

    access_db.execute(
        """INSERT INTO faces (id, vendor_id, name, designation, custom_data)
           VALUES (2, 8, 'Assigned Student', 'Student', ?)""",
        (json.dumps({"person_type": "student", "class_id": str(allowed),
                     "class_year": "1", "division": "A", "branch": "CSE"}),),
    )
    access_db.execute(
        """INSERT INTO faces (id, vendor_id, name, designation, custom_data)
           VALUES (3, 8, 'Other Student', 'Student', ?)""",
        (json.dumps({"person_type": "student", "class_year": "2",
                     "division": "A", "branch": "CSE"}),),
    )
    access_db.commit()
    assert faculty_can_access_student(access_db, 8, "faculty@example.edu", 2)
    assert not faculty_can_access_student(access_db, 8, "faculty@example.edu", 3)
    assert not faculty_can_access_student(access_db, 9, "faculty@example.edu", 2)

    with pytest.raises(AcademicLifecycleError) as forbidden:
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "faculty@example.edu", "class_id": denied,
            "subject_name": "Algorithms",
        })
    assert forbidden.value.status == 404

    remove_faculty_assignment(access_db, 8, "year1@example.edu", "year_admin", assignment[0])
    access_db.commit()
    assert json.loads(access_db.execute("SELECT mapped_subjects FROM classes WHERE id = ?", (allowed,)).fetchone()[0]) == []


def test_branch_admin_account_can_receive_a_faculty_assignment(access_db):
    session, program, _, allowed, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {
        "class_id": allowed, "name": "Engineering Mathematics",
    })

    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "branch@example.edu", "class_id": allowed,
        "subject_name": "Engineering Mathematics",
    })
    access_db.commit()

    assigned = list_faculty_assigned_classes(access_db, 8, "branch@example.edu")
    assert [item["id"] for item in assigned] == [allowed]
    assert assigned[0]["mapped_subjects"] == [{
        "subject": "Engineering Mathematics", "faculty": "branch@example.edu",
    }]
    access = list_academic_access(access_db, 8, "year1@example.edu", "year_admin")
    assert "branch@example.edu" in {item["username"] for item in access["faculty"]}


def test_year_admin_account_can_receive_a_faculty_assignment(access_db):
    _, _, _, allowed, _ = _structure(access_db)
    save_academic_subject(access_db, 8, "year1@example.edu", {
        "class_id": allowed, "name": "Applied Physics",
    })

    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "year1@example.edu", "class_id": allowed,
        "subject_name": "Applied Physics",
    })
    access_db.commit()

    assigned = list_faculty_assigned_classes(access_db, 8, "year1@example.edu")
    assert [item["id"] for item in assigned] == [allowed]
    assert assigned[0]["mapped_subjects"] == [{
        "subject": "Applied Physics", "faculty": "year1@example.edu",
    }]


def test_college_admin_account_can_receive_a_faculty_assignment(access_db):
    _, _, _, allowed, _ = _structure(access_db)
    save_academic_subject(access_db, 8, "year1@example.edu", {
        "class_id": allowed, "name": "Engineering Drawing",
    })

    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "institution@example.edu", "class_id": allowed,
        "subject_name": "Engineering Drawing",
    })
    access_db.commit()

    assigned = list_faculty_assigned_classes(
        access_db, 8, "institution@example.edu",
    )
    assert [item["id"] for item in assigned] == [allowed]
    assert assigned[0]["mapped_subjects"] == [{
        "subject": "Engineering Drawing", "faculty": "institution@example.edu",
    }]


def test_cannot_assign_faculty_from_another_tenant(access_db):
    session, program, _, allowed, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": allowed, "name": "Physics"})
    with pytest.raises(AcademicLifecycleError) as missing:
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "other@example.edu", "class_id": allowed, "subject_name": "Physics",
        })
    assert missing.value.status == 404


def test_branch_admin_scope_controls_faculty_and_timetable(access_db):
    session, program, other_program, allowed, denied = _structure(access_db)
    access_db.execute(
        """INSERT INTO classes
           (vendor_id, class_year, division, branch, label, mapped_subjects,
            academic_session_id, program_id, year_of_study, semester, status)
           VALUES (8, '1', 'A', 'BSC', 'BSC Year 1 A', '[]', ?, ?, 1, 1, 'ACTIVE')""",
        (session, other_program),
    )
    outside_branch = access_db.execute("SELECT last_insert_rowid()").fetchone()[0]
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    access_db.commit()
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": allowed, "name": "Data Structures"})

    assert class_in_branch_admin_scope(access_db, 8, "branch@example.edu", allowed)
    assert class_in_branch_admin_scope(access_db, 8, "branch@example.edu", denied)
    assert not class_in_branch_admin_scope(access_db, 8, "branch@example.edu", outside_branch)
    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "class_id": allowed,
        "subject_name": "Data Structures",
    })
    entry_id = save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": allowed, "faculty_username": "faculty@example.edu",
        "subject_name": "Data Structures", "weekday": 1, "period_number": 2,
        "start_time": "10:00", "end_time": "11:00", "room": "Lab 1",
    })
    access_db.commit()
    result = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    assert {item["id"] for item in result["classes"]} == {allowed, denied}
    assert result["timetable"][0]["subject_name"] == "Data Structures"
    delete_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", entry_id)
    access_db.commit()
    assert access_db.execute("SELECT COUNT(*) FROM academic_timetable_entries").fetchone()[0] == 0
    with pytest.raises(AcademicLifecycleError) as forbidden:
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "faculty@example.edu", "class_id": outside_branch,
            "subject_name": "Statistics",
        })
    assert forbidden.value.status == 403


def test_active_configured_practical_is_available_and_can_be_scheduled(access_db):
    session, program, _, allowed, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    access_db.execute(
        """INSERT INTO academic_practicals
           (vendor_id, class_id, name, subject_name, session_type,
            faculty_username, room, status, created_by)
           VALUES (8, ?, 'Data Structures Lab', 'Data Structures', 'Practical/Lab',
                   'faculty@example.edu', 'Lab 4', 'ACTIVE', 'year1@example.edu')""",
        (allowed,),
    )
    practical_id = access_db.execute("SELECT last_insert_rowid()").fetchone()[0]
    access_db.execute(
        """INSERT INTO academic_practicals
           (vendor_id, class_id, name, subject_name, session_type,
            faculty_username, room, status, created_by)
           VALUES (8, ?, 'Draft Lab', 'Data Structures', 'Practical/Lab',
                   'faculty@example.edu', 'Lab 5', 'DRAFT', 'year1@example.edu')""",
        (allowed,),
    )
    access_db.commit()

    listed = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    assert [item["name"] for item in listed["practicals"]] == ["Data Structures Lab"]

    entry_id = save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": allowed,
        "practical_id": practical_id,
        # The server must use the trusted practical configuration, not these values.
        "faculty_username": "spoofed@example.edu",
        "subject_name": "Spoofed subject",
        "weekday": 2,
        "period_number": 3,
        "start_time": "11:00",
        "end_time": "12:00",
    })
    stored = access_db.execute(
        "SELECT faculty_username, subject_name, room, practical_id FROM academic_timetable_entries WHERE id = ?",
        (entry_id,),
    ).fetchone()
    assert dict(stored) == {
        "faculty_username": "faculty@example.edu",
        "subject_name": "Data Structures",
        "room": "Lab 4",
        "practical_id": practical_id,
    }
    schedule = list_resolved_academic_schedule(
        access_db, 8, "faculty@example.edu", "faculty", "2026-06-09", allowed,
    )
    assert len(schedule) == 1
    assert schedule[0]["category"] == "PRACTICAL"
    assert schedule[0]["practical_id"] == practical_id
    assert schedule[0]["title"] == "Data Structures Lab"

    assigned = list_faculty_assigned_classes(access_db, 8, "faculty@example.edu")
    assert [item["id"] for item in assigned] == [allowed]
    assert assigned[0]["mapped_subjects"] == [{
        "subject": "Data Structures", "faculty": "faculty@example.edu",
    }]


def test_timetable_rejects_invalid_times_and_resource_overlaps(access_db):
    session, program, _, first_class, second_class = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    access_db.execute(
        "INSERT INTO system_users (username, role, vendor_id) VALUES ('faculty2@example.edu', 'faculty', 8)"
    )
    for class_id in (first_class, second_class):
        save_academic_subject(access_db, 8, "year1@example.edu", {
            "class_id": class_id, "name": "Data Structures",
        })
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "faculty@example.edu", "class_id": class_id,
            "subject_name": "Data Structures",
        })
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "faculty2@example.edu", "class_id": class_id,
            "subject_name": "Data Structures",
        })

    save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": first_class, "faculty_username": "faculty@example.edu",
        "subject_name": "Data Structures", "weekday": 1, "period_number": 1,
        "start_time": "10:00", "end_time": "11:00", "room": "Lab 1",
    })

    with pytest.raises(AcademicLifecycleError) as invalid_time:
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            "class_id": first_class, "faculty_username": "faculty@example.edu",
            "subject_name": "Data Structures", "weekday": 1, "period_number": 2,
            "start_time": "11:00", "end_time": "10:00", "room": "Lab 2",
        })
    assert invalid_time.value.code == "INVALID_TIMETABLE_TIME"

    with pytest.raises(AcademicLifecycleError) as class_conflict:
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            "class_id": first_class, "faculty_username": "faculty2@example.edu",
            "subject_name": "Data Structures", "weekday": 1, "period_number": 2,
            "start_time": "10:30", "end_time": "11:30", "room": "Lab 2",
        })
    assert class_conflict.value.code == "TIMETABLE_TIME_CONFLICT"
    assert "class already has" in str(class_conflict.value).lower()

    with pytest.raises(AcademicLifecycleError) as faculty_conflict:
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            "class_id": second_class, "faculty_username": "faculty@example.edu",
            "subject_name": "Data Structures", "weekday": 1, "period_number": 1,
            "start_time": "10:30", "end_time": "11:30", "room": "Lab 2",
        })
    assert faculty_conflict.value.code == "TIMETABLE_TIME_CONFLICT"
    assert "faculty member" in str(faculty_conflict.value).lower()

    with pytest.raises(AcademicLifecycleError) as room_conflict:
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            "class_id": second_class, "faculty_username": "faculty2@example.edu",
            "subject_name": "Data Structures", "weekday": 1, "period_number": 1,
            "start_time": "10:30", "end_time": "11:30", "room": "lab 1",
        })
    assert room_conflict.value.code == "TIMETABLE_TIME_CONFLICT"
    assert "occupied" in str(room_conflict.value).lower()

    adjacent_id = save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": second_class, "faculty_username": "faculty2@example.edu",
        "subject_name": "Data Structures", "weekday": 1, "period_number": 1,
        "start_time": "11:00", "end_time": "12:00", "room": "Lab 1",
    })
    assert adjacent_id


def test_timetable_settings_control_teaching_days_and_hours(access_db):
    session, program, _, class_id, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {
        "class_id": class_id, "name": "Data Structures",
    })
    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "class_id": class_id,
        "subject_name": "Data Structures",
    })

    settings = save_timetable_settings(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": class_id,
        "day_start_time": "08:00",
        "day_end_time": "17:00",
        "teaching_weekdays": [1, 2, 3, 4, 5],
    })
    assert settings["teaching_weekdays"] == [1, 2, 3, 4, 5]
    result = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    stored = next(item for item in result["timetable_settings"] if item["class_id"] == class_id)
    assert stored["day_start_time"] == "08:00"
    assert stored["day_end_time"] == "17:00"

    base_entry = {
        "class_id": class_id,
        "faculty_username": "faculty@example.edu",
        "subject_name": "Data Structures",
        "period_number": 1,
        "room": "Lab 1",
    }
    with pytest.raises(AcademicLifecycleError) as disabled_day:
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            **base_entry, "weekday": 6, "start_time": "09:00", "end_time": "10:00",
        })
    assert disabled_day.value.code == "TIMETABLE_DAY_DISABLED"

    with pytest.raises(AcademicLifecycleError) as outside_hours:
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            **base_entry, "weekday": 1, "start_time": "07:30", "end_time": "08:30",
        })
    assert outside_hours.value.code == "TIMETABLE_OUTSIDE_ACADEMIC_DAY"

    entry_id = save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
        **base_entry, "weekday": 1, "start_time": "08:00", "end_time": "09:00",
    })
    assert entry_id
    with pytest.raises(AcademicLifecycleError) as existing_conflict:
        save_timetable_settings(access_db, 8, "year1@example.edu", "year_admin", {
            "class_id": class_id,
            "day_start_time": "09:00",
            "day_end_time": "17:00",
            "teaching_weekdays": [1, 2, 3, 4, 5],
        })
    assert existing_conflict.value.code == "ACADEMIC_DAY_HAS_CONFLICTS"


def test_branch_admin_student_access_is_limited_to_assigned_program(access_db):
    session, program, other_program, allowed, _ = _structure(access_db)
    access_db.execute(
        """INSERT INTO classes
           (vendor_id, class_year, division, branch, label, mapped_subjects,
            academic_session_id, program_id, year_of_study, semester, status)
           VALUES (8, '1', 'A', 'BSC', 'BSC Year 1 A', '[]', ?, ?, 1, 1, 'ACTIVE')""",
        (session, other_program),
    )
    outside_class = access_db.execute("SELECT last_insert_rowid()").fetchone()[0]
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    access_db.execute(
        "INSERT INTO faces (id, vendor_id, name, custom_data) VALUES (20, 8, 'Allowed Student', ?)",
        (json.dumps({"person_type": "student", "class_id": str(allowed)}),),
    )
    access_db.execute(
        "INSERT INTO faces (id, vendor_id, name, custom_data) VALUES (21, 8, 'Outside Student', ?)",
        (json.dumps({"person_type": "student", "class_id": str(outside_class)}),),
    )
    access_db.commit()

    assert branch_admin_can_access_student(access_db, 8, "branch@example.edu", 20)
    assert not branch_admin_can_access_student(access_db, 8, "branch@example.edu", 21)
    assert not branch_admin_can_access_student(access_db, 9, "branch@example.edu", 20)


def test_branch_calendar_overrides_timetable_and_controls_attendance(access_db):
    session, program, _, allowed, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": allowed, "name": "Data Structures"})
    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "class_id": allowed,
        "subject_name": "Data Structures",
    })
    save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": allowed, "faculty_username": "faculty@example.edu",
        "subject_name": "Data Structures", "weekday": 1, "period_number": 2,
        "start_time": "10:00", "end_time": "11:00", "room": "Room 4",
    })
    access = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    exam_type = next(item for item in access["event_types"] if item["name"] == "In-semester Exam")
    holiday_type = next(item for item in access["event_types"] if item["name"] == "Holiday")
    exam_id = save_academic_calendar_event(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": allowed, "event_type_id": exam_type["id"], "event_date": "2026-06-08",
        "period_number": 2, "start_time": "09:30", "end_time": "11:30",
        "faculty_username": "faculty@example.edu", "subject_name": "Data Structures",
        "title": "Data Structures In-semester", "room": "Exam Hall 1",
    })
    save_academic_calendar_event(access_db, 8, "year1@example.edu", "year_admin", {
        "class_id": allowed, "event_type_id": holiday_type["id"], "event_date": "2026-06-09",
        "title": "Foundation Day",
    })
    access_db.commit()

    monday = list_resolved_academic_schedule(
        access_db, 8, "faculty@example.edu", "faculty", "2026-06-08", allowed,
    )
    assert len(monday) == 1
    assert monday[0]["source"] == "CALENDAR"
    assert monday[0]["category"] == "EXAM"
    assert monday[0]["attendance_mode"] == "REQUIRED"
    tuesday = list_resolved_academic_schedule(
        access_db, 8, "faculty@example.edu", "faculty", "2026-06-09", allowed,
    )
    assert len(tuesday) == 1
    assert tuesday[0]["category"] == "HOLIDAY"
    assert tuesday[0]["attendance_mode"] == "DISABLED"

    delete_academic_calendar_event(access_db, 8, "year1@example.edu", "year_admin", exam_id)
    access_db.commit()
    monday_after_delete = list_resolved_academic_schedule(
        access_db, 8, "faculty@example.edu", "faculty", "2026-06-08", allowed,
    )
    assert monday_after_delete[0]["source"] == "TIMETABLE"


def test_faculty_can_resolve_own_schedule_across_assigned_classes(access_db):
    _, _, _, first_class, second_class = _structure(access_db)
    for class_id, subject, period, start, end in (
        (first_class, "Data Structures", 1, "09:00", "10:00"),
        (second_class, "Applied Mathematics", 2, "10:00", "11:00"),
    ):
        save_academic_subject(access_db, 8, "year1@example.edu", {
            "class_id": class_id, "name": subject,
        })
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "faculty@example.edu", "class_id": class_id,
            "subject_name": subject,
        })
        save_timetable_entry(access_db, 8, "year1@example.edu", "year_admin", {
            "class_id": class_id, "faculty_username": "faculty@example.edu",
            "subject_name": subject, "weekday": 1, "period_number": period,
            "start_time": start, "end_time": end,
        })
    access_db.commit()

    schedule = list_resolved_academic_schedule(
        access_db, 8, "faculty@example.edu", "faculty", "2026-06-08",
        assigned_to_me=True,
    )

    assert [(item["class_id"], item["subject_name"]) for item in schedule] == [
        (first_class, "Data Structures"),
        (second_class, "Applied Mathematics"),
    ]
    with pytest.raises(AcademicLifecycleError) as forbidden:
        list_resolved_academic_schedule(
            access_db, 8, "institution@example.edu", "college_admin", "2026-06-08",
            assigned_to_me=True,
        )
    assert forbidden.value.status == 403


def test_custom_event_type_is_limited_to_assigned_branch(access_db):
    session, program, other_program, _, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    event_type_id = save_academic_event_type(access_db, 8, "year1@example.edu", "year_admin", {
        "program_id": program, "name": "Unit Test", "category": "EXAM",
        "attendance_mode": "OPTIONAL", "color": "#123456",
    })
    assert event_type_id
    with pytest.raises(AcademicLifecycleError) as forbidden:
        save_academic_event_type(access_db, 8, "year1@example.edu", "year_admin", {
            "program_id": other_program, "name": "Unauthorized Type", "category": "OTHER",
            "attendance_mode": "DISABLED",
        })
    assert forbidden.value.status == 403


def test_college_holiday_overrides_every_class_schedule(access_db):
    session, program, _, allowed, denied = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": allowed, "name": "Data Structures"})
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": denied, "name": "Data Structures"})
    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "class_id": allowed, "subject_name": "Data Structures",
    })
    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "class_id": denied, "subject_name": "Data Structures",
    })
    save_institution_holiday(access_db, 8, "institution@example.edu", {
        "academic_session_id": session, "name": "Foundation Day", "holiday_date": "2026-06-08",
    })
    access_db.commit()
    for class_id in (allowed, denied):
        schedule = list_resolved_academic_schedule(access_db, 8, "faculty@example.edu", "faculty", "2026-06-08", class_id)
        assert len(schedule) == 1
        assert schedule[0]["source"] == "INSTITUTION_HOLIDAY"
        assert schedule[0]["attendance_mode"] == "DISABLED"


def test_subject_is_specific_to_branch_and_year(access_db):
    session, program, _, year_one, year_two = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {"class_id": year_one, "name": "Programming I"})
    with pytest.raises(AcademicLifecycleError, match="Create this subject"):
        assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
            "faculty_username": "faculty@example.edu", "class_id": year_two, "subject_name": "Programming I",
        })


def test_subject_can_be_created_from_branch_scope_without_a_class(access_db):
    session = create_academic_session(access_db, 8, {
        "code": "2027-28", "name": "2027-28", "start_date": "2027-06-01",
        "end_date": "2028-05-31", "status": "ACTIVE",
    }, "institution@example.edu")
    program = create_academic_program(access_db, 8, {
        "code": "BE-IT", "name": "B.E. Information Technology", "duration_years": 4,
        "structure": "SEMESTER", "semesters_per_year": 2,
    }, "institution@example.edu")
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
        "academic_session_id": session, "program_id": program, "year_of_study": 3,
    }], "institution@example.edu")

    save_academic_subject(access_db, 8, "year1@example.edu", {
        "academic_session_id": session, "program_id": program,
        "year_of_study": 3, "name": "Operating Systems",
    })
    access_db.commit()

    subject = access_db.execute(
        """SELECT academic_session_id, program_id, year_of_study, name
           FROM academic_subjects WHERE vendor_id = 8"""
    ).fetchone()
    assert tuple(subject) == (session, program, 3, "Operating Systems")
    result = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    assert result["classes"] == []
    assert result["branch_scopes"][0]["duration_years"] == 4
    assert result["subjects"][0]["name"] == "Operating Systems"


def test_subject_scope_rejects_unassigned_branch_and_invalid_year(access_db):
    session, program, other_program, _, _ = _structure(access_db)
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")

    with pytest.raises(AcademicLifecycleError) as forbidden:
        save_academic_subject(access_db, 8, "year1@example.edu", {
            "academic_session_id": session, "program_id": other_program,
            "year_of_study": 1, "name": "Statistics",
        })
    assert forbidden.value.status == 403

    with pytest.raises(AcademicLifecycleError) as invalid_year:
        save_academic_subject(access_db, 8, "year1@example.edu", {
            "academic_session_id": session, "program_id": program,
            "year_of_study": 5, "name": "Invalid Year Subject",
        })
    assert invalid_year.value.status == 403


def test_year_admin_assigns_faculty_by_year_and_semester_without_division(access_db):
    session = create_academic_session(access_db, 8, {
        "code": "2028-29", "name": "2028-29", "start_date": "2028-06-01",
        "end_date": "2029-05-31", "status": "ACTIVE",
    }, "institution@example.edu")
    program = create_academic_program(access_db, 8, {
        "code": "BE-AI", "name": "B.E. Artificial Intelligence", "duration_years": 4,
        "structure": "SEMESTER", "semesters_per_year": 2,
    }, "institution@example.edu")
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
        "academic_session_id": session, "program_id": program, "year_of_study": 2,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {
        "academic_session_id": session, "program_id": program,
        "year_of_study": 2, "semester": 3, "name": "Machine Learning",
    })

    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "academic_session_id": session,
        "program_id": program, "year_of_study": 2, "semester": 3,
        "subject_name": "Machine Learning",
    })
    access_db.commit()

    result = list_academic_access(access_db, 8, "branch@example.edu", "branch_admin")
    assert len(result["classes"]) == 1
    assert result["classes"][0]["division"] == ""
    assert result["classes"][0]["semester"] == 3
    assert result["subjects"][0]["semester"] == 3
    assert result["scope_assignments"][0]["faculty_username"] == "faculty@example.edu"
    assert result["scope_assignments"][0]["year_of_study"] == 2
    assert result["scope_assignments"][0]["semester"] == 3
    branch_oversight = next(
        item for item in result["oversight"]["branches"]
        if item["program_id"] == program
    )
    assert branch_oversight["branch_admins"][0]["username"] == "branch@example.edu"
    assert branch_oversight["counts"]["year_admins"] == 1
    assert branch_oversight["counts"]["faculty"] == 1
    year_oversight = branch_oversight["year_admins"][0]
    assert year_oversight["username"] == "year1@example.edu"
    assert year_oversight["counts"]["subjects"] == 1
    assert year_oversight["faculty"][0]["name"] == "Ada Faculty"
    assert year_oversight["faculty"][0]["assignments"][0]["subject_name"] == "Machine Learning"
    assert "password" not in year_oversight

    # A division created after the scope assignment must appear automatically
    # on the assigned faculty login without editing legacy mapped_subjects JSON.
    access_db.execute(
        """INSERT INTO classes
           (vendor_id, class_year, division, branch, label, mapped_subjects,
            academic_session_id, program_id, year_of_study, semester, status)
           VALUES (8, '2', 'A', 'BE-AI', 'BE AI Year 2 A', '[]', ?, ?, 2, 3, 'ACTIVE')""",
        (session, program),
    )
    access_db.commit()
    faculty_classes = list_faculty_assigned_classes(
        access_db, 8, "faculty@example.edu",
    )
    division_class = next(item for item in faculty_classes if item["division"] == "A")
    assert division_class["mapped_subjects"] == [{
        "subject": "Machine Learning", "faculty": "faculty@example.edu",
    }]
    assert faculty_can_use_class_subject(
        access_db.cursor(), 8, "faculty@example.edu", "2", "A", "BE-AI", "Machine Learning",
    )
    assert not faculty_can_use_class_subject(
        access_db.cursor(), 8, "other@example.edu", "2", "A", "BE-AI", "Machine Learning",
    )

    institution_view = list_academic_access(
        access_db, 8, "institution@example.edu", "vendor_admin",
    )
    assert institution_view["scope_assignments"][0]["faculty_username"] == "faculty@example.edu"
    assert institution_view["scope_assignments"][0]["program_id"] == program
    institution_branch = next(
        item for item in institution_view["oversight"]["branches"]
        if item["program_id"] == program
    )
    assert institution_branch["branch_admins"][0]["username"] == "branch@example.edu"
    assert institution_branch["year_admins"][0]["faculty"][0]["username"] == "faculty@example.edu"
    assert institution_view["oversight"]["faculty_directory"][0]["assignments"][0]["program_id"] == program

    with pytest.raises(AcademicLifecycleError, match="between 3 and 4"):
        save_academic_subject(access_db, 8, "year1@example.edu", {
            "academic_session_id": session, "program_id": program,
            "year_of_study": 2, "semester": 5, "name": "Invalid Semester",
        })


def test_faculty_assignment_can_omit_semester_and_division(access_db):
    session, _, _, _, _ = _structure(access_db)
    program = create_academic_program(access_db, 8, {
        "code": "BE-IT", "name": "B.E. Information Technology", "duration_years": 4,
        "structure": "SEMESTER", "semesters_per_year": 2,
    }, "institution@example.edu")
    replace_branch_admin_scopes(access_db, 8, "branch@example.edu", [{
        "academic_session_id": session, "program_id": program,
    }], "institution@example.edu")
    replace_year_admin_scopes(access_db, 8, "year1@example.edu", [{
        "academic_session_id": session, "program_id": program, "year_of_study": 1,
    }], "institution@example.edu")
    save_academic_subject(access_db, 8, "year1@example.edu", {
        "academic_session_id": session, "program_id": program,
        "year_of_study": 1, "name": "Foundation Course",
    })
    assign_faculty(access_db, 8, "year1@example.edu", "year_admin", {
        "faculty_username": "faculty@example.edu", "academic_session_id": session,
        "program_id": program, "year_of_study": 1,
        "subject_name": "Foundation Course",
    })
    access_db.commit()

    faculty_classes = list_faculty_assigned_classes(access_db, 8, "faculty@example.edu")
    assert any(
        item["division"] == "" and item["mapped_subjects"] == [{
            "subject": "Foundation Course", "faculty": "faculty@example.edu",
        }]
        for item in faculty_classes
    )


def test_copy_configuration_and_delete_planned_session(access_db):
    source_session, program, _, source_class, _ = _structure(access_db)
    target_session = create_academic_session(access_db, 8, {
        "code": "2027-28", "name": "2027-28", "start_date": "2027-06-01",
        "end_date": "2028-05-31", "status": "PLANNED",
    }, "institution@example.edu")
    access_db.execute(
        """INSERT INTO academic_subjects
           (vendor_id, academic_session_id, program_id, year_of_study, semester, name, created_by)
           VALUES (8, ?, ?, 1, 1, 'Mathematics', 'branch@example.edu')""",
        (source_session, program),
    )
    access_db.execute(
        """INSERT INTO academic_admin_scopes
           (vendor_id, username, academic_session_id, program_id, year_of_study, created_by)
           VALUES (8, 'year1@example.edu', ?, NULL, 1, 'institution@example.edu')""",
        (source_session,),
    )
    access_db.execute(
        """INSERT INTO academic_branch_admin_scopes
           (vendor_id, username, academic_session_id, program_id, created_by)
           VALUES (8, 'branch@example.edu', ?, ?, 'institution@example.edu')""",
        (source_session, program),
    )
    access_db.execute(
        """INSERT INTO academic_faculty_scope_assignments
           (vendor_id, faculty_username, academic_session_id, program_id,
            year_of_study, semester, subject_name, assigned_by)
           VALUES (8, 'faculty@example.edu', ?, ?, 1, 1, 'Mathematics', 'branch@example.edu')""",
        (source_session, program),
    )
    access_db.execute(
        """INSERT INTO faculty_academic_assignments
           (vendor_id, faculty_username, class_id, subject_name, assigned_by)
           VALUES (8, 'faculty@example.edu', ?, 'Mathematics', 'branch@example.edu')""",
        (source_class,),
    )
    access_db.execute(
        """INSERT INTO academic_timetable_entries
           (vendor_id, class_id, faculty_username, subject_name, weekday,
            period_number, start_time, end_time, room, created_by)
           VALUES (8, ?, 'faculty@example.edu', 'Mathematics', 1, 1,
                   '09:00', '10:00', 'A-101', 'branch@example.edu')""",
        (source_class,),
    )
    access_db.execute(
        """INSERT INTO academic_timetable_settings
           (vendor_id, class_id, day_start_time, day_end_time, teaching_weekdays, created_by)
           VALUES (8, ?, '08:00', '17:00', '[1,2,3,4,5]', 'branch@example.edu')""",
        (source_class,),
    )
    access_db.execute(
        """INSERT INTO academic_institution_holidays
           (vendor_id, academic_session_id, name, holiday_date, created_by)
           VALUES (8, ?, 'Founders Day', '2026-08-01', 'institution@example.edu')""",
        (source_session,),
    )
    practical_cursor = access_db.execute(
        """INSERT INTO academic_practicals
           (vendor_id, class_id, name, subject_name, session_type,
            faculty_username, room, status, created_by)
           VALUES (8, ?, 'Mathematics Lab', 'Mathematics', 'Practical/Lab',
                   'faculty@example.edu', 'Lab 1', 'ACTIVE', 'branch@example.edu')""",
        (source_class,),
    )
    access_db.execute(
        """INSERT INTO academic_practical_groups
           (vendor_id, practical_id, name, sort_order) VALUES (8, ?, 'Batch A', 1)""",
        (practical_cursor.lastrowid,),
    )
    access_db.commit()

    copied = copy_academic_session_configuration(
        access_db, 8, source_session, target_session, "institution@example.edu",
    )
    access_db.commit()

    assert copied == {
        "classes": 2,
        "subjects": 1,
        "year_admin_scopes": 3,
        "branch_admin_scopes": 1,
        "faculty_scope_assignments": 1,
        "faculty_class_assignments": 1,
        "timetable_entries": 1,
        "timetable_settings": 1,
        "practicals": 1,
        "practical_groups": 1,
    }
    target_classes = access_db.execute(
        "SELECT id, status FROM classes WHERE vendor_id = 8 AND academic_session_id = ? ORDER BY id",
        (target_session,),
    ).fetchall()
    assert len(target_classes) == 2
    assert {row["status"] for row in target_classes} == {"ARCHIVED"}
    copied_setting = access_db.execute(
        """SELECT day_start_time, day_end_time, teaching_weekdays
           FROM academic_timetable_settings WHERE class_id = ?""",
        (target_classes[0]["id"],),
    ).fetchone()
    assert copied_setting["day_start_time"] == "08:00"
    assert copied_setting["day_end_time"] == "17:00"
    target_class_ids = [row["id"] for row in target_classes]
    assert access_db.execute(
        "SELECT COUNT(*) FROM academic_institution_holidays WHERE academic_session_id = ?",
        (target_session,),
    ).fetchone()[0] == 0
    target_practical = access_db.execute(
        """SELECT p.status, COUNT(m.id) AS member_count
           FROM academic_practicals p
           LEFT JOIN academic_practical_group_members m ON m.practical_id = p.id
           JOIN classes c ON c.id = p.class_id
           WHERE c.academic_session_id = ? GROUP BY p.id, p.status""",
        (target_session,),
    ).fetchone()
    assert target_practical["status"] == "DRAFT"
    assert target_practical["member_count"] == 0

    deleted = delete_planned_academic_session(access_db, 8, target_session)
    access_db.commit()
    assert deleted == {"classes": 2}
    assert access_db.execute(
        "SELECT COUNT(*) FROM academic_sessions WHERE id = ?", (target_session,),
    ).fetchone()[0] == 0
    assert access_db.execute(
        f"SELECT COUNT(*) FROM academic_timetable_settings WHERE class_id IN ({','.join('?' for _ in target_class_ids)})",
        target_class_ids,
    ).fetchone()[0] == 0
    assert access_db.execute(
        "SELECT COUNT(*) FROM academic_sessions WHERE id = ?", (source_session,),
    ).fetchone()[0] == 1


def test_session_delete_rejects_history_and_operational_data(access_db):
    active_session, program, _, _, _ = _structure(access_db)
    with pytest.raises(AcademicLifecycleError, match="Only planned sessions"):
        delete_planned_academic_session(access_db, 8, active_session)

    planned_session = create_academic_session(access_db, 8, {
        "code": "2027-28", "name": "2027-28", "start_date": "2027-06-01",
        "end_date": "2028-05-31", "status": "PLANNED",
    }, "institution@example.edu")
    access_db.execute(
        """INSERT INTO student_enrollments
           (vendor_id, person_id, academic_session_id, program_id, year_of_study,
            division, effective_from, created_by)
           VALUES (8, 1, ?, ?, 1, 'A', '2027-06-01', 'institution@example.edu')""",
        (planned_session, program),
    )
    access_db.commit()
    with pytest.raises(AcademicLifecycleError, match="contains students"):
        delete_planned_academic_session(access_db, 8, planned_session)
