"""Auditable face-gallery inspection and correction endpoints."""

import json
import logging
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request

from db_factory import get_db_connection, set_row_factory
from services.academic_access_service import branch_admin_can_access_student
from services.auth_service import require_auth
from services.person_scope_service import parse_custom_data, person_type_for, vendor_vertical
from storage import compact_image_data_url, presigned_url_for_key
from utils import invalidate_vendor_emb_cache, log_audit, require_feature


logger = logging.getLogger(__name__)
face_training_bp = Blueprint("face_training_bp", __name__)

ADMIN_ROLES = {"vendor_admin", "admin", "owner"}
SCOPED_ADMIN_ROLES = {"branch_admin", "year_admin"}
CORRECTION_ROLES = ADMIN_ROLES | SCOPED_ADMIN_ROLES


def _row_dict(row, columns):
    if row is None:
        return None
    return dict(row) if hasattr(row, "keys") else dict(zip(columns, row))


def _student_access(conn, person_id):
    role = str(getattr(g, "user_role", "") or "").lower()
    if role in ADMIN_ROLES:
        return True
    if role in SCOPED_ADMIN_ROLES:
        return branch_admin_can_access_student(
            conn, g.vendor_id, g.username, person_id, role,
        )
    return False


def _sample_image(reference, person_id):
    value = str(reference or "").strip()
    if value.startswith("s3://"):
        return presigned_url_for_key(value)
    if value:
        return compact_image_data_url(value, max_size=220, quality=60)
    # Legacy embeddings did not retain their source crop. Showing the current
    # profile image here would falsely imply that it created this embedding.
    return None


