"""API for visual hostel buildings, beds, allocations, and scoped exports."""

import csv
import io
import json
import logging
from time import perf_counter

from flask import Blueprint, Response, g, jsonify, request

from services.auth_service import authenticate_vendor_access, verify_token
from services.staff_navigation_service import staff_can_access
from services.hostel_allocation_service import (
    HostelAllocationError, access_for, add_bed, allocate, create_building, create_floor,
    create_rooms, delete_bed, delete_building, delete_floor, delete_room, duplicate_floor,
    ensure_tables, get_state, remove_allocation, reorder_rooms, require_permission,
    undo_allocation_change, update_bed, update_building, update_floor, update_room,
)
from services.hostel_occupancy_service import (
    announce_cycle_async, confirm_bed_fcfs, get_active_cycle, get_branch_options,
    get_occupancy_dashboard, get_student_history, get_student_overview,
    hold_bed_for_student, list_cycles, notify_allocation_event_async,
    release_student_hold, reset_hostel_occupancy, save_cycle,
)
from services.hostel_branch_service import (
    bulk_update_students_branch_year, create_branch, delete_branch,
    execute_promotion, list_branches, list_promotion_batches,
    preview_promotion, undo_promotion_batch, update_branch,
)
from utils import get_db_connection, log_audit, vendor_has_feature


logger = logging.getLogger(__name__)
hostel_management_bp = Blueprint("hostel_management_bp", __name__)
FEATURE_NAME = "hostel_allocation"


@hostel_management_bp.before_request
def _start_request_timer():
    g.hostel_request_started_at = perf_counter()


@hostel_management_bp.after_request
def _record_request_timing(response):
    started_at = getattr(g, "hostel_request_started_at", None)
    if started_at is None:
        return response
    duration_ms = (perf_counter() - started_at) * 1000
    response.headers["Server-Timing"] = f"hostel;dur={duration_ms:.1f}"
    if request.method != "GET" or duration_ms >= 250:
        logger.info("Hostel management %s %s completed in %.1fms", request.method, request.path, duration_ms)
    return response


def _context(permission=None):
    vendor_id, error = authenticate_vendor_access()
    if error:
        return None, None, None, error
    if not vendor_id:
        return None, None, None, (jsonify({"error": "Vendor context is required"}), 400)
    if getattr(g, "user_role", None) != "super_admin" and not vendor_has_feature(vendor_id, FEATURE_NAME):
        return None, None, None, (jsonify({"error": "Hostel management is not enabled for this company", "code": "FEATURE_NOT_ENABLED"}), 403)
    conn = get_db_connection()
    try:
        ensure_tables(conn)
        principal = getattr(g, "username", "")
        system_role = getattr(g, "user_role", "")
        staff_module_access_granted = False
        staff_token = request.headers.get("X-Leave-Staff-Token")
        if staff_token:
            claims = verify_token(staff_token)
            if not claims or claims.get("role") != "leave_staff" or str(claims.get("vendor_id")) != str(vendor_id):
                conn.close()
                return None, None, None, (jsonify({"error": "Staff session is invalid or expired"}), 401)
            c = conn.cursor()
            c.execute("SELECT id, role, navbar_items FROM leave_staff WHERE id=? AND vendor_id=?", (claims.get("staff_id"), vendor_id))
            staff = c.fetchone()
            staff_id = staff["id"] if staff and hasattr(staff, "keys") else (staff[0] if staff else None)
            staff_role = staff["role"] if staff and hasattr(staff, "keys") else (staff[1] if staff else None)
            navbar_items = staff["navbar_items"] if staff and hasattr(staff, "keys") else (staff[2] if staff else None)
            if not staff or str(staff_role) != str(claims.get("staff_role")):
                conn.close()
                return None, None, None, (jsonify({"error": "Staff account is no longer active"}), 401)
            if not staff_can_access(navbar_items, "hostel_allocation"):
                conn.close()
                return None, None, None, (jsonify({"error": "Hostel Allocation is not enabled for this staff member", "code": "STAFF_NAV_FORBIDDEN"}), 403)
            principal = f"staff:{staff_id}"
            system_role = str(staff_role or "staff")
            staff_module_access_granted = True
        access = access_for(
            conn,
            vendor_id,
            principal,
            system_role,
            module_access_granted=staff_module_access_granted,
        )
        g.hostel_actor = principal
        if permission:
            require_permission(access, permission)
        return vendor_id, access, conn, None
    except Exception:
        conn.close()
        raise


