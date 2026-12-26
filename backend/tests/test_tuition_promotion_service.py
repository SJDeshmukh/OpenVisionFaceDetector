import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services.academic_lifecycle_service import AcademicLifecycleError
from services.tuition_promotion_service import (
    bulk_update_students_program_year,
    ensure_tuition_promotion_tables,
    execute_tuition_promotion,
    list_programs_with_counts,
    list_tuition_promotion_batches,
    preview_tuition_promotion,
    undo_tuition_promotion_batch,
)


class _SQLiteWrapper:
    _is_pg = False

    def __init__(self):
        self._conn = sqlite3.connect(":memory:", isolation_level=None)
        self._conn.execute(
            """CREATE TABLE academic_sessions (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   vendor_id INTEGER NOT NULL,
                   code TEXT NOT NULL,
                   name TEXT,
                   start_date TEXT NOT NULL,
                   end_date TEXT NOT NULL,
                   status TEXT NOT NULL DEFAULT 'ACTIVE',
                   created_by TEXT,
                   created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                   updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                   UNIQUE(vendor_id, code)
               )"""
        )
        self._conn.execute(
            """CREATE TABLE academic_programs (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   vendor_id INTEGER NOT NULL,
                   code TEXT NOT NULL,
                   name TEXT NOT NULL,
                   department_code TEXT,
                   duration_years INTEGER NOT NULL DEFAULT 3,
                   structure TEXT NOT NULL DEFAULT 'SEMESTER',
                   semesters_per_year INTEGER NOT NULL DEFAULT 2,
                   is_active INTEGER NOT NULL DEFAULT 1,
                   created_by TEXT,
                   created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                   updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                   UNIQUE(vendor_id, code)
               )"""
        )
        self._conn.execute(
            """CREATE TABLE student_enrollments (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   vendor_id INTEGER NOT NULL,
                   person_id INTEGER NOT NULL,
                   academic_session_id INTEGER NOT NULL,
                   program_id INTEGER NOT NULL,
                   class_id INTEGER,
                   year_of_study INTEGER NOT NULL,
                   semester INTEGER,
                   division TEXT NOT NULL DEFAULT 'A',
                   roll_number TEXT,
                   effective_from TEXT NOT NULL DEFAULT '2026-06-01',
                   effective_to TEXT,
                   status TEXT NOT NULL DEFAULT 'ACTIVE',
                   source TEXT DEFAULT 'MANUAL',
                   change_reason TEXT DEFAULT 'Initial enrollment',
                   created_by TEXT,
                   created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                   updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
               )"""
        )
        self._conn.execute(
            """CREATE TABLE classes (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   vendor_id INTEGER NOT NULL,
                   label TEXT
               )"""
        )
        self._conn.execute("CREATE TABLE attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL)")
        self._conn.execute("CREATE TABLE lectures (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER NOT NULL)")
        self._conn.execute(
            """CREATE TABLE faces (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   vendor_id INTEGER NOT NULL,
                   name TEXT NOT NULL,
                   display_id TEXT,
                   department TEXT,
                   custom_data TEXT,
                   student_status TEXT DEFAULT 'active',
                   login_enabled INTEGER DEFAULT 1
               )"""
        )

    def cursor(self):
        return self._conn.cursor()

    def commit(self):
        if self._conn.in_transaction:
            self._conn.commit()

    def rollback(self):
        if self._conn.in_transaction:
            self._conn.rollback()

    def close(self):
        self._conn.close()


def _seed_program(conn, vendor_id, code, name, duration_years, structure="SEMESTER", sems=2):
    c = conn.cursor()
    c.execute(
        """INSERT INTO academic_programs (vendor_id, code, name, duration_years, structure, semesters_per_year, is_active)
           VALUES (?, ?, ?, ?, ?, ?, 1)""",
        (vendor_id, code, name, duration_years, structure, sems),
    )
    return c.lastrowid