@face_training_bp.route("/face-training/students", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth(roles=CORRECTION_ROLES)
def training_students():
    query = " ".join(str(request.args.get("query") or "").strip().split())[:120].lower()
    status = str(request.args.get("status") or "all").strip().lower()
    if status not in {"all", "trusted", "pending", "flagged", "quarantined", "revoked"}:
        return jsonify({"error": "Invalid face status filter"}), 400

    conn = get_db_connection()
    set_row_factory(conn)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT f.id, f.name, f.display_id, f.custom_data,
                      (SELECT su.role FROM system_users su
                       WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                       ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                       LIMIT 1) AS system_role,
                      COUNT(pe.id) AS sample_count,
                      SUM(CASE WHEN COALESCE(pe.status, 'trusted') = 'trusted' THEN 1 ELSE 0 END) AS trusted_count,
                      SUM(CASE WHEN COALESCE(pe.status, 'trusted') = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                      SUM(CASE WHEN COALESCE(pe.status, 'trusted') IN ('flagged', 'quarantined', 'revoked') THEN 1 ELSE 0 END) AS correction_count
                 FROM faces f
                 LEFT JOIN person_embeddings pe
                   ON pe.vendor_id = f.vendor_id AND pe.person_id = f.id
                WHERE f.vendor_id = ?
                GROUP BY f.id, f.name, f.display_id, f.custom_data
                ORDER BY f.display_id, LOWER(f.name), f.id""",
            (g.vendor_id,),
        )
        vertical = vendor_vertical(cursor, g.vendor_id)
        students = []
        for row in cursor.fetchall() or []:
            item = _row_dict(row, [
                "id", "name", "display_id", "custom_data", "system_role",
                "sample_count", "trusted_count", "pending_count", "correction_count",
            ])
            custom = parse_custom_data(item.pop("custom_data", None))
            if person_type_for(custom, item.pop("system_role", None), vertical) != "student":
                continue
            if not _student_access(conn, item["id"]):
                continue
            searchable = f"{item.get('name') or ''} {item.get('display_id') or ''} {custom.get('student_number') or ''}".lower()
            if query and query not in searchable:
                continue
            if status != "all":
                count_key = {
                    "trusted": "trusted_count", "pending": "pending_count",
                }.get(status, "correction_count")
                if int(item.get(count_key) or 0) == 0:
                    continue
            item["id"] = int(item["id"])
            for key in ("sample_count", "trusted_count", "pending_count", "correction_count"):
                item[key] = int(item.get(key) or 0)
            item["student_number"] = custom.get("student_number") or custom.get("student_id") or ""
            item["image_url"] = f"/api/persons/{item['id']}/image"
            students.append(item)
        response = jsonify({"students": students})
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        return response
    finally:
        conn.close()


@face_training_bp.route("/face-training/students/<int:person_id>/samples", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth(roles=CORRECTION_ROLES)
def training_samples(person_id):
    conn = get_db_connection()
    set_row_factory(conn)
    try:
        if not _student_access(conn, person_id):
            return jsonify({"error": "Student face gallery was not found"}), 404
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name, display_id FROM faces WHERE vendor_id = ? AND id = ?",
            (g.vendor_id, person_id),
        )
        student = _row_dict(cursor.fetchone(), ["id", "name", "display_id"])
        if not student:
            return jsonify({"error": "Student face gallery was not found"}), 404
        cursor.execute(
            """SELECT pe.id AS embedding_id, pe.model_version, pe.quality_score,
                      pe.source AS embedding_source, COALESCE(pe.status, 'trusted') AS embedding_status,
                      pe.confirmed_by AS embedding_confirmed_by, pe.confirmed_at,
                      pe.created_at AS embedding_created_at,
                      fs.id AS sample_id, fs.source_group_id, fs.image_reference,
                      fs.augmentation_manifest, fs.status AS sample_status,
                      fs.correction_reason, fs.created_by, fs.confirmed_by,
                      fs.corrected_by, fs.updated_at
                 FROM person_embeddings pe
                 LEFT JOIN face_training_samples fs
                   ON fs.vendor_id = pe.vendor_id AND fs.embedding_id = pe.id
                WHERE pe.vendor_id = ? AND pe.person_id = ?
                ORDER BY pe.created_at DESC, pe.id DESC""",
            (g.vendor_id, person_id),
        )
        columns = [
            "embedding_id", "model_version", "quality_score", "embedding_source",
            "embedding_status", "embedding_confirmed_by", "confirmed_at", "embedding_created_at",
            "sample_id", "source_group_id", "image_reference", "augmentation_manifest",
            "sample_status", "correction_reason", "created_by", "confirmed_by",
            "corrected_by", "updated_at",
        ]
        samples = []
        for row in cursor.fetchall() or []:
            item = _row_dict(row, columns)
            try:
                manifest = json.loads(item.pop("augmentation_manifest") or "{}")
            except (TypeError, ValueError):
                manifest = {}
            sample_status = item.pop("sample_status")
            embedding_status = item.pop("embedding_status")
            item["status"] = sample_status or embedding_status or "trusted"
            item["source"] = item.pop("embedding_source") or "legacy"
            item["source_group_id"] = item.get("source_group_id") or f"legacy:{item['embedding_id']}"
            item["image_url"] = _sample_image(item.pop("image_reference"), person_id)
            item["augmentation_manifest"] = manifest
            samples.append(item)
        response = jsonify({"student": student, "samples": samples})
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        return response
    finally:
        conn.close()


@face_training_bp.route("/face-training/samples/<int:embedding_id>/correct", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth(roles=CORRECTION_ROLES)
def correct_training_sample(embedding_id):
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "").strip().lower()
    reason = " ".join(str(payload.get("reason") or "").strip().split())[:500]
    if action not in {"trust", "remove", "reassign"}:
        return jsonify({"error": "Action must be trust, remove, or reassign"}), 400
    if not reason:
        return jsonify({"error": "A correction reason is required"}), 400

    conn = get_db_connection()
    set_row_factory(conn)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT pe.id, pe.person_id,
                      COALESCE(pe.status, 'trusted') AS status, pe.source,
                      fs.source_group_id
                 FROM person_embeddings pe
                 LEFT JOIN face_training_samples fs
                   ON fs.vendor_id = pe.vendor_id AND fs.embedding_id = pe.id
                WHERE pe.vendor_id = ? AND pe.id = ?""",
            (g.vendor_id, embedding_id),
        )
        current = _row_dict(cursor.fetchone(), ["id", "person_id", "status", "source", "source_group_id"])
        if not current or not _student_access(conn, current["person_id"]):
            return jsonify({"error": "Training sample was not found"}), 404
        original_status = str(current.get("status") or "trusted")

        target_person_id = current["person_id"]
        new_status = "trusted" if action in {"trust", "reassign"} else "revoked"
        if action == "reassign":
            try:
                target_person_id = int(payload.get("target_person_id"))
            except (TypeError, ValueError):
                return jsonify({"error": "A valid target student is required"}), 400
            if target_person_id == int(current["person_id"]):
                return jsonify({"error": "Select a different target student"}), 400
            if not _student_access(conn, target_person_id):
                return jsonify({"error": "Target student was not found"}), 404

        now = datetime.now(timezone.utc).isoformat()
        group_id = current.get("source_group_id")
        embedding_ids = [embedding_id]
        if group_id:
            cursor.execute(
                "SELECT embedding_id FROM face_training_samples WHERE vendor_id = ? AND source_group_id = ? AND embedding_id IS NOT NULL",
                (g.vendor_id, group_id),
            )
            embedding_ids = sorted({int(row[0]) for row in (cursor.fetchall() or [])} | {embedding_id})
        marks = ",".join("?" for _ in embedding_ids)
        cursor.execute(
            f"UPDATE person_embeddings SET person_id = ?, status = ?, confirmed_by = ?, confirmed_at = ? WHERE vendor_id = ? AND id IN ({marks})",
            (target_person_id, new_status, g.username, now, g.vendor_id, *embedding_ids),
        )
        cursor.execute(
            f"""UPDATE face_training_samples
                   SET original_person_id = COALESCE(original_person_id, person_id),
                       person_id = ?, status = ?, correction_reason = ?,
                       corrected_by = ?, confirmed_by = ?, updated_at = ?
                 WHERE vendor_id = ? AND embedding_id IN ({marks})""",
            (target_person_id, new_status, reason, g.username, g.username, now, g.vendor_id, *embedding_ids),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Could not correct face training sample vendor=%s embedding=%s", g.vendor_id, embedding_id)
        return jsonify({"error": "Could not save the face correction"}), 500
    finally:
        conn.close()

    invalidate_vendor_emb_cache(g.vendor_id)
    try:
        from metric_learning import schedule_retrain
        schedule_retrain(int(g.vendor_id))
    except Exception:
        logger.exception("Could not schedule gallery rebuild after face correction")
    log_audit(
        "face_training_corrected",
        {
            "embedding_ids": embedding_ids,
            "action": action,
            "reason": reason,
            "source_person_id": int(current["person_id"]),
            "target_person_id": int(target_person_id),
        },
        target_vendor_id=g.vendor_id,
        module="face_training",
        before={"person_id": int(current["person_id"]), "status": original_status},
        after={"person_id": int(target_person_id), "status": new_status},
    )
    try:
        from app import socketio
        socketio.emit(
            "face_training_updated",
            {"vendor_id": g.vendor_id, "person_ids": sorted({int(current['person_id']), int(target_person_id)})},
            room=f"vendor_{g.vendor_id}",
        )
    except Exception:
        pass
    return jsonify({
        "success": True,
        "action": action,
        "embedding_ids": embedding_ids,
        "person_id": int(target_person_id),
        "status": new_status,
    })
