"""Branch-wise duration configuration, bulk updates, and automatic year promotion for TapInX (Hostel)."""

from __future__ import annotations

import json
import re
from threading import Lock

from services.hostel_allocation_service import HostelAllocationError, _json, _row


_PG_READY = False
_LOCK = Lock()


def ensure_branch_tables(conn):
    """Create hostel branch & promotion tables safely for upgraded installations."""
    global _PG_READY
    pg = bool(getattr(conn, "_is_pg", False))
    if pg and _PG_READY:
        return
    with _LOCK:
        if pg and _PG_READY:
            return
        c = conn.cursor()
        pk = "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        ts = "TIMESTAMP" if pg else "DATETIME"
        c.execute(
            f"""CREATE TABLE IF NOT EXISTS hostel_branches (
                   id {pk}, vendor_id INTEGER NOT NULL, name TEXT NOT NULL, code TEXT,
                   duration_years INTEGER NOT NULL DEFAULT 4, is_active INTEGER NOT NULL DEFAULT 1,
                   created_at {ts} DEFAULT CURRENT_TIMESTAMP,
                   updated_at {ts} DEFAULT CURRENT_TIMESTAMP,
                   UNIQUE(vendor_id, name))"""
        )
        c.execute(
            f"""CREATE TABLE IF NOT EXISTS hostel_promotion_batches (
                   id {pk}, vendor_id INTEGER NOT NULL, academic_cycle TEXT NOT NULL,
                   branch_filter TEXT NOT NULL DEFAULT 'ALL',
                   promoted_count INTEGER NOT NULL DEFAULT 0,
                   completed_count INTEGER NOT NULL DEFAULT 0,
                   skipped_count INTEGER NOT NULL DEFAULT 0,
                   status TEXT NOT NULL DEFAULT 'applied',
                   promoted_by TEXT, promoted_at {ts} DEFAULT CURRENT_TIMESTAMP,
                   reverted_by TEXT, reverted_at {ts}, notes TEXT)"""
        )
        c.execute(
            f"""CREATE TABLE IF NOT EXISTS hostel_promotion_items (
                   id {pk}, batch_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL,
                   person_id INTEGER NOT NULL, branch TEXT,
                   previous_year INTEGER, new_year INTEGER,
                   previous_status TEXT, new_status TEXT,
                   previous_login_enabled INTEGER DEFAULT 1,
                   action TEXT NOT NULL, previous_custom_data TEXT)"""
        )
        conn.commit()
        if pg:
            _PG_READY = True


def _parse_year_int(value) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"(\d+)", text)
    if not match:
        return None
    num = int(match.group(1))
    return num if 1 <= num <= 12 else None


def _extract_year_from_profile(custom: dict) -> int | None:
    if not isinstance(custom, dict):
        return None
    for key in ("academic_year", "year_of_study", "class_year", "year", "Year"):
        parsed = _parse_year_int(custom.get(key))
        if parsed is not None:
            return parsed
    lowered = {str(k).strip().lower().replace(" ", "_"): v for k, v in custom.items()}
    for key in ("academic_year", "year_of_study", "class_year", "year", "study_year"):
        parsed = _parse_year_int(lowered.get(key))
        if parsed is not None:
            return parsed
    return None


def _extract_branch_from_row(department: str | None, custom: dict) -> str:
    if isinstance(custom, dict):
        for key in ("branch", "Branch", "BRANCH", "program", "department", "Department"):
            val = str(custom.get(key) or "").strip()
            if val:
                return val
    return str(department or "").strip()


