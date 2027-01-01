import os
import time
import re
import threading
import collections
import redis
from functools import wraps
from flask import g, request, jsonify
from origin_policy import get_allowed_web_origins

# Redis setup
redis_client = None
try:
    REDIS_URL = os.environ.get("REDIS_URL")
    if REDIS_URL:
        redis_client = redis.from_url(REDIS_URL)
except Exception:
    redis_client = None

# In-memory sliding window fallback (used when Redis is unavailable)
# { key: deque of timestamps }
_local_buckets: dict = {}
_local_lock = threading.Lock()

# Prometheus metrics setup
try:
    from prometheus_client import Counter, Histogram
except ImportError:
    Counter = Histogram = None

class _DummyMetric:
    def labels(self, **kwargs): return self
    def inc(self, *args, **kwargs): pass
    def observe(self, *args, **kwargs): pass

if Counter and Histogram:
    try:
        REQUEST_COUNT = Counter("http_requests_total", "Total HTTP requests", ["endpoint", "method", "status"])
        REQUEST_LATENCY = Histogram("http_request_latency_seconds", "Request latency", ["endpoint", "method"])
    except Exception:
        REQUEST_COUNT = _DummyMetric()
        REQUEST_LATENCY = _DummyMetric()
else:
    REQUEST_COUNT = _DummyMetric()
    REQUEST_LATENCY = _DummyMetric()

