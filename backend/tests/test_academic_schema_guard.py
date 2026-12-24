import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services import academic_access_service as access
from services import academic_lifecycle_service as lifecycle
from services import practical_group_service as practicals
from services import promotion_queue_service as promotions
from services.academic_lifecycle_service import AcademicLifecycleError


class FakeCursor:
    def __init__(self, responses):
        self.responses = responses
        self.executed = []
        self.rows = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        self.rows = self.responses(sql)

    def fetchall(self):
        return list(self.rows)


class FakePostgresConnection:
    _is_pg = True

    def __init__(self, responses):
        self.cursor_instance = FakeCursor(responses)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _lifecycle_responses(complete=True):
    required = {
        "academic_sessions": {"id", "vendor_id", "code", "status"},
        "academic_programs": {"id", "vendor_id", "code", "department_code"},
        "student_enrollments": {"id", "vendor_id", "person_id", "academic_session_id", "program_id"},
        "student_enrollment_audit": {"id", "vendor_id", "person_id", "action"},
        "faces": {"department"},
        "classes": {"academic_session_id", "program_id", "year_of_study", "semester", "status"},
        "attendance": {"enrollment_id", "academic_session_id", "program_id", "year_of_study", "semester"},
        "lectures": {"class_id", "academic_session_id", "program_id"},
    }
    indexes = {
        "idx_academic_sessions_vendor_status", "idx_academic_programs_vendor_active",
        "idx_student_enrollment_resolution", "idx_student_enrollment_roster",
        "uq_student_enrollment_active_scope", "uq_student_single_active_enrollment",
    }

    def responses(sql):
        if not complete:
            return []
        if "information_schema.columns" in sql:
            return [(table, column) for table, columns in required.items() for column in columns]
        if "pg_indexes" in sql:
            return [(name,) for name in indexes]
        return []

    return responses


def test_postgres_runtime_schema_check_never_executes_ddl(monkeypatch):
    monkeypatch.setattr(lifecycle, "_pg_academic_schema_ready", False)
    conn = FakePostgresConnection(_lifecycle_responses())

    lifecycle.ensure_academic_tables(conn)
    first_query_count = len(conn.cursor_instance.executed)
    lifecycle.ensure_academic_tables(conn)

    assert conn.commits == 1
    assert len(conn.cursor_instance.executed) == first_query_count
    assert not any(
        sql.lstrip().upper().startswith(("ALTER ", "CREATE ", "DROP "))
        for sql, _ in conn.cursor_instance.executed
    )


def test_incomplete_postgres_schema_fails_without_request_time_ddl(monkeypatch):
    monkeypatch.setattr(lifecycle, "_pg_academic_schema_ready", False)
    conn = FakePostgresConnection(_lifecycle_responses(complete=False))

    with pytest.raises(AcademicLifecycleError) as error:
        lifecycle.ensure_academic_tables(conn)

    assert error.value.status == 503
    assert error.value.code == "SCHEMA_MIGRATION_REQUIRED"
    assert conn.rollbacks == 1
    assert not any(
        sql.lstrip().upper().startswith(("ALTER ", "CREATE ", "DROP "))
        for sql, _ in conn.cursor_instance.executed
    )


def test_access_schema_check_is_cached_and_read_only(monkeypatch):
    tables = {
        "academic_admin_scopes", "faculty_academic_assignments",
        "academic_faculty_scope_assignments", "academic_branch_admin_scopes",
        "academic_timetable_entries", "academic_timetable_settings", "academic_event_types", "academic_calendar_events",
        "academic_institution_holidays", "academic_subjects", "academic_practicals",
        "academic_practical_groups", "academic_practical_group_members",
        "academic_promotion_batches", "academic_promotion_items",
    }
    indexes = {
        "idx_academic_admin_scope_lookup", "uq_academic_admin_scope",
        "idx_faculty_assignment_class", "idx_faculty_scope_assignment", "uq_faculty_scope_assignment",
        "idx_branch_admin_scope_lookup", "idx_academic_timetable_class", "idx_academic_timetable_settings_class",
        "idx_academic_event_types_program", "idx_practical_class", "idx_practical_groups",
        "idx_practical_members", "idx_academic_calendar_class_date", "uq_academic_calendar_period",
        "idx_academic_institution_holiday", "idx_academic_subject_scope",
            "idx_lectures_practical",
        "idx_promotion_batches_vendor_status", "idx_promotion_items_batch",
        "uq_open_promotion_enrollment",
    }

    def responses(sql):
        if "information_schema.tables" in sql:
            return [(name,) for name in tables]
        if "information_schema.columns" in sql:
            return [
                ("lectures", "academic_calendar_event_id"),
                ("lectures", "timetable_entry_id"),
                ("lectures", "practical_id"),
                ("academic_subjects", "semester"),
                ("academic_timetable_entries", "practical_id"),
            ]
        if "pg_indexes" in sql:
            return [(name,) for name in indexes]
        return []

    monkeypatch.setattr(access, "_pg_academic_access_ready", False)
    monkeypatch.setattr(access, "ensure_academic_tables", lambda _conn: None)
    conn = FakePostgresConnection(responses)
    access.ensure_academic_access_tables(conn)
    first_query_count = len(conn.cursor_instance.executed)
    access.ensure_academic_access_tables(conn)

    assert conn.commits == 1
    assert len(conn.cursor_instance.executed) == first_query_count
    assert not any(
        sql.lstrip().upper().startswith(("ALTER ", "CREATE ", "DROP "))
        for sql, _ in conn.cursor_instance.executed
    )


def test_access_schema_rejects_missing_timetable_practical_column(monkeypatch):
    tables = {
        "academic_admin_scopes", "faculty_academic_assignments",
        "academic_faculty_scope_assignments", "academic_branch_admin_scopes",
        "academic_timetable_entries", "academic_timetable_settings", "academic_event_types",
        "academic_calendar_events", "academic_institution_holidays", "academic_subjects",
        "academic_practicals", "academic_practical_groups", "academic_practical_group_members",
        "academic_promotion_batches", "academic_promotion_items",
    }

    def responses(sql):
        if "information_schema.tables" in sql:
            return [(name,) for name in tables]
        if "information_schema.columns" in sql:
            return [
                ("lectures", "academic_calendar_event_id"),
                ("lectures", "timetable_entry_id"),
                ("academic_subjects", "semester"),
            ]
        return []

    monkeypatch.setattr(access, "_pg_academic_access_ready", False)
    monkeypatch.setattr(access, "ensure_academic_tables", lambda _conn: None)
    conn = FakePostgresConnection(responses)

    with pytest.raises(AcademicLifecycleError) as error:
        access.ensure_academic_access_tables(conn)

    assert error.value.code == "SCHEMA_MIGRATION_REQUIRED"
    assert conn.rollbacks == 1
    assert not any(
        sql.lstrip().upper().startswith(("ALTER ", "CREATE ", "DROP "))
        for sql, _ in conn.cursor_instance.executed
    )


def test_practical_and_promotion_guards_do_not_run_postgres_ddl(monkeypatch):
    checks = []
    monkeypatch.setattr(practicals, "ensure_academic_access_tables", lambda _conn: checks.append("practical"))
    monkeypatch.setattr(promotions, "ensure_academic_access_tables", lambda _conn: checks.append("promotion"))
    conn = FakePostgresConnection(lambda _sql: [])

    practicals.ensure_practical_group_tables(conn)
    promotions.ensure_promotion_queue_tables(conn)

    assert checks == ["practical", "promotion"]
    assert conn.cursor_instance.executed == []
