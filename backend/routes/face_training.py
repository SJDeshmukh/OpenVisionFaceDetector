"""Auditable face-gallery inspection and correction endpoints."""

import json
import logging
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request, send_file

from db_factory import get_db_connection, set_row_factory
from services.academic_access_service import branch_admin_can_access_student
from services.auth_service import require_auth
from services.person_scope_service import parse_custom_data, person_type_for, vendor_vertical
from storage import compact_image_data_url, presigned_url_for_key
from utils import invalidate_vendor_emb_cache, log_audit, require_feature
from services.face_visualization_service import ARTIFACT_FILES, IMAGE_ARTIFACTS, artifact_path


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
            """SELECT pe.id AS embedding_id, pe.quality_score,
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
            "embedding_id", "quality_score", "embedding_source",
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


def _visualization_payload(row, person_id):
    columns = [
        "id", "status", "artifact_manifest", "error_message", "created_at",
        "updated_at", "completed_at",
    ]
    item = _row_dict(row, columns)
    if not item:
        return {"status": "not_generated", "person_id": int(person_id), "artifacts": []}
    status = str(item.get("status") or "queued")
    artifacts = []
    if status == "completed":
        try:
            manifest = json.loads(item.get("artifact_manifest") or "{}")
        except (TypeError, ValueError):
            manifest = {}
        labels = {
            "2d_sparse": "2D Sparse", "2d_dense": "2D Dense", "three_d": "3D",
            "depth": "Depth", "pncc": "PNCC", "uv_texture": "UV Texture",
            "pose": "Pose", "ply": "3D Points", "object": "3D Object",
        }
        for key in ARTIFACT_FILES:
            if manifest.get(key) == ARTIFACT_FILES[key]:
                artifacts.append({
                    "key": key,
                    "label": labels[key],
                    "kind": "image" if key in IMAGE_ARTIFACTS else "model",
                    "url": f"/face-visualizations/{int(person_id)}/artifacts/{key}",
                })
    return {
        "status": status,
        "person_id": int(person_id),
        "artifacts": artifacts,
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "completed_at": item.get("completed_at"),
        "error": "Visual generation failed. You can retry it." if status == "failed" else None,
    }


@face_training_bp.route("/face-visualizations/<int:person_id>", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth(roles=CORRECTION_ROLES)
def face_visualization_status(person_id):
    # This experimental feature is intentionally dormant. Keep historical
    # artifacts intact, but do not expose or restart it until it is reviewed.
    return jsonify({"error": "Visualization is not available"}), 404

    conn = get_db_connection()
    set_row_factory(conn)
    try:
        if not _student_access(conn, person_id):
            return jsonify({"error": "Face profile was not found"}), 404
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM faces WHERE vendor_id = ? AND id = ?", (g.vendor_id, person_id))
        if not cursor.fetchone():
            return jsonify({"error": "Face profile was not found"}), 404
        cursor.execute(
            """SELECT id, status, artifact_manifest, error_message, created_at, updated_at, completed_at
                 FROM face_visualization_jobs WHERE vendor_id = ? AND person_id = ?""",
            (g.vendor_id, person_id),
        )
        response = jsonify(_visualization_payload(cursor.fetchone(), person_id))
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        return response
    finally:
        conn.close()


@face_training_bp.route("/face-visualizations/<int:person_id>/generate", methods=["POST"])
@require_feature("bulk_image_attendance", "classes")
@require_auth(roles=CORRECTION_ROLES)
def queue_face_visualization(person_id):
    # Do not allow direct API callers to enqueue work while the UI and worker
    # are disabled. Returning 404 also avoids advertising a dormant feature.
    return jsonify({"error": "Visualization is not available"}), 404

    from celery_app import celery
    if celery is None:
        return jsonify({"error": "Background processing is unavailable"}), 503

    conn = get_db_connection()
    set_row_factory(conn)
    now = datetime.now(timezone.utc).isoformat()
    try:
        if not _student_access(conn, person_id):
            return jsonify({"error": "Face profile was not found"}), 404
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, face_image FROM faces WHERE vendor_id = ? AND id = ?",
            (g.vendor_id, person_id),
        )
        person = _row_dict(cursor.fetchone(), ["id", "face_image"])
        if not person or not person.get("face_image"):
            return jsonify({"error": "A registered face image is required"}), 422
        cursor.execute(
            """UPDATE face_visualization_jobs
                  SET status = 'queued', requested_by = ?, task_id = NULL,
                      error_message = NULL, updated_at = ?, completed_at = NULL
                WHERE vendor_id = ? AND person_id = ?""",
            (g.username, now, g.vendor_id, person_id),
        )
        if cursor.rowcount == 0:
            cursor.execute(
                """INSERT INTO face_visualization_jobs
                       (vendor_id, person_id, status, requested_by, created_at, updated_at)
                     VALUES (?, ?, 'queued', ?, ?, ?)""",
                (g.vendor_id, person_id, g.username, now, now),
            )
        cursor.execute(
            "SELECT id FROM face_visualization_jobs WHERE vendor_id = ? AND person_id = ?",
            (g.vendor_id, person_id),
        )
        job_row = _row_dict(cursor.fetchone(), ["id"])
        job_id = int(job_row["id"])
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Could not queue face visualization vendor=%s person=%s", g.vendor_id, person_id)
        return jsonify({"error": "Could not queue face visual generation"}), 500
    finally:
        conn.close()

    try:
        task = celery.send_task(
            "tasks.generate_face_visualizations", args=[job_id],
            queue="face_visuals", routing_key="face_visuals",
        )
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE face_visualization_jobs SET task_id = ?, updated_at = ? WHERE id = ? AND vendor_id = ?",
                (str(task.id), datetime.now(timezone.utc).isoformat(), job_id, g.vendor_id),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.exception("Could not dispatch face visualization vendor=%s person=%s", g.vendor_id, person_id)
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE face_visualization_jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ? AND vendor_id = ?",
                ("Background queue dispatch failed", datetime.now(timezone.utc).isoformat(), job_id, g.vendor_id),
            )
            conn.commit()
        finally:
            conn.close()
        return jsonify({"error": "Could not start background face visual generation"}), 503

    log_audit(
        "face_visualization_queued", {"person_id": int(person_id)},
        target_vendor_id=g.vendor_id, module="face_training",
    )
    return jsonify({"status": "queued", "person_id": int(person_id)}), 202


@face_training_bp.route("/face-visualizations/<int:person_id>/artifacts/<artifact>", methods=["GET"])
@require_feature("bulk_image_attendance", "classes")
@require_auth(roles=CORRECTION_ROLES)
def face_visualization_artifact(person_id, artifact):
    return jsonify({"error": "Visualization was not found"}), 404

    if artifact not in ARTIFACT_FILES:
        return jsonify({"error": "Visualization was not found"}), 404
    conn = get_db_connection()
    set_row_factory(conn)
    try:
        if not _student_access(conn, person_id):
            return jsonify({"error": "Visualization was not found"}), 404
        cursor = conn.cursor()
        cursor.execute(
            "SELECT status, artifact_manifest FROM face_visualization_jobs WHERE vendor_id = ? AND person_id = ?",
            (g.vendor_id, person_id),
        )
        row = _row_dict(cursor.fetchone(), ["status", "artifact_manifest"])
        if not row or row.get("status") != "completed":
            return jsonify({"error": "Visualization is not ready"}), 404
        try:
            manifest = json.loads(row.get("artifact_manifest") or "{}")
        except (TypeError, ValueError):
            manifest = {}
        if manifest.get(artifact) != ARTIFACT_FILES[artifact]:
            return jsonify({"error": "Visualization was not found"}), 404
    finally:
        conn.close()
    path = artifact_path(g.vendor_id, person_id, artifact)
    if not path.is_file():
        return jsonify({"error": "Visualization was not found"}), 404
    mimetype = "image/jpeg" if artifact in IMAGE_ARTIFACTS else (
        "text/plain" if artifact == "object" else "application/octet-stream"
    )
    response = send_file(path, mimetype=mimetype, conditional=True, max_age=3600)
    response.headers["Cache-Control"] = "private, max-age=3600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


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
