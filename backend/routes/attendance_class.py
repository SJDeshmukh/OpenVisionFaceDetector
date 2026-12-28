import uuid
import time
import json
import base64
import hashlib
import numpy as np
import threading
import logging
from flask import Blueprint, request, jsonify
from utils import (
    get_db_connection, _ensure_class_batch_tables,
    _VENDOR_EMB_CACHE, invalidate_vendor_emb_cache, decode_image_to_bgr, log_audit
)
import cv2
from services.face_service import (
    EMBEDDING_MODEL_VERSION, _normalize_vec, _decode_data_uri_to_rgb,
    _ensure_vendor_emb_cache, _suggest_from_cache
)
from services.bulk_face_engine import (
    align_crop_for_recognition,
    extract_consistent_enrollment_prototype,
)
from services.bulk_face_engine.config import AUTO_MAP_MIN_SIMILARITY_01
from services.batch_recognition import resolved_face_label
from services.auth_service import require_auth
from services.academic_access_service import (
    INSTITUTION_ADMIN_ROLES,
    branch_admin_can_access_student,
    class_in_academic_actor_scope,
    faculty_can_access_class,
    faculty_can_access_student,
    faculty_can_use_class_subject,
)
from utils import require_feature
from services.person_scope_service import class_scope_matches, person_type_for, vendor_vertical
from services.subscription_capacity_service import SubscriptionCapacityError, assert_face_profile_capacity
from services.display_id_service import acquire_vendor_mutation_locks
from services.exam_session_service import (
    can_take_exam_attendance,
    exam_attendance_window_open,
    exam_candidate_allowed,
    exam_candidate_ids,
)
from middleware.validation import validate_request
from schemas import (
    ClassBatchStartSchema, ClassBatchAddSchema, 
    ClassBatchCommitSchema, ClassBatchStatusSchema, ClassBatchFinalizeSchema
)
from flask import Blueprint, request, jsonify, g

attendance_class_bp = Blueprint('attendance_class_bp', __name__)
logger = logging.getLogger(__name__)
MAX_CLASS_BATCH_IMAGE_BYTES = 20 * 1024 * 1024


def _decode_stored_image(image_b64):
    if not image_b64:
        return None
    encoded = image_b64.split(',', 1)[1] if ',' in image_b64 else image_b64
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        return None
    if not raw or len(raw) > MAX_CLASS_BATCH_IMAGE_BYTES:
        return None
    return cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)


