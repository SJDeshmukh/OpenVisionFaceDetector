"""Branch/program-wise bulk update, dry-run year promotion, safeguard, and rollback for Tuition Bulk Attendance."""

from __future__ import annotations

import json
import re
from threading import Lock

from services.academic_lifecycle_service import (
    AcademicLifecycleError,
    ensure_academic_tables,
    list_academic_config,
)


_PG_READY = False
_LOCK = Lock()


def ensure_tuition_promotion_tables(conn):
    """Create tuition promotion batch/item tables safely on upgraded installations."""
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
            f"""CREATE TABLE IF NOT EXISTS tuition_promotion_batches (
                   id {pk}, vendor_id INTEGER NOT NULL, academic_cycle TEXT NOT NULL,
                   program_filter TEXT NOT NULL DEFAULT 'ALL',
                   promoted_count INTEGER NOT NULL DEFAULT 0,
                   completed_count INTEGER NOT NULL DEFAULT 0,
                   skipped_count INTEGER NOT NULL DEFAULT 0,
                   status TEXT NOT NULL DEFAULT 'applied',
                   promoted_by TEXT, promoted_at {ts} DEFAULT CURRENT_TIMESTAMP,
                   reverted_by TEXT, reverted_at {ts}, notes TEXT)"""
        )
        c.execute(
            f"""CREATE TABLE IF NOT EXISTS tuition_promotion_items (
                   id {pk}, batch_id INTEGER NOT NULL, vendor_id INTEGER NOT NULL,
                   person_id INTEGER NOT NULL, program_id INTEGER, program_name TEXT,
                   previous_year INTEGER, new_year INTEGER,
                   previous_status TEXT, new_status TEXT,
                   previous_login_enabled INTEGER DEFAULT 1,
                   action TEXT NOT NULL,
                   previous_custom_data TEXT,
                   enrollment_id INTEGER,
                   previous_enrollment_status TEXT,
                   previous_enrollment_year INTEGER,
                   previous_enrollment_semester INTEGER)"""
        )
        conn.commit()
        if pg:
            _PG_READY = True


def _row(raw, cols):
    if raw is None:
        return None
    if hasattr(raw, "keys"):
        return dict(raw)
    return dict(zip(cols, raw))


def _json_obj(val):
    if isinstance(val, dict):
        return dict(val)
    if not val:
        return {}
    try:
        parsed = json.loads(val)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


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


def _extract_year(custom: dict, enrollment_year=None) -> int | None:
    if enrollment_year is not None:
        parsed = _parse_year_int(enrollment_year)
        if parsed is not None:
            return parsed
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


def _extract_branch_label(department: str | None, custom: dict) -> str:
    for key in ("program_code", "branch", "Branch", "BRANCH", "program", "department", "Department"):
        val = str(custom.get(key) or "").strip()
        if val:
            return val
    return str(department or "").strip()


def _table_exists(conn, name: str) -> bool:
    c = conn.cursor()
    if getattr(conn, "_is_pg", False):
        c.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = ?",
            (name,),
        )
        return bool(c.fetchone())
    c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    return bool(c.fetchone())


def _active_enrollments_by_person(conn, vendor_id: int) -> dict[int, dict]:
    if not _table_exists(conn, "student_enrollments"):
        return {}
    c = conn.cursor()
    c.execute(
        """SELECT id, person_id, program_id, academic_session_id, year_of_study, semester, status
             FROM student_enrollments
            WHERE vendor_id = ? AND status = 'ACTIVE'
            ORDER BY id DESC""",
        (vendor_id,),
    )
    cols = ("id", "person_id", "program_id", "academic_session_id", "year_of_study", "semester", "status")
    by_person: dict[int, dict] = {}
    for raw in c.fetchall() or []:
        row = _row(raw, cols)
        pid = int(row["person_id"])
        if pid not in by_person:
            by_person[pid] = row
    return by_person


