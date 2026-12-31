from flask import Blueprint, request, jsonify, send_file, g, redirect, url_for
import logging
import sqlite3
import json
import base64
import os
import hashlib
import io
import time
from datetime import date, datetime, timezone
from urllib.parse import unquote, urlparse
import numpy as np
import cv2

logger = logging.getLogger(__name__)
from services.auth_service import authenticate_vendor_access, extract_token, verify_token, check_vendor_status, hash_password, login_email_from_profile
from services.tenant_identity_service import tenant_email_exists, tenant_username
import db_factory
from db_factory import set_row_factory, get_table_columns
from utils import get_db_connection, LOW_RAM_MODE, _VENDOR_EMB_CACHE, invalidate_vendor_emb_cache, ALL_FEATURES, cache_delete_vendor_prefix, cache_delete, require_feature, cache_get, cache_set, decode_image_to_bgr, decode_image_to_rgb, get_face_augmentations, vendor_has_feature, extract_student_number_from_custom_data, extract_parent_info_from_custom_data, log_audit
from services.face_service import _ensure_vendor_emb_cache, _normalize_vec, _suggest_from_cache
from storage import upload_base64_image, presigned_url_for_key, OBJECT_STORAGE_ENABLED, compress_image
import db_factory
from db_factory import set_row_factory
from concurrent.futures import ThreadPoolExecutor
from services.face_service import _extract_structural_vector
from services.person_scope_service import (
    class_scope_for,
    class_scope_matches,
    is_school_hostel,
    is_classroom,
    is_student_vertical,
    normalize_person_type,
    parse_custom_data,
    person_type_for,
    requested_person_type,
    vendor_vertical,
)
from services.person_delete_service import delete_person_dependencies
from services.face_visualization_service import remove_visualizations
from services.display_id_service import (
    acquire_vendor_mutation_locks,
    compact_vendor_display_ids,
    is_retryable_transaction_error,
)
from services.subscription_capacity_service import (
    SubscriptionCapacityError,
    assert_capacity,
    assert_face_profile_capacity,
)
from services.person_image_cache_service import (
    PRIVATE_IMAGE_CACHE_CONTROL,
    PRIVATE_IMAGE_REDIRECT_CACHE_CONTROL,
    load_person_image_versions,
)
from services.login_identity_service import (
    LoginIdentityConflictError,
    sync_person_login_identity,
)
from services.academic_access_service import (
    branch_admin_can_access_student,
    class_in_academic_actor_scope,
    list_academic_access,
)

def _get_faculty_identifiers(c, username):
    """Fetch all possible strings that identify this faculty member (username, name, email)."""
    ids = {str(username or "").lower().strip()}
    if not username: return list(ids)
    
    # Try multiple ways to find the faculty's profile in the faces table
    f_row = None
    
    # 1. Direct link via person_id in system_users
    c.execute("SELECT f.name, f.phone, f.custom_data, f.id FROM faces f JOIN system_users su ON su.person_id = f.id WHERE su.username = ?", (username,))
    f_row = c.fetchone()
    
    # 2. If no direct link, search for any face where name or phone or custom_data matches username
    if not f_row:
        # Search name/phone directly first
        c.execute("SELECT name, phone, custom_data, id FROM faces WHERE (LOWER(name) = ? OR phone = ?)", (username.lower(), username))
        f_row = c.fetchone()
        
    if not f_row:
        # Search in custom_data (SQL LIKE is faster than Python loop for large sets)
        search_pattern = f'%"{username}"%'
        c.execute("SELECT name, phone, custom_data, id FROM faces WHERE custom_data LIKE ? LIMIT 1", (search_pattern,))
        f_row = c.fetchone()

    if f_row:
        # Extract name, phone, email
        name = f_row[0] if not hasattr(f_row, 'keys') else f_row['name']
        phone = f_row[1] if not hasattr(f_row, 'keys') else f_row['phone']
        cd_raw = f_row[2] if not hasattr(f_row, 'keys') else f_row['custom_data']
        
        if name: ids.add(str(name).lower().strip())
        if phone: ids.add(str(phone).lower().strip())
        try:
            cd = json.loads(cd_raw) if isinstance(cd_raw, str) else (cd_raw or {})
            email = cd.get('email') or cd.get('Email') or cd.get('username')
            if email: ids.add(str(email).lower().strip())
        except: pass
        
    return [i for i in ids if i]

def _faculty_matches(mapped_faculty: str, user_ids: list) -> bool:
    """True if mapped_faculty matches any of the current user's identifiers."""
    a = (mapped_faculty or "").lower().strip()
    if not a or not user_ids: return False
    
    a_local = a.split("@")[0]
    for b in user_ids:
        if a == b: return True
        b_local = b.split("@")[0]
        if a_local == b_local or a_local == b or a == b_local:
            return True
    return False


def _get_redis():
    try:
        from app import redis_client as _rc
        return _rc
    except Exception:
        return None

import threading
# Thread-pool fallback for heavy CPU/GPU-bound work
_INFER_MAX_WORKERS = int(os.environ.get("INFER_THREADS", "2"))
_INFER_EXECUTOR = ThreadPoolExecutor(max_workers=_INFER_MAX_WORKERS)


# require_feature imported from utils.py
def rate_limit(*args, **kwargs):
    def decorator(f):
        from functools import wraps
        @wraps(f)
        def decorated(*inner_args, **inner_kwargs):
            return f(*inner_args, **inner_kwargs)
        return decorated
    return decorator

faces_bp = Blueprint('faces_bp', __name__)


def _transaction_busy_response(error, *, operation):
    """Return a retryable response for PostgreSQL transaction contention."""
    if not is_retryable_transaction_error(error):
        return None
    logger.warning("Retryable database contention during %s: %s", operation, error)
    response = jsonify({
        "error": "Another update is in progress. Retrying is safe.",
        "code": "DATABASE_TRANSACTION_BUSY",
        "retryable": True,
    })
    response.headers["Retry-After"] = "1"
    return response, 503


def _person_image_url(person_id, version=None):
    """Use same-origin web URLs while preserving absolute URLs for older Android APKs."""
    values = {"person_id": int(person_id)}
    if version is not None:
        values["v"] = int(version)
    if "openvisionx-android" in request.headers.get("User-Agent", "").lower():
        values["_external"] = True
    return url_for("faces_bp.person_image", **values)


def _renew_object_storage_url(image_value):
    """Renew legacy presigned S3 URLs that older uploads stored in the database."""
    try:
        from storage import S3_BUCKET
        if not S3_BUCKET:
            return None
        parsed = urlparse(image_value)
        host = (parsed.hostname or "").lower()
        key = unquote(parsed.path.lstrip("/"))
        bucket_host = f"{S3_BUCKET}.s3"
        if key and (host == f"{S3_BUCKET}.s3.amazonaws.com" or host.startswith(bucket_host + ".")):
            return presigned_url_for_key(f"s3://{S3_BUCKET}/{key}")
    except Exception:
        pass
    return None


def _detected_image_mime(image_bytes, fallback="image/jpeg"):
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return fallback


@faces_bp.route("/persons/<int:person_id>/image", methods=["GET"])
def person_image(person_id):
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error

    conn = get_db_connection()
    c = conn.cursor()
    try:
        if getattr(g, "user_role", None) == "faculty":
            from services.academic_access_service import faculty_can_access_student
            if not faculty_can_access_student(conn, vendor_id, g.username, person_id):
                return jsonify({"error": "Face image not found"}), 404
        if getattr(g, "user_role", None) in {"branch_admin", "year_admin"} and not branch_admin_can_access_student(
            conn, vendor_id, g.username, person_id, g.user_role,
        ):
            return jsonify({"error": "Face image not found"}), 404
        if vendor_id:
            c.execute(
                "SELECT face_image FROM faces WHERE id = ? AND vendor_id = ?",
                (person_id, vendor_id),
            )
        else:
            c.execute("SELECT face_image FROM faces WHERE id = ?", (person_id,))
        row = c.fetchone()
    finally:
        conn.close()

    image_value = row[0] if row else None
    if not image_value or not isinstance(image_value, str):
        return jsonify({"error": "Face image not found"}), 404

    if image_value.startswith("s3://"):
        try:
            response = redirect(presigned_url_for_key(image_value), code=302)
            response.headers["Cache-Control"] = PRIVATE_IMAGE_REDIRECT_CACHE_CONTROL
            return response
        except Exception:
            logger.warning("Could not create face image URL for person_id=%s", person_id, exc_info=True)
            return jsonify({"error": "Face image is unavailable"}), 503
    if image_value.startswith(("http://", "https://")):
        response = redirect(_renew_object_storage_url(image_value) or image_value, code=302)
        response.headers["Cache-Control"] = PRIVATE_IMAGE_REDIRECT_CACHE_CONTROL
        return response

    mime_type = "image/jpeg"
    encoded = image_value
    if image_value.startswith("data:"):
        try:
            header, encoded = image_value.split(",", 1)
            declared_type = header[5:].split(";", 1)[0].strip().lower()
            if declared_type in {"image/jpeg", "image/png", "image/webp"}:
                mime_type = declared_type
        except ValueError:
            return jsonify({"error": "Invalid face image"}), 422

    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid face image"}), 422
    if not image_bytes:
        return jsonify({"error": "Face image not found"}), 404
    mime_type = _detected_image_mime(image_bytes, mime_type)

    response = send_file(
        io.BytesIO(image_bytes),
        mimetype=mime_type,
        conditional=True,
        etag=hashlib.sha256(image_bytes).hexdigest(),
        max_age=86400,
    )
    response.headers["Cache-Control"] = PRIVATE_IMAGE_CACHE_CONTROL
    return response

def _unassign_faculty_from_classes(c, conn, vendor_id, usernames):
    """Remove faculty assignments from classes.mapped_subjects for the given usernames."""
    if not usernames or not vendor_id:
        return
    username_set = set(str(u) for u in usernames if u)
    if not username_set:
        return
    try:
        c.execute("SELECT id, mapped_subjects FROM classes WHERE vendor_id = ?", (vendor_id,))
        rows = c.fetchall() or []
        for row in rows:
            cls_id = row[0]
            ms_raw = row[1]
            try:
                ms = json.loads(ms_raw) if ms_raw else []
            except Exception:
                continue
            updated = False
            for entry in ms:
                if isinstance(entry, dict) and entry.get('faculty') in username_set:
                    entry['faculty'] = None
                    updated = True
            if updated:
                c.execute("UPDATE classes SET mapped_subjects = ? WHERE id = ?",
                          (json.dumps(ms), cls_id))
    except Exception:
        pass


def reindex_vendor_faces(conn, vendor_id):
    """Backward-compatible entry point for gapless vendor display IDs."""
    changed = compact_vendor_display_ids(conn, vendor_id)
    conn.commit()
    return changed

def vendor_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        vendor_id, err = authenticate_vendor_access()
        if err: return err
        request.vendor_id = vendor_id
        return f(*args, **kwargs)
    return decorated

# Mock track_metrics
def track_metrics(endpoint_name):
    def decorator(f):
        from functools import wraps
        @wraps(f)
        def decorated(*inner_args, **inner_kwargs):
            return f(*inner_args, **inner_kwargs)
        return decorated
    return decorator


@faces_bp.route("/utils/detect-faces", methods=["POST"])
@require_feature("bulk_image_attendance")
def detect_faces_basic():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    try:
        file = None
        data = {}
        img_b64 = None
        if 'image' in request.files:
            file = request.files['image'].read()
            img_b64 = base64.b64encode(file).decode('ascii')
        else:
            data = request.get_json(silent=True) or {}
            img_b64 = data.get('image')
            if img_b64 and isinstance(img_b64, str):
                parts = img_b64.split(',', 1)
                payload = parts[1] if len(parts) == 2 else parts[0]
                file = base64.b64decode(payload)
        if not file:
            return jsonify({"error": "image required"}), 400
        
        img_hash = hashlib.sha256(file).hexdigest()
        cache_key = f"detect:basic:v1:{vendor_id}:{img_hash}"
        cache_ttl = int(os.environ.get("DETECT_CACHE_TTL", "300"))
        redis = _get_redis()
        if redis:
            try:
                cached = redis.get(cache_key)
                if cached:
                    return jsonify(json.loads(cached))
            except Exception:
                logger.debug("Face detection cache lookup failed", exc_info=True)
        bgr = decode_image_to_bgr(file)
        if bgr is None:
            return jsonify({"error": "invalid image"}), 400
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        from tasks import detect_faces_task
        from services.task_payload_service import store_image_payload
        try:
            task_payload = store_image_payload(img_b64)
            task_result = detect_faces_task.apply_async(args=[task_payload, data, vendor_id]).get(timeout=60)
            faces = task_result.get("faces", [])
            annotated_b64 = task_result.get("annotated_b64", "")
        except Exception as e:
            return jsonify({"error": f"Celery inference timeout or failure: {str(e)}"}), 500

        resp = {"faces": faces, "count": len(faces), "annotated_image": annotated_b64}
        if redis:
            try:
                redis.setex(cache_key, cache_ttl, json.dumps(resp))
            except Exception:
                pass
        return jsonify(resp)
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500


@faces_bp.route("/utils/search-embedding", methods=["POST"])
def search_embedding():
    from services.auth_service import authenticate_vendor_access
    from tasks import search_embedding_task
    from services.task_payload_service import store_image_payload
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    try:
        data = request.get_json(silent=True) or {}
        img_b64 = data.get('image')
        if not isinstance(img_b64, str) or not img_b64:
            return jsonify({"error": "image required"}), 400
            
        from celery_app import celery
        if not celery:
            # Fallback to sync if celery not configured
            # (Keeping it simple for now, but in production we want it always async)
            return jsonify({"error": "Celery worker not available"}), 503

        task = search_embedding_task.delay(store_image_payload(img_b64), data, vendor_id)
        return jsonify({"task_id": task.id, "status": "processing"}), 202
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500

@faces_bp.route("/utils/detect-faces-async", methods=["POST"])
def detect_faces_async():
    from services.auth_service import authenticate_vendor_access
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    try:
        data = request.get_json(silent=True) or {}
        img_b64 = data.get('image')
        if not isinstance(img_b64, str) or not img_b64:
            return jsonify({"error": "image required"}), 400
        from celery_app import celery
        if not celery:
            return jsonify({"error": "Celery worker not available"}), 503
        # Request deduplication by image hash + params
        try:
            header, payload = img_b64.split(',', 1) if ',' in img_b64 else ('', img_b64)
            raw = base64.b64decode(payload)
            img_hash = hashlib.sha256(raw).hexdigest()
        except Exception:
            img_hash = None
        pr = (data.get('priority') or 'normal').strip().lower()
        queue = 'face_priority'
        task_priority = 5
        if pr in ('high', 'vip', 'premium'):
            task_priority = 9
        elif pr in ('low', 'bulk'):
            task_priority = 1
        dedup_ttl = int(os.environ.get("DETECT_DEDUP_TTL", "120"))
        from tasks import detect_faces_task
        from services.task_payload_service import store_image_payload
        redis = _get_redis()
        if redis and img_hash:
            dedup_key = f"det-task:v1:{vendor_id}:{queue}:{img_hash}"
            try:
                existing = redis.get(dedup_key)
                if existing:
                    return jsonify({"task_id": existing.decode('utf-8'), "status": "processing"}), 202
            except Exception:
                pass
        task_payload = store_image_payload(img_b64)
        task = detect_faces_task.apply_async(
            args=[task_payload, data, vendor_id], queue=queue, priority=task_priority,
        )
        if redis and img_hash:
            try:
                redis.setex(f"det-task:v1:{vendor_id}:{queue}:{img_hash}", dedup_ttl, task.id)
            except Exception:
                pass
        return jsonify({"task_id": task.id, "status": "processing"}), 202
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500

@faces_bp.route("/utils/detect-faces-batch-async", methods=["POST"])
def detect_faces_batch_async():
    from services.auth_service import authenticate_vendor_access
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    try:
        data = request.get_json(silent=True) or {}
        images = data.get('images') or []
        if not isinstance(images, list) or len(images) == 0 or not all(isinstance(image, str) and image for image in images):
            return jsonify({"error": "images array required"}), 400
        from celery_app import celery
        if not celery:
            return jsonify({"error": "Celery worker not available"}), 503
        from celery import group
        from tasks import detect_faces_task
        from services.task_payload_service import store_image_payload
        pr = (data.get('priority') or 'normal').strip().lower()
        queue = 'face_priority'
        task_priority = 5
        if pr in ('high', 'vip', 'premium'):
            task_priority = 9
        elif pr in ('low', 'bulk'):
            task_priority = 1
        # Build task signatures
        sigs = []
        for img_b64 in images:
            task_payload = store_image_payload(img_b64)
            sigs.append(
                detect_faces_task.s(task_payload, data, vendor_id).set(
                    queue=queue, priority=task_priority,
                )
            )
        task_ids = []
        group_id = None
        try:
            grp = group(sigs)
            result = grp.apply_async()
            group_id = getattr(result, 'id', None)
            try:
                # children returns AsyncResult list; collect ids
                task_ids = [ar.id for ar in (result.children or []) if hasattr(ar, 'id')]
            except Exception:
                task_ids = []
        except Exception:
            # Fallback: dispatch one-by-one
            for sig in sigs:
                ar = sig.apply_async()
                if hasattr(ar, 'id'):
                    task_ids.append(ar.id)
        resp = {"task_ids": task_ids}
        if group_id:
            resp["group_id"] = group_id
        return jsonify(resp), 202
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500