def _seed_student(conn, vendor_id, name, department, custom_data, status="active", login_enabled=1):
    c = conn.cursor()
    c.execute(
        """INSERT INTO faces (vendor_id, name, display_id, department, custom_data, student_status, login_enabled)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (vendor_id, name, f"STU-{name}", department, json.dumps(custom_data), status, login_enabled),
    )
    return c.lastrowid


def _get_student(conn, pid):
    c = conn.cursor()
    c.execute("SELECT department, custom_data, student_status, login_enabled FROM faces WHERE id = ?", (pid,))
    dept, custom_raw, status, login_en = c.fetchone()
    return {"department": dept, "custom_data": json.loads(custom_raw or "{}"), "student_status": status, "login_enabled": login_en}


class TestTuitionPromotionService(unittest.TestCase):
    def setUp(self):
        self.conn = _SQLiteWrapper()
        ensure_tuition_promotion_tables(self.conn)
        self.vendor_id = 77
        self.sci_id = _seed_program(self.conn, self.vendor_id, "SCI", "11th-12th Science", 2, "ANNUAL", 1)
        self.eng_id = _seed_program(self.conn, self.vendor_id, "BSC", "B.Sc CS", 3, "SEMESTER", 2)

    def tearDown(self):
        self.conn.close()

    def test_programs_summary_and_bulk_update(self):
        s1 = _seed_student(self.conn, self.vendor_id, "Aarav", "SCI", {"branch": "SCI", "academic_year": "1"})
        s2 = _seed_student(self.conn, self.vendor_id, "Maya", "OLD", {"academic_year": "1"})

        with self.assertRaises(AcademicLifecycleError):
            bulk_update_students_program_year(self.conn, self.vendor_id, [s1], program_id=self.sci_id, academic_year=3)

        res = bulk_update_students_program_year(self.conn, self.vendor_id, [s2], program_id=self.eng_id, academic_year=2)
        self.assertEqual(res["updated_count"], 1)
        self.assertEqual(_get_student(self.conn, s2)["custom_data"]["year_of_study"], "2")

        summary = {p["code"]: p for p in list_programs_with_counts(self.conn, self.vendor_id)}
        self.assertEqual(summary["SCI"]["active_students"], 1)
        self.assertEqual(summary["SCI"]["year_counts"]["1"], 1)
        self.assertEqual(summary["BSC"]["active_students"], 1)
        self.assertEqual(summary["BSC"]["year_counts"]["2"], 1)

        bulk_update_students_program_year(self.conn, self.vendor_id, [s2], academic_year="CLEAR")
        self.assertIsNone(_get_student(self.conn, s2)["custom_data"]["academic_year"])

    def test_preview_execute_double_block_enrollment_sync_and_undo(self):
        c = self.conn.cursor()
        s_sci1 = _seed_student(self.conn, self.vendor_id, "S1", "SCI", {"branch": "SCI", "academic_year": "1"})
        s_sci2 = _seed_student(self.conn, self.vendor_id, "S2", "SCI", {"branch": "SCI", "academic_year": "2"})
        s_bsc1 = _seed_student(self.conn, self.vendor_id, "B1", "BSC", {"program_id": str(self.eng_id), "year_of_study": "1"})
        _seed_student(self.conn, self.vendor_id, "Unmapped", "", {})

        c.execute(
            """INSERT INTO student_enrollments (vendor_id, person_id, academic_session_id, program_id, year_of_study, semester, status)
               VALUES (?, ?, 1, ?, 1, 1, 'ACTIVE')""",
            (self.vendor_id, s_bsc1, self.eng_id),
        )
        enr_id = c.lastrowid

        preview = preview_tuition_promotion(self.conn, self.vendor_id, "2026-2027")
        self.assertFalse(preview["already_promoted"])
        self.assertEqual(preview["promoted_count"], 2)
        self.assertEqual(preview["completed_count"], 1)
        self.assertEqual(preview["skipped_count"], 1)

        applied = execute_tuition_promotion(self.conn, self.vendor_id, "2026-2027", actor="admin")
        self.assertEqual(applied["promoted_count"], 2)
        self.assertEqual(applied["completed_count"], 1)

        self.assertEqual(_get_student(self.conn, s_sci1)["custom_data"]["academic_year"], "2")
        done_sci2 = _get_student(self.conn, s_sci2)
        self.assertIsNone(done_sci2["custom_data"]["academic_year"])
        self.assertEqual(done_sci2["student_status"], "graduated")
        self.assertEqual(done_sci2["login_enabled"], 1)

        c.execute("SELECT year_of_study, semester, status FROM student_enrollments WHERE id = ?", (enr_id,))
        self.assertEqual(c.fetchone(), (2, 3, "ACTIVE"))

        # Duplicate safeguard
        with self.assertRaises(AcademicLifecycleError) as ctx:
            execute_tuition_promotion(self.conn, self.vendor_id, "2026-2027", program_id=self.sci_id, actor="admin")
        self.assertEqual(ctx.exception.code, "ALREADY_PROMOTED")

        # Undo restores both faces and student_enrollments
        undone = undo_tuition_promotion_batch(self.conn, self.vendor_id, applied["batch_id"], actor="admin")
        self.assertEqual(undone["restored_count"], 3)
        self.assertEqual(_get_student(self.conn, s_sci2)["custom_data"]["academic_year"], "2")
        self.assertEqual(_get_student(self.conn, s_sci2)["student_status"], "active")
        c.execute("SELECT year_of_study, semester, status FROM student_enrollments WHERE id = ?", (enr_id,))
        self.assertEqual(c.fetchone(), (1, 1, "ACTIVE"))
        self.assertEqual(list_tuition_promotion_batches(self.conn, self.vendor_id)[0]["status"], "reverted")

    def test_program_scoped_promotion_and_undo_order(self):
        _seed_student(self.conn, self.vendor_id, "S1", "SCI", {"branch": "SCI", "academic_year": "1"})
        _seed_student(self.conn, self.vendor_id, "B1", "BSC", {"branch": "BSC", "academic_year": "1"})

        b_sci = execute_tuition_promotion(self.conn, self.vendor_id, "2026-2027", program_id=self.sci_id, actor="admin")
        b_bsc = execute_tuition_promotion(self.conn, self.vendor_id, "2026-2027", program_id=self.eng_id, actor="admin")

        with self.assertRaises(AcademicLifecycleError) as ctx:
            undo_tuition_promotion_batch(self.conn, self.vendor_id, b_sci["batch_id"], actor="admin")
        self.assertEqual(ctx.exception.code, "UNDO_NOT_LATEST")

        undo_tuition_promotion_batch(self.conn, self.vendor_id, b_bsc["batch_id"], actor="admin")
        undo_tuition_promotion_batch(self.conn, self.vendor_id, b_sci["batch_id"], actor="admin")


if __name__ == "__main__":
    unittest.main()
