import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from services.hostel_allocation_service import HostelAllocationError
from services.hostel_branch_service import (
    _parse_year_int,
    bulk_update_students_branch_year,
    create_branch,
    delete_branch,
    ensure_branch_tables,
    execute_promotion,
    list_branches,
    list_promotion_batches,
    preview_promotion,
    undo_promotion_batch,
    update_branch,
)


class _SQLiteWrapper:
    _is_pg = False

    def __init__(self):
        self._conn = sqlite3.connect(":memory:", isolation_level=None)
        self._conn.execute("PRAGMA foreign_keys = OFF")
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


def _seed_student(conn, vendor_id, name, department, custom_data, status="active", login_enabled=1):
    c = conn.cursor()
    c.execute(
        """INSERT INTO faces (vendor_id, name, display_id, department, custom_data, student_status, login_enabled)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (vendor_id, name, f"ID-{name}", department, json.dumps(custom_data), status, login_enabled),
    )
    return c.lastrowid


def _get_student(conn, person_id):
    c = conn.cursor()
    c.execute("SELECT department, custom_data, student_status, login_enabled FROM faces WHERE id = ?", (person_id,))
    dept, custom_raw, status, login_en = c.fetchone()
    return {
        "department": dept,
        "custom_data": json.loads(custom_raw or "{}"),
        "student_status": status,
        "login_enabled": login_en,
    }


class TestHostelBranchService(unittest.TestCase):
    def setUp(self):
        self.conn = _SQLiteWrapper()
        ensure_branch_tables(self.conn)
        self.vendor_id = 42

    def tearDown(self):
        self.conn.close()

    def test_branch_rename_and_deletion_cannot_orphan_leave_staff(self):
        branch = create_branch(self.conn, self.vendor_id, {"name": "Software", "code": "SWE"})
        self.conn.cursor().execute("CREATE TABLE leave_staff (vendor_id INTEGER, department TEXT)")
        self.conn.cursor().execute("INSERT INTO leave_staff VALUES (?, ?)", (self.vendor_id, "SWE"))
        with self.assertRaises(HostelAllocationError) as rename:
            update_branch(self.conn, self.vendor_id, branch["id"], {"code": "SOFT"})
        self.assertEqual(rename.exception.code, "BRANCH_IN_USE")
        with self.assertRaises(HostelAllocationError) as deletion:
            delete_branch(self.conn, self.vendor_id, branch["id"])
        self.assertEqual(deletion.exception.code, "BRANCH_IN_USE")

    def test_branch_crud_and_delete_guard(self):
        cse = create_branch(self.conn, self.vendor_id, {"name": "Computer Engineering", "code": "CSE", "duration_years": 4})
        mca = create_branch(self.conn, self.vendor_id, {"name": "MCA", "duration_years": 2})
        self.assertEqual(cse["duration_years"], 4)
        self.assertEqual(mca["duration_years"], 2)

        with self.assertRaises(HostelAllocationError) as ctx:
            create_branch(self.conn, self.vendor_id, {"name": "computer engineering", "duration_years": 4})
        self.assertEqual(ctx.exception.status, 409)

        with self.assertRaises(HostelAllocationError):
            create_branch(self.conn, self.vendor_id, {"name": "Invalid", "duration_years": 15})

        updated = update_branch(self.conn, self.vendor_id, mca["id"], {"duration_years": 3})
        self.assertEqual(updated["duration_years"], 3)

        _seed_student(self.conn, self.vendor_id, "Aarav", "Computer Engineering", {"branch": "Computer Engineering", "academic_year": "1"})
        _seed_student(self.conn, self.vendor_id, "Diya", "CSE", {"branch": "CSE", "academic_year": "2"})

        branches = {b["name"]: b for b in list_branches(self.conn, self.vendor_id)}
        # Name match counts Aarav
        self.assertEqual(branches["Computer Engineering"]["active_students"], 1)
        self.assertEqual(branches["Computer Engineering"]["year_counts"]["1"], 1)

        with self.assertRaises(HostelAllocationError) as ctx:
            delete_branch(self.conn, self.vendor_id, cse["id"])
        self.assertEqual(ctx.exception.code, "BRANCH_IN_USE")

        delete_branch(self.conn, self.vendor_id, mca["id"])
        remaining = [b["name"] for b in list_branches(self.conn, self.vendor_id)]
        self.assertEqual(remaining, ["Computer Engineering"])

    def test_bulk_update_branch_year_and_clear(self):
        create_branch(self.conn, self.vendor_id, {"name": "BCA", "duration_years": 3})
        s1 = _seed_student(self.conn, self.vendor_id, "Riya", "OLD", {"academic_year": "1"})
        s2 = _seed_student(self.conn, self.vendor_id, "Kabir", "OLD", {"academic_year": "1"})

        with self.assertRaises(HostelAllocationError):
            bulk_update_students_branch_year(self.conn, self.vendor_id, [s1], branch="BCA", academic_year=4)

        res = bulk_update_students_branch_year(self.conn, self.vendor_id, [s1, s2], branch="BCA", academic_year=2)
        self.assertEqual(res["updated_count"], 2)
        st = _get_student(self.conn, s1)
        self.assertEqual(st["department"], "BCA")
        self.assertEqual(st["custom_data"]["branch"], "BCA")
        self.assertEqual(st["custom_data"]["academic_year"], "2")

        bulk_update_students_branch_year(self.conn, self.vendor_id, [s1], academic_year="CLEAR")
        cleared = _get_student(self.conn, s1)
        self.assertIsNone(cleared["custom_data"]["academic_year"])
        self.assertIsNone(cleared["custom_data"]["year"])
        self.assertIsNone(cleared["custom_data"]["class_year"])

    def test_preview_execute_double_block_and_undo(self):
        create_branch(self.conn, self.vendor_id, {"name": "CSE", "duration_years": 4})
        create_branch(self.conn, self.vendor_id, {"name": "MCA", "duration_years": 2})

        s_y1 = _seed_student(self.conn, self.vendor_id, "Y1", "CSE", {"branch": "CSE", "academic_year": "1"})
        s_y2 = _seed_student(self.conn, self.vendor_id, "Y2", "CSE", {"branch": "CSE", "academic_year": "2"})
        s_y4 = _seed_student(self.conn, self.vendor_id, "Y4", "CSE", {"branch": "CSE", "academic_year": "4"})
        s_mca = _seed_student(self.conn, self.vendor_id, "M2", "MCA", {"branch": "MCA", "academic_year": "2"})
        _seed_student(self.conn, self.vendor_id, "NoBranch", "", {})
        s_left = _seed_student(self.conn, self.vendor_id, "Left", "CSE", {"branch": "CSE", "academic_year": "1"}, status="left_hostel", login_enabled=0)

        preview = preview_promotion(self.conn, self.vendor_id, "2026-2027", branch="ALL")
        self.assertFalse(preview["already_promoted"])
        self.assertEqual(preview["promoted_count"], 2)
        self.assertEqual(preview["completed_count"], 2)
        self.assertEqual(preview["skipped_count"], 1)

        applied = execute_promotion(self.conn, self.vendor_id, "2026-2027", branch="ALL", actor="rector")
        self.assertEqual(applied["promoted_count"], 2)
        self.assertEqual(applied["completed_count"], 2)

        self.assertEqual(_get_student(self.conn, s_y1)["custom_data"]["academic_year"], "2")
        self.assertEqual(_get_student(self.conn, s_y2)["custom_data"]["academic_year"], "3")

        done_y4 = _get_student(self.conn, s_y4)
        self.assertIsNone(done_y4["custom_data"]["academic_year"])
        self.assertEqual(done_y4["student_status"], "graduated")
        self.assertEqual(done_y4["login_enabled"], 1)

        done_mca = _get_student(self.conn, s_mca)
        self.assertIsNone(done_mca["custom_data"]["academic_year"])
        self.assertEqual(done_mca["student_status"], "graduated")
        self.assertEqual(done_mca["login_enabled"], 1)

        # Inactive student remains untouched
        self.assertEqual(_get_student(self.conn, s_left)["student_status"], "left_hostel")
        self.assertEqual(_get_student(self.conn, s_left)["custom_data"]["academic_year"], "1")

        # Double-promotion safeguard blocks both ALL and single branch for same cycle
        preview_again = preview_promotion(self.conn, self.vendor_id, "2026-2027", branch="CSE")
        self.assertTrue(preview_again["already_promoted"])
        with self.assertRaises(HostelAllocationError) as ctx:
            execute_promotion(self.conn, self.vendor_id, "2026-2027", branch="ALL", actor="rector")
        self.assertEqual(ctx.exception.code, "ALREADY_PROMOTED")

        # Undo restores previous records cleanly
        undone = undo_promotion_batch(self.conn, self.vendor_id, applied["batch_id"], actor="rector")
        self.assertEqual(undone["restored_count"], 4)
        self.assertEqual(_get_student(self.conn, s_y1)["custom_data"]["academic_year"], "1")
        self.assertEqual(_get_student(self.conn, s_y4)["custom_data"]["academic_year"], "4")
        self.assertEqual(_get_student(self.conn, s_y4)["student_status"], "active")

        batches = list_promotion_batches(self.conn, self.vendor_id)
        self.assertEqual(batches[0]["status"], "reverted")

        # Re-running the same cycle is allowed after undo
        re_preview = preview_promotion(self.conn, self.vendor_id, "2026-2027", branch="ALL")
        self.assertFalse(re_preview["already_promoted"])

    def test_branch_scoped_promotion_and_non_latest_undo(self):
        create_branch(self.conn, self.vendor_id, {"name": "CSE", "duration_years": 4})
        create_branch(self.conn, self.vendor_id, {"name": "MCA", "duration_years": 2})
        _seed_student(self.conn, self.vendor_id, "C1", "CSE", {"branch": "CSE", "academic_year": "1"})
        _seed_student(self.conn, self.vendor_id, "M1", "MCA", {"branch": "MCA", "academic_year": "1"})

        b_cse = execute_promotion(self.conn, self.vendor_id, "2026-2027", branch="CSE", actor="rector")
        b_mca = execute_promotion(self.conn, self.vendor_id, "2026-2027", branch="MCA", actor="rector")

        with self.assertRaises(HostelAllocationError) as ctx:
            undo_promotion_batch(self.conn, self.vendor_id, b_cse["batch_id"], actor="rector")
        self.assertEqual(ctx.exception.code, "UNDO_NOT_LATEST")

        undo_promotion_batch(self.conn, self.vendor_id, b_mca["batch_id"], actor="rector")
        undo_promotion_batch(self.conn, self.vendor_id, b_cse["batch_id"], actor="rector")

    def test_parse_year_helpers(self):
        self.assertEqual(_parse_year_int("Year 2"), 2)
        self.assertEqual(_parse_year_int("3"), 3)
        self.assertIsNone(_parse_year_int("0"))
        self.assertIsNone(_parse_year_int("99"))
        self.assertIsNone(_parse_year_int(""))

    def test_auth_preserves_graduated_alumni_login_when_enabled(self):
        auth_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "routes", "auth.py"))
        with open(auth_path, "r", encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn('if l_s_status in ("left_college", "suspended") or l_enabled == 0:', content)

    def test_hydrate_registration_config_injects_hostel_branch_and_year(self):
        from services.config_utils import hydrate_registration_config

        c = self.conn.cursor()
        c.execute("CREATE TABLE vendors (id INTEGER PRIMARY KEY, vertical TEXT, departments TEXT)")
        c.execute("CREATE TABLE companies (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor_id INTEGER, shifts TEXT)")
        c.execute("INSERT INTO vendors (id, vertical, departments) VALUES (?, 'hostel', '[]')", (self.vendor_id,))
        c.execute("INSERT INTO vendors (id, vertical, departments) VALUES (?, 'office', '[]')", (999,))
        create_branch(self.conn, self.vendor_id, {"name": "CSE", "duration_years": 4})
        create_branch(self.conn, self.vendor_id, {"name": "MBA", "duration_years": 2})

        hydrated = hydrate_registration_config(self.vendor_id, [], conn=self.conn)
        by_field = {f["field"]: f for f in hydrated}
        self.assertIn("branch", by_field)
        self.assertEqual(by_field["branch"]["type"], "select")
        self.assertEqual(by_field["branch"]["options"], ["CSE", "MBA"])
        self.assertIn("academic_year", by_field)
        self.assertEqual(by_field["academic_year"]["type"], "select")
        self.assertEqual(by_field["academic_year"]["options"], ["Year 1", "Year 2", "Year 3", "Year 4"])

        # Non-hostel vendors are unaffected
        office_hydrated = hydrate_registration_config(999, [], conn=self.conn)
        office_fields = {f["field"] for f in office_hydrated}
        self.assertNotIn("branch", office_fields)
        self.assertNotIn("academic_year", office_fields)


if __name__ == "__main__":
    unittest.main()
