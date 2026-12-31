from flask import Blueprint, request, jsonify, send_file, send_from_directory, g
import logging
logger = logging.getLogger(__name__)
import sqlite3
import json
import base64
import os
import io
import time
import re
from datetime import datetime, date, timedelta
from services.auth_service import authenticate_vendor_access, extract_token, verify_password, verify_token, is_valid_login_email, normalize_login_email
from utils import (
    parse_db_date, parse_db_datetime, cache_get, cache_set,
    cache_delete_vendor_prefix, get_db_connection, vendor_has_feature,
)
from services.person_scope_service import (
    apply_class_mapping,
    class_id_for,
    class_scope_matches,
    is_school_hostel,
    parse_custom_data,
    person_type_for,
    vendor_vertical,
)
from services.timetable_service import json_list, remove_activity, remove_activities_for_shift, remove_shift
from services.payroll_service import (
    set_vendor_statutory_flags,
    validate_gratuity_threshold,
    validate_statutory_percentage,
)
from services.salary_version_service import (
    apply_salary_updates,
    issue_reauth_token,
)
from services.attendance_action_mode_service import (
    latest_action_mode_record,
    record_action_mode_change,
    utc_now_naive,
)
from services.hostel_evening_store import save_schedule, schedule_at
from services.academic_lifecycle_service import (
    AcademicLifecycleError,
    ensure_academic_class,
    update_academic_class_configuration,
    validate_enrollment_scope,
)

# Mock Auth Decorators
def vendor_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        vendor_id, err = authenticate_vendor_access()
        if err: return err
        request.vendor_id = vendor_id
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        _vendor_id, error = authenticate_vendor_access()
        if error:
            return error
        if g.user_role not in ['super_admin', 'vendor_admin', 'admin', 'owner']:
            return jsonify({"error": "Admin access required"}), 403
        return f(*args, **kwargs)
    return decorated

def track_metrics(endpoint_name):
    def decorator(f):
        from functools import wraps
        @wraps(f)
        def decorated(*inner_args, **inner_kwargs):
            return f(*inner_args, **inner_kwargs)
        return decorated
    return decorator
    
def rate_limit(*args, **kwargs):
    def decorator(f):
        from functools import wraps
        @wraps(f)
        def decorated(*inner_args, **inner_kwargs):
            return f(*inner_args, **inner_kwargs)
        return decorated
    return decorator
    
from utils import require_feature

vendor_bp = Blueprint('vendor_bp', __name__)


@vendor_bp.route('/hostel-evening/config', methods=['GET', 'PUT'])
def hostel_evening_config():
    from datetime import timezone
    from utils import log_audit

    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if not vendor_id:
        return jsonify({'error': 'Vendor context is required'}), 400
    if g.user_role not in {'super_admin', 'vendor_admin', 'admin', 'owner'}:
        return jsonify({'error': 'Vendor administrator access is required'}), 403
    if not vendor_has_feature(vendor_id, 'hostel_evening_attendance'):
        return jsonify({'error': 'Evening hostel attendance is not enabled'}), 403
    if request.method == 'PUT':
        if g.user_role not in {'super_admin', 'vendor_admin', 'admin', 'owner'} or request.headers.get('X-Leave-Staff-Token'):
            return jsonify({'error': 'Vendor administrator access is required'}), 403
    now = datetime.now(timezone.utc)
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT vertical FROM vendors WHERE id = ?', (vendor_id,))
        vendor = cursor.fetchone()
        if not vendor or str(vendor[0] or '').strip().lower() != 'hostel':
            return jsonify({'error': 'Evening attendance is available for hostels only'}), 403
        if request.method == 'PUT':
            payload = request.get_json(silent=True) or {}
            before = schedule_at(cursor, vendor_id, now)
            try:
                save_schedule(cursor, vendor_id, payload.get('enabled'), payload.get('start_time'),
                              payload.get('end_time'), payload.get('timezone'), g.username, now)
            except ValueError as exc:
                conn.rollback()
                return jsonify({'error': str(exc)}), 400
            conn.commit()
            log_audit('hostel_evening_schedule_updated', {'before': before, 'after': payload}, target_vendor_id=vendor_id, actor=g.username)
        current = schedule_at(cursor, vendor_id, now)
        if current and isinstance(current.get('effective_from_utc'), datetime):
            current['effective_from_utc'] = current['effective_from_utc'].isoformat() + 'Z'
        if request.method == 'PUT' and current:
            try:
                from app import socketio
                if socketio:
                    socketio.emit('hostel_evening_config_updated', {
                        'vendor_id': vendor_id,
                        'enabled': bool(current.get('enabled')),
                        'start_time': str(current.get('start_time') or ''),
                        'end_time': str(current.get('end_time') or ''),
                        'timezone': str(current.get('timezone') or ''),
                        'effective_from_utc': current.get('effective_from_utc'),
                    }, room=f"vendor_{vendor_id}")
            except Exception:
                logger.debug("Unable to broadcast hostel_evening_config_updated", exc_info=True)
        return jsonify({'config': current, 'server_time_utc': now.isoformat()})
    finally:
        conn.close()


@vendor_bp.route('/hostel-evening/summary', methods=['GET'])
def hostel_evening_summary():
    from datetime import date, timedelta, timezone
    from services.hostel_evening_window import evening_round_date
    from zoneinfo import ZoneInfo
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in {'super_admin', 'vendor_admin', 'admin', 'owner'}:
        return jsonify({'error': 'Vendor administrator access is required'}), 403
    if not vendor_id or not vendor_has_feature(vendor_id, 'hostel_evening_attendance'):
        return jsonify({'error': 'Evening hostel attendance is not enabled'}), 403
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT vertical FROM vendors WHERE id = ?', (vendor_id,))
        vendor = cursor.fetchone()
        if not vendor or str(vendor[0] or '').strip().lower() != 'hostel':
            return jsonify({'error': 'Evening attendance is available for hostels only'}), 403
        now = datetime.now(timezone.utc)
        config = schedule_at(cursor, vendor_id, now)
        if not config or not config.get('enabled'):
            return jsonify({'enabled': False, 'round_date': None, 'total': 0,
                            'verified': 0, 'inside': 0, 'on_leave': 0, 'not_verified': 0,
                            'days': [], 'residents_by_id': {}})
        local_day = now.astimezone(ZoneInfo(config['timezone'])).date()
        active_round = evening_round_date(now, config['start_time'], config['end_time'], config['timezone'])
        round_day = active_round or local_day

        def _parse_day(raw, fallback):
            try:
                return date.fromisoformat(str(raw or '').strip()[:10])
            except ValueError:
                return fallback

        start_day = _parse_day(request.args.get('start_date'), round_day)
        end_day = _parse_day(request.args.get('end_date'), start_day)
        if end_day < start_day:
            start_day, end_day = end_day, start_day
        if (end_day - start_day).days > 30:
            start_day = end_day - timedelta(days=30)

        cursor.execute("""SELECT f.id, f.student_status, f.login_enabled, f.hostel_status,
                                 f.name, f.department, f.face_image, a.status
                          FROM faces f LEFT JOIN (
                            SELECT person_id, status, ROW_NUMBER() OVER (
                              PARTITION BY person_id ORDER BY timestamp DESC, id DESC
                            ) AS rn FROM attendance WHERE vendor_id = ?
                              AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'
                          ) a ON a.person_id = f.id AND a.rn = 1
                          WHERE f.vendor_id = ?""", (vendor_id, vendor_id))
        rows = cursor.fetchall() or []
        from services.student_lifecycle_service import is_active_student
        active_rows = [r for r in rows if is_active_student(r[1], r[2])]
        active_ids = [int(r[0]) for r in active_rows]
        active_id_set = set(active_ids)
        current_inside_ids = {int(r[0]) for r in active_rows if str(r[7] or '').upper() == 'CHECK_IN'}
        residents_by_id = {
            str(int(r[0])): {
                'id': int(r[0]),
                'name': r[4] or 'Resident',
                'department': r[5] or '',
                'face_image': r[6] or '',
            }
            for r in active_rows
        }

        cursor.execute("""SELECT person_id, round_date FROM hostel_evening_verifications
                          WHERE vendor_id = ? AND round_date >= ? AND round_date <= ?""",
                       (vendor_id, start_day.isoformat(), end_day.isoformat()))
        verified_by_day = {}
        for pid, rdate in cursor.fetchall() or []:
            if pid is None or int(pid) not in active_id_set:
                continue
            rkey = str(rdate)[:10]
            verified_by_day.setdefault(rkey, set()).add(int(pid))

        cursor.execute("""SELECT student_id, start_date, end_date FROM leave_requests
                          WHERE vendor_id = ? AND LOWER(TRIM(COALESCE(final_status, ''))) = 'approved'
                            AND start_date <= ? AND end_date >= ?""",
                       (vendor_id, end_day.isoformat(), start_day.isoformat()))
        leave_rows = []
        for sid, sdate, edate in cursor.fetchall() or []:
            if sid is None or int(sid) not in active_id_set:
                continue
            leave_rows.append((int(sid), str(sdate)[:10], str(edate)[:10]))

        # For historical days, inspect latest status up to end of that day.
        cursor.execute("""SELECT person_id, status, timestamp FROM attendance
                          WHERE vendor_id = ? AND person_id IS NOT NULL
                            AND UPPER(COALESCE(status, '')) <> 'CHECK_OUT_SUPERSEDED'
                            AND timestamp <= ?
                          ORDER BY timestamp ASC, id ASC""",
                       (vendor_id, f"{end_day.isoformat()} 23:59:59"))
        attendance_events = [
            (int(r[0]), str(r[1] or '').upper(), str(r[2] or '')[:10])
            for r in (cursor.fetchall() or [])
            if r[0] is not None and int(r[0]) in active_id_set
        ]

        days = []
        cursor_day = end_day
        while cursor_day >= start_day:
            day_str = cursor_day.isoformat()
            day_verified = verified_by_day.get(day_str, set())
            day_leave = {sid for sid, sd, ed in leave_rows if sd <= day_str <= ed}
            if cursor_day == round_day:
                day_inside = current_inside_ids
            else:
                latest_for_day = {}
                for pid, st, ts_day in attendance_events:
                    if ts_day <= day_str:
                        latest_for_day[pid] = st
                day_inside = {pid for pid, st in latest_for_day.items() if st == 'CHECK_IN'}
            day_not_verified = [pid for pid in active_ids if pid not in day_verified and pid not in day_leave]
            eligible = max(0, len(active_ids) - len(day_leave))
            days.append({
                'round_date': day_str,
                'active_now': bool(active_round is not None and cursor_day == round_day),
                'total': len(active_ids),
                'verified': min(len(day_verified), eligible),
                'inside': len(day_inside),
                'on_leave': len(day_leave),
                'not_verified': len(day_not_verified),
                'verified_ids': sorted(day_verified),
                'inside_ids': sorted(day_inside),
                'on_leave_ids': sorted(day_leave),
                'not_verified_ids': day_not_verified,
            })
            cursor_day -= timedelta(days=1)

        primary = days[0] if days else {
            'round_date': round_day.isoformat(), 'active_now': active_round is not None,
            'total': len(active_ids), 'verified': 0, 'inside': len(current_inside_ids),
            'on_leave': 0, 'not_verified': len(active_ids),
        }
        return jsonify({
            'enabled': True,
            'round_date': primary['round_date'],
            'active_now': primary['active_now'],
            'start_time': config['start_time'], 'end_time': config['end_time'],
            'timezone': config['timezone'],
            'total': primary['total'],
            'verified': primary['verified'],
            'inside': primary['inside'],
            'on_leave': primary['on_leave'],
            'not_verified': primary['not_verified'],
            'days': days,
            'residents_by_id': residents_by_id,
            'server_time_utc': now.isoformat(),
        })
    finally:
        conn.close()

