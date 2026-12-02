import os
import json
import threading
import logging
import time

from services.student_lifecycle_service import is_active_hostel_resident

logger = logging.getLogger("notifications")

# --- FCM v1 (firebase-admin SDK) ---
# Set GOOGLE_APPLICATION_CREDENTIALS=/path/to/serviceAccountKey.json
# OR set FIREBASE_CREDENTIALS_JSON='{ ... full JSON ... }' as an env var
# Then set FIREBASE_PROJECT_ID to your Firebase project ID.
#
# --- FCM Legacy fallback (deprecated by Google, June 2024) ---
# Set FIREBASE_SERVER_KEY=<key from Firebase Console → Project Settings → Cloud Messaging>
# Only used if firebase-admin is NOT configured.

FIREBASE_PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "")
FIREBASE_SERVER_KEY = os.environ.get("FIREBASE_SERVER_KEY", "")  # legacy fallback

_firebase_app = None
_firebase_init_attempted = False


def _try_init_firebase():
    global _firebase_app, _firebase_init_attempted
    if _firebase_init_attempted:
        return _firebase_app
    _firebase_init_attempted = True
    if not FIREBASE_PROJECT_ID:
        return None
    try:
        import firebase_admin
        from firebase_admin import credentials as fb_creds

        if firebase_admin._apps:
            _firebase_app = firebase_admin.get_app()
            return _firebase_app

        # Priority 1: inline JSON env var (good for Railway/Render secrets)
        inline_json = os.environ.get("FIREBASE_CREDENTIALS_JSON", "").strip()
        if inline_json:
            cred = fb_creds.Certificate(json.loads(inline_json))
        else:
            # Priority 2: file path via GOOGLE_APPLICATION_CREDENTIALS (standard ADC)
            path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "firebase-credentials.json")
            if not os.path.isfile(path):
                logger.warning("FCM v1: No credentials found. Set FIREBASE_CREDENTIALS_JSON or GOOGLE_APPLICATION_CREDENTIALS.")
                return None
            cred = fb_creds.Certificate(path)

        _firebase_app = firebase_admin.initialize_app(cred)
        logger.info("FCM v1: firebase-admin initialized for project '%s'", FIREBASE_PROJECT_ID)
        return _firebase_app
    except ImportError:
        logger.warning("FCM v1: firebase-admin not installed. Run: pip install firebase-admin")
    except Exception as e:
        logger.warning("FCM v1: init failed — %s", e)
    return None


def _send_fcm_v1(fcm_token: str, title: str, body: str, data: dict = None) -> bool:
    """Send via FCM v1 API using firebase-admin SDK."""
    app = _try_init_firebase()
    if not app:
        return False
    try:
        from firebase_admin import messaging
        android_config = messaging.AndroidConfig(
            priority="high",
            notification=messaging.AndroidNotification(
                channel_id="parent_attendance_alert",
                sound="default",
                priority="max",
                visibility="public",
                tag="attendance_alert",
            ),
        )
        # Send as combined message: system auto-shows when app is closed,
        # onMessageReceived fires when app is foreground.
        notification_data = {str(k): str(v) for k, v in (data or {}).items()}
        notification_data.setdefault("type", "attendance")
        notification_data["channel_id"] = "parent_attendance_alert"
        msg = messaging.Message(
            notification=messaging.Notification(title=title, body=body),
            android=android_config,
            data=notification_data,
            token=fcm_token,
        )
        response = messaging.send(msg)
        logger.info("FCM v1 sent: %s → %s...", response, fcm_token[:10])
        return True
    except Exception as e:
        logger.warning("FCM v1 send failed: %s", e)
        return False


def _send_fcm_legacy(fcm_token: str, title: str, body: str, data: dict = None) -> bool:
    """Legacy FCM HTTP API fallback (Google shut it down June 2024; use v1 if possible)."""
    if not FIREBASE_SERVER_KEY:
        return False
    try:
        import requests as _req
        payload = {
            "to": fcm_token,
            "priority": "high",
            "time_to_live": 3600,
            "notification": {
                "title": title,
                "body": body,
                "sound": "default",
                "tag": "attendance_alert",
                "android_channel_id": "parent_attendance_alert",
            },
            "android": {
                "priority": "high",
                "notification": {
                    "channel_id": "parent_attendance_alert",
                    "sound": "default",
                    "priority": "max",
                    "visibility": "public",
                    "tag": "attendance_alert",
                },
            },
            "data": {
                "type": "attendance",
                "channel_id": "parent_attendance_alert",
                **{str(k): str(v) for k, v in (data or {}).items()},
            },
        }
        resp = _req.post(
            "https://fcm.googleapis.com/fcm/send",
            headers={
                "Authorization": f"key={FIREBASE_SERVER_KEY}",
                "Content-Type": "application/json",
            },
            data=json.dumps(payload),
            timeout=8,
        )
        ok = resp.status_code == 200
        if not ok:
            logger.warning("FCM legacy failure %s: %s", resp.status_code, resp.text[:200])
        else:
            logger.info("FCM legacy sent to %s...", fcm_token[:10])
        return ok
    except Exception as e:
        logger.warning("FCM legacy send failed: %s", e)
        return False


