import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.academic_access_service import replace_branch_admin_scopes, replace_year_admin_scopes
from services.academic_lifecycle_service import (
    AcademicLifecycleError,
    create_academic_program,
    create_academic_session,
    enroll_student,
)
from services.promotion_queue_service import (
    apply_promotion_batch,
    cancel_promotion_batch,
    create_promotion_batch,
    ensure_promotion_queue_tables,
    list_promotion_batches,
    promotion_options,
    submit_promotion_batch,
    update_promotion_selection,
)
from services import promotion_notification_service


@pytest.fixture()
def promotion_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE system_users (
            username TEXT PRIMARY KEY, password TEXT, role TEXT, vendor_id INTEGER,
            person_id INTEGER, contact_phone TEXT, has_set_password INTEGER DEFAULT 0,
            force_password_change INTEGER DEFAULT 0
        );
        CREATE TABLE faces (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL,
            name TEXT, phone TEXT, designation TEXT, custom_data TEXT DEFAULT '{}', department TEXT,
            student_status TEXT DEFAULT 'active', login_enabled INTEGER DEFAULT 1,
            exit_date DATE, exit_reason TEXT, status_updated_at TIMESTAMP, status_updated_by TEXT
        );
        CREATE TABLE active_sessions (
            token TEXT PRIMARY KEY, username TEXT, vendor_id INTEGER, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE person_embeddings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, person_id INTEGER,
            class_year TEXT, division TEXT, branch TEXT
        );
        CREATE TABLE classes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, class_year TEXT,
            division TEXT, branch TEXT, label TEXT, mapped_subjects TEXT DEFAULT '[]',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE attendance (id INTEGER PRIMARY KEY AUTOINCREMENT);
        CREATE TABLE lectures (id INTEGER PRIMARY KEY AUTOINCREMENT);
        INSERT INTO system_users (username, role, vendor_id) VALUES
            ('admin@example.edu', 'vendor_admin', 8),
            ('year@example.edu', 'year_admin', 8),
            ('branch@example.edu', 'branch_admin', 8),
            ('faculty@example.edu', 'faculty', 8),
            ('outsider@example.edu', 'faculty', 8);
        INSERT INTO faces (vendor_id, name) VALUES
            (8, 'Student One'), (8, 'Student Two'), (8, 'Existing Next Year');
        INSERT INTO system_users (username, role, vendor_id, person_id)
            VALUES ('student.one@example.edu', 'student', 8, 1);
        INSERT INTO active_sessions (token, username, vendor_id)
            VALUES ('student-session', 'student.one@example.edu', 8);
        """
    )
    ensure_promotion_queue_tables(conn)
    source_session = create_academic_session(conn, 8, {
        "code": "2026-27", "name": "2026-27", "start_date": "2026-06-01",
        "end_date": "2027-05-31", "status": "ACTIVE",
    }, "admin@example.edu")
    program = create_academic_program(conn, 8, {
        "code": "BE-CSE", "name": "B.E. CSE", "duration_years": 4,
        "structure": "SEMESTER", "semesters_per_year": 2,
    }, "admin@example.edu")
    for person_id, roll in ((1, "1"), (2, "2")):
        enroll_student(conn, 8, person_id, {
            "academic_session_id": source_session, "program_id": program,
            "year_of_study": 1, "semester": 1, "division": "A", "roll_number": roll,
        }, "admin@example.edu")
    source_class = conn.execute(
        "SELECT class_id FROM student_enrollments WHERE person_id = 1 AND status = 'ACTIVE'"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO person_embeddings (vendor_id, person_id, class_year, division, branch) "
        "VALUES (8, 1, '1', 'A', 'BE-CSE')"
    )
    target_session = create_academic_session(conn, 8, {
        "code": "2027-28", "name": "2027-28", "start_date": "2027-06-01",
        "end_date": "2028-05-31", "status": "ACTIVE",
    }, "admin@example.edu")
    enroll_student(conn, 8, 3, {
        "academic_session_id": target_session, "program_id": program,
        "year_of_study": 2, "semester": 3, "division": "A", "roll_number": "99",
    }, "admin@example.edu")
    replace_year_admin_scopes(conn, 8, "year@example.edu", [{
        "academic_session_id": source_session, "program_id": program, "year_of_study": 1,
    }], "admin@example.edu")
    replace_branch_admin_scopes(conn, 8, "branch@example.edu", [{
        "academic_session_id": source_session, "program_id": program,
    }], "admin@example.edu")
    conn.execute(
        """INSERT INTO faculty_academic_assignments
           (vendor_id, faculty_username, class_id, subject_name, assigned_by)
           VALUES (8, 'faculty@example.edu', ?, 'Mathematics', 'admin@example.edu')""",
        (source_class,),
    )
    conn.commit()
    yield conn, source_session, target_session, program, source_class
    conn.close()


def test_queue_defaults_all_students_and_only_applies_selected(promotion_db):
    conn, source_session, target_session, _, source_class = promotion_db
    batch_id = create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    batch = list_promotion_batches(conn, 8, "year@example.edu", "year_admin")[0]
    assert len(batch["items"]) == 2
    assert all(item["selected"] == 1 for item in batch["items"])

    decisions = [
        {"id": item["id"], "selected": index == 0, "target_division": "A"}
        for index, item in enumerate(batch["items"])
    ]
    update_promotion_selection(
        conn, 8, batch_id, "year@example.edu", "year_admin", {"items": decisions},
    )
    assert submit_promotion_batch(conn, 8, batch_id, "year@example.edu", "year_admin") == "YEAR_SUBMITTED"
    assert submit_promotion_batch(conn, 8, batch_id, "branch@example.edu", "branch_admin") == "SUBMITTED"

    # Submission is only a queue operation; no enrollment changes before approval.
    assert conn.execute(
        "SELECT COUNT(*) FROM student_enrollments WHERE academic_session_id = ?", (target_session,)
    ).fetchone()[0] == 1

    results = apply_promotion_batch(conn, 8, batch_id, "admin@example.edu")
    assert len(results) == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM student_enrollments WHERE academic_session_id = ?", (target_session,)
    ).fetchone()[0] == 2
    # Deselected student remains active in the source session.
    assert conn.execute(
        "SELECT status FROM student_enrollments WHERE person_id = 2 AND academic_session_id = ?",
        (source_session,),
    ).fetchone()[0] == "ACTIVE"
    # Student already present in next year is preserved.
    assert conn.execute(
        "SELECT status FROM student_enrollments WHERE person_id = 3 AND academic_session_id = ?",
        (target_session,),
    ).fetchone()[0] == "ACTIVE"

    promoted = conn.execute(
        """SELECT e.class_id, e.year_of_study, e.semester, e.status, c.label
           FROM student_enrollments e
           JOIN classes c ON c.id = e.class_id AND c.vendor_id = e.vendor_id
           WHERE e.vendor_id = 8 AND e.person_id = 1 AND e.status = 'ACTIVE'"""
    ).fetchone()
    assert promoted["year_of_study"] == 2
    assert promoted["semester"] == 3
    assert "Year 2" in promoted["label"]

    source = conn.execute(
        "SELECT status FROM student_enrollments WHERE vendor_id = 8 AND person_id = 1 "
        "AND academic_session_id = ?",
        (source_session,),
    ).fetchone()
    assert source["status"] == "PROMOTED"

    custom = json.loads(conn.execute(
        "SELECT custom_data FROM faces WHERE vendor_id = 8 AND id = 1"
    ).fetchone()[0])
    assert custom["class_id"] == str(promoted["class_id"])
    assert custom["class_year"] == "2"
    assert custom["semester"] == 3

    embedding_scope = conn.execute(
        "SELECT class_year, division, branch FROM person_embeddings "
        "WHERE vendor_id = 8 AND person_id = 1"
    ).fetchone()
    assert dict(embedding_scope) == {
        "class_year": "2", "division": "A", "branch": "BE-CSE",
    }


def test_student_cannot_be_added_to_two_open_queues(promotion_db):
    conn, _, target_session, _, source_class = promotion_db
    create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    with pytest.raises(AcademicLifecycleError) as duplicate:
        create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
            "source_class_id": source_class, "target_session_id": target_session,
        })
    assert duplicate.value.code == "PROMOTION_ALREADY_QUEUED"


def test_promotion_options_explain_student_and_open_queue_availability(promotion_db):
    conn, _, target_session, _, source_class = promotion_db
    before = promotion_options(conn, 8, "branch@example.edu", "branch_admin")
    source = next(item for item in before["classes"] if item["id"] == source_class)
    assert source["active_student_count"] == 2
    assert source["has_open_queue"] is False
    assert source["duration_years"] == 4

    create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    after = promotion_options(conn, 8, "branch@example.edu", "branch_admin")
    source = next(item for item in after["classes"] if item["id"] == source_class)
    assert source["has_open_queue"] is True


def test_only_year_admin_can_prepare_promotion_queue(promotion_db):
    conn, _, target_session, _, source_class = promotion_db
    with pytest.raises(AcademicLifecycleError) as denied:
        create_promotion_batch(conn, 8, "outsider@example.edu", "faculty", {
            "source_class_id": source_class, "target_session_id": target_session,
        })
    assert denied.value.status == 403

    with pytest.raises(AcademicLifecycleError) as branch_denied:
        create_promotion_batch(conn, 8, "branch@example.edu", "branch_admin", {
            "source_class_id": source_class, "target_session_id": target_session,
        })
    assert branch_denied.value.code == "YEAR_ADMIN_REQUIRED"

    assert create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })


def test_year_submission_notification_is_scoped_and_idempotent(promotion_db, monkeypatch):
    conn, _, target_session, _, source_class = promotion_db
    batch_id = create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    submit_promotion_batch(conn, 8, batch_id, "year@example.edu", "year_admin")
    promotion_notification_service.ensure_promotion_notification_tables(conn)

    sent = []
    class NoCloseConnection:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        def __getattr__(self, name):
            return getattr(self.wrapped, name)

        def close(self):
            return None

    monkeypatch.setattr(promotion_notification_service, "_get_db_connection", lambda: NoCloseConnection(conn))
    monkeypatch.setattr(promotion_notification_service, "submit_whatsapp_job", lambda worker: worker())
    monkeypatch.setattr(promotion_notification_service, "get_whatsapp_settings", lambda _vendor_id: {"status": "disconnected"})
    monkeypatch.setattr(
        promotion_notification_service,
        "send_email",
        lambda subject, body, recipient, **_kwargs: sent.append((subject, body, recipient)) or "message-1",
    )

    promotion_notification_service.dispatch_promotion_notification(
        8, batch_id, "YEAR_SUBMITTED", "year@example.edu",
    )
    promotion_notification_service.dispatch_promotion_notification(
        8, batch_id, "YEAR_SUBMITTED", "year@example.edu",
    )

    assert len(sent) == 1
    assert sent[0][2] == "branch@example.edu"
    delivery = conn.execute(
        """SELECT recipient_username, channel, status
             FROM academic_promotion_notification_deliveries WHERE batch_id = ?""",
        (batch_id,),
    ).fetchone()
    assert tuple(delivery) == ("branch@example.edu", "email", "sent")


def test_branch_rejection_requires_and_records_reason(promotion_db):
    conn, _, target_session, _, source_class = promotion_db
    batch_id = create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    submit_promotion_batch(conn, 8, batch_id, "year@example.edu", "year_admin")

    with pytest.raises(AcademicLifecycleError):
        cancel_promotion_batch(conn, 8, batch_id, "branch@example.edu", "branch_admin", "")

    assert cancel_promotion_batch(
        conn, 8, batch_id, "branch@example.edu", "branch_admin",
        "Student roster requires correction",
    ) == "YEAR_SUBMITTED"
    row = conn.execute(
        "SELECT status, cancellation_reason FROM academic_promotion_batches WHERE id = ?",
        (batch_id,),
    ).fetchone()
    assert tuple(row) == ("CANCELLED", "Student roster requires correction")


def test_stale_source_enrollment_aborts_without_partial_promotion(promotion_db):
    conn, source_session, target_session, _, source_class = promotion_db
    batch_id = create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    submit_promotion_batch(conn, 8, batch_id, "year@example.edu", "year_admin")
    submit_promotion_batch(conn, 8, batch_id, "branch@example.edu", "branch_admin")
    conn.execute(
        "UPDATE student_enrollments SET status = 'LEFT' WHERE person_id = 2 AND academic_session_id = ?",
        (source_session,),
    )
    conn.commit()
    with pytest.raises(AcademicLifecycleError) as stale:
        apply_promotion_batch(conn, 8, batch_id, "admin@example.edu")
    conn.rollback()
    assert stale.value.code == "STALE_PROMOTION_QUEUE"
    assert conn.execute(
        "SELECT COUNT(*) FROM student_enrollments WHERE academic_session_id = ?", (target_session,)
    ).fetchone()[0] == 1
    assert conn.execute(
        "SELECT status FROM academic_promotion_batches WHERE id = ?", (batch_id,)
    ).fetchone()[0] == "SUBMITTED"


def test_existing_target_enrollment_is_never_overwritten(promotion_db):
    conn, _, target_session, program, source_class = promotion_db
    batch_id = create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    submit_promotion_batch(conn, 8, batch_id, "year@example.edu", "year_admin")
    submit_promotion_batch(conn, 8, batch_id, "branch@example.edu", "branch_admin")

    # Simulate a target-year enrollment created by another workflow after the
    # queue was submitted. Production prevents this with a unique index, so
    # this test temporarily removes that guard to verify the service's own
    # defensive check against legacy/corrupt data.
    conn.execute("DROP INDEX uq_student_single_active_enrollment")
    conn.execute(
        """INSERT INTO student_enrollments
           (vendor_id, person_id, academic_session_id, program_id, class_id,
            year_of_study, semester, division, roll_number, status,
            effective_from, source, change_reason, created_by)
           VALUES (8, 1, ?, ?, NULL, 2, 3, 'A', '1', 'ACTIVE',
                   '2027-06-01', 'MANUAL', 'External enrollment', 'admin@example.edu')""",
        (target_session, program),
    )
    conn.commit()

    with pytest.raises(AcademicLifecycleError) as duplicate:
        apply_promotion_batch(conn, 8, batch_id, "admin@example.edu")
    conn.rollback()

    assert duplicate.value.code == "TARGET_ENROLLMENT_EXISTS"
    target_row = conn.execute(
        """SELECT roll_number, change_reason FROM student_enrollments
           WHERE person_id = 1 AND academic_session_id = ?""",
        (target_session,),
    ).fetchone()
    assert tuple(target_row) == ("1", "External enrollment")
    assert conn.execute(
        "SELECT status FROM academic_promotion_batches WHERE id = ?", (batch_id,)
    ).fetchone()[0] == "SUBMITTED"


def test_final_year_approval_marks_profile_graduated_and_revokes_login(promotion_db):
    conn, source_session, target_session, program, source_class = promotion_db
    conn.execute("UPDATE academic_programs SET duration_years = 1 WHERE id = ?", (program,))
    conn.commit()

    batch_id = create_promotion_batch(conn, 8, "year@example.edu", "year_admin", {
        "source_class_id": source_class, "target_session_id": target_session,
    })
    batch = list_promotion_batches(conn, 8, "year@example.edu", "year_admin")[0]
    assert all(item["action"] == "GRADUATE" for item in batch["items"])

    submit_promotion_batch(conn, 8, batch_id, "year@example.edu", "year_admin")
    submit_promotion_batch(conn, 8, batch_id, "branch@example.edu", "branch_admin")
    results = apply_promotion_batch(conn, 8, batch_id, "admin@example.edu")

    assert all(result["status"] == "GRADUATED" for result in results)
    assert conn.execute(
        "SELECT status FROM student_enrollments WHERE person_id = 1 AND academic_session_id = ?",
        (source_session,),
    ).fetchone()[0] == "GRADUATED"
    profile = conn.execute(
        "SELECT student_status, login_enabled, exit_reason FROM faces WHERE id = 1"
    ).fetchone()
    assert tuple(profile) == ("graduated", 0, "Program completed")
    assert conn.execute(
        "SELECT COUNT(*) FROM active_sessions WHERE username = 'student.one@example.edu'"
    ).fetchone()[0] == 0