@faces_bp.route("/persons", methods=["GET"])
def get_persons():
    from app import get_db_connection, socketio, is_testing
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if str(getattr(g, "user_role", "") or "").lower() in {"user", "student"}:
        return jsonify({"error": "Student accounts can access only their own attendance"}), 403

    # Cache based on vendor and request parameters
    cache_params = sorted(request.args.items())
    caller_scope = f"{getattr(g, 'user_role', '')}:{getattr(g, 'username', '')}"
    cache_key = f"vendor:{vendor_id}:persons_list:{caller_scope}:{hash(tuple(cache_params))}"
    
    # Bypass cache if client explicitly asks via no-cache (e.g. on Ctrl+Shift+R or after action)
    no_cache = request.headers.get("Cache-Control") in ("no-cache", "max-age=0") or request.args.get("nocache") == "1"
    if not no_cache:
        cached = cache_get(cache_key)
        if cached:
            return jsonify(cached)

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    vertical = vendor_vertical(c, vendor_id) if vendor_id else ""
    try:
        wanted_type = requested_person_type(request.args.get("person_type"), vertical)
    except ValueError as exc:
        conn.close()
        return jsonify({"error": str(exc)}), 400
    # Faculty screens are student rosters, never a faculty directory.
    if getattr(g, "user_role", None) == "faculty":
        wanted_type = "student"

    include_images = str(request.args.get("include_images", "true")).strip().lower() not in {
        "0", "false", "no", "off"
    }
    image_column = "f.face_image" if include_images else "NULL AS face_image"
    query = f"""
        SELECT f.id, f.display_id, f.name, f.department, f.designation,
               f.shift, f.daily_wage, {image_column}, f.phone, f.custom_data,
               CASE WHEN f.face_image IS NOT NULL AND f.face_image <> '' THEN 1 ELSE 0 END AS has_face_image,
               (SELECT su.role FROM system_users su
                WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                LIMIT 1) AS system_role,
                f.student_status, f.hostel_status, f.login_enabled,
                f.exit_date, f.exit_reason, f.status_updated_at, f.status_updated_by,
               (SELECT pu.contact_phone
                  FROM student_parents sp
                  JOIN parent_users pu ON pu.id = sp.parent_id
                                      AND pu.vendor_id = sp.vendor_id
                 WHERE sp.person_id = f.id
                   AND sp.vendor_id = f.vendor_id
                 ORDER BY sp.id DESC LIMIT 1) AS linked_parent_phone,
               (SELECT COALESCE(NULLIF(pu.username, ''), NULLIF(pu.contact_email, ''))
                  FROM student_parents sp
                  JOIN parent_users pu ON pu.id = sp.parent_id
                                      AND pu.vendor_id = sp.vendor_id
                 WHERE sp.person_id = f.id
                   AND sp.vendor_id = f.vendor_id
                 ORDER BY sp.id DESC LIMIT 1) AS linked_parent_name
        FROM faces f
    """
    params = []
    if vendor_id:
        query += " WHERE f.vendor_id = ?"
        params.append(vendor_id)
    query += " ORDER BY f.display_id ASC"

    assigned_classes = None
    if vendor_id and getattr(g, "user_role", None) == "faculty":
        faculty_ids = _get_faculty_identifiers(c, g.username)
        c.execute(
            "SELECT id, class_year, division, branch, mapped_subjects "
            "FROM classes WHERE vendor_id = ?",
            (vendor_id,),
        )
        assigned_classes = []
        for class_row in c.fetchall() or []:
            row = dict(class_row) if hasattr(class_row, "keys") else {
                "id": class_row[0], "class_year": class_row[1],
                "division": class_row[2], "branch": class_row[3],
                "mapped_subjects": class_row[4],
            }
            try:
                mapped = json.loads(row.get("mapped_subjects") or "[]")
            except (TypeError, ValueError):
                mapped = []
            if any(
                isinstance(item, dict)
                and _faculty_matches(item.get("faculty", ""), faculty_ids)
                for item in mapped
            ):
                assigned_classes.append(row)

        # Timetable allocations are also valid faculty-to-class assignments.
        c.execute(
            "SELECT DISTINCT class_year, division, branch FROM lectures "
            "WHERE vendor_id = ? AND teacher = ?",
            (vendor_id, g.username),
        )
        for lecture_row in c.fetchall() or []:
            assigned_classes.append({
                "id": "",
                "class_year": lecture_row[0],
                "division": lecture_row[1],
                "branch": lecture_row[2],
            })
    elif vendor_id and getattr(g, "user_role", None) in {"branch_admin", "year_admin"}:
        access = list_academic_access(conn, vendor_id, g.username, g.user_role)
        assigned_classes = access.get("classes") or []
    try:
        c.execute(query, params)
        rows = c.fetchall()
    except Exception as e:
        logger.error("Persons query failed", exc_info=True)
        conn.close()
        return jsonify({"error": str(e)}), 500

    image_versions = load_person_image_versions(
        conn, c, vendor_id,
        [(dict(row) if not isinstance(row, dict) else row).get("id") for row in rows],
    )

    class_id = request.args.get("class_id")
    class_year = request.args.get("class_year")
    division = request.args.get("division")
    branch = request.args.get("branch")
    if getattr(g, "user_role", None) in {"branch_admin", "year_admin"} and class_id:
        if not any(str(scope.get("id")) == str(class_id) for scope in (assigned_classes or [])):
            conn.close()
            return jsonify({"error": "This class is outside your assigned branch"}), 403
    persons = []
    for row in rows:
        r = dict(row) if not isinstance(row, dict) else row.copy()
        custom = parse_custom_data(r.get("custom_data"))
        resolved_type = person_type_for(custom, r.pop("system_role", None), vertical)
        if wanted_type and resolved_type != wanted_type:
            continue
        if assigned_classes is not None and not any(
            class_scope_matches(
                custom,
                class_id=scope.get("id"),
                class_year=scope.get("class_year"),
                division=scope.get("division"),
                branch=scope.get("branch"),
            )
            for scope in assigned_classes
        ):
            continue
        if any((class_id, class_year, division, branch)) and not class_scope_matches(
            custom, class_id=class_id, class_year=class_year,
            division=division, branch=branch,
        ):
            continue
        has_face_image = bool(r.pop("has_face_image", 0))
        if has_face_image:
            r["image_url"] = _person_image_url(r["id"], image_versions.get(int(r["id"])))

        # Preserve inline-image compatibility for clients that explicitly request it.
        img = r.get("face_image")
        if img and isinstance(img, str):
            if img.startswith("s3://"):
                try:
                    r["face_image"] = presigned_url_for_key(img)
                except Exception:
                    pass
            elif not img.startswith("http") and not img.startswith("data:"):
                r["face_image"] = f"data:image/jpeg;base64,{img}"

        custom["person_type"] = resolved_type
        r["person_type"] = resolved_type
        r["student_status"] = (r.get("student_status") or "active").lower()
        r["hostel_status"] = (r.get("hostel_status") or ("resident" if vertical == "hostel" else "not_applicable")).lower()
        r["login_enabled"] = bool(r.get("login_enabled", 1) if r.get("login_enabled") is not None else 1)
        r["exit_date"] = str(r["exit_date"]) if r.get("exit_date") else None
        r["exit_reason"] = r.get("exit_reason") or ""
        r["status_updated_at"] = str(r["status_updated_at"]) if r.get("status_updated_at") else None
        r["status_updated_by"] = r.get("status_updated_by") or ""

        status_filter = str(request.args.get("status", "")).strip().lower()
        if status_filter and status_filter != "all":
            if status_filter == "left_hostel":
                if r["hostel_status"] != "left_hostel":
                    continue
            elif r["student_status"] != status_filter:
                continue
        r["custom_data"] = custom
        persons.append(r)

    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = int(request.args.get("limit", 500))
    except (ValueError, TypeError):
        offset, limit = 0, 500
    if limit > 0:
        persons = persons[offset:offset + limit]
    else:
        persons = persons[offset:]
    conn.close()

    result = {"persons": persons}
    cache_set(cache_key, result, 15) # 15 sec cache to ensure near real-time freshness
    return jsonify(result)