def _error(exc):
    if isinstance(exc, HostelAllocationError):
        return jsonify({"error": str(exc), "code": exc.code}), exc.status
    logger.exception("Hostel management request failed")
    return jsonify({"error": "Unable to complete hostel management request"}), 500


def _success(conn, vendor_id, access, payload=None, status=200):
    """Optionally bundle the refreshed workspace into a mutation response.

    The web client requests this to avoid a second authenticated HTTP round trip
    after every small allocation or layout change. The state is still rebuilt
    from committed database data, so concurrent-admin safeguards are preserved.
    """
    body = {"success": True, **(payload or {})}
    if request.args.get("include_state") == "1":
        body["state"] = get_state(conn, vendor_id, access)
    response = jsonify(body)
    return (response, status) if status != 200 else response


@hostel_management_bp.route("/hostel-management/state", methods=["GET"])
def state_get():
    try:
        vendor_id, access, conn, error = _context()
        if error: return error
        try: return jsonify({"success": True, **get_state(conn, vendor_id, access)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/buildings", methods=["POST"])
def building_create():
    try:
        vendor_id, access, conn, error = _context("can_manage_buildings")
        if error: return error
        try:
            building_id = create_building(conn, vendor_id, request.get_json(silent=True) or {})
            log_audit("hostel_building_created", {"building_id": building_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access, {"id": building_id}, 201)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/buildings/<int:building_id>", methods=["PUT", "DELETE"])
def building_mutate(building_id):
    try:
        vendor_id, access, conn, error = _context("can_manage_buildings")
        if error: return error
        try:
            if request.method == "DELETE": delete_building(conn, vendor_id, building_id, access)
            else: update_building(conn, vendor_id, building_id, request.get_json(silent=True) or {}, access)
            log_audit("hostel_building_deleted" if request.method == "DELETE" else "hostel_building_updated", {"building_id": building_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/buildings/<int:building_id>/floors", methods=["POST"])
def floor_create(building_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            require_permission(access, "can_edit_layout", building_id)
            floor_id = create_floor(conn, vendor_id, building_id, request.get_json(silent=True) or {})
            log_audit("hostel_floor_created", {"building_id": building_id, "floor_id": floor_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access, {"id": floor_id}, 201)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/floors/<int:floor_id>/rooms", methods=["POST"])
def rooms_create(floor_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            ids = create_rooms(conn, vendor_id, floor_id, request.get_json(silent=True) or {}, access)
            log_audit("hostel_rooms_created", {"floor_id": floor_id, "room_ids": ids}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access, {"ids": ids}, 201)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/floors/<int:floor_id>/duplicate", methods=["POST"])
def floor_duplicate(floor_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            floor_id_new = duplicate_floor(conn, vendor_id, floor_id, str(payload.get("name") or "").strip(), access)
            log_audit("hostel_floor_duplicated", {"source_floor_id": floor_id, "floor_id": floor_id_new}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access, {"id": floor_id_new}, 201)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/floors/<int:floor_id>", methods=["PUT", "DELETE"])
def floor_mutate(floor_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            if request.method == "DELETE": delete_floor(conn, vendor_id, floor_id, access)
            else: update_floor(conn, vendor_id, floor_id, request.get_json(silent=True) or {}, access)
            log_audit("hostel_floor_deleted" if request.method == "DELETE" else "hostel_floor_updated", {"floor_id": floor_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/floors/<int:floor_id>/room-order", methods=["PUT"])
def room_order_update(floor_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            reorder_rooms(conn, vendor_id, floor_id, (request.get_json(silent=True) or {}).get("room_ids") or [], access)
            return _success(conn, vendor_id, access)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/rooms/<int:room_id>", methods=["PUT", "DELETE"])
def room_mutate(room_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            if request.method == "DELETE": delete_room(conn, vendor_id, room_id, access)
            else: update_room(conn, vendor_id, room_id, request.get_json(silent=True) or {}, access)
            log_audit("hostel_room_deleted" if request.method == "DELETE" else "hostel_room_updated", {"room_id": room_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/rooms/<int:room_id>/beds", methods=["POST"])
def bed_create(room_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            bed_id = add_bed(conn, vendor_id, room_id, request.get_json(silent=True) or {}, access)
            log_audit("hostel_bed_created", {"room_id": room_id, "bed_id": bed_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access, {"id": bed_id}, 201)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/beds/<int:bed_id>", methods=["PUT", "DELETE"])
def bed_update(bed_id):
    try:
        vendor_id, access, conn, error = _context("can_edit_layout")
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            if request.method == "DELETE":
                delete_bed(conn, vendor_id, bed_id, access)
                log_audit("hostel_bed_deleted", {"bed_id": bed_id}, target_vendor_id=vendor_id)
            else:
                update_bed(conn, vendor_id, bed_id, payload, access)
                log_audit("hostel_bed_updated", {"bed_id": bed_id, **payload}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access)
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/allocations", methods=["POST"])
def allocation_create():
    try:
        vendor_id, access, conn, error = _context("can_allocate")
        if error: return error
        payload = request.get_json(silent=True) or {}
        try:
            result = allocate(conn, vendor_id, int(payload.get("person_id")), int(payload.get("bed_id")), getattr(g, "hostel_actor", getattr(g, "username", "unknown")), access, payload.get("reason"), bool(payload.get("override")), payload.get("override_reason"))
            log_audit("hostel_resident_" + result["action"], {"person_id": payload.get("person_id"), "bed_id": payload.get("bed_id"), "reason": payload.get("reason"), "override": result["eligibility_overridden"], "academic_year": result.get("academic_year")}, target_vendor_id=vendor_id)
            try:
                c = conn.cursor()
                c.execute(
                    """SELECT bg.name, fl.name, r.room_number, b.bed_label
                         FROM hostel_beds b JOIN hostel_rooms r ON r.id = b.room_id
                         JOIN hostel_floors fl ON fl.id = r.floor_id
                         JOIN hostel_buildings bg ON bg.id = fl.building_id
                        WHERE b.id = ? AND b.vendor_id = ?""",
                    (int(payload.get("bed_id")), vendor_id),
                )
                loc_row = c.fetchone()
                if loc_row:
                    notify_allocation_event_async(
                        vendor_id,
                        int(payload.get("person_id")),
                        "allocation_confirmed" if result["action"] == "assigned" else "admin_changed",
                        {
                            "academic_year": result.get("academic_year"),
                            "action": result["action"],
                            "building_name": loc_row[0],
                            "floor_name": loc_row[1],
                            "room_number": loc_row[2],
                            "bed_label": loc_row[3],
                        },
                    )
            except Exception:
                logger.debug("Manual allocation WhatsApp dispatch skipped", exc_info=True)
            return _success(conn, vendor_id, access, result)
        finally: conn.close()
    except (TypeError, ValueError) as exc:
        if isinstance(exc, HostelAllocationError): return _error(exc)
        return jsonify({"error": "A resident and destination bed are required"}), 400
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/allocations/<int:person_id>", methods=["DELETE"])
def allocation_remove(person_id):
    try:
        vendor_id, access, conn, error = _context("can_allocate")
        if error: return error
        try:
            history_id = remove_allocation(conn, vendor_id, person_id, getattr(g, "hostel_actor", getattr(g, "username", "unknown")), access, (request.get_json(silent=True) or {}).get("reason"))
            log_audit("hostel_resident_removed", {"person_id": person_id}, target_vendor_id=vendor_id)
            try:
                notify_allocation_event_async(vendor_id, person_id, "admin_changed", {"action": "removed"})
            except Exception:
                logger.debug("Removal WhatsApp dispatch skipped", exc_info=True)
            return _success(conn, vendor_id, access, {"history_id": history_id})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/history/<int:history_id>/undo", methods=["POST"])
def allocation_undo(history_id):
    try:
        vendor_id, access, conn, error = _context("can_allocate")
        if error: return error
        try:
            undo_id = undo_allocation_change(conn, vendor_id, history_id, getattr(g, "hostel_actor", getattr(g, "username", "unknown")), access)
            log_audit("hostel_allocation_undone", {"history_id": history_id, "undo_history_id": undo_id}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access, {"history_id": undo_id})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/permissions", methods=["GET", "PUT"])
def permissions_manage():
    try:
        vendor_id, access, conn, error = _context("can_manage_permissions")
        if error: return error
        c = conn.cursor()
        try:
            if request.method == "GET":
                c.execute("SELECT id, username, building_id, access_role, can_export, can_override_eligibility, can_view_resident_details FROM hostel_staff_permissions WHERE vendor_id=? ORDER BY username, building_id", (vendor_id,))
                columns = ("id", "username", "building_id", "access_role", "can_export", "can_override_eligibility", "can_view_resident_details")
                rows = [dict(zip(columns, row)) if not hasattr(row, "keys") else dict(row) for row in (c.fetchall() or [])]
                c.execute("SELECT id, name, role, department FROM leave_staff WHERE vendor_id=? ORDER BY name", (vendor_id,))
                staff_columns = ("id", "name", "role", "department")
                staff = [dict(zip(staff_columns, row)) if not hasattr(row, "keys") else dict(row) for row in (c.fetchall() or [])]
                return jsonify({"permissions": rows, "staff": staff})
            payload = request.get_json(silent=True) or {}; username = str(payload.get("username") or "").strip().lower(); building_id = payload.get("building_id")
            if not username or not building_id: raise HostelAllocationError("Username and building are required")
            role = str(payload.get("access_role") or "viewer").lower()
            if role not in {"warden", "viewer"}: raise HostelAllocationError("Access role must be warden or viewer")
            c.execute("""INSERT INTO hostel_staff_permissions (vendor_id,username,building_id,access_role,can_export,can_override_eligibility,can_view_resident_details,updated_at)
                         VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                         ON CONFLICT (vendor_id,username,building_id) DO UPDATE SET access_role=EXCLUDED.access_role,can_export=EXCLUDED.can_export,can_override_eligibility=EXCLUDED.can_override_eligibility,can_view_resident_details=EXCLUDED.can_view_resident_details,updated_at=CURRENT_TIMESTAMP""",
                      (vendor_id, username, int(building_id), role, 1 if payload.get("can_export") else 0, 1 if payload.get("can_override_eligibility") else 0, 1 if payload.get("can_view_resident_details") else 0))
            conn.commit(); log_audit("hostel_staff_permission_updated", {"username": username, "building_id": building_id, "role": role}, target_vendor_id=vendor_id)
            return _success(conn, vendor_id, access)
        finally: conn.close()
    except Exception as exc: return _error(exc)


def _csv_response(filename, headers, rows):
    stream = io.StringIO(); writer = csv.writer(stream); writer.writerow(headers); writer.writerows(rows)
    return Response(stream.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@hostel_management_bp.route("/hostel-management/export/<kind>.csv", methods=["GET"])
def export_csv(kind):
    try:
        vendor_id, access, conn, error = _context("can_export")
        if error: return error
        try:
            state = get_state(conn, vendor_id, access)
            building_filter = request.args.get("building_id", type=int)
            buildings = [item for item in state["buildings"] if not building_filter or int(item["id"]) == building_filter]
            if building_filter and not buildings:
                raise HostelAllocationError("Building is outside your permitted scope", 403, "BUILDING_SCOPE_DENIED")
            if kind == "current":
                status_filter = str(request.args.get("room_filter") or "all").lower()
                search = str(request.args.get("search") or "").strip().lower()
                rows = []
                for building in buildings:
                    for floor in building["floors"]:
                        for room in floor["rooms"]:
                            haystack = f"{building['name']} {floor['name']} {room['room_number']} " + " ".join(f"{(bed.get('resident') or {}).get('name', '')} {(bed.get('resident') or {}).get('resident_id', '')}" for bed in room["beds"])
                            if search and search not in haystack.lower(): continue
                            summary = room.get("summary") or {}
                            matches_status = (
                                status_filter == "all" or
                                (status_filter == "available" and int(summary.get("available", 0)) > 0) or
                                (status_filter == "inside" and int(summary.get("inside", 0)) > 0) or
                                (status_filter == "outside" and int(summary.get("outside", 0)) > 0) or
                                (status_filter == "partial" and int(summary.get("occupied", 0)) > 0 and int(summary.get("available", 0)) > 0) or
                                (status_filter == "full" and int(summary.get("total", 0)) > 0 and int(summary.get("occupied", 0)) == int(summary.get("total", 0))) or
                                (status_filter == "unavailable" and int(summary.get("unavailable", 0)) > 0)
                            )
                            if not matches_status: continue
                            for bed in room["beds"]:
                                resident = bed.get("resident") or {}
                                presence_label = "Present (Inside)" if bed.get("presence_status") == "inside" else ("Outside" if bed.get("presence_status") == "outside" else ("Vacant" if bed.get("status") == "available" else str(bed.get("status", "")).capitalize()))
                                rows.append((building["name"], floor["name"], room["room_number"], bed["bed_label"], bed["status"], presence_label, resident.get("name", ""), resident.get("resident_id", ""), bed.get("allocated_at", ""), bed.get("unavailable_reason", ""), bed.get("unavailable_note", ""), bed.get("reservation_expires_at", "")))
                return _csv_response("hostel-current-occupancy.csv", ("Building", "Floor", "Room", "Bed", "Status", "Presence Status", "Resident", "Resident ID", "Allocated At", "Unavailability Reason", "Note", "Reservation Expiry"), rows)
            if kind == "history":
                allowed_beds = {int(bed["id"]) for building in buildings for floor in building["floors"] for room in floor["rooms"] for bed in room["beds"]}
                history = state["history"] if not building_filter else [item for item in state["history"] if any(value is not None and int(value) in allowed_beds for value in (item.get("previous_bed_id"), item.get("new_bed_id")))]
                rows = [(item.get("created_at"), item.get("resident_name"), item.get("person_id"), item.get("action"), item.get("previous_bed_id"), item.get("new_bed_id"), item.get("actor_username"), item.get("reason"), item.get("override_reason")) for item in history]
                return _csv_response("hostel-allocation-history.csv", ("Timestamp", "Resident", "Resident ID", "Action", "Previous Bed", "New Bed", "Actor", "Reason", "Override Reason"), rows)
            raise HostelAllocationError("Export type must be current or history", 404)
        finally: conn.close()
    except Exception as exc: return _error(exc)


# ---------------------------------------------------------------------------
# Smart Hostel Occupancy: Cycles, Reset, Dashboard, Reports, Notifications
# ---------------------------------------------------------------------------

@hostel_management_bp.route("/hostel-management/branches", methods=["GET"])
def branches_list():
    try:
        vendor_id, _access, conn, error = _context()
        if error: return error
        try:
            return jsonify({"success": True, "branches": get_branch_options(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/dashboard", methods=["GET"])
def occupancy_dashboard_get():
    try:
        vendor_id, _access, conn, error = _context()
        if error: return error
        academic_year = request.args.get("academic_year") or None
        try:
            return jsonify({"success": True, **get_occupancy_dashboard(conn, vendor_id, academic_year=academic_year)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/cycles", methods=["GET", "POST"])
def cycles_manage():
    try:
        vendor_id, _access, conn, error = _context("can_manage_buildings" if request.method == "POST" else None)
        if error: return error
        try:
            if request.method == "GET":
                return jsonify({"success": True, "cycles": list_cycles(conn, vendor_id), "active_cycle": get_active_cycle(conn, vendor_id)})
            payload = request.get_json(silent=True) or {}
            cycle = save_cycle(conn, vendor_id, payload, getattr(g, "hostel_actor", getattr(g, "username", "admin")))
            log_audit("hostel_cycle_created", {"cycle_id": cycle.get("id"), "academic_year": cycle.get("academic_year")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, "cycle": cycle, "cycles": list_cycles(conn, vendor_id)}), 201
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/cycles/<int:cycle_id>", methods=["PUT"])
def cycle_update(cycle_id):
    try:
        vendor_id, _access, conn, error = _context("can_manage_buildings")
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            cycle = save_cycle(conn, vendor_id, payload, getattr(g, "hostel_actor", getattr(g, "username", "admin")), cycle_id=cycle_id)
            log_audit("hostel_cycle_updated", {"cycle_id": cycle_id, "academic_year": cycle.get("academic_year"), "selection_enabled": cycle.get("selection_enabled")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, "cycle": cycle, "cycles": list_cycles(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/cycles/reset", methods=["POST"])
def cycle_reset():
    try:
        vendor_id, _access, conn, error = _context("can_manage_buildings")
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            result = reset_hostel_occupancy(conn, vendor_id, payload, getattr(g, "hostel_actor", getattr(g, "username", "admin")))
            log_audit("hostel_occupancy_reset", {"archived_count": result["archived_count"], "previous_academic_year": result["previous_academic_year"], "new_academic_year": (result.get("cycle") or {}).get("academic_year")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, **result, "cycles": list_cycles(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/notifications/announce", methods=["POST"])
def notifications_announce():
    try:
        vendor_id, _access, conn, error = _context("can_manage_buildings")
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            event_type = str(payload.get("event_type") or "window_announcement").strip().lower()
            if event_type not in {"window_announcement", "window_opened", "deadline_reminder"}:
                raise HostelAllocationError("Invalid announcement event type")
            cycle = get_active_cycle(conn, vendor_id)
            if not cycle:
                raise HostelAllocationError("Configure an active academic year cycle first", 400, "NO_ACTIVE_CYCLE")
            dispatch = announce_cycle_async(vendor_id, cycle, event_type=event_type, custom_message=payload.get("message") or None)
            log_audit("hostel_notification_broadcast", {"event_type": event_type, "cycle_id": cycle.get("id")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, "cycle": cycle, **dispatch})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/reports/<report_type>.csv", methods=["GET"])
def report_csv(report_type):
    try:
        vendor_id, _access, conn, error = _context("can_export")
        if error: return error
        try:
            academic_year = request.args.get("academic_year") or None
            dashboard = get_occupancy_dashboard(conn, vendor_id, academic_year=academic_year)
            if report_type == "branch":
                rows = [(r["branch"], r["total"], r["occupied"], r["available"], r["reserved"], r["unavailable"]) for r in dashboard["branch_stats"]]
                return _csv_response("hostel-branch-occupancy.csv", ("Branch", "Total Beds", "Occupied", "Vacant", "Reserved", "Unavailable"), rows)
            if report_type == "room":
                rows = [(r["building_name"], r["floor_name"], r["room_number"], r["room_type"], ", ".join(r["branches"]), r["total"], r["occupied"], r["available"], r["reserved"], r["unavailable"]) for r in dashboard["room_stats"]]
                return _csv_response("hostel-room-occupancy.csv", ("Building", "Floor", "Room", "Type", "Assigned Branches", "Total", "Occupied", "Vacant", "Reserved", "Unavailable"), rows)
            if report_type == "student":
                rows = [(r["student_name"], r["resident_id"], r["branch"], r["building_name"], r["floor_name"], r["room_number"], r["bed_label"], r["academic_year"], r["allocation_source"], r["allocated_at"], r["allocated_by"]) for r in dashboard["student_allocations"]]
                return _csv_response("hostel-student-allocations.csv", ("Student", "Resident ID", "Branch", "Building", "Floor", "Room", "Bed", "Academic Year", "Source", "Allocated At", "Allocated By"), rows)
            if report_type == "requests":
                rows = [(r["queue_position"], r["academic_year"], r["student_name"], r["branch"], r["room_number"], r["bed_label"], r["status"], r["failure_reason"], r["created_at"], r["processed_at"]) for r in dashboard["requests"]]
                return _csv_response("hostel-allocation-requests.csv", ("Queue #", "Academic Year", "Student", "Branch", "Room", "Bed", "Status", "Failure Reason", "Requested At", "Processed At"), rows)
            if report_type == "archive":
                rows = [(r["academic_year"], r["student_name"], r["student_id_code"], r["branch"], r["building_name"], r["floor_name"], r["room_number"], r["bed_label"], r["allocation_source"], r["allocated_at"], r["archived_at"], r["archived_by"], r["archive_reason"]) for r in dashboard["archives"]]
                return _csv_response("hostel-allocation-archive.csv", ("Academic Year", "Student", "Resident ID", "Branch", "Building", "Floor", "Room", "Bed", "Source", "Allocated At", "Archived At", "Archived By", "Reason"), rows)
            raise HostelAllocationError("Unknown report type", 404)
        finally: conn.close()
    except Exception as exc: return _error(exc)


# ---------------------------------------------------------------------------
# Student Self-Service FCFS Occupancy Selection Endpoints
# ---------------------------------------------------------------------------

def _student_context():
    vendor_id, error = authenticate_vendor_access()
    if error:
        return None, None, None, None, error
    if not vendor_id:
        return None, None, None, None, (jsonify({"error": "Vendor context is required"}), 400)
    if getattr(g, "user_role", None) != "super_admin" and not vendor_has_feature(vendor_id, FEATURE_NAME):
        return None, None, None, None, (jsonify({"error": "Hostel Occupancy Selection is not enabled for this institution", "code": "FEATURE_NOT_ENABLED"}), 403)
    username = getattr(g, "username", "")
    conn = get_db_connection()
    try:
        ensure_tables(conn)
        c = conn.cursor()
        c.execute("SELECT person_id, role FROM system_users WHERE vendor_id = ? AND username = ? LIMIT 1", (vendor_id, username))
        row = c.fetchone()
        person_id = (row["person_id"] if hasattr(row, "keys") else row[0]) if row else None
        if not person_id:
            conn.close()
            return None, None, None, None, (jsonify({"error": "No student/resident profile is linked to this login.", "code": "NO_STUDENT_PROFILE"}), 403)
        return vendor_id, int(person_id), username, conn, None
    except Exception:
        conn.close()
        raise


@hostel_management_bp.route("/hostel-occupancy/student/overview", methods=["GET"])
def student_occupancy_overview():
    try:
        vendor_id, person_id, _actor, conn, error = _student_context()
        if error: return error
        try:
            return jsonify({"success": True, **get_student_overview(conn, vendor_id, person_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-occupancy/student/hold", methods=["POST", "DELETE"])
def student_occupancy_hold():
    try:
        vendor_id, person_id, _actor, conn, error = _student_context()
        if error: return error
        try:
            if request.method == "DELETE":
                payload = request.get_json(silent=True) or {}
                released = release_student_hold(conn, vendor_id, person_id, payload.get("bed_id"))
                return jsonify({"success": True, "released": released})
            payload = request.get_json(silent=True) or {}
            bed_id = payload.get("bed_id")
            if not bed_id:
                raise HostelAllocationError("bed_id is required")
            hold = hold_bed_for_student(conn, vendor_id, person_id, int(bed_id))
            return jsonify({"success": True, "hold": hold})
        finally: conn.close()
    except (TypeError, ValueError) as exc:
        if isinstance(exc, HostelAllocationError): return _error(exc)
        return jsonify({"error": "A valid bed_id is required"}), 400
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-occupancy/student/confirm", methods=["POST"])
def student_occupancy_confirm():
    try:
        vendor_id, person_id, actor, conn, error = _student_context()
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            bed_id = payload.get("bed_id")
            if not bed_id:
                raise HostelAllocationError("bed_id is required")
            result = confirm_bed_fcfs(conn, vendor_id, person_id, int(bed_id), actor)
            log_audit("hostel_student_fcfs_confirmed", {"person_id": person_id, "bed_id": int(bed_id), "academic_year": result.get("academic_year"), "queue_position": result.get("queue_position")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, **result})
        finally: conn.close()
    except (TypeError, ValueError) as exc:
        if isinstance(exc, HostelAllocationError): return _error(exc)
        return jsonify({"error": "A valid bed_id is required"}), 400
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-occupancy/student/history", methods=["GET"])
def student_occupancy_history():
    try:
        vendor_id, person_id, _actor, conn, error = _student_context()
        if error: return error
        try:
            return jsonify({"success": True, **get_student_history(conn, vendor_id, person_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


# ---------------------------------------------------------------------------
# TapInX Hostel Branch Configuration, Bulk Update & Year Promotion
# ---------------------------------------------------------------------------

def _hostel_admin_context(require_write=False):
    vendor_id, error = authenticate_vendor_access()
    if error:
        return None, None, error
    if not vendor_id:
        return None, None, (jsonify({"error": "Vendor context is required"}), 400)
    if require_write and str(getattr(g, "user_role", "")).lower() not in {"super_admin", "vendor_admin", "admin", "owner", "rector"}:
        return None, None, (jsonify({"error": "Administrator access is required"}), 403)
    conn = get_db_connection()
    return vendor_id, conn, None


@hostel_management_bp.route("/hostel-management/configured-branches", methods=["GET", "POST"])
def configured_branches_manage():
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=(request.method == "POST"))
        if error: return error
        try:
            if request.method == "GET":
                return jsonify({"success": True, "branches": list_branches(conn, vendor_id)})
            payload = request.get_json(silent=True) or {}
            branch = create_branch(conn, vendor_id, payload)
            log_audit("hostel_branch_created", {"branch_id": branch.get("id"), "name": branch.get("name"), "duration_years": branch.get("duration_years")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, "branch": branch, "branches": list_branches(conn, vendor_id)}), 201
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/configured-branches/<int:branch_id>", methods=["PUT", "DELETE"])
def configured_branch_mutate(branch_id):
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=True)
        if error: return error
        try:
            if request.method == "DELETE":
                delete_branch(conn, vendor_id, branch_id)
                log_audit("hostel_branch_deleted", {"branch_id": branch_id}, target_vendor_id=vendor_id)
                return jsonify({"success": True, "branches": list_branches(conn, vendor_id)})
            branch = update_branch(conn, vendor_id, branch_id, request.get_json(silent=True) or {})
            log_audit("hostel_branch_updated", {"branch_id": branch_id, "name": branch.get("name"), "duration_years": branch.get("duration_years")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, "branch": branch, "branches": list_branches(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/students/bulk-update", methods=["POST"])
def students_bulk_update_branch_year():
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=True)
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            result = bulk_update_students_branch_year(
                conn,
                vendor_id,
                payload.get("person_ids") or [],
                branch=payload.get("branch"),
                academic_year=payload.get("academic_year"),
            )
            log_audit("hostel_students_bulk_updated", {"count": result["updated_count"], "branch": payload.get("branch"), "academic_year": payload.get("academic_year")}, target_vendor_id=vendor_id)
            return jsonify({"success": True, **result})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/promotions/preview", methods=["POST"])
def promotions_preview_route():
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=True)
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            preview = preview_promotion(conn, vendor_id, payload.get("academic_cycle"), branch=payload.get("branch"))
            return jsonify({"success": True, **preview})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/promotions/execute", methods=["POST"])
def promotions_execute_route():
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=True)
        if error: return error
        try:
            payload = request.get_json(silent=True) or {}
            result = execute_promotion(
                conn,
                vendor_id,
                payload.get("academic_cycle"),
                branch=payload.get("branch"),
                actor=getattr(g, "username", "admin"),
                notes=payload.get("notes"),
            )
            log_audit("hostel_year_promotion_executed", result, target_vendor_id=vendor_id)
            return jsonify({"success": True, **result, "batches": list_promotion_batches(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/promotions/history", methods=["GET"])
def promotions_history_route():
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=False)
        if error: return error
        try:
            return jsonify({"success": True, "batches": list_promotion_batches(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)


@hostel_management_bp.route("/hostel-management/promotions/<int:batch_id>/undo", methods=["POST"])
def promotions_undo_route(batch_id):
    try:
        vendor_id, conn, error = _hostel_admin_context(require_write=True)
        if error: return error
        try:
            result = undo_promotion_batch(conn, vendor_id, batch_id, actor=getattr(g, "username", "admin"))
            log_audit("hostel_year_promotion_reverted", result, target_vendor_id=vendor_id)
            return jsonify({"success": True, **result, "batches": list_promotion_batches(conn, vendor_id)})
        finally: conn.close()
    except Exception as exc: return _error(exc)