def _programs_lookup(conn, vendor_id: int) -> tuple[list[dict], dict[int, dict], dict[str, dict]]:
    ensure_academic_tables(conn)
    cfg = list_academic_config(conn, vendor_id)
    programs = [p for p in (cfg.get("programs") or []) if p.get("is_active", 1)]
    by_id: dict[int, dict] = {}
    by_key: dict[str, dict] = {}
    for p in programs:
        pid = int(p["id"])
        by_id[pid] = p
        if p.get("code"):
            by_key[str(p["code"]).strip().casefold()] = p
        if p.get("name"):
            by_key[str(p["name"]).strip().casefold()] = p
    return programs, by_id, by_key


def _match_program(department, custom: dict, enrollment: dict | None, by_id: dict[int, dict], by_key: dict[str, dict]):
    if enrollment and enrollment.get("program_id") is not None:
        prog = by_id.get(int(enrollment["program_id"]))
        if prog:
            return prog
    for key in ("program_id",):
        raw_id = custom.get(key)
        if raw_id not in (None, ""):
            try:
                prog = by_id.get(int(raw_id))
                if prog:
                    return prog
            except (TypeError, ValueError):
                pass
    for key in ("program_code", "branch", "Branch", "BRANCH", "program", "department", "Department"):
        val = str(custom.get(key) or "").strip().casefold()
        if val and val in by_key:
            return by_key[val]
    dept_key = str(department or "").strip().casefold()
    if dept_key and dept_key in by_key:
        return by_key[dept_key]
    return None


def list_programs_with_counts(conn, vendor_id: int) -> list[dict]:
    """Return configured academic programs enriched with active/alumni/per-year student counts."""
    ensure_tuition_promotion_tables(conn)
    programs, by_id, by_key = _programs_lookup(conn, vendor_id)
    enrollments = _active_enrollments_by_person(conn, vendor_id)

    counts: dict[int, dict] = {
        int(p["id"]): {"active": 0, "graduated": 0, "by_year": {}}
        for p in programs
    }
    c = conn.cursor()
    c.execute(
        """SELECT id, department, custom_data, student_status
             FROM faces
            WHERE vendor_id = ?""",
        (vendor_id,),
    )
    for raw in c.fetchall() or []:
        pid, dept, custom_raw, status = tuple(raw)
        s_status = str(status or "active").strip().lower()
        if s_status == "deleted":
            continue
        custom = _json_obj(custom_raw)
        enr = enrollments.get(int(pid))
        prog = _match_program(dept, custom, enr, by_id, by_key)
        if not prog:
            continue
        bucket = counts[int(prog["id"])]
        if s_status == "graduated":
            bucket["graduated"] += 1
        elif s_status == "active":
            bucket["active"] += 1
            yr = _extract_year(custom, enr.get("year_of_study") if enr else None)
            if yr is not None:
                bucket["by_year"][str(yr)] = bucket["by_year"].get(str(yr), 0) + 1

    output = []
    for p in programs:
        pid = int(p["id"])
        dur = max(1, int(p.get("duration_years") or 3))
        bucket = counts[pid]
        output.append({
            **p,
            "id": pid,
            "duration_years": dur,
            "years": list(range(1, dur + 1)),
            "active_students": bucket["active"],
            "graduated_students": bucket["graduated"],
            "year_counts": bucket["by_year"],
        })
    return output