@faces_bp.route("/sync/upload", methods=["POST"])
@require_feature("mobile_app", "bulk_image_attendance")
def upload_face():
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    # Auth Check
    caller_vendor_id, error = authenticate_vendor_access()
    if error: return error
    if getattr(g, "user_role", None) not in {"super_admin", "vendor_admin", "admin", "year_admin"}:
        return jsonify({"error": "Vendor administrator access is required to enrol people"}), 403

    data = request.get_json(silent=True) or {}
    person_id = data.get("person_id")
    local_uid = str(data.get("local_uid") or "").strip() or None
    name = data.get("name")
    templates = data.get("templates")
    templates_list = data.get("templates_list")
    face_image = data.get("face_image")
    phone = data.get("phone")
    department = data.get("department")
    designation = data.get("designation")
    shift = data.get("shift")
    landmarks_3d = data.get("landmarks_3d")
    landmarks_3d_list = data.get("landmarks_3d_list")
    struct_vec = data.get("struct_vec")
    struct_vec_list = data.get("struct_vec_list")
    
    # Class Scope Support
    class_year = data.get("class_year")
    division = data.get("division")
    branch = data.get("branch")
    
    # Extract Custom Data (Dynamic Fields)
    standard_fields = {
        'person_id', 'local_uid', 'name', 'templates', 'templates_list', 'face_image', 'phone',
        'department', 'designation', 'shift', 'vendor_id', 'display_id', 'custom_data',
        'landmarks_3d', 'landmarks_3d_list', 'struct_vec', 'struct_vec_list'
        # 'class_year', 'division', 'branch' are intentional kept out here to be part of custom_dict
        # because the faces table lacks these columns and they must be in custom_data for UI.
    }
    custom_dict = parse_custom_data(data.get("custom_data"))
    custom_dict.update({k: v for k, v in data.items() if k not in standard_fields})
    if phone and str(phone).strip():
        custom_dict["phone"] = str(phone).strip()
        custom_dict["mobile_number"] = str(phone).strip()
        custom_dict["phone_number"] = str(phone).strip()
    
    # Ensure scope fields are in custom_dict for UI visibility (Faces table lacks columns)
    if class_year: custom_dict['class_year'] = class_year
    if division: custom_dict['division'] = division
    if branch: custom_dict['branch'] = branch
    
    # --- AUTOMATED EXTRACTION FOR NEW UPLOADS ---
    # Preserve client-supplied `templates` / `templates_list` in `faces.templates`
    # for Android kiosk on-device matching. Independently generate AdaFace IR101
    # 512-d synthetic-view embeddings for `person_embeddings` when bulk attendance
    # is active.
    server_bulk_embeddings = []
    target_vendor_for_bulk = caller_vendor_id or data.get("vendor_id")
    if face_image:
        try:
            from services.model_lifecycle_service import any_active_vendor_has_feature
            should_extract_bulk = (
                (target_vendor_for_bulk and vendor_has_feature(target_vendor_for_bulk, "bulk_image_attendance"))
                or any_active_vendor_has_feature("bulk_image_attendance")
            )
            if should_extract_bulk:
                from services.face_service import _decode_data_uri_to_rgb, _normalize_vec
                from services.bulk_face_engine import extract_gallery_embeddings_from_bgr
                img_rgb_base = _decode_data_uri_to_rgb(face_image)
                if img_rgb_base is not None:
                    img_bgr_base = cv2.cvtColor(img_rgb_base, cv2.COLOR_RGB2BGR)
                    for emb in extract_gallery_embeddings_from_bgr(img_bgr_base, use_synthetic=True):
                        emb_n = _normalize_vec(emb)
                        if emb_n.size > 0:
                            server_bulk_embeddings.append(emb_n)
        except Exception as e:
            print(f"[FACES_ROUTE] Bulk AdaFace extraction failed: {e}", flush=True)

    # Use caller's vendor_id. If SuperAdmin, allow overriding via payload.
    vendor_id = caller_vendor_id
    if not vendor_id:
        vendor_id = data.get("vendor_id")

    if not name:
        return jsonify({"error": "Missing name"}), 400

    if getattr(g, "user_role", None) == "year_admin" and person_id:
        scope_conn = get_db_connection()
        try:
            if not branch_admin_can_access_student(
                scope_conn, vendor_id, g.username, person_id, g.user_role,
            ):
                return jsonify({"error": "This student is outside your assigned branch"}), 403
        finally:
            scope_conn.close()

    # Load existing profile metadata early when updating an existing person
    # (e.g., mobile app UsersFragment registering/updating a face for an
    # already-imported resident) so required fields already stored in custom_data
    # pass registration validation.
    incoming_year_keys = ("academic_year", "year", "class_year", "year_of_study", "Year")
    incoming_has_year = ("academic_year" in data) or any(k in custom_dict for k in incoming_year_keys)
    incoming_year_raw = (
        data.get("academic_year")
        if "academic_year" in data
        else next((custom_dict.get(k) for k in incoming_year_keys if k in custom_dict), None)
    )

    if person_id:
        existing_conn = get_db_connection()
        try:
            ec = existing_conn.cursor()
            if vendor_id:
                ec.execute("SELECT custom_data, phone, department, designation, shift FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
            else:
                ec.execute("SELECT custom_data, phone, department, designation, shift FROM faces WHERE id = ?", (person_id,))
            erow = ec.fetchone()
            if erow:
                stored_custom = parse_custom_data(erow[0])
                for k, v in custom_dict.items():
                    if v is not None and str(v).strip() != "":
                        stored_custom[k] = v
                custom_dict = stored_custom
                if not phone and erow[1]:
                    phone = erow[1]
                if not department and erow[2]:
                    department = erow[2]
                if not designation and erow[3]:
                    designation = erow[3]
                if not shift and erow[4]:
                    shift = erow[4]
        finally:
            existing_conn.close()

    raw_profile_email = next(
        (custom_dict.get(key) for key in ("email", "Email", "employee_email", "student_email", "faculty_email", "resident_email") if custom_dict.get(key)),
        None,
    )
    profile_email = login_email_from_profile(custom_dict)
    if raw_profile_email and not profile_email:
        return jsonify({"error": "Enter a valid email address for this person"}), 400
    if profile_email:
        custom_dict["email"] = profile_email
        for alias in ("Email", "employee_email", "student_email", "faculty_email"):
            custom_dict.pop(alias, None)
        email_conn = get_db_connection()
        try:
            email_cursor = email_conn.cursor()
            if getattr(email_conn, "_is_pg", False):
                email_cursor.execute(
                    """SELECT id FROM faces
                       WHERE LOWER(COALESCE(
                           custom_data::jsonb->>'email',
                           custom_data::jsonb->>'Email',
                           custom_data::jsonb->>'employee_email',
                           custom_data::jsonb->>'student_email',
                           custom_data::jsonb->>'faculty_email',
                           ''
                       )) = LOWER(%s)
                         AND vendor_id = %s
                         AND (%s IS NULL OR id <> %s)
                       LIMIT 1""",
                    (profile_email, vendor_id, person_id, person_id),
                )
            else:
                email_cursor.execute(
                    """SELECT id FROM faces
                       WHERE LOWER(COALESCE(
                           json_extract(custom_data, '$.email'),
                           json_extract(custom_data, '$.Email'),
                           json_extract(custom_data, '$.employee_email'),
                           json_extract(custom_data, '$.student_email'),
                           json_extract(custom_data, '$.faculty_email'),
                           ''
                       )) = LOWER(?)
                         AND vendor_id = ?
                         AND (? IS NULL OR id <> ?)
                       LIMIT 1""",
                    (profile_email, vendor_id, person_id, person_id),
                )
            if email_cursor.fetchone():
                return jsonify({"error": "This email address is already registered to another person"}), 409
            email_cursor.execute(
                """SELECT username FROM system_users
                    WHERE vendor_id = ?
                      AND LOWER(COALESCE(NULLIF(login_email, ''), username)) = LOWER(?)
                      AND (? IS NULL OR person_id IS NULL OR person_id <> ?)""",
                (vendor_id, profile_email, person_id, person_id),
            )
            if email_cursor.fetchone():
                return jsonify({"error": "This email address is already used by another login"}), 409
        finally:
            email_conn.close()

    # Generic/mobile enrollment is the student enrollment path for School and
    # Hostel tenants. Faculty must use the dedicated faculty endpoints.
    metadata_conn = get_db_connection()
    try:
        metadata_cursor = metadata_conn.cursor()
        vertical = vendor_vertical(metadata_cursor, vendor_id) if vendor_id else ""
        if vendor_id and not str(shift or "").strip():
            from services.attendance_shift_service import first_active_shift_name
            metadata_cursor.execute(
                "SELECT shifts FROM companies WHERE vendor_id = ? ORDER BY id LIMIT 1",
                (vendor_id,),
            )
            company_shift_row = metadata_cursor.fetchone()
            shift = first_active_shift_name(company_shift_row[0] if company_shift_row else None) or ""
        if is_student_vertical(vertical):
            incoming_type = normalize_person_type(
                data.get("person_type") or custom_dict.get("person_type"), "student"
            )
            if incoming_type != "student":
                return jsonify({
                    "error": "Faculty must be enrolled through Faculty Enrolment"
                }), 400
            custom_dict["person_type"] = "student"

            # Updates may retain an existing class, but every resulting student
            # record must have a real class ID.
            if not custom_dict.get("class_id") and person_id:
                metadata_cursor.execute(
                    "SELECT custom_data FROM faces WHERE id = ? AND vendor_id = ?",
                    (person_id, vendor_id),
                )
                existing_scope_row = metadata_cursor.fetchone()
                existing_scope = parse_custom_data(existing_scope_row[0] if existing_scope_row else None)
                if existing_scope.get("class_id"):
                    custom_dict["class_id"] = existing_scope["class_id"]

            if not custom_dict.get("class_id") and is_classroom(vertical):
                return jsonify({
                    "error": "Class allocation is required for School students"
                }), 400

        if vertical == 'hostel':
            from services.hostel_branch_service import _branch_map, _parse_year_int
            hostel_b_map = {}
            try:
                hostel_b_map = _branch_map(metadata_conn, vendor_id)
            except Exception:
                hostel_b_map = {}

            student_branch = (
                data.get("branch")
                or custom_dict.get("branch")
                or department
                or custom_dict.get("Department")
            )
            matched_hostel_branch = None
            if student_branch and str(student_branch).strip():
                student_branch_clean = str(student_branch).strip()
            
                # Validate branch against vendor configured branches (including hostel_branches)
                metadata_cursor.execute(
                    "SELECT DISTINCT branch FROM classes WHERE vendor_id = ? AND branch IS NOT NULL AND branch <> ''",
                    (vendor_id,)
                )
                valid_branches = {r[0].strip().lower() for r in metadata_cursor.fetchall() if r[0]}
                for bk in hostel_b_map.keys():
                    valid_branches.add(bk.lower())
                metadata_cursor.execute("SELECT departments FROM vendors WHERE id = ?", (vendor_id,))
                v_dept_row = metadata_cursor.fetchone()
                if v_dept_row and v_dept_row[0]:
                    try:
                        d_list = json.loads(v_dept_row[0]) if isinstance(v_dept_row[0], str) else v_dept_row[0]
                        for d in d_list:
                            if d: valid_branches.add(str(d).strip().lower())
                    except Exception:
                        pass
                
                if valid_branches and student_branch_clean.lower() not in valid_branches:
                    return jsonify({
                        "error": f"Invalid branch '{student_branch_clean}'. Must be one of the vendor's configured branches."
                    }), 400
                
                matched_hostel_branch = hostel_b_map.get(student_branch_clean.casefold())
                custom_dict["branch"] = student_branch_clean
                if not department:
                    department = student_branch_clean

            # Normalize & validate academic_year for both web and mobile registration payloads
            if incoming_has_year:
                if incoming_year_raw is None or str(incoming_year_raw).strip() == "":
                    custom_dict["academic_year"] = None
                    custom_dict["year"] = None
                    custom_dict["class_year"] = None
                else:
                    parsed_yr = _parse_year_int(incoming_year_raw)
                    if parsed_yr is None:
                        return jsonify({"error": "Academic Year must be between Year 1 and Year 12"}), 400
                    if matched_hostel_branch and parsed_yr > int(matched_hostel_branch["duration_years"]):
                        return jsonify({
                            "error": f"Year {parsed_yr} exceeds {matched_hostel_branch['name']}'s configured duration ({matched_hostel_branch['duration_years']} years)"
                        }), 400
                    custom_dict["academic_year"] = str(parsed_yr)
                    custom_dict["year"] = str(parsed_yr)
                    custom_dict["class_year"] = str(parsed_yr)

        if vendor_id:
            from services.config_utils import load_registration_config, validate_registration_values
            registration_config = load_registration_config(vendor_id, metadata_conn)
            validation_error = validate_registration_values(
                registration_config,
                core_values={
                    "name": name,
                    "phone": phone,
                    "department": department,
                    "designation": designation,
                    "shift": shift,
                },
                custom_values=custom_dict,
            )
            if validation_error:
                return jsonify(validation_error), 400
    finally:
        metadata_conn.close()

    submitted_class_id = custom_dict.get('class_id')
    submitted_academic_payload = None
    if submitted_class_id:
        class_conn = get_db_connection()
        try:
            class_cursor = class_conn.cursor()
            class_cursor.execute(
                """SELECT class_year, division, branch, academic_session_id, program_id,
                          year_of_study, semester, status
                   FROM classes WHERE id = ? AND vendor_id = ?""",
                (submitted_class_id, vendor_id),
            )
            class_row = class_cursor.fetchone()
            if not class_row:
                return jsonify({"error": "The selected class does not belong to this business"}), 400
            if getattr(g, "user_role", None) == "year_admin" and not class_in_academic_actor_scope(
                class_conn, vendor_id, g.username, g.user_role, submitted_class_id,
            ):
                return jsonify({"error": "This class is outside your assigned academic year"}), 403
            if class_row[3] and str(class_row[7] or '').upper() != 'ACTIVE':
                return jsonify({"error": "The selected class is no longer active"}), 409
            class_year, division, branch = class_row[0], class_row[1], class_row[2]
            custom_dict.update({
                'class_id': str(submitted_class_id),
                'class_year': class_year or '',
                'division': division or '',
                'branch': branch or '',
            })
            if class_row[3] and class_row[4]:
                submitted_academic_payload = {
                    'class_id': int(submitted_class_id),
                    'academic_session_id': class_row[3],
                    'program_id': class_row[4],
                    'year_of_study': class_row[5] or class_year,
                    'semester': class_row[6],
                    'division': division,
                    'roll_number': custom_dict.get('roll_number'),
                }
        finally:
            class_conn.close()

    custom_data = json.dumps(custom_dict, separators=(',', ':')) if custom_dict else None

    try:
        conn_check = get_db_connection()
        cc = conn_check.cursor()
        # Identify Student Number
        student_number = None
        try:
            student_number = extract_student_number_from_custom_data(custom_dict)
        except Exception:
            student_number = None

        if local_uid and vendor_id:
            cc.execute(
                "SELECT id FROM faces WHERE vendor_id = ? AND local_uid = ? LIMIT 1",
                (vendor_id, local_uid),
            )
            local_match = cc.fetchone()
            # Older clients stored this key inside custom_data. Match that row
            # once and migrate it through the normal update path.
            if not local_match:
                if getattr(conn_check, "_is_pg", False):
                    cc.execute(
                        "SELECT id FROM faces WHERE vendor_id = %s "
                        "AND custom_data::jsonb->>'local_uid' = %s LIMIT 1",
                        (vendor_id, local_uid),
                    )
                else:
                    cc.execute(
                        "SELECT id FROM faces WHERE vendor_id = ? "
                        "AND (json_extract(custom_data, '$.local_uid') = ? OR custom_data LIKE ?) LIMIT 1",
                        (vendor_id, local_uid, f'%"local_uid":"{local_uid}"%'),
                    )
                local_match = cc.fetchone()
            if local_match:
                matched_person_id = str(local_match[0])
                if person_id and str(person_id) != matched_person_id:
                    conn_check.close()
                    return jsonify({
                        "error": "This device registration ID is already assigned to another person"
                    }), 409
                person_id = matched_person_id

        # 0. Automatic Finding/Merging Fallback
        # If person_id is NOT provided (e.g. registration from generic screen), 
        # try to find a person with matching identifiers to "add up" instead of creating a new row.
        if not person_id and vendor_id:
            # The device-local enrollment UUID is the idempotency key for a
            # registration.  If the server committed but the response was
            # lost, a retry updates the same person instead of creating a
            # duplicate (especially important when names are not unique).
            # A) Try match by Student ID / Number in custom_data
            if not person_id and student_number:
                if getattr(conn_check, "_is_pg", False):
                    # Postgres JSONB search
                    cc.execute("""SELECT f.id FROM faces f WHERE f.vendor_id = %s
                                  AND (f.custom_data::jsonb ->> 'student_id' = %s
                                    OR f.custom_data::jsonb ->> 'id_number' = %s
                                    OR f.custom_data::jsonb ->> 'student_number' = %s
                                    OR f.custom_data::jsonb ->> 'admission_number' = %s
                                    OR f.custom_data::jsonb ->> 'enrollment_number' = %s)
                                  AND NOT EXISTS (
                                      SELECT 1 FROM system_users su
                                      WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                        AND LOWER(su.role) = 'faculty'
                                  ) LIMIT 1""", (vendor_id, student_number, student_number, student_number, student_number, student_number))
                else:
                    # SQLite JSON search (using LIKE as fallback or json_extract if available)
                    cc.execute("""SELECT f.id FROM faces f WHERE f.vendor_id = ?
                                  AND (f.custom_data LIKE ? OR f.custom_data LIKE ? OR f.custom_data LIKE ?
                                       OR f.custom_data LIKE ? OR f.custom_data LIKE ?)
                                  AND NOT EXISTS (
                                      SELECT 1 FROM system_users su
                                      WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                        AND LOWER(su.role) = 'faculty'
                                  ) LIMIT 1""",
                               (vendor_id, f'%"student_id":"{student_number}"%', f'%"id_number":"{student_number}"%',
                                f'%"student_number":"{student_number}"%', f'%"admission_number":"{student_number}"%',
                                f'%"enrollment_number":"{student_number}"%'))
                row_id = cc.fetchone()
                if row_id:
                    person_id = str(row_id[0] if not isinstance(row_id, dict) else row_id.get("id"))
                    logger.info(f"[UPLOAD] Auto-matched student {student_number} to existing ID {person_id}")

            # B) Try match by exact Name (only if still no person_id)
            if not person_id and name:
                cc.execute("""SELECT f.id FROM faces f
                              WHERE f.vendor_id = ? AND f.name = ?
                                AND NOT EXISTS (
                                    SELECT 1 FROM system_users su
                                    WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                                      AND LOWER(su.role) = 'faculty'
                                ) LIMIT 2""", (vendor_id, name))
                matched_names = cc.fetchall()
                if len(matched_names) == 1:
                    row_id = matched_names[0]
                    person_id = str(row_id[0] if not isinstance(row_id, dict) else row_id.get("id"))
                    logger.info(f"[UPLOAD] Auto-matched name '{name}' to existing ID {person_id}")

        if getattr(g, "user_role", None) == "year_admin" and person_id and not branch_admin_can_access_student(
            conn_check, vendor_id, g.username, person_id, g.user_role,
        ):
            conn_check.close()
            return jsonify({"error": "A matching student exists outside your assigned academic year. Ask the Branch Admin to coordinate the transfer."}), 403

        if is_student_vertical(vertical) and student_number and not person_id:
            # Only block if we STILL haven't found a person to update
            cc.execute("SELECT id, custom_data FROM faces WHERE vendor_id = ?", (vendor_id,))
            rows = cc.fetchall()
            for r in rows:
                try:
                    cd = json.loads(r[1]) if r[1] else {}
                    sn = extract_student_number_from_custom_data(cd)
                    if sn and sn == student_number:
                        conn_check.close()
                        return jsonify({"error": "Duplicate student_number for this vendor"}), 409
                except Exception:
                    continue
        # Vector-based Cross-Entity Duplicate Guard:
        # Check candidate face against active parents (parent_users) and existing students/employees (faces)
        try:
            if vendor_id:
                from services.face_duplicate_service import (
                    check_student_face_duplicate,
                    extract_vectors_from_payload,
                )
                candidate_vecs = []
                if templates_list and isinstance(templates_list, list):
                    candidate_vecs.extend(extract_vectors_from_payload(templates_list))
                if templates and str(templates).strip():
                    candidate_vecs.extend(extract_vectors_from_payload(templates))

                is_dup, dup_err = check_student_face_duplicate(
                    conn=conn_check,
                    vendor_id=vendor_id,
                    candidate_vectors=candidate_vecs,
                    candidate_image=face_image,
                    exclude_person_id=person_id,
                )
                if is_dup:
                    conn_check.close()
                    return jsonify({"error": dup_err}), 409
        except Exception as _dup_e:
            logger.error(f"[UPLOAD_FACE] Error during duplicate face verification: {_dup_e}", exc_info=True)
        conn_check.close()
    except Exception:
        pass

    conn = get_db_connection()
    c = conn.cursor()
    assigned_display_id = None
    
    try:
        if vendor_id:
            acquire_vendor_mutation_locks(conn, [vendor_id])
        student_record_flow = is_student_vertical(vertical)
        if vendor_id and server_bulk_embeddings:
            if person_id:
                assert_face_profile_capacity(conn, vendor_id, person_id)
            else:
                assert_capacity(conn, vendor_id, "face_profiles")
        # 2. Employee Limit Check & Operation
        if not person_id and vendor_id and not student_record_flow:
            # New mobile enrolments for a vendor share one sequence. Serialize
            # the limit check and MAX+1 allocation so concurrent devices cannot
            # assign the same display ID.
            if getattr(conn, "_is_pg", False):
                c.execute("SELECT pg_advisory_xact_lock(?)", (int(vendor_id),))
            else:
                c.execute("BEGIN IMMEDIATE")

            # Check limit (only for new users)
            c.execute("SELECT max_employees FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
            sub = c.fetchone()
            max_employees = (sub[0] if sub and sub[0] is not None else 50)
            
            c.execute("SELECT COUNT(*) FROM faces WHERE vendor_id = ?", (vendor_id,))
            current_count = c.fetchone()[0]
            
            if current_count >= max_employees:
                conn.close()
                return jsonify({"error": f"Employee Limit Reached ({max_employees}). Upgrade your plan."}), 403

        if face_image:
            try:
                # Always compress, regardless of storage backend
                data_part = face_image.split(",")[-1] if "," in face_image else face_image
                raw_body = base64.b64decode(data_part)
                processed_body = compress_image(raw_body)
                face_image = base64.b64encode(processed_body).decode('utf-8')
                
                if OBJECT_STORAGE_ENABLED:
                    s3_url = upload_base64_image(name or f"face_{datetime.now().timestamp()}", face_image)
                    if s3_url:
                        # Store the durable object key. Presigned URLs expire and
                        # are generated only when an authenticated client asks.
                        face_image = s3_url
            except Exception as e:
                print(f"Image processing error: {e}")
                pass
        if person_id:
            if is_student_vertical(vertical):
                c.execute(
                    "SELECT role FROM system_users WHERE person_id = ? AND vendor_id = ? "
                    "AND LOWER(role) = 'faculty' LIMIT 1",
                    (person_id, vendor_id),
                )
                if c.fetchone():
                    return jsonify({
                        "error": "A faculty profile cannot be edited through Student Enrolment"
                    }), 409
            if caller_vendor_id:
                c.execute(
                    "SELECT name, templates, face_image, phone, department, designation, shift, vendor_id, custom_data FROM faces WHERE id=? AND vendor_id=?",
                    (person_id, caller_vendor_id),
                )
            else:
                c.execute(
                    "SELECT name, templates, face_image, phone, department, designation, shift, vendor_id, custom_data FROM faces WHERE id=?",
                    (person_id,),
                )
            row = c.fetchone()
            if not row:
                return jsonify({"error": "Person not found"}), 404
            

            existing = {
                "name": row[0],
                "templates": row[1],
                "face_image": row[2],
                "phone": row[3],
                "department": row[4],
                "designation": row[5],
                "shift": row[6],
                "vendor_id": row[7],
                "custom_data": row[8]
            }
            old = parse_custom_data(existing["custom_data"])
            for k, v in custom_dict.items():
                # Only overwrite if the new value is non-empty.
                if v is not None and str(v).strip() != "":
                    old[k] = v
            if phone is not None and str(phone).strip() != "":
                old["phone"] = str(phone).strip()
                old["mobile_number"] = str(phone).strip()
                old["phone_number"] = str(phone).strip()
            if is_student_vertical(vertical):
                old["person_type"] = "student"
            custom_data = json.dumps(old, separators=(',', ':')) if old else None
            fields = []
            params = []
            if name is not None:
                fields.append("name=?"); params.append(name)
            if templates is not None and templates != "":
                fields.append("templates=?"); params.append(templates)
            elif templates_list and isinstance(templates_list, list) and len(templates_list) > 0:
                fields.append("templates=?"); params.append(json.dumps(templates_list))
            if face_image is not None and face_image != "":
                fields.append("face_image=?"); params.append(face_image)
            if phone is not None and phone != "":
                fields.append("phone=?"); params.append(phone)
            if department is not None and department != "":
                fields.append("department=?"); params.append(department)
            if designation is not None and designation != "":
                fields.append("designation=?"); params.append(designation)
            if shift is not None and shift != "":
                fields.append("shift=?"); params.append(shift)
            if caller_vendor_id is None and vendor_id is not None:
                fields.append("vendor_id=?"); params.append(vendor_id)
            if custom_data is not None:
                fields.append("custom_data=?"); params.append(custom_data)
            if local_uid:
                fields.append("local_uid=?"); params.append(local_uid)
            
            # display_id is a server-managed serial number. External employee
            # or student identifiers belong in custom_data and must not restore
            # a stale serial after another device deletes/reorders the roster.

            if not fields:
                new_id = person_id
            else:
                q = "UPDATE faces SET " + ", ".join(fields) + " WHERE id=?"
                params.append(person_id)
                c.execute(q, params)
                new_id = person_id
                
                # CRITICAL: Sync metadata to person_embeddings if scope changed
                # Ensure the recognition engine can still find these embeddings under the new class/division/branch
                if submitted_class_id or class_year is not None or division is not None or branch is not None:
                    sync_fields = []
                    sync_params = []
                    if class_year is not None: sync_fields.append("class_year = ?"); sync_params.append(str(class_year))
                    if division is not None: sync_fields.append("division = ?"); sync_params.append(str(division))
                    if branch is not None: sync_fields.append("branch = ?"); sync_params.append(str(branch))
                    if sync_fields:
                        sync_params.append(person_id)
                        c.execute(f"UPDATE person_embeddings SET {', '.join(sync_fields)} WHERE person_id = ?", sync_params)
                
                # If face image is updated, refresh server-side AdaFace person_embeddings
                if face_image is not None and face_image != "":
                    emb_sp = "emb_refresh_sp"
                    sp_active = False
                    try:
                        from services.batch_recognition import EMBEDDING_MODEL_VERSION
                        resolved_scope = class_scope_for(old)
                        emb_year = str(class_year if class_year is not None else (resolved_scope.get("class_year") or ""))
                        emb_div = str(division if division is not None else (resolved_scope.get("division") or ""))
                        emb_branch = str(branch if branch is not None else (resolved_scope.get("branch") or ""))
                        vid = existing.get("vendor_id") or vendor_id
                        if getattr(conn, "_is_pg", False):
                            c.execute(f"SAVEPOINT {emb_sp}")
                            sp_active = True
                        if vid is not None:
                            c.execute("DELETE FROM person_embeddings WHERE person_id = ? AND vendor_id = ?", (person_id, vid))
                        else:
                            c.execute("DELETE FROM person_embeddings WHERE person_id = ?", (person_id,))
                        for emb in server_bulk_embeddings:
                            vec_blob = emb.astype(np.float32).tobytes()
                            c.execute(
                                """INSERT INTO person_embeddings
                                   (vendor_id, person_id, class_year, division, branch, vec, dim, model_version, source, status)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                (
                                    vid,
                                    person_id,
                                    emb_year,
                                    emb_div,
                                    emb_branch,
                                    vec_blob,
                                    int(emb.size),
                                    EMBEDDING_MODEL_VERSION,
                                    'registration',
                                    'trusted',
                                ),
                            )
                        if sp_active:
                            c.execute(f"RELEASE SAVEPOINT {emb_sp}")
                            sp_active = False
                        invalidate_vendor_emb_cache(vid)
                    except Exception as emb_exc:
                        logger.warning("Could not refresh AdaFace embeddings on person update: %s", emb_exc)
                        if sp_active:
                            try:
                                c.execute(f"ROLLBACK TO SAVEPOINT {emb_sp}")
                                c.execute(f"RELEASE SAVEPOINT {emb_sp}")
                            except Exception:
                                pass

            try:
                phone_changed = (
                    phone is not None
                    and phone != ""
                    and str(phone) != str(existing.get("phone") or "")
                )
                updated_cd = custom_data if custom_data is not None else existing.get("custom_data")
                if phone_changed:
                    student_number_for_parent = None
                    try:
                        cd_obj = json.loads(updated_cd) if updated_cd else {}
                        if isinstance(cd_obj, dict):
                            student_number_for_parent = str(cd_obj.get("student_id") or cd_obj.get("id_number") or "").strip()
                    except Exception:
                        student_number_for_parent = None
                    if student_number_for_parent:
                        c.execute(
                            "UPDATE parent_users SET contact_phone = ?, device_id = NULL, fcm_token = NULL, session_version = COALESCE(session_version, 1) + 1 WHERE vendor_id = ? AND student_number = ?",
                            (phone, existing.get("vendor_id"), student_number_for_parent),
                        )
                    
                # Login identity synchronization must run for email-only edits,
                # not just when the phone number changes.
                c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (existing.get("vendor_id"),))
                s_row = c.fetchone()
                features = json.loads(s_row[0]) if s_row and s_row[0] else []
                if 'leave_management' in features:
                    effective_phone = str(phone or existing.get("phone") or "").strip()
                    sync_person_login_identity(
                        conn,
                        person_id=person_id,
                        vendor_id=existing.get("vendor_id"),
                        profile=updated_cd,
                        phone=effective_phone,
                        old_phone=existing.get("phone"),
                        phone_changed=phone_changed,
                        student_account=is_student_vertical(vertical),
                        password_hasher=hash_password,
                    )
            except LoginIdentityConflictError:
                raise
            except Exception:
                logger.exception("Unable to synchronize login identity for person_id=%s", person_id)
                raise
        else:
            # Insert New
            to_store_templates = None
            if templates is not None and templates != "":
                to_store_templates = templates
            elif templates_list and isinstance(templates_list, list) and len(templates_list) > 0:
                to_store_templates = json.dumps(templates_list)
            else:
                to_store_templates = ""
            # Serialize per-vendor ID allocation on PostgreSQL so simultaneous
            # enrollments from multiple kiosks cannot receive the same display ID.
            if getattr(conn, "_is_pg", False):
                c.execute("SELECT pg_advisory_xact_lock(481516, ?)", (int(vendor_id),))

            # Allocate the next vendor-visible serial. Deletion compacts this
            # sequence transactionally and syncs changed values to all clients.
            c.execute("SELECT COALESCE(MAX(display_id), 0) + 1 FROM faces WHERE vendor_id = ?", (vendor_id,))
            next_display_id = c.fetchone()[0]
            assigned_display_id = int(next_display_id)

            insert_sql = """
                INSERT INTO faces (local_uid, name, templates, face_image, phone, department, designation, shift, vendor_id, custom_data, display_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            # ``local_uid`` is the device idempotency key.  PostgreSQL and
            # SQLite both use a partial unique index because null means an
            # older client supplied no key.  The conflict target must include
            # the same predicate; null-key registrations are ordinary inserts.
            if local_uid:
                insert_sql += """
                ON CONFLICT (vendor_id, local_uid) WHERE local_uid IS NOT NULL DO UPDATE SET
                    name = EXCLUDED.name,
                    templates = EXCLUDED.templates,
                    face_image = EXCLUDED.face_image,
                    phone = EXCLUDED.phone,
                    department = EXCLUDED.department,
                    designation = EXCLUDED.designation,
                    shift = EXCLUDED.shift,
                    custom_data = EXCLUDED.custom_data
                """
            if getattr(conn, "_is_pg", False):
                insert_sql += " RETURNING id, display_id"
            
            c.execute(insert_sql, (local_uid, name, to_store_templates, face_image, phone or "", department or "", designation or "", shift or "", vendor_id, custom_data, next_display_id))
            
            if getattr(conn, "_is_pg", False):
                inserted_row = c.fetchone()
                new_id = inserted_row[0]
                assigned_display_id = int(inserted_row[1])
            elif local_uid:
                c.execute(
                    "SELECT id, display_id FROM faces WHERE vendor_id = ? AND local_uid = ? LIMIT 1",
                    (vendor_id, local_uid),
                )
                inserted_row = c.fetchone()
                new_id = inserted_row[0]
                assigned_display_id = int(inserted_row[1])
            else:
                new_id = c.lastrowid
            
            # --- Automated Student Login Creation ("Inking") ---
            try:
                # Check if leave management is enabled for this vendor
                c.execute("SELECT features FROM subscriptions WHERE vendor_id = ?", (vendor_id,))
                s_row = c.fetchone()
                features = json.loads(s_row[0]) if s_row and s_row[0] else []
                
                if 'leave_management' in features:
                    # Login identity is the registered email. Employee/student
                    # numbers remain profile fields and are never credentials.
                    cd_obj = json.loads(custom_data) if custom_data else {}
                    login_email = login_email_from_profile(cd_obj)
                    student_phone = str(phone or "").strip()
                    
                    if login_email and (is_student_vertical(vertical) or student_phone):
                        # Check if user already exists
                        if not tenant_email_exists(conn, vendor_id, login_email):
                            account_key = tenant_username(conn, vendor_id, login_email)
                            # Academic students are passwordless; legacy
                            # non-student leave accounts retain mobile access.
                            login_role = 'student' if is_student_vertical(vertical) else 'user'
                            sys_cols = get_table_columns(conn, "system_users")
                            is_kiosk_field = ", is_kiosk" if "is_kiosk" in sys_cols else ""
                            is_kiosk_val = ", 0" if "is_kiosk" in sys_cols else ""
                            if login_role == 'student':
                                c.execute(
                                    f"""INSERT INTO system_users
                                           (username, login_email, password, password_plain, role, vendor_id, person_id,
                                            has_set_password, force_password_change{is_kiosk_field})
                                       VALUES (?, ?, NULL, NULL, ?, ?, ?, 0, 0{is_kiosk_val})""",
                                    (account_key, login_email, login_role, vendor_id, new_id)
                                )
                            else:
                                c.execute(
                                    f"INSERT INTO system_users (username, login_email, password, password_plain, role, vendor_id, person_id{is_kiosk_field}) VALUES (?, ?, ?, NULL, ?, ?, ?{is_kiosk_val})",
                                    (account_key, login_email, hash_password(student_phone), login_role, vendor_id, new_id)
                                )
                            # We don't need to commit here if the outer transaction commits
            except Exception as e:
                pass # Non-critical if auto-creation fails 
            
            # Invalidate cache and persist AdaFace embeddings for new insert
            emb_sp = "emb_insert_sp"
            sp_active = False
            try:
                if server_bulk_embeddings:
                    from services.batch_recognition import EMBEDDING_MODEL_VERSION
                    if getattr(conn, "_is_pg", False):
                        c.execute(f"SAVEPOINT {emb_sp}")
                        sp_active = True
                    for emb in server_bulk_embeddings:
                        vec_blob = emb.astype(np.float32).tobytes()
                        c.execute(
                            """INSERT INTO person_embeddings
                               (vendor_id, person_id, class_year, division, branch, vec, dim, model_version, source, status)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                vendor_id,
                                new_id,
                                str(class_year or ''),
                                str(division or ''),
                                str(branch or ''),
                                vec_blob,
                                int(emb.size),
                                EMBEDDING_MODEL_VERSION,
                                'registration',
                                'trusted',
                            ),
                        )
                    if sp_active:
                        c.execute(f"RELEASE SAVEPOINT {emb_sp}")
                        sp_active = False

                invalidate_vendor_emb_cache(vendor_id)
            except Exception as emb_exc:
                logger.warning("Could not persist AdaFace embeddings on person insert: %s", emb_exc)
                if sp_active:
                    try:
                        c.execute(f"ROLLBACK TO SAVEPOINT {emb_sp}")
                        c.execute(f"RELEASE SAVEPOINT {emb_sp}")
                    except Exception:
                        pass

        if submitted_academic_payload:
            from services.academic_lifecycle_service import enroll_student
            enroll_student(
                conn, vendor_id, int(new_id), submitted_academic_payload,
                getattr(g, 'username', '') or 'registration', source='REGISTRATION',
                ensure_schema=False, commit=False,
            )

        # Send a lightweight authoritative row with the socket event. Web and
        # kiosk clients can update metadata immediately without downloading
        # every employee's image and face template again.
        c.execute(
            """SELECT id, name, phone, department, designation, shift,
                      vendor_id, custom_data, display_id
                 FROM faces WHERE id = ?""",
            (new_id,),
        )
        committed_row = c.fetchone()
        committed_person = None
        if committed_row:
            committed_person = {
                "id": str(committed_row[0]),
                "person_id": str(committed_row[0]),
                "name": committed_row[1] or "",
                "phone": committed_row[2] or "",
                "department": committed_row[3] or "",
                "designation": committed_row[4] or "",
                "shift": committed_row[5] or "",
                "vendor_id": committed_row[6],
                "custom_data": parse_custom_data(committed_row[7]),
                "display_id": committed_row[8],
            }

        conn.commit()

        face_assets_changed = bool(
            face_image or templates or
            (templates_list and isinstance(templates_list, list))
        )
        realtime_action = (
            "insert" if not person_id else
            ("face_update" if face_assets_changed else "metadata_update")
        )

        # Schedule async metric projection retrain (3-second debounce).
        try:
            from metric_learning import schedule_retrain as _sched_retrain
            _sched_retrain(int(vendor_id or 0))
        except Exception:
            pass

        # Emit real-time updates immediately after commit â€” don't block on reindex
        cache_delete_vendor_prefix(vendor_id)
        cache_delete("admin_stats")
        if vendor_id:
            socketio.emit(
                'persons_updated',
                {
                    'vendor_id': vendor_id,
                    'action': realtime_action,
                    'person_id': str(person_id or new_id),
                    'person': committed_person,
                },
                room=f"vendor_{vendor_id}",
            )
            socketio.emit('vendor_updated', {'vendor_id': vendor_id}, room='super_admin')
            try:
                from notifications import send_face_sync_fcm
                send_face_sync_fcm(vendor_id, "insert" if not person_id else "update", person_id or new_id)
            except Exception:
                pass

        return jsonify({
            "status": "success",
            "message": f"Face for {name} saved.",
            "person_id": new_id,
            "display_id": (
                committed_person.get("display_id")
                if committed_person else assigned_display_id
            ),
            "vendor_id": vendor_id,
            "person": committed_person,
        })
    except LoginIdentityConflictError as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"error": str(e)}), 409
    except SubscriptionCapacityError as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"error": str(e), "code": e.code, "resource": e.resource}), e.status
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        busy_response = _transaction_busy_response(e, operation="person registration or update")
        if busy_response:
            return busy_response
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/sync/device-token", methods=["POST"], endpoint="sync_device_token_route")
def register_device_token():
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    data = request.get_json(silent=True) or {}
    if not vendor_id:
        vendor_id = data.get("vendor_id")
    if not vendor_id:
        return jsonify({"error": "Unauthorized"}), 401
    
    fcm_token = str(data.get("fcm_token") or "").strip()
    if not fcm_token:
        return jsonify({"error": "fcm_token is required"}), 400
    device_id = str(data.get("device_id") or "").strip() or None

    conn = get_db_connection()
    c = conn.cursor()
    try:
        is_pg = getattr(conn, "_is_pg", False)
        if is_pg:
            c.execute(
                """INSERT INTO vendor_device_tokens (vendor_id, device_id, fcm_token, updated_at)
                   VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                   ON CONFLICT (vendor_id, fcm_token)
                   DO UPDATE SET device_id = EXCLUDED.device_id, updated_at = CURRENT_TIMESTAMP""",
                (vendor_id, device_id, fcm_token)
            )
        else:
            c.execute(
                """INSERT INTO vendor_device_tokens (vendor_id, device_id, fcm_token, updated_at)
                   VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(vendor_id, fcm_token)
                   DO UPDATE SET device_id = excluded.device_id, updated_at = CURRENT_TIMESTAMP""",
                (vendor_id, device_id, fcm_token)
            )
        conn.commit()
        return jsonify({"status": "success", "message": "Device token registered"})
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/sync/download", methods=["GET"], endpoint="sync_download_route")
@require_feature("mobile_app")
@track_metrics("sync_download")
@rate_limit(limit=120, window=60)
def download_faces():
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    vertical = vendor_vertical(c, vendor_id) if vendor_id else ""
    try:
        wanted_type = requested_person_type(request.args.get("person_type"), vertical)
    except ValueError as exc:
        conn.close()
        return jsonify({"error": str(exc)}), 400
    if getattr(g, "user_role", None) == "faculty":
        wanted_type = "student"

    include_assets = str(request.args.get("include_assets", "true")).strip().lower() not in {
        "0", "false", "no", "off"
    }
    include_face_images = include_assets and str(
        request.args.get("include_face_images", "true")
    ).strip().lower() not in {"0", "false", "no", "off"}

    requested_cursor = request.args.get("cursor")
    delta_cursor = None
    if requested_cursor is not None and vendor_id and getattr(g, "user_role", None) != "faculty":
        try:
            delta_cursor = max(0, int(requested_cursor))
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": "Invalid sync cursor"}), 400

    current_cursor = 0
    changed_ids = None
    deleted_ids = []
    if vendor_id:
        try:
            c.execute("SELECT COALESCE(MIN(seq), 0), COALESCE(MAX(seq), 0) FROM face_sync_changes WHERE vendor_id = ?", (vendor_id,))
            seq_row = c.fetchone()
            min_seq = int(seq_row[0] or 0)
            current_cursor = int(seq_row[1] or 0)
            if delta_cursor is not None:
                if delta_cursor > current_cursor or (min_seq > 1 and delta_cursor < (min_seq - 1)):
                    # The server ledger was rebuilt/restored, or change log was pruned past retention window.
                    # Force one complete reconciliation instead of trusting an expired cursor.
                    delta_cursor = None
                else:
                    c.execute(
                        "SELECT person_id, operation FROM face_sync_changes WHERE vendor_id = ? AND seq > ? ORDER BY seq ASC",
                        (vendor_id, delta_cursor),
                    )
                    latest_operations = {}
                    for change in c.fetchall() or []:
                        latest_operations[int(change[0])] = str(change[1] or "").upper()
                    deleted_ids = [person_id for person_id, op in latest_operations.items() if op == "DELETE"]
                    changed_ids = [person_id for person_id, op in latest_operations.items() if op != "DELETE"]
                    if not changed_ids:
                        conn.close()
                        return jsonify({
                            "faces": [], "deleted_ids": deleted_ids,
                            "cursor": current_cursor, "full_sync": False,
                        })
        except Exception:
            # During a rolling deployment the schema may not exist yet. Serving a
            # complete roster is safe and keeps old and new clients compatible.
            delta_cursor = None
            changed_ids = None
            deleted_ids = []
    
    template_column = "f.templates" if include_assets else "NULL AS templates"
    image_column = "f.face_image" if include_face_images else "NULL AS face_image"
    asset_columns = f"{template_column}, {image_column}"
    query = f"""
        SELECT f.id, f.display_id, f.name, f.phone, f.department,
               f.designation, f.shift, f.vendor_id, f.custom_data,
               {asset_columns},
               CASE WHEN f.face_image IS NOT NULL AND f.face_image <> '' THEN 1 ELSE 0 END AS has_face_image,
               (SELECT su.role FROM system_users su
                WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                ORDER BY CASE LOWER(su.role) WHEN 'faculty' THEN 0 WHEN 'student' THEN 1 ELSE 2 END
                LIMIT 1) AS system_role,
                f.student_status, f.hostel_status, f.login_enabled,
                f.exit_date, f.exit_reason, f.status_updated_at, f.status_updated_by
        FROM faces f
    """
    params = []
    
    rows = []
    if vendor_id:
        if g.user_role == 'faculty':
            # 1. Identify which classes this faculty is assigned to
            c.execute("SELECT id, class_year, division, branch, mapped_subjects FROM classes WHERE vendor_id = ?", (vendor_id,))
            all_classes_rows = c.fetchall() or []
            assigned_set = set()
            
            # Fetch all known identifiers for this faculty (name, email, username)
            faculty_ids = _get_faculty_identifiers(c, g.username)
            
            for cl in all_classes_rows:
                try:
                    # In Postgres DictRow or SQLite Row, index access works
                    ms_raw = cl[4] if not hasattr(cl, 'keys') else cl['mapped_subjects']
                    ms = json.loads(ms_raw) if ms_raw else []
                    if any(_faculty_matches(m.get('faculty', ''), faculty_ids) for m in ms):
                        class_id = cl[0] if not hasattr(cl, 'keys') else cl['id']
                        y = cl[1] if not hasattr(cl, 'keys') else cl['class_year']
                        d = cl[2] if not hasattr(cl, 'keys') else cl['division']
                        b = cl[3] if not hasattr(cl, 'keys') else cl['branch']
                        assigned_set.add((str(class_id or '').strip(), str(y or '').strip().lower(),
                                         str(d or '').strip().lower(), 
                                         str(b or '').strip().lower()))
                except: pass
            
            # Also check lectures
            c.execute("SELECT DISTINCT class_year, division, branch FROM lectures WHERE vendor_id = ? AND teacher = ?", (vendor_id, g.username))
            for lc in c.fetchall():
                y = lc[0] if not hasattr(lc, 'keys') else lc['class_year']
                d = lc[1] if not hasattr(lc, 'keys') else lc['division']
                b = lc[2] if not hasattr(lc, 'keys') else lc['branch']
                assigned_set.add(("", str(y or '').strip().lower(),
                                 str(d or '').strip().lower(), 
                                 str(b or '').strip().lower()))
            
            assigned_classes = list(assigned_set)
            if not assigned_classes:
                conn.close()
                return jsonify({"faces": []})
            
            # 2. Fetch all faces for vendor and filter
            c.execute(query + " WHERE f.vendor_id = ?", (vendor_id,))
            all_vendor_faces = c.fetchall()
            for f in all_vendor_faces:
                r = dict(f)
                custom = parse_custom_data(r.get("custom_data"))
                if person_type_for(custom, r.get("system_role"), vertical) != "student":
                    continue
                if any(class_scope_matches(
                    custom, class_id=class_id, class_year=ly,
                    division=ld, branch=lb,
                ) for class_id, ly, ld, lb in assigned_classes):
                    rows.append(f)
        else:
            # For admin/owner, fetch all for vendor
            if changed_ids is not None:
                placeholders = ",".join(["?"] * len(changed_ids))
                c.execute(
                    query + f" WHERE f.vendor_id = ? AND f.id IN ({placeholders}) ORDER BY f.display_id ASC",
                    [vendor_id, *changed_ids],
                )
            else:
                c.execute(query + " WHERE f.vendor_id = ? ORDER BY f.display_id ASC", (vendor_id,))
            rows = c.fetchall()
    else:
        # No vendor_id (SuperAdmin), fetch all
        c.execute(query + " ORDER BY f.display_id ASC", [])
        rows = c.fetchall()

    image_versions = load_person_image_versions(
        conn, c, vendor_id,
        [(dict(row) if not isinstance(row, dict) else row).get("id") for row in rows],
    )
    conn.close()
    
    resp_faces = []
    for row in rows:
        r = dict(row)
        custom = parse_custom_data(r.get("custom_data"))
        resolved_type = person_type_for(custom, r.get("system_role"), vertical)
        if wanted_type and resolved_type != wanted_type:
            continue
        custom["person_type"] = resolved_type
        r_status = (r.get("student_status") or "active").lower()
        r_hostel = (r.get("hostel_status") or ("resident" if vertical == "hostel" else "not_applicable")).lower()
        r_login_enabled = bool(r.get("login_enabled", 1) if r.get("login_enabled") is not None else 1)

        is_active_for_sync = (r_status == "active" and r_login_enabled)
        if vertical == "hostel" and r_hostel == "left_hostel":
            is_active_for_sync = False
        if not is_active_for_sync:
            person_id_int = int(r.get("id"))
            if changed_ids is not None and person_id_int in changed_ids:
                if person_id_int not in deleted_ids:
                    deleted_ids.append(person_id_int)
            continue
        face_item = {
            "id": str(r.get("id")),
            "display_id": r.get("display_id") or r.get("id"),
            "name": r.get("name"),
            "templates": r.get("templates"),
            "face_image": r.get("face_image"),
            "phone": r.get("phone", ""),
            "department": r.get("department", ""),
            "designation": r.get("designation", ""),
            "shift": r.get("shift", ""),
            "role": r.get("system_role"),
            "person_type": resolved_type,
            "custom_data": custom,
        }

        if bool(r.get("has_face_image", 0)):
            face_item["image_url"] = _person_image_url(
                r.get("id"), image_versions.get(int(r.get("id")))
            )
        
        try:
            if face_item["face_image"] and isinstance(face_item["face_image"], str) and face_item["face_image"].startswith("s3://"):
                face_item["face_image"] = presigned_url_for_key(face_item["face_image"])
            elif face_item["face_image"] and isinstance(face_item["face_image"], str) and face_item["face_image"].startswith("http"):
                face_item["image_url"] = face_item["face_image"]
        except: pass
        
        resp_faces.append(face_item)

    return jsonify({
        "faces": resp_faces,
        "deleted_ids": deleted_ids,
        "cursor": current_cursor,
        "full_sync": delta_cursor is None,
    })


@faces_bp.route("/sync/delete/<name>", methods=["DELETE"])
@require_feature("mobile_app", "enable_attendance", "manage_users", "employee_management")
def delete_face(name):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    if not name:
        return jsonify({"error": "Missing name"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        face_rows = []
        if vendor_id:
            # Serialize all destructive person mutations for this tenant before
            # touching dependency tables or display IDs.
            acquire_vendor_mutation_locks(conn, [vendor_id])
            c.execute("SELECT id, vendor_id, display_id, phone, custom_data, name FROM faces WHERE LOWER(TRIM(name)) = LOWER(TRIM(?)) AND vendor_id = ?", (name, vendor_id))
            face_rows = c.fetchall() or []
        else:
            c.execute("SELECT id, vendor_id, display_id, phone, custom_data, name FROM faces WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (name,))
            face_rows = c.fetchall() or []
            if face_rows:
                # Superadmin operations may span tenants. Lock them in sorted
                # order, then re-read only the originally matched records to
                # close the lookup-to-delete race without capturing a person
                # concurrently registered under a previously unseen tenant.
                matched_ids = [int(row[0]) for row in face_rows]
                acquire_vendor_mutation_locks(conn, [row[1] for row in face_rows])
                matched_placeholders = ",".join("?" for _ in matched_ids)
                c.execute(
                    f"SELECT id, vendor_id, display_id, phone, custom_data, name FROM faces WHERE id IN ({matched_placeholders})",
                    matched_ids,
                )
                face_rows = c.fetchall() or []
        
        if not face_rows:
            return jsonify({"error": "User not found"}), 404

        def _safe_execute(_sql, _args=()):
            is_pg = getattr(conn, "_is_pg", False)
            try:
                if is_pg:
                    c.execute("SAVEPOINT sp_safe_exec")
                c.execute(_sql, _args)
                if is_pg:
                    c.execute("RELEASE SAVEPOINT sp_safe_exec")
            except Exception as _e:
                import logging
                logging.getLogger(__name__).warning(f"Safe execute skipped: {_sql!r} -> {_e}")
                if is_pg:
                    c.execute("ROLLBACK TO SAVEPOINT sp_safe_exec")
                if is_retryable_transaction_error(_e):
                    raise

        for r in face_rows:
            v_id = r[1]
            p_id = r[0]
            # CRITICAL: Clean up embeddings for this person
            _safe_execute("DELETE FROM person_embeddings WHERE person_id = ?", (p_id,))
            # If this face is a faculty member, unassign from classes
            try:
                if getattr(conn, "_is_pg", False): c.execute("SAVEPOINT sp_fac")
                c.execute("SELECT username FROM system_users WHERE person_id = ? AND role = 'faculty'", (p_id,))
                fac_rows = c.fetchall() or []
                if getattr(conn, "_is_pg", False): c.execute("RELEASE SAVEPOINT sp_fac")
                fac_usernames = [row[0] for row in fac_rows if row[0]]
                if fac_usernames and v_id:
                    _unassign_faculty_from_classes(c, conn, v_id, fac_usernames)
            except Exception as _e:
                if getattr(conn, "_is_pg", False): c.execute("ROLLBACK TO SAVEPOINT sp_fac")
                if is_retryable_transaction_error(_e):
                    raise
                pass

            # Remove every FK dependency before deleting the faces row. This
            # includes payroll advances, which previously blocked PostgreSQL
            # deletions with advances_person_id_fkey.
            p_name = r[5] if len(r) > 5 else name
            delete_person_dependencies(_safe_execute, p_id, v_id, name=p_name)

        if vendor_id:
            c.execute("DELETE FROM faces WHERE LOWER(TRIM(name)) = LOWER(TRIM(?)) AND vendor_id = ?", (name, vendor_id))
        else:
            delete_ids = [int(row[0]) for row in face_rows]
            delete_placeholders = ",".join("?" for _ in delete_ids)
            c.execute(f"DELETE FROM faces WHERE id IN ({delete_placeholders})", delete_ids)
        deleted_faces = c.rowcount

        by_vendor = {}
        student_numbers_by_vendor = {}
        phones_by_vendor = {}
        try:
            for r in face_rows:
                pid = r[0]
                vid = r[1]
                if vid is None:
                    continue
                by_vendor.setdefault(int(vid), []).append(int(pid))
                sn = None
                try:
                    c_data = r[4]  # custom_data is column index 4
                    if c_data:
                        cd = json.loads(c_data) if isinstance(c_data, str) else c_data
                        if isinstance(cd, dict):
                            sn = str(cd.get("student_id") or cd.get("student_number") or cd.get("id_number") or "").strip()
                except Exception:
                    sn = None
                if sn:
                    student_numbers_by_vendor.setdefault(int(vid), set()).add(sn)
                try:
                    ph = r[3]  # phone is column index 3
                    if ph:
                        phones_by_vendor.setdefault(int(vid), set()).add(str(ph).strip())
                except Exception:
                    pass
            for vid, ids in by_vendor.items():
                placeholders = ",".join(["?"] * len(ids))
                _safe_execute(
                    f"DELETE FROM attendance_events WHERE vendor_id = ? AND (person_id IN ({placeholders}) OR legacy_attendance_id IN (SELECT id FROM attendance WHERE vendor_id = ? AND (name = ? OR person_id IN ({placeholders}))))",
                    [vid, *ids, vid, name, *ids],
                )
                _safe_execute(
                    f"DELETE FROM attendance WHERE vendor_id = ? AND (name = ? OR person_id IN ({placeholders}))",
                    [vid, name, *ids],
                )
                _safe_execute(
                    f"DELETE FROM student_parents WHERE vendor_id = ? AND person_id IN ({placeholders})",
                    [vid, *ids],
                )
                _safe_execute(
                    f"DELETE FROM parent_users WHERE vendor_id = ? AND selected_person_id IN ({placeholders}) AND NOT EXISTS (SELECT 1 FROM student_parents WHERE parent_id = parent_users.id AND person_id NOT IN ({placeholders}))",
                    [vid, *ids, *ids],
                )
                _safe_execute(
                    f"UPDATE parent_users SET selected_person_id = NULL WHERE vendor_id = ? AND selected_person_id IN ({placeholders})",
                    [vid, *ids],
                )
                # Delete leave requests and lecture attendance for the deleted person(s)
                _safe_execute(
                    f"DELETE FROM leave_requests WHERE vendor_id = ? AND student_id IN ({placeholders})",
                    [vid, *ids],
                )
                _safe_execute(
                    f"DELETE FROM lecture_attendance WHERE vendor_id = ? AND person_id IN ({placeholders})",
                    [vid, *ids],
                )
                # Delete all embeddings for the deleted person(s)
                _safe_execute(
                    f"DELETE FROM person_embeddings WHERE vendor_id = ? AND person_id IN ({placeholders})",
                    [vid, *ids],
                )
                # Delete system_users (student logins) for the deleted person(s)
                _safe_execute(
                    f"DELETE FROM system_users WHERE person_id IN ({placeholders})",
                    ids,
                )
                # Invalidate embedding cache for this vendor
                for k in list(_VENDOR_EMB_CACHE.keys()):
                    if isinstance(k, (int, str)) and str(k).startswith(str(vid)):
                        del _VENDOR_EMB_CACHE[k]
                    elif isinstance(k, tuple) and len(k) > 0 and k[0] == vid:
                        del _VENDOR_EMB_CACHE[k]
                for sn in sorted(student_numbers_by_vendor.get(int(vid), set())):
                    _safe_execute("DELETE FROM parent_tokens WHERE vendor_id = ? AND student_number = ?", (vid, sn))
                    _safe_execute("DELETE FROM parent_users WHERE vendor_id = ? AND student_number = ? AND NOT EXISTS (SELECT 1 FROM student_parents WHERE parent_id = parent_users.id)", (vid, sn))
                for ph in sorted(phones_by_vendor.get(int(vid), set())):
                    try:
                        if getattr(conn, "_is_pg", False): c.execute("SAVEPOINT sp_ph_del")
                        c.execute("SELECT id, student_number FROM parent_users WHERE vendor_id = ? AND contact_phone = ?", (vid, ph))
                        rows_pu = c.fetchall() or []
                        if getattr(conn, "_is_pg", False): c.execute("RELEASE SAVEPOINT sp_ph_del")
                        parent_ids = [row[0] for row in rows_pu if row and row[0] is not None]
                        if parent_ids:
                            ph_placeholders = ",".join(["?"] * len(parent_ids))
                            _safe_execute(f"DELETE FROM student_parents WHERE vendor_id = ? AND parent_id IN ({ph_placeholders})", [vid, *parent_ids])
                        for pu_row in rows_pu:
                            sn_val = pu_row[1]
                            if sn_val:
                                _safe_execute("DELETE FROM parent_tokens WHERE vendor_id = ? AND student_number = ?", (vid, str(sn_val).strip()))
                        _safe_execute("DELETE FROM parent_users WHERE vendor_id = ? AND contact_phone = ? AND NOT EXISTS (SELECT 1 FROM student_parents WHERE parent_id = parent_users.id)", (vid, ph))
                    except Exception as _e:
                        if getattr(conn, "_is_pg", False): c.execute("ROLLBACK TO SAVEPOINT sp_ph_del")
                        if is_retryable_transaction_error(_e):
                            raise
                        pass
        except Exception as _e:
            if is_retryable_transaction_error(_e):
                raise
            pass

        renumbered_by_vendor = {}
        for affected_vendor_id in sorted(by_vendor):
            changed = compact_vendor_display_ids(conn, affected_vendor_id)
            if changed:
                renumbered_by_vendor[int(affected_vendor_id)] = changed

        conn.commit()
        for deleted_vendor_id, deleted_person_ids in by_vendor.items():
            for deleted_person_id in deleted_person_ids:
                try:
                    remove_visualizations(deleted_vendor_id, deleted_person_id)
                except Exception:
                    logger.warning("Could not remove face visuals person_id=%s", deleted_person_id, exc_info=True)

        # Invalidate caches immediately
        for vid in by_vendor.keys():
            cache_delete_vendor_prefix(vid)
        if vendor_id:
            cache_delete_vendor_prefix(vendor_id)
        cache_delete("admin_stats")

        if deleted_faces > 0:
            # Emit real-time updates NOW before any heavy background work
            broadcast_vendor = vendor_id or (list(by_vendor.keys())[0] if by_vendor else None)
            if broadcast_vendor:
                socketio.emit(
                    'persons_updated',
                    {
                        'vendor_id': broadcast_vendor,
                        'action': 'delete',
                        'person_ids': [str(pid) for pid in by_vendor.get(int(broadcast_vendor), [])],
                        'renumbered': renumbered_by_vendor.get(int(broadcast_vendor), []),
                        'renumbered_person_ids': [
                            str(item['person_id'])
                            for item in renumbered_by_vendor.get(int(broadcast_vendor), [])
                        ],
                    },
                    room=f"vendor_{broadcast_vendor}",
                )
                socketio.emit('attendance_updated', {'vendor_id': broadcast_vendor}, room=f"vendor_{broadcast_vendor}")
            socketio.emit('vendor_updated', {'vendor_id': broadcast_vendor}, room='super_admin')
            try:
                from notifications import send_face_sync_fcm
                for vid, pids in by_vendor.items():
                    for pid in pids:
                        send_face_sync_fcm(vid, "delete", pid)
            except Exception:
                pass

            return jsonify({
                "status": "success",
                "message": f"Face for {name} deleted.",
                "renumbered": renumbered_by_vendor,
            })
        else:
            return jsonify({"error": "User not found"}), 404
    except Exception as error:
        conn.rollback()
        busy_response = _transaction_busy_response(error, operation="person deletion by name")
        if busy_response:
            return busy_response
        logger.exception("Unable to delete face(s) by name")
        return jsonify({"error": "Unable to delete employee and related records safely"}), 500
    finally:
        conn.close()


@faces_bp.route("/sync/delete/id/<int:person_id>", methods=["DELETE"])
@require_feature("mobile_app", "enable_attendance", "manage_users", "employee_management", "bulk_image_attendance")
def delete_face_by_id(person_id):
    from app import get_db_connection, socketio, is_testing
    from services.auth_service import extract_token, verify_token
    delete_started = time.perf_counter()
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if getattr(g, "user_role", None) not in {"super_admin", "vendor_admin", "admin", "owner", "branch_admin"}:
        return jsonify({"error": "Vendor administrator access is required to delete people"}), 403
    conn = get_db_connection()
    c = conn.cursor()
    try:
        if (
            getattr(g, "user_role", None) == "branch_admin"
            and not branch_admin_can_access_student(
                conn, vendor_id, g.username, person_id,
            )
        ):
            return jsonify({"error": "This student is outside your assigned branch"}), 403
        # Get name for message and scoping
        target_vendor_id = vendor_id
        phone = None
        custom_data = None
        if vendor_id:
            acquire_vendor_mutation_locks(conn, [vendor_id])
            c.execute("SELECT name, phone, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
        else:
            c.execute("SELECT name, vendor_id, phone, custom_data FROM faces WHERE id = ?", (person_id,))
        row = c.fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404
        name = row[0]
        if not target_vendor_id:
            try:
                target_vendor_id = row[1]
            except Exception:
                target_vendor_id = None
            if target_vendor_id:
                acquire_vendor_mutation_locks(conn, [target_vendor_id])
                c.execute("SELECT name, vendor_id, phone, custom_data FROM faces WHERE id = ? AND vendor_id = ?", (person_id, target_vendor_id))
                row = c.fetchone()
                if not row:
                    return jsonify({"error": "User not found"}), 404
                name = row[0]
        try:
            phone = row[2] if not vendor_id else row[1]
        except Exception:
            phone = None
        try:
            custom_data = row[3] if not vendor_id else row[2]
        except Exception:
            custom_data = None
        custom = parse_custom_data(custom_data)
        c.execute(
            "SELECT "
            "(SELECT COUNT(*) FROM student_enrollments WHERE vendor_id = ? AND person_id = ?), "
            "(SELECT COUNT(*) FROM attendance WHERE vendor_id = ? AND person_id = ?), "
            "(SELECT COUNT(*) FROM lecture_attendance WHERE vendor_id = ? AND person_id = ?)",
            (
                target_vendor_id, person_id, target_vendor_id, person_id,
                target_vendor_id, person_id,
            ),
        )
        history_row = c.fetchone() or (0, 0, 0)
        enrollment_count = int(history_row[0] or 0)
        attendance_count = int(history_row[1] or 0) + int(history_row[2] or 0)
        is_student = normalize_person_type(custom.get("person_type")) == "student" or enrollment_count > 0
        deletion_payload = request.get_json(silent=True) or {}
        permanent_requested = str(request.args.get("permanent") or "").strip().lower() in {"1", "true", "yes"}
        deletion_reason = " ".join(str(deletion_payload.get("reason") or "").strip().split())
        if is_student:
            if not permanent_requested:
                return jsonify({
                    "error": "Archive or withdraw this student to preserve enrollment and attendance history.",
                    "code": "STUDENT_ARCHIVE_REQUIRED",
                }), 409
            if getattr(g, "user_role", None) == "branch_admin":
                return jsonify({
                    "error": "Permanent student deletion requires College Admin approval.",
                    "code": "COLLEGE_ADMIN_APPROVAL_REQUIRED",
                }), 403
            if len(deletion_reason) < 10 or len(deletion_reason) > 255:
                return jsonify({
                    "error": "Enter a permanent deletion reason between 10 and 255 characters.",
                    "code": "DELETION_REASON_REQUIRED",
                }), 400
            confirmation = " ".join(str(deletion_payload.get("confirmation") or "").strip().split())
            student_reference = str(
                custom.get("student_id") or custom.get("admission_number") or custom.get("id_number") or ""
            ).strip()
            valid_confirmations = {str(name or "").strip().casefold()}
            if student_reference:
                valid_confirmations.add(student_reference.casefold())
            if not confirmation or confirmation.casefold() not in valid_confirmations:
                return jsonify({
                    "error": "Type the student's full name or admission number to confirm permanent deletion.",
                    "code": "DELETION_CONFIRMATION_REQUIRED",
                }), 400
        sn = None
        try:
            if custom_data:
                cd = json.loads(custom_data) if isinstance(custom_data, str) else custom_data
                if isinstance(cd, dict):
                    sn = str(cd.get("student_id") or cd.get("id_number") or "").strip()
        except Exception:
            sn = None
        # Get display_id and vendor_id for re-indexing
        c.execute("SELECT display_id, vendor_id FROM faces WHERE id = ? AND vendor_id = ?", (person_id, target_vendor_id))
        del_row = c.fetchone()
        if not del_row:
            return jsonify({"error": "User not found"}), 404
        deleted_display_id = del_row[0]
        target_vendor_id = del_row[1]
        lookup_finished = time.perf_counter()

        logger.info(f"Cleaning up associated records for person_id={person_id}")

        def _safe_execute(_sql, _args=()):
            is_pg = getattr(conn, "_is_pg", False)
            try:
                if is_pg:
                    c.execute("SAVEPOINT sp_safe_exec")
                c.execute(_sql, _args)
                if is_pg:
                    c.execute("RELEASE SAVEPOINT sp_safe_exec")
            except Exception as _e:
                logger.warning(f"Safe execute skipped: {_sql!r} -> {_e}")
                if is_pg:
                    c.execute("ROLLBACK TO SAVEPOINT sp_safe_exec")
                if is_retryable_transaction_error(_e):
                    raise

        def _batch_item_references_person(raw_faces):
            try:
                payload = json.loads(raw_faces) if isinstance(raw_faces, str) else raw_faces
            except (TypeError, ValueError):
                return False

            def _contains(value):
                if isinstance(value, dict):
                    referenced_ids = (value.get("person_id"), value.get("assigned_person_id"))
                    if any(
                        referenced is not None and str(referenced) == str(person_id)
                        for referenced in referenced_ids
                    ):
                        return True
                    return any(_contains(child) for child in value.values())
                if isinstance(value, list):
                    return any(_contains(child) for child in value)
                return False

            return _contains(payload)

        deleted_batch_items = 0
        for batch_table, item_table in (
            ("class_batches", "class_batch_items"),
            ("registration_batches", "registration_batch_items"),
        ):
            savepoint = f"sp_{item_table[:18]}"
            try:
                if getattr(conn, "_is_pg", False):
                    c.execute(f"SAVEPOINT {savepoint}")
                c.execute(
                    f"SELECT item.id, item.faces_json FROM {item_table} item "
                    f"JOIN {batch_table} batch ON batch.id = item.batch_id "
                    "WHERE batch.vendor_id = ? AND item.faces_json IS NOT NULL",
                    (target_vendor_id,),
                )
                affected_item_ids = [
                    row_item[0] for row_item in (c.fetchall() or [])
                    if _batch_item_references_person(row_item[1])
                ]
                for item_id in affected_item_ids:
                    c.execute(f"DELETE FROM {item_table} WHERE id = ?", (item_id,))
                    deleted_batch_items += int(c.rowcount or 0)
                if getattr(conn, "_is_pg", False):
                    c.execute(f"RELEASE SAVEPOINT {savepoint}")
            except Exception as batch_error:
                if getattr(conn, "_is_pg", False):
                    c.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                if is_retryable_transaction_error(batch_error):
                    raise
                logger.warning(
                    "Batch item cleanup skipped table=%s person_id=%s: %s",
                    item_table, person_id, batch_error,
                )

        # If this person is a faculty member, unassign them from classes before deletion
        try:
            if getattr(conn, "_is_pg", False): c.execute("SAVEPOINT sp_fac")
            c.execute("SELECT username FROM system_users WHERE person_id = ? AND role = 'faculty'", (person_id,))
            fac_rows = c.fetchall() or []
            if getattr(conn, "_is_pg", False): c.execute("RELEASE SAVEPOINT sp_fac")
            fac_usernames = [r[0] for r in fac_rows if r[0]]
            if fac_usernames and target_vendor_id:
                _unassign_faculty_from_classes(c, conn, target_vendor_id, fac_usernames)
        except Exception as _e:
            if getattr(conn, "_is_pg", False): c.execute("ROLLBACK TO SAVEPOINT sp_fac")
            if is_retryable_transaction_error(_e):
                raise
            logger.warning(f"Faculty class unassign skipped for person_id={person_id}: {_e}")

        delete_person_dependencies(_safe_execute, person_id, target_vendor_id, name=name)

        if sn:
            for _sql, _args in [
                ("DELETE FROM system_users WHERE username = ?", (sn,)),
            ]:
                _safe_execute(_sql, _args)

        # Clear embedding cache for this vendor
        try:
            for k in list(_VENDOR_EMB_CACHE.keys()):
                if isinstance(k, (int, str)) and str(k).startswith(str(target_vendor_id)):
                    del _VENDOR_EMB_CACHE[k]
                elif isinstance(k, tuple) and len(k) > 0 and k[0] == target_vendor_id:
                    del _VENDOR_EMB_CACHE[k]
        except Exception:
            pass

        # Clean up parent/token relations â€” each guarded independently
        if sn:
            for _sql, _args in [
                ("DELETE FROM parent_tokens WHERE vendor_id = ? AND student_number = ?", (target_vendor_id, sn)),
                ("DELETE FROM parent_users WHERE vendor_id = ? AND student_number = ? AND NOT EXISTS (SELECT 1 FROM student_parents WHERE parent_id = parent_users.id)",  (target_vendor_id, sn)),
            ]:
                _safe_execute(_sql, _args)

        if phone:
            try:
                if getattr(conn, "_is_pg", False): c.execute("SAVEPOINT sp_ph")
                c.execute("SELECT id, student_number FROM parent_users WHERE vendor_id = ? AND contact_phone = ?", (target_vendor_id, str(phone).strip()))
                rows_pu = c.fetchall() or []
                if getattr(conn, "_is_pg", False): c.execute("RELEASE SAVEPOINT sp_ph")
                parent_ids = [row[0] for row in rows_pu if row and row[0] is not None]
                if parent_ids:
                    ph_placeholders = ",".join(["?"] * len(parent_ids))
                    _safe_execute(f"DELETE FROM student_parents WHERE vendor_id = ? AND parent_id IN ({ph_placeholders})", [target_vendor_id, *parent_ids])
                for pu_row in rows_pu:
                    sn_val = pu_row[1]
                    if sn_val:
                        _safe_execute("DELETE FROM parent_tokens WHERE vendor_id = ? AND student_number = ?", (target_vendor_id, str(sn_val).strip()))
                _safe_execute("DELETE FROM parent_users WHERE vendor_id = ? AND contact_phone = ? AND NOT EXISTS (SELECT 1 FROM student_parents WHERE parent_id = parent_users.id)", (target_vendor_id, str(phone).strip()))
            except Exception as e:
                if getattr(conn, "_is_pg", False): c.execute("ROLLBACK TO SAVEPOINT sp_ph")
                if is_retryable_transaction_error(e):
                    raise
                logger.warning(f"Phone-based parent cleanup skipped for person_id={person_id}: {e}")

        dependencies_finished = time.perf_counter()

        # 2. Delete the face record itself
        c.execute("DELETE FROM faces WHERE id = ? AND vendor_id = ?", (person_id, target_vendor_id))
        deleted_faces = c.rowcount
        face_delete_finished = time.perf_counter()

        # Keep the vendor-visible serial numbers gapless in the same transaction
        # as deletion. The update trigger records every changed person for kiosk
        # delta sync before the socket notification is emitted.
        renumbered = []
        if deleted_faces > 0 and target_vendor_id:
            renumbered = compact_vendor_display_ids(conn, target_vendor_id)
        compaction_finished = time.perf_counter()

        # 3. Commit first, then emit and clean up in background
        conn.commit()
        commit_finished = time.perf_counter()
        try:
            remove_visualizations(target_vendor_id, person_id)
        except Exception:
            logger.warning("Could not remove face visuals person_id=%s", person_id, exc_info=True)
        import secrets
        deleted_reference = secrets.token_hex(8)
        log_audit(
            "student_permanently_deleted" if is_student else "person_deleted",
            {
                "heading": "Student permanently deleted" if is_student else "Person deleted",
                "module": "students" if is_student else "people",
                "deleted_reference": deleted_reference,
                "reason": deletion_reason or "Administrator deletion",
                "enrollment_records_removed": enrollment_count,
                "attendance_records_removed": attendance_count,
                "uploaded_image_items_removed": deleted_batch_items,
            },
            target_vendor_id=target_vendor_id,
        )

        logger.info(
            "Employee delete timing person_id=%s vendor_id=%s lookup_ms=%.1f "
            "dependencies_ms=%.1f face_delete_ms=%.1f compaction_ms=%.1f "
            "commit_ms=%.1f total_db_ms=%.1f renumbered=%s",
            person_id,
            target_vendor_id,
            (lookup_finished - delete_started) * 1000,
            (dependencies_finished - lookup_finished) * 1000,
            (face_delete_finished - dependencies_finished) * 1000,
            (compaction_finished - face_delete_finished) * 1000,
            (commit_finished - compaction_finished) * 1000,
            (commit_finished - delete_started) * 1000,
            len(renumbered),
        )

        effective_vendor_id = vendor_id or target_vendor_id
        # Invalidate vendor-specific caches and global stats immediately
        if effective_vendor_id:
            cache_delete_vendor_prefix(effective_vendor_id)
        cache_delete("admin_stats")

        if deleted_faces > 0:
            # Emit socket NOW â€” before any blocking reindex/reset
            if effective_vendor_id:
                socketio.emit(
                    'persons_updated',
                    {
                        'vendor_id': effective_vendor_id,
                        'action': 'delete',
                        'person_id': str(person_id),
                        'renumbered': renumbered,
                        'renumbered_person_ids': [str(item['person_id']) for item in renumbered],
                    },
                    room=f"vendor_{effective_vendor_id}",
                )
                socketio.emit('attendance_updated', {'vendor_id': effective_vendor_id}, room=f"vendor_{effective_vendor_id}")
            socketio.emit('vendor_updated', {'vendor_id': effective_vendor_id}, room='super_admin')
            if effective_vendor_id:
                try:
                    from notifications import send_face_sync_fcm
                    send_face_sync_fcm(effective_vendor_id, "delete", person_id)
                except Exception:
                    pass

            return jsonify({
                "status": "success",
                "message": f"Face for {name} deleted.",
                "person_id": person_id,
                "renumbered": renumbered,
            })
        else:
            return jsonify({"error": "User not found"}), 404
    except Exception as error:
        conn.rollback()
        busy_response = _transaction_busy_response(error, operation="person deletion by id")
        if busy_response:
            return busy_response
        logger.exception("Unable to delete employee person_id=%s", person_id)
        return jsonify({"error": "Unable to delete employee and related records safely"}), 500
    finally:
        conn.close()


@faces_bp.route("/sync/delete-all", methods=["DELETE"])
@vendor_required
def delete_all_faces():
    from app import get_db_connection, socketio
    vendor_id = request.vendor_id
    target = request.args.get('target', 'people')
    
    if not vendor_id:
        return jsonify({"error": "Vendor ID required"}), 400
    if target == 'faculty':
        return jsonify({
            "error": "Bulk faculty deletion is disabled. A Year Admin must review and delete faculty accounts individually."
        }), 403
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        acquire_vendor_mutation_locks(conn, [vendor_id])
        def _safe_delete_all(sql, params, label):
            sp = f"sp_delall_{label}"
            is_pg = bool(getattr(conn, "_is_pg", False))
            try:
                if is_pg:
                    c.execute(f"SAVEPOINT {sp}")
                c.execute(sql, params)
                if is_pg:
                    c.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception as del_err:
                if is_pg:
                    c.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                if is_retryable_transaction_error(del_err):
                    raise
                logger.warning("delete_all_faces cleanup skipped step=%s vendor_id=%s: %s", label, vendor_id, del_err)

        # 1. Cleanup all related records for this vendor (Students)
        # Remove ledger rows referencing attendance(id) / faces(id) before deleting attendance.
        _safe_delete_all("DELETE FROM attendance_events WHERE vendor_id = ?", (vendor_id,), "attendance_events")
        c.execute("DELETE FROM attendance WHERE vendor_id = ?", (vendor_id,))
        _safe_delete_all("DELETE FROM academic_promotion_items WHERE vendor_id = ?", (vendor_id,), "academic_promo_items")
        _safe_delete_all("DELETE FROM tuition_promotion_items WHERE vendor_id = ?", (vendor_id,), "tuition_promo_items")
        _safe_delete_all("DELETE FROM hostel_promotion_items WHERE vendor_id = ?", (vendor_id,), "hostel_promo_items")
        _safe_delete_all(
            "DELETE FROM hostel_evening_verifications WHERE vendor_id = ? AND person_id NOT IN (SELECT person_id FROM system_users WHERE vendor_id = ? AND role = 'faculty' AND person_id IS NOT NULL)",
            (vendor_id, vendor_id),
            "hostel_evening_verifications",
        )
        _safe_delete_all(
            "DELETE FROM hostel_allocations WHERE vendor_id = ? AND person_id NOT IN (SELECT person_id FROM system_users WHERE vendor_id = ? AND role = 'faculty' AND person_id IS NOT NULL)",
            (vendor_id, vendor_id),
            "hostel_allocations",
        )
        _safe_delete_all(
            "UPDATE hostel_beds SET reserved_for_person_id = NULL, reservation_expires_at = NULL WHERE vendor_id = ? AND reserved_for_person_id NOT IN (SELECT person_id FROM system_users WHERE vendor_id = ? AND role = 'faculty' AND person_id IS NOT NULL)",
            (vendor_id, vendor_id),
            "hostel_bed_res",
        )
        c.execute("DELETE FROM student_parents WHERE vendor_id = ?", (vendor_id,))
        c.execute("DELETE FROM leave_requests WHERE vendor_id = ?", (vendor_id,))
        c.execute("DELETE FROM lecture_attendance WHERE vendor_id = ?", (vendor_id,))
        c.execute("DELETE FROM parent_tokens WHERE vendor_id = ?", (vendor_id,))
        c.execute("DELETE FROM parent_users WHERE vendor_id = ? AND NOT EXISTS (SELECT 1 FROM student_parents WHERE parent_id = parent_users.id)", (vendor_id,))
        c.execute("DELETE FROM system_users WHERE vendor_id = ? AND role = 'student'", (vendor_id,))

        # 2. Delete student faces only — preserve faces linked to faculty accounts
        c.execute("""
            DELETE FROM faces WHERE vendor_id = ?
            AND id NOT IN (
                SELECT person_id FROM system_users
                WHERE vendor_id = ? AND role = 'faculty' AND person_id IS NOT NULL
            )
        """, (vendor_id, vendor_id))
        # Also scope embeddings to student-only faces
        c.execute("""
            DELETE FROM person_embeddings WHERE vendor_id = ?
            AND person_id NOT IN (
                SELECT person_id FROM system_users
                WHERE vendor_id = ? AND role = 'faculty' AND person_id IS NOT NULL
            )
        """, (vendor_id, vendor_id))

        message = "All student data cleared. Registration configuration preserved."
        
        try:
            compact_vendor_display_ids(conn, vendor_id)
        except Exception as error:
            if is_retryable_transaction_error(error):
                raise
            pass
        conn.commit()
        
        cache_delete_vendor_prefix(vendor_id)
        cache_delete("admin_stats")
        
        socketio.emit('persons_updated', {'vendor_id': vendor_id, 'target': target}, room=f"vendor_{vendor_id}")
        socketio.emit('attendance_updated', {'vendor_id': vendor_id}, room=f"vendor_{vendor_id}")
        socketio.emit('vendor_updated', {'vendor_id': vendor_id}, room='super_admin')
        
        return jsonify({"status": "success", "message": message})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        busy_response = _transaction_busy_response(e, operation="delete-all")
        if busy_response:
            return busy_response
        logger.exception("Unable to delete all people for vendor_id=%s target=%s", vendor_id, target)
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

@faces_bp.route("/regenerate", methods=["POST"])
@vendor_required
def regenerate_face():
    """
    Identity-Based Restoration API:
    Input: person_id, image (base64 of the blurry crop)
    Output: restored_image (base64)
    """
    data = request.get_json()
    person_id = data.get('person_id')
    target_b64 = data.get('image') # Base64 data URI or raw base64
    fidelity = float(data.get('fidelity', 1.0))
    
    if not person_id or not target_b64:
        return jsonify({"error": "person_id and image are required"}), 400
        
    conn = get_db_connection()
    c = conn.cursor()
    if request.vendor_id is not None:
        c.execute("SELECT face_image FROM faces WHERE id = ? AND vendor_id = ?", (person_id, request.vendor_id))
    else:
        c.execute("SELECT face_image FROM faces WHERE id = ?", (person_id,))
    row = c.fetchone()
    conn.close()

    if not row or not row[0]:
        return jsonify({"error": "HQ reference image not found for this person"}), 404

    ref_b64 = row[0]

    try:
        import numpy as np
        import cv2
        from services.face_service import _decode_data_uri_to_rgb

        t_b64 = str(target_b64)
        if ',' in t_b64: t_b64 = t_b64.split(',')[1]
        target_bytes = base64.b64decode(t_b64)
        target_arr = np.frombuffer(target_bytes, dtype=np.uint8)
        target_bgr = cv2.imdecode(target_arr, cv2.IMREAD_COLOR)
        if target_bgr is None:
            return jsonify({"error": "Failed to decode target image"}), 400
        target_rgb = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2RGB)

        # Skip enhancement for already-sharp faces — warping a reference onto a clear
        # face usually makes it look worse, not better.
        _REGEN_BLUR_THRESHOLD = 150.0
        gray_t = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2GRAY)
        sharpness = float(cv2.Laplacian(gray_t, cv2.CV_64F).var())
        if sharpness >= _REGEN_BLUR_THRESHOLD:
            return jsonify({
                "success": True,
                "image": target_b64,
                "skipped": True,
                "sharpness": round(sharpness, 1),
                "reason": "Face is already sharp — enhancement skipped"
            })

        # Decode reference image (supports data URI, raw base64, and s3:// URLs)
        ref_rgb = _decode_data_uri_to_rgb(ref_b64)
        if ref_rgb is None:
            return jsonify({"error": "Failed to decode reference image"}), 400
        
        # Call restoration logic from app.py
        from multiple_face_detection.app import restore_from_reference
        restored_rgb = restore_from_reference(target_rgb, ref_rgb, fidelity=fidelity)
        
        # Encode back to base64
        _, buffer = cv2.imencode('.jpg', cv2.cvtColor(restored_rgb, cv2.COLOR_RGB2BGR), [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        restored_result_b64 = base64.b64encode(buffer).decode('utf-8')
        
        return jsonify({
            "success": True,
            "image": f"data:image/jpeg;base64,{restored_result_b64}"
        })
        
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Restoration failed: {str(e)}"}), 500


@faces_bp.route("/persons/wages", methods=["PUT"])
@require_feature("payroll")
def update_wages():
    from app import get_db_connection, socketio
    from services.salary_version_service import (
        MANAGER_ROLES,
        ReauthenticationError,
        SalaryConflictError,
        SalaryValidationError,
        apply_salary_updates,
    )
    vendor_id, error = authenticate_vendor_access()
    if error: return error
    if g.user_role not in MANAGER_ROLES:
        return jsonify({"error": "Payroll changes require manager access"}), 403

    data = request.get_json(silent=True) or {}

    conn = get_db_connection()
    c = conn.cursor()
    try:
        changed = apply_salary_updates(
            conn,
            c,
            vendor_id=vendor_id,
            username=g.username,
            updates=data.get("updates"),
            effective_from=data.get("effective_from"),
            reason=data.get("change_reason"),
            reauth_token=data.get("reauth_token"),
        )
        conn.commit()
        if changed:
            cache_delete_vendor_prefix(vendor_id)
            socketio.emit("persons_updated", {
                "vendor_id": vendor_id,
                "reason": "salary_versions_updated",
                "person_ids": [item["person_id"] for item in changed],
            })
        return jsonify({"success": True, "changed": changed})
    except SalaryValidationError as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "INVALID_SALARY_CHANGE"}), 400
    except ReauthenticationError as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "REAUTHENTICATION_FAILED"}), 403
    except SalaryConflictError as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "SALARY_VERSION_CONFLICT"}), 409
    except Exception:
        conn.rollback()
        logger.exception("Could not save salary versions for vendor %s", vendor_id)
        return jsonify({"error": "Could not save salary changes"}), 500
    finally:
        conn.close()


@faces_bp.route("/persons/advances", methods=["POST"])
@require_feature("payroll")
def record_advance():
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    data = request.get_json(silent=True) or {}
    person_id = data.get("person_id")
    try:
        amount_cash = float(data.get("amount_cash", 0) or 0)
        amount_online = float(data.get("amount_online", 0) or 0)
        amount = float(data.get("amount") or (amount_cash + amount_online))
    except (TypeError, ValueError):
        return jsonify({"error": "Advance amounts must be numeric"}), 400
    date_str = data.get("date") or datetime.now().strftime('%Y-%m-%d')
    deduction_month = data.get("deduction_month") # e.g. "2023-10"

    if not person_id or amount <= 0 or amount_cash < 0 or amount_online < 0:
        return jsonify({"error": "person_id and a positive advance amount are required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT id FROM faces WHERE id = ? AND vendor_id = ?", (person_id, vendor_id))
        if not c.fetchone():
            return jsonify({"error": "Employee not found"}), 404
        c.execute("INSERT INTO advances (vendor_id, person_id, amount, amount_cash, amount_online, date, status, deduction_month) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                  (vendor_id, person_id, amount, amount_cash, amount_online, date_str, deduction_month))
        advance_id = c.lastrowid
        conn.commit()
        from services.employee_email_reports_service import queue_advance_notification
        email_queued = queue_advance_notification(advance_id, "requested")
        return jsonify({"success": True, "id": advance_id, "status": "pending", "email_queued": email_queued})
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/persons/advances/<int:person_id>", methods=["GET"])
@require_feature("payroll")
def get_person_advances(person_id):
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT id, amount, amount_cash, amount_online, date, deduction_month, status, created_at FROM advances WHERE person_id = ? AND vendor_id = ? ORDER BY date DESC", (person_id, vendor_id))
        advances = [dict(row) for row in c.fetchall()]
        revisions_by_advance = {}
        if advances:
            advance_ids = [advance["id"] for advance in advances]
            placeholders = ",".join("?" for _ in advance_ids)
            c.execute(f"""
                SELECT id, advance_id, old_amount, new_amount, old_amount_cash, new_amount_cash,
                       old_amount_online, new_amount_online, old_date, new_date,
                       old_deduction_month, new_deduction_month, edited_by, edited_at
                FROM advance_revisions
                WHERE vendor_id = ? AND person_id = ? AND advance_id IN ({placeholders})
                ORDER BY edited_at DESC, id DESC
            """, [vendor_id, person_id, *advance_ids])
            for row in c.fetchall() or []:
                revision = dict(row)
                revisions_by_advance.setdefault(revision["advance_id"], []).append(revision)
        for advance in advances:
            advance["edit_history"] = revisions_by_advance.get(advance["id"], [])
        return jsonify({"success": True, "advances": advances})
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/persons/advances/record/<int:record_id>", methods=["PUT"])
@require_feature("payroll")
def update_advance_record(record_id):
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    data = request.json
    amount_cash = data.get("amount_cash")
    amount_online = data.get("amount_online")
    amount = data.get("amount")
    date_str = data.get("date")
    deduction_month = data.get("deduction_month")

    if amount is None and amount_cash is None and amount_online is None:
        return jsonify({"error": "amount, amount_cash or amount_online is required"}), 400

    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("""
            SELECT id, person_id, amount, amount_cash, amount_online, date, deduction_month
            FROM advances WHERE id = ? AND vendor_id = ?
        """, (record_id, vendor_id))
        current_row = c.fetchone()
        if not current_row:
            return jsonify({"error": "Advance record not found"}), 404
        current = dict(current_row)

        query_parts = []
        params = []
        
        if amount is not None:
            query_parts.append("amount = ?")
            params.append(amount)
        if amount_cash is not None:
            query_parts.append("amount_cash = ?")
            params.append(amount_cash)
        if amount_online is not None:
            query_parts.append("amount_online = ?")
            params.append(amount_online)
        if date_str:
            query_parts.append("date = ?")
            params.append(date_str)
        if deduction_month:
            query_parts.append("deduction_month = ?")
            params.append(deduction_month)
            
        params.append(record_id)
        params.append(vendor_id)

        updated = {
            "amount": amount if amount is not None else current.get("amount"),
            "amount_cash": amount_cash if amount_cash is not None else current.get("amount_cash"),
            "amount_online": amount_online if amount_online is not None else current.get("amount_online"),
            "date": date_str if date_str else current.get("date"),
            "deduction_month": deduction_month if deduction_month else current.get("deduction_month"),
        }
        numeric_fields = ("amount", "amount_cash", "amount_online")
        changed = any(float(current.get(field) or 0) != float(updated.get(field) or 0) for field in numeric_fields)
        changed = changed or any(
            str(current.get(field) or "") != str(updated.get(field) or "")
            for field in ("date", "deduction_month")
        )
        if not changed:
            return jsonify({"success": True, "changed": False})

        c.execute("""
            INSERT INTO advance_revisions (
                advance_id, vendor_id, person_id,
                old_amount, new_amount, old_amount_cash, new_amount_cash,
                old_amount_online, new_amount_online, old_date, new_date,
                old_deduction_month, new_deduction_month, edited_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            record_id, vendor_id, current["person_id"],
            current.get("amount"), updated["amount"], current.get("amount_cash"), updated["amount_cash"],
            current.get("amount_online"), updated["amount_online"], current.get("date"), updated["date"],
            current.get("deduction_month"), updated["deduction_month"], g.username,
        ))
        c.execute(f"UPDATE advances SET {', '.join(query_parts)} WHERE id = ? AND vendor_id = ?", params)
        conn.commit()
        return jsonify({"success": True, "changed": True})
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/persons/advances/record/<int:record_id>", methods=["DELETE"])
@require_feature("payroll")
def delete_advance_record(record_id):
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error: return error

    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("DELETE FROM advances WHERE id = ? AND vendor_id = ?", (record_id, vendor_id))
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        if getattr(conn, "_is_pg", False):
            try: conn.rollback()
            except Exception: pass
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

VALID_STUDENT_STATUSES = {"active", "graduated", "left_college", "left_hostel", "suspended"}


@faces_bp.route("/persons/<int:person_id>/status", methods=["PUT"])
def update_person_status(person_id):
    from app import get_db_connection, socketio
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error

    if getattr(g, "user_role", None) not in {"admin", "vendor_admin", "owner", "super_admin", "year_admin"}:
        return jsonify({"error": "Admin privileges required to update student lifecycle status"}), 403

    data = request.get_json(silent=True) or {}
    new_status = str(data.get("status") or "").strip().lower()
    if new_status not in VALID_STUDENT_STATUSES:
        return jsonify({
            "error": f"Invalid status '{new_status}'. Allowed statuses: {', '.join(sorted(VALID_STUDENT_STATUSES))}"
        }), 400

    effective_date = data.get("effective_date")
    reason = str(data.get("reason") or "").strip()

    if new_status != "active":
        if not effective_date:
            effective_date = date.today().isoformat()
        if len(reason) < 5:
            return jsonify({"error": "A reason is required when deactivating or changing student status"}), 400
        try:
            effective_date = date.fromisoformat(str(effective_date)[:10]).isoformat()
        except ValueError:
            return jsonify({"error": "effective_date must use YYYY-MM-DD"}), 400
    else:
        effective_date = None
        reason = None

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    try:
        if getattr(g, "user_role", None) == "year_admin" and not branch_admin_can_access_student(
            conn, vendor_id, g.username, person_id, g.user_role,
        ):
            return jsonify({"error": "This student is outside your assigned academic year"}), 403
        acquire_vendor_mutation_locks(conn, [vendor_id])
        vertical = vendor_vertical(c, vendor_id) if vendor_id else ""
        c.execute(
            """SELECT id, name, vendor_id, student_status, hostel_status, login_enabled
               FROM faces WHERE id = ? AND vendor_id = ?""",
            (person_id, vendor_id),
        )
        person = c.fetchone()
        if not person:
            conn.close()
            return jsonify({"error": "Person not found"}), 404

        person_dict = dict(person) if not isinstance(person, dict) else person
        old_status = (person_dict.get("student_status") or "active").lower()
        old_hostel = (person_dict.get("hostel_status") or "not_applicable").lower()
        old_login_enabled = int(person_dict.get("login_enabled") if person_dict.get("login_enabled") is not None else 1)

        if new_status == "active":
            target_student_status = "active"
            target_login_enabled = 1
            target_hostel_status = "resident" if vertical == "hostel" else (old_hostel if old_hostel != "left_hostel" else "resident")
        elif new_status == "graduated":
            target_student_status = "graduated"
            target_login_enabled = 0
            target_hostel_status = "left_hostel"
        elif new_status == "left_college":
            target_student_status = "left_college"
            target_login_enabled = 0
            target_hostel_status = "left_hostel"
        elif new_status == "left_hostel":
            target_hostel_status = "left_hostel"
            if vertical == "hostel":
                target_student_status = "left_hostel"
                target_login_enabled = 0
            else:
                target_student_status = old_status if old_status != "left_hostel" else "active"
                target_login_enabled = 1
        elif new_status == "suspended":
            target_student_status = "suspended"
            target_login_enabled = 0
            target_hostel_status = old_hostel

        actor_username = getattr(g, "username", "admin")
        closed_enrollments = []
        if target_student_status in {"graduated", "left_college"}:
            from services.academic_lifecycle_service import close_active_student_enrollments
            closed_enrollments = close_active_student_enrollments(
                conn,
                vendor_id,
                person_id,
                effective_date,
                "GRADUATED" if target_student_status == "graduated" else "LEFT",
                reason,
                actor_username,
                ensure_schema=False,
            )

        c.execute(
            """UPDATE faces
               SET student_status = ?,
                   hostel_status = ?,
                   login_enabled = ?,
                   exit_date = ?,
                   exit_reason = ?,
                   status_updated_at = CURRENT_TIMESTAMP,
                   status_updated_by = ?
               WHERE id = ? AND vendor_id = ?""",
            (
                target_student_status,
                target_hostel_status,
                target_login_enabled,
                effective_date,
                reason,
                actor_username,
                person_id,
                vendor_id,
            ),
        )

        if target_login_enabled == 0 or target_student_status != "active":
            try:
                c.execute(
                    "SELECT username FROM system_users WHERE person_id = ? AND vendor_id = ?",
                    (person_id, vendor_id),
                )
                user_rows = c.fetchall() or []
                for u in user_rows:
                    uname = u[0] if not hasattr(u, "keys") else u["username"]
                    if uname:
                        c.execute("DELETE FROM active_sessions WHERE username = ?", (uname,))
            except Exception as session_err:
                if is_retryable_transaction_error(session_err):
                    raise
                logger.warning(f"Failed to clear active sessions for person {person_id}: {session_err}")

        if target_hostel_status == "left_hostel":
            try:
                c.execute(
                    "DELETE FROM hostel_allocations WHERE person_id = ? AND vendor_id = ?",
                    (person_id, vendor_id),
                )
            except Exception as allocation_error:
                if is_retryable_transaction_error(allocation_error):
                    raise
                pass

        conn.commit()
        cache_delete_vendor_prefix(vendor_id)
        c.execute(
            "SELECT COUNT(*) FROM student_enrollments WHERE vendor_id = ? AND person_id = ? AND status = 'ACTIVE'",
            (vendor_id, person_id),
        )
        requires_enrollment = target_student_status == "active" and int(c.fetchone()[0] or 0) == 0
        log_audit(
            "student_lifecycle_update",
            {
                "heading": "Student lifecycle updated",
                "module": "students",
                "person_id": person_id,
                "person_name": person_dict.get("name"),
                "reason": reason,
                "effective_date": effective_date,
                "before": {
                    "student_status": old_status,
                    "hostel_status": old_hostel,
                    "login_enabled": bool(old_login_enabled),
                },
                "after": {
                    "student_status": target_student_status,
                    "hostel_status": target_hostel_status,
                    "login_enabled": bool(target_login_enabled),
                },
                "closed_enrollment_ids": [item["id"] for item in closed_enrollments],
            },
            target_vendor_id=vendor_id,
        )

        try:
            socketio.emit("student_status_updated", {
                "vendor_id": vendor_id,
                "person_id": person_id,
                "student_status": target_student_status,
                "hostel_status": target_hostel_status,
                "login_enabled": bool(target_login_enabled),
            })
        except Exception:
            pass

        return jsonify({
            "success": True,
            "person_id": person_id,
            "student_status": target_student_status,
            "hostel_status": target_hostel_status,
            "login_enabled": bool(target_login_enabled),
            "exit_date": effective_date,
            "exit_reason": reason,
            "status_updated_at": datetime.now(timezone.utc).isoformat(),
            "status_updated_by": actor_username,
            "closed_enrollments": len(closed_enrollments),
            "requires_enrollment": requires_enrollment,
        })
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        busy_response = _transaction_busy_response(e, operation="person lifecycle update")
        if busy_response:
            return busy_response
        logger.error(f"Error updating person status {person_id}: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/persons/bulk-status", methods=["PUT", "POST"])
def update_persons_bulk_status():
    from app import get_db_connection, socketio
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error

    if getattr(g, "user_role", None) not in {"admin", "vendor_admin", "owner", "super_admin"}:
        return jsonify({"error": "Admin privileges required to update student lifecycle status"}), 403

    data = request.get_json(silent=True) or {}
    person_ids = data.get("person_ids")
    if not isinstance(person_ids, list) or len(person_ids) == 0:
        return jsonify({"error": "person_ids must be a non-empty list of student IDs"}), 400

    try:
        clean_ids = [int(pid) for pid in person_ids]
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid person IDs provided"}), 400

    new_status = str(data.get("status") or "").strip().lower()
    if new_status not in VALID_STUDENT_STATUSES:
        return jsonify({
            "error": f"Invalid status '{new_status}'. Allowed statuses: {', '.join(sorted(VALID_STUDENT_STATUSES))}"
        }), 400

    effective_date = data.get("effective_date")
    reason = str(data.get("reason") or "").strip()

    if new_status != "active":
        if not effective_date:
            effective_date = date.today().isoformat()
        if not reason:
            return jsonify({"error": "A reason is required when deactivating or changing student status"}), 400
    else:
        effective_date = None
        reason = None

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    try:
        acquire_vendor_mutation_locks(conn, [vendor_id])
        vertical = vendor_vertical(c, vendor_id) if vendor_id else ""
        actor_username = getattr(g, "username", "admin")

        if new_status == "active":
            target_student_status = "active"
            target_login_enabled = 1
            target_hostel_status = "resident" if vertical == "hostel" else "resident"
        elif new_status == "graduated":
            target_student_status = "graduated"
            target_login_enabled = 0
            target_hostel_status = "left_hostel"
        elif new_status == "left_college":
            target_student_status = "left_college"
            target_login_enabled = 0
            target_hostel_status = "left_hostel"
        elif new_status == "left_hostel":
            target_hostel_status = "left_hostel"
            if vertical == "hostel":
                target_student_status = "left_hostel"
                target_login_enabled = 0
            else:
                target_student_status = "active"
                target_login_enabled = 1
        elif new_status == "suspended":
            target_student_status = "suspended"
            target_login_enabled = 0
            target_hostel_status = "not_applicable"

        placeholders = ",".join("?" for _ in clean_ids)
        c.execute(
            f"""UPDATE faces
                SET student_status = ?,
                    hostel_status = ?,
                    login_enabled = ?,
                    exit_date = ?,
                    exit_reason = ?,
                    status_updated_at = CURRENT_TIMESTAMP,
                    status_updated_by = ?
                WHERE vendor_id = ? AND id IN ({placeholders})""",
            [
                target_student_status,
                target_hostel_status,
                target_login_enabled,
                effective_date,
                reason,
                actor_username,
                vendor_id,
                *clean_ids,
            ],
        )

        if target_login_enabled == 0 or target_student_status != "active":
            try:
                c.execute(
                    f"SELECT username FROM system_users WHERE vendor_id = ? AND person_id IN ({placeholders})",
                    [vendor_id, *clean_ids],
                )
                user_rows = c.fetchall() or []
                unames = [u[0] if not hasattr(u, "keys") else u["username"] for u in user_rows if u]
                if unames:
                    session_placeholders = ",".join("?" for _ in unames)
                    c.execute(f"DELETE FROM active_sessions WHERE username IN ({session_placeholders})", unames)
            except Exception as session_err:
                if is_retryable_transaction_error(session_err):
                    raise
                logger.warning(f"Failed to clear active sessions for bulk persons: {session_err}")

        if target_hostel_status == "left_hostel":
            try:
                c.execute(
                    f"DELETE FROM hostel_allocations WHERE vendor_id = ? AND person_id IN ({placeholders})",
                    [vendor_id, *clean_ids],
                )
            except Exception as allocation_error:
                if is_retryable_transaction_error(allocation_error):
                    raise
                pass

        audit_details = json.dumps({
            "count": len(clean_ids),
            "person_ids": clean_ids,
            "new_status": target_student_status,
            "hostel_status": target_hostel_status,
            "login_enabled": target_login_enabled,
            "effective_date": effective_date,
            "reason": reason,
        })
        try:
            c.execute(
                """INSERT INTO audit_logs (actor_username, actor_role, target_vendor_id, action, details)
                   VALUES (?, ?, ?, 'student_lifecycle_bulk_update', ?)""",
                (actor_username, getattr(g, "user_role", "admin"), vendor_id, audit_details),
            )
        except Exception as audit_err:
            if is_retryable_transaction_error(audit_err):
                raise
            logger.warning(f"Failed to write audit log: {audit_err}")

        conn.commit()
        cache_delete_vendor_prefix(vendor_id)

        try:
            socketio.emit("student_bulk_status_updated", {
                "vendor_id": vendor_id,
                "person_ids": clean_ids,
                "student_status": target_student_status,
                "hostel_status": target_hostel_status,
                "login_enabled": bool(target_login_enabled),
            })
        except Exception:
            pass

        return jsonify({
            "success": True,
            "updated_count": len(clean_ids),
            "person_ids": clean_ids,
            "student_status": target_student_status,
            "hostel_status": target_hostel_status,
            "login_enabled": bool(target_login_enabled),
            "exit_date": effective_date,
            "exit_reason": reason,
            "status_updated_at": datetime.now(timezone.utc).isoformat(),
            "status_updated_by": actor_username,
        })
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        busy_response = _transaction_busy_response(e, operation="bulk lifecycle update")
        if busy_response:
            return busy_response
        logger.error(f"Error in bulk updating person status: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@faces_bp.route("/persons/<int:person_id>/profile", methods=["GET"])
def get_person_profile(person_id):
    from app import get_db_connection
    vendor_id, error = authenticate_vendor_access()
    if error:
        return error

    conn = get_db_connection()
    set_row_factory(conn)
    c = conn.cursor()
    try:
        vertical = vendor_vertical(c, vendor_id) if vendor_id else ""
        c.execute(
            """SELECT f.id, f.display_id, f.name, f.department, f.designation,
                      f.shift, f.phone, f.custom_data, f.joining_date, f.registered_at,
                      f.student_status, f.hostel_status, f.login_enabled,
                      f.exit_date, f.exit_reason, f.status_updated_at, f.status_updated_by,
                      CASE WHEN f.face_image IS NOT NULL AND f.face_image <> '' THEN 1 ELSE 0 END AS has_face_image
               FROM faces f
               WHERE f.id = ? AND f.vendor_id = ?""",
            (person_id, vendor_id),
        )
        row = c.fetchone()
        if not row:
            conn.close()
            return jsonify({"error": "Person not found"}), 404

        person = dict(row) if not isinstance(row, dict) else row.copy()
        custom = parse_custom_data(person.get("custom_data"))
        person["custom_data"] = custom
        person["student_status"] = (person.get("student_status") or "active").lower()
        person["hostel_status"] = (person.get("hostel_status") or ("resident" if vertical == "hostel" else "not_applicable")).lower()
        person["login_enabled"] = bool(person.get("login_enabled", 1) if person.get("login_enabled") is not None else 1)
        person["exit_date"] = str(person["exit_date"]) if person.get("exit_date") else None
        person["exit_reason"] = person.get("exit_reason") or ""
        person["status_updated_at"] = str(person["status_updated_at"]) if person.get("status_updated_at") else None
        person["status_updated_by"] = person.get("status_updated_by") or ""
        if bool(person.get("has_face_image")):
            image_versions = load_person_image_versions(conn, c, vendor_id, [person_id])
            person["image_url"] = _person_image_url(person_id, image_versions.get(person_id))

        # Linked parents
        parents = []
        effective_vid = vendor_id or person.get("vendor_id")
        parent_info = extract_parent_info_from_custom_data(custom)

        # 1. Query student_parents join parent_users
        try:
            sp_where = "sp.person_id = ? AND sp.vendor_id = ?" if effective_vid else "sp.person_id = ?"
            sp_params = (person_id, effective_vid) if effective_vid else (person_id,)
            c.execute(
                f"""SELECT p.id, p.username, p.contact_phone, p.contact_email,
                           COALESCE(p.preferred_language, 'en') AS preferred_language
                   FROM student_parents sp
                   JOIN parent_users p ON p.id = sp.parent_id
                   WHERE {sp_where}""",
                sp_params,
            )
            for prow in c.fetchall() or []:
                pd = dict(prow) if not isinstance(prow, dict) else prow
                pd["status"] = "linked"
                parents.append(pd)
        except Exception as _sp_err:
            if getattr(conn, "_is_pg", False):
                try: conn.rollback()
                except Exception: pass
            logger.warning("Error fetching student_parents for person %s: %s", person_id, _sp_err)

        # 2. Check parent_users directly
        if not parents:
            try:
                student_num = str(
                    custom.get("student_id") or custom.get("STUDENT_ID") or
                    custom.get("id_number") or custom.get("ID_NUMBER") or
                    custom.get("admission_number") or custom.get("ADMISSION_NUMBER") or ""
                ).strip()
                parent_phone = parent_info.get("phone") or ""
                if student_num or parent_phone:
                    pu_where = "p.vendor_id = ? AND " if effective_vid else ""
                    pu_params = [effective_vid] if effective_vid else []
                    pu_sql = f"""SELECT p.id, p.username, p.contact_phone, p.contact_email,
                                         COALESCE(p.preferred_language, 'en') AS preferred_language
                               FROM parent_users p
                               WHERE {pu_where} (
                                   (p.student_number IS NOT NULL AND LOWER(p.student_number) = LOWER(?))
                                   OR (p.contact_phone IS NOT NULL AND p.contact_phone = ?)
                               ) LIMIT 1"""
                    pu_params.extend([student_num or "___none___", parent_phone or "___none___"])
                    c.execute(pu_sql, pu_params)
                    p_match = c.fetchone()
                    if p_match:
                        pd = dict(p_match) if not isinstance(p_match, dict) else p_match
                        pd["status"] = "linked"
                        parents.append(pd)
            except Exception as _pu_err:
                if getattr(conn, "_is_pg", False):
                    try: conn.rollback()
                    except Exception: pass
                logger.warning("Error checking parent_users for person %s: %s", person_id, _pu_err)

        # 3. Always fallback to custom_data registration info if no mobile portal login exists yet
        if not parents:
            reg_name = parent_info.get("name")
            reg_phone = parent_info.get("phone")
            reg_email = parent_info.get("email")
            if reg_name or reg_phone or reg_email:
                parents.append({
                    "id": None,
                    "username": reg_name or "Parent / Guardian",
                    "contact_phone": reg_phone or "",
                    "contact_email": reg_email or "",
                    "preferred_language": "en",
                    "status": "pending_login",
                })

        person["parents"] = parents

        # Hostel bed allocation (if applicable)
        hostel_bed = None
        try:
            c.execute(
                """SELECT b.bed_label, r.room_number, fl.name AS floor_name, bld.name AS building_name
                   FROM hostel_allocations a
                   JOIN hostel_beds b ON b.id = a.bed_id
                   JOIN hostel_rooms r ON r.id = b.room_id
                   JOIN hostel_floors fl ON fl.id = r.floor_id
                   JOIN hostel_buildings bld ON bld.id = fl.building_id
                   WHERE a.person_id = ? AND a.vendor_id = ?""",
                (person_id, vendor_id),
            )
            h_row = c.fetchone()
            if h_row:
                hostel_bed = dict(h_row) if not isinstance(h_row, dict) else h_row
        except Exception:
            pass
        person["hostel_allocation"] = hostel_bed

        # Recent attendance stats
        attendance_stats = {"total_punches": 0, "last_punch": None}
        try:
            c.execute(
                "SELECT COUNT(*), MAX(timestamp) FROM attendance WHERE person_id = ? AND vendor_id = ?",
                (person_id, vendor_id),
            )
            att_row = c.fetchone()
            if att_row:
                attendance_stats["total_punches"] = att_row[0] or 0
                attendance_stats["last_punch"] = str(att_row[1]) if att_row[1] else None
        except Exception:
            pass
        person["attendance_stats"] = attendance_stats

        # Leave summary
        leave_stats = {"total": 0, "approved": 0, "pending": 0, "rejected": 0}
        try:
            c.execute(
                """SELECT final_status, COUNT(*) FROM leave_requests
                   WHERE student_id = ? AND vendor_id = ?
                   GROUP BY final_status""",
                (person_id, vendor_id),
            )
            for l_row in c.fetchall() or []:
                st = (l_row[0] or "").lower()
                cnt = l_row[1] or 0
                leave_stats["total"] += cnt
                if st in leave_stats:
                    leave_stats[st] = cnt
        except Exception:
            pass
        person["leave_stats"] = leave_stats

        # Audit logs for status changes
        lifecycle_history = []
        try:
            c.execute(
                """SELECT actor_username, action, details, timestamp
                   FROM audit_logs
                   WHERE target_vendor_id = ? AND action = 'student_lifecycle_update'
                     AND details LIKE ?
                   ORDER BY id DESC LIMIT 10""",
                (vendor_id, f'%"person_id": {person_id}%'),
            )
            for a_row in c.fetchall() or []:
                ad = dict(a_row) if not isinstance(a_row, dict) else a_row
                try:
                    ad["parsed_details"] = json.loads(ad.get("details") or "{}")
                except Exception:
                    ad["parsed_details"] = {}
                ad["timestamp"] = str(ad.get("timestamp") or "")
                lifecycle_history.append(ad)
        except Exception:
            pass
        person["lifecycle_history"] = lifecycle_history

        conn.close()
        return jsonify({"person": person})
    except Exception as e:
        conn.close()
        logger.error(f"Error fetching person profile {person_id}: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@faces_bp.route("/persons/<int:person_id>/parents/<int:parent_id>/language", methods=["PUT"])
def update_parent_preferred_language(person_id, parent_id):
    """Update one linked parent's WhatsApp language within the active tenant."""
    from app import get_db_connection

    vendor_id, error = authenticate_vendor_access()
    if error:
        return error
    payload = request.get_json(silent=True) or {}
    language = str(payload.get("preferred_language") or "").strip().lower()
    if language not in {"en", "hi", "mr"}:
        return jsonify({"error": "Select English, Hindi, or Marathi."}), 400

    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute(
            """SELECT 1
                 FROM parent_users pu
                WHERE pu.vendor_id = ? AND pu.id = ?
                  AND (
                      pu.selected_person_id = ?
                      OR EXISTS (
                          SELECT 1 FROM student_parents sp
                           WHERE sp.vendor_id = pu.vendor_id
                             AND sp.parent_id = pu.id
                             AND sp.person_id = ?
                      )
                  )
                LIMIT 1""",
            (vendor_id, parent_id, person_id, person_id),
        )
        if not c.fetchone():
            return jsonify({"error": "This parent account is not linked to the selected resident."}), 404
        c.execute(
            "UPDATE parent_users SET preferred_language = ? WHERE id = ? AND vendor_id = ?",
            (language, parent_id, vendor_id),
        )
        conn.commit()
        return jsonify({"preferred_language": language})
    except Exception:
        conn.rollback()
        logger.error("Unable to update parent preferred language", exc_info=True)
        return jsonify({"error": "The parent language could not be saved. Please try again."}), 500
    finally:
        conn.close()

