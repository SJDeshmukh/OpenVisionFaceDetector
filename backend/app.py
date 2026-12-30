import os
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"
import sys
import base64
import json
import sqlite3
import threading
import time
import psutil
import glob
import shutil
from dotenv import load_dotenv

# --- Basic Path Setup ---
_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_BACKEND_DIR)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)
# Also add project root if needed for packages like multiple_face_detection
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

load_dotenv()

# --- Internal Imports (Now safe since paths are set) ---
from utils import (
    LOW_RAM_MODE, DET_MAX_SIDE_DEFAULT, USE_FAISS, _faiss, _FAISS_LOCK, 
    _VENDOR_EMB_CACHE, get_db_connection, 
    _run, postgres_available, DATABASE_URL,
    log_audit, ensure_audit_logs_table, vendor_has_feature, 
    _ensure_class_batch_tables, _now_ts, check_vendor_status,
    BUNDLE_FEATURES, ALL_FEATURES, REGISTRATION_TEMPLATES
)
import db_factory
DB_TYPE = db_factory.DB_TYPE
from db_factory import get_table_columns
from services.attendance_service import calculate_daily_hours, calculate_arrival_status, calculate_expected_hours
from services.face_service import (
    _detect_faces_from_bytes, _ensure_vendor_emb_cache, _suggest_from_cache, 
    _extract_structural_vector, _decode_data_uri_to_rgb, _normalize_vec
)

# --- Standard Library & Framework Imports ---
from flask import Flask, Blueprint, request, jsonify, render_template, send_from_directory, abort
from flask_cors import CORS
from flask_socketio import SocketIO, join_room, leave_room
from origin_policy import get_allowed_web_origins
import cv2
import numpy as np

# --- 3D STRUCTURAL INTEGRATION ---
import sys
_mesh_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "standalone_live_mesh")
if _mesh_dir not in sys.path:
    sys.path.append(_mesh_dir)

try:
    from standalone_live_mesh.inference import get_realtime_engine
except ImportError as e:
    print(f"[3DDFA] import error: {e}", flush=True)
    def get_realtime_engine(): return None
except Exception as e:
    print(f"[3DDFA] other error: {e}", flush=True)
    def get_realtime_engine(): return None

# ----------------------------------

import sys as _sys
# Ensure project root is importable so `multiple_face_detection` can be imported as a package
try:
    _BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _BASE_DIR not in _sys.path:
        _sys.path.insert(0, _BASE_DIR)
except Exception:
    pass
try:
    from flask_compress import Compress
except Exception:
    class Compress:
        def __init__(self, *args, **kwargs): pass
# Using native threading (eventlet removed for stability)

def _run_in_native_thread(fn, *args, **kwargs):
    """Run a function in a native OS thread.
    Uses Python's threading since eventlet is removed."""
    threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start()

from services.llm_service import generate_greeting
import uuid
import time
try:
    import redis
except Exception:
    redis = None
# Reduce native thread usage to avoid OpenMP mutex init failures on small instances
try:
    import cv2 as _cv2_i
    try:
        _cv2_i.setNumThreads(int(os.environ.get("OPENCV_NUM_THREADS", "1") or "1"))
    except Exception:
        pass
except Exception:
    pass
try:
    from threadpoolctl import threadpool_limits as _tpl_limits
    _tpl_limits(limits=int(os.environ.get("BLAS_NUM_THREADS", "1") or "1"))
except Exception:
    pass
try:
    from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
except Exception:
    class _DummyMetric:
        def labels(self, **kwargs): return self
        def inc(self, *args, **kwargs): pass
        def observe(self, *args, **kwargs): pass
    Counter = Histogram = None
    def generate_latest(*args, **kwargs): return b""
    CONTENT_TYPE_LATEST = "text/plain"
from functools import wraps
from storage import upload_base64_image, presigned_url_for_key, OBJECT_STORAGE_ENABLED
from werkzeug.security import generate_password_hash, check_password_hash
try:
    from celery_app import celery
except Exception:
    celery = None
from datetime import datetime, timedelta
from collections import defaultdict
from datetime import date
from functools import wraps
from itsdangerous import URLSafeTimedSerializer
try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except Exception:
    psycopg2 = None
    class RealDictCursor: pass