def _branch_map(conn, vendor_id: int) -> dict[str, dict]:
    ensure_branch_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT id, name, code, duration_years, is_active
             FROM hostel_branches WHERE vendor_id = ? AND COALESCE(is_active, 1) = 1""",
        (vendor_id,),
    )
    mapping: dict[str, dict] = {}
    for raw in c.fetchall() or []:
        b = _row(raw, ("id", "name", "code", "duration_years", "is_active"))
        if b.get("name"):
            mapping[str(b["name"]).strip().casefold()] = b
        if b.get("code"):
            mapping[str(b["code"]).strip().casefold()] = b
    return mapping


def list_branches(conn, vendor_id: int) -> list[dict]:
    ensure_branch_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT id, name, code, duration_years, is_active, created_at, updated_at
             FROM hostel_branches WHERE vendor_id = ?
            ORDER BY name ASC""",
        (vendor_id,),
    )
    branches = [
        _row(r, ("id", "name", "code", "duration_years", "is_active", "created_at", "updated_at"))
        for r in (c.fetchall() or [])
    ]

    # Attach live resident counts per year for each branch
    c.execute("SELECT department, custom_data, student_status FROM faces WHERE vendor_id = ?", (vendor_id,))
    counts_by_branch: dict[str, dict] = {}
    for raw in c.fetchall() or []:
        dept, custom_raw, status = tuple(raw)
        s_status = str(status or "active").strip().lower()
        if s_status == "deleted":
            continue
        custom = _json(custom_raw, {})
        b_name = _extract_branch_from_row(dept, custom).casefold()
        if not b_name:
            continue
        bucket = counts_by_branch.setdefault(b_name, {"active": 0, "graduated": 0, "by_year": {}})
        if s_status == "graduated":
            bucket["graduated"] += 1
        elif s_status == "active":
            bucket["active"] += 1
            yr = _extract_year_from_profile(custom)
            if yr is not None:
                bucket["by_year"][str(yr)] = bucket["by_year"].get(str(yr), 0) + 1

    for b in branches:
        b["duration_years"] = int(b.get("duration_years") or 4)
        b["is_active"] = bool(b.get("is_active"))
        b["years"] = list(range(1, b["duration_years"] + 1))
        name_key = str(b.get("name") or "").strip().casefold()
        code_key = str(b.get("code") or "").strip().casefold()
        stats = counts_by_branch.get(name_key) or (counts_by_branch.get(code_key) if code_key else None) or {"active": 0, "graduated": 0, "by_year": {}}
        b["active_students"] = stats["active"]
        b["graduated_students"] = stats["graduated"]
        b["year_counts"] = stats["by_year"]
    return branches


def create_branch(conn, vendor_id: int, data: dict) -> dict:
    ensure_branch_tables(conn)
    name = str(data.get("name") or "").strip()
    if not name:
        raise HostelAllocationError("Branch name is required")
    code = str(data.get("code") or "").strip() or None
    try:
        duration_years = int(data.get("duration_years") or 4)
    except (TypeError, ValueError):
        raise HostelAllocationError("duration_years must be a whole number between 1 and 10")
    if not 1 <= duration_years <= 10:
        raise HostelAllocationError("duration_years must be between 1 and 10")

    c = conn.cursor()
    c.execute("SELECT id FROM hostel_branches WHERE vendor_id = ? AND LOWER(name) = LOWER(?)", (vendor_id, name))
    if c.fetchone():
        raise HostelAllocationError(f"Branch '{name}' already exists", 409, "DUPLICATE_BRANCH")

    c.execute(
        "INSERT INTO hostel_branches (vendor_id, name, code, duration_years, is_active) VALUES (?, ?, ?, ?, 1)",
        (vendor_id, name, code, duration_years),
    )
    bid = c.lastrowid
    conn.commit()
    return next((b for b in list_branches(conn, vendor_id) if int(b["id"]) == int(bid)), {"id": bid, "name": name, "code": code, "duration_years": duration_years})