TIMETABLE_MANAGER_ROLES = {'super_admin', 'vendor_admin', 'admin', 'owner'}


def _verify_current_web_password(cursor, supplied_password):
    """Verify a destructive action against the active web-login identity."""
    if not supplied_password:
        return "Your current web-login password is required", 400
    token = extract_token(request.headers.get('Authorization')) or request.cookies.get('token')
    claims = verify_token(token) if token else None
    if not claims or claims.get('platform') != 'web' or claims.get('username') != getattr(g, 'username', None):
        return "A valid web-login session is required", 403
    cursor.execute("SELECT password FROM system_users WHERE username = ?", (claims['username'],))
    row = cursor.fetchone()
    stored_password = row[0] if row else None
    if not verify_password(supplied_password, stored_password):
        # This is an authorization failure for one destructive action, not an
        # invalid session. Returning 401 would make the dashboard log the user
        # out through its global response interceptor.
        return "Incorrect password", 403
    return None

from utils import ALL_FEATURES, log_audit

@vendor_bp.route("/logo.png", methods=["GET"])
def get_logo_png():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logo_dir = os.path.join(base_dir, "logo")
    try:
        return send_from_directory(logo_dir, "logo.png")
    except Exception:
        return jsonify({"error": "Logo not found"}), 404


@vendor_bp.route("/mobile/device-slots", methods=["GET"])
def mobile_list_slots():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    try:
        conn = get_db_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS vendor_device_slots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_id INTEGER,
                slot_name TEXT,
                assigned_device_id TEXT,
                assigned_at DATETIME,
                UNIQUE(vendor_id, slot_name)
            )
        """)
        c.execute("SELECT slot_name FROM vendor_device_slots WHERE vendor_id = ? AND (assigned_device_id IS NULL OR assigned_device_id = '') ORDER BY id ASC", (vendor_id,))
        rows = [r[0] if not hasattr(r, 'keys') else r['slot_name'] for r in (c.fetchall() or [])]
        conn.close()
        return jsonify({"slots": rows})
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/mobile/device-info", methods=["GET"])
def mobile_device_info():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    try:
        conn = get_db_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        # Resolve current device_id from token
        auth_header = request.headers.get('Authorization')
        token = extract_token(auth_header)
        device_id = None
        if token:
            c.execute("SELECT device_id FROM active_sessions WHERE token = ? LIMIT 1", (token,))
            row = c.fetchone()
            if row:
                try:
                    device_id = row['device_id']
                except Exception:
                    device_id = row[0]
        device_name = None
        if device_id:
            c.execute("SELECT device_name FROM vendor_devices WHERE vendor_id = ? AND device_id = ? LIMIT 1", (vendor_id, device_id))
            r = c.fetchone()
            if r:
                try:
                    device_name = r['device_name']
                except Exception:
                    device_name = r[0]
        conn.close()
        return jsonify({"device_id": device_id, "device_name": device_name})
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/vendor/device-health", methods=["GET"])
@vendor_required
def vendor_device_health():
    """Return persistent device health for the authenticated vendor.

    Unlike the live-stream endpoint, registered mobile devices remain visible
    after their latest video frame expires or the API process restarts.
    """
    from app import get_db_connection

    vendor_id = request.vendor_id
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("""
            SELECT device_id, device_name, registered_at, last_login_at,
                   last_active_at, battery_level
            FROM vendor_devices
            WHERE vendor_id = ?
            ORDER BY last_active_at DESC, registered_at DESC
        """, (vendor_id,))
        devices = []
        for raw in c.fetchall() or []:
            row = dict(raw) if hasattr(raw, "keys") else dict(zip(
                ("device_id", "device_name", "registered_at", "last_login_at", "last_active_at", "battery_level"), raw
            ))
            last_active = parse_db_datetime(row.get("last_active_at") or row.get("last_login_at"))
            comparison_now = datetime.now(last_active.tzinfo) if last_active and last_active.tzinfo else datetime.now()
            age_seconds = (comparison_now - last_active).total_seconds() if last_active else None
            devices.append({
                "device_id": row.get("device_id"),
                "device_name": row.get("device_name") or f"Device {row.get('device_id')}",
                "registered_at": str(row.get("registered_at") or ""),
                "last_seen": last_active.isoformat() if last_active else None,
                "battery_level": row.get("battery_level"),
                "online": bool(age_seconds is not None and 0 <= age_seconds < 300),
            })
        return jsonify({"devices": devices})
    finally:
        conn.close()


@vendor_bp.route("/mobile/assign-slot", methods=["POST"])
def mobile_assign_slot():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    data = request.json or {}
    device_id = str(data.get("device_id") or "").strip()
    slot_name = str(data.get("slot_name") or "").strip()
    if not device_id or not slot_name:
        return jsonify({"error": "device_id and slot_name required"}), 400
    try:
        conn = get_db_connection()
        c = conn.cursor()
        # Ensure slot exists
        c.execute("SELECT id, assigned_device_id FROM vendor_device_slots WHERE vendor_id = ? AND slot_name = ? LIMIT 1", (vendor_id, slot_name))
        row = c.fetchone()
        if not row:
            conn.close()
            return jsonify({"error": "Slot not found"}), 404
        current_assigned = None
        try:
            current_assigned = row['assigned_device_id']
        except Exception:
            current_assigned = row[1]
        # If assigned to another device, block
        if current_assigned and current_assigned != device_id:
            conn.close()
            return jsonify({"error": "Slot already assigned"}), 409
        # Clear any previous assignment for this device on other slots (reassignment)
        try:
            c.execute("UPDATE vendor_device_slots SET assigned_device_id = NULL, assigned_at = NULL WHERE vendor_id = ? AND assigned_device_id = ? AND slot_name != ?", (vendor_id, device_id, slot_name))
        except Exception:
            pass
        # Assign target slot to this device
        now = datetime.now()
        c.execute("UPDATE vendor_device_slots SET assigned_device_id = ?, assigned_at = ? WHERE vendor_id = ? AND slot_name = ?", (device_id, now, vendor_id, slot_name))
        # Upsert vendor_devices and sync friendly name
        try:
            # Our PostgresCursorWrapper translates INSERT OR IGNORE to ON CONFLICT DO NOTHING
            c.execute("INSERT OR IGNORE INTO vendor_devices (vendor_id, device_id, device_name, registered_at, last_login_at) VALUES (?, ?, ?, ?, ?)", (vendor_id, device_id, slot_name, now, now))
            c.execute("UPDATE vendor_devices SET device_name = ?, last_login_at = ? WHERE vendor_id = ? AND device_id = ?", (slot_name, now, vendor_id, device_id))
        except Exception as e:
            logger.error(f"Error upserting vendor_device in assign_slot: {e}")
        conn.commit()
        try:
            ev = {"vendor_id": vendor_id, "device_id": device_id, "device_name": slot_name}
            socketio.emit("device_name_updated", ev, room=f"vendor_{vendor_id}")
        except Exception:
            pass
        conn.close()
        return jsonify({"status": "success"})
    except Exception as e:
        try:
            conn.rollback()
            conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500

# --- Company & Timetable Endpoints ---


@vendor_bp.route("/vendor/subscription", methods=["GET"])
def get_vendor_subscription():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    
    if not vendor_id:
         return jsonify({"error": "No vendor context"}), 400

    cache_key = f"vendor:{vendor_id}:subscription"
    cached = cache_get(cache_key)
    if cached:
        return jsonify(cached)

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    c.execute("""
        SELECT s.*, v.company_name, v.status as vendor_status 
        FROM subscriptions s 
        JOIN vendors v ON s.vendor_id = v.id 
        WHERE s.vendor_id = ?
    """, (vendor_id,))
    
    sub = c.fetchone()
    
    if not sub:
        conn.close()
        return jsonify({"error": "No subscription found"}), 404
        
    sub_dict = dict(sub)

    try:
        today = date.today().isoformat()
        c.execute("UPDATE invoices SET status = 'overdue' WHERE vendor_id = ? AND status = 'generated' AND due_date < ?", (vendor_id, today))
        conn.commit()
    except Exception:
        pass

    invoices = []
    try:
        c.execute("SELECT * FROM invoices WHERE vendor_id = ? ORDER BY invoice_date DESC", (vendor_id,))
        invoices = [dict(row) for row in c.fetchall()]
    except Exception:
        invoices = []
        
    conn.close()
    
    # Calculate days left
    days_left = 0
    if sub_dict and sub_dict['end_date']:
            # Robust parsing (handle PG objects vs SQLite strings)
            end_date = parse_db_date(sub_dict['end_date'])
            if end_date:
                # The original code calculated days_left here, let's re-add that logic
                days_left = (end_date - date.today()).days
                # The instruction snippet included these lines, but they don't seem to be used later in the provided context.
                # features = json.loads(sub_dict['features']) if sub_dict['features'] else []
                # is_expired = date.today() > end_date
            else:
                days_left = 0 # If end_date parsing fails, default to 0
    sub_dict['days_left'] = days_left

    try:
        feats = sub_dict.get('features')
        if isinstance(feats, str):
            sub_dict['features'] = json.loads(feats) if feats.strip() else []
        elif feats is None:
            sub_dict['features'] = []
    except Exception:
        sub_dict['features'] = []
    sub_dict['invoices'] = invoices

    try:
        max_web = int(sub_dict.get("max_web_sessions") or 0)
        if max_web < 1:
            sub_dict["max_web_sessions"] = 1
    except Exception:
        sub_dict["max_web_sessions"] = 1
    
    cache_set(cache_key, sub_dict, 3600) # 1 hour cache for subscription
    return jsonify(sub_dict)


@vendor_bp.route("/companies", methods=["GET"])
def get_companies():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if not vendor_id:
        auth_header = request.headers.get('Authorization')
        token = extract_token(auth_header) if auth_header else None
        data = verify_token(token) if token else None
        if data and data.get("role") == "super_admin":
            return jsonify({"error": "Vendor Context Required"}), 400

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    query = "SELECT id, name FROM companies"
    params = []
    
    if vendor_id:
        query += " WHERE vendor_id = ?"
        params.append(vendor_id)
        
    c.execute(query, params)
    companies = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify({"companies": companies})


@vendor_bp.route("/companies", methods=["POST"])
def create_company():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if g.user_role not in TIMETABLE_MANAGER_ROLES:
        return jsonify({"error": "Admin or owner access is required"}), 403

    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400
    
    data = request.json
    person_id = data.get("id") or data.get("person_id")
    name = data.get("name")
    if not name:
        return jsonify({"error": "Name is required"}), 400
        
    try:
        conn = get_db_connection()
        c = conn.cursor()
        
        # Check if vendor already has a company
        if vendor_id:
            c.execute("SELECT id FROM companies WHERE vendor_id = ?", (vendor_id,))
            if c.fetchone():
                conn.close()
                return jsonify({"error": "Vendor already has a company"}), 400
        
        c.execute("INSERT INTO companies (name, shifts, draft_timetable, live_timetable, vendor_id) VALUES (?, ?, ?, ?, ?)", 
                  (name, '[]', '[]', '[]', vendor_id))
        conn.commit()
        company_id = c.lastrowid
        conn.close()
        return jsonify({"success": True, "id": company_id, "name": name})
    except sqlite3.IntegrityError:
        return jsonify({"error": "Company already exists"}), 409
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/companies/<int:company_id>", methods=["PUT"])
def update_company_settings(company_id):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if g.user_role not in TIMETABLE_MANAGER_ROLES:
        return jsonify({"error": "Admin or owner access is required"}), 403

    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    previous_shifts = None
    shift_assignment_person_ids = []
    
    # Verify Ownership
    if vendor_id:
        c.execute("SELECT vendor_id, shifts FROM companies WHERE id = ?", (company_id,))
        row = c.fetchone()
        if not row or (row[0] and row[0] != vendor_id):
             conn.close()
             return jsonify({"error": "Access Denied"}), 403
        previous_shifts = row[1]

    data = request.json
    shifts = data.get("shifts") 
    working_hours = data.get("working_hours")

    if shifts is not None:
        # Check Feature 'shifts' if we are updating shifts
        if vendor_id:
            # Re-check feature manually because this endpoint updates multiple things
            conn_check = get_db_connection()
            c_check = conn_check.cursor()
            c_check.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
            sub_row = c_check.fetchone()
            conn_check.close()
            
            has_shifts = False
            if sub_row and sub_row[0]:
                try:
                    features_str = sub_row[0]
                    feats = json.loads(features_str) if features_str else []
                    if "shifts" in feats:
                        has_shifts = True
                except (json.JSONDecodeError, ValueError):
                    pass
            
            if not has_shifts:
                conn.close()
                return jsonify({"error": "Feature 'shifts' is not enabled for your plan."}), 403

        shift_items = shifts if isinstance(shifts, list) else json_list(shifts)
        shifts = json.dumps(shift_items)
        c.execute("UPDATE companies SET shifts = ? WHERE id = ?", (shifts, company_id))
        from services.attendance_shift_service import synchronize_shift_assignments
        shift_assignment_person_ids = synchronize_shift_assignments(
            c,
            vendor_id,
            shift_items,
            previous_shifts=previous_shifts,
        )
    
    if working_hours is not None:
        c.execute("UPDATE companies SET working_hours = ? WHERE id = ?", (working_hours, company_id))

    conn.commit()
    cache_delete_vendor_prefix(vendor_id)
    conn.close()
    if shifts is not None:
        try:
            from app import socketio
            socketio.emit(
                'timetable_updated',
                {'vendor_id': vendor_id, 'company_id': company_id, 'kind': 'shifts_updated'},
                room=f"vendor_{vendor_id}",
            )
            if shift_assignment_person_ids:
                socketio.emit(
                    'persons_updated',
                    {
                        'vendor_id': vendor_id,
                        'action': 'shift_assignment',
                        'person_ids': [str(person_id) for person_id in shift_assignment_person_ids],
                    },
                    room=f"vendor_{vendor_id}",
                )
        except Exception:
            pass
        if shift_assignment_person_ids:
            try:
                from notifications import send_face_sync_fcm
                send_face_sync_fcm(vendor_id, "sync")
            except Exception:
                pass
    return jsonify({"success": True})


@vendor_bp.route("/companies/<int:company_id>", methods=["GET"])
def get_company_details(company_id):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    c.execute("SELECT * FROM companies WHERE id = ?", (company_id,))
    row = c.fetchone()
    
    if not row:
        conn.close()
        return jsonify({"error": "Company not found"}), 404
        
    # Verify Ownership
    if vendor_id and row['vendor_id'] and row['vendor_id'] != vendor_id:
        conn.close()
        return jsonify({"error": "Access Denied"}), 403
        
    conn.close()
    
    data = dict(row)
    for key in ['shifts', 'draft_timetable', 'live_timetable']:
        if data.get(key):
            try:
                data[key] = json.loads(data[key])
            except (json.JSONDecodeError, ValueError):
                data[key] = []
    return jsonify(data)


@vendor_bp.route("/companies/<int:company_id>/draft", methods=["PUT"])
@require_feature("add_shift")
def update_draft_timetable(company_id):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if g.user_role not in TIMETABLE_MANAGER_ROLES:
        return jsonify({"error": "Admin or owner access is required"}), 403

    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    
    # Verify Ownership
    if vendor_id:
        c.execute("SELECT vendor_id FROM companies WHERE id = ?", (company_id,))
        row = c.fetchone()
        if not row or (row[0] and row[0] != vendor_id):
             conn.close()
             return jsonify({"error": "Access Denied"}), 403

    data = request.json
    draft_timetable = data.get("draft_timetable") # Expecting JSON string or object
    if draft_timetable is None:
        conn.close()
        return jsonify({"error": "draft_timetable is required"}), 400

    if isinstance(draft_timetable, list):
        draft_timetable = json.dumps(draft_timetable)

    c.execute("""UPDATE companies 
                 SET draft_timetable = ?, last_modified_by = ?, last_modified_at = ? 
                 WHERE id = ?""", 
              (draft_timetable, g.username, datetime.now(), company_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@vendor_bp.route("/companies/<int:company_id>/publish", methods=["POST"])
@require_feature("add_shift")
def publish_timetable(company_id):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if g.user_role not in TIMETABLE_MANAGER_ROLES:
        return jsonify({"error": "Admin or owner access is required"}), 403

    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    
    # Verify Ownership
    if vendor_id:
        c.execute("SELECT vendor_id FROM companies WHERE id = ?", (company_id,))
        row = c.fetchone()
        if not row or (row[0] and row[0] != vendor_id):
             conn.close()
             return jsonify({"error": "Access Denied"}), 403

    # Copy draft to live
    c.execute("""UPDATE companies 
                 SET live_timetable = draft_timetable, published_by = ?, published_at = ? 
                 WHERE id = ?""", 
              (g.username, datetime.now(), company_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@vendor_bp.route("/companies/<int:company_id>/shifts/<shift_id>", methods=["DELETE"])
@require_feature("add_shift")
def delete_company_shift(company_id, shift_id):
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in TIMETABLE_MANAGER_ROLES:
        return jsonify({"error": "Admin or owner access is required"}), 403

    data = request.get_json(silent=True) or {}
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute(
            "SELECT shifts, draft_timetable, live_timetable FROM companies WHERE id = ? AND vendor_id = ?",
            (company_id, vendor_id),
        )
        company = c.fetchone()
        if not company:
            return jsonify({"error": "Company not found"}), 404
        password_error = _verify_current_web_password(c, data.get("password"))
        if password_error:
            return jsonify({"error": password_error[0]}), password_error[1]

        existing_shifts = json_list(company[0])
        deleted_shift = next(
            (item for item in existing_shifts if str(item.get("id")) == str(shift_id)),
            None,
        )
        updated_shifts, updated_activities = remove_shift(company[0], company[1], shift_id)
        if updated_shifts is None:
            return jsonify({"error": "Shift not found"}), 404
        updated_live_activities = remove_activities_for_shift(company[2], shift_id)
        deleted_draft_count = len(json_list(company[1])) - len(updated_activities)
        deleted_live_count = len(json_list(company[2])) - len(updated_live_activities)
        c.execute(
            """UPDATE companies
               SET shifts = ?, draft_timetable = ?, live_timetable = ?,
                   last_modified_by = ?, last_modified_at = ?
               WHERE id = ? AND vendor_id = ?""",
            (json.dumps(updated_shifts), json.dumps(updated_activities),
             json.dumps(updated_live_activities), g.username, datetime.now(),
             company_id, vendor_id),
        )
        shift_assignment_person_ids = []
        if deleted_shift:
            c.execute(
                "SELECT id FROM faces WHERE vendor_id = ? AND (shift = ? OR shift = ?)",
                (vendor_id, str(deleted_shift.get("name") or ""), str(shift_id)),
            )
            shift_assignment_person_ids = [int(row[0]) for row in (c.fetchall() or [])]
            c.execute(
                "UPDATE faces SET shift = '' WHERE vendor_id = ? AND (shift = ? OR shift = ?)",
                (vendor_id, str(deleted_shift.get("name") or ""), str(shift_id)),
            )
        from services.attendance_shift_service import synchronize_shift_assignments
        shift_assignment_person_ids = sorted(set(shift_assignment_person_ids) | set(
            synchronize_shift_assignments(
                c,
                vendor_id,
                updated_shifts,
                previous_shifts=company[0],
            )
        ))
        conn.commit()
        cache_delete_vendor_prefix(vendor_id)
        log_audit(
            "timetable_shift_delete",
            {
                "company_id": company_id,
                "shift_id": shift_id,
                "deleted_draft_activities": deleted_draft_count,
                "deleted_live_activities": deleted_live_count,
            },
            target_vendor_id=vendor_id,
            actor=g.username,
        )
        try:
            from app import socketio
            socketio.emit(
                'timetable_updated',
                {'vendor_id': vendor_id, 'company_id': company_id, 'kind': 'shift_deleted'},
                room=f"vendor_{vendor_id}",
            )
            if shift_assignment_person_ids:
                socketio.emit(
                    'persons_updated',
                    {
                        'vendor_id': vendor_id,
                        'action': 'shift_assignment',
                        'person_ids': [str(person_id) for person_id in shift_assignment_person_ids],
                    },
                    room=f"vendor_{vendor_id}",
                )
        except Exception:
            pass
        if shift_assignment_person_ids:
            try:
                from notifications import send_face_sync_fcm
                send_face_sync_fcm(vendor_id, "sync")
            except Exception:
                pass
        return jsonify({
            "success": True,
            "shifts": updated_shifts,
            "draft_timetable": updated_activities,
            "live_timetable": updated_live_activities,
            "deleted_activities": deleted_draft_count,
        })
    except Exception as exc:
        conn.rollback()
        return jsonify({"error": str(exc)}), 500
    finally:
        conn.close()


@vendor_bp.route("/companies/<int:company_id>/activities/<activity_id>", methods=["DELETE"])
@require_feature("add_shift")
def delete_company_activity(company_id, activity_id):
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in TIMETABLE_MANAGER_ROLES:
        return jsonify({"error": "Admin or owner access is required"}), 403

    data = request.get_json(silent=True) or {}
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute(
            "SELECT draft_timetable FROM companies WHERE id = ? AND vendor_id = ?",
            (company_id, vendor_id),
        )
        company = c.fetchone()
        if not company:
            return jsonify({"error": "Company not found"}), 404
        password_error = _verify_current_web_password(c, data.get("password"))
        if password_error:
            return jsonify({"error": password_error[0]}), password_error[1]

        updated_activities = remove_activity(company[0], activity_id)
        if updated_activities is None:
            return jsonify({"error": "Activity not found"}), 404
        c.execute(
            """UPDATE companies
               SET draft_timetable = ?, last_modified_by = ?, last_modified_at = ?
               WHERE id = ? AND vendor_id = ?""",
            (json.dumps(updated_activities), g.username, datetime.now(), company_id, vendor_id),
        )
        conn.commit()
        cache_delete_vendor_prefix(vendor_id)
        log_audit(
            "timetable_activity_delete",
            {"company_id": company_id, "activity_id": activity_id},
            target_vendor_id=vendor_id,
            actor=g.username,
        )
        try:
            from app import socketio
            socketio.emit(
                'timetable_updated',
                {'vendor_id': vendor_id, 'company_id': company_id, 'kind': 'activity_deleted'},
                room=f"vendor_{vendor_id}",
            )
        except Exception:
            pass
        return jsonify({"success": True, "draft_timetable": updated_activities})
    except Exception as exc:
        conn.rollback()
        return jsonify({"error": str(exc)}), 500
    finally:
        conn.close()


@vendor_bp.route("/classes", methods=["GET"])
@require_feature("classes", "bulk_image_attendance", "lecture_wise_reports")
def list_classes():
    from app import get_db_connection, socketio, is_testing
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if str(getattr(g, "user_role", "") or "").lower() in {"user", "student"}:
        return jsonify({"error": "Student accounts can access only their own attendance"}), 403
    try:
        conn = get_db_connection()
        c = conn.cursor()
        manager_roles = {'super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin', 'branch_admin'}
        include_archived = (
            request.args.get('include_archived', '').strip().lower() in {'1', 'true', 'yes'}
            and g.user_role in manager_roles
        )
        active_class_clause = "" if include_archived else (
            " AND (c.academic_session_id IS NULL OR c.status = 'ACTIVE')"
        )

        if g.user_role == 'faculty':
            from services.academic_access_service import list_faculty_assigned_classes
            items = list_faculty_assigned_classes(
                conn, vendor_id, g.username, include_archived=include_archived,
            )
            conn.close()
            return jsonify({"classes": items})

        if g.user_role == 'year_admin':
            from services.academic_access_service import ensure_academic_access_tables
            ensure_academic_access_tables(conn)
            c.execute("""SELECT DISTINCT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                                c.academic_session_id, c.program_id, c.year_of_study, c.semester, c.status,
                                s.code AS session_code, s.status AS session_status,
                                p.code AS program_code, p.name AS program_name
                         FROM classes c
                         JOIN academic_admin_scopes aas
                           ON aas.vendor_id = c.vendor_id AND aas.academic_session_id = c.academic_session_id
                          AND aas.year_of_study = c.year_of_study
                          AND (aas.program_id IS NULL OR aas.program_id = c.program_id)
                         LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
                         LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
                         WHERE c.vendor_id = ? AND LOWER(aas.username) = LOWER(?) AND aas.is_active = 1"""
                      + active_class_clause + " ORDER BY c.id DESC", (vendor_id, g.username))
            rows = c.fetchall() or []
            conn.close()
            items = []
            for r in rows:
                try:
                    mapped = json.loads(r[5]) if r[5] else []
                except (json.JSONDecodeError, ValueError):
                    mapped = []
                items.append({
                    "id": r[0], "class_year": r[1], "division": r[2], "branch": r[3], "label": r[4],
                    "mapped_subjects": mapped, "academic_session_id": r[6], "program_id": r[7],
                    "year_of_study": r[8], "semester": r[9], "status": r[10], "session_code": r[11],
                    "session_status": r[12], "program_code": r[13], "program_name": r[14],
                })
            return jsonify({"classes": items})

        if g.user_role == 'branch_admin':
            from services.academic_access_service import ensure_academic_access_tables
            ensure_academic_access_tables(conn)
            c.execute("""SELECT DISTINCT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                                c.academic_session_id, c.program_id, c.year_of_study, c.semester, c.status,
                                s.code AS session_code, s.status AS session_status,
                                p.code AS program_code, p.name AS program_name
                         FROM classes c JOIN academic_branch_admin_scopes bas
                           ON bas.vendor_id = c.vendor_id AND bas.academic_session_id = c.academic_session_id
                          AND bas.program_id = c.program_id
                         LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
                         LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
                         WHERE c.vendor_id = ? AND LOWER(bas.username) = LOWER(?) AND bas.is_active = 1"""
                      + active_class_clause + " ORDER BY c.id DESC", (vendor_id, g.username))
            rows = c.fetchall() or []
            conn.close()
            items = []
            for r in rows:
                try:
                    mapped = json.loads(r[5]) if r[5] else []
                except (json.JSONDecodeError, ValueError):
                    mapped = []
                items.append({
                    "id": r[0], "class_year": r[1], "division": r[2], "branch": r[3], "label": r[4],
                    "mapped_subjects": mapped, "academic_session_id": r[6], "program_id": r[7],
                    "year_of_study": r[8], "semester": r[9], "status": r[10], "session_code": r[11],
                    "session_status": r[12], "program_code": r[13], "program_name": r[14],
                })
            return jsonify({"classes": items})

        if not vendor_id:
            conn.close()
            return jsonify({"error": "Vendor Context Required"}), 400
        c.execute("""SELECT c.id, c.class_year, c.division, c.branch, c.label, c.mapped_subjects,
                            c.academic_session_id, c.program_id, c.year_of_study, c.semester, c.status,
                            s.code AS session_code, s.status AS session_status,
                            p.code AS program_code, p.name AS program_name
                     FROM classes c
                     LEFT JOIN academic_sessions s ON s.id = c.academic_session_id AND s.vendor_id = c.vendor_id
                     LEFT JOIN academic_programs p ON p.id = c.program_id AND p.vendor_id = c.vendor_id
                     WHERE c.vendor_id = ?""" + active_class_clause +
                  " ORDER BY c.created_at DESC", (vendor_id,))
        rows = c.fetchall() or []
        conn.close()
        items = []
        for r in rows:
            mapped_subjects_list = []
            try:
                mapped_subjects_list = json.loads(r[5]) if r[5] else []
            except (json.JSONDecodeError, ValueError):
                pass

            items.append({
                "id": r[0], "class_year": r[1], "division": r[2], "branch": r[3],
                "label": r[4], "mapped_subjects": mapped_subjects_list,
                "academic_session_id": r[6], "program_id": r[7], "year_of_study": r[8],
                "semester": r[9], "status": r[10], "session_code": r[11],
                "session_status": r[12], "program_code": r[13], "program_name": r[14],
            })
        return jsonify({"classes": items})
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/classes", methods=["POST"])
@require_feature("classes", "bulk_image_attendance")
def create_class():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in {'super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'}:
        return jsonify({"error": "Access Denied"}), 403
    data = request.get_json(silent=True) or {}
    try:
        conn = get_db_connection()
        c = conn.cursor()

        if data.get('academic_session_id') or data.get('academic_session') or data.get('program_id') or data.get('program_code'):
            if g.user_role == 'year_admin':
                from services.academic_access_service import ensure_academic_access_tables
                ensure_academic_access_tables(conn)
            scope = validate_enrollment_scope(conn, vendor_id, data)
            class_id = ensure_academic_class(conn, vendor_id, scope)
            if g.user_role == 'year_admin':
                from services.academic_access_service import class_in_year_admin_scope
                if not class_in_year_admin_scope(conn, vendor_id, g.username, class_id):
                    conn.rollback(); conn.close()
                    return jsonify({"error": "This class is outside your assigned academic year"}), 403
            if data.get('label'):
                c.execute(
                    "UPDATE classes SET label = ? WHERE id = ? AND vendor_id = ?",
                    (str(data.get('label')).strip()[:180], class_id, vendor_id),
                )
            conn.commit()
            conn.close()
            return jsonify({"ok": True, "id": class_id}), 201

        if g.user_role == 'year_admin':
            conn.close()
            return jsonify({"error": "Academic admins must create classes inside their assigned session and scope"}), 400
        class_year = str(data.get('class_year') or '').strip()
        division = str(data.get('division') or '').strip()
        branch = str(data.get('branch') or '').strip()
        if is_school_hostel(vendor_vertical(c, vendor_id)) and not class_year:
            conn.close()
            return jsonify({"error": "Class year is required"}), 400
        c.execute(
            """SELECT id FROM classes WHERE vendor_id = ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?)) LIMIT 1""",
            (vendor_id, class_year, division, branch),
        )
        if c.fetchone():
            conn.close()
            return jsonify({"error": "This class/section already exists"}), 409
        mapped_subjects_json = json.dumps(data.get('mapped_subjects') or [])
        
        c.execute("INSERT INTO classes (vendor_id, class_year, division, branch, label, mapped_subjects) VALUES (?, ?, ?, ?, ?, ?)",
                  (vendor_id, class_year, division, branch, str(data.get('label') or ''), mapped_subjects_json))
        conn.commit()
        new_id = c.lastrowid
        conn.close()
        return jsonify({"ok": True, "id": new_id})
    except AcademicLifecycleError as e:
        try:
            conn.rollback(); conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e), "code": e.code}), e.status
    except Exception as e:
        try:
            conn.rollback(); conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/classes/<int:cid>", methods=["PUT"])
@require_feature("classes", "bulk_image_attendance")
def update_class(cid: int):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in {'super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'}:
        return jsonify({"error": "Access Denied"}), 403
    data = request.get_json(silent=True) or {}
    try:
        conn = get_db_connection()
        c = conn.cursor()
        if 'mapped_subjects' in data:
            from services.academic_access_service import ensure_academic_access_tables
            ensure_academic_access_tables(conn)
            
        c.execute(
            "SELECT vendor_id, class_year, division, branch, academic_session_id, program_id, "
            "year_of_study, semester, label FROM classes WHERE id = ?",
            (cid,),
        )
        row = c.fetchone()
        if not row or (vendor_id and int(row[0]) != int(vendor_id)):
            conn.close()
            return jsonify({"error": "not found"}), 404
        if g.user_role == 'year_admin':
            from services.academic_access_service import class_in_year_admin_scope
            if not class_in_year_admin_scope(conn, vendor_id, g.username, cid):
                conn.close()
                return jsonify({"error": "This class is outside your assigned academic year"}), 403
            target_year = int(data.get('year_of_study') or row[6] or 0)
            c.execute(
                """SELECT 1 FROM academic_admin_scopes
                   WHERE vendor_id = ? AND LOWER(username) = LOWER(?)
                     AND academic_session_id = ? AND program_id = ?
                     AND year_of_study = ? AND is_active = 1 LIMIT 1""",
                (vendor_id, g.username, row[4], row[5], target_year),
            )
            if not c.fetchone():
                conn.close()
                return jsonify({"error": "A Year Admin cannot move a class outside the assigned academic year"}), 403
        old_year, old_division, old_branch = row[1], row[2], row[3]
        if row[4]:
            result = update_academic_class_configuration(
                conn, vendor_id, cid, data, g.username, commit=False, ensure_schema=False,
            )
            if 'mapped_subjects' in data:
                mapped_subjects = data.get('mapped_subjects') or []
                c.execute(
                    "UPDATE classes SET mapped_subjects = ? WHERE id = ? AND vendor_id = ?",
                    (json.dumps(mapped_subjects), cid, vendor_id),
                )
                from services.academic_access_service import sync_class_faculty_assignments
                sync_class_faculty_assignments(conn, vendor_id, cid, mapped_subjects, g.username)
            conn.commit()
            conn.close()
            cache_delete_vendor_prefix(vendor_id)
            if result["changed"]:
                log_audit(
                    "academic_class_configuration_updated",
                    {"class_id": cid, "affected_students": result["affected_students"]},
                    target_vendor_id=vendor_id,
                    module="academic",
                    before=result["before"],
                    after=result["after"],
                )
            return jsonify({
                "ok": True,
                "changed": result["changed"],
                "affected_students": result["affected_students"],
            })
        new_year = str(data.get('class_year', old_year) or '').strip()
        new_division = str(data.get('division', old_division) or '').strip()
        new_branch = str(data.get('branch', old_branch) or '').strip()
        if is_school_hostel(vendor_vertical(c, vendor_id)) and not new_year:
            conn.close()
            return jsonify({"error": "Class year is required"}), 400
        c.execute(
            """SELECT id FROM classes WHERE vendor_id = ? AND id <> ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?)) LIMIT 1""",
            (vendor_id, cid, new_year, new_division, new_branch),
        )
        if c.fetchone():
            conn.close()
            return jsonify({"error": "This class/section already exists"}), 409

        fields = []; params = []
        for k in ["class_year", "division", "branch", "label"]:
            if k in data:
                fields.append(f"{k} = ?"); params.append(str(data.get(k) or ''))
        
        if 'mapped_subjects' in data:
            fields.append("mapped_subjects = ?"); params.append(json.dumps(data.get('mapped_subjects') or []))

        if fields:
            params.append(cid)
            c.execute(f"UPDATE classes SET {', '.join(fields)} WHERE id = ?", params)
            # Class ID is authoritative. Keep every linked student's snapshots
            # and recognition metadata aligned when a class is renamed.
            c.execute("""SELECT f.id, f.custom_data,
                                (SELECT su.role FROM system_users su
                                 WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                 ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                                 LIMIT 1) AS system_role
                         FROM faces f WHERE f.vendor_id = ?""", (vendor_id,))
            face_rows = c.fetchall() or []
            affected_ids = []
            vertical = vendor_vertical(c, vendor_id)
            for face_row in face_rows:
                custom = parse_custom_data(face_row[1])
                if person_type_for(custom, face_row[2], vertical) != 'student':
                    continue
                linked = class_id_for(custom) == str(cid)
                legacy_match = not class_id_for(custom) and class_scope_matches(
                    custom, class_year=old_year, division=old_division, branch=old_branch,
                )
                if not linked and not legacy_match:
                    continue
                updated = apply_class_mapping(custom, cid, new_year, new_division, new_branch)
                updated['person_type'] = 'student'
                c.execute("UPDATE faces SET custom_data = ? WHERE id = ? AND vendor_id = ?",
                          (json.dumps(updated, separators=(',', ':')), face_row[0], vendor_id))
                affected_ids.append(face_row[0])
            for person_id in affected_ids:
                c.execute("""UPDATE person_embeddings SET class_year = ?, division = ?, branch = ?
                             WHERE person_id = ? AND vendor_id = ?""",
                          (new_year, new_division, new_branch, person_id, vendor_id))
            if 'mapped_subjects' in data:
                from services.academic_access_service import sync_class_faculty_assignments
                sync_class_faculty_assignments(conn, vendor_id, cid, data.get('mapped_subjects') or [], g.username)
            conn.commit()
            cache_delete_vendor_prefix(vendor_id)
        conn.close()
        return jsonify({"ok": True})
    except AcademicLifecycleError as e:
        try:
            conn.rollback(); conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e), "code": e.code}), e.status
    except Exception as e:
        try:
            conn.rollback(); conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/classes/<int:cid>", methods=["DELETE"])
@require_feature("classes", "bulk_image_attendance")
def delete_class(cid: int):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if g.user_role not in {'super_admin', 'vendor_admin', 'admin', 'owner', 'year_admin'}:
        return jsonify({"error": "Access Denied"}), 403
    try:
        conn = get_db_connection()
        c = conn.cursor()
        if g.user_role == 'year_admin':
            from services.academic_access_service import class_in_year_admin_scope, ensure_academic_access_tables
            ensure_academic_access_tables(conn)
            if not class_in_year_admin_scope(conn, vendor_id, g.username, cid):
                conn.close()
                return jsonify({"error": "This class is outside your assigned academic year"}), 403
        c.execute("SELECT class_year, division, branch FROM classes WHERE id = ? AND vendor_id = ?", (cid, vendor_id))
        class_row = c.fetchone()
        if not class_row:
            conn.close()
            return jsonify({"error": "not found"}), 404
        from services.promotion_queue_service import ensure_promotion_queue_tables
        ensure_promotion_queue_tables(conn)
        c.execute(
            "SELECT COUNT(*) FROM academic_promotion_batches WHERE vendor_id = ? AND source_class_id = ?",
            (vendor_id, cid),
        )
        if int(c.fetchone()[0] or 0):
            conn.close()
            return jsonify({"error": "This class has promotion history and cannot be deleted"}), 409
        c.execute(
            "SELECT COUNT(*) FROM academic_exam_session_classes WHERE vendor_id = ? AND class_id = ?",
            (vendor_id, cid),
        )
        if int(c.fetchone()[0] or 0):
            conn.close()
            return jsonify({"error": "This class is used by an examination room and cannot be deleted"}), 409
        c.execute(
            "SELECT COUNT(*) FROM student_enrollments WHERE vendor_id = ? AND class_id = ?",
            (vendor_id, cid),
        )
        enrollment_count = int(c.fetchone()[0] or 0)
        if enrollment_count:
            conn.close()
            return jsonify({
                "error": "This class has student enrollment history and cannot be deleted. Correct or archive it instead.",
                "enrollment_records": enrollment_count,
            }), 409
        c.execute("""SELECT f.id, f.custom_data,
                            (SELECT su.role FROM system_users su
                             WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                             ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                             LIMIT 1) AS system_role
                     FROM faces f WHERE f.vendor_id = ?""", (vendor_id,))
        face_rows = c.fetchall() or []
        vertical = vendor_vertical(c, vendor_id)
        assigned = []
        for face_row in face_rows:
            if person_type_for(face_row[1], face_row[2], vertical) != 'student':
                continue
            custom = parse_custom_data(face_row[1])
            if class_id_for(custom) == str(cid) or (
                not class_id_for(custom) and class_scope_matches(
                    custom, class_year=class_row[0], division=class_row[1], branch=class_row[2],
                )
            ):
                assigned.append(face_row[0])
        if assigned:
            conn.close()
            return jsonify({
                "error": "Move all students to another class before deleting this class",
                "assigned_students": len(assigned),
            }), 409
        c.execute(
            """SELECT COUNT(*) FROM lectures l JOIN academic_calendar_events e
                 ON e.id = l.academic_calendar_event_id AND e.vendor_id = l.vendor_id
               WHERE e.vendor_id = ? AND e.class_id = ?""",
            (vendor_id, cid),
        )
        if int(c.fetchone()[0] or 0):
            conn.close()
            return jsonify({"error": "This class has scheduled attendance history and cannot be deleted"}), 409
        c.execute(
            "SELECT COUNT(*) FROM lectures WHERE vendor_id = ? AND class_id = ?",
            (vendor_id, cid),
        )
        if int(c.fetchone()[0] or 0):
            conn.close()
            return jsonify({"error": "This class has lecture history and cannot be deleted"}), 409
        c.execute("DELETE FROM academic_calendar_events WHERE class_id = ? AND vendor_id = ?", (cid, vendor_id))
        c.execute("DELETE FROM academic_timetable_entries WHERE class_id = ? AND vendor_id = ?", (cid, vendor_id))
        c.execute("DELETE FROM faculty_academic_assignments WHERE class_id = ? AND vendor_id = ?", (cid, vendor_id))
        c.execute("DELETE FROM classes WHERE id = ? AND vendor_id = ?", (cid, vendor_id))
        conn.commit()
        cache_delete_vendor_prefix(vendor_id)
        conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        try:
            conn.rollback(); conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/vendor/invoices", methods=["GET"])
def get_my_invoices():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if not vendor_id:
        return jsonify({"error": "No vendor context"}), 400

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    try:
        today = date.today().isoformat()
        c.execute("UPDATE invoices SET status = 'overdue' WHERE vendor_id = ? AND status = 'generated' AND due_date < ?", (vendor_id, today))
        conn.commit()
    except Exception:
        pass
    c.execute("SELECT * FROM invoices WHERE vendor_id = ? ORDER BY invoice_date DESC", (vendor_id,))
    invoices = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify({"invoices": invoices})



@vendor_bp.route("/settings/late-config", methods=["PUT"])
@require_feature("payroll")
def update_global_late_config():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400
    if g.user_role not in {'vendor_admin', 'admin', 'owner'}:
        return jsonify({"error": "Access Denied"}), 403
    
    # Only allow Admin (implicit via authenticate_vendor_access usually, but good to check role if needed)
    # Assuming authenticate_vendor_access checks for valid token.
    
    data = request.get_json(silent=True) or {}
    late_mark_enabled = vendor_has_feature(vendor_id, 'late_mark')
    allowance = data.get('allowance') if late_mark_enabled else None
    deduction = data.get('deduction') if late_mark_enabled else None
    pf_pct = data.get('pf_percentage')
    esi_pct = data.get('esi_percentage')
    grat_pct = data.get('gratuity_percentage')
    grat_years = data.get('gratuity_threshold_years')
    timezone_offset = data.get('timezone_offset')

    try:
        if pf_pct is not None:
            pf_pct = validate_statutory_percentage(pf_pct, 'pf_percentage', 12.0)
        if esi_pct is not None:
            esi_pct = validate_statutory_percentage(esi_pct, 'esi_percentage', 0.75)
        if grat_pct is not None:
            grat_pct = validate_statutory_percentage(grat_pct, 'gratuity_percentage', 4.81)
        if grat_years is not None:
            grat_years = validate_gratuity_threshold(grat_years, 5)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    
    conn = get_db_connection()
    c = conn.cursor()
    
    try:
        if allowance is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_late_allowance_vendor_{vendor_id}', str(allowance)))
            
        if deduction is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_late_deduction_vendor_{vendor_id}', str(deduction)))

        if pf_pct is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_pf_percentage_vendor_{vendor_id}', str(pf_pct)))

        if esi_pct is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_esi_percentage_vendor_{vendor_id}', str(esi_pct)))

        if grat_pct is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_gratuity_percentage_vendor_{vendor_id}', str(grat_pct)))

        if grat_years is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_gratuity_threshold_years_vendor_{vendor_id}', str(grat_years)))

        if timezone_offset is not None:
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", 
                      (f'global_timezone_offset_vendor_{vendor_id}', str(timezone_offset)))

        conn.commit()
        conn.close()
        return jsonify({"status": "success"})
    except Exception as e:
        conn.close()
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/persons/wages/statutory/bulk", methods=["PUT"])
@require_feature("payroll")
def bulk_update_statutory_flags():
    """Enable or disable PF and ESI for every employee in one vendor."""
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400
    if g.user_role not in {'vendor_admin', 'admin', 'owner'}:
        return jsonify({"error": "Access Denied"}), 403

    data = request.get_json(silent=True) or {}
    enabled = data.get('enabled')
    if not isinstance(enabled, bool):
        return jsonify({"error": "enabled must be true or false"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        password_error = _verify_current_web_password(c, data.get('password'))
        if password_error:
            return jsonify({"error": password_error[0]}), password_error[1]

        flag = 1 if enabled else 0
        try:
            c.execute("SELECT 1 FROM employee_salary_versions LIMIT 1")
            salary_ledger_available = True
        except Exception as schema_exc:
            # Rolling upgrades can briefly serve requests before schema startup
            # finishes. Keep the legacy behavior only when the ledger table itself
            # is absent; all initialized installations use immutable versions.
            if "employee_salary_versions" not in str(schema_exc).lower():
                raise
            conn.rollback()
            salary_ledger_available = False

        if salary_ledger_available:
            c.execute("SELECT id FROM faces WHERE vendor_id = ? ORDER BY id", (vendor_id,))
            person_ids = [int(row[0]) for row in (c.fetchall() or [])]
            if person_ids:
                token, _expires_at = issue_reauth_token(
                    c, vendor_id, g.username, g.user_role, data.get('password'), "salary_change"
                )
                changed = apply_salary_updates(
                    conn,
                    c,
                    vendor_id=vendor_id,
                    username=g.username,
                    updates=[{
                        "person_id": person_id,
                        "pf_enabled": flag,
                        "esi_enabled": flag,
                    } for person_id in person_ids],
                    effective_from=data.get('effective_from') or date.today().isoformat(),
                    reason=data.get('change_reason') or (
                        "Bulk enabled PF and ESI" if enabled else "Bulk disabled PF and ESI"
                    ),
                    reauth_token=token,
                )
                affected = len(changed)
            else:
                affected = 0
        else:
            logger.warning(
                "Salary ledger schema unavailable; applying compatibility PF/ESI update for vendor %s",
                vendor_id,
            )
            affected = set_vendor_statutory_flags(c, vendor_id, enabled)
        conn.commit()
        cache_delete_vendor_prefix(vendor_id)
        log_audit(
            "payroll_statutory_bulk_update",
            {"pf_enabled": flag, "esi_enabled": flag, "affected_employees": affected},
            target_vendor_id=vendor_id,
            actor=g.username,
        )
        try:
            from app import socketio
            socketio.emit(
                'persons_updated',
                {'vendor_id': vendor_id, 'kind': 'statutory_bulk_update'},
                room=f"vendor_{vendor_id}",
            )
        except Exception:
            pass
        return jsonify({"success": True, "enabled": enabled, "affected_employees": affected})
    except Exception as exc:
        conn.rollback()
        logger.exception("Unable to bulk-update statutory flags for vendor %s", vendor_id)
        return jsonify({"error": "Unable to update PF and ESI for all employees"}), 500
    finally:
        conn.close()

@vendor_bp.route("/vendor/owners", methods=["GET"])
@vendor_required
def get_vendor_owners():
    from app import get_db_connection
    vendor_id = request.vendor_id
    try:
        conn = get_db_connection()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT username FROM system_users WHERE vendor_id = ? AND role = 'owner'", (vendor_id,))
        owners = [dict(row) for row in c.fetchall()]
        conn.close()
        return jsonify({"owners": owners})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@vendor_bp.route("/vendor/owners", methods=["PUT"])
@vendor_required
def sync_vendor_owners():
    from app import get_db_connection
    from services.auth_service import hash_password
    vendor_id = request.vendor_id
    data = request.json or {}
    owners = data.get('owners', [])
    
    if not isinstance(owners, list):
        return jsonify({"error": "owners must be a list"}), 400
    if g.user_role not in {'vendor_admin', 'admin', 'owner'}:
        return jsonify({"error": "Admin or owner access required"}), 403

    normalized_owners = []
    seen_usernames = set()
    for owner_data in owners:
        if not isinstance(owner_data, dict):
            return jsonify({"error": "Each owner must be an object"}), 400
        username = normalize_login_email(owner_data.get("username"))
        password = str(owner_data.get("password") or "")
        if not username:
            continue
        if not is_valid_login_email(username):
            return jsonify({"error": f"Owner login must be a valid email address: {username}"}), 400
        username_key = username.casefold()
        if username_key in seen_usernames:
            return jsonify({"error": f"Duplicate owner username: {username}"}), 400
        if password and len(password) < 8:
            return jsonify({"error": f"Password must be at least 8 characters for {username}"}), 400
        seen_usernames.add(username_key)
        normalized_owners.append({"username": username, "password": password})

    conn = None
    try:
        conn = get_db_connection()
        c = conn.cursor()
        
        # Fetch current owners
        c.execute("SELECT username FROM system_users WHERE vendor_id = ? AND role = 'owner'", (vendor_id,))
        current_owners = {row[0] for row in c.fetchall()}
        
        new_owner_usernames = set()
        for owner_data in normalized_owners:
            o_username = owner_data.get("username")
            o_password = owner_data.get("password")
            new_owner_usernames.add(o_username)
            
            if o_username in current_owners:
                if o_password:
                    c.execute("UPDATE system_users SET password = ?, password_plain = NULL WHERE username = ? AND vendor_id = ?",
                               (hash_password(o_password), o_username, vendor_id))
            else:
                # Check for global uniqueness across all users
                c.execute("SELECT username FROM system_users WHERE LOWER(username) = LOWER(?)", (o_username,))
                if c.fetchone():
                    conn.rollback()
                    conn.close()
                    return jsonify({"error": f"Username is already used by another account: {o_username}"}), 409
                
                if not o_password:
                    conn.rollback()
                    conn.close()
                    return jsonify({"error": f"A password of at least 8 characters is required for new owner {o_username}"}), 400
                c.execute("INSERT INTO system_users (username, password, password_plain, role, vendor_id) VALUES (?, ?, NULL, 'owner', ?)",
                           (o_username, hash_password(o_password), vendor_id))
        
        # Remove omitted owners
        to_remove = current_owners - new_owner_usernames
        for r_username in to_remove:
            c.execute("DELETE FROM system_users WHERE username = ? AND vendor_id = ? AND role = 'owner'", (r_username, vendor_id))
            
        conn.commit()
        conn.close()
        return jsonify({"status": "success"})
    except Exception as e:
        logger.exception("Unable to update owner accounts for vendor %s", vendor_id)
        if conn:
            conn.rollback()
            conn.close()
        return jsonify({"error": "Unable to update owner accounts"}), 500


@vendor_bp.route("/settings", methods=["GET"])
def get_settings():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    allowed_keys = {'threshold', 'cooldown', 'max_faces_per_frame', 'attendance_action_mode', 'work_start_time', 'late_threshold', 'late_grace_period', 'auto_checkout', 'voice_greeting', 'admin_alerts', 'missing_checkout_deduction_percent'}
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    if vendor_id and not vendor_has_feature(vendor_id, 'late_mark'):
        allowed_keys.difference_update({'late_threshold', 'late_grace_period'})
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT key, value FROM system_settings")
    rows = c.fetchall()

    v_thresh = None
    v_cool = None
    v_max_faces = None
    v_attendance_action_mode = None
    mode_effective_from_utc = None
    if vendor_id:
        try:
            from db_factory import get_table_columns
            vendor_columns = get_table_columns(conn, "vendors")
            select_fields = ["threshold", "cooldown"]
            if "max_faces_per_frame" in vendor_columns:
                select_fields.append("max_faces_per_frame")
            if "attendance_action_mode" in vendor_columns:
                select_fields.append("attendance_action_mode")
            c.execute(f"SELECT {', '.join(select_fields)} FROM vendors WHERE id = ?", (vendor_id,))
            v_row = c.fetchone()
            if v_row:
                if hasattr(v_row, "keys"):
                    v_thresh = v_row["threshold"]
                    v_cool = v_row["cooldown"]
                    if "max_faces_per_frame" in select_fields:
                        v_max_faces = v_row["max_faces_per_frame"]
                    if "attendance_action_mode" in select_fields:
                        v_attendance_action_mode = v_row["attendance_action_mode"]
                else:
                    v_thresh = v_row[0]
                    v_cool = v_row[1]
                    for index, field in enumerate(select_fields):
                        if field == "max_faces_per_frame":
                            v_max_faces = v_row[index]
                        elif field == "attendance_action_mode":
                            v_attendance_action_mode = v_row[index]
        except Exception:
            pass
        try:
            mode_record = latest_action_mode_record(
                c, vendor_id, v_attendance_action_mode or "automatic"
            )
            v_attendance_action_mode = mode_record.mode
            mode_effective_from_utc = mode_record.effective_from_utc
        except Exception:
            logger.debug("Attendance action mode history lookup failed", exc_info=True)
    conn.close()
    
    all_settings = {row['key']: row['value'] for row in rows}
    if not vendor_id:
        return jsonify({k: all_settings[k] for k in allowed_keys if k in all_settings})

    effective = {}
    for k in allowed_keys:
        vkey = f"{k}_vendor_{vendor_id}"
        if vkey in all_settings and all_settings[vkey] is not None and str(all_settings[vkey]).strip() != "":
            effective[k] = all_settings[vkey]
        elif k in all_settings and all_settings[k] is not None and str(all_settings[k]).strip() != "":
            effective[k] = all_settings[k]

    if v_thresh is not None:
        effective['threshold'] = str(v_thresh)
    elif 'threshold' not in effective:
        effective['threshold'] = "0.60"

    if v_cool is not None:
        effective['cooldown'] = str(v_cool)
    elif 'cooldown' not in effective:
        effective['cooldown'] = "30"

    if v_max_faces is not None:
        effective['max_faces_per_frame'] = str(v_max_faces)
    elif 'max_faces_per_frame' not in effective:
        effective['max_faces_per_frame'] = "5"

    effective['attendance_action_mode'] = (
        'manual' if str(v_attendance_action_mode or '').strip().lower() == 'manual'
        else 'automatic'
    )
    effective['attendance_action_mode_effective_from_utc'] = (
        mode_effective_from_utc.isoformat(timespec="milliseconds") + "Z"
        if isinstance(mode_effective_from_utc, datetime) else None
    )
    effective['server_time_utc'] = utc_now_naive().isoformat(timespec="milliseconds") + "Z"

    # The Android kiosk uses this cached versioned schedule only to choose its
    # offline display/prediction. The API re-evaluates every scan authoritatively.
    effective['hostel_evening_attendance'] = {'enabled': False}
    if vendor_has_feature(vendor_id, 'hostel_evening_attendance'):
        evening_conn = None
        try:
            from datetime import timezone
            evening_conn = get_db_connection()
            evening_cursor = evening_conn.cursor()
            evening_config = schedule_at(evening_cursor, vendor_id, datetime.now(timezone.utc))
            if evening_config:
                effective['hostel_evening_attendance'] = {
                    'enabled': bool(evening_config.get('enabled')),
                    'start_time': str(evening_config.get('start_time') or ''),
                    'end_time': str(evening_config.get('end_time') or ''),
                    'timezone': str(evening_config.get('timezone') or ''),
                    'config_id': evening_config.get('id'),
                    'effective_from_utc': (
                        evening_config['effective_from_utc'].isoformat() + 'Z'
                        if isinstance(evening_config.get('effective_from_utc'), datetime) else None
                    ),
                }
        except Exception:
            logger.exception("Unable to load hostel evening settings for vendor %s", vendor_id)
            effective['hostel_evening_attendance'] = {'enabled': False, 'unavailable': True}
        finally:
            if evening_conn is not None:
                evening_conn.close()

    return jsonify(effective)


@vendor_bp.route("/settings", methods=["POST"])
def update_settings():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error

    allowed_keys = {'threshold', 'cooldown', 'max_faces_per_frame', 'attendance_action_mode', 'work_start_time', 'late_threshold', 'late_grace_period', 'auto_checkout', 'voice_greeting', 'admin_alerts', 'missing_checkout_deduction_percent'}
    data = dict(request.json or {})
    role = g.user_role
    if role not in {'super_admin', 'vendor_admin', 'admin', 'owner'}:
        return jsonify({"error": "Access Denied"}), 403
    if role != 'super_admin' and not vendor_id:
        return jsonify({"error": "Vendor Context Required"}), 400

    if vendor_id and not vendor_has_feature(vendor_id, 'late_mark'):
        data.pop('late_threshold', None)
        data.pop('late_grace_period', None)

    # Only super_admin is allowed to change biometric engine controls.
    if role != 'super_admin':
        data.pop('threshold', None)
        data.pop('cooldown', None)
        data.pop('max_faces_per_frame', None)
        data.pop('attendance_action_mode', None)

    try:
        if 'threshold' in data and not 0.4 <= float(data['threshold']) <= 0.95:
            raise ValueError("threshold must be between 0.40 and 0.95")
        if 'cooldown' in data and not 5 <= int(data['cooldown']) <= 3600:
            raise ValueError("cooldown must be between 5 and 3600 seconds")
        if 'max_faces_per_frame' in data and not 1 <= int(data['max_faces_per_frame']) <= 10:
            raise ValueError("max_faces_per_frame must be between 1 and 10")
        if 'attendance_action_mode' in data:
            action_mode = str(data['attendance_action_mode'] or '').strip().lower()
            if action_mode not in {'automatic', 'manual'}:
                raise ValueError("attendance_action_mode must be automatic or manual")
            data['attendance_action_mode'] = action_mode
        for time_key in ('work_start_time', 'late_threshold'):
            if time_key in data and not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', str(data[time_key])):
                raise ValueError(f"{time_key} must use HH:MM format")
        if 'missing_checkout_deduction_percent' in data:
            pct = float(data['missing_checkout_deduction_percent'])
            if not 0 <= pct <= 100:
                raise ValueError("missing_checkout_deduction_percent must be between 0 and 100")
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        if role == 'super_admin' and vendor_id:
            from db_factory import get_table_columns
            vendor_columns = get_table_columns(conn, "vendors")
            if 'threshold' in data:
                try:
                    c.execute("UPDATE vendors SET threshold = ? WHERE id = ?", (float(data['threshold']), vendor_id))
                except Exception:
                    pass
            if 'cooldown' in data:
                try:
                    c.execute("UPDATE vendors SET cooldown = ? WHERE id = ?", (int(data['cooldown']), vendor_id))
                except Exception:
                    pass
            if 'max_faces_per_frame' in data and 'max_faces_per_frame' in vendor_columns:
                c.execute(
                    "UPDATE vendors SET max_faces_per_frame = ? WHERE id = ?",
                    (int(data['max_faces_per_frame']), vendor_id),
                )
            if 'attendance_action_mode' in data and 'attendance_action_mode' in vendor_columns:
                c.execute(
                    "UPDATE vendors SET attendance_action_mode = ? WHERE id = ?",
                    (data['attendance_action_mode'], vendor_id),
                )
                record_action_mode_change(
                    c,
                    vendor_id,
                    data['attendance_action_mode'],
                    getattr(g, 'username', 'super_admin'),
                )

        for key, value in data.items():
            if key not in allowed_keys:
                continue
            store_key = key
            if vendor_id:
                store_key = f"{key}_vendor_{vendor_id}"
            # Ensure value is string
            if isinstance(value, bool):
                val_str = 'true' if value else 'false'
            else:
                val_str = str(value) if value is not None else ""
            c.execute("INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?)", (store_key, val_str))
        conn.commit()
        return jsonify({"status": "success", "message": "Settings updated"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

# --- User Management Endpoints ---

@vendor_bp.route("/users", methods=["GET"])
@admin_required
def get_users():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    
    query = """SELECT su.username, su.role, su.person_id, f.name, f.custom_data
               FROM system_users su
               LEFT JOIN faces f ON f.id = su.person_id AND f.vendor_id = su.vendor_id"""
    params = []
    
    if not vendor_id:
        conn.close()
        return jsonify({"users": []})

    query += " WHERE su.vendor_id = ?"
    params.append(vendor_id)
        
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()

    from services.login_identity_service import login_email_from_profile
    users = []
    for row in rows:
        username = row["username"]
        stored_email = normalize_login_email(username) if is_valid_login_email(username) else ""
        profile_email = login_email_from_profile(row["custom_data"])
        users.append({
            "username": username,
            "login_email": stored_email or profile_email,
            "role": row["role"],
            "person_id": row["person_id"],
            "person_name": row["name"] or "",
            "requires_email_update": not bool(stored_email),
        })
    return jsonify({"users": users})


@vendor_bp.route("/users", methods=["POST"])
@admin_required
def create_user():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    from routes.auth import register_user
    return register_user() # Reuse register logic


@vendor_bp.route("/users/<username>", methods=["PUT"])
@admin_required
def update_user(username):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    data = request.json or {}
    password = str(data.get("password") or "")
    role = data.get("role")
    requested_email = data.get("username") if "username" in data else data.get("email")
    new_email = normalize_login_email(requested_email) if requested_email is not None else ""

    if requested_email is not None and not is_valid_login_email(new_email):
        return jsonify({"error": "A valid login email address is required"}), 400
    if password and len(password) < 8:
        return jsonify({"error": "Password must contain at least 8 characters"}), 400
    if not password and not role and requested_email is None:
        return jsonify({"error": "Nothing to update"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        from services.tenant_identity_service import supports_login_email
        has_login_email = supports_login_email(conn)
        if has_login_email and vendor_id:
            c.execute(
                """SELECT role, person_id, username FROM system_users
                    WHERE vendor_id = ?
                      AND (LOWER(username) = LOWER(?)
                           OR LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?))
                    LIMIT 1""",
                (vendor_id, username, username),
            )
        else:
            lookup_query = "SELECT role, person_id, username FROM system_users WHERE username = ?"
            lookup_params = [username]
            if vendor_id:
                lookup_query += " AND vendor_id = ?"
                lookup_params.append(vendor_id)
            c.execute(lookup_query, tuple(lookup_params))
        existing_user = c.fetchone()
        if not existing_user:
            return jsonify({"error": "User not found or access denied"}), 404
        existing_username = existing_user["username"] if hasattr(existing_user, "keys") else existing_user[2]
        is_tenant_key = str(existing_username or "").startswith("tenant:")

        if requested_email is not None and new_email != existing_username:
            if has_login_email and vendor_id:
                c.execute(
                    """SELECT username FROM system_users
                        WHERE vendor_id = ?
                          AND LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?)
                          AND username <> ?
                        LIMIT 1""",
                    (vendor_id, new_email, existing_username),
                )
            else:
                c.execute(
                    "SELECT username FROM system_users WHERE LOWER(username) = LOWER(?) AND username <> ? LIMIT 1",
                    (new_email, existing_username),
                )
            if c.fetchone():
                return jsonify({"error": "This email address is already used by another account"}), 409

        # Construct Query
        query = "UPDATE system_users SET "
        params = []
        updates = []

        if requested_email is not None:
            if not is_tenant_key:
                c.execute(
                    "SELECT 1 FROM system_users WHERE LOWER(username) = LOWER(?) AND username <> ? LIMIT 1",
                    (new_email, existing_username),
                )
                if not c.fetchone():
                    updates.append("username = ?")
                    params.append(new_email)
            if has_login_email:
                updates.append("login_email = ?")
                params.append(new_email)
        
        if password:
            from services.auth_service import hash_password
            updates.extend(["password = ?", "password_plain = NULL"])
            params.append(hash_password(password))
        if role:
            updates.append("role = ?")
            params.append(role)
            
        query += ", ".join(updates)
        query += " WHERE username = ?"
        params.append(existing_username)
        
        if vendor_id:
            query += " AND vendor_id = ?"
            params.append(vendor_id)
            
        c.execute(query, params)
        updated_count = c.rowcount
        if updated_count > 0 and requested_email is not None and new_email != existing_username:
            c.execute("DELETE FROM active_sessions WHERE username = ?", (existing_username,))
            c.execute(
                "UPDATE vendors SET kiosk_username = ? WHERE id = ? AND LOWER(kiosk_username) = LOWER(?)",
                (new_email, vendor_id, existing_username),
            )

            person_id = existing_user["person_id"] if hasattr(existing_user, "keys") else existing_user[1]
            if person_id:
                c.execute("SELECT custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
                profile_row = c.fetchone()
                profile_data = parse_custom_data(profile_row[0] if profile_row else None)
                profile_data["email"] = new_email
                for alias in ("Email", "employee_email", "student_email", "faculty_email"):
                    profile_data.pop(alias, None)
                c.execute(
                    "UPDATE faces SET custom_data = ? WHERE id = ? AND vendor_id = ?",
                    (json.dumps(profile_data), person_id, vendor_id),
                )
        conn.commit()
        
        if updated_count > 0:
            return jsonify({
                "status": "success",
                "message": f"User {new_email or username} updated",
                "username": new_email or username,
            })
        else:
            return jsonify({"error": "User not found or access denied"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@vendor_bp.route("/users/<username>", methods=["DELETE"])
@admin_required
def delete_user(username):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if username == "admin": # Prevent deleting the main admin
        return jsonify({"error": "Cannot delete default admin"}), 403

    conn = get_db_connection()
    c = conn.cursor()
    try:
        if vendor_id:
            c.execute("DELETE FROM system_users WHERE username = ? AND vendor_id = ?", (username, vendor_id))
        else:
            c.execute("DELETE FROM system_users WHERE username = ?", (username,))
            
        conn.commit()
        if c.rowcount > 0:
            return jsonify({"status": "success", "message": f"User {username} deleted"})
        else:
            return jsonify({"error": "User not found or access denied"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


# --- Sync Endpoints ---



@vendor_bp.route("/class-threshold", methods=["GET"])
def get_class_threshold():
    from app import get_db_connection, socketio, is_testing, ALL_FEATURES
    from socket_handlers import latest_frames, client_counts, device_status
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    class_year = request.args.get('class_year') or ''
    division = request.args.get('division') or ''
    branch = request.args.get('branch') or ''
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("""CREATE TABLE IF NOT EXISTS class_thresholds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor_id INTEGER,
            class_year TEXT,
            division TEXT,
            branch TEXT,
            threshold REAL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(vendor_id, class_year, division, branch)
        )""")
        c.execute("""SELECT threshold FROM class_thresholds WHERE vendor_id = ? AND class_year = ? AND division = ? AND branch = ?""",
                  (vendor_id, str(class_year), str(division), str(branch)))
        row = c.fetchone()
        thr = float(row[0]) if row and row[0] is not None else None
        conn.close()
        return jsonify({"threshold": thr})
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 500

import math

def haversine_distance(lat1, lon1, lat2, lon2):
    R = 6371000  # Radius of earth in meters
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2.0)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c

@vendor_bp.route("/mobile/heartbeat", methods=["POST"])
def mobile_heartbeat():
    from app import get_db_connection, socketio
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    geofencing_enabled = vendor_has_feature(vendor_id, "geofencing")
    
    data = request.json or {}
    device_id = data.get("device_id")
    battery_level = data.get("battery_level")
    lat = data.get("latitude")
    lng = data.get("longitude")
    accuracy = data.get("accuracy")
    location_timestamp = data.get("location_timestamp")
    
    if not device_id:
        # Fallback: resolve from session if possible
        auth_header = request.headers.get('Authorization')
        token = extract_token(auth_header)
        if token:
            try:
                conn_s = get_db_connection()
                c_s = conn_s.cursor()
                c_s.execute("SELECT device_id FROM active_sessions WHERE token = ? LIMIT 1", (token,))
                row = c_s.fetchone()
                if row:
                    device_id = row[0] if not hasattr(row, 'keys') else row['device_id']
                conn_s.close()
            except Exception:
                pass

    if not device_id:
        return jsonify({"error": "device_id required"}), 400
        
    try:
        conn = get_db_connection()
        try:
            if not getattr(conn, "_is_pg", False):
                conn.row_factory = sqlite3.Row
        except Exception:
            pass
            
        c = conn.cursor()
        now = datetime.now()
        
        # Get existing device to check geofence anchor
        try:
            c.execute("SELECT geofence_lat, geofence_lng, geofence_radius FROM vendor_devices WHERE vendor_id = ? AND device_id = ?", (vendor_id, device_id))
            device_row = c.fetchone()
        except Exception as e:
            logger.error(f"Error fetching device info in heartbeat: {e}")
            device_row = None
        
        geofence_status = "disabled"
        distance_meters = None
        has_geofence = False
        radius = None
        anchor_lat = None
        anchor_lng = None
        parsed_lat = None
        parsed_lng = None

        # Parse location once so telemetry payloads are safe even for a newly
        # registered device.
        if lat is not None and lng is not None:
            try:
                candidate_lat = float(lat)
                candidate_lng = float(lng)
                if -90.0 <= candidate_lat <= 90.0 and -180.0 <= candidate_lng <= 180.0:
                    parsed_lat = candidate_lat
                    parsed_lng = candidate_lng
            except (ValueError, TypeError):
                parsed_lat = None
                parsed_lng = None

        if device_row:
            row_dict = dict(device_row) if hasattr(device_row, 'keys') or isinstance(device_row, dict) else {'geofence_lat': device_row[0], 'geofence_lng': device_row[1], 'geofence_radius': device_row[2]}
            anchor_lat = row_dict.get('geofence_lat')
            anchor_lng = row_dict.get('geofence_lng')
            radius = row_dict.get('geofence_radius')
            # Stored anchors are configuration only. The subscription feature is
            # the authoritative enforcement switch and must take effect immediately.
            has_geofence = geofencing_enabled and radius is not None and float(radius or 0) > 0

            if parsed_lat is not None and parsed_lng is not None:
                if has_geofence:
                    radius = float(radius)
                    # If geofence is active but anchor not set yet, lock current position as anchor
                    if anchor_lat is None or anchor_lng is None:
                        # A reset must use a current device fix, never a location cached
                        # hours earlier by Android. Older clients without a timestamp
                        # remain compatible; new clients explicitly report fix time.
                        location_is_fresh = True
                        if location_timestamp is not None:
                            try:
                                fix_age_ms = abs((now.timestamp() * 1000.0) - float(location_timestamp))
                                location_is_fresh = float(location_timestamp) > 0 and fix_age_ms <= 120000
                            except (ValueError, TypeError):
                                location_is_fresh = False

                        accuracy_is_usable = True
                        if accuracy is not None:
                            try:
                                accuracy_value = float(accuracy)
                                accuracy_is_usable = accuracy_value >= 0 and accuracy_value <= 100.0
                            except (ValueError, TypeError):
                                accuracy_is_usable = False

                        if location_is_fresh and accuracy_is_usable:
                            anchor_lat = parsed_lat
                            anchor_lng = parsed_lng
                            c.execute("""
                                UPDATE vendor_devices
                                SET last_active_at = ?, battery_level = ?, last_lat = ?, last_lng = ?, geofence_lat = ?, geofence_lng = ?
                                WHERE vendor_id = ? AND device_id = ?
                            """, (now, battery_level, parsed_lat, parsed_lng, parsed_lat, parsed_lng, vendor_id, device_id))
                            geofence_status = "inside"
                            distance_meters = 0.0
                        else:
                            c.execute("""
                                UPDATE vendor_devices
                                SET last_active_at = ?, battery_level = ?, last_lat = ?, last_lng = ?
                                WHERE vendor_id = ? AND device_id = ?
                            """, (now, battery_level, parsed_lat, parsed_lng, vendor_id, device_id))
                            geofence_status = "gps_required"
                    else:
                        anchor_lat = float(anchor_lat)
                        anchor_lng = float(anchor_lng)
                        dist = haversine_distance(anchor_lat, anchor_lng, parsed_lat, parsed_lng)
                        distance_meters = round(dist, 1)
                        if dist > radius:
                            geofence_status = "outside"
                        else:
                            geofence_status = "inside"
                        
                        c.execute("""
                            UPDATE vendor_devices 
                            SET last_active_at = ?, battery_level = ?, last_lat = ?, last_lng = ? 
                            WHERE vendor_id = ? AND device_id = ?
                        """, (now, battery_level, parsed_lat, parsed_lng, vendor_id, device_id))
                else:
                    # Geofence disabled
                    geofence_status = "disabled"
                    c.execute("""
                        UPDATE vendor_devices 
                        SET last_active_at = ?, battery_level = ?, last_lat = ?, last_lng = ? 
                        WHERE vendor_id = ? AND device_id = ?
                    """, (now, battery_level, parsed_lat, parsed_lng, vendor_id, device_id))
            else:
                # No GPS provided by mobile
                if has_geofence:
                    geofence_status = "gps_required"
                else:
                    geofence_status = "disabled"

                c.execute("""
                    UPDATE vendor_devices 
                    SET last_active_at = ?, battery_level = ? 
                    WHERE vendor_id = ? AND device_id = ?
                """, (now, battery_level, vendor_id, device_id))
        else:
             # Device is not registered in vendor_devices (or was deleted/revoked by administrator).
             # Do NOT auto-register unauthorized devices into vendor_devices.
             try:
                 c.execute("DELETE FROM active_sessions WHERE vendor_id = ? AND device_id = ?", (vendor_id, device_id))
                 conn.commit()
             except Exception:
                 pass
             conn.close()
             return jsonify({
                 "error": "Device is not registered or has been removed by administrator.",
                 "code": "DEVICE_NOT_REGISTERED",
                 "force_logout": True
             }), 401
            
        conn.commit()
        
        # Emit real-time update
        payload = {
            "vendor_id": vendor_id,
            "device_id": device_id,
            "last_active_at": now.isoformat(),
            "battery_level": battery_level,
            "last_lat": parsed_lat,
            "last_lng": parsed_lng,
            "latitude": parsed_lat,
            "longitude": parsed_lng,
            "geofence_status": geofence_status,
            "distance_meters": distance_meters,
            "online": True
        }
        socketio.emit("device_health_update", payload, room=f"vendor_{vendor_id}")
        socketio.emit("device_health_update", payload, room="super_admin")
        
        conn.close()

        safe_anchor_lat = None
        safe_anchor_lng = None
        if has_geofence and anchor_lat is not None and anchor_lng is not None:
            try:
                safe_anchor_lat = float(anchor_lat)
                safe_anchor_lng = float(anchor_lng)
            except (ValueError, TypeError):
                safe_anchor_lat = None
                safe_anchor_lng = None

        anchor_pending = bool(has_geofence and (anchor_lat is None or anchor_lng is None))
        return jsonify({
            "status": "success", 
            "geofence_status": geofence_status,
            "anchor_pending": anchor_pending,
            "distance_meters": distance_meters,
            "radius_meters": float(radius) if (has_geofence and radius is not None) else None,
            "anchor_lat": safe_anchor_lat,
            "anchor_lng": safe_anchor_lng
        })
    except Exception as e:
        logger.error(f"Global error in mobile_heartbeat: {e}")
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/mobile/app-update-status", methods=["POST"])
def mobile_app_update_status():
    """Record authenticated device progress for an OTA release."""
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    token = extract_token(request.headers.get("Authorization"))
    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT device_id FROM active_sessions WHERE token = ? AND vendor_id = ? LIMIT 1",
            (token, vendor_id),
        )
        session = c.fetchone()
        device_id = session[0] if session else None
        if not device_id:
            return jsonify({"error": "Authenticated mobile device is required"}), 403

        from services.apk_service import record_device_update_status
        record_device_update_status(
            conn,
            vendor_id=vendor_id,
            device_id=device_id,
            release_id=data.get("release_id"),
            target_version_code=data.get("target_version_code"),
            installed_version_code=data.get("installed_version_code"),
            installed_version_name=data.get("installed_version_name"),
            status=data.get("status"),
            progress=data.get("progress"),
            error_code=data.get("error_code"),
            error_message=data.get("error_message"),
        )
        return jsonify({"success": True})
    except (TypeError, ValueError) as exc:
        conn.rollback()
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        conn.rollback()
        logger.error(f"Error updating device update status: {exc}")
        return jsonify({"error": "Failed to record update status"}), 500
    finally:
        conn.close()

@vendor_bp.route("/subject-master", methods=["GET"])
@require_feature("classes", "bulk_image_attendance", "lecture_wise_reports")
@vendor_required
def get_subject_master():
    from app import get_db_connection
    vendor_id = request.vendor_id
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT id, class_year, branch, subject_name FROM subject_master WHERE vendor_id = ? ORDER BY class_year, branch, subject_name", (vendor_id,))
        rows = c.fetchall() or []
        conn.close()
        items = []
        for r in rows:
             items.append({"id": r[0], "class_year": r[1], "branch": r[2], "subject_name": r[3]})
        return jsonify({"subjects": items})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@vendor_bp.route("/subject-master", methods=["POST"])
@require_feature("classes", "bulk_image_attendance")
@vendor_required
def add_master_subject():
    from app import get_db_connection
    vendor_id = request.vendor_id
    data = request.json or {}
    class_year = str(data.get("class_year", "")).strip()
    branch = str(data.get("branch", "")).strip()
    subject_name = str(data.get("subject_name", "")).strip()
    if not subject_name:
        return jsonify({"error": "Subject name is required"}), 400
    try:
        conn = get_db_connection()
        c = conn.cursor()
        # Native UPSERT syntax works in both supported databases. Using an
        # explicit conflict target also keeps duplicate submissions idempotent.
        c.execute(
            """INSERT INTO subject_master (vendor_id, class_year, branch, subject_name)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(vendor_id, class_year, branch, subject_name) DO NOTHING""",
            (vendor_id, class_year, branch, subject_name),
        )
        conn.commit()
        conn.close()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@vendor_bp.route("/subject-master/<int:sid>", methods=["PUT"])
@require_feature("classes", "bulk_image_attendance")
@vendor_required
def update_master_subject(sid):
    from app import get_db_connection
    vendor_id = request.vendor_id
    data = request.json or {}
    subject_name = str(data.get("subject_name") or "").strip()
    class_year = str(data.get("class_year") or "").strip()
    branch = str(data.get("branch") or "").strip()
    if not subject_name:
        return jsonify({"error": "Subject name is required"}), 400
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "UPDATE subject_master SET class_year = ?, branch = ?, subject_name = ? WHERE id = ? AND vendor_id = ?",
            (class_year, branch, subject_name, sid, vendor_id),
        )
        if c.rowcount == 0:
            conn.close()
            return jsonify({"error": "Subject not found"}), 404
        conn.commit()
        conn.close()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@vendor_bp.route("/subject-master/<int:sid>", methods=["DELETE"])
@require_feature("classes", "bulk_image_attendance")
@vendor_required
def delete_master_subject(sid):
    from app import get_db_connection
    vendor_id = request.vendor_id
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("DELETE FROM subject_master WHERE id = ? AND vendor_id = ?", (sid, vendor_id))
        conn.commit()
        conn.close()
        return jsonify({"status": "success"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
