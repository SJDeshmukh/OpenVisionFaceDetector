"""Smart Hostel Occupancy & FCFS Room Allocation service.

Extends the existing building/floor/room/bed layout with:
- Branch-wise hostel assignment and student isolation
- Academic year allocation cycles (open/close windows + selection toggle)
- Atomic First-Come, First-Served (FCFS) queue and temporary bed holds
- Historical archive and annual Reset Hostel Occupancy workflow
- Administrative dashboard, reports, and automated WhatsApp notifications

Manual admin allocation in ``hostel_allocation_service`` remains untouched and
coexists cleanly with student self-selection.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import sqlite3
from threading import Lock

from services.hostel_allocation_service import (
    HostelAllocationError,
    _effective_bed_status,
    _eligibility_errors,
    _json,
    _merge_rules,
    _person_profile,
    _row,
    ensure_tables,
)
from services.student_lifecycle_service import is_active_hostel_resident


logger = logging.getLogger(__name__)

_BOOKING_LOCKS: dict[int, Lock] = {}
_BOOKING_LOCKS_GUARD = Lock()
DEFAULT_HOLD_SECONDS = 300


def _booking_lock(vendor_id: int) -> Lock:
    key = int(vendor_id)
    with _BOOKING_LOCKS_GUARD:
        lock = _BOOKING_LOCKS.get(key)
        if lock is None:
            lock = Lock()
            _BOOKING_LOCKS[key] = lock
        return lock


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _iso_utc(value) -> str | None:
    parsed = _parse_dt(value)
    if parsed is None:
        return None
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def _norm_branch(value) -> str:
    return str(value or "").strip().casefold()


def _parse_branch_list(value) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except (TypeError, ValueError):
            pass
        return [part.strip() for part in text.split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _effective_branches(parent_list, own_list) -> list[str]:
    return list(own_list) if own_list else list(parent_list or [])


def branch_allowed(effective_branches, student_branch: str) -> bool:
    """Empty branch restriction means open to all branches."""
    if not effective_branches:
        return True
    norm_student = _norm_branch(student_branch)
    if not norm_student:
        return False
    allowed = {_norm_branch(item) for item in effective_branches if str(item).strip()}
    return norm_student in allowed


def _is_cycle_window_open(cycle: dict | None, now: datetime | None = None) -> tuple[bool, str]:
    if not cycle:
        return False, "No active hostel occupancy cycle is configured."
    if str(cycle.get("status") or "").lower() == "archived":
        return False, "This academic year cycle has been archived."
    if not cycle.get("selection_enabled"):
        return False, "Student room selection is currently disabled by the administrator."
    ref = now or _now_utc()
    opens_at = _parse_dt(cycle.get("opens_at"))
    closes_at = _parse_dt(cycle.get("closes_at"))
    if opens_at and ref < opens_at:
        return False, f"Room selection opens at {cycle.get('opens_at')}."
    if closes_at and ref > closes_at:
        return False, f"Room selection closed at {cycle.get('closes_at')}."
    return True, "open"


def release_expired_holds(conn, vendor_id: int) -> int:
    """Clear expired temporary reservations so beds immediately reopen."""
    c = conn.cursor()
    c.execute(
        """SELECT id, reservation_expires_at, reserved_for_person_id
             FROM hostel_beds
            WHERE vendor_id = ? AND reservation_expires_at IS NOT NULL""",
        (vendor_id,),
    )
    now = _now_utc()
    expired_ids = []
    expired_pairs = []
    for raw in c.fetchall() or []:
        bed_id = raw["id"] if hasattr(raw, "keys") else raw[0]
        expires = raw["reservation_expires_at"] if hasattr(raw, "keys") else raw[1]
        pid = raw["reserved_for_person_id"] if hasattr(raw, "keys") else raw[2]
        parsed = _parse_dt(expires)
        if parsed is None or parsed <= now:
            expired_ids.append(int(bed_id))
            if pid is not None:
                expired_pairs.append((int(bed_id), int(pid)))
    if not expired_ids:
        return 0
    for bed_id in expired_ids:
        c.execute(
            """UPDATE hostel_beds
                  SET reservation_expires_at = NULL,
                      reserved_for_person_id = NULL,
                      reservation_note = NULL,
                      updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND vendor_id = ?""",
            (bed_id, vendor_id),
        )
    for bed_id, pid in expired_pairs:
        c.execute(
            """UPDATE hostel_allocation_requests
                  SET status = 'expired',
                      failure_reason = 'Temporary reservation expired',
                      processed_at = CURRENT_TIMESTAMP
                WHERE vendor_id = ? AND bed_id = ? AND person_id = ? AND status = 'queued'""",
            (vendor_id, bed_id, pid),
        )
    conn.commit()
    return len(expired_ids)


def get_branch_options(conn, vendor_id: int) -> list[str]:
    """Collect institutional branches from programs, vendor settings, and residents."""
    c = conn.cursor()
    branches: dict[str, str] = {}

    def _add(val):
        text = str(val or "").strip()
        if text and text.casefold() not in branches:
            branches[text.casefold()] = text

    for query in (
        "SELECT name, code FROM hostel_branches WHERE vendor_id = ? AND COALESCE(is_active, 1) = 1",
        "SELECT name, code, department_code FROM academic_programs WHERE vendor_id = ? AND COALESCE(is_active, 1) = 1",
        "SELECT DISTINCT department FROM faces WHERE vendor_id = ? AND department IS NOT NULL AND TRIM(department) <> ''",
    ):
        try:
            c.execute(query, (vendor_id,))
            for row in c.fetchall() or []:
                for val in (row.values() if hasattr(row, "values") else row):
                    _add(val)
        except Exception:
            if getattr(conn, "_is_pg", False):
                conn.rollback()

    try:
        c.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
        vrow = c.fetchone()
        raw_depts = (vrow["departments"] if hasattr(vrow, "keys") else vrow[0]) if vrow else None
        for item in _json(raw_depts, []):
            _add(item)
    except Exception:
        if getattr(conn, "_is_pg", False):
            conn.rollback()

    for query in (
        "SELECT assigned_branches FROM hostel_buildings WHERE vendor_id = ?",
        "SELECT assigned_branches FROM hostel_floors WHERE vendor_id = ?",
        "SELECT assigned_branches FROM hostel_rooms WHERE vendor_id = ?",
    ):
        try:
            c.execute(query, (vendor_id,))
            for row in c.fetchall() or []:
                raw = row["assigned_branches"] if hasattr(row, "keys") else row[0]
                for item in _parse_branch_list(raw):
                    _add(item)
        except Exception:
            if getattr(conn, "_is_pg", False):
                conn.rollback()

    return sorted(branches.values(), key=lambda x: x.lower())


def resolve_student_branch(conn, vendor_id: int, person_id: int, profile: dict | None = None) -> str:
    """Resolve the student's authoritative institutional branch."""
    c = conn.cursor()
    # 1. Active academic enrollment -> program code/name
    try:
        c.execute(
            """SELECT p.code, p.name, p.department_code
                 FROM student_enrollments e
                 JOIN academic_programs p ON p.id = e.program_id
                WHERE e.vendor_id = ? AND e.person_id = ? AND UPPER(COALESCE(e.status, 'ACTIVE')) = 'ACTIVE'
                ORDER BY e.id DESC LIMIT 1""",
            (vendor_id, person_id),
        )
        enr = c.fetchone()
        if enr:
            code = enr["code"] if hasattr(enr, "keys") else enr[0]
            name = enr["name"] if hasattr(enr, "keys") else enr[1]
            dept = enr["department_code"] if hasattr(enr, "keys") else enr[2]
            for cand in (code, name, dept):
                if cand and str(cand).strip():
                    return str(cand).strip()
    except Exception:
        if getattr(conn, "_is_pg", False):
            conn.rollback()

    if profile is None:
        c.execute("SELECT department, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
        frow = c.fetchone()
        if not frow:
            return ""
        dept_val = frow["department"] if hasattr(frow, "keys") else frow[0]
        custom = _json(frow["custom_data"] if hasattr(frow, "keys") else frow[1], {})
    else:
        dept_val = profile.get("department")
        custom = profile.get("custom") or {}

    lowered = {str(k).strip().lower().replace(" ", "_"): v for k, v in (custom or {}).items()}
    for key in ("branch", "program", "course", "department", "stream", "dept"):
        val = lowered.get(key)
        if val and str(val).strip():
            return str(val).strip()
    return str(dept_val or "").strip()


def _resolve_branch_aliases(conn, vendor_id: int, person_id: int, profile: dict | None = None) -> set[str]:
    """Return normalized branch strings that identify this student (code, name, dept)."""
    aliases: set[str] = set()
    primary = resolve_student_branch(conn, vendor_id, person_id, profile)
    if primary:
        aliases.add(_norm_branch(primary))
    c = conn.cursor()
    try:
        c.execute(
            """SELECT p.code, p.name, p.department_code
                 FROM student_enrollments e
                 JOIN academic_programs p ON p.id = e.program_id
                WHERE e.vendor_id = ? AND e.person_id = ? AND UPPER(COALESCE(e.status, 'ACTIVE')) = 'ACTIVE'
                ORDER BY e.id DESC LIMIT 1""",
            (vendor_id, person_id),
        )
        enr = c.fetchone()
        if enr:
            for item in (enr.values() if hasattr(enr, "values") else enr):
                if item and str(item).strip():
                    aliases.add(_norm_branch(item))
    except Exception:
        if getattr(conn, "_is_pg", False):
            conn.rollback()
    if profile:
        if profile.get("department"):
            aliases.add(_norm_branch(profile["department"]))
        custom = profile.get("custom") or {}
        for key in ("branch", "program", "course", "department", "dept"):
            val = custom.get(key)
            if val and str(val).strip():
                aliases.add(_norm_branch(val))
    # Expand aliases via configured hostel_branches so branch code <-> name always match (e.g. CSE <-> Computer Science).
    if aliases:
        is_pg = bool(getattr(conn, "_is_pg", False))
        try:
            if is_pg:
                c.execute("SAVEPOINT sp_branch_aliases")
            c.execute(
                "SELECT name, code FROM hostel_branches WHERE vendor_id = ? AND COALESCE(is_active, 1) = 1",
                (vendor_id,),
            )
            rows = c.fetchall() or []
            if is_pg:
                c.execute("RELEASE SAVEPOINT sp_branch_aliases")
            for raw in rows:
                b_name = str((raw["name"] if hasattr(raw, "keys") else raw[0]) or "").strip()
                b_code = str((raw["code"] if hasattr(raw, "keys") else raw[1]) or "").strip()
                pair = {p for p in (_norm_branch(b_name), _norm_branch(b_code)) if p}
                if pair & aliases:
                    aliases.update(pair)
        except Exception:
            if is_pg:
                try:
                    c.execute("ROLLBACK TO SAVEPOINT sp_branch_aliases")
                except Exception:
                    pass
    return aliases


def _branch_matches_aliases(effective_branches, aliases: set[str]) -> bool:
    if not effective_branches:
        return True
    if not aliases:
        return False
    allowed = {_norm_branch(item) for item in effective_branches if str(item).strip()}
    return bool(allowed & aliases)


def _format_cycle(raw) -> dict | None:
    if raw is None:
        return None
    cols = (
        "id", "vendor_id", "academic_year", "is_active", "selection_enabled",
        "opens_at", "closes_at", "hold_duration_seconds", "announcement_sent_at",
        "status", "created_by", "created_at", "updated_at",
    )
    item = _row(raw, cols)
    item["is_active"] = bool(item.get("is_active"))
    item["selection_enabled"] = bool(item.get("selection_enabled"))
    item["hold_duration_seconds"] = int(item.get("hold_duration_seconds") or DEFAULT_HOLD_SECONDS)
    is_open, reason = _is_cycle_window_open(item)
    item["window_open"] = is_open
    item["window_status_message"] = reason
    return item


def get_active_cycle(conn, vendor_id: int) -> dict | None:
    ensure_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT id, vendor_id, academic_year, is_active, selection_enabled,
                  opens_at, closes_at, hold_duration_seconds, announcement_sent_at,
                  status, created_by, created_at, updated_at
             FROM hostel_occupancy_cycles
            WHERE vendor_id = ? AND is_active = 1
            ORDER BY id DESC LIMIT 1""",
        (vendor_id,),
    )
    return _format_cycle(c.fetchone())


def list_cycles(conn, vendor_id: int) -> list[dict]:
    ensure_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT id, vendor_id, academic_year, is_active, selection_enabled,
                  opens_at, closes_at, hold_duration_seconds, announcement_sent_at,
                  status, created_by, created_at, updated_at
             FROM hostel_occupancy_cycles
            WHERE vendor_id = ?
            ORDER BY is_active DESC, id DESC""",
        (vendor_id,),
    )
    return [_format_cycle(r) for r in (c.fetchall() or [])]