from socket_handlers import register_socket_handlers, start_socket_background_tasks, latest_frames
from background_tasks import start_background_tasks, start_archival_thread
from database.bootstrap import bootstrap_db, ensure_versioned_postgres_schema
from middleware.handlers import setup_middleware, track_metrics, rate_limit
# from config import BASE_URL, FRONTEND_URL # Removed config.py per user request

from db_factory import init_db_sqlalchemy
from werkzeug.middleware.proxy_fix import ProxyFix
_APP_STARTED_MONOTONIC = time.monotonic()
app = Flask(__name__) 
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
init_db_sqlalchemy(app)
app.secret_key = os.environ.get('SECRET_KEY')
if not app.secret_key:
    raise RuntimeError('SECRET_KEY is required')
serializer = URLSafeTimedSerializer(app.secret_key)
Compress(app)

load_dotenv()
# Configuration (Simplified for Render)
# Priority: Env Var > Default
BACKEND_URL = os.environ.get("BACKEND_URL", "http://127.0.0.1:5001")
BASE_URL = BACKEND_URL # Alias for compatibility
FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://localhost:5173")

try:
    if _faiss is not None:
        _FAISS_THREADS = int(os.environ.get("FAISS_NUM_THREADS", "1") or "1")
        try:
            _faiss.omp_set_num_threads(_FAISS_THREADS)
        except Exception:
            try:
                _faiss.set_num_threads(_FAISS_THREADS)
            except Exception:
                pass
except Exception:
    pass
try:
    # Reduce OpenCV internal threads to stabilize on small instances
    cv2.setNumThreads(int(os.environ.get("OPENCV_NUM_THREADS", "1") or "1"))
except Exception:
    pass

def is_testing():
    try:
        import os as _os
        return bool(app.config.get('TESTING')) or bool(_os.environ.get('PYTEST_CURRENT_TEST'))
    except Exception:
        return False

# CORS and Middleware setup moved to middleware/handlers.py
setup_middleware(app)

# Redis-backed fan-out keeps realtime events visible across every Gunicorn
# worker. Local development safely falls back to the in-process manager.
socketio_message_queue = (
    os.environ.get("SOCKETIO_MESSAGE_QUEUE")
    or os.environ.get("REDIS_URL")
)
if socketio_message_queue and not socketio_message_queue.startswith(("redis://", "rediss://")):
    socketio_message_queue = None

# Initialize SocketIO
socketio = SocketIO(
    app,
    cors_allowed_origins=get_allowed_web_origins(),
    async_mode='threading',
    ping_timeout=60,
    ping_interval=25,
    allow_upgrades=True,
    message_queue=socketio_message_queue,
)

# Intercept disconnected engineio session exceptions gracefully without cluttering server logs
_orig_wsgi_app = app.wsgi_app
def _safe_engineio_wsgi(environ, start_response):
    try:
        return _orig_wsgi_app(environ, start_response)
    except KeyError as exc:
        if 'Session is disconnected' in str(exc):
            start_response('400 Bad Request', [('Content-Type', 'text/plain')])
            return [b'Session is disconnected']
        raise
app.wsgi_app = _safe_engineio_wsgi

@app.route('/socket.io/', methods=['OPTIONS'])
def socketio_preflight():
    return ('', 200)

@app.route("/metrics")
def metrics():
    try:
        from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
        from services.queue_service import update_prometheus_metrics
        update_prometheus_metrics(celery)
        return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}
    except ImportError:
        return jsonify({"error": "metrics not available"}), 501


def _connected_socket_client_count():
    """Return an inexpensive connection count for deployment diagnostics."""
    try:
        from socket_handlers import socket_identities
        return len(socket_identities)
    except Exception:
        return 0