def _render_assignment_overlay(image_b64, faces_json, *, include_recognition=False):
    """Render labels from the latest server-side assignment/recognition state."""
    image = _decode_stored_image(image_b64)
    if image is None or image.size == 0:
        return None
    try:
        faces = json.loads(faces_json or '[]')
    except (TypeError, ValueError):
        faces = []
    height, width = image.shape[:2]
    for face in faces:
        box = face.get('box') or face.get('bbox') or []
        if len(box) != 4:
            continue
        try:
            x1, y1, x2, y2 = [int(round(float(value))) for value in box]
        except (TypeError, ValueError):
            continue
        x1, y1 = max(0, min(width - 1, x1)), max(0, min(height - 1, y1))
        x2, y2 = max(x1 + 1, min(width, x2)), max(y1 + 1, min(height, y2))
        resolved_name, similarity = resolved_face_label(
            face, include_recognition=include_recognition,
        )
        label = (
            f"{resolved_name}  {similarity * 100:.0f}%"
            if resolved_name and similarity is not None
            else resolved_name or 'Unknown'
        )
        # OpenCV's built-in font is ASCII-only. Preserve a readable fallback
        # without allowing arbitrary text to affect file paths or markup.
        safe_label = label.encode('ascii', 'ignore').decode('ascii').strip()[:48] or ('Student' if resolved_name else 'Unknown')
        color = (46, 160, 67) if resolved_name else (100, 116, 139)
        thickness = max(2, width // 700)
        cv2.rectangle(image, (x1, y1), (x2, y2), color, thickness, cv2.LINE_AA)
        font_scale = max(0.45, min(0.85, width / 1400.0))
        (text_width, text_height), baseline = cv2.getTextSize(safe_label, cv2.FONT_HERSHEY_DUPLEX, font_scale, 1)
        tag_top = max(0, y1 - text_height - baseline - 10)
        tag_right = min(width, x1 + text_width + 12)
        cv2.rectangle(image, (x1, tag_top), (tag_right, y1), (20, 25, 32), -1)
        cv2.putText(image, safe_label, (x1 + 6, max(text_height + 2, y1 - baseline - 5)), cv2.FONT_HERSHEY_DUPLEX, font_scale, (255, 255, 255), 1, cv2.LINE_AA)
    ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return encoded.tobytes() if ok else None


def _class_batch_scope_allowed(
    conn, class_year, division, branch, *, class_id=None, exam_session_id=None, write=False,
):
    """Authorize every batch operation from server-owned academic scope."""
    role = str(g.user_role or "").lower()
    allowed_roles = set(INSTITUTION_ADMIN_ROLES) | {"year_admin", "faculty"}
    allowed_roles.add("branch_admin")
    if role not in allowed_roles:
        return False
    if exam_session_id not in (None, ""):
        try:
            normalized_exam_id = int(exam_session_id)
        except (TypeError, ValueError):
            return False
        return (
            can_take_exam_attendance(
                conn, g.vendor_id, g.username, role, normalized_exam_id,
            )
            and exam_attendance_window_open(conn, g.vendor_id, normalized_exam_id)
        )
    cursor = conn.cursor()
    resolved_class_id = None
    if class_id not in (None, ""):
        try:
            resolved_class_id = int(class_id)
        except (TypeError, ValueError):
            return False
        cursor.execute(
            "SELECT 1 FROM classes WHERE id = ? AND vendor_id = ?",
            (resolved_class_id, g.vendor_id),
        )
        if not cursor.fetchone():
            return False
    elif role not in INSTITUTION_ADMIN_ROLES:
        # Old drafts did not persist class_id. They are safe to resume only
        # when the legacy snapshot resolves to one unambiguous class.
        cursor.execute(
            """SELECT id FROM classes WHERE vendor_id = ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?))
               ORDER BY id LIMIT 2""",
            (g.vendor_id, class_year or "", division or "", branch or ""),
        )
        matches = cursor.fetchall() or []
        if len(matches) != 1:
            return False
        resolved_class_id = int(matches[0][0])
    if role == "faculty":
        return bool(faculty_can_access_class(
            conn, g.vendor_id, g.username, class_id=resolved_class_id,
        ))
    if role in INSTITUTION_ADMIN_ROLES:
        return True
    return bool(
        resolved_class_id is not None
        and class_in_academic_actor_scope(
            conn, g.vendor_id, g.username, role, resolved_class_id,
        )
    )


def _practical_candidate_ids(conn, vendor_id, lecture_id, class_id):
    """Return an optional-practical roster, or None for a full-class session."""
    if lecture_id in (None, ""):
        return None
    cursor = conn.cursor()
    cursor.execute(
        """SELECT l.class_id, tt.practical_id
           FROM lectures l
           LEFT JOIN academic_timetable_entries tt
             ON tt.id = l.timetable_entry_id AND tt.vendor_id = l.vendor_id
           WHERE l.id = ? AND l.vendor_id = ?""",
        (int(lecture_id), vendor_id),
    )
    row = cursor.fetchone()
    if not row or row[0] is None or int(row[0]) != int(class_id):
        raise ValueError("The attendance session does not match the selected class")
    if row[1] is None:
        return None
    cursor.execute(
        """SELECT DISTINCT person_id FROM academic_practical_group_members
           WHERE vendor_id = ? AND practical_id = ?""",
        (vendor_id, int(row[1])),
    )
    members = [int(item[0]) for item in (cursor.fetchall() or [])]
    return members or None

@attendance_class_bp.route("/class-batch/start", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
@validate_request(ClassBatchStartSchema)
def class_batch_start(valid_data: ClassBatchStartSchema):
    vendor_id = g.vendor_id
    if valid_data.exam_session_id is not None and (valid_data.class_id is not None or valid_data.lecture_id is not None):
        return jsonify({"error": "Select either a class or an examination room, not both"}), 400
    bid = str(uuid.uuid4())[:12]
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    if valid_data.exam_session_id is not None:
        exam_session_id = int(valid_data.exam_session_id)
        if not _class_batch_scope_allowed(
            conn, "", "", "", exam_session_id=exam_session_id, write=True,
        ):
            conn.close()
            return jsonify({"error": "This examination room is not assigned to you"}), 403
        candidates = exam_candidate_ids(conn, vendor_id, exam_session_id)
        if not candidates:
            conn.close()
            return jsonify({"error": "This examination room has no approved candidates"}), 409
        c.execute(
            """INSERT INTO class_batches
               (id, vendor_id, class_id, exam_session_id, class_year, division, branch, status)
               VALUES (?, ?, NULL, ?, '', '', '', 'active')""",
            (bid, vendor_id, exam_session_id),
        )
        conn.commit(); conn.close()
        return jsonify({"batch_id": bid, "exam_session_id": exam_session_id})
    if valid_data.class_id is not None:
        c.execute(
            """SELECT id, class_year, division, branch FROM classes
               WHERE id = ? AND vendor_id = ?""",
            (valid_data.class_id, vendor_id),
        )
    else:
        c.execute(
            """SELECT id, class_year, division, branch FROM classes WHERE vendor_id = ?
               AND LOWER(TRIM(COALESCE(class_year, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(division, ''))) = LOWER(TRIM(?))
               AND LOWER(TRIM(COALESCE(branch, ''))) = LOWER(TRIM(?))
               ORDER BY id LIMIT 2""",
            (vendor_id, valid_data.class_year or '', valid_data.division or '', valid_data.branch or ''),
        )
    class_rows = c.fetchall() or []
    if len(class_rows) != 1:
        conn.close()
        return jsonify({"error": "Select one exact configured class before taking student attendance"}), 400
    class_id, class_year, division, branch = class_rows[0]
    if not _class_batch_scope_allowed(
        conn, class_year, division, branch, class_id=class_id, write=True,
    ):
        conn.close()
        return jsonify({"error": "This class is not assigned to you"}), 403
    try:
        _practical_candidate_ids(conn, vendor_id, valid_data.lecture_id, class_id)
    except (TypeError, ValueError) as exc:
        conn.close()
        return jsonify({"error": str(exc)}), 409
    c.execute(
        """INSERT INTO class_batches
           (id, vendor_id, class_id, exam_session_id, lecture_id, class_year, division, branch, status)
           VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?)""",
        (bid, vendor_id, class_id, valid_data.lecture_id, class_year or '', division or '', branch or '', 'active'),
    )
    conn.commit(); conn.close()
    return jsonify({"batch_id": bid, "class_id": int(class_id)})

@attendance_class_bp.route("/class-batch/add", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
@validate_request(ClassBatchAddSchema)
def class_batch_add(valid_data: ClassBatchAddSchema):
    vendor_id = g.vendor_id
    bid = valid_data.batch_id
    params = {
        "class_year": valid_data.class_year,
        "division": valid_data.division,
        "branch": valid_data.branch,
        "person_type": "student",
        "fast": valid_data.fast,
        "det_max_side": valid_data.det_max_side
    }
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    c.execute(
        "SELECT class_id, exam_session_id, class_year, division, branch, lecture_id FROM class_batches WHERE id = ? AND vendor_id = ?",
        (bid, vendor_id),
    )
    batch_row = c.fetchone()
    if not batch_row:
        conn.close(); return jsonify({"error": "batch not found"}), 404
    exam_session_id = batch_row[1]
    stored_scope = tuple(str(value or '').strip().lower() for value in batch_row[2:5])
    requested_scope = tuple(str(value or '').strip().lower() for value in (
        valid_data.class_year, valid_data.division, valid_data.branch,
    ))
    if not exam_session_id and stored_scope != requested_scope:
        conn.close()
        return jsonify({"error": "Selected class changed. End the current scan session before uploading another class."}), 409
    if not _class_batch_scope_allowed(
        conn, batch_row[2], batch_row[3], batch_row[4], class_id=batch_row[0],
        exam_session_id=exam_session_id, write=True,
    ):
        conn.close()
        return jsonify({"error": "This class is not assigned to you"}), 403
    params.update({
        "class_id": batch_row[0],
        "class_year": batch_row[2] or '',
        "division": batch_row[3] or '',
        "branch": batch_row[4] or '',
    })
    if exam_session_id:
        params["candidate_person_ids"] = exam_candidate_ids(conn, vendor_id, int(exam_session_id))
    else:
        practical_candidates = _practical_candidate_ids(
            conn, vendor_id, batch_row[5], batch_row[0],
        )
        if practical_candidates is not None:
            params["candidate_person_ids"] = practical_candidates
    files = request.files.getlist('images')
    if not files and 'image' in request.files: files = [request.files['image']]
    if not files: conn.close(); return jsonify({"error": "no images"}), 400
    created = []
    seq_base = int(time.time())
    _t_upload_total = time.time()
    for idx, f in enumerate(files):
        _t_img = time.time()
        raw = f.read(MAX_CLASS_BATCH_IMAGE_BYTES + 1)
        if not raw or len(raw) > MAX_CLASS_BATCH_IMAGE_BYTES:
            conn.rollback(); conn.close()
            return jsonify({"error": "Each attendance image must be a non-empty file no larger than 20 MB"}), 413
        raw_kb = len(raw) / 1024
        # Ensure image is in a browser-supported format (convert HEIC/etc to JPEG)
        _t_decode = time.time()
        bgr = decode_image_to_bgr(raw)
        if bgr is None:
            conn.rollback(); conn.close()
            return jsonify({"error": f"{f.filename or 'Selected file'} is not a valid supported image"}), 400
        ok, buf = cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            conn.rollback(); conn.close()
            return jsonify({"error": f"{f.filename or 'Selected file'} could not be prepared for processing"}), 400
        img_b64 = 'data:image/jpeg;base64,' + base64.b64encode(buf).decode('ascii')
            
        _t_encode_done = time.time()
        item_id = uuid.uuid4().hex[:12]
        _t_db = time.time()
        c.execute("INSERT INTO class_batch_items (id, batch_id, seq, image_b64, annotated_b64, faces_json, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (item_id, bid, seq_base + idx, img_b64, '', '[]', 'pending'))
        created.append(item_id)
        _decode_ms = (_t_encode_done - _t_decode) * 1000
        _db_ms     = (time.time() - _t_db) * 1000
        _total_ms  = (time.time() - _t_img) * 1000
        import logging as _lg
        _lg.getLogger(__name__).info(
            f"[UPLOAD_TIMING] img={idx} size={raw_kb:.0f}KB "
            f"decode={_decode_ms:.0f}ms db_write={_db_ms:.0f}ms total={_total_ms:.0f}ms"
        )
    _all_ms = (time.time() - _t_upload_total) * 1000
    import logging as _lg2
    _lg2.getLogger(__name__).info(
        f"[UPLOAD_TIMING] {len(files)} images stored in {_all_ms:.0f}ms total"
    )
    conn.commit(); conn.close()
    
    import threading, logging as _log
    _dispatched = False
    try:
        from celery_app import celery
        if celery:
            from tasks import process_class_batch_items
            process_class_batch_items.delay(bid, vendor_id, params)
            _dispatched = True
            _log.getLogger(__name__).info(f"[CELERY] Task dispatched for batch {bid}")
    except Exception as _ce:
        _log.getLogger(__name__).warning(f"[CELERY] Dispatch failed ({_ce}), falling back to thread")

    if not _dispatched:
        def _worker():
            try:
                from tasks import process_class_batch_items
                _log.getLogger(__name__).info(f"[THREAD] Starting process for batch {bid}")
                process_class_batch_items(bid, vendor_id, params)
                _log.getLogger(__name__).info(f"[THREAD] Finished batch {bid}")
            except Exception as _e:
                _log.getLogger(__name__).error(f"[THREAD] process_class_batch_items failed: {_e}", exc_info=True)
        t = threading.Thread(target=_worker, daemon=False)
        t.start()
    return jsonify({"ok": True, "created": created})

@attendance_class_bp.route("/class-batch/add-inferred", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
def class_batch_add_inferred():
    vendor_id = g.vendor_id
    data = request.get_json(silent=True) or {}
    bid = data.get('batch_id')
    items_data = data.get('items') or []
    if not bid: return jsonify({"error": "batch_id required"}), 400
    if not items_data: return jsonify({"error": "No items provided"}), 400
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    c.execute(
        "SELECT id, class_id, exam_session_id, class_year, division, branch, lecture_id FROM class_batches WHERE id = ? AND vendor_id = ?",
        (bid, vendor_id),
    )
    batch_row = c.fetchone()
    if not batch_row: conn.close(); return jsonify({"error": "batch not found"}), 404
    class_id, exam_session_id = batch_row[1], batch_row[2]
    class_year, division, branch = batch_row[3], batch_row[4], batch_row[5]
    if not _class_batch_scope_allowed(
        conn, class_year, division, branch, class_id=class_id,
        exam_session_id=exam_session_id, write=True,
    ):
        conn.close()
        return jsonify({"error": "This class is not assigned to you"}), 403
    candidate_person_ids = exam_candidate_ids(conn, vendor_id, int(exam_session_id)) if exam_session_id else _practical_candidate_ids(
        conn, vendor_id, batch_row[6], class_id,
    )
    vcache = _ensure_vendor_emb_cache(
        vendor_id, class_year=class_year, division=division,
        branch=branch, class_id=class_id, person_type="student",
        person_ids=candidate_person_ids,
    )
    created_ids = []
    for item in items_data:
        image_b64 = item.get('image_b64')
        # Ensure image is in a browser-supported format
        header, encoded = image_b64.split(',', 1) if ',' in image_b64 else ('', image_b64)
        raw = base64.b64decode(encoded)
        bgr = decode_image_to_bgr(raw)
        if bgr is not None:
            ok, buf = cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                image_b64 = 'data:image/jpeg;base64,' + base64.b64encode(buf).decode('ascii')
        
        faces_inferred = item.get('faces') or []
        seq = item.get('seq') or int(time.time())
        item_id = uuid.uuid4().hex[:12]
        processed_faces = []
        for f in faces_inferred:
            emb = f.get('embedding')
            if emb and len(emb) > 0:
                vec = np.array(emb, dtype=np.float32)
                suggestions = _suggest_from_cache(vec, vcache, topk=3, class_year=class_year, division=division, branch=branch)
                f['suggestions'] = suggestions
                f['emb_vec'] = base64.b64encode(vec.tobytes()).decode('ascii')
            processed_faces.append(f)
        faces_json = json.dumps(processed_faces)
        c.execute("INSERT INTO class_batch_items (id, batch_id, seq, image_b64, annotated_b64, faces_json, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (item_id, bid, seq, image_b64, '', faces_json, 'done'))
        created_ids.append(item_id)
    conn.commit(); conn.close()
    return jsonify({"ok": True, "created": created_ids})

@attendance_class_bp.route("/class-batch/commit", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
@validate_request(ClassBatchCommitSchema)
def class_batch_commit(valid_data: ClassBatchCommitSchema):
    vendor_id = g.vendor_id
    bid = valid_data.batch_id
    assigns = valid_data.assignments
    class_year, division, branch = valid_data.class_year, valid_data.division, valid_data.branch
    threshold = valid_data.threshold

    # One physical face in an image may map to only one student, and one
    # student may map to only one physical face in that same image.  Repeated
    # appearances across different uploaded images remain valid.
    seen_faces = set()
    seen_item_people = set()
    for assignment in assigns:
        face_key = (assignment.item_id, int(assignment.face_index))
        person_key = (assignment.item_id, str(assignment.person_id))
        if face_key in seen_faces:
            return jsonify({"error": "A detected face was assigned more than once"}), 409
        if person_key in seen_item_people:
            return jsonify({"error": "The same student cannot be assigned to two faces in one image"}), 409
        seen_faces.add(face_key)
        seen_item_people.add(person_key)
    
    conn = get_db_connection()
    import sqlite3
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    acquire_vendor_mutation_locks(conn, [vendor_id])
    c.execute(
        "SELECT class_id, exam_session_id, class_year, division, branch, lecture_id FROM class_batches WHERE id = ? AND vendor_id = ?",
        (bid, vendor_id),
    )
    batch_row = c.fetchone()
    if not batch_row:
        conn.close()
        return jsonify({"error": "batch not found"}), 404
    # The persisted batch is authoritative; browser-supplied scope must never
    # be able to broaden the gallery or relabel somebody across classes.
    class_id = batch_row['class_id'] if isinstance(batch_row, sqlite3.Row) else batch_row[0]
    exam_session_id = batch_row['exam_session_id'] if isinstance(batch_row, sqlite3.Row) else batch_row[1]
    class_year = batch_row['class_year'] if isinstance(batch_row, sqlite3.Row) else batch_row[2]
    division = batch_row['division'] if isinstance(batch_row, sqlite3.Row) else batch_row[3]
    branch = batch_row['branch'] if isinstance(batch_row, sqlite3.Row) else batch_row[4]
    lecture_id = batch_row['lecture_id'] if isinstance(batch_row, sqlite3.Row) else batch_row[5]
    if not _class_batch_scope_allowed(
        conn, class_year, division, branch, class_id=class_id,
        exam_session_id=exam_session_id, write=True,
    ):
        conn.close()
        return jsonify({"error": "This class is not assigned to you"}), 403
    vertical = vendor_vertical(c, vendor_id)
    if threshold is not None and not exam_session_id:
        try:
            c.execute("INSERT INTO class_thresholds (vendor_id, class_year, division, branch, threshold) VALUES (?, ?, ?, ?, ?) ON CONFLICT(vendor_id, class_year, division, branch) DO UPDATE SET threshold=excluded.threshold, updated_at=CURRENT_TIMESTAMP", (vendor_id, str(class_year), str(division), str(branch), float(threshold)))
            conn.commit()
        except Exception: pass
    saved = 0
    skipped_automatic = 0
    skipped_quality = 0
    skipped_outlier = 0
    pending_review = 0
    duplicate_observations = 0
    promoted_observations = 0
    accepted_augmented_views = 0
    learning_outcomes = []
    person_name_cache = {}
    practical_candidates = None if exam_session_id else _practical_candidate_ids(
        conn, vendor_id, lecture_id, class_id,
    )
    practical_candidate_set = set(practical_candidates or []) if practical_candidates is not None else None
    for a in assigns:
        try:
            item_id, face_index, person_id = a.item_id, a.face_index, a.person_id
            assignment_source = a.assignment_source
            if not item_id or person_id in (None, '', 0) or face_index is None:
                raise ValueError('Invalid assignment')
            c.execute("SELECT faces_json FROM class_batch_items WHERE id = ? AND batch_id = ?", (item_id, bid))
            row = c.fetchone()
            if not row:
                raise ValueError('Assignment references a face outside this batch')
            faces = json.loads(row['faces_json'] if isinstance(row, sqlite3.Row) else row[0] or '[]')
            face = next((f for f in faces if int(f.get('index', -1)) == int(face_index)), None)
            if not face:
                raise ValueError('Detected face was not found in this batch item')
            uri = (face['thumbs'].get('face') if isinstance(face.get('thumbs'), dict) else None) or face.get('thumb')
            pid_key = int(person_id)
            if exam_session_id and not exam_candidate_allowed(
                conn, vendor_id, int(exam_session_id), pid_key,
            ):
                raise ValueError('Assigned student is not in this examination room')
            if practical_candidate_set is not None and pid_key not in practical_candidate_set:
                raise ValueError('Assigned student is not in this practical-group roster')
            if not exam_session_id and g.user_role == 'faculty' and not faculty_can_access_student(
                conn, vendor_id, g.username, pid_key,
            ):
                raise ValueError('Assigned student is not in your academic scope')
            if not exam_session_id and g.user_role == 'year_admin' and not branch_admin_can_access_student(
                conn, vendor_id, g.username, pid_key, g.user_role,
            ):
                raise ValueError('Assigned student is not in your academic year')
            if pid_key not in person_name_cache:
                c.execute("""SELECT f.name, f.custom_data,
                             (SELECT su.role FROM system_users su
                              WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                              ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                              LIMIT 1) AS system_role
                             FROM faces f WHERE f.id = ? AND f.vendor_id = ?""", (pid_key, vendor_id))
                rname = c.fetchone()
                if not rname:
                    person_name_cache[pid_key] = ''
                else:
                    custom = rname['custom_data'] if isinstance(rname, sqlite3.Row) else rname[1]
                    role = rname['system_role'] if isinstance(rname, sqlite3.Row) else rname[2]
                    in_requested_scope = bool(exam_session_id) or class_scope_matches(
                        custom, class_id=class_id, class_year=class_year,
                        division=division, branch=branch,
                    )
                    is_student = bool(exam_session_id) or person_type_for(custom, role, vertical) == 'student'
                    if not is_student or not in_requested_scope:
                        person_name_cache[pid_key] = ''
                    else:
                        person_name_cache[pid_key] = rname['name'] if isinstance(rname, sqlite3.Row) else rname[0]
            assigned_name = person_name_cache.get(pid_key, '')
            if not assigned_name:
                raise ValueError('Assigned student is not in this attendance roster')
            embedding_class_year, embedding_division, embedding_branch = class_year, division, branch
            if exam_session_id:
                c.execute(
                    """SELECT cl.class_year, ec.division, cl.branch
                       FROM academic_exam_candidates ec
                       LEFT JOIN classes cl ON cl.id = ec.class_id AND cl.vendor_id = ec.vendor_id
                       WHERE ec.vendor_id = ? AND ec.exam_session_id = ?
                         AND ec.person_id = ? AND ec.is_active = 1 LIMIT 1""",
                    (vendor_id, int(exam_session_id), pid_key),
                )
                candidate_scope = c.fetchone()
                if candidate_scope:
                    embedding_class_year = candidate_scope[0] or ''
                    embedding_division = candidate_scope[1] or ''
                    embedding_branch = candidate_scope[2] or ''
            
            suggestions = face.get('suggestions') or []
            suggested_pid = suggestions[0].get('person_id') if suggestions else None
            suggested_similarity = float(suggestions[0].get('similarity') or 0.0) if suggestions else 0.0
            suggested_matches = suggested_pid is not None and str(suggested_pid) == str(person_id)
            if assignment_source == 'auto_match':
                if not suggested_matches:
                    conn.close()
                    return jsonify({"error": "Automatic assignment does not match the stored recognition result"}), 400
                if suggested_similarity < AUTO_MAP_MIN_SIMILARITY_01:
                    conn.close()
                    return jsonify({
                        "error": "Automatic assignment is below the 60% confidence requirement; verify the student manually."
                    }), 400
            if assignment_source == 'manual_confirm' and not suggested_matches:
                conn.close()
                return jsonify({"error": "Manual confirmation must confirm the top recognition result"}), 400

            face['assigned_person_id'], face['assigned_name'] = int(person_id), assigned_name
            face['assignment_source'] = assignment_source
            c.execute("UPDATE class_batch_items SET faces_json = ? WHERE id = ? AND batch_id = ?", (json.dumps(faces), item_id, bid))
            
            # Only an explicit human action may teach the gallery.  Auto matches
            # are inference results, not verified training data.
            should_learn = assignment_source in {'manual_confirm', 'manual_correction'}
            if not should_learn:
                skipped_automatic += 1
                learning_outcomes.append({
                    "item_id": str(item_id),
                    "face_index": int(face_index),
                    "person_id": int(person_id),
                    "person_name": assigned_name,
                    "status": "inference_only",
                    "reason": "Automatic matches are not used for face learning until a person confirms them.",
                })
            else:
                sharpness = float(face.get('sharpness') or 0.0)
                pose_yaw = float(face.get('pose_yaw') or 0.0)
                detector_score = float(face.get('score') or 0.0)
                if sharpness < 25.0 or abs(pose_yaw) > 0.50 or detector_score < 0.45:
                    skipped_quality += 1
                    reasons = []
                    if sharpness < 25.0:
                        reasons.append("the face is too blurred")
                    if abs(pose_yaw) > 0.50:
                        reasons.append("the face angle is too large")
                    if detector_score < 0.45:
                        reasons.append("the face detection confidence is too low")
                    learning_outcomes.append({
                        "item_id": str(item_id), "face_index": int(face_index),
                        "person_id": int(person_id), "person_name": assigned_name,
                        "status": "quality_rejected",
                        "reason": "Attendance assignment saved, but not used for learning because " + ", ".join(reasons) + ".",
                    })
                    continue
                if not uri:
                    skipped_quality += 1
                    learning_outcomes.append({
                        "item_id": str(item_id), "face_index": int(face_index),
                        "person_id": int(person_id), "person_name": assigned_name,
                        "status": "quality_rejected",
                        "reason": "Attendance assignment saved, but not used for learning because the face crop is unavailable.",
                    })
                    continue

                # Re-extract only human-confirmed samples using AdaFace IR101.
                # Automatic matches never train the gallery accidentally.
                img_rgb = _decode_data_uri_to_rgb(uri)
                if img_rgb is None:
                    skipped_quality += 1
                    learning_outcomes.append({
                        "item_id": str(item_id), "face_index": int(face_index),
                        "person_id": int(person_id), "person_name": assigned_name,
                        "status": "quality_rejected",
                        "reason": "Attendance assignment saved, but not used for learning because the face crop could not be read.",
                    })
                    continue
                img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
                if img_bgr.shape[:2] != (112, 112):
                    img_bgr = align_crop_for_recognition(img_bgr, conf_thresh=0.35)
                brightness = float(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY).mean())
                if brightness < 20.0 or brightness > 235.0:
                    skipped_quality += 1
                    exposure = "too dark" if brightness < 20.0 else "overexposed"
                    learning_outcomes.append({
                        "item_id": str(item_id), "face_index": int(face_index),
                        "person_id": int(person_id), "person_name": assigned_name,
                        "status": "quality_rejected",
                        "reason": f"Attendance assignment saved, but not used for learning because the face crop is {exposure}.",
                    })
                    continue

                emb, augmentation = extract_consistent_enrollment_prototype(
                    img_bgr,
                    min_similarity=0.68,
                )
                emb = _normalize_vec(emb) if emb is not None else None
                if emb is None or emb.size == 0:
                    skipped_quality += 1
                    learning_outcomes.append({
                        "item_id": str(item_id), "face_index": int(face_index),
                        "person_id": int(person_id), "person_name": assigned_name,
                        "status": "quality_rejected",
                        "reason": "Attendance assignment saved, but not used for learning because a valid face embedding could not be produced.",
                    })
                    continue
                accepted_augmented_views += len(augmentation.get('accepted_views') or [])
                vec_blob, dim = emb.astype(np.float32).tobytes(), int(emb.size)

                # A saved assignment may be submitted more than once. Bind the
                # learned template to this server-side batch face so refreshes
                # cannot manufacture duplicate trusted observations.
                observation_key = f"{bid}:{item_id}:{int(face_index)}".encode("utf-8")
                observation_hash = hashlib.sha256(observation_key).hexdigest()[:32]
                observation_source = f"manual_classroom:{observation_hash}"
                legacy_observation_source = f"bulk_aug:{observation_hash}"
                assert_face_profile_capacity(conn, vendor_id, int(person_id))
                c.execute(
                    """SELECT id, person_id, status FROM person_embeddings
                       WHERE vendor_id = ? AND source IN (?, ?) LIMIT 1""",
                    (vendor_id, observation_source, legacy_observation_source),
                )
                previous_observation = c.fetchone()
                if previous_observation:
                    previous_person = int(
                        previous_observation['person_id']
                        if isinstance(previous_observation, sqlite3.Row)
                        else previous_observation[1]
                    )
                    previous_status = str(
                        previous_observation['status']
                        if isinstance(previous_observation, sqlite3.Row)
                        else previous_observation[2]
                    ).lower()
                    if previous_person == int(person_id) and previous_status == 'trusted':
                        duplicate_observations += 1
                        learning_outcomes.append({
                            "item_id": str(item_id), "face_index": int(face_index),
                            "person_id": int(person_id), "person_name": assigned_name,
                            "status": "already_learned",
                            "reason": "This confirmed face was already learned earlier; no duplicate template was added.",
                        })
                        continue
                    c.execute(
                        "DELETE FROM person_embeddings WHERE vendor_id = ? AND id = ?",
                        (
                            vendor_id,
                            int(previous_observation['id'] if isinstance(previous_observation, sqlite3.Row) else previous_observation[0]),
                        ),
                    )

                # An authorized manual label is supervised ground truth. Model
                # disagreement is retained as an audit diagnostic, but must not
                # veto learning a genuine new classroom scenario.
                c.execute(
                    """SELECT vec, dim FROM person_embeddings
                       WHERE vendor_id = ? AND person_id = ?
                         AND COALESCE(status, 'trusted') = 'trusted'
                         AND model_version = ?""",
                    (vendor_id, int(person_id), EMBEDDING_MODEL_VERSION),
                )
                existing_vecs = []
                for existing_row in c.fetchall() or []:
                    try:
                        raw_vec = existing_row['vec'] if isinstance(existing_row, sqlite3.Row) else existing_row[0]
                        raw_dim = int(existing_row['dim'] if isinstance(existing_row, sqlite3.Row) else existing_row[1])
                        existing_vec = np.frombuffer(raw_vec, dtype=np.float32).copy()
                        if existing_vec.size == raw_dim:
                            existing_vecs.append(_normalize_vec(existing_vec))
                    except Exception:
                        continue
                if existing_vecs:
                    from embedding_cluster import validate_embedding
                    is_valid, _ = validate_embedding(emb, existing_vecs, min_sim=0.68)
                    if not is_valid:
                        skipped_outlier += 1
                else:
                    is_valid = True

                struct_vec_b64, landmarks_3d = face.get('struct_vec') or '', face.get('landmarks_3d') or []
                struct_blob = None
                if struct_vec_b64:
                    try:
                        s_bytes = base64.b64decode(struct_vec_b64); s_emb = np.frombuffer(s_bytes, dtype=np.float32).copy()
                        if s_emb.size > 0: struct_blob = s_emb.astype(np.float32).tobytes()
                    except Exception: pass
                lmks_json = json.dumps(landmarks_3d) if landmarks_3d else None
                c.execute(
                    """INSERT INTO person_embeddings
                       (vendor_id, person_id, class_year, division, branch, vec, dim,
                        struct_vec, landmarks_3d, model_version, quality_score,
                        source, status, confirmed_by, confirmed_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'trusted', ?, CURRENT_TIMESTAMP)""",
                    (
                        vendor_id, int(person_id), str(embedding_class_year),
                        str(embedding_division), str(embedding_branch),
                        vec_blob, dim, struct_blob, lmks_json, EMBEDDING_MODEL_VERSION,
                        sharpness, observation_source,
                        str(getattr(g, 'username', '') or ''),
                    ),
                )
                embedding_id = int(c.lastrowid)
                c.execute(
                    """INSERT INTO face_training_samples
                       (vendor_id, embedding_id, person_id, source_group_id, source,
                        image_reference, augmentation_manifest, status, created_by,
                        confirmed_by, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'trusted', ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    (
                        vendor_id, embedding_id, int(person_id), observation_source,
                        observation_source, uri,
                        json.dumps(augmentation or {}, default=str),
                        str(getattr(g, 'username', '') or ''),
                        str(getattr(g, 'username', '') or ''),
                    ),
                )
                saved += 1
                learning_outcomes.append({
                    "item_id": str(item_id), "face_index": int(face_index),
                    "person_id": int(person_id), "person_name": assigned_name,
                    "status": "learned",
                    "reason": (
                        "Human correction learned successfully. The model disagreed with the existing gallery, so this sample was retained as a reviewed correction."
                        if not is_valid else
                        "Human-confirmed face learned successfully."
                    ),
                })
                # Populate face_image fallback only if the person has no existing
                # profile image, so clean studio/ID portraits are preserved.
                if uri:
                    c.execute(
                        "UPDATE faces SET face_image = ? WHERE id = ? AND vendor_id = ? AND COALESCE(face_image, '') = ''",
                        (uri, pid_key, vendor_id),
                    )
                # Keep the trusted gallery bounded. Legacy registration
                # captures remain as anchors, but an oversized synthetic
                # registration gallery must not immediately evict the human-
                # confirmed classroom sample that was just learned.
                c.execute(
                    """SELECT id FROM person_embeddings
                       WHERE vendor_id = ? AND person_id = ?
                         AND COALESCE(status, 'trusted') = 'trusted'
                         AND model_version = ?
                       ORDER BY CASE
                                  WHEN source = 'faculty_correction' OR source LIKE ? THEN 0
                                  WHEN quality_score IS NULL THEN 1
                                  ELSE 2
                                END ASC,
                                quality_score DESC, created_at DESC, id DESC""",
                    (
                        vendor_id,
                        int(person_id),
                        EMBEDDING_MODEL_VERSION,
                        "manual_classroom:%",
                    ),
                )
                trusted_ids = [int(row[0]) for row in (c.fetchall() or [])]
                for obsolete_id in trusted_ids[8:]:
                    c.execute(
                        "DELETE FROM person_embeddings WHERE id = ? AND vendor_id = ? AND person_id = ?",
                        (obsolete_id, vendor_id, int(person_id)),
                    )
        except ValueError as exc:
            conn.rollback()
            conn.close()
            return jsonify({"error": str(exc)}), 400
        except SubscriptionCapacityError as exc:
            conn.rollback()
            conn.close()
            return jsonify({"error": str(exc), "code": exc.code, "resource": exc.resource}), exc.status
        except Exception as exc:
            logger.exception("Failed to commit class batch assignment")
            conn.rollback()
            conn.close()
            return jsonify({"error": "Failed to save class batch assignments"}), 500
    conn.commit()
    try:
        conn.close()
    except Exception:
        pass
    if saved:
        try:
            from metric_learning import schedule_retrain
            schedule_retrain(int(vendor_id or 0))
        except Exception:
            logger.exception("Could not schedule metric projection retraining")
    invalidate_vendor_emb_cache(vendor_id)
    return jsonify({
        "ok": True,
        "saved": saved,
        "skipped_automatic": skipped_automatic,
        "skipped_quality": skipped_quality,
        "skipped_outlier": skipped_outlier,
        "pending_review": pending_review,
        "duplicate_observations": duplicate_observations,
        "promoted_observations": promoted_observations,
        "accepted_augmented_views": accepted_augmented_views,
        "learning_outcomes": learning_outcomes,
    })


@attendance_class_bp.route("/class-batch/finalize-evidence", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
@validate_request(ClassBatchFinalizeSchema)
def class_batch_finalize_evidence(valid_data: ClassBatchFinalizeSchema):
    """Bind retained classroom photos to attendance only after a successful mark."""
    vendor_id = g.vendor_id
    role = str(g.user_role or '').lower()
    if role not in {'faculty', 'branch_admin', 'year_admin'}:
        return jsonify({"error": "Only the assigned faculty member can submit attendance evidence"}), 403
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    c.execute(
        """SELECT class_id, exam_session_id, class_year, division, branch, status
           FROM class_batches WHERE id = ? AND vendor_id = ?""",
        (valid_data.batch_id, vendor_id),
    )
    batch = c.fetchone()
    if not batch or not _class_batch_scope_allowed(
        conn, batch[2], batch[3], batch[4], class_id=batch[0],
        exam_session_id=batch[1], write=True,
    ):
        conn.close()
        return jsonify({"error": "Attendance image session not found"}), 404

    if valid_data.lecture_id is not None:
        if batch[1] not in (None, ''):
            conn.close()
            return jsonify({"error": "An examination batch cannot be attached to a lecture"}), 409
        c.execute(
            """SELECT class_id, class_year, division, branch, subject FROM lectures
               WHERE id = ? AND vendor_id = ?""",
            (int(valid_data.lecture_id), vendor_id),
        )
        lecture = c.fetchone()
        if not lecture:
            conn.close()
            return jsonify({"error": "Lecture not found"}), 404
        same_class = (
            (batch[0] is not None and lecture[0] is not None and int(batch[0]) == int(lecture[0]))
            or (
                str(batch[2] or '').strip().lower() == str(lecture[1] or '').strip().lower()
                and str(batch[3] or '').strip().lower() == str(lecture[2] or '').strip().lower()
                and str(batch[4] or '').strip().lower() == str(lecture[3] or '').strip().lower()
            )
        )
        assigned_to_subject = faculty_can_use_class_subject(
            c, vendor_id, g.username, lecture[1], lecture[2], lecture[3], lecture[4],
        )
        c.execute(
            "SELECT 1 FROM lecture_attendance WHERE vendor_id = ? AND lecture_id = ? LIMIT 1",
            (vendor_id, int(valid_data.lecture_id)),
        )
        if not same_class or not assigned_to_subject or not c.fetchone():
            conn.close()
            return jsonify({"error": "Mark attendance before retaining classroom photos"}), 409
        c.execute(
            """UPDATE class_batches SET lecture_id = ?, status = 'submitted',
                      submitted_by = ?, submitted_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ?""",
            (int(valid_data.lecture_id), str(g.username or ''), valid_data.batch_id, vendor_id),
        )
    else:
        if batch[1] is None or int(batch[1]) != int(valid_data.exam_session_id):
            conn.close()
            return jsonify({"error": "The image batch does not belong to this examination room"}), 409
        c.execute(
            """SELECT 1 FROM academic_exam_attendance
               WHERE vendor_id = ? AND exam_session_id = ? AND status = 'present' LIMIT 1""",
            (vendor_id, int(valid_data.exam_session_id)),
        )
        if not c.fetchone():
            conn.close()
            return jsonify({"error": "Mark attendance before retaining classroom photos"}), 409
        c.execute(
            """UPDATE class_batches SET status = 'submitted', submitted_by = ?,
                      submitted_at = CURRENT_TIMESTAMP
               WHERE id = ? AND vendor_id = ?""",
            (str(g.username or ''), valid_data.batch_id, vendor_id),
        )
    conn.commit()
    conn.close()
    log_audit(
        "bulk_attendance_evidence_submitted",
        details={
            "batch_id": valid_data.batch_id,
            "lecture_id": valid_data.lecture_id,
            "exam_session_id": valid_data.exam_session_id,
        },
        target_vendor_id=vendor_id,
        module="bulk_attendance",
        after={"status": "submitted", "submitted_by": str(g.username or '')},
    )
    return jsonify({"ok": True, "batch_id": valid_data.batch_id, "status": "submitted"})


@attendance_class_bp.route("/class-batch/evidence", methods=["GET"])
@require_feature("bulk_image_attendance")
@require_auth()
def class_batch_evidence():
    """List submitted proof photos without returning large image payloads."""
    lecture_id = request.args.get('lecture_id', type=int)
    exam_session_id = request.args.get('exam_session_id', type=int)
    if bool(lecture_id) == bool(exam_session_id):
        return jsonify({"error": "Select exactly one lecture or examination room"}), 400
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    if lecture_id:
        c.execute(
            """SELECT id, class_id, exam_session_id, class_year, division, branch,
                      submitted_by, submitted_at
               FROM class_batches
               WHERE vendor_id = ? AND lecture_id = ? AND status = 'submitted'
               ORDER BY submitted_at DESC, created_at DESC""",
            (g.vendor_id, lecture_id),
        )
    else:
        c.execute(
            """SELECT id, class_id, exam_session_id, class_year, division, branch,
                      submitted_by, submitted_at
               FROM class_batches
               WHERE vendor_id = ? AND exam_session_id = ? AND status = 'submitted'
               ORDER BY submitted_at DESC, created_at DESC""",
            (g.vendor_id, exam_session_id),
        )
    batches = c.fetchall() or []
    payload = []
    for batch in batches:
        if not _class_batch_scope_allowed(
            conn, batch[3], batch[4], batch[5], class_id=batch[1], exam_session_id=batch[2],
        ):
            continue
        c.execute(
            "SELECT id, seq, faces_json, created_at FROM class_batch_items WHERE batch_id = ? ORDER BY seq",
            (batch[0],),
        )
        for item in c.fetchall() or []:
            try:
                faces = json.loads(item[2] or '[]')
            except (TypeError, ValueError):
                faces = []
            labels = [str(face.get('assigned_name')).strip() for face in faces if face.get('assigned_name')]
            payload.append({
                "item_id": item[0], "batch_id": batch[0], "sequence": item[1],
                "student_names": labels, "recognized_count": len(labels),
                "detected_count": len(faces), "captured_at": item[3],
                "submitted_by": batch[6], "submitted_at": batch[7],
            })
    conn.close()
    return jsonify({"items": payload, "count": len(payload)})

@attendance_class_bp.route("/class-batch/status", methods=["GET"])
@require_feature("bulk_image_attendance")
@require_auth()
@validate_request(ClassBatchStatusSchema)
def class_batch_status(valid_data: ClassBatchStatusSchema):
    vendor_id = g.vendor_id
    bid = valid_data.batch_id
    exclude_images = request.args.get('exclude_images', '0').lower() in ('1', 'true', 'yes')
    
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    c.execute(
        "SELECT id, class_id, exam_session_id, class_year, division, branch, status, lecture_id FROM class_batches WHERE id = ? AND vendor_id = ?",
        (bid, vendor_id),
    )
    b = c.fetchone()
    if not b: conn.close(); return jsonify({"error": "batch not found"}), 404
    if not _class_batch_scope_allowed(
        conn, b[3], b[4], b[5], class_id=b[1], exam_session_id=b[2],
    ):
        conn.close(); return jsonify({"error": "batch not found"}), 404
    
    if exclude_images:
        c.execute("SELECT id, seq, faces_json, status FROM class_batch_items WHERE batch_id = ? ORDER BY seq ASC", (bid,))
        rows = c.fetchall() or []
        conn.close()
        items = [{"id": r[0], "seq": r[1], "faces": json.loads(r[2] or "[]"), "status": r[3]} for r in rows]
    else:
        c.execute("SELECT id, seq, image_b64, annotated_b64, faces_json, status FROM class_batch_items WHERE batch_id = ? ORDER BY seq ASC", (bid,))
        rows = c.fetchall() or []
        conn.close()
        items = [{"id": r[0], "seq": r[1], "image": r[2], "annotated": r[3], "faces": json.loads(r[4] or "[]"), "status": r[5]} for r in rows]
        
    return jsonify({"batch": {"id": b[0], "class_id": b[1], "exam_session_id": b[2], "class_year": b[3], "division": b[4], "branch": b[5], "status": b[6], "lecture_id": b[7]}, "items": items})

@attendance_class_bp.route("/class-batch/item-image/<item_id>", methods=["GET"])
@require_feature("bulk_image_attendance")
@require_auth()
def class_batch_item_image(item_id):
    # Dashboard authentication is carried by the HttpOnly session cookie. Keep
    # image authorization on the same path as every other protected endpoint;
    # putting tokens in image URLs leaks them into browser/proxy logs.
    vendor_id = g.vendor_id

    image_type = request.args.get('type', 'raw') # raw, annotated, or final
    if image_type not in {'raw', 'annotated', 'final'}:
        return jsonify({"error": "Unsupported image type"}), 400
    
    conn = get_db_connection()
    _ensure_class_batch_tables(conn)
    c = conn.cursor()
    
    # Verify that the item belongs to a batch owned by this vendor
    c.execute("""
        SELECT i.image_b64, i.annotated_b64, b.class_id, b.exam_session_id,
               b.class_year, b.division, b.branch, i.faces_json, b.status
        FROM class_batch_items i
        JOIN class_batches b ON i.batch_id = b.id
        WHERE i.id = ? AND b.vendor_id = ?
    """, (item_id, vendor_id))
    
    row = c.fetchone()
    if row and not _class_batch_scope_allowed(
        conn, row[4], row[5], row[6], class_id=row[2], exam_session_id=row[3],
    ):
        row = None
    conn.close()
    
    if not row:
        return jsonify({"error": "item not found"}), 404
        
    # A completed scan may legitimately have no annotated image (for example
    # when no faces were found). In that case still show the uploaded image.
    if image_type in {'final', 'annotated'}:
        if str(row[8] or '').lower() != 'submitted':
            if image_type == 'final':
                return jsonify({"error": "Final attendance evidence is not available"}), 404
        rendered = _render_assignment_overlay(
            row[0], row[7], include_recognition=image_type == 'annotated',
        )
        if not rendered:
            if image_type == 'final':
                return jsonify({"error": "image not available"}), 404
        else:
            from flask import Response
            return Response(rendered, mimetype="image/jpeg")
    img_b64 = (row[1] or row[0]) if image_type == 'annotated' else row[0]
    
    if not img_b64:
        return jsonify({"error": "image not available"}), 404
        
    # If it's a data URI, strip the header
    if ',' in img_b64:
        header, encoded = img_b64.split(',', 1)
        mime_type = header.split(':')[1].split(';')[0]
        raw_data = base64.b64decode(encoded)
    else:
        mime_type = "image/jpeg"
        raw_data = base64.b64decode(img_b64)
        
    from flask import Response
    return Response(raw_data, mimetype=mime_type)

@attendance_class_bp.route("/class-batch/clear", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
def class_batch_clear():
    vendor_id = g.vendor_id
    bid = (request.get_json(silent=True) or {}).get('batch_id')
    if not bid: return jsonify({"error": "batch_id required"}), 400
    conn = get_db_connection(); _ensure_class_batch_tables(conn); c = conn.cursor()
    c.execute(
        "SELECT class_id, exam_session_id, class_year, division, branch, status FROM class_batches WHERE id = ? AND vendor_id = ?",
        (bid, vendor_id),
    )
    batch = c.fetchone()
    if not batch or not _class_batch_scope_allowed(
        conn, batch[2], batch[3], batch[4], class_id=batch[0],
        exam_session_id=batch[1], write=True,
    ):
        conn.close(); return jsonify({"error": "batch not found"}), 404
    if str(batch[5] or '').lower() == 'submitted':
        conn.close()
        # Ending the browser's working session must be safe and idempotent.
        # Submitted photos are immutable evidence, so retain them and report a
        # successful no-op instead of forcing the client to guess batch state.
        return jsonify({"ok": True, "retained": True, "status": "submitted"})
    c.execute("DELETE FROM class_batch_items WHERE batch_id = ?", (bid,))
    c.execute("DELETE FROM class_batches WHERE id = ? AND vendor_id = ?", (bid, vendor_id))
    conn.commit(); conn.close()
    return jsonify({"ok": True, "retained": False, "status": "cleared"})

@attendance_class_bp.route("/class-batch/refresh", methods=["POST"])
@require_feature("bulk_image_attendance")
@require_auth()
def class_batch_refresh():
    vendor_id = g.vendor_id
    data = request.get_json(silent=True) or {}
    bid = data.get('batch_id')
    if not bid: return jsonify({"error": "batch_id required"}), 400
    conn = get_db_connection(); _ensure_class_batch_tables(conn); c = conn.cursor()
    c.execute(
        "SELECT id, vendor_id, class_id, exam_session_id, class_year, division, branch, lecture_id FROM class_batches WHERE id = ? AND vendor_id = ?",
        (bid, vendor_id),
    )
    row = c.fetchone()
    if not row: conn.close(); return jsonify({"error": "batch not found"}), 404
    if not _class_batch_scope_allowed(
        conn, row[4], row[5], row[6], class_id=row[2],
        exam_session_id=row[3], write=True,
    ):
        conn.close(); return jsonify({"error": "batch not found"}), 404
    params = {
        "class_id": row[2], "class_year": str(row[4] or ""), "division": str(row[5] or ""),
        "branch": str(row[6] or ""), "person_type": "student",
    }
    if row[3]:
        params["candidate_person_ids"] = exam_candidate_ids(conn, vendor_id, int(row[3]))
    else:
        practical_candidates = _practical_candidate_ids(conn, vendor_id, row[7], row[2])
        if practical_candidates is not None:
            params["candidate_person_ids"] = practical_candidates
    try:
        if 'fast' in data: params["fast"] = bool(data.get('fast'))
        if 'det_max_side' in data and data.get('det_max_side') is not None: params["det_max_side"] = int(data.get('det_max_side'))
    except Exception: pass
    conn.close()
    from tasks import refresh_class_batch_items
    refresh_class_batch_items.delay(bid, vendor_id, params)
    return jsonify({"ok": True})