def save_cycle(conn, vendor_id: int, data: dict, actor: str, cycle_id: int | None = None) -> dict:
    """Create or update an academic year occupancy cycle."""
    ensure_tables(conn)
    c = conn.cursor()
    academic_year = str(data.get("academic_year") or "").strip()
    if not cycle_id and not academic_year:
        raise HostelAllocationError("Academic year is required (e.g. 2026-2027)")

    hold_seconds = max(60, min(int(data.get("hold_duration_seconds") or DEFAULT_HOLD_SECONDS), 3600))
    selection_enabled = 1 if data.get("selection_enabled") else 0
    is_active = 1 if data.get("is_active", True) else 0
    opens_at = str(data.get("opens_at") or "").strip() or None
    closes_at = str(data.get("closes_at") or "").strip() or None

    if opens_at and closes_at:
        parsed_open = _parse_dt(opens_at)
        parsed_close = _parse_dt(closes_at)
        if parsed_open and parsed_close and parsed_close <= parsed_open:
            raise HostelAllocationError("Closing date/time must be after opening date/time")

    status = str(data.get("status") or ("open" if selection_enabled else "draft")).strip().lower()
    if status not in {"draft", "open", "closed", "archived"}:
        status = "open" if selection_enabled else "draft"

    if cycle_id:
        c.execute("SELECT id, academic_year, selection_enabled, is_active FROM hostel_occupancy_cycles WHERE id = ? AND vendor_id = ?", (cycle_id, vendor_id))
        existing = c.fetchone()
        if not existing:
            raise HostelAllocationError("Occupancy cycle not found", 404, "NOT_FOUND")
        prev_enabled = bool(existing["selection_enabled"] if hasattr(existing, "keys") else existing[2])
        if is_active:
            c.execute("UPDATE hostel_occupancy_cycles SET is_active = 0 WHERE vendor_id = ? AND id <> ?", (vendor_id, cycle_id))
        update_year = academic_year or (existing["academic_year"] if hasattr(existing, "keys") else existing[1])
        c.execute(
            """UPDATE hostel_occupancy_cycles
                  SET academic_year = ?, is_active = ?, selection_enabled = ?,
                      opens_at = ?, closes_at = ?, hold_duration_seconds = ?,
                      status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND vendor_id = ?""",
            (update_year, is_active, selection_enabled, opens_at, closes_at, hold_seconds, status, cycle_id, vendor_id),
        )
        conn.commit()
        newly_opened = (not prev_enabled) and bool(selection_enabled)
        target_id = cycle_id
    else:
        c.execute("SELECT id FROM hostel_occupancy_cycles WHERE vendor_id = ? AND LOWER(academic_year) = LOWER(?)", (vendor_id, academic_year))
        if c.fetchone():
            raise HostelAllocationError(f"Cycle {academic_year} already exists", 409, "DUPLICATE_CYCLE")
        if is_active:
            c.execute("UPDATE hostel_occupancy_cycles SET is_active = 0 WHERE vendor_id = ?", (vendor_id,))
        c.execute(
            """INSERT INTO hostel_occupancy_cycles
                  (vendor_id, academic_year, is_active, selection_enabled, opens_at, closes_at,
                   hold_duration_seconds, status, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, academic_year, is_active, selection_enabled, opens_at, closes_at, hold_seconds, status, actor),
        )
        target_id = c.lastrowid
        conn.commit()
        newly_opened = bool(selection_enabled)

    cycle = next((item for item in list_cycles(conn, vendor_id) if int(item["id"]) == int(target_id)), None)
    if newly_opened and data.get("notify_students"):
        announce_cycle_async(vendor_id, cycle, event_type="window_opened")
    return cycle


def reset_hostel_occupancy(conn, vendor_id: int, data: dict, actor: str) -> dict:
    """Archive all active allocations and start a fresh academic year cycle."""
    ensure_tables(conn)
    new_year = str(data.get("academic_year") or "").strip()
    if not new_year:
        raise HostelAllocationError("Upcoming academic year is required (e.g. 2027-2028)")
    opens_at = str(data.get("opens_at") or "").strip() or None
    closes_at = str(data.get("closes_at") or "").strip() or None
    hold_seconds = max(60, min(int(data.get("hold_duration_seconds") or DEFAULT_HOLD_SECONDS), 3600))
    selection_enabled = 1 if data.get("selection_enabled", True) else 0
    archive_reason = str(data.get("reason") or "Annual academic year reset").strip()

    with _booking_lock(vendor_id):
        c = conn.cursor()
        pg = bool(getattr(conn, "_is_pg", False))
        try:
            if not pg:
                c.execute("BEGIN IMMEDIATE")

            prev_cycle = get_active_cycle(conn, vendor_id)
            prev_year = (prev_cycle or {}).get("academic_year") or str(data.get("previous_academic_year") or "Legacy")
            prev_cycle_id = (prev_cycle or {}).get("id")

            # Snapshot every current confirmed allocation before freeing beds.
            c.execute(
                """SELECT a.person_id, a.bed_id, a.allocated_at, a.allocated_by, a.allocation_source,
                          a.academic_year, f.name, f.display_id, f.department, f.custom_data,
                          b.bed_label, r.room_number, fl.name, bg.name
                     FROM hostel_allocations a
                     LEFT JOIN faces f ON f.id = a.person_id AND f.vendor_id = a.vendor_id
                     JOIN hostel_beds b ON b.id = a.bed_id
                     JOIN hostel_rooms r ON r.id = b.room_id
                     JOIN hostel_floors fl ON fl.id = r.floor_id
                     JOIN hostel_buildings bg ON bg.id = fl.building_id
                    WHERE a.vendor_id = ?""",
                (vendor_id,),
            )
            active_rows = c.fetchall() or []
            archived_count = 0
            for raw in active_rows:
                vals = (
                    (raw[0], raw[1], raw[2], raw[3], raw[4], raw[5], raw[6], raw[7], raw[8], raw[9], raw[10], raw[11], raw[12], raw[13])
                )
                person_id, bed_id, allocated_at, allocated_by, source, row_year, s_name, disp_id, dept, custom_raw, bed_label, room_number, floor_name, bldg_name = vals
                profile = _person_profile((person_id, s_name, disp_id, "", dept, custom_raw))
                branch = resolve_student_branch(conn, vendor_id, int(person_id), profile)
                c.execute(
                    """INSERT INTO hostel_allocation_archive
                          (vendor_id, cycle_id, academic_year, person_id, student_name, student_id_code,
                           branch, building_name, floor_name, room_number, bed_label, bed_id,
                           allocated_at, allocated_by, allocation_source, archived_by, archive_reason)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        vendor_id, prev_cycle_id, row_year or prev_year, person_id, s_name,
                        str(profile.get("resident_id") or person_id), branch, bldg_name, floor_name,
                        room_number, bed_label, bed_id, allocated_at, allocated_by,
                        source or "manual", actor, archive_reason,
                    ),
                )
                c.execute(
                    """INSERT INTO hostel_allocation_history
                          (vendor_id, person_id, action, previous_bed_id, new_bed_id, actor_username, reason, academic_year)
                       VALUES (?, ?, 'cycle_archived', ?, NULL, ?, ?, ?)""",
                    (vendor_id, person_id, bed_id, actor, archive_reason, row_year or prev_year),
                )
                archived_count += 1

            # Free all active allocations and clear temporary holds (history & archive remain intact).
            c.execute("DELETE FROM hostel_allocations WHERE vendor_id = ?", (vendor_id,))
            c.execute(
                """UPDATE hostel_beds
                      SET reservation_expires_at = NULL,
                          reserved_for_person_id = NULL,
                          reservation_note = NULL,
                          updated_at = CURRENT_TIMESTAMP
                    WHERE vendor_id = ?""",
                (vendor_id,),
            )
            c.execute(
                """UPDATE hostel_allocation_requests
                      SET status = 'expired',
                          failure_reason = 'Superseded by academic year reset',
                          processed_at = CURRENT_TIMESTAMP
                    WHERE vendor_id = ? AND status = 'queued'""",
                (vendor_id,),
            )

            # Archive previous cycles
            c.execute(
                """UPDATE hostel_occupancy_cycles
                      SET is_active = 0, selection_enabled = 0, status = 'archived',
                          updated_at = CURRENT_TIMESTAMP
                    WHERE vendor_id = ?""",
                (vendor_id,),
            )

            # Create or reactivate the new cycle
            c.execute(
                "SELECT id FROM hostel_occupancy_cycles WHERE vendor_id = ? AND LOWER(academic_year) = LOWER(?)",
                (vendor_id, new_year),
            )
            existing_new = c.fetchone()
            new_status = "open" if selection_enabled else "draft"
            if existing_new:
                new_cycle_id = existing_new["id"] if hasattr(existing_new, "keys") else existing_new[0]
                c.execute(
                    """UPDATE hostel_occupancy_cycles
                          SET academic_year = ?, is_active = 1, selection_enabled = ?,
                              opens_at = ?, closes_at = ?, hold_duration_seconds = ?,
                              status = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND vendor_id = ?""",
                    (new_year, selection_enabled, opens_at, closes_at, hold_seconds, new_status, new_cycle_id, vendor_id),
                )
            else:
                c.execute(
                    """INSERT INTO hostel_occupancy_cycles
                          (vendor_id, academic_year, is_active, selection_enabled, opens_at, closes_at,
                           hold_duration_seconds, status, created_by)
                       VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)""",
                    (vendor_id, new_year, selection_enabled, opens_at, closes_at, hold_seconds, new_status, actor),
                )
                new_cycle_id = c.lastrowid

            conn.commit()
        except Exception:
            conn.rollback()
            raise

    new_cycle = next((item for item in list_cycles(conn, vendor_id) if int(item["id"]) == int(new_cycle_id)), None)
    if data.get("notify_students", True):
        announce_cycle_async(vendor_id, new_cycle, event_type="window_announcement")
    return {"archived_count": archived_count, "previous_academic_year": prev_year, "cycle": new_cycle}