@app.route("/api/health")
def health_check():
    try:
        process = psutil.Process(os.getpid())
        mem_info = process.memory_info()
        
        # Get DB Pool stats
        pool_stats = {}
        try:
            from db_factory import get_pg_pool
            pool = get_pg_pool()
            if pool:
                pool_stats = {
                    "type": "postgres",
                    "minconn": pool.minconn,
                    "maxconn": pool.maxconn,
                    "used": len(pool._used) if hasattr(pool, "_used") else "unknown"
                }
            else:
                pool_stats = {"type": "sqlite/no-pool"}
        except Exception:
            pool_stats = {"error": "failed to get pool stats"}

        # Get Cache stats
        from utils import CACHE, _VENDOR_EMB_CACHE
        cache_stats = {
            "general_cache_size": len(CACHE),
            "emb_cache_size": len(_VENDOR_EMB_CACHE)
        }

        # Deployment health checks use this to confirm that an explicitly
        # enabled local Whisper model actually finished loading. No tenant or
        # recording data is exposed here.
        try:
            from services.stt_service import speech_to_text
            stt_status = speech_to_text.status()
        except Exception:
            stt_status = {"enabled": False, "ready": False, "state": "unavailable"}

        return jsonify({
            "status": "healthy",
            "uptime_seconds": max(0.0, time.monotonic() - _APP_STARTED_MONOTONIC),
            "runtime": {
                "os_threads": process.num_threads(),
                "connected_socket_clients": _connected_socket_client_count(),
            },
            "memory": {
                "rss_mb": mem_info.rss / (1024 * 1024),
                "vms_mb": mem_info.vms / (1024 * 1024),
                "percent": psutil.virtual_memory().percent
            },
            "db_pool": pool_stats,
            "cache": cache_stats,
            "stt": stt_status,
            "cpu_percent": psutil.cpu_percent()
        })
    except Exception as e:
        return jsonify({"status": "unhealthy", "error": str(e)}), 500

# reset_sequence moved to utils.py

# Ensure database is always accessed from the same location (backend directory)
# Database utilities imported from utils

# Production deployments bootstrap and migrate once before services start.
# The default remains enabled for local/legacy environments that have not yet
# adopted deployment-managed migrations.
if os.environ.get("OPENVISION_RUNTIME_BOOTSTRAP", "1").strip().lower() in {"1", "true", "yes"}:
    try:
        bootstrap_db()
    except Exception as e:
        print(f"Database bootstrap failed: {e}", flush=True)

# Apply versioned PostgreSQL migrations after any first-run legacy bootstrap,
# but before background tasks or web requests can touch the schema. The schema
# controller uses a database advisory lock, so concurrent workers/restarts
# safely converge on the same Alembic head.
ensure_versioned_postgres_schema()

# Background tasks start only after both bootstrap and versioned migrations.
start_background_tasks(app)
# Socket.IO handlers moved to socket_handlers.py
register_socket_handlers(socketio)

# Backward-compatible test/maintenance entry points. Schema initialization is
# centralized in database.bootstrap; old scripts still import these names.
init_db = bootstrap_db
def migrate_faces_pk():
    return None

# Ghost code and redundant functions removed.
# Database and Auth logic moved to modular files.


# require_feature moved to utils.py


greeting_bp = Blueprint("greeting", __name__, url_prefix="/api")




@greeting_bp.route("/ping", methods=["GET"])
def ping():
    return jsonify({"status": "ok", "message": "Server is running"})





# --- Socket and Task Initialization ---
# Socket background tasks moved to socket_handlers.py
start_socket_background_tasks(socketio)


# --- Blueprint Setup ---

app.register_blueprint(greeting_bp)

from routes.public import public_bp
app.register_blueprint(public_bp, url_prefix='/api/public')

# Legacy route for /api/config (used by some clients)
@app.route('/api/config', methods=['GET'])
def legacy_config():
    from routes.public import get_config
    return get_config()

from routes.auth import auth_bp
app.register_blueprint(auth_bp, url_prefix='/api')

from routes.firebase_auth import firebase_auth_bp
app.register_blueprint(firebase_auth_bp, url_prefix='/api')

from routes.admin import admin_bp
app.register_blueprint(admin_bp, url_prefix='/api/admin')

from routes.faces import faces_bp
app.register_blueprint(faces_bp, url_prefix='/api')

from routes.face_training import face_training_bp
app.register_blueprint(face_training_bp, url_prefix='/api')

from routes.compensation import compensation_bp
app.register_blueprint(compensation_bp, url_prefix='/api')

from routes.vendor import vendor_bp
app.register_blueprint(vendor_bp, url_prefix='/api')