def bulk_update_students_program_year(
    conn,
    vendor_id: int,
    person_ids: list[int],
    program_id: int | str | None = None,
    branch: str | None = None,
    academic_year: str | int | None = None,
) -> dict:
    """Bulk-update program/branch and/or academic year for selected tuition students."""
    ensure_tuition_promotion_tables(conn)
    ids = []
    for pid in person_ids or []:
        try:
            ids.append(int(pid))
        except (TypeError, ValueError):
            continue
    if not ids:
        raise AcademicLifecycleError("Select at least one student to update")

    _, by_id, by_key = _programs_lookup(conn, vendor_id)
    target_program = None
    if program_id not in (None, ""):
        try:
            target_program = by_id.get(int(program_id))
        except (TypeError, ValueError):
            target_program = None
        if not target_program:
            raise AcademicLifecycleError("Selected program was not found", "PROGRAM_NOT_FOUND", 404)
    elif branch not in (None, ""):
        target_program = by_key.get(str(branch).strip().casefold())

    new_branch = (
        str(target_program.get("code") or target_program.get("name")).strip()
        if target_program
        else (str(branch).strip() if branch not in (None, "") else None)
    )

    clear_year = academic_year in ("CLEAR", "NULL")
    new_year_int = None
    if not clear_year and academic_year not in (None, ""):
        new_year_int = _parse_year_int(academic_year)
        if new_year_int is None:
            raise AcademicLifecycleError("Academic year must be a valid number between 1 and 12")

    if not target_program and not new_branch and not clear_year and new_year_int is None:
        raise AcademicLifecycleError("Choose a Program/Branch or Academic Year to update")

    if target_program and new_year_int is not None:
        dur = int(target_program.get("duration_years") or 1)
        if new_year_int > dur:
            raise AcademicLifecycleError(
                f"Year {new_year_int} exceeds {target_program.get('name') or target_program.get('code')}'s duration ({dur} years)"
            )

    enrollments = _active_enrollments_by_person(conn, vendor_id)
    c = conn.cursor()
    updated = 0
    for pid in ids:
        c.execute("SELECT department, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (pid, vendor_id))
        row = c.fetchone()
        if not row:
            continue
        dept, custom_raw = tuple(row)
        custom = _json_obj(custom_raw)
        target_dept = new_branch if new_branch is not None else dept
        if new_branch is not None:
            custom["branch"] = new_branch
        if target_program is not None:
            custom["program_id"] = str(target_program["id"])
            if target_program.get("code"):
                custom["program_code"] = str(target_program["code"])
        if clear_year:
            for k in ("academic_year", "year", "class_year", "year_of_study"):
                custom[k] = None
        elif new_year_int is not None:
            for k in ("academic_year", "year", "class_year", "year_of_study"):
                custom[k] = str(new_year_int)

        c.execute(
            "UPDATE faces SET department = ?, custom_data = ? WHERE id = ? AND vendor_id = ?",
            (target_dept, json.dumps(custom, separators=(",", ":")), pid, vendor_id),
        )

        # Keep active student_enrollments row aligned when present
        enr = enrollments.get(int(pid))
        if enr and _table_exists(conn, "student_enrollments"):
            eff_prog_id = int(target_program["id"]) if target_program else int(enr["program_id"])
            eff_year = int(enr["year_of_study"]) if enr.get("year_of_study") is not None else None
            if new_year_int is not None:
                eff_year = new_year_int
            if eff_year is not None:
                c.execute(
                    """UPDATE student_enrollments
                          SET program_id = ?, year_of_study = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND vendor_id = ?""",
                    (eff_prog_id, eff_year, int(enr["id"]), vendor_id),
                )
        updated += 1
    conn.commit()
    return {"updated_count": updated}


def _check_already_promoted(conn, vendor_id: int, academic_cycle: str, program_filter: str) -> bool:
    c = conn.cursor()
    c.execute(
        """SELECT program_filter FROM tuition_promotion_batches
            WHERE vendor_id = ? AND LOWER(academic_cycle) = LOWER(?) AND status = 'applied'""",
        (vendor_id, academic_cycle),
    )
    target = program_filter.strip().casefold()
    for row in c.fetchall() or []:
        existing = str(row[0] or "ALL").strip().casefold()
        if existing == "all" or target == "all" or existing == target:
            return True
    return False


def _build_plan(conn, vendor_id: int, academic_cycle: str, program_id: int | str | None = None) -> dict:
    ensure_tuition_promotion_tables(conn)
    cycle = str(academic_cycle or "").strip()
    if not cycle:
        raise AcademicLifecycleError("Academic cycle is required (e.g. 2026-2027)")

    _, by_id, by_key = _programs_lookup(conn, vendor_id)
    selected_program = None
    program_filter = "ALL"
    if program_id not in (None, "", "ALL", "all"):
        try:
            selected_program = by_id.get(int(program_id))
        except (TypeError, ValueError):
            selected_program = by_key.get(str(program_id).strip().casefold())
        if not selected_program:
            raise AcademicLifecycleError("Selected program was not found", "PROGRAM_NOT_FOUND", 404)
        program_filter = str(selected_program.get("code") or selected_program.get("name"))

    already_promoted = _check_already_promoted(conn, vendor_id, cycle, program_filter)
    enrollments = _active_enrollments_by_person(conn, vendor_id)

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
        custom = _json_obj(custom_raw)
        enr = enrollments.get(int(pid))
        prog = _match_program(dept, custom, enr, by_id, by_key)
        if selected_program and (not prog or int(prog["id"]) != int(selected_program["id"])):
            continue
        if not prog:
            label = _extract_branch_label(dept, custom)
            reason = f"Program/Branch '{label}' is not configured in Academic Setup" if label else "No program/branch assigned"
            skipped.append({"person_id": pid, "name": name, "branch": label, "reason": reason})
            continue
        cur_year = _extract_year(custom, enr.get("year_of_study") if enr else None)
        if cur_year is None:
            skipped.append({
                "person_id": pid, "name": name,
                "branch": prog.get("code") or prog.get("name"),
                "reason": "No academic year set",
            })
            continue
        dur = max(1, int(prog.get("duration_years") or 3))
        prog_label = str(prog.get("code") or prog.get("name"))
        base = {
            "person_id": int(pid),
            "name": name,
            "student_id": disp_id or pid,
            "program_id": int(prog["id"]),
            "program_name": prog_label,
            "duration_years": dur,
            "previous_year": cur_year,
            "previous_status": s_status,
            "previous_login_enabled": 1 if login_en is None else int(login_en),
            "previous_custom_data": custom_raw if isinstance(custom_raw, str) else json.dumps(custom, separators=(",", ":")),
            "custom_obj": custom,
            "enrollment": enr,
        }
        if cur_year >= dur:
            to_complete.append({**base, "new_year": None, "new_status": "graduated"})
        else:
            next_year = cur_year + 1
            next_sem = (
                ((next_year - 1) * int(prog.get("semesters_per_year") or 2)) + 1
                if str(prog.get("structure") or "").upper() == "SEMESTER"
                else None
            )
            to_promote.append({**base, "new_year": next_year, "new_semester": next_sem, "new_status": "active"})

    transitions: dict[str, int] = {}
    for item in to_promote:
        key = f"{item['program_name']}: Year {item['previous_year']} -> Year {item['new_year']}"
        transitions[key] = transitions.get(key, 0) + 1
    for item in to_complete:
        key = f"{item['program_name']}: Year {item['previous_year']} -> Completed (Alumni)"
        transitions[key] = transitions.get(key, 0) + 1

    return {
        "academic_cycle": cycle,
        "program_filter": program_filter,
        "already_promoted": already_promoted,
        "promoted_count": len(to_promote),
        "completed_count": len(to_complete),
        "skipped_count": len(skipped),
        "transitions": [{"label": k, "count": v} for k, v in sorted(transitions.items())],
        "to_promote": to_promote,
        "to_complete": to_complete,
        "skipped": skipped,
    }


def preview_tuition_promotion(conn, vendor_id: int, academic_cycle: str, program_id: int | str | None = None) -> dict:
    plan = _build_plan(conn, vendor_id, academic_cycle, program_id=program_id)
    strip = {"custom_obj", "previous_custom_data", "enrollment"}
    return {
        **plan,
        "to_promote": [{k: v for k, v in item.items() if k not in strip} for item in plan["to_promote"]],
        "to_complete": [{k: v for k, v in item.items() if k not in strip} for item in plan["to_complete"]],
    }


def execute_tuition_promotion(
    conn,
    vendor_id: int,
    academic_cycle: str,
    program_id: int | str | None = None,
    actor: str = "",
    notes: str | None = None,
) -> dict:
    """Atomically apply tuition year promotion with duplicate-cycle guard and full undo snapshot."""
    plan = _build_plan(conn, vendor_id, academic_cycle, program_id=program_id)
    if plan["already_promoted"]:
        raise AcademicLifecycleError(
            f"Promotion for '{plan['academic_cycle']}' ({plan['program_filter']}) has already been applied. Undo that batch first to re-run.",
            "ALREADY_PROMOTED",
            409,
        )
    if plan["promoted_count"] == 0 and plan["completed_count"] == 0:
        raise AcademicLifecycleError("No eligible active students found to promote or complete.", "NOTHING_TO_PROMOTE", 400)

    c = conn.cursor()
    pg = bool(getattr(conn, "_is_pg", False))
    try:
        if not pg:
            c.execute("BEGIN IMMEDIATE")

        c.execute(
            """INSERT INTO tuition_promotion_batches
                  (vendor_id, academic_cycle, program_filter, promoted_count, completed_count,
                   skipped_count, status, promoted_by, notes)
               VALUES (?, ?, ?, ?, ?, ?, 'applied', ?, ?)""",
            (
                vendor_id, plan["academic_cycle"], plan["program_filter"],
                plan["promoted_count"], plan["completed_count"], plan["skipped_count"],
                actor, str(notes or "").strip() or None,
            ),
        )
        batch_id = c.lastrowid

        for item in plan["to_promote"]:
            updated = dict(item["custom_obj"])
            for k in ("academic_year", "year", "class_year", "year_of_study"):
                updated[k] = str(item["new_year"])
            if item.get("new_semester") is not None:
                updated["semester"] = str(item["new_semester"])
            c.execute(
                "UPDATE faces SET custom_data = ? WHERE id = ? AND vendor_id = ?",
                (json.dumps(updated, separators=(",", ":")), item["person_id"], vendor_id),
            )
            enr = item.get("enrollment")
            if enr and _table_exists(conn, "student_enrollments"):
                c.execute(
                    """UPDATE student_enrollments
                          SET year_of_study = ?, semester = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND vendor_id = ?""",
                    (item["new_year"], item.get("new_semester"), int(enr["id"]), vendor_id),
                )
            c.execute(
                """INSERT INTO tuition_promotion_items
                      (batch_id, vendor_id, person_id, program_id, program_name,
                       previous_year, new_year, previous_status, new_status,
                       previous_login_enabled, action, previous_custom_data,
                       enrollment_id, previous_enrollment_status, previous_enrollment_year,
                       previous_enrollment_semester)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, 'promoted', ?, ?, ?, ?, ?)""",
                (
                    batch_id, vendor_id, item["person_id"], item["program_id"], item["program_name"],
                    item["previous_year"], item["new_year"], item["previous_status"],
                    item["previous_login_enabled"], item["previous_custom_data"],
                    int(enr["id"]) if enr else None,
                    enr.get("status") if enr else None,
                    enr.get("year_of_study") if enr else None,
                    enr.get("semester") if enr else None,
                ),
            )

        for item in plan["to_complete"]:
            # Keep login active as Alumni/Completed so graduated students can view attendance history
            updated = dict(item["custom_obj"])
            for k in ("academic_year", "year", "class_year", "year_of_study"):
                updated[k] = None
            c.execute(
                """UPDATE faces
                      SET student_status = 'graduated', login_enabled = 1, custom_data = ?
                    WHERE id = ? AND vendor_id = ?""",
                (json.dumps(updated, separators=(",", ":")), item["person_id"], vendor_id),
            )
            enr = item.get("enrollment")
            if enr and _table_exists(conn, "student_enrollments"):
                c.execute(
                    """UPDATE student_enrollments
                          SET status = 'GRADUATED', updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND vendor_id = ?""",
                    (int(enr["id"]), vendor_id),
                )
            c.execute(
                """INSERT INTO tuition_promotion_items
                      (batch_id, vendor_id, person_id, program_id, program_name,
                       previous_year, new_year, previous_status, new_status,
                       previous_login_enabled, action, previous_custom_data,
                       enrollment_id, previous_enrollment_status, previous_enrollment_year,
                       previous_enrollment_semester)
                   VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 'graduated', ?, 'completed', ?, ?, ?, ?, ?)""",
                (
                    batch_id, vendor_id, item["person_id"], item["program_id"], item["program_name"],
                    item["previous_year"], item["previous_status"],
                    item["previous_login_enabled"], item["previous_custom_data"],
                    int(enr["id"]) if enr else None,
                    enr.get("status") if enr else None,
                    enr.get("year_of_study") if enr else None,
                    enr.get("semester") if enr else None,
                ),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "batch_id": batch_id,
        "academic_cycle": plan["academic_cycle"],
        "program_filter": plan["program_filter"],
        "promoted_count": plan["promoted_count"],
        "completed_count": plan["completed_count"],
        "skipped_count": plan["skipped_count"],
    }


def list_tuition_promotion_batches(conn, vendor_id: int) -> list[dict]:
    ensure_tuition_promotion_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT id, academic_cycle, program_filter, promoted_count, completed_count,
                  skipped_count, status, promoted_by, promoted_at, reverted_by, reverted_at, notes
             FROM tuition_promotion_batches
            WHERE vendor_id = ?
            ORDER BY id DESC LIMIT 50""",
        (vendor_id,),
    )
    cols = (
        "id", "academic_cycle", "program_filter", "promoted_count", "completed_count",
        "skipped_count", "status", "promoted_by", "promoted_at", "reverted_by", "reverted_at", "notes",
    )
    return [_row(r, cols) for r in (c.fetchall() or [])]


def undo_tuition_promotion_batch(conn, vendor_id: int, batch_id: int, actor: str = "") -> dict:
    """Undo the most recent applied tuition promotion batch cleanly."""
    ensure_tuition_promotion_tables(conn)
    c = conn.cursor()
    pg = bool(getattr(conn, "_is_pg", False))
    try:
        if not pg:
            c.execute("BEGIN IMMEDIATE")

        c.execute(
            "SELECT id FROM tuition_promotion_batches WHERE vendor_id = ? AND status = 'applied' ORDER BY id DESC LIMIT 1",
            (vendor_id,),
        )
        latest = c.fetchone()
        if not latest or int(latest[0]) != int(batch_id):
            raise AcademicLifecycleError("Only the most recent applied promotion batch can be undone.", "UNDO_NOT_LATEST", 409)

        c.execute(
            """SELECT person_id, previous_status, previous_login_enabled, previous_custom_data,
                      enrollment_id, previous_enrollment_status, previous_enrollment_year, previous_enrollment_semester
                 FROM tuition_promotion_items
                WHERE batch_id = ? AND vendor_id = ?""",
            (batch_id, vendor_id),
        )
        items = c.fetchall() or []
        has_enr = _table_exists(conn, "student_enrollments")
        restored = 0
        for raw in items:
            pid, prev_status, prev_login, prev_custom, enr_id, prev_enr_status, prev_enr_year, prev_enr_sem = tuple(raw)
            c.execute(
                """UPDATE faces
                      SET student_status = ?, login_enabled = ?, custom_data = ?
                    WHERE id = ? AND vendor_id = ?""",
                (prev_status or "active", 1 if prev_login is None else int(prev_login), prev_custom or "{}", pid, vendor_id),
            )
            if has_enr and enr_id is not None:
                c.execute(
                    """UPDATE student_enrollments
                          SET status = ?, year_of_study = ?, semester = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND vendor_id = ?""",
                    (prev_enr_status or "ACTIVE", prev_enr_year, prev_enr_sem, int(enr_id), vendor_id),
                )
            restored += 1

        c.execute(
            """UPDATE tuition_promotion_batches
                  SET status = 'reverted', reverted_by = ?, reverted_at = CURRENT_TIMESTAMP
                WHERE id = ? AND vendor_id = ?""",
            (actor, batch_id, vendor_id),
        )
        conn.commit()
        return {"batch_id": batch_id, "restored_count": restored}
    except Exception:
        conn.rollback()
        raise