def _load_bed_full(c, vendor_id: int, bed_id: int, lock: bool = False) -> dict | None:
    suffix = " FOR UPDATE OF b" if lock else ""
    c.execute(
        """SELECT b.id, b.room_id, b.bed_label, b.availability_status,
                  b.reservation_expires_at, b.reserved_for_person_id,
                  r.room_number, r.floor_id, r.eligibility_rules, r.assigned_branches,
                  fl.name, fl.building_id, fl.eligibility_rules, fl.assigned_branches,
                  bg.name, bg.eligibility_rules, bg.assigned_branches
             FROM hostel_beds b
             JOIN hostel_rooms r ON r.id = b.room_id
             JOIN hostel_floors fl ON fl.id = r.floor_id
             JOIN hostel_buildings bg ON bg.id = fl.building_id
            WHERE b.id = ? AND b.vendor_id = ?""" + suffix,
        (bed_id, vendor_id),
    )
    row = c.fetchone()
    if not row:
        return None
    vals = tuple(row)
    bldg_branches = _parse_branch_list(vals[16])
    floor_branches = _effective_branches(bldg_branches, _parse_branch_list(vals[13]))
    room_branches = _effective_branches(floor_branches, _parse_branch_list(vals[9]))
    return {
        "id": vals[0],
        "room_id": vals[1],
        "bed_label": vals[2],
        "availability_status": vals[3],
        "reservation_expires_at": vals[4],
        "reserved_for_person_id": vals[5],
        "room_number": vals[6],
        "floor_id": vals[7],
        "floor_name": vals[10],
        "building_id": vals[11],
        "building_name": vals[14],
        "effective_rules": _merge_rules(vals[15], vals[12], vals[8]),
        "effective_branches": room_branches,
    }