from routes.attendance_class import attendance_class_bp
app.register_blueprint(attendance_class_bp, url_prefix='/api')

from routes.attendance_reports import attendance_reports_bp
from routes.attendance_core import attendance_core_bp
from middleware.error_handlers import register_error_handlers
app.register_blueprint(attendance_reports_bp, url_prefix='/api')
app.register_blueprint(attendance_core_bp, url_prefix='/api')

from routes.streaming import streaming_bp
app.register_blueprint(streaming_bp, url_prefix='/api')

from routes.tasks import tasks_bp
app.register_blueprint(tasks_bp, url_prefix='/api')

from routes.leave_routes import leave_bp
app.register_blueprint(leave_bp, url_prefix='/api/leave')

from routes.bulk_attendance import bulk_attendance_bp
app.register_blueprint(bulk_attendance_bp, url_prefix='/api')

from routes.parent_reset import parent_reset_bp
app.register_blueprint(parent_reset_bp, url_prefix='/api')

from routes.owner import owner_bp
app.register_blueprint(owner_bp, url_prefix='/api')

from routes.bulk_registration import bulk_registration_bp
app.register_blueprint(bulk_registration_bp, url_prefix='/api')

from routes.registration_batch import registration_batch_bp
app.register_blueprint(registration_batch_bp, url_prefix='/api')

from routes.hostel_alerts import hostel_alerts_bp
app.register_blueprint(hostel_alerts_bp, url_prefix='/api')

from routes.hostel_management import hostel_management_bp
app.register_blueprint(hostel_management_bp, url_prefix='/api')

from routes.xchat import xchat_bp
app.register_blueprint(xchat_bp, url_prefix='/api')

from routes.whatsapp_routes import whatsapp_bp
app.register_blueprint(whatsapp_bp)

from routes.workforce_config import workforce_config_bp
app.register_blueprint(workforce_config_bp, url_prefix='/api')

from routes.academic import academic_bp
app.register_blueprint(academic_bp, url_prefix='/api')

from routes.notification_center import notification_center_bp
app.register_blueprint(notification_center_bp, url_prefix='/api')

from routes.audit import audit_bp
app.register_blueprint(audit_bp, url_prefix='/api')

from routes.weather_theme import weather_theme_bp
app.register_blueprint(weather_theme_bp, url_prefix='/api')

register_error_handlers(app)

# --- Serve Frontend (SPA) ---
@app.route("/", defaults={'path': ''}, methods=['GET'])
@app.route("/<path:path>", methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'])
def serve_frontend(path):
    # Prevent shadowing API/Socket.io routes
    if path.startswith("api/") or path.startswith("socket.io/") or path.startswith("metrics"):
        return abort(404)
        
    if request.method != "GET":
        return abort(404)
        
    static_folder = os.path.abspath(os.path.join(os.path.dirname(__file__), "../web-dashboard/dist"))
    
    if path != "" and os.path.exists(os.path.join(static_folder, path)):
        return send_from_directory(static_folder, path)
    
    # Fallback to index.html for SPA routing
    return send_from_directory(static_folder, 'index.html')

if __name__ == "__main__":
    start_archival_thread()
    debug_flag = os.environ.get("FLASK_DEBUG") or os.environ.get("DEBUG") or ""
    debug = str(debug_flag).lower() in ("1", "true", "yes", "on")
    port = int(os.environ.get("PORT", "5001"))
    
    # Forcefully clear port if in use (Self-Healing Startup)
    try:
        import subprocess
        import time
        print(f"Attempting to clear port {port}...", flush=True)
        # Try fuser first (standard on Linux)
        subprocess.run(["fuser", "-k", f"{port}/tcp"], capture_output=True, text=True)
        # Fallback to lsof
        pids = subprocess.check_output(["lsof", "-t", f"-i:{port}"], stderr=subprocess.DEVNULL).decode().split()
        if pids:
            for pid in pids:
                if pid:
                    subprocess.run(["kill", "-9", pid], capture_output=True)
                    print(f"Cleanup: Released port {port} from PID {pid}", flush=True)
            # Give OS time to release the socket
            time.sleep(2)
    except Exception:
        pass
        
    socketio.run(app, host="0.0.0.0", port=port, debug=debug, use_reloader=False)