def update_branch(conn, vendor_id: int, branch_id: int, data: dict) -> dict:
    ensure_branch_tables(conn)
    c = conn.cursor()
    c.execute("SELECT id, name, code, duration_years, is_active FROM hostel_branches WHERE id = ? AND vendor_id = ?", (branch_id, vendor_id))
    row = c.fetchone()
    if not row:
        raise HostelAllocationError("Branch not found", 404, "NOT_FOUND")
    cur = _row(row, ("id", "name", "code", "duration_years", "is_active"))
    name = str(data.get("name") if "name" in data else cur["name"]).strip()
    if not name:
        raise HostelAllocationError("Branch name is required")
    code = str(data.get("code") if "code" in data else (cur["code"] or "")).strip() or None
    duration_years = int(data.get("duration_years") if data.get("duration_years") is not None else cur["duration_years"])
    if not 1 <= duration_years <= 10:
        raise HostelAllocationError("duration_years must be between 1 and 10")
    is_active = 1 if data.get("is_active", cur["is_active"]) else 0

    c.execute(
        """SELECT id FROM hostel_branches
            WHERE vendor_id = ? AND LOWER(name) = LOWER(?) AND id <> ?""",
        (vendor_id, name, branch_id),
    )
    if c.fetchone():
        raise HostelAllocationError(f"Another branch named '{name}' already exists", 409, "DUPLICATE_BRANCH")

    # Resident and leave-staff records on existing installations store branch
    # labels, not a durable foreign key. Do not silently orphan those records.
    # A future ID-based migration can lift this restriction after linking them.
    old_labels = {str(value).strip().casefold() for value in (cur["name"], cur.get("code")) if value}
    new_labels = {str(value).strip().casefold() for value in (name, code) if value}
    removed_labels = old_labels - new_labels
    if removed_labels:
        c.execute("SELECT department, custom_data FROM faces WHERE vendor_id = ?", (vendor_id,))
        for dept, raw in c.fetchall() or []:
            custom = _json(raw, {})
            values = [dept] + [custom.get(key) for key in ("branch", "Branch", "department", "Department")]
            if any(str(value or "").strip().casefold() in removed_labels for value in values):
                raise HostelAllocationError(
                    "Cannot rename this branch while residents refer to its current name or code. "
                    "Move those residents to a configured replacement branch first.", 409, "BRANCH_IN_USE",
                )
        try:
            c.execute("SELECT department FROM leave_staff WHERE vendor_id = ?", (vendor_id,))
            staff_rows = c.fetchall() or []
        except Exception as exc:
            if getattr(conn, "_is_pg", False) or "no such table" not in str(exc).lower():
                raise
            staff_rows = []
        if any(str(row[0] or "").strip().casefold() in removed_labels for row in staff_rows):
            raise HostelAllocationError(
                "Cannot rename this branch while leave approvers refer to its current name or code. "
                "Move those approvers to a configured replacement branch first.", 409, "BRANCH_IN_USE",
            )

    c.execute(
        """UPDATE hostel_branches
              SET name = ?, code = ?, duration_years = ?, is_active = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND vendor_id = ?""",
        (name, code, duration_years, is_active, branch_id, vendor_id),
    )
    conn.commit()
    return next((b for b in list_branches(conn, vendor_id) if int(b["id"]) == int(branch_id)), {})


def delete_branch(conn, vendor_id: int, branch_id: int):
    ensure_branch_tables(conn)
    c = conn.cursor()
    c.execute("SELECT id, name, code FROM hostel_branches WHERE id = ? AND vendor_id = ?", (branch_id, vendor_id))
    row = c.fetchone()
    if not row:
        raise HostelAllocationError("Branch not found", 404, "NOT_FOUND")
    b = _row(row, ("id", "name", "code"))
    keys = {str(b["name"]).strip().casefold()}
    if b.get("code"):
        keys.add(str(b["code"]).strip().casefold())
    c.execute("SELECT department, custom_data, student_status FROM faces WHERE vendor_id = ?", (vendor_id,))
    for frow in c.fetchall() or []:
        dept, custom_raw, st = tuple(frow)
        if str(st or "active").lower() == "deleted":
            continue
        b_name = _extract_branch_from_row(dept, _json(custom_raw, {})).casefold()
        if b_name in keys:
            raise HostelAllocationError("Cannot delete a branch that still has registered students. Move or delete those students first.", 409, "BRANCH_IN_USE")
    try:
        c.execute("SELECT department FROM leave_staff WHERE vendor_id = ?", (vendor_id,))
        staff_rows = c.fetchall() or []
    except Exception as exc:
        if getattr(conn, "_is_pg", False) or "no such table" not in str(exc).lower():
            raise
        staff_rows = []
    if any(str(row[0] or "").strip().casefold() in keys for row in staff_rows):
        raise HostelAllocationError("Cannot delete a branch while leave approvers are assigned to it.", 409, "BRANCH_IN_USE")
    c.execute("DELETE FROM hostel_branches WHERE id = ? AND vendor_id = ?", (branch_id, vendor_id))
    conn.commit()