def send_fcm_notification(fcm_token: str, title: str, body: str, data: dict = None) -> bool:
    """Send FCM push notification. Tries v1 API first, falls back to legacy."""
    if not fcm_token:
        return False
    # v1 API preferred (works even when app is fully closed)
    if FIREBASE_PROJECT_ID:
        return _send_fcm_v1(fcm_token, title, body, data)
    # Legacy fallback
    if FIREBASE_SERVER_KEY:
        return _send_fcm_legacy(fcm_token, title, body, data)
    logger.warning("FCM: No credentials configured. Set FIREBASE_PROJECT_ID + FIREBASE_CREDENTIALS_JSON (v1) or FIREBASE_SERVER_KEY (legacy).")
    return False


def send_fcm_data_only(fcm_token: str, data: dict = None) -> bool:
    """Send high-priority data-only message to wake up background service on Android."""
    if not fcm_token:
        return False
    data_payload = {str(k): str(v) for k, v in (data or {}).items()}
    # Try FCM v1 first
    app = _try_init_firebase()
    if app:
        try:
            from firebase_admin import messaging
            import datetime
            android_config = messaging.AndroidConfig(
                priority="high",
                ttl=datetime.timedelta(days=1),
            )
            msg = messaging.Message(
                android=android_config,
                data=data_payload,
                token=fcm_token,
            )
            messaging.send(msg)
            logger.info("FCM v1 data-only sent to %s...", fcm_token[:10])
            return True
        except Exception as e:
            logger.warning("FCM v1 data-only failed: %s", e)

    # Legacy fallback
    if FIREBASE_SERVER_KEY:
        try:
            import requests as _req
            payload = {
                "to": fcm_token,
                "priority": "high",
                "time_to_live": 86400,
                "data": data_payload,
            }
            resp = _req.post(
                "https://fcm.googleapis.com/fcm/send",
                headers={
                    "Authorization": f"key={FIREBASE_SERVER_KEY}",
                    "Content-Type": "application/json",
                },
                data=json.dumps(payload),
                timeout=8,
            )
            return resp.status_code == 200
        except Exception as e:
            logger.warning("FCM legacy data-only failed: %s", e)
    return False


def send_face_sync_fcm(vendor_id, action: str, person_id=None, seq=None):
    """Notify vendor devices via high-priority FCM data message that faces changed.
    
    Spawns background thread to avoid blocking HTTP response.
    """
    if not vendor_id:
        return

    def _worker():
        try:
            try:
                from utils import get_db_connection
            except ImportError:
                from .utils import get_db_connection
            conn = get_db_connection()
            c = conn.cursor()
            is_pg = getattr(conn, "_is_pg", False)
            ph = "%s" if is_pg else "?"
            
            # Query registered device tokens for this vendor
            c.execute(f"SELECT DISTINCT fcm_token FROM vendor_device_tokens WHERE vendor_id = {ph} AND fcm_token IS NOT NULL AND fcm_token != ''", (vendor_id,))
            rows = c.fetchall() or []
            tokens = [r[0] if isinstance(r, (list, tuple)) else r.get("fcm_token") for r in rows]
            conn.close()

            if not tokens:
                return

            data = {
                "action": str(action),
                "person_id": str(person_id or ""),
                "seq": str(seq or ""),
                "vendor_id": str(vendor_id),
            }
            for tok in set(tokens):
                if tok:
                    send_fcm_data_only(tok, data)
        except Exception as exc:
            logger.warning("[FCM_SYNC] send_face_sync_fcm failed for vendor %s: %s", vendor_id, exc)

    threading.Thread(target=_worker, daemon=True).start()


