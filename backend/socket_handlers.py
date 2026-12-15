import os
import json
import uuid
import time
import threading
import logging
from datetime import datetime, timedelta
from flask import request, jsonify
from flask_socketio import join_room, leave_room
from utils import get_db_connection, _run, parse_db_datetime
from services.auth_service import verify_token
from services.live_feed_policy import (
    row_value as _row_value,
    live_feed_duration_seconds as _live_feed_duration_seconds,
    live_feed_ice_servers as _live_feed_ice_servers,
    is_live_session_participant as _is_live_session_participant,
)

# In-memory storage for the latest frames
# Structure: { vendor_id: { device_id: { "data": ..., "timestamp": ..., "source_ip": ... } } }
latest_frames = {}
client_counts = {}
device_status = {}
socket_identities = {}
socket_live_sessions = {}
socket_state_lock = threading.RLock()
MAX_STREAM_FRAME_CHARS = 8_000_000
LIVE_FEED_ACTIVE_STATUSES = ('requested', 'accepted', 'connecting', 'live')
LIVE_FEED_VIEWER_ROLES = {
    'super_admin', 'vendor', 'vendor_admin', 'admin', 'owner', 'rector', 'hod'
}
logger = logging.getLogger(__name__)

def _client_ip():
    forwarded = str(request.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
    return (forwarded or request.remote_addr or '')[:255]

def _track_live_session(session_id):
    with socket_state_lock:
        socket_live_sessions.setdefault(request.sid, set()).add(session_id)

def _load_live_session(cursor, session_id):
    cursor.execute(
        """SELECT id, vendor_id, device_id, viewer_username, viewer_role,
                  status, expires_at
             FROM live_feed_sessions WHERE id = ?""",
        (session_id,),
    )
    return cursor.fetchone()

def _end_live_session(session_id, reason, expected_statuses=LIVE_FEED_ACTIVE_STATUSES):
    conn = get_db_connection()
    try:
        placeholders = ','.join('?' for _ in expected_statuses)
        params = (datetime.utcnow(), str(reason or 'ended')[:255], session_id, *expected_statuses)
        c = conn.cursor()
        c.execute(
            f"""UPDATE live_feed_sessions
                   SET status = 'ended', ended_at = ?, end_reason = ?
                 WHERE id = ? AND status IN ({placeholders})""",
            params,
        )
        changed = bool(c.rowcount)
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        logger.warning('Unable to end live feed session %s', session_id, exc_info=True)
        return False
    finally:
        conn.close()

def _socket_token(auth=None, data=None):
    if isinstance(auth, dict) and auth.get('token'):
        return str(auth['token'])
    if isinstance(data, dict) and data.get('token'):
        return str(data['token'])
    header = request.headers.get('Authorization', '')
    parts = header.strip().split()
    if len(parts) == 2 and parts[0].lower() in ('bearer', 'token'):
        return parts[1]
    return request.args.get('token') or request.cookies.get('token')

def _resolve_socket_identity(auth=None, data=None):
    token = _socket_token(auth, data)
    payload = verify_token(token) if token else None
    if not payload or not payload.get('username'):
        return None
    conn = get_db_connection()
    try:
        c = conn.cursor()
        parent_id = None
        if payload.get('role') == 'parent':
            c.execute(
                "SELECT vendor_id, id, session_version FROM parent_users WHERE username = ?",
                (payload['username'],),
            )
            parent = c.fetchone()
            if parent:
                parent_session_version = (
                    parent['session_version'] if hasattr(parent, 'keys') else parent[2]
                ) or 1
                try:
                    token_session_version = int(payload.get('sv'))
                except (TypeError, ValueError):
                    token_session_version = None
                if token_session_version != int(parent_session_version):
                    return None
                parent_vendor_id = parent['vendor_id'] if hasattr(parent, 'keys') else parent[0]
                parent_id = parent['id'] if hasattr(parent, 'keys') else parent[1]
                row = (parent_vendor_id, 'parent')
            else:
                row = None
        else:
            c.execute("SELECT vendor_id, role FROM system_users WHERE username = ?", (payload['username'],))
            row = c.fetchone()
        if not row:
            return None
        vendor_id = row['vendor_id'] if hasattr(row, 'keys') else row[0]
        role = row['role'] if hasattr(row, 'keys') else row[1]
        platform = payload.get('platform') or 'web'
        c.execute(
            "SELECT device_id, platform FROM active_sessions WHERE token = ? LIMIT 1",
            (token,),
        )
        active_session = c.fetchone()
        if platform in ('mobile', 'kiosk') or role == 'faculty':
            if not active_session:
                return None
        session_device_id = _row_value(active_session, 'device_id', 0)
        session_platform = _row_value(active_session, 'platform', 1)
        return {
            'username': payload['username'],
            'role': role,
            'vendor_id': vendor_id,
            'parent_id': parent_id,
            'platform': session_platform or platform,
            'device_id': session_device_id,
        }
    except Exception:
        return None
    finally:
        conn.close()

def _socket_identity(data=None):
    identity = socket_identities.get(request.sid)
    if identity is None:
        identity = _resolve_socket_identity(data=data)
        if identity:
            socket_identities[request.sid] = identity
    return identity

def register_socket_handlers(socketio):
    @socketio.on('connect')
    def handle_connect(auth=None):
        identity = _resolve_socket_identity(auth=auth)
        if identity is None:
            return False
        socket_identities[request.sid] = identity
        return True

    @socketio.on('disconnect')
    def handle_disconnect(reason=None):
        socket_identities.pop(request.sid, None)
        with socket_state_lock:
            session_ids = socket_live_sessions.pop(request.sid, set())
        for session_id in session_ids:
            if _end_live_session(session_id, 'participant_disconnected'):
                socketio.emit(
                    'live_feed_status',
                    {'session_id': session_id, 'status': 'ended', 'reason': 'participant_disconnected'},
                    room=f'live_feed_{session_id}',
                )

    @socketio.on('join_super_admin')
    def handle_join_super_admin(data=None):
        identity = _socket_identity(data)
        if not identity or identity['role'] != 'super_admin':
            return {'error': 'forbidden'}, 403
        join_room('super_admin')
        return {'status': 'joined', 'room': 'super_admin'}

    @socketio.on('join_vendor')
    def handle_join_vendor(data=None):
        identity = _socket_identity(data)
        if not identity:
            return {'error': 'unauthorized'}, 401
        if identity['role'] == 'parent':
            return {'error': 'forbidden'}, 403
        requested = (data or {}).get('vendor_id')
        vendor_id = requested if identity['role'] == 'super_admin' and requested else identity['vendor_id']
        if vendor_id is None:
            return {'error': 'vendor_id required'}, 400
        if identity['role'] != 'super_admin' and requested is not None and str(requested) != str(vendor_id):
            return {'error': 'forbidden'}, 403
        join_room(f"vendor_{vendor_id}")
        # Reconnecting kiosks may have missed changes while either side was
        # offline. Notify only this authenticated socket so existing Android
        # clients immediately run their cursor-based authoritative sync.
        socketio.emit(
            'persons_updated',
            {'vendor_id': vendor_id, 'action': 'reconcile'},
            room=request.sid,
        )
        socketio.emit(
            'attendance_state_sync_required',
            {'vendor_id': vendor_id},
            room=request.sid,
        )
        return {'status': 'joined', 'room': f'vendor_{vendor_id}'}

    @socketio.on('join_stream')
    def handle_join_stream(data=None):
        identity = _socket_identity(data)
        if not identity:
            return {'error': 'unauthorized'}, 401
        if identity['role'] == 'parent':
            return {'error': 'forbidden'}, 403
        requested = (data or {}).get('vendor_id')
        vendor_id = requested if identity['role'] == 'super_admin' and requested else identity['vendor_id']
        if vendor_id is None or (identity['role'] != 'super_admin' and requested is not None and str(requested) != str(vendor_id)):
            return {'error': 'forbidden'}, 403
        join_room(f"stream_{vendor_id}")
        return {'status': 'joined', 'room': f"stream_{vendor_id}"}

    @socketio.on('leave_stream')
    def handle_leave_stream(data=None):
        identity = _socket_identity(data)
        if not identity:
            return {'error': 'unauthorized'}, 401
        requested = (data or {}).get('vendor_id')
        vendor_id = requested if identity['role'] == 'super_admin' and requested else identity['vendor_id']
        if vendor_id is None or (identity['role'] != 'super_admin' and requested is not None and str(requested) != str(vendor_id)):
            return {'error': 'forbidden'}, 403
        leave_room(f"stream_{vendor_id}")
        return {'status': 'left', 'room': f"stream_{vendor_id}"}

    @socketio.on('stream_frame')
    def handle_stream_frame(data=None):
        try:
            identity = _socket_identity(data)
            if not identity:
                return {'error': 'unauthorized'}, 401
            if not data or not isinstance(data, dict):
                return {'error': 'invalid payload'}, 400
            image_data = data.get('image')
            if not isinstance(image_data, str) or not image_data:
                return {'error': 'image required'}, 400
            if len(image_data) > MAX_STREAM_FRAME_CHARS:
                return {'error': 'image payload too large'}, 413

            requested_vendor_id = data.get('vendor_id')
            vendor_id = requested_vendor_id if identity['role'] == 'super_admin' and requested_vendor_id else identity['vendor_id']
            if vendor_id is None or (identity['role'] != 'super_admin' and requested_vendor_id is not None and str(requested_vendor_id) != str(vendor_id)):
                return {'error': 'forbidden'}, 403
            device_id = data.get('device_id') or 'default'
            device_name = data.get('device_name') or f"Device {device_id}"
            vendor_id = int(vendor_id)

            if vendor_id not in latest_frames:
                latest_frames[vendor_id] = {}

            latest_frames[vendor_id][str(device_id)] = {
                "data": image_data,
                "timestamp": datetime.now(),
                "source_ip": request.headers.get('X-Forwarded-For', request.remote_addr),
                "device_name": device_name
            }

            payload = {
                "vendor_id": vendor_id,
                "device_id": str(device_id),
                "device_name": device_name,
                "image": image_data
            }
            socketio.emit('frame_update', payload, room=f"stream_{vendor_id}")
            socketio.emit('frame_update', payload, room=f"vendor_{vendor_id}")
            socketio.emit('frame_update', payload, room='super_admin')
            return {'status': 'ok'}
        except Exception:
            return {'error': 'unable to process frame'}, 500

    @socketio.on('webrtc_signal')
    def handle_webrtc_signal(data=None):
        # Tenant-wide WebRTC relaying could expose a camera offer to unrelated
        # sockets. All clients must use the session-scoped live_feed_* events.
        return {'error': 'legacy WebRTC signalling is disabled'}, 410

    @socketio.on('register_live_device')
    def handle_register_live_device(data=None):
        identity = _socket_identity(data)
        if not identity or identity.get('platform') not in ('mobile', 'kiosk'):
            return {'error': 'mobile device authentication required'}, 403
        device_id = str((data or {}).get('device_id') or '').strip()
        if not device_id or len(device_id) > 255:
            return {'error': 'valid device_id required'}, 400
        if str(identity.get('device_id') or '') != device_id:
            return {'error': 'device identity does not match this session'}, 403
        vendor_id = identity.get('vendor_id')
        conn = get_db_connection()
        try:
            c = conn.cursor()
            c.execute(
                "SELECT 1 FROM vendor_devices WHERE vendor_id = ? AND device_id = ? LIMIT 1",
                (vendor_id, device_id),
            )
            if not c.fetchone():
                return {'error': 'device is not registered'}, 403
        finally:
            conn.close()
        join_room(f'live_device_{vendor_id}_{device_id}')
        return {'status': 'ready', 'device_id': device_id}

    @socketio.on('live_feed_request')
    def handle_live_feed_request(data=None):
        identity = _socket_identity(data)
        if not identity or identity.get('role') not in LIVE_FEED_VIEWER_ROLES:
            return {'error': 'live-feed permission required'}, 403
        if not isinstance(data, dict):
            return {'error': 'invalid request'}, 400
        device_id = str(data.get('device_id') or '').strip()
        if not device_id or len(device_id) > 255:
            return {'error': 'valid device_id required'}, 400
        requested_vendor_id = data.get('vendor_id')
        if identity.get('role') == 'super_admin':
            try:
                vendor_id = int(requested_vendor_id)
            except (TypeError, ValueError):
                return {'error': 'valid vendor_id required'}, 400
        else:
            vendor_id = identity.get('vendor_id')
            if requested_vendor_id is not None and str(requested_vendor_id) != str(vendor_id):
                return {'error': 'cross-tenant live feed is forbidden'}, 403

        now = datetime.utcnow()
        duration_seconds = _live_feed_duration_seconds()
        expires_at = now + timedelta(seconds=duration_seconds)
        session_id = str(uuid.uuid4())
        conn = get_db_connection()
        try:
            c = conn.cursor()
            c.execute(
                "SELECT 1 FROM vendor_devices WHERE vendor_id = ? AND device_id = ? LIMIT 1",
                (vendor_id, device_id),
            )
            if not c.fetchone():
                return {'error': 'device not found'}, 404
            c.execute(
                """UPDATE live_feed_sessions
                      SET status = 'ended', ended_at = ?, end_reason = 'expired'
                    WHERE vendor_id = ? AND device_id = ?
                      AND status IN ('requested', 'accepted', 'connecting', 'live')
                      AND expires_at <= ?""",
                (now, vendor_id, device_id, now),
            )
            c.execute(
                """INSERT INTO live_feed_sessions
                       (id, vendor_id, device_id, viewer_username, viewer_role,
                        status, requested_at, expires_at, viewer_ip)
                     VALUES (?, ?, ?, ?, ?, 'requested', ?, ?, ?)""",
                (
                    session_id, vendor_id, device_id, identity['username'],
                    identity['role'], now, expires_at, _client_ip(),
                ),
            )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            # The partial unique index makes the one-viewer rule atomic.
            if 'unique' in str(exc).lower() or 'duplicate' in str(exc).lower():
                return {'error': 'this device already has an active live viewer'}, 409
            logger.warning('Unable to create live feed session', exc_info=True)
            return {'error': 'unable to start live feed'}, 500
        finally:
            conn.close()

        join_room(f'live_feed_{session_id}')
        _track_live_session(session_id)
        payload = {
            'session_id': session_id,
            'vendor_id': vendor_id,
            'device_id': device_id,
            'expires_at': expires_at.isoformat() + 'Z',
            'max_duration_seconds': duration_seconds,
            'ice_servers': _live_feed_ice_servers(),
        }
        socketio.emit(
            'live_feed_requested',
            payload,
            room=f'live_device_{vendor_id}_{device_id}',
        )
        return {'status': 'requested', **payload}

    @socketio.on('live_feed_response')
    def handle_live_feed_response(data=None):
        identity = _socket_identity(data)
        if not identity or not isinstance(data, dict):
            return {'error': 'unauthorized'}, 401
        session_id = str(data.get('session_id') or '').strip()
        accepted = data.get('accepted') is True
        if not session_id:
            return {'error': 'session_id required'}, 400
        conn = get_db_connection()
        try:
            c = conn.cursor()
            row = _load_live_session(c, session_id)
            if not _is_live_session_participant(identity, row):
                return {'error': 'forbidden'}, 403
            if identity.get('platform') not in ('mobile', 'kiosk'):
                return {'error': 'device response required'}, 403
            current_status = _row_value(row, 'status', 5)
            if current_status != 'requested':
                return {'error': 'session is no longer waiting'}, 409
            expires_at = parse_db_datetime(_row_value(row, 'expires_at', 6))
            if not expires_at or expires_at <= datetime.utcnow():
                c.execute(
                    """UPDATE live_feed_sessions
                          SET status = 'ended', ended_at = ?, end_reason = 'expired'
                        WHERE id = ? AND status = 'requested'""",
                    (datetime.utcnow(), session_id),
                )
                conn.commit()
                return {'error': 'session expired'}, 409
            if accepted:
                c.execute(
                    """UPDATE live_feed_sessions
                          SET status = 'accepted', accepted_at = ?, device_ip = ?
                        WHERE id = ? AND status = 'requested'""",
                    (datetime.utcnow(), _client_ip(), session_id),
                )
                new_status = 'accepted'
            else:
                c.execute(
                    """UPDATE live_feed_sessions
                          SET status = 'rejected', ended_at = ?, end_reason = ?
                        WHERE id = ? AND status = 'requested'""",
                    (datetime.utcnow(), str(data.get('reason') or 'device_rejected')[:255], session_id),
                )
                new_status = 'rejected'
            if not c.rowcount:
                conn.rollback()
                return {'error': 'session state changed'}, 409
            conn.commit()
        finally:
            conn.close()
        if accepted:
            join_room(f'live_feed_{session_id}')
            _track_live_session(session_id)
        socketio.emit(
            'live_feed_status',
            {
                'session_id': session_id,
                'status': new_status,
                'reason': None if accepted else str(data.get('reason') or 'device_rejected')[:255],
                'ice_servers': _live_feed_ice_servers(),
            },
            room=f'live_feed_{session_id}',
        )
        return {'status': new_status}

    @socketio.on('live_feed_signal')
    def handle_live_feed_signal(data=None):
        identity = _socket_identity(data)
        if not identity or not isinstance(data, dict):
            return {'error': 'unauthorized'}, 401
        session_id = str(data.get('session_id') or '').strip()
        signal_type = str(data.get('type') or '').strip().lower()
        signal = data.get('signal')
        if signal_type not in ('offer', 'answer', 'candidate') or not isinstance(signal, dict):
            return {'error': 'invalid WebRTC signal'}, 400
        serialized_size = len(json.dumps(signal, separators=(',', ':')))
        max_size = 131072 if signal_type in ('offer', 'answer') else 8192
        if serialized_size > max_size:
            return {'error': 'WebRTC signal is too large'}, 413
        conn = get_db_connection()
        try:
            c = conn.cursor()
            row = _load_live_session(c, session_id)
            if not _is_live_session_participant(identity, row):
                return {'error': 'forbidden'}, 403
            status = _row_value(row, 'status', 5)
            expires_at = parse_db_datetime(_row_value(row, 'expires_at', 6))
            if status not in ('accepted', 'connecting', 'live') or not expires_at or expires_at <= datetime.utcnow():
                return {'error': 'live feed session is not active'}, 409
            sender_is_device = identity.get('platform') in ('mobile', 'kiosk')
            if (signal_type == 'offer' and sender_is_device) or (signal_type == 'answer' and not sender_is_device):
                return {'error': 'invalid WebRTC signalling direction'}, 403
            if status == 'accepted':
                c.execute(
                    "UPDATE live_feed_sessions SET status = 'connecting' WHERE id = ? AND status = 'accepted'",
                    (session_id,),
                )
                conn.commit()
        finally:
            conn.close()
        socketio.emit(
            'live_feed_signal',
            {
                'session_id': session_id,
                'type': signal_type,
                'signal': signal,
                'sender': 'device' if sender_is_device else 'viewer',
            },
            room=f'live_feed_{session_id}',
            skip_sid=request.sid,
        )
        return {'status': 'relayed'}

    @socketio.on('live_feed_state')
    def handle_live_feed_state(data=None):
        identity = _socket_identity(data)
        if not identity or not isinstance(data, dict):
            return {'error': 'unauthorized'}, 401
        session_id = str(data.get('session_id') or '').strip()
        state = str(data.get('status') or '').strip().lower()
        if state not in ('connecting', 'live'):
            return {'error': 'invalid state'}, 400
        connection_type = str(data.get('connection_type') or 'unknown').lower()
        if connection_type not in ('direct', 'relay', 'unknown'):
            connection_type = 'unknown'
        conn = get_db_connection()
        try:
            c = conn.cursor()
            row = _load_live_session(c, session_id)
            if not _is_live_session_participant(identity, row):
                return {'error': 'forbidden'}, 403
            expires_at = parse_db_datetime(_row_value(row, 'expires_at', 6))
            if not expires_at or expires_at <= datetime.utcnow():
                return {'error': 'live feed session expired'}, 409
            connected_at = datetime.utcnow() if state == 'live' else None
            c.execute(
                """UPDATE live_feed_sessions
                      SET status = ?, connected_at = COALESCE(connected_at, ?), connection_type = ?
                    WHERE id = ? AND status IN ('accepted', 'connecting', 'live')""",
                (state, connected_at, connection_type, session_id),
            )
            conn.commit()
        finally:
            conn.close()
        socketio.emit(
            'live_feed_status',
            {'session_id': session_id, 'status': state, 'connection_type': connection_type},
            room=f'live_feed_{session_id}',
        )
        return {'status': state}

    @socketio.on('live_feed_stop')
    def handle_live_feed_stop(data=None):
        identity = _socket_identity(data)
        if not identity or not isinstance(data, dict):
            return {'error': 'unauthorized'}, 401
        session_id = str(data.get('session_id') or '').strip()
        conn = get_db_connection()
        try:
            c = conn.cursor()
            row = _load_live_session(c, session_id)
            if not _is_live_session_participant(identity, row):
                return {'error': 'forbidden'}, 403
        finally:
            conn.close()
        reason = str(data.get('reason') or 'stopped_by_participant')[:255]
        _end_live_session(session_id, reason)
        socketio.emit(
            'live_feed_status',
            {'session_id': session_id, 'status': 'ended', 'reason': reason},
            room=f'live_feed_{session_id}',
        )
        leave_room(f'live_feed_{session_id}')
        return {'status': 'ended'}

    @socketio.on('join_parent')
    def handle_join_parent(data=None):
        identity = _socket_identity(data)
        if not identity or identity['role'] != 'parent' or not identity.get('parent_id'):
            return {'error': 'forbidden'}, 403
        parent_id = identity['parent_id']
        join_room(f"parent_{parent_id}")
        return {'status': 'joined', 'room': f'parent_{parent_id}'}

    @socketio.on('join_student_number')
    def handle_join_student_number(data=None):
        try:
            identity = _socket_identity(data)
            if not identity or identity.get('vendor_id') is None:
                return {'error': 'unauthorized'}, 401
            student_number = None
            if data and isinstance(data, dict):
                student_number = str(data.get('student_number') or '').strip()
            if not student_number:
                return {'error': 'student_number required'}, 400
            conn = get_db_connection()
            c = conn.cursor()
            c.execute("SELECT custom_data FROM faces WHERE vendor_id = ? AND custom_data IS NOT NULL", (identity['vendor_id'],))
            found = False
            for row in c.fetchall():
                try:
                    raw = row['custom_data'] if hasattr(row, 'keys') else row[0]
                    custom = json.loads(raw or '{}')
                    candidate = str(custom.get('student_number') or custom.get('roll_number') or custom.get('admission_number') or custom.get('student_id') or '').strip()
                    if candidate == student_number:
                        found = True
                        break
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
            conn.close()
            if not found:
                return {'error': 'student not found'}, 404
            join_room(f"student_{identity['vendor_id']}_{student_number}")
            try:
                fcm_token = None
                vendor_id = identity['vendor_id']
                if data and isinstance(data, dict):
                    fcm_token = str(data.get('fcm_token') or '').strip()
                if fcm_token:
                    conn = get_db_connection()
                    c = conn.cursor()
                    c.execute("""CREATE TABLE IF NOT EXISTS parent_tokens
                                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                                  vendor_id INTEGER,
                                  student_number TEXT,
                                  token TEXT UNIQUE,
                                  created_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
                    if vendor_id:
                        try:
                            c.execute("INSERT OR IGNORE INTO parent_tokens (vendor_id, student_number, token) VALUES (?, ?, ?)", (vendor_id, student_number, fcm_token))
                            conn.commit()
                        except Exception:
                            pass
                    conn.close()
            except Exception:
                pass
            return {'status': 'joined', 'room': f'student_{identity["vendor_id"]}_{student_number}'}
        except Exception:
            return {'error': 'unable to join student channel'}, 500

def start_socket_background_tasks(socketio):
    """Background tasks for Socket.IO that need the socketio instance."""
    
    def cleanup_inactive_streams():
        """Background task to remove stale streams and update stats."""
        last_active_count = -1
        while True:
            socketio.sleep(5) # Sleep 5 seconds
            try:
                current_time = datetime.now()
                stale_threshold = timedelta(seconds=30)
                vendors_to_remove = []
                active_count = 0
                for v_id in list(latest_frames.keys()):
                    devices = latest_frames[v_id]
                    devices_to_remove = []
                    for d_id, data in devices.items():
                        ts = data['timestamp']
                        if isinstance(ts, str):
                            try:
                                ts = datetime.fromisoformat(ts)
                            except Exception:
                                ts = current_time
                        if current_time - ts > stale_threshold:
                            devices_to_remove.append(d_id)
                        else:
                            active_count += 1
                    for d_id in devices_to_remove:
                        del devices[d_id]
                    if not devices:
                        vendors_to_remove.append(v_id)
                for v_id in vendors_to_remove:
                    del latest_frames[v_id]
                if active_count != last_active_count:
                    last_active_count = active_count
                    socketio.emit('active_devices_update', {'count': active_count}, room='super_admin')
            except Exception as e:
                pass

    def check_subscriptions_periodically():
        """Background task to proactively logout vendors with expired plans."""
        from utils import check_vendor_status
        while True:
            socketio.sleep(60) # Check every 1 minute
            try:
                # This would need a list of active vendor IDs to check.
                # For now, let's just use the ones in latest_frames as a proxy
                active_vendor_ids = list(latest_frames.keys())
                for v_id in active_vendor_ids:
                    is_allowed, reason = check_vendor_status(v_id)
                    if not is_allowed:
                        socketio.emit('force_logout', {'vendor_id': v_id, 'reason': reason}, room=f"vendor_{v_id}")
            except Exception:
                pass

    def expire_live_feed_sessions():
        while True:
            socketio.sleep(5)
            conn = get_db_connection()
            try:
                now = datetime.utcnow()
                c = conn.cursor()
                c.execute(
                    """SELECT id FROM live_feed_sessions
                        WHERE status IN ('requested', 'accepted', 'connecting', 'live')
                          AND expires_at <= ?""",
                    (now,),
                )
                expired = [str(_row_value(row, 'id', 0)) for row in c.fetchall()]
                c.execute(
                    """UPDATE live_feed_sessions
                          SET status = 'ended', ended_at = ?, end_reason = 'expired'
                        WHERE status IN ('requested', 'accepted', 'connecting', 'live')
                          AND expires_at <= ?""",
                    (now, now),
                )
                conn.commit()
                for session_id in expired:
                    socketio.emit(
                        'live_feed_status',
                        {'session_id': session_id, 'status': 'ended', 'reason': 'expired'},
                        room=f'live_feed_{session_id}',
                    )
            except Exception:
                conn.rollback()
                logger.warning('Unable to expire live feed sessions', exc_info=True)
            finally:
                conn.close()

    socketio.start_background_task(cleanup_inactive_streams)
    socketio.start_background_task(check_subscriptions_periodically)
    socketio.start_background_task(expire_live_feed_sessions)