def bulk_update_students_branch_year(conn, vendor_id: int, person_ids: list[int], branch: str | None = None, academic_year: str | int | None = None) -> dict:
    """Bulk update branch and/or academic year on selected student records."""
    ensure_branch_tables(conn)
    ids = []
    for pid in person_ids or []:
        try:
            ids.append(int(pid))
        except (TypeError, ValueError):
            continue
    if not ids:
        raise HostelAllocationError("Select at least one student to update")

    new_branch = str(branch).strip() if branch not in (None, "") else None
    new_year_int = None
    clear_year = False
    if academic_year == "CLEAR" or academic_year == "NULL":
        clear_year = True
    elif academic_year not in (None, ""):
        new_year_int = _parse_year_int(academic_year)
        if new_year_int is None:
            raise HostelAllocationError("Academic year must be a valid number between 1 and 10")

    if not new_branch and new_year_int is None and not clear_year:
        raise HostelAllocationError("Choose a Branch or Academic Year to update")

    b_map = _branch_map(conn, vendor_id)
    if new_branch and new_year_int is not None:
        b_info = b_map.get(new_branch.casefold())
        if b_info and new_year_int > int(b_info["duration_years"]):
            raise HostelAllocationError(f"Year {new_year_int} exceeds {b_info['name']}'s configured duration ({b_info['duration_years']} years)")

    c = conn.cursor()
    updated = 0
    for pid in ids:
        c.execute("SELECT department, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (pid, vendor_id))
        row = c.fetchone()
        if not row:
            continue
        dept, custom_raw = tuple(row)
        custom = _json(custom_raw, {})
        target_dept = new_branch if new_branch is not None else dept
        if new_branch is not None:
            custom["branch"] = new_branch
        if clear_year:
            custom["academic_year"] = None
            custom["year"] = None
            custom["class_year"] = None
        elif new_year_int is not None:
            custom["academic_year"] = str(new_year_int)
            custom["year"] = str(new_year_int)
            custom["class_year"] = str(new_year_int)
        c.execute(
            "UPDATE faces SET department = ?, custom_data = ? WHERE id = ? AND vendor_id = ?",
            (target_dept, json.dumps(custom, separators=(",", ":")), pid, vendor_id),
        )
        updated += 1
    conn.commit()
    return {"updated_count": updated}


def _check_already_promoted(conn, vendor_id: int, academic_cycle: str, branch_filter: str) -> bool:
    c = conn.cursor()
    c.execute(
        """SELECT branch_filter FROM hostel_promotion_batches
            WHERE vendor_id = ? AND LOWER(academic_cycle) = LOWER(?) AND status = 'applied'""",
        (vendor_id, academic_cycle),
    )
    rows = c.fetchall() or []
    target_norm = branch_filter.strip().casefold()
    for row in rows:
        existing = str(row[0] or "ALL").strip().casefold()
        if existing == "all" or target_norm == "all" or existing == target_norm:
            return True
    return False


def _build_promotion_plan(conn, vendor_id: int, academic_cycle: str, branch: str | None = None) -> dict:
    ensure_branch_tables(conn)
    cycle = str(academic_cycle or "").strip()
    if not cycle:
        raise HostelAllocationError("Academic cycle is required (e.g. 2026-2027)")
    branch_filter = str(branch or "").strip() or "ALL"
    branch_norm = branch_filter.casefold()
    b_map = _branch_map(conn, vendor_id)
    already_promoted = _check_already_promoted(conn, vendor_id, cycle, branch_filter)

    c = conn.cursor()
    c.execute(
        """SELECT id, name, display_id, department, custom_data, student_status, login_enabled
             FROM faces WHERE vendor_id = ? ORDER BY department, name""",
        (vendor_id,),
    )
    to_promote = []
    to_complete = []
    skipped = []
    for raw in c.fetchall() or []:
        pid, name, disp_id, dept, custom_raw, status, login_en = tuple(raw)
        s_status = str(status or "active").strip().lower()
        if s_status != "active":
            continue
        custom = _json(custom_raw, {})
        student_branch = _extract_branch_from_row(dept, custom)
        if branch_norm != "all" and student_branch.casefold() != branch_norm:
            # Also match by branch code if configured
            b_rec = b_map.get(branch_norm)
            if not b_rec or student_branch.casefold() not in {str(b_rec["name"]).casefold(), str(b_rec.get("code") or "").casefold()}:
                continue
        if not student_branch:
            skipped.append({"person_id": pid, "name": name, "reason": "No branch assigned"})
            continue
        b_info = b_map.get(student_branch.casefold())
        if not b_info:
            skipped.append({"person_id": pid, "name": name, "branch": student_branch, "reason": f"Branch '{student_branch}' is not configured with duration years"})
            continue
        cur_year = _extract_year_from_profile(custom)
        if cur_year is None:
            skipped.append({"person_id": pid, "name": name, "branch": b_info["name"], "reason": "No academic year set"})
            continue
        duration = int(b_info["duration_years"])
        if cur_year >= duration:
            to_complete.append({
                "person_id": pid, "name": name, "resident_id": disp_id or pid,
                "branch": b_info["name"], "duration_years": duration,
                "previous_year": cur_year, "new_year": None,
                "previous_status": s_status, "new_status": "graduated",
                "previous_login_enabled": 1 if login_en is None else int(login_en),
                "previous_custom_data": custom_raw if isinstance(custom_raw, str) else json.dumps(custom, separators=(",", ":")),
                "custom_obj": custom,
            })
        else:
            to_promote.append({
                "person_id": pid, "name": name, "resident_id": disp_id or pid,
                "branch": b_info["name"], "duration_years": duration,
                "previous_year": cur_year, "new_year": cur_year + 1,
                "previous_status": s_status, "new_status": "active",
                "previous_login_enabled": 1 if login_en is None else int(login_en),
                "previous_custom_data": custom_raw if isinstance(custom_raw, str) else json.dumps(custom, separators=(",", ":")),
                "custom_obj": custom,
            })

    transitions: dict[str, int] = {}
    for item in to_promote:
        key = f"{item['branch']}: Year {item['previous_year']} -> Year {item['new_year']}"
        transitions[key] = transitions.get(key, 0) + 1
    for item in to_complete:
        key = f"{item['branch']}: Year {item['previous_year']} -> Completed (Alumni)"
        transitions[key] = transitions.get(key, 0) + 1

    return {
        "academic_cycle": cycle,
        "branch_filter": branch_filter,
        "already_promoted": already_promoted,
        "promoted_count": len(to_promote),
        "completed_count": len(to_complete),
        "skipped_count": len(skipped),
        "transitions": [{"label": k, "count": v} for k, v in sorted(transitions.items())],
        "to_promote": to_promote,
        "to_complete": to_complete,
        "skipped": skipped,
    }


def preview_promotion(conn, vendor_id: int, academic_cycle: str, branch: str | None = None) -> dict:
    plan = _build_promotion_plan(conn, vendor_id, academic_cycle, branch=branch)
    # Strip internal custom_obj before returning JSON
    return {
        **plan,
        "to_promote": [{k: v for k, v in item.items() if k not in {"custom_obj", "previous_custom_data"}} for item in plan["to_promote"]],
        "to_complete": [{k: v for k, v in item.items() if k not in {"custom_obj", "previous_custom_data"}} for item in plan["to_complete"]],
    }


def execute_promotion(conn, vendor_id: int, academic_cycle: str, branch: str | None = None, actor: str = "", notes: str | None = None) -> dict:
    """Atomically promote students by branch/all-branches with full rollback audit."""
    plan = _build_promotion_plan(conn, vendor_id, academic_cycle, branch=branch)
    if plan["already_promoted"]:
        raise HostelAllocationError(
            f"Promotion for '{plan['academic_cycle']}' ({plan['branch_filter']}) has already been applied. Undo that batch first if you need to re-run it.",
            409,
            "ALREADY_PROMOTED",
        )
    if plan["promoted_count"] == 0 and plan["completed_count"] == 0:
        raise HostelAllocationError("No eligible active students found to promote or complete.", 400, "NOTHING_TO_PROMOTE")

    c = conn.cursor()
    pg = bool(getattr(conn, "_is_pg", False))
    try:
        if not pg:
            c.execute("BEGIN IMMEDIATE")

        c.execute(
            """INSERT INTO hostel_promotion_batches
                  (vendor_id, academic_cycle, branch_filter, promoted_count, completed_count,
                   skipped_count, status, promoted_by, notes)
               VALUES (?, ?, ?, ?, ?, ?, 'applied', ?, ?)""",
            (
                vendor_id, plan["academic_cycle"], plan["branch_filter"],
                plan["promoted_count"], plan["completed_count"], plan["skipped_count"],
                actor, str(notes or "").strip() or None,
            ),
        )
        batch_id = c.lastrowid

        for item in plan["to_promote"]:
            updated = dict(item["custom_obj"])
            updated["academic_year"] = str(item["new_year"])
            updated["year"] = str(item["new_year"])
            updated["class_year"] = str(item["new_year"])
            c.execute(
                "UPDATE faces SET custom_data = ? WHERE id = ? AND vendor_id = ?",
                (json.dumps(updated, separators=(",", ":")), item["person_id"], vendor_id),
            )
            c.execute(
                """INSERT INTO hostel_promotion_items
                      (batch_id, vendor_id, person_id, branch, previous_year, new_year,
                       previous_status, new_status, previous_login_enabled, action, previous_custom_data)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, 'promoted', ?)""",
                (
                    batch_id, vendor_id, item["person_id"], item["branch"],
                    item["previous_year"], item["new_year"], item["previous_status"],
                    item["previous_login_enabled"], item["previous_custom_data"],
                ),
            )

        for item in plan["to_complete"]:
            # Per policy: keep login active as Alumni/Completed, set academic_year = NULL, mark graduated
            updated = dict(item["custom_obj"])
            updated["academic_year"] = None
            updated["year"] = None
            updated["class_year"] = None
            c.execute(
                """UPDATE faces
                      SET student_status = 'graduated', login_enabled = 1, custom_data = ?
                    WHERE id = ? AND vendor_id = ?""",
                (json.dumps(updated, separators=(",", ":")), item["person_id"], vendor_id),
            )
            c.execute(
                """INSERT INTO hostel_promotion_items
                      (batch_id, vendor_id, person_id, branch, previous_year, new_year,
                       previous_status, new_status, previous_login_enabled, action, previous_custom_data)
                   VALUES (?, ?, ?, ?, ?, NULL, ?, 'graduated', ?, 'completed', ?)""",
                (
                    batch_id, vendor_id, item["person_id"], item["branch"],
                    item["previous_year"], item["previous_status"],
                    item["previous_login_enabled"], item["previous_custom_data"],
                ),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "batch_id": batch_id,
        "academic_cycle": plan["academic_cycle"],
        "branch_filter": plan["branch_filter"],
        "promoted_count": plan["promoted_count"],
        "completed_count": plan["completed_count"],
        "skipped_count": plan["skipped_count"],
    }


def list_promotion_batches(conn, vendor_id: int) -> list[dict]:
    ensure_branch_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT id, academic_cycle, branch_filter, promoted_count, completed_count,
                  skipped_count, status, promoted_by, promoted_at, reverted_by, reverted_at, notes
             FROM hostel_promotion_batches
            WHERE vendor_id = ?
            ORDER BY id DESC LIMIT 50""",
        (vendor_id,),
    )
    cols = (
        "id", "academic_cycle", "branch_filter", "promoted_count", "completed_count",
        "skipped_count", "status", "promoted_by", "promoted_at", "reverted_by", "reverted_at", "notes",
    )
    return [_row(r, cols) for r in (c.fetchall() or [])]


def undo_promotion_batch(conn, vendor_id: int, batch_id: int, actor: str = "") -> dict:
    """Undo the most recent applied promotion batch cleanly."""
    ensure_branch_tables(conn)
    c = conn.cursor()
    pg = bool(getattr(conn, "_is_pg", False))
    try:
        if not pg:
            c.execute("BEGIN IMMEDIATE")

        c.execute(
            "SELECT id FROM hostel_promotion_batches WHERE vendor_id = ? AND status = 'applied' ORDER BY id DESC LIMIT 1",
            (vendor_id,),
        )
        latest = c.fetchone()
        if not latest or int(latest[0]) != int(batch_id):
            raise HostelAllocationError("Only the most recent applied promotion batch can be undone.", 409, "UNDO_NOT_LATEST")

        c.execute(
            """SELECT person_id, previous_status, previous_login_enabled, previous_custom_data
                 FROM hostel_promotion_items
                WHERE batch_id = ? AND vendor_id = ?""",
            (batch_id, vendor_id),
        )
        items = c.fetchall() or []
        restored = 0
        for raw in items:
            pid, prev_status, prev_login, prev_custom = tuple(raw)
            c.execute(
                """UPDATE faces
                      SET student_status = ?, login_enabled = ?, custom_data = ?
                    WHERE id = ? AND vendor_id = ?""",
                (prev_status or "active", 1 if prev_login is None else int(prev_login), prev_custom or "{}", pid, vendor_id),
            )
            restored += 1

        c.execute(
            """UPDATE hostel_promotion_batches
                  SET status = 'reverted', reverted_by = ?, reverted_at = CURRENT_TIMESTAMP
                WHERE id = ? AND vendor_id = ?""",
            (actor, batch_id, vendor_id),
        )
        conn.commit()
        return {"batch_id": batch_id, "restored_count": restored}
    except Exception:
        conn.rollback()
        raise
