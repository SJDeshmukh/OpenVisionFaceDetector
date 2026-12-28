"""Private storage and background generation for face profile visualizations."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

from utils import get_db_connection


ARTIFACT_FILES = {
    "2d_sparse": "2d_sparse.jpg",
    "2d_dense": "2d_dense.jpg",
    "three_d": "three_d.jpg",
    "depth": "depth.jpg",
    "pncc": "pncc.jpg",
    "uv_texture": "uv_texture.jpg",
    "pose": "pose.jpg",
    "ply": "face.ply",
    "object": "face.obj",
}
IMAGE_ARTIFACTS = {"2d_sparse", "2d_dense", "three_d", "depth", "pncc", "uv_texture", "pose"}


def storage_root() -> Path:
    default = Path(__file__).resolve().parents[1] / "data" / "face_visualizations"
    root = Path(os.environ.get("FACE_VISUALIZATION_DIR") or default).expanduser().resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def engine_root() -> Path:
    default = Path(__file__).resolve().parents[1] / "third_party" / "3DDFA_V2"
    return Path(os.environ.get("FACE_VISUALIZATION_ENGINE_ROOT") or default).expanduser().resolve()


def artifact_path(vendor_id: int, person_id: int, artifact: str) -> Path:
    filename = ARTIFACT_FILES.get(artifact)
    if not filename:
        raise ValueError("Unsupported visualization artifact")
    root = storage_root()
    candidate = (root / str(int(vendor_id)) / str(int(person_id)) / filename).resolve()
    if root not in candidate.parents:
        raise ValueError("Invalid visualization path")
    return candidate


def remove_visualizations(vendor_id: int, person_id: int) -> None:
    root = storage_root()
    target = (root / str(int(vendor_id)) / str(int(person_id))).resolve()
    if root not in target.parents:
        raise ValueError("Invalid visualization path")
    if target.is_dir():
        shutil.rmtree(target)


def _decode_face_image(value: str) -> bytes:
    value = str(value or "")
    if value.startswith("s3://"):
        from storage import download_image_bytes
        body = download_image_bytes(value)
        if not body:
            raise ValueError("Profile image is unavailable")
        return body
    if value.startswith(("http://", "https://")):
        # Never turn a stored URL into an unrestricted server-side request.
        raise ValueError("Remote profile images must be migrated to private object storage")
    encoded = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
    try:
        body = base64.b64decode(encoded, validate=True)
    except (TypeError, ValueError) as exc:
        raise ValueError("Profile image is invalid") from exc
    if not body or len(body) > int(os.environ.get("FACE_VISUALIZATION_MAX_SOURCE_BYTES", "12582912")):
        raise ValueError("Profile image size is invalid")
    return body


def generate_visualizations(job_id: int, delivery_id: str | None = None) -> dict:
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """SELECT v.id, v.vendor_id, v.person_id, f.face_image, v.status, v.task_id
                 FROM face_visualization_jobs v
                 JOIN faces f ON f.id = v.person_id AND f.vendor_id = v.vendor_id
                WHERE v.id = ?""",
            (int(job_id),),
        )
        row = cursor.fetchone()
        if not row:
            return {"status": "missing"}
        _, vendor_id, person_id, face_image, current_status, claimed_delivery_id = row[:6]
        delivery_id = str(delivery_id or "") or None
        if current_status == "processing" and delivery_id and str(claimed_delivery_id or "") == delivery_id:
            # Same Celery delivery after a worker restart: safely resume it.
            pass
        elif current_status != "queued":
            return {"status": str(current_status or "missing")}
        cursor.execute(
            """UPDATE face_visualization_jobs
                  SET status = 'processing', task_id = COALESCE(task_id, ?),
                      error_message = NULL, updated_at = ?
                WHERE id = ? AND status IN ('queued', 'processing')""",
            (delivery_id, datetime.now(timezone.utc).isoformat(), int(job_id)),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return {"status": "already_claimed"}
        conn.commit()
    finally:
        conn.close()

    try:
        source = _decode_face_image(face_image)
        source_hash = hashlib.sha256(source).hexdigest()
        configured_engine = engine_root()
        if not (configured_engine / "TDDFA_ONNX.py").is_file():
            raise RuntimeError("Face visualization engine is not installed")

        root = storage_root()
        parent = root / str(int(vendor_id))
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        final_dir = parent / str(int(person_id))
        with tempfile.TemporaryDirectory(prefix="face-visual-", dir=str(parent)) as temporary:
            temporary_path = Path(temporary)
            input_path = temporary_path / "source.image"
            input_path.write_bytes(source)
            os.chmod(input_path, 0o600)
            output_path = temporary_path / "artifacts"
            script = Path(__file__).resolve().parents[1] / "scripts" / "generate_face_visualizations.py"
            result = subprocess.run(
                [sys.executable, str(script), "--engine-root", str(configured_engine),
                 "--input", str(input_path), "--output", str(output_path)],
                cwd=str(configured_engine), capture_output=True, text=True, check=False,
                timeout=int(os.environ.get("FACE_VISUALIZATION_TIMEOUT_SECONDS", "300")),
                env={**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "MPLBACKEND": "Agg"},
            )
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "generation failed").strip().splitlines()[-1][:300]
                raise RuntimeError(detail)
            for key, filename in ARTIFACT_FILES.items():
                path = output_path / filename
                if not path.is_file() or path.stat().st_size <= 0:
                    raise RuntimeError(f"Missing {key} output")
            backup = parent / f".{int(person_id)}.previous"
            if backup.exists():
                shutil.rmtree(backup)
            if final_dir.exists():
                final_dir.replace(backup)
            try:
                output_path.replace(final_dir)
            except Exception:
                if backup.exists() and not final_dir.exists():
                    backup.replace(final_dir)
                raise
            if backup.exists():
                shutil.rmtree(backup)

        manifest = {key: filename for key, filename in ARTIFACT_FILES.items()}
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                """UPDATE face_visualization_jobs
                      SET status = 'completed', source_sha256 = ?, artifact_manifest = ?,
                          error_message = NULL, completed_at = ?, updated_at = ?
                    WHERE id = ?""",
                (source_hash, json.dumps(manifest, separators=(",", ":")),
                 datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat(), int(job_id)),
            )
            conn.commit()
        finally:
            conn.close()
        return {"status": "completed", "person_id": int(person_id)}
    except Exception as exc:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE face_visualization_jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                (str(exc)[:500], datetime.now(timezone.utc).isoformat(), int(job_id)),
            )
            conn.commit()
        finally:
            conn.close()
        raise
