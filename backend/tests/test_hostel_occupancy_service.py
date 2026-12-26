import sqlite3
import unittest
from unittest.mock import patch

from services.hostel_allocation_service import (
    HostelAllocationError,
    allocate,
    create_building,
    create_floor,
    create_rooms,
    ensure_tables,
    get_state,
    update_building,
)
from services.hostel_occupancy_service import (
    confirm_bed_fcfs,
    get_occupancy_dashboard,
    get_student_history,
    get_student_overview,
    hold_bed_for_student,
    release_expired_holds,
    release_student_hold,
    reset_hostel_occupancy,
    save_cycle,
)


ADMIN = {
    "role": "administrator",
    "building_ids": None,
    "can_edit_layout": True,
    "can_allocate": True,
    "can_manage_permissions": True,
    "can_manage_buildings": True,
    "can_manage_eligibility": True,
    "can_export": True,
    "can_override_eligibility": True,
    "can_view_resident_details": True,
}


class HostelOccupancyServiceTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("""CREATE TABLE faces (
            id INTEGER PRIMARY KEY, vendor_id INTEGER NOT NULL, name TEXT,
            display_id TEXT, phone TEXT, department TEXT, custom_data TEXT,
            student_status TEXT DEFAULT 'active', hostel_status TEXT DEFAULT 'resident',
            login_enabled INTEGER DEFAULT 1
        )""")
        self.conn.executemany(
            """INSERT INTO faces (id, vendor_id, name, display_id, phone, department, custom_data)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (1, 10, "Asha", "CSE-1", "+919000000001", "CSE", '{"gender":"female","branch":"CSE"}'),
                (2, 10, "Neha", "CSE-2", "+919000000002", "CSE", '{"gender":"female","branch":"CSE"}'),
                (3, 10, "Riya", "ME-1", "+919000000003", "MECH", '{"gender":"female","branch":"MECH"}'),
            ],
        )
        ensure_tables(self.conn)
        self.b_cse = create_building(self.conn, 10, {"name": "CSE Block"})
        update_building(self.conn, 10, self.b_cse, {"assigned_branches": ["CSE"]}, ADMIN)
        f_cse = create_floor(self.conn, 10, self.b_cse, {"name": "Floor 1"})
        create_rooms(self.conn, 10, f_cse, {"count": 1, "start_number": 101, "capacity": 2}, ADMIN)

        self.b_mech = create_building(self.conn, 10, {"name": "MECH Block"})
        update_building(self.conn, 10, self.b_mech, {"assigned_branches": ["MECH"]}, ADMIN)
        f_mech = create_floor(self.conn, 10, self.b_mech, {"name": "Floor 1"})
        create_rooms(self.conn, 10, f_mech, {"count": 1, "start_number": 201, "capacity": 1}, ADMIN)

        state = get_state(self.conn, 10, ADMIN)
        b_map = {b["name"]: b for b in state["buildings"]}
        self.cse_beds = [b["id"] for b in b_map["CSE Block"]["floors"][0]["rooms"][0]["beds"]]
        self.mech_beds = [b["id"] for b in b_map["MECH Block"]["floors"][0]["rooms"][0]["beds"]]

        self.cycle = save_cycle(
            self.conn, 10,
            {"academic_year": "2026-2027", "selection_enabled": True, "hold_duration_seconds": 300},
            "admin@test.com",
        )

    def tearDown(self):
        self.conn.close()

    def test_branch_isolation_and_privacy(self):
        cse_view = get_student_overview(self.conn, 10, 1)
        self.assertEqual([b["name"] for b in cse_view["buildings"]], ["CSE Block"])
        with self.assertRaises(HostelAllocationError) as ctx:
            hold_bed_for_student(self.conn, 10, 1, self.mech_beds[0])
        self.assertEqual(ctx.exception.code, "BRANCH_NOT_ALLOWED")

    @patch("services.hostel_occupancy_service.notify_allocation_event_async")
    def test_fcfs_hold_conflict_and_confirm(self, _mock_notify):
        hold = hold_bed_for_student(self.conn, 10, 1, self.cse_beds[0])
        self.assertEqual(hold["bed_id"], self.cse_beds[0])

        # Second student cannot hold or confirm the same bed while held
        with self.assertRaises(HostelAllocationError) as hold_err:
            hold_bed_for_student(self.conn, 10, 2, self.cse_beds[0])
        self.assertEqual(hold_err.exception.code, "BED_TEMPORARILY_RESERVED")

        # First student confirms atomically
        confirmed = confirm_bed_fcfs(self.conn, 10, 1, self.cse_beds[0], "asha@test.com")
        self.assertEqual(confirmed["allocation"]["allocation_source"], "student_fcfs")

        # Second student attempting confirm gets conflict & failed request logged
        with self.assertRaises(HostelAllocationError) as occ_err:
            confirm_bed_fcfs(self.conn, 10, 2, self.cse_beds[0], "neha@test.com")
        self.assertEqual(occ_err.exception.code, "BED_ALREADY_OCCUPIED")

        # First student cannot book a second bed in the same academic year
        with self.assertRaises(HostelAllocationError) as dup_err:
            confirm_bed_fcfs(self.conn, 10, 1, self.cse_beds[1], "asha@test.com")
        self.assertEqual(dup_err.exception.code, "ALREADY_ALLOCATED")

        # Second student's view masks Asha's personal details (only sees occupied)
        neha_view = get_student_overview(self.conn, 10, 2)
        bed0 = neha_view["buildings"][0]["floors"][0]["rooms"][0]["beds"][0]
        self.assertEqual(bed0["status"], "occupied")
        self.assertFalse(bed0["is_mine"])
        self.assertNotIn("name", bed0)

    def test_iso_utc_and_year_and_branch_alias_matching(self):
        from services.hostel_allocation_service import _eligibility_errors
        from services.hostel_occupancy_service import _iso_utc

        self.assertEqual(_iso_utc("2026-12-26 15:45:00"), "2026-12-26T15:45:00Z")
        self.assertEqual(_iso_utc("2026-12-26T15:45:00+00:00"), "2026-12-26T15:45:00Z")

        # Year 1 matches "1" and vice versa
        self.assertEqual(_eligibility_errors({"academic_year": "Year 1"}, {"academic_year": ["1", "2"]}), [])
        self.assertEqual(_eligibility_errors({"academic_year": "1"}, {"academic_year": ["Year 1"]}), [])
        self.assertTrue(_eligibility_errors({"academic_year": "Year 3"}, {"academic_year": ["1", "2"]}))

    def test_expired_hold_is_released(self):
        hold_bed_for_student(self.conn, 10, 1, self.cse_beds[0])
        self.conn.execute(
            "UPDATE hostel_beds SET reservation_expires_at = '2020-01-01T00:00:00Z' WHERE id = ?",
            (self.cse_beds[0],),
        )
        self.conn.commit()
        self.assertEqual(release_expired_holds(self.conn, 10), 1)
        hold2 = hold_bed_for_student(self.conn, 10, 2, self.cse_beds[0])
        self.assertEqual(hold2["bed_id"], self.cse_beds[0])
        self.assertEqual(release_student_hold(self.conn, 10, 2, self.cse_beds[0]), 1)

    @patch("services.hostel_occupancy_service.notify_allocation_event_async")
    @patch("services.hostel_occupancy_service.announce_cycle_async")
    def test_manual_allocation_coexists_and_reset_archives_history(self, _mock_announce, _mock_notify):
        # Student 1 selects via FCFS, Student 3 assigned manually by admin
        confirm_bed_fcfs(self.conn, 10, 1, self.cse_beds[0], "asha@test.com")
        manual = allocate(self.conn, 10, 3, self.mech_beds[0], "admin@test.com", ADMIN)
        self.assertEqual(manual["academic_year"], "2026-2027")

        dash = get_occupancy_dashboard(self.conn, 10)
        self.assertEqual(dash["totals"]["total"], 3)
        self.assertEqual(dash["totals"]["occupied"], 2)
        self.assertEqual(dash["totals"]["available"], 1)
        self.assertEqual(len(dash["student_allocations"]), 2)

        # Reset for upcoming academic year
        reset = reset_hostel_occupancy(
            self.conn, 10,
            {"academic_year": "2027-2028", "selection_enabled": True, "notify_students": True},
            "admin@test.com",
        )
        self.assertEqual(reset["archived_count"], 2)
        self.assertEqual(reset["cycle"]["academic_year"], "2027-2028")

        dash_after = get_occupancy_dashboard(self.conn, 10, academic_year="2026-2027")
        self.assertEqual(dash_after["totals"]["occupied"], 0)
        self.assertEqual(dash_after["totals"]["available"], 3)
        self.assertEqual(len(dash_after["archives"]), 2)

        student_hist = get_student_history(self.conn, 10, 1)
        self.assertEqual(len(student_hist["archives"]), 1)
        self.assertEqual(student_hist["archives"][0]["academic_year"], "2026-2027")


if __name__ == "__main__":
    unittest.main()