def track_metrics(endpoint):
    def wrapper(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            start = time.time()
            resp = fn(*args, **kwargs)
            dur = time.time() - start
            try:
                status = resp[1] if isinstance(resp, tuple) else 200
            except Exception:
                status = 200
            REQUEST_COUNT.labels(endpoint=endpoint, method=request.method, status=status).inc()
            REQUEST_LATENCY.labels(endpoint=endpoint, method=request.method).observe(dur)
            return resp
        return inner
    return wrapper

def _local_rate_status(key, limit, window):
    """Return ``(allowed, retry_after_seconds)`` for the local limiter."""
    now = time.time()
    cutoff = now - window
    with _local_lock:
        bucket = _local_buckets.setdefault(key, collections.deque())
        # Evict timestamps outside the window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, int((bucket[0] + window - now) + 0.999))
            return False, retry_after
        bucket.append(now)
        return True, 0


def _local_rate_check(key, limit, window):
    """Backward-compatible boolean wrapper for existing callers/tests."""
    allowed, _ = _local_rate_status(key, limit, window)
    return allowed


def _rate_limit_response(retry_after):
    retry_after = max(1, int(retry_after or 1))
    response = jsonify({
        "error": f"Too many requests. Try again in {retry_after} seconds.",
        "code": "RATE_LIMITED",
        "retry_after": retry_after,
    })
    response.status_code = 429
    response.headers["Retry-After"] = str(retry_after)
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response

def get_client_ip():
    """Extract real client IP considering Nginx reverse proxy headers."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("X-Real-IP")
    if real_ip:
        return real_ip.strip()
    return request.remote_addr or "127.0.0.1"

def rate_limit(key_func=None, limit=100, window=60):
    def decorator(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            if callable(key_func):
                try:
                    key_val = key_func()
                except Exception:
                    key_val = get_client_ip()
            else:
                key_val = get_client_ip()
            key = f"rl:{key_val}"
            if redis_client:
                try:
                    # Only the first request starts the fixed window. Refreshing
                    # EXPIRE on every rejected retry would keep a user locked out
                    # indefinitely as they press the button again.
                    count = int(redis_client.incr(key))
                    if count == 1:
                        redis_client.expire(key, window)
                        retry_after = window
                    else:
                        retry_after = int(redis_client.ttl(key))
                        if retry_after < 0:
                            redis_client.expire(key, window)
                            retry_after = window
                        else:
                            retry_after = max(1, retry_after)
                except Exception:
                    pass  # Redis unavailable — fall through to in-memory
                else:
                    if count > limit:
                        return _rate_limit_response(retry_after)
                    # Keep application exceptions outside the Redis try/except.
                    # Otherwise an endpoint failure would be swallowed and the
                    # handler could be executed a second time via the fallback.
                    return fn(*args, **kwargs)
            # In-memory fallback
            allowed, retry_after = _local_rate_status(key, limit, window)
            if not allowed:
                return _rate_limit_response(retry_after)
            return fn(*args, **kwargs)
        return inner
    return decorator

def setup_middleware(app):
    """Configures global middleware and hooks for the Flask app."""
    
    is_production = (
        os.environ.get("FLASK_ENV", "").strip().lower() == "production"
        or os.environ.get("APP_ENV", "").strip().lower() == "production"
        or os.environ.get("PROTOCOL", "").strip().lower() == "https"
    )
    allow_dev_cors = (not is_production) or os.environ.get("ALLOW_DEV_CORS", "").strip() == "1"
    allowed_origins = [
        *get_allowed_web_origins(),
        "https://face-detection-frontend-kepx.onrender.com",
    ]
    if allow_dev_cors:
        allowed_origins.extend([
            r"^https?://.*\.vercel\.app$",
            r"^https?://.*\.ngrok-free\.(app|dev)$",
            r"^https?://.*\.ngrok\.io$",
        ])

    @app.after_request
    def publish_tenant_mutation(resp):
        """Publish successful authenticated API mutations to the tenant room.

        Route-specific events may carry richer payloads; this generic event is
        the common cache-invalidation signal used by realtime pages.
        """
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"} or resp.status_code >= 400:
            return resp
        vendor_id = getattr(g, "vendor_id", None)
        if not vendor_id or not request.path.startswith("/api/"):
            return resp
        parts = [part for part in request.path.split("/") if part]
        module = parts[1] if len(parts) > 1 else "system"
        try:
            from app import socketio
            socketio.emit(
                "data_updated",
                {
                    "vendor_id": vendor_id,
                    "module": module[:80],
                    "method": request.method,
                    "path": request.path[:240],
                    "timestamp": time.time(),
                },
                room=f"vendor_{vendor_id}",
            )
        except Exception:
            # A realtime transport outage must not turn a committed mutation
            # into a false HTTP failure. Clients also refresh on reconnect.
            pass
        return resp

    @app.after_request
    def add_cors_headers(resp):
        try:
            # Authentication failures must never be cached by a browser or
            # CloudFront. A cached 401 on an employee image can survive a new
            # login and make valid images appear broken until the cache expires.
            if resp.status_code == 401:
                resp.headers['Cache-Control'] = 'private, no-store, max-age=0'
                resp.headers['Pragma'] = 'no-cache'
                resp.headers['Expires'] = '0'

            origin = request.headers.get('Origin')
            origin_allowed = False
            if origin and origin in allowed_origins:
                origin_allowed = True
            else:
                for pat in allowed_origins:
                    if isinstance(pat, str) and pat.startswith('^') and re.match(pat, origin or ''):
                        origin_allowed = True; break
            
            if origin_allowed:
                resp.headers['Access-Control-Allow-Origin'] = origin
                resp.headers['Access-Control-Allow-Credentials'] = 'true'
                resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization, X-Vendor-ID, x-vendor-id, X-App-Brand, x-app-brand'
                resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, PATCH, OPTIONS'
                resp.headers['Access-Control-Expose-Headers'] = 'Authorization, Retry-After'
        except Exception:
            pass
        return resp

    @app.before_request
    def handle_options():
        if request.method == 'OPTIONS':
            resp = app.make_default_options_response()
            return add_cors_headers(resp)

    @app.after_request
    def audit_authenticated_mutations(resp):
        """Provide safe audit coverage for mutations without domain logging.

        Domain routes should keep calling ``log_audit`` with richer identifiers.
        This hook fills gaps only; it intentionally records route metadata and
        never serializes request bodies, headers, query strings, or uploads.
        """
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return resp
        if request.method == "OPTIONS" or getattr(g, "_domain_audit_logged", False):
            return resp
        username = getattr(g, "username", None)
        vendor_id = getattr(g, "vendor_id", None)
        if not username or not vendor_id:
            return resp
        endpoint = str(request.endpoint or "unknown")
        # Authentication events have dedicated, deliberately minimal logging;
        # never let this generic hook inspect or describe credential endpoints.
        if endpoint.startswith(("auth_bp.", "firebase_auth_bp.")):
            return resp
        endpoint_name = endpoint.rsplit(".", 1)[-1]
        resource = " ".join(part for part in endpoint_name.split("_") if part).strip() or "record"
        heading_parts = resource.split()
        if len(heading_parts) > 1 and heading_parts[0].lower() in {"create", "update", "delete", "remove", "save"}:
            heading_parts = heading_parts[1:]
        heading_resource = " ".join(heading_parts).title()
        successful = 200 <= resp.status_code < 400
        verb = {
            "DELETE": "deleted",
            "PUT": "updated",
            "PATCH": "updated",
            "POST": "saved",
        }[request.method]
        action = f"{resource}_{verb}".replace(" ", "_")
        try:
            from utils import log_audit
            log_audit(
                action,
                {
                    "heading": f"{heading_resource} {verb.title() if successful else 'Failed'}",
                    "http_method": request.method,
                    "route": request.url_rule.rule if request.url_rule else request.path,
                    "response_status": resp.status_code,
                },
                target_vendor_id=vendor_id,
                status="success" if successful else "failed",
                actor=username,
            )
        except Exception:
            # Auditing must never change the API response, but log_audit itself
            # remains fail-safe and database-backed for normal operation.
            pass
        return resp