def _load_active_student(c, vendor_id: int, person_id: int) -> dict:
    c.execute(
        """SELECT id, name, display_id, phone, department, custom_data,
                  student_status, hostel_status, login_enabled
             FROM faces WHERE id = ? AND vendor_id = ?""",
        (person_id, vendor_id),
    )
    row = c.fetchone()
    if not row:
        raise HostelAllocationError("Student profile not found", 404, "NOT_FOUND")
    data = _row(row, (
        "id", "name", "display_id", "phone", "department", "custom_data",
        "student_status", "hostel_status", "login_enabled",
    ))
    if not is_active_hostel_resident(
        data.get("student_status"), data.get("hostel_status"), data.get("login_enabled")
    ):
        raise HostelAllocationError("Your hostel resident status is not active for room selection", 403, "STUDENT_NOT_ACTIVE")
    return _person_profile((data["id"], data["name"], data["display_id"], data["phone"], data["department"], data["custom_data"]))


def hold_bed_for_student(conn, vendor_id: int, person_id: int, bed_id: int) -> dict:
    """Place a temporary atomic reservation lock on a bed for one student."""
    ensure_tables(conn)
    release_expired_holds(conn, vendor_id)
    with _booking_lock(vendor_id):
        c = conn.cursor()
        pg = bool(getattr(conn, "_is_pg", False))
        try:
            if not pg:
                c.execute("BEGIN IMMEDIATE")

            cycle = get_active_cycle(conn, vendor_id)
            window_open, reason = _is_cycle_window_open(cycle)
            if not window_open:
                raise HostelAllocationError(reason, 403, "WINDOW_CLOSED")

            student = _load_active_student(c, vendor_id, person_id)
            aliases = _resolve_branch_aliases(conn, vendor_id, person_id, student)

            c.execute("SELECT bed_id FROM hostel_allocations WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id))
            if c.fetchone():
                raise HostelAllocationError("You already have a confirmed bed allocation for this academic year", 409, "ALREADY_ALLOCATED")

            bed = _load_bed_full(c, vendor_id, bed_id, lock=pg)
            if not bed:
                raise HostelAllocationError("Selected bed was not found", 404, "NOT_FOUND")
            if not _branch_matches_aliases(bed["effective_branches"], aliases):
                raise HostelAllocationError("This bed is not assigned to your branch", 403, "BRANCH_NOT_ALLOWED")

            elig_errors = _eligibility_errors(student, bed["effective_rules"])
            if elig_errors:
                raise HostelAllocationError("; ".join(elig_errors), 409, "ELIGIBILITY_FAILED")

            c.execute("SELECT 1 FROM hostel_allocations WHERE bed_id = ?", (bed_id,))
            if c.fetchone():
                raise HostelAllocationError("This bed was just booked by another student. Please choose another available bed.", 409, "BED_ALREADY_OCCUPIED")

            status = _effective_bed_status(bed, False)
            holder = bed.get("reserved_for_person_id")
            if status == "unavailable":
                raise HostelAllocationError("This bed is currently unavailable", 409, "BED_UNAVAILABLE")
            if status == "reserved" and holder is not None and int(holder) != int(person_id):
                raise HostelAllocationError("This bed is temporarily held by another student. Please pick another bed or retry shortly.", 409, "BED_TEMPORARILY_RESERVED")

            # Release any previous temporary hold held by this same student
            c.execute(
                """UPDATE hostel_beds
                      SET reservation_expires_at = NULL,
                          reserved_for_person_id = NULL,
                          reservation_note = NULL,
                          updated_at = CURRENT_TIMESTAMP
                    WHERE vendor_id = ? AND reserved_for_person_id = ? AND id <> ?""",
                (vendor_id, person_id, bed_id),
            )
            hold_seconds = int(cycle.get("hold_duration_seconds") or DEFAULT_HOLD_SECONDS)
            expires_at = (_now_utc() + timedelta(seconds=hold_seconds)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            c.execute(
                """UPDATE hostel_beds
                      SET reservation_expires_at = ?,
                          reserved_for_person_id = ?,
                          reservation_note = 'Student FCFS hold',
                          updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND vendor_id = ?""",
                (expires_at, person_id, bed_id, vendor_id),
            )
            conn.commit()
            return {
                "bed_id": bed_id,
                "building_name": bed["building_name"],
                "floor_name": bed["floor_name"],
                "room_number": bed["room_number"],
                "bed_label": bed["bed_label"],
                "reservation_expires_at": expires_at,
                "hold_duration_seconds": hold_seconds,
            }
        except Exception:
            conn.rollback()
            raise


def release_student_hold(conn, vendor_id: int, person_id: int, bed_id: int | None = None) -> int:
    ensure_tables(conn)
    c = conn.cursor()
    if bed_id:
        c.execute(
            """UPDATE hostel_beds
                  SET reservation_expires_at = NULL,
                      reserved_for_person_id = NULL,
                      reservation_note = NULL,
                      updated_at = CURRENT_TIMESTAMP
                WHERE vendor_id = ? AND id = ? AND reserved_for_person_id = ?""",
            (vendor_id, bed_id, person_id),
        )
    else:
        c.execute(
            """UPDATE hostel_beds
                  SET reservation_expires_at = NULL,
                      reserved_for_person_id = NULL,
                      reservation_note = NULL,
                      updated_at = CURRENT_TIMESTAMP
                WHERE vendor_id = ? AND reserved_for_person_id = ?""",
            (vendor_id, person_id),
        )
    released = c.rowcount
    conn.commit()
    return released


def confirm_bed_fcfs(conn, vendor_id: int, person_id: int, bed_id: int, actor: str) -> dict:
    """Atomically confirm a student's bed choice on a First-Come, First-Served basis."""
    ensure_tables(conn)
    release_expired_holds(conn, vendor_id)
    with _booking_lock(vendor_id):
        c = conn.cursor()
        pg = bool(getattr(conn, "_is_pg", False))
        req_id = None
        cycle = None
        student_branch = ""
        try:
            if not pg:
                c.execute("BEGIN IMMEDIATE")

            cycle = get_active_cycle(conn, vendor_id)
            window_open, reason = _is_cycle_window_open(cycle)
            if not window_open:
                raise HostelAllocationError(reason, 403, "WINDOW_CLOSED")

            student = _load_active_student(c, vendor_id, person_id)
            student_branch = resolve_student_branch(conn, vendor_id, person_id, student)
            aliases = _resolve_branch_aliases(conn, vendor_id, person_id, student)

            c.execute(
                "SELECT COALESCE(MAX(queue_position), 0) + 1 FROM hostel_allocation_requests WHERE vendor_id = ? AND cycle_id = ?",
                (vendor_id, cycle["id"]),
            )
            queue_pos = int(c.fetchone()[0] or 1)
            c.execute(
                """INSERT INTO hostel_allocation_requests
                      (vendor_id, cycle_id, academic_year, person_id, branch, bed_id, status, queue_position, request_source)
                   VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, 'student_fcfs')""",
                (vendor_id, cycle["id"], cycle["academic_year"], person_id, student_branch, bed_id, queue_pos),
            )
            req_id = c.lastrowid

            c.execute("SELECT bed_id FROM hostel_allocations WHERE vendor_id = ? AND person_id = ?", (vendor_id, person_id))
            if c.fetchone():
                raise HostelAllocationError("You already have a confirmed bed allocation for this academic year", 409, "ALREADY_ALLOCATED")

            bed = _load_bed_full(c, vendor_id, bed_id, lock=pg)
            if not bed:
                raise HostelAllocationError("Selected bed was not found", 404, "NOT_FOUND")
            if not _branch_matches_aliases(bed["effective_branches"], aliases):
                raise HostelAllocationError("This bed is not assigned to your branch", 403, "BRANCH_NOT_ALLOWED")

            elig_errors = _eligibility_errors(student, bed["effective_rules"])
            if elig_errors:
                raise HostelAllocationError("; ".join(elig_errors), 409, "ELIGIBILITY_FAILED")

            c.execute("SELECT 1 FROM hostel_allocations WHERE bed_id = ?", (bed_id,))
            if c.fetchone():
                raise HostelAllocationError("This bed was just booked by another student. Please choose another available bed.", 409, "BED_ALREADY_OCCUPIED")

            status = _effective_bed_status(bed, False)
            holder = bed.get("reserved_for_person_id")
            if status == "unavailable":
                raise HostelAllocationError("This bed is unavailable for booking", 409, "BED_UNAVAILABLE")
            if status == "reserved" and holder is not None and int(holder) != int(person_id):
                raise HostelAllocationError("This bed is temporarily reserved by another student. Please choose another available bed.", 409, "BED_TEMPORARILY_RESERVED")

            try:
                c.execute(
                    """INSERT INTO hostel_allocations
                          (vendor_id, person_id, bed_id, academic_year, cycle_id, allocation_source, allocated_by)
                       VALUES (?, ?, ?, ?, ?, 'student_fcfs', ?)""",
                    (vendor_id, person_id, bed_id, cycle["academic_year"], cycle["id"], actor),
                )
            except Exception as integrity_exc:
                err_name = type(integrity_exc).__name__.lower()
                if "integrity" in err_name or "unique" in str(integrity_exc).lower():
                    raise HostelAllocationError("This bed was just booked by another student. Please choose another available bed.", 409, "BED_ALREADY_OCCUPIED") from integrity_exc
                raise

            # Clear any holds held by this student across the hostel
            c.execute(
                """UPDATE hostel_beds
                      SET reservation_expires_at = NULL,
                          reserved_for_person_id = NULL,
                          reservation_note = NULL,
                          updated_at = CURRENT_TIMESTAMP
                    WHERE vendor_id = ? AND (id = ? OR reserved_for_person_id = ?)""",
                (vendor_id, bed_id, person_id),
            )
            c.execute(
                """INSERT INTO hostel_allocation_history
                      (vendor_id, person_id, action, previous_bed_id, new_bed_id, actor_username, reason, academic_year)
                   VALUES (?, ?, 'student_selected', NULL, ?, ?, 'Self-selected via FCFS Occupancy Portal', ?)""",
                (vendor_id, person_id, bed_id, actor, cycle["academic_year"]),
            )
            history_id = c.lastrowid
            c.execute(
                """UPDATE hostel_allocation_requests
                      SET status = 'confirmed', processed_at = CURRENT_TIMESTAMP
                    WHERE id = ?""",
                (req_id,),
            )
            conn.commit()
        except HostelAllocationError as exc:
            conn.rollback()
            if cycle:
                try:
                    c.execute(
                        """INSERT INTO hostel_allocation_requests
                              (vendor_id, cycle_id, academic_year, person_id, branch, bed_id, status, failure_reason, request_source, processed_at)
                           VALUES (?, ?, ?, ?, ?, ?, 'failed', ?, 'student_fcfs', CURRENT_TIMESTAMP)""",
                        (vendor_id, cycle["id"], cycle["academic_year"], person_id, student_branch, bed_id, str(exc)),
                    )
                    conn.commit()
                except Exception:
                    conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise

    # Notify student/parent asynchronously via WhatsApp without delaying confirmation
    notify_allocation_event_async(
        vendor_id,
        person_id,
        "allocation_confirmed",
        {
            "academic_year": cycle["academic_year"],
            "building_name": bed["building_name"],
            "floor_name": bed["floor_name"],
            "room_number": bed["room_number"],
            "bed_label": bed["bed_label"],
        },
        cycle_id=cycle["id"],
    )
    return {
        "request_id": req_id,
        "queue_position": queue_pos,
        "history_id": history_id,
        "academic_year": cycle["academic_year"],
        "allocation": {
            "bed_id": bed_id,
            "building_name": bed["building_name"],
            "floor_name": bed["floor_name"],
            "room_number": bed["room_number"],
            "bed_label": bed["bed_label"],
            "allocation_source": "student_fcfs",
        },
    }


def get_student_overview(conn, vendor_id: int, person_id: int) -> dict:
    """Return branch-filtered, privacy-safe visual hostel layout for a student."""
    ensure_tables(conn)
    release_expired_holds(conn, vendor_id)
    c = conn.cursor()
    student = _load_active_student(c, vendor_id, person_id)
    student_branch = resolve_student_branch(conn, vendor_id, person_id, student)
    aliases = _resolve_branch_aliases(conn, vendor_id, person_id, student)
    cycle = get_active_cycle(conn, vendor_id)

    # Current confirmed allocation (if any)
    c.execute(
        """SELECT a.id, a.bed_id, a.academic_year, a.allocation_source, a.allocated_at, a.allocated_by,
                  b.bed_label, r.room_number, r.room_type, fl.name, bg.name
             FROM hostel_allocations a
             JOIN hostel_beds b ON b.id = a.bed_id
             JOIN hostel_rooms r ON r.id = b.room_id
             JOIN hostel_floors fl ON fl.id = r.floor_id
             JOIN hostel_buildings bg ON bg.id = fl.building_id
            WHERE a.vendor_id = ? AND a.person_id = ?
            LIMIT 1""",
        (vendor_id, person_id),
    )
    alloc_row = c.fetchone()
    my_allocation = None
    if alloc_row:
        vals = tuple(alloc_row)
        my_allocation = {
            "allocation_id": vals[0],
            "bed_id": vals[1],
            "academic_year": vals[2] or (cycle or {}).get("academic_year"),
            "allocation_source": vals[3] or "manual",
            "allocated_at": str(vals[4] or ""),
            "allocated_by": vals[5],
            "bed_label": vals[6],
            "room_number": vals[7],
            "room_type": vals[8],
            "floor_name": vals[9],
            "building_name": vals[10],
        }

    # Build branch-filtered hierarchy without exposing other residents' personal data
    c.execute("SELECT id, name, code, sort_order, eligibility_rules, assigned_branches FROM hostel_buildings WHERE vendor_id = ? ORDER BY sort_order, name", (vendor_id,))
    bldg_rows = [_row(r, ("id", "name", "code", "sort_order", "eligibility_rules", "assigned_branches")) for r in (c.fetchall() or [])]

    c.execute("SELECT id, building_id, name, sort_order, eligibility_rules, assigned_branches FROM hostel_floors WHERE vendor_id = ? ORDER BY building_id, sort_order, name", (vendor_id,))
    floors_by_bldg: dict[int, list] = {}
    for raw in c.fetchall() or []:
        fl = _row(raw, ("id", "building_id", "name", "sort_order", "eligibility_rules", "assigned_branches"))
        floors_by_bldg.setdefault(int(fl["building_id"]), []).append(fl)

    c.execute("SELECT id, floor_id, room_number, room_type, position_index, eligibility_rules, assigned_branches FROM hostel_rooms WHERE vendor_id = ? ORDER BY floor_id, position_index, room_number", (vendor_id,))
    rooms_by_floor: dict[int, list] = {}
    for raw in c.fetchall() or []:
        rm = _row(raw, ("id", "floor_id", "room_number", "room_type", "position_index", "eligibility_rules", "assigned_branches"))
        rooms_by_floor.setdefault(int(rm["floor_id"]), []).append(rm)

    c.execute(
        """SELECT b.id, b.room_id, b.bed_label, b.position_index, b.availability_status,
                  b.reservation_expires_at, b.reserved_for_person_id, a.person_id
             FROM hostel_beds b
             LEFT JOIN hostel_allocations a ON a.bed_id = b.id AND a.vendor_id = b.vendor_id
            WHERE b.vendor_id = ?
            ORDER BY b.room_id, b.position_index, b.id""",
        (vendor_id,),
    )
    beds_by_room: dict[int, list] = {}
    my_hold = None
    now = _now_utc()
    for raw in c.fetchall() or []:
        bid, rid, label, pos, avail_st, res_exp, res_pid, occ_pid = tuple(raw)
        occupied = occ_pid is not None
        status = _effective_bed_status(
            {"availability_status": avail_st, "reservation_expires_at": res_exp},
            occupied=occupied,
            now=now,
        )
        is_mine = occupied and int(occ_pid) == int(person_id)
        held_by_me = (status == "reserved") and res_pid is not None and int(res_pid) == int(person_id)
        beds_by_room.setdefault(int(rid), []).append({
            "id": bid,
            "bed_label": label,
            "status": status,
            "is_mine": is_mine,
            "held_by_me": held_by_me,
            "reservation_expires_at": _iso_utc(res_exp) if held_by_me and res_exp else None,
        })
        if held_by_me:
            my_hold = {
                "bed_id": bid,
                "room_id": rid,
                "bed_label": label,
                "reservation_expires_at": _iso_utc(res_exp),
            }

    visible_buildings = []
    for bldg in bldg_rows:
        bldg_branches = _parse_branch_list(bldg.get("assigned_branches"))
        bldg_rules = _json(bldg.get("eligibility_rules"), {})
        visible_floors = []
        for fl in floors_by_bldg.get(int(bldg["id"]), []):
            fl_branches = _effective_branches(bldg_branches, _parse_branch_list(fl.get("assigned_branches")))
            fl_rules = _merge_rules(bldg_rules, fl.get("eligibility_rules"))
            visible_rooms = []
            for rm in rooms_by_floor.get(int(fl["id"]), []):
                rm_branches = _effective_branches(fl_branches, _parse_branch_list(rm.get("assigned_branches")))
                if not _branch_matches_aliases(rm_branches, aliases):
                    continue
                rm_rules = _merge_rules(fl_rules, rm.get("eligibility_rules"))
                elig_errors = _eligibility_errors(student, rm_rules)
                room_beds = beds_by_room.get(int(rm["id"]), [])
                if not room_beds:
                    continue
                summary = {
                    "total": len(room_beds),
                    "available": sum(1 for x in room_beds if x["status"] == "available"),
                    "occupied": sum(1 for x in room_beds if x["status"] == "occupied"),
                    "reserved": sum(1 for x in room_beds if x["status"] == "reserved"),
                    "unavailable": sum(1 for x in room_beds if x["status"] == "unavailable"),
                }
                if my_hold and my_hold["room_id"] == rm["id"]:
                    my_hold["building_name"] = bldg["name"]
                    my_hold["floor_name"] = fl["name"]
                    my_hold["room_number"] = rm["room_number"]
                visible_rooms.append({
                    "id": rm["id"],
                    "room_number": rm["room_number"],
                    "room_type": rm["room_type"],
                    "assigned_branches": rm_branches,
                    "eligible": len(elig_errors) == 0,
                    "eligibility_message": "; ".join(elig_errors),
                    "summary": summary,
                    "beds": room_beds,
                })
            if visible_rooms:
                fl_summary = {
                    k: sum(rm["summary"][k] for rm in visible_rooms)
                    for k in ("total", "available", "occupied", "reserved", "unavailable")
                }
                visible_floors.append({
                    "id": fl["id"],
                    "name": fl["name"],
                    "assigned_branches": fl_branches,
                    "summary": fl_summary,
                    "rooms": visible_rooms,
                })
        if visible_floors:
            bldg_summary = {
                k: sum(fl["summary"][k] for fl in visible_floors)
                for k in ("total", "available", "occupied", "reserved", "unavailable")
            }
            visible_buildings.append({
                "id": bldg["id"],
                "name": bldg["name"],
                "code": bldg.get("code"),
                "assigned_branches": bldg_branches,
                "summary": bldg_summary,
                "floors": visible_floors,
            })

    return {
        "student": {
            "id": student["id"],
            "name": student["name"],
            "resident_id": student["resident_id"],
            "branch": student_branch,
            "gender": student.get("gender"),
            "academic_year": student.get("academic_year"),
        },
        "cycle": cycle,
        "allocation": my_allocation,
        "active_hold": my_hold,
        "buildings": visible_buildings,
        "server_time": _now_iso(),
    }


def get_student_history(conn, vendor_id: int, person_id: int) -> dict:
    ensure_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT academic_year, building_name, floor_name, room_number, bed_label,
                  allocated_at, allocated_by, allocation_source, archived_at, archive_reason
             FROM hostel_allocation_archive
            WHERE vendor_id = ? AND person_id = ?
            ORDER BY id DESC LIMIT 50""",
        (vendor_id, person_id),
    )
    archive_cols = ("academic_year", "building_name", "floor_name", "room_number", "bed_label", "allocated_at", "allocated_by", "allocation_source", "archived_at", "archive_reason")
    archives = [_row(r, archive_cols) for r in (c.fetchall() or [])]

    c.execute(
        """SELECT r.id, r.academic_year, r.status, r.queue_position, r.failure_reason,
                  r.created_at, r.processed_at, rm.room_number, b.bed_label
             FROM hostel_allocation_requests r
             LEFT JOIN hostel_beds b ON b.id = r.bed_id
             LEFT JOIN hostel_rooms rm ON rm.id = b.room_id
            WHERE r.vendor_id = ? AND r.person_id = ?
            ORDER BY r.id DESC LIMIT 30""",
        (vendor_id, person_id),
    )
    req_cols = ("id", "academic_year", "status", "queue_position", "failure_reason", "created_at", "processed_at", "room_number", "bed_label")
    requests = [_row(r, req_cols) for r in (c.fetchall() or [])]
    return {"archives": archives, "requests": requests}


def get_occupancy_dashboard(conn, vendor_id: int, academic_year: str | None = None) -> dict:
    """Comprehensive admin dashboard & report dataset."""
    ensure_tables(conn)
    release_expired_holds(conn, vendor_id)
    c = conn.cursor()
    cycles = list_cycles(conn, vendor_id)
    active_cycle = next((item for item in cycles if item.get("is_active")), None)

    c.execute("SELECT id, name, code, assigned_branches FROM hostel_buildings WHERE vendor_id = ? ORDER BY sort_order, name", (vendor_id,))
    bldg_map = {int(row[0]): {"id": row[0], "name": row[1], "code": row[2], "branches": _parse_branch_list(row[3])} for row in (c.fetchall() or [])}

    c.execute("SELECT id, building_id, name, assigned_branches FROM hostel_floors WHERE vendor_id = ? ORDER BY building_id, sort_order, name", (vendor_id,))
    floor_map = {}
    for row in c.fetchall() or []:
        fid, bid, fname, fbranches = tuple(row)
        b_info = bldg_map.get(int(bid), {"name": "", "branches": []})
        floor_map[int(fid)] = {
            "id": fid, "building_id": bid, "building_name": b_info["name"],
            "name": fname,
            "branches": _effective_branches(b_info["branches"], _parse_branch_list(fbranches)),
            "total": 0, "occupied": 0, "available": 0, "reserved": 0, "unavailable": 0,
        }

    c.execute("SELECT id, floor_id, room_number, room_type, assigned_branches FROM hostel_rooms WHERE vendor_id = ? ORDER BY floor_id, position_index, room_number", (vendor_id,))
    room_map = {}
    for row in c.fetchall() or []:
        rid, fid, rnum, rtype, rbranches = tuple(row)
        f_info = floor_map.get(int(fid), {"name": "", "building_name": "", "branches": []})
        room_map[int(rid)] = {
            "id": rid, "floor_id": fid, "floor_name": f_info["name"], "building_name": f_info["building_name"],
            "room_number": rnum, "room_type": rtype,
            "branches": _effective_branches(f_info["branches"], _parse_branch_list(rbranches)),
            "total": 0, "occupied": 0, "available": 0, "reserved": 0, "unavailable": 0,
        }

    c.execute(
        """SELECT b.id, b.room_id, b.bed_label, b.availability_status, b.reservation_expires_at,
                  a.person_id, a.academic_year, a.allocation_source, a.allocated_at, a.allocated_by,
                  f.name, f.display_id, f.department
             FROM hostel_beds b
             LEFT JOIN hostel_allocations a ON a.bed_id = b.id AND a.vendor_id = b.vendor_id
             LEFT JOIN faces f ON f.id = a.person_id AND f.vendor_id = b.vendor_id
            WHERE b.vendor_id = ?
            ORDER BY b.room_id, b.position_index, b.id""",
        (vendor_id,),
    )
    totals = {"total": 0, "occupied": 0, "available": 0, "reserved": 0, "unavailable": 0}
    branch_stats: dict[str, dict] = {}
    student_rows = []
    now = _now_utc()
    for row in c.fetchall() or []:
        bid, rid, blabel, avail_st, res_exp, pid, alloc_year, source, alloc_at, alloc_by, sname, disp_id, dept = tuple(row)
        room = room_map.get(int(rid))
        if not room:
            continue
        floor = floor_map.get(int(room["floor_id"]))
        status = _effective_bed_status({"availability_status": avail_st, "reservation_expires_at": res_exp}, occupied=pid is not None, now=now)
        totals["total"] += 1
        totals[status] += 1
        room["total"] += 1
        room[status] += 1
        if floor:
            floor["total"] += 1
            floor[status] += 1
        branch_keys = room["branches"] if room["branches"] else ["Unrestricted (All Branches)"]
        for b_key in branch_keys:
            bucket = branch_stats.setdefault(b_key, {"branch": b_key, "total": 0, "occupied": 0, "available": 0, "reserved": 0, "unavailable": 0})
            bucket["total"] += 1
            bucket[status] += 1
        if pid is not None:
            student_rows.append({
                "person_id": pid,
                "student_name": sname,
                "resident_id": disp_id or pid,
                "branch": dept or "",
                "building_name": room["building_name"],
                "floor_name": room["floor_name"],
                "room_number": room["room_number"],
                "bed_label": blabel,
                "academic_year": alloc_year or (active_cycle or {}).get("academic_year") or "",
                "allocation_source": source or "manual",
                "allocated_at": str(alloc_at or ""),
                "allocated_by": alloc_by or "",
            })

    totals["occupancy_rate"] = round((totals["occupied"] / totals["total"]) * 100, 1) if totals["total"] else 0.0

    # Requests (queued / confirmed / failed / expired)
    c.execute(
        """SELECT r.id, r.academic_year, r.person_id, f.name, r.branch, r.bed_id,
                  rm.room_number, b.bed_label, r.status, r.queue_position, r.failure_reason,
                  r.request_source, r.created_at, r.processed_at
             FROM hostel_allocation_requests r
             LEFT JOIN faces f ON f.id = r.person_id AND f.vendor_id = r.vendor_id
             LEFT JOIN hostel_beds b ON b.id = r.bed_id
             LEFT JOIN hostel_rooms rm ON rm.id = b.room_id
            WHERE r.vendor_id = ?
            ORDER BY r.id DESC LIMIT 150""",
        (vendor_id,),
    )
    req_cols = ("id", "academic_year", "person_id", "student_name", "branch", "bed_id", "room_number", "bed_label", "status", "queue_position", "failure_reason", "request_source", "created_at", "processed_at")
    requests = [_row(r, req_cols) for r in (c.fetchall() or [])]

    # Archive records (filter by academic_year when requested)
    if academic_year:
        c.execute(
            """SELECT id, academic_year, person_id, student_name, student_id_code, branch,
                      building_name, floor_name, room_number, bed_label, allocated_at,
                      allocated_by, allocation_source, archived_at, archived_by, archive_reason
                 FROM hostel_allocation_archive
                WHERE vendor_id = ? AND LOWER(academic_year) = LOWER(?)
                ORDER BY id DESC LIMIT 500""",
            (vendor_id, academic_year),
        )
    else:
        c.execute(
            """SELECT id, academic_year, person_id, student_name, student_id_code, branch,
                      building_name, floor_name, room_number, bed_label, allocated_at,
                      allocated_by, allocation_source, archived_at, archived_by, archive_reason
                 FROM hostel_allocation_archive
                WHERE vendor_id = ?
                ORDER BY id DESC LIMIT 500""",
            (vendor_id,),
        )
    arc_cols = ("id", "academic_year", "person_id", "student_name", "student_id_code", "branch", "building_name", "floor_name", "room_number", "bed_label", "allocated_at", "allocated_by", "allocation_source", "archived_at", "archived_by", "archive_reason")
    archives = [_row(r, arc_cols) for r in (c.fetchall() or [])]

    c.execute(
        """SELECT DISTINCT academic_year FROM hostel_allocation_archive
            WHERE vendor_id = ? ORDER BY academic_year DESC""",
        (vendor_id,),
    )
    archive_years = [r[0] for r in (c.fetchall() or []) if r[0]]

    # WhatsApp notification log
    c.execute(
        """SELECT id, cycle_id, person_id, event_type, recipient_phone, status, error, created_at, sent_at
             FROM hostel_notification_logs
            WHERE vendor_id = ?
            ORDER BY id DESC LIMIT 100""",
        (vendor_id,),
    )
    notif_cols = ("id", "cycle_id", "person_id", "event_type", "recipient_phone", "status", "error", "created_at", "sent_at")
    notifications = [_row(r, notif_cols) for r in (c.fetchall() or [])]

    return {
        "totals": totals,
        "active_cycle": active_cycle,
        "cycles": cycles,
        "branches": get_branch_options(conn, vendor_id),
        "branch_stats": sorted(branch_stats.values(), key=lambda x: x["branch"].lower()),
        "floor_stats": list(floor_map.values()),
        "room_stats": list(room_map.values()),
        "student_allocations": student_rows,
        "requests": requests,
        "archive_years": archive_years,
        "archives": archives,
        "notifications": notifications,
    }


def _send_and_log_whatsapp(vendor_id: int, cycle_id, person_id, event_type: str, phone: str, message: str):
    from db_factory import get_db_connection
    from services.evolution_whatsapp_service import send_whatsapp_text

    status = "skipped"
    error_text = None
    sent_at = None
    if phone:
        try:
            result = send_whatsapp_text(vendor_id, phone, message)
            if isinstance(result, dict) and result.get("success"):
                status = "sent"
                sent_at = _now_iso()
            else:
                status = "failed"
                error_text = (result or {}).get("error") or "WhatsApp dispatch failed"
        except Exception as exc:
            status = "failed"
            error_text = str(exc)
    else:
        error_text = "No phone number configured"

    conn = None
    try:
        conn = get_db_connection()
        ensure_tables(conn)
        c = conn.cursor()
        c.execute(
            """INSERT INTO hostel_notification_logs
                  (vendor_id, cycle_id, person_id, event_type, recipient_phone, message_body, status, error, sent_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (vendor_id, cycle_id, person_id, event_type, phone or "", message, status, error_text, sent_at),
        )
        conn.commit()
    except Exception as log_exc:
        logger.warning("Failed to record hostel notification log: %s", log_exc)
    finally:
        if conn is not None:
            conn.close()


def notify_allocation_event_async(vendor_id: int, person_id: int, event_type: str, context: dict, cycle_id=None):
    """Send confirmation or admin-change WhatsApp alert in the background."""
    def _worker():
        from db_factory import get_db_connection
        conn = get_db_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT name, phone, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
            row = c.fetchone()
            if not row:
                return
            name = (row["name"] if hasattr(row, "keys") else row[0]) or "Student"
            phone = (row["phone"] if hasattr(row, "keys") else row[1]) or ""
            custom = _json(row["custom_data"] if hasattr(row, "keys") else row[2], {})
            if not phone:
                phone = custom.get("phone") or custom.get("student_phone") or custom.get("parent_phone") or ""
            year = context.get("academic_year") or "current session"
            loc = f"{context.get('building_name', '')} / {context.get('floor_name', '')} / Room {context.get('room_number', '')} / {context.get('bed_label', '')}".strip(" /")
            if event_type == "allocation_confirmed":
                msg = (
                    f"Hostel Allocation Confirmed ({year})\n"
                    f"Student: {name}\n"
                    f"Assigned Bed: {loc}\n"
                    f"Your bed is now locked for the academic year."
                )
            elif event_type == "admin_changed":
                action = context.get("action") or "updated"
                msg = (
                    f"Hostel Allocation Updated ({year})\n"
                    f"Student: {name}\n"
                    f"Change: {action.title()}\n"
                    f"{('New Bed: ' + loc) if loc else 'Your allocation has been moved to pending.'}"
                )
            else:
                msg = f"Hostel update for {name} ({year}): {loc}"
            _send_and_log_whatsapp(vendor_id, cycle_id, person_id, event_type, str(phone), msg)
        except Exception as exc:
            logger.warning("Hostel WhatsApp notification worker error: %s", exc)
        finally:
            conn.close()

    try:
        from services.evolution_whatsapp_service import submit_whatsapp_job
        submit_whatsapp_job(_worker)
    except Exception:
        logger.debug("WhatsApp executor unavailable; skipping async notification", exc_info=True)


def announce_cycle_async(vendor_id: int, cycle: dict | None, event_type: str = "window_announcement", custom_message: str | None = None):
    """Broadcast room-selection window announcement or deadline reminder to eligible active students."""
    if not cycle:
        return {"queued": 0}

    def _worker():
        from db_factory import get_db_connection
        conn = get_db_connection()
        try:
            ensure_tables(conn)
            c = conn.cursor()
            if event_type == "deadline_reminder":
                c.execute(
                    """SELECT f.id, f.name, f.phone, f.custom_data, f.student_status, f.hostel_status, f.login_enabled
                         FROM faces f
                        WHERE f.vendor_id = ?
                          AND NOT EXISTS (SELECT 1 FROM hostel_allocations a WHERE a.vendor_id = f.vendor_id AND a.person_id = f.id)""",
                    (vendor_id,),
                )
            else:
                c.execute(
                    """SELECT id, name, phone, custom_data, student_status, hostel_status, login_enabled
                         FROM faces WHERE vendor_id = ?""",
                    (vendor_id,),
                )
            rows = c.fetchall() or []
            year = cycle.get("academic_year") or ""
            opens = cycle.get("opens_at") or "Now"
            closes = cycle.get("closes_at") or "Until filled"
            for row in rows:
                pid, name, phone, custom_raw, s_st, h_st, l_en = tuple(row)
                if not is_active_hostel_resident(s_st, h_st, l_en):
                    continue
                custom = _json(custom_raw, {})
                target_phone = phone or custom.get("phone") or custom.get("student_phone") or custom.get("parent_phone") or ""
                if custom_message:
                    body = custom_message.replace("{student_name}", str(name or "Student")).replace("{academic_year}", year).replace("{closes_at}", str(closes))
                elif event_type == "deadline_reminder":
                    body = (
                        f"Reminder: Hostel Room Selection ({year})\n"
                        f"Hi {name or 'Student'}, you have not selected your hostel bed yet.\n"
                        f"Selection closes: {closes}\n"
                        f"Log in to Occupancy Selection to reserve your bed."
                    )
                else:
                    body = (
                        f"Hostel Room Selection Open ({year})\n"
                        f"Hi {name or 'Student'}, online bed selection is now active (First-Come, First-Served).\n"
                        f"Window: {opens} to {closes}\n"
                        f"Log in and open 'Occupancy Selection' to choose your floor, room, and bed."
                    )
                _send_and_log_whatsapp(vendor_id, cycle.get("id"), pid, event_type, str(target_phone), body)
            if event_type in {"window_announcement", "window_opened"}:
                c.execute(
                    "UPDATE hostel_occupancy_cycles SET announcement_sent_at = CURRENT_TIMESTAMP WHERE id = ? AND vendor_id = ?",
                    (cycle.get("id"), vendor_id),
                )
                conn.commit()
        except Exception as exc:
            logger.warning("Hostel cycle broadcast error: %s", exc)
        finally:
            conn.close()

    try:
        from services.evolution_whatsapp_service import submit_whatsapp_job
        submit_whatsapp_job(_worker)
        return {"queued": True}
    except Exception as exc:
        logger.warning("Unable to enqueue hostel WhatsApp broadcast: %s", exc)
        return {"queued": False, "error": str(exc)}