def notify_parent_async(
    person_id, vendor_id, title: str, body: str, data: dict = None,
    *, _local=False, _wait=False,
):
    """Fire-and-forget notification to parent(s) linked to the student.

    Delivery layers:
      1. Socket.IO  — instant when app is open / service running
      2. FCM push   — reaches device even when app is fully closed (requires Firebase setup)
    """
    outcome = {"delivered": False, "error": None}

    def _worker():
        try:
            try:
                from utils import get_db_connection
            except ImportError:
                from .utils import get_db_connection
            conn = get_db_connection()
            c = conn.cursor()
            is_pg = getattr(conn, "_is_pg", False)
            ph = "%s" if is_pg else "?"

            # A notification may wait in the broker while the resident is
            # graduated, suspended, or moved out. Re-check at delivery time so
            # stale queued work can never notify a former resident's parent.
            c.execute(f"""
                SELECT student_status, hostel_status, login_enabled
                FROM faces
                WHERE id = {ph} AND vendor_id = {ph}
            """, (person_id, vendor_id))
            lifecycle = c.fetchone()
            if not lifecycle or not is_active_hostel_resident(
                lifecycle[0], lifecycle[1], lifecycle[2]
            ):
                conn.close()
                outcome["skipped"] = True
                outcome["reason"] = "Student is not active"
                logger.info(
                    "Parent notification skipped for inactive resident vendor=%s person=%s",
                    vendor_id,
                    person_id,
                )
                return

            # Find parents linked to this student
            c.execute(f"""
                SELECT pu.id, pu.fcm_token, pu.student_number
                FROM student_parents sp
                JOIN parent_users pu ON pu.id = sp.parent_id
                WHERE sp.person_id = {ph} AND sp.vendor_id = {ph}
            """, (person_id, vendor_id))
            links = c.fetchall() or []

            # Self-healing: if no explicit link, look up by student_number in faces
            if not links:
                c.execute(f"SELECT phone, custom_data FROM faces WHERE id = {ph}", (person_id,))
                found = c.fetchone()
                if found:
                    # sqlite3.Row is indexable but does not implement dict.get().
                    # Both SQLite rows and psycopg2 DictRows preserve this
                    # query's column order.
                    s_cd = found[1]
                    try:
                        from utils import extract_student_number_from_custom_data
                    except ImportError:
                        from .utils import extract_student_number_from_custom_data
                    s_num = extract_student_number_from_custom_data(s_cd, search_term=None)
                    if s_num:
                        c.execute(
                            f"SELECT id, fcm_token, student_number FROM parent_users WHERE vendor_id = {ph} AND student_number = {ph}",
                            (vendor_id, s_num),
                        )
                        links = c.fetchall() or []

            parent_ids, fcm_tokens, student_numbers = [], [], []
            for row in links:
                pid, token, sn = row[0], row[1], row[2]
                if pid:   parent_ids.append(pid)
                if token: fcm_tokens.append(token)
                if sn:    student_numbers.append(sn)

            conn.close()

            # Layer 1 — Socket.IO (instant, requires app process to be running)
            try:
                try:
                    from app import socketio
                except ImportError:
                    from .app import socketio
                payload = {
                    "title": title,
                    "body": body,
                    "data": data or {},
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                for pid in set(parent_ids):
                    socketio.emit("new_notification", payload, room=f"parent_{pid}")
                for sn in set(student_numbers):
                    socketio.emit("new_notification", payload, room=f"student_{vendor_id}_{sn}")
                logger.info("Socket notification emitted to %d parents", len(parent_ids))
            except Exception as se:
                logger.debug("Socket emission skipped/failed: %s", se)

            # Layer 2 — FCM push (works even when app is fully closed)
            for token in set(fcm_tokens):
                send_fcm_notification(token, title, body, data)

            outcome["delivered"] = True

        except Exception as e:
            outcome["error"] = str(e)
            logger.warning("notify_parent_async error: %s", e)

    def _dispatch():
        if not _local:
            try:
                from tasks import deliver_parent_notification_task
                if hasattr(deliver_parent_notification_task, "apply_async"):
                    # Broker connection establishment can block for many
                    # seconds during an outage.  It therefore belongs in this
                    # background thread, never in an attendance HTTP request.
                    deliver_parent_notification_task.apply_async(
                        args=[person_id, vendor_id, title, body, data or {}],
                        queue="notifications",
                        ignore_result=True,
                        retry=False,
                    )
                    outcome["queued"] = True
                    return
            except Exception as exc:
                logger.warning("Notification queue unavailable; using local fallback: %s", exc)
        _worker()

    thread = threading.Thread(target=_dispatch, daemon=not _wait)
    thread.start()
    if _wait:
        thread.join()
        if outcome["error"]:
            raise RuntimeError(outcome["error"])
    return {"queued": True} if not _wait else outcome
