from __future__ import annotations
import numpy as np
import cv2
import base64
import time
import sqlite3
import json
import hashlib
from threading import Lock
import os

# Local imports to avoid circular dependencies where needed
# In a real refactor, these caches should probably live here.

from utils import get_db_connection, _VENDOR_EMB_CACHE, _now_ts, USE_FAISS, _faiss, _FAISS_LOCK, LOW_RAM_MODE, decode_image_to_rgb, decode_image_to_bgr
from db_factory import get_table_columns, set_row_factory
from services.person_scope_service import (
    class_scope_for,
    class_scope_matches,
    parse_custom_data,
    person_type_for,
    requested_person_type,
    vendor_vertical,
)
from services.batch_recognition import (
    EMBEDDING_MODEL_VERSION,
    classify_face_decision,
    enforce_unique_predictions,
)
from services.bulk_face_engine import (
    DEFAULT_CONF_THRESHOLD,
    DEFAULT_DETECTOR,
    DEFAULT_NMS_THRESHOLD,
    DEFAULT_RECOGNIZER,
    DEFAULT_SIMILARITY_THRESHOLD_01,
    DEFAULT_TILING,
    align_face_5pt,
    compute_face_sharpness,
    estimate_head_pose_3d,
    estimate_pose_yaw_ratio,
    extract_embeddings_batch,
    extract_gallery_embeddings_from_bgr,
    run_detection,
)

def get_realtime_engine():
    from app import get_realtime_engine as _get
    return _get()

def _align_landmarks_3d(lmks: np.ndarray) -> np.ndarray:
    """
    Remove head pose (yaw/pitch/roll) by rotating the 3D mesh into a
    canonical frontal frame defined by the eye line (X) and the
    orthogonalized nose-bridge→chin vector (Y).
    Handles both 2D (68,2) and 3D (68,3) landmarks by padding 2D→3D.
    Falls back to the original landmarks on degenerate input.
    """
    lmks = np.array(lmks, dtype=np.float32)
    # Pad 2D landmarks to 3D with z=0 so cross product and rotation work
    if lmks.ndim == 2 and lmks.shape[1] == 2:
        lmks = np.column_stack([lmks, np.zeros(len(lmks), dtype=np.float32)])

    if lmks.ndim != 2 or lmks.shape[1] != 3:
        return lmks  # unexpected shape, skip alignment

    le = np.mean(lmks[36:42], axis=0)
    re = np.mean(lmks[42:48], axis=0)

    x_axis = re - le
    x_norm = np.linalg.norm(x_axis)
    if x_norm < 1e-5:
        return lmks
    x_axis /= x_norm

    y_raw = lmks[27] - lmks[8]  # nose bridge → chin
    y_axis = y_raw - np.dot(y_raw, x_axis) * x_axis  # orthogonalize against X
    y_norm = np.linalg.norm(y_axis)
    if y_norm < 1e-5:
        return lmks
    y_axis /= y_norm

    z_axis = np.cross(x_axis, y_axis)
    z_norm = np.linalg.norm(z_axis)
    if z_norm < 1e-5:
        return lmks
    z_axis /= z_norm

    # R columns are face axes in world space; R^T maps face frame → canonical
    R = np.column_stack([x_axis, y_axis, z_axis])
    center = (le + re) / 2.0
    return ((R.T @ (lmks - center).T).T + center).astype(np.float32)


def _extract_structural_vector(lmks):
    # Pose-aligned full-mesh: align to canonical frontal frame first,
    # then 68pts × N coords anchored to nose bridge, scaled by IOD, L2-normalized
    # Output: 204-dim (3D) or 136-dim (2D) depending on input landmark depth
    if lmks is None or len(lmks) != 68:
        return np.array([], dtype=np.float32)
    lmks = np.array(lmks, dtype=np.float32)
    lmks = _align_landmarks_3d(lmks)  # always returns (68, 3) after padding
    anchor = lmks[27]  # nose bridge (after alignment)
    le = np.mean(lmks[36:42], axis=0)
    re = np.mean(lmks[42:48], axis=0)
    iod = float(np.linalg.norm(le - re))
    if iod < 1e-5: iod = 1.0
    mesh_norm = (lmks - anchor) / iod
    v = mesh_norm.flatten().astype(np.float32)
    n = np.linalg.norm(v)
    return (v / n) if n > 1e-6 else v

def _normalize_vec(v: np.ndarray) -> np.ndarray:
    if v is None or v.size == 0:
        return np.zeros((0,), dtype=np.float32)
    v = v.astype(np.float32)
    n = float(np.linalg.norm(v))
    if not np.isfinite(n) or n <= 1e-12:
        return v
    return (v / n).astype(np.float32)

def _decode_data_uri_to_rgb(uri: str):
    try:
        if not uri:
            return None
        if isinstance(uri, str) and uri.startswith('s3://'):
            from storage import download_image_bytes
            raw = download_image_bytes(uri)
            return decode_image_to_rgb(raw) if raw else None
        if uri.startswith('data:'):
            b64 = uri.split(',', 1)[1] if ',' in uri else ''
            raw = base64.b64decode(b64)
        else:
            raw = base64.b64decode(uri)
        return decode_image_to_rgb(raw)
    except Exception:
        return None

def _estimate_pose_yaw(landmarks) -> float:
    """
    Estimates horizontal face turn (yaw proxy) from 2D face landmarks.
    Returns 0.0 (frontal) → 1.0 (full side profile).
    Uses asymmetry of outer-eye-to-nose distances (dlib 68-point layout).
    Robust: returns 0.0 on any error so it never blocks a match.
    """
    try:
        lm = np.asarray(landmarks, dtype=np.float32)
        if lm.ndim != 2 or lm.shape[0] < 46 or lm.shape[1] < 2:
            return 0.0
        left_outer_x  = lm[36, 0]   # outer left-eye corner
        right_outer_x = lm[45, 0]   # outer right-eye corner
        nose_x        = lm[30, 0]   # nose tip
        eye_span = abs(right_outer_x - left_outer_x)
        if eye_span < 1.0:
            return 0.0
        eye_center_x = (left_outer_x + right_outer_x) / 2.0
        return float(min(1.0, abs(nose_x - eye_center_x) / eye_span))
    except Exception:
        return 0.0


def _quality_min_sim(sharpness: float, pose_yaw: float, face_score: float) -> float:
    """
    Minimum rescaled cosine similarity (0->1 scale) required to emit a suggestion
    for AdaFace IR101 WebFace12M.

    Calibrated to C:\\bulk-attendance's Similarity Threshold = 0.35 (raw cosine),
    which maps to (0.35 + 1.0) / 2.0 = 0.675 in [0, 1] scale.
    """
    base = DEFAULT_SIMILARITY_THRESHOLD_01  # 0.675 == raw cosine 0.35

    if pose_yaw > 0.45:
        base += 0.025
    elif pose_yaw > 0.30:
        base += 0.01

    return min(base, 0.92)


def _apply_contrastive_refinement(sims: list, penalty_scale: float = 0.2) -> list:
    """
    Annotate an open-set recognition result without changing model scores.

    Similarity values are used for threshold calibration and auditing, so they
    must remain the raw cosine-derived scores.  Ambiguity is represented by a
    separate top-1/top-2 margin instead of artificially boosting the winner and
    penalising the runner-up.
    """
    from services.batch_recognition import annotate_candidate_margin
    return annotate_candidate_margin(sims)

def _cluster_batch_embeddings(embeddings_map: dict, threshold: float = 0.75) -> list:
    """
    Groups embeddings that belong to the same person within a batch (Intra-batch Clustering).
    embeddings_map: {global_index: embedding_vector}
    Returns: List of {'centroid': vec, 'indices': [global_indices]}
    """
    clusters = []
    for idx, vec in embeddings_map.items():
        v = _normalize_vec(vec)
        if v.size == 0: continue
        
        top_sim = -1.0
        target_cluster = None
        
        for c in clusters:
            sim = (float(np.dot(c['centroid'], v)) + 1.0) / 2.0
            if sim > threshold and sim > top_sim:
                top_sim = sim
                target_cluster = c
        
        if target_cluster:
            target_cluster['indices'].append(idx)
            # Update centroid (moving average)
            target_cluster['centroid'] = _normalize_vec((target_cluster['centroid'] * (len(target_cluster['indices']) - 1) + v))
        else:
            clusters.append({'centroid': v, 'indices': [idx]})
    return clusters

def _ensure_vendor_emb_cache(
    vendor_id: int,
    ttl_sec: int = 300,
    class_year: str | None = None,
    division: str | None = None,
    branch: str | None = None,
    person_type: str | None = None,
    class_id: str | None = None,
    person_ids: list[int] | tuple[int, ...] | set[int] | None = None,
    force_refresh: bool = False,
):
    conn = None
    try:
        class_y = str(class_year or "")
        div = str(division or "")
        br = str(branch or "")
        requested_type_key = str(person_type or "").strip().lower()
        class_id_key = str(class_id or "").strip()
        allowed_person_ids = None
        person_scope_key = ""
        if person_ids is not None:
            allowed_person_ids = set()
            for value in person_ids:
                try:
                    normalized_person_id = int(value)
                except (TypeError, ValueError):
                    continue
                if normalized_person_id > 0:
                    allowed_person_ids.add(normalized_person_id)
            digest_source = ",".join(str(value) for value in sorted(allowed_person_ids))
            person_scope_key = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()[:16]
        key = f"{vendor_id}_{requested_type_key}_{class_id_key}_{class_y}_{div}_{br}_{person_scope_key}"

        conn = get_db_connection()
        set_row_factory(conn)
        c = conn.cursor()

        vertical = vendor_vertical(c, vendor_id) if vendor_id else ""
        wanted_type = requested_person_type(person_type, vertical)
        c.execute("""
            SELECT f.id, f.name, f.face_image, f.department, f.custom_data,
                   (SELECT su.role FROM system_users su
                    WHERE su.person_id = f.id AND su.vendor_id = f.vendor_id
                    ORDER BY CASE WHEN LOWER(su.role) = 'faculty' THEN 0 ELSE 1 END
                    LIMIT 1) AS system_role
            FROM faces f WHERE f.vendor_id = ?
        """, (int(vendor_id or 0),))
        person_metadata = {}
        for metadata_row in c.fetchall() or []:
            if hasattr(metadata_row, "keys"):
                metadata = dict(metadata_row)
            else:
                metadata = {
                    "id": metadata_row[0], "name": metadata_row[1],
                    "face_image": metadata_row[2], "department": metadata_row[3],
                    "custom_data": metadata_row[4], "system_role": metadata_row[5],
                }
            custom = parse_custom_data(metadata.get("custom_data"))
            resolved_type = person_type_for(custom, metadata.get("system_role"), vertical)
            if wanted_type and resolved_type != wanted_type:
                continue
            if allowed_person_ids is not None and int(metadata["id"]) not in allowed_person_ids:
                continue
            if any((class_id, class_year, division, branch)) and not class_scope_matches(
                custom, class_id=class_id, class_year=class_year,
                division=division, branch=branch,
            ):
                continue
            metadata["custom_data"] = custom
            metadata["person_type"] = resolved_type
            metadata["scope"] = class_scope_for(custom)
            person_metadata[int(metadata["id"])] = metadata
        valid_person_ids = set(person_metadata)

        # Fast multi-process staleness check
        try:
            c.execute(
                """SELECT MAX(id), COUNT(id) FROM person_embeddings
                   WHERE vendor_id = ? AND COALESCE(status, 'trusted') = 'trusted'
                     AND model_version = ?""",
                (int(vendor_id or 0), EMBEDDING_MODEL_VERSION),
            )
            sig_row = c.fetchone()
            current_sig = f"{sig_row[0]}_{sig_row[1]}" if sig_row and sig_row[0] is not None else "0_0"
        except Exception:
            try:
                if hasattr(conn, "rollback"):
                    conn.rollback()
            except Exception:
                pass
            current_sig = "0_0"

        ent = _VENDOR_EMB_CACHE.get(key)
        if not force_refresh and ent and ent.get('sig') == current_sig and (_now_ts() - ent.get('ts', 0.0)) < ttl_sec and ent.get('items'):
            return ent

        items = []
        try:
            q = """SELECT person_id, vec, dim, struct_vec, class_year, division, branch, quality_score
                   FROM person_embeddings
                   WHERE vendor_id = ? AND COALESCE(status, 'trusted') = 'trusted'
                     AND model_version = ?"""
            args = [int(vendor_id or 0), EMBEDDING_MODEL_VERSION]

            c.execute(q, args)
            rows_emb = c.fetchall() or []

            id_set = set()
            for r in rows_emb:
                try:
                    pid = int(r['person_id'] if isinstance(r, sqlite3.Row) else r[0])
                    if pid not in valid_person_ids:
                        continue

                    vb = r['vec'] if isinstance(r, sqlite3.Row) else r[1]
                    dim = int(r['dim'] if isinstance(r, sqlite3.Row) else r[2])
                    sb = r['struct_vec'] if isinstance(r, sqlite3.Row) else r[3]
                    class_y = r['class_year'] if isinstance(r, sqlite3.Row) else r[4]
                    div = r['division'] if isinstance(r, sqlite3.Row) else r[5]
                    br = r['branch'] if isinstance(r, sqlite3.Row) else r[6]
                    quality_score = r['quality_score'] if isinstance(r, sqlite3.Row) else r[7]

                    s_vec = None
                    if sb:
                        sd = np.frombuffer(sb, dtype=np.float32).copy()
                        if sd.size > 0:
                            s_vec = _normalize_vec(sd)

                    if vb and dim > 0:
                        v = np.frombuffer(vb, dtype=np.float32)
                        if v.size == dim:
                            v = _normalize_vec(v)
                            meta = person_metadata.get(pid, {})
                            scope = meta.get("scope", {})
                            items.append({
                                'person_id': pid, 'name': meta.get('name', ''),
                                'vec': v, 'struct_vec': s_vec,
                                'class_id': scope.get('class_id', ''),
                                'class_year': scope.get('class_year', class_y),
                                'division': scope.get('division', div),
                                'branch': scope.get('branch', br),
                                'person_type': meta.get('person_type'),
                                'quality_score': quality_score,
                            })
                            id_set.add(pid)
                except Exception:
                    continue
            if id_set:
                pid_list = list(id_set)
                ph = ",".join(["?"] * len(pid_list))
                try:
                    c.execute(f"SELECT id, name FROM faces WHERE id IN ({ph})", pid_list)
                    nmrows = c.fetchall() or []
                    nmap = {}
                    for nr in nmrows:
                        nid = int(nr['id'] if isinstance(nr, sqlite3.Row) else nr[0])
                        nmap[nid] = nr['name'] if isinstance(nr, sqlite3.Row) else nr[1]
                    for it in items:
                        if it['person_id'] in nmap:
                            it['name'] = nmap[it['person_id']]
                except Exception:
                    if hasattr(conn, "rollback"):
                        try: conn.rollback()
                        except Exception: pass
        except Exception:
            if hasattr(conn, "rollback"):
                try: conn.rollback()
                except Exception: pass

        # Check if face_image column exists
        cols = get_table_columns(conn, "faces")
        has_face_img = 'face_image' in cols
        # Build set of person_ids that already have pre-computed embeddings
        emb_pid_set = set(it['person_id'] for it in items)
        rows = []
        # Load people from faces table if face_image column exists, skipping those with pre-computed embeddings
        if has_face_img:
            base_query = "SELECT id, name, face_image, department, custom_data FROM faces"
            params = []
            where = []
            if vendor_id:
                where.append("vendor_id = ?"); params.append(vendor_id)
            if where:
                base_query += " WHERE " + " AND ".join(where)
            c.execute(base_query, params)
            rows = c.fetchall() or []

        # Close DB connection before running ONNX gallery fallback extraction
        try:
            conn.close()
        except Exception:
            pass
        conn = None

        if has_face_img and rows:
            for r in rows:
                try:
                    pid = int(r['id'] if isinstance(r, sqlite3.Row) else r[0])
                    if pid not in valid_person_ids:
                        continue
                    if pid in emb_pid_set:
                        continue  # already have pre-computed embedding
                    nm = r['name'] if isinstance(r, sqlite3.Row) else r[1]
                    uri = r['face_image'] if isinstance(r, sqlite3.Row) else r[2]
                    img_rgb = _decode_data_uri_to_rgb(uri)
                    if img_rgb is None:
                        continue

                    img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
                    gallery_embs = extract_gallery_embeddings_from_bgr(
                        img_bgr,
                        use_synthetic=True,
                        conf_thresh=0.35,
                    )
                    meta = person_metadata.get(pid, {})
                    scope = meta.get("scope", {})
                    for emb in gallery_embs:
                        emb_n = _normalize_vec(emb)
                        if emb_n.size > 0:
                            items.append({
                                'person_id': int(pid),
                                'name': str(nm),
                                'vec': emb_n,
                                'struct_vec': None,
                                'class_id': scope.get('class_id', ''),
                                'class_year': scope.get('class_year', ''),
                                'division': scope.get('division', ''),
                                'branch': scope.get('branch', ''),
                                'person_type': meta.get('person_type'),
                                'quality_score': None,
                            })
                except Exception:
                    continue

        if LOW_RAM_MODE:
            try:
                max_items = int(os.environ.get("EMB_CACHE_MAX_ITEMS", "10000") or "10000")
            except Exception:
                max_items = 10000
            if len(items) > max_items:
                items = items[:max_items]

        entry = {
            'ts': _now_ts(),
            'sig': current_sig,
            'items': items,
            'dim': (items[0]['vec'].size if items else 0),
        }
        if items and entry['dim'] > 0:
            try:
                entry['matrix'] = np.vstack([it['vec'] for it in items]).astype(np.float32)
            except Exception:
                pass
        if USE_FAISS and items and entry['dim'] > 0:
            try:
                dim = entry['dim']
                xb = entry.get('matrix')
                if xb is None:
                    xb = np.vstack([it['vec'] for it in items]).astype(np.float32)
                index = _faiss.IndexFlatIP(dim)
                if _FAISS_LOCK:
                    with _FAISS_LOCK:
                        index.add(xb)
                else:
                    index.add(xb)
                entry['faiss_index'] = index
                entry['faiss_map'] = [(it['person_id'], it.get('name', '')) for it in items]
            except Exception:
                pass

        # Build raw-space per-person centroids as well for diagnostics / legacy callers.
        if items:
            try:
                from embedding_cluster import build_person_centroids
                _raw_centroids = build_person_centroids(items)
                if _raw_centroids:
                    entry['raw_centroids'] = _raw_centroids
            except Exception:
                pass

        _VENDOR_EMB_CACHE[key] = entry
        return entry
    except Exception as e:
        import traceback
        print(f"[_ensure_vendor_emb_cache] EXCEPTION: {e}", flush=True)
        traceback.print_exc()
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

def _suggest_via_projection(
    vec: np.ndarray,
    proj_W: np.ndarray,
    proj_centroids: dict,
    cache: dict,
    topk: int,
    struct_vec,
    class_year,
    division,
    branch,
) -> list:
    """
    Match a probe embedding against per-person projected centroids.

    Replaces the FAISS/linear-scan path when a trained projection W is
    available.  Each person is represented by a single centroid (mean of all
    their projected augmented embeddings) so matching is O(n_people).

    Similarity is cosine in projected space, rescaled to [0,1] via (s+1)/2.
    Scope filtering and contrastive refinement are identical to the raw path.
    Falls back gracefully (returns []) on any error so the caller can retry
    with the FAISS/linear path.
    """
    from metric_learning import project as _project
    proj_probe = _project(proj_W, vec)   # (PROJ_DIM,), unit-norm

    # One representative item per person (for scope / name / struct_vec lookup)
    person_meta: dict[int, dict] = {}
    for it in cache.get("items", []):
        pid = int(it["person_id"])
        if pid not in person_meta:
            person_meta[pid] = it

    target_year   = str(class_year or "").strip().lower()
    target_div    = str(division   or "").strip().lower()
    target_branch = str(branch     or "").strip().lower()
    scope_active  = bool(target_year or target_div or target_branch)

    raw = []
    for pid, centroid in proj_centroids.items():
        item = person_meta.get(pid)
        if item is None:
            continue

        # ── Scope filter (mirrors existing logic exactly) ────────────────
        if scope_active:
            item_year   = str(item.get("class_year") or "").strip().lower()
            item_div    = str(item.get("division")   or "").strip().lower()
            item_branch = str(item.get("branch")     or "").strip().lower()

            ok = True
            if target_year   and item_year   != target_year:   ok = False
            if target_div    and item_div    != target_div:    ok = False
            if target_branch and item_branch != target_branch: ok = False
            if not ok:
                continue

        # ── Cosine similarity in projected space → [0, 1] ────────────────
        proj_sim = float(np.dot(proj_probe, centroid))      # both unit-norm
        sim      = (proj_sim + 1.0) / 2.0                   # scale to [0, 1]

        # Structural similarity (diagnostic, not used for ranking)
        struct_sim = 0.0
        if struct_vec is not None and item.get("struct_vec") is not None:
            s_u = item["struct_vec"]
            if s_u.size == struct_vec.size > 0:
                struct_sim = float(np.dot(s_u, struct_vec))

        raw.append({
            "person_id":    pid,
            "name":         str(item.get("name", "Unknown")),
            "similarity":   sim,
            "arcface_pure": sim,
            "struct_pure":  struct_sim,
            "perfect_scope": True,
        })

    if not raw:
        return []

    raw.sort(key=lambda x: x["similarity"], reverse=True)

    # Dedup (centroid path already has one entry per person, but keep for safety)
    best: dict[int, dict] = {}
    for e in raw:
        pid = e["person_id"]
        if pid not in best or e["similarity"] > best[pid]["similarity"]:
            best[pid] = e
    deduped = sorted(best.values(), key=lambda x: x["similarity"], reverse=True)[: topk * 2]

    refined = _apply_contrastive_refinement(deduped)

    # Fetch face images and student metadata
    try:
        pids = [int(r["person_id"]) for r in refined]
        if pids:
            conn = get_db_connection()
            c    = conn.cursor()
            ph   = ",".join(["?"] * len(pids))
            c.execute(f"SELECT id, face_image, custom_data FROM faces WHERE id IN ({ph})", pids)
            imap = {int(row[0]): (row[1], row[2]) for row in (c.fetchall() or [])}
            conn.close()
            for r in refined:
                img, custom = imap.get(int(r["person_id"]), (None, None))
                r["face_image"] = img
                if custom:
                    try:
                        cd = json.loads(custom) if isinstance(custom, str) else custom
                        r["student_number"] = cd.get("student_id") or cd.get("student_number")
                    except Exception:
                        pass
    except Exception:
        pass

    return refined


def _suggest_from_cache(vec: np.ndarray, cache: dict, topk: int = 3, struct_vec=None, class_year=None, division=None, branch=None) -> list:
    try:
        v = _normalize_vec(vec)
        if cache is None or not cache.get('items') or v.size == 0:
            return []
        
        # Helper to deduplicate by person_id, keeping highest similarity
        def _dedup(raw, topk):
            best = {}
            for entry in raw:
                pid = entry['person_id']
                if pid not in best or entry['similarity'] > best[pid]['similarity']:
                    best[pid] = entry
            return sorted(best.values(), key=lambda x: x['similarity'], reverse=True)[:topk]

        candidates = []
        target_year = str(class_year or "").strip().lower()
        target_div = str(division or "").strip().lower()
        target_branch = str(branch or "").strip().lower()
        scope_active = bool(target_year or target_div or target_branch)

        # Compare probe against all cached synthetic/registered gallery embeddings
        # and take the best raw cosine per person (matching C:\bulk-attendance's
        # `max(np.dot(embedding, ref) for ref in refs)`), vectorized via matrix dot.
        matrix = cache.get('matrix')
        items_list = cache.get('items') or []
        if matrix is not None and len(matrix) == len(items_list) and matrix.shape[1] == v.size:
            dots = matrix @ v
            for idx, item in enumerate(items_list):
                dot_val = float(dots[idx])
                candidates.append((item, (dot_val + 1.0) / 2.0, dot_val))
        else:
            for it in items_list:
                if it['vec'].size == v.size:
                    dot_val = float(np.dot(it['vec'], v))
                    candidates.append((it, (dot_val + 1.0) / 2.0, dot_val))

        raw = []
        for item, arcface_sim, raw_cos in candidates:
            is_perfect = True
            item_year = str(item.get('class_year') or "").strip().lower()
            item_div = str(item.get('division') or "").strip().lower()
            item_branch = str(item.get('branch') or "").strip().lower()

            if target_year and item_year != target_year: is_perfect = False
            if target_div and item_div != target_div: is_perfect = False
            if target_branch and item_branch != target_branch: is_perfect = False

            if scope_active and not is_perfect:
                continue

            raw.append({
                'person_id': int(item['person_id']),
                'name': str(item.get('name', 'Unknown')),
                'similarity': arcface_sim,
                'raw_cosine': round(float(raw_cos), 4),
                'arcface_pure': arcface_sim,
                'struct_pure': 0.0,
                'perfect_scope': is_perfect,
            })
            
        # Deduplicate and apply contrastive refinement (Separates top candidates)
        deduped = _dedup(raw, topk * 2) 
        refined = _apply_contrastive_refinement(deduped)
        
        # 3. IMAGE & METADATA FETCHING
        img_conn = None
        try:
            pids = [int(r['person_id']) for r in refined]
            if pids:
                img_conn = get_db_connection()
                c = img_conn.cursor()
                ph = ",".join(["?"]*len(pids))
                c.execute(f"SELECT id, face_image, custom_data FROM faces WHERE id IN ({ph})", pids)
                imap = {int(r[0]): (r[1], r[2]) for r in (c.fetchall() or [])}
                for r in refined:
                    img, custom = imap.get(int(r['person_id']), (None, None))
                    r['face_image'] = img
                    if custom:
                        try:
                            cd = json.loads(custom) if isinstance(custom, str) else custom
                            r['student_number'] = cd.get('student_id') or cd.get('student_number')
                        except Exception: pass
        except Exception:
            pass
        finally:
            if img_conn is not None:
                try:
                    img_conn.close()
                except Exception:
                    pass
        
        return refined
    except Exception:
        return []

def _portrait_box_bounds(x1: int, y1: int, x2: int, y2: int, w: int, h: int, scale: float = 3.0, margin: float = 0.5):
    face_w = max(1, x2 - x1)
    face_h = max(1, y2 - y1)
    cx = (x1 + x2) // 2
    target_h = int(face_h * scale)
    target_w = int(target_h * 0.7)
    top = max(0, int(y1 - margin * face_h))
    bottom = min(h, top + target_h)
    left = max(0, cx - target_w // 2)
    right = min(w, left + target_w)
    if right == w:
        left = max(0, w - target_w)
    return int(max(0, left)), int(max(0, top)), int(min(w, right)), int(min(h, bottom))


def _detect_faces_from_bytes(image_bytes: bytes, params: dict, vendor_id):
    try:
        _t0 = time.time()
        bgr = decode_image_to_bgr(image_bytes)
        if bgr is None or bgr.size == 0:
            return [], ''

        conf_thresh = float(params.get('conf_threshold') or DEFAULT_CONF_THRESHOLD)
        nms_thresh = float(params.get('nms_threshold') or DEFAULT_NMS_THRESHOLD)
        tiling = str(params.get('tiling') or DEFAULT_TILING)

        detections = run_detection(
            bgr,
            detector_id=DEFAULT_DETECTOR,
            tiling=tiling,
            conf_thresh=conf_thresh,
            nms_thresh=nms_thresh,
            input_size=(640, 640),
        )
        _t1 = time.time()
        print(
            f"[FACE_SVC] SCRFD-34G ({tiling}) detected {len(detections)} faces in {_t1-_t0:.2f}s",
            flush=True,
        )

        class_year = params.get('class_year')
        division = params.get('division')
        branch = params.get('branch')
        class_id = params.get('class_id')
        candidate_person_ids = params.get('candidate_person_ids')
        person_type = params.get('person_type')
        vcache = _ensure_vendor_emb_cache(
            vendor_id,
            class_year=class_year,
            division=division,
            branch=branch,
            class_id=class_id,
            person_type=person_type,
            person_ids=candidate_person_ids,
        )

        ih, iw = bgr.shape[:2]
        draw = bgr.copy()
        valid_records = []
        aligned_crops = []

        for idx, det in enumerate(detections):
            x1, y1, x2, y2 = det["bbox"]
            bx1 = max(0, int(round(x1)))
            by1 = max(0, int(round(y1)))
            bx2 = min(iw, int(round(x2)))
            by2 = min(ih, int(round(y2)))
            fw = bx2 - bx1
            fh = by2 - by1
            if fw < 4 or fh < 4 or not (0.4 <= (fw / fh) <= 2.5):
                continue

            landmarks_5 = np.array(det["landmarks"], dtype=np.float32).reshape(5, 2)
            aligned_bgr = align_face_5pt(bgr, landmarks_5, output_size=112)
            if aligned_bgr is None or aligned_bgr.size == 0:
                continue

            aligned_crops.append(aligned_bgr)
            valid_records.append((idx, bx1, by1, bx2, by2, float(det["score"]), landmarks_5, aligned_bgr))

        embeddings = extract_embeddings_batch(aligned_crops, recognizer_id=DEFAULT_RECOGNIZER) if aligned_crops else []
        _t2 = time.time()
        print(
            f"[FACE_SVC] AdaFace IR101 batch embedding took {_t2-_t1:.2f}s for {len(aligned_crops)} faces",
            flush=True,
        )

        prepared_faces = []
        for (orig_idx, bx1, by1, bx2, by2, det_score, landmarks_5, aligned_bgr), emb in zip(valid_records, embeddings):
            emb_norm = _normalize_vec(emb)
            sharpness_score = compute_face_sharpness(aligned_bgr)
            pose_3d = estimate_head_pose_3d(landmarks_5.tolist(), bgr.shape)
            pose_yaw = estimate_pose_yaw_ratio(landmarks_5)
            if pose_yaw > 0.55:
                suggestions = []
                min_sim = 1.0
                decision = 'rejected_quality'
            else:
                suggestions = _suggest_from_cache(
                    emb_norm,
                    vcache,
                    topk=3,
                    struct_vec=None,
                    class_year=class_year,
                    division=division,
                    branch=branch,
                )
                min_sim = _quality_min_sim(sharpness_score, pose_yaw, det_score)
                temp_face = {
                    "sharpness": sharpness_score,
                    "pose_yaw": pose_yaw,
                    "suggestions": suggestions,
                }
                decision = classify_face_decision(temp_face, suggestions)

            prepared_faces.append({
                "record": (orig_idx, bx1, by1, bx2, by2, det_score, landmarks_5, aligned_bgr),
                "embedding": emb_norm,
                "sharpness": sharpness_score,
                "pose_3d": pose_3d,
                "pose_yaw": pose_yaw,
                "suggestions": suggestions,
                "min_sim": min_sim,
                "recognition_decision": decision,
                "item_id": "current-image",
            })

        # Resolve duplicate names before drawing the post-processed image.
        # Only the strongest crop for a predicted student receives that name.
        enforce_unique_predictions(prepared_faces)

        face_data = []
        for out_idx, prepared in enumerate(prepared_faces):
            orig_idx, bx1, by1, bx2, by2, det_score, landmarks_5, aligned_bgr = prepared["record"]
            emb_norm = prepared["embedding"]
            sharpness_score = prepared["sharpness"]
            is_blurry = sharpness_score < 60.0
            pose_3d = prepared["pose_3d"]
            pose_yaw = prepared["pose_yaw"]
            suggestions = prepared["suggestions"]
            min_sim = prepared["min_sim"]
            decision = prepared["recognition_decision"]
            emb_vec_b64 = (
                base64.b64encode(emb_norm.astype(np.float32).tobytes()).decode('ascii')
                if emb_norm.size > 0
                else ''
            )

            # Draw restrained status brackets and a compact, neutral result tag.
            # Keep the overview readable in crowded classrooms: status is
            # communicated by a slim accent instead of oversized coloured text.
            box_color = (
                (113, 158, 16) if decision == 'matched'
                else (82, 82, 220) if decision == 'rejected_quality'
                else (22, 143, 234)
            )
            line_width = max(1, iw // 1200)
            corner = max(7, min(bx2 - bx1, by2 - by1) // 5)
            for start, end in (
                ((bx1, by1), (bx1 + corner, by1)), ((bx1, by1), (bx1, by1 + corner)),
                ((bx2, by1), (bx2 - corner, by1)), ((bx2, by1), (bx2, by1 + corner)),
                ((bx1, by2), (bx1 + corner, by2)), ((bx1, by2), (bx1, by2 - corner)),
                ((bx2, by2), (bx2 - corner, by2)), ((bx2, by2), (bx2, by2 - corner)),
            ):
                cv2.line(draw, start, end, box_color, line_width, cv2.LINE_AA)
            top_match = suggestions[0] if suggestions else None
            top_sim = float(top_match.get('similarity') or 0) if top_match else 0.0
            if top_match and (decision == 'matched' or top_sim >= 0.60):
                safe_name = str(top_match.get("name") or "Recognized").encode("ascii", "ignore").decode("ascii")[:24] or "Recognized"
                label = f"{safe_name}  {top_sim * 100:.0f}%"
            else:
                label = "Unknown"
            font_face = cv2.FONT_HERSHEY_DUPLEX
            font_scale = max(0.30, min(0.50, iw / 3200.0))
            text_thickness = 1
            (label_w, label_h), baseline = cv2.getTextSize(
                label, font_face, font_scale, text_thickness,
            )
            pad_x, pad_y = 5, 4
            tag_w = min(iw, label_w + (pad_x * 2) + 3)
            tag_h = label_h + baseline + (pad_y * 2)
            tag_x1 = max(0, min(iw - tag_w, bx1))
            tag_y2 = by1 - 3 if by1 >= tag_h + 3 else min(ih, by1 + tag_h)
            tag_y1 = max(0, tag_y2 - tag_h)
            tag_x2 = min(iw, tag_x1 + tag_w)
            if tag_x2 > tag_x1 and tag_y2 > tag_y1:
                region = draw[tag_y1:tag_y2, tag_x1:tag_x2]
                neutral_tag = np.full_like(region, (24, 30, 40))
                cv2.addWeighted(neutral_tag, 0.82, region, 0.18, 0, region)
                cv2.rectangle(draw, (tag_x1, tag_y1), (tag_x2 - 1, tag_y2 - 1), (71, 85, 105), 1, cv2.LINE_AA)
                cv2.rectangle(draw, (tag_x1, tag_y1), (min(tag_x2 - 1, tag_x1 + 2), tag_y2 - 1), box_color, -1)
                text_y = min(tag_y2 - baseline - pad_y, tag_y1 + pad_y + label_h)
                cv2.putText(
                    draw, label, (tag_x1 + pad_x + 3, text_y), font_face,
                    font_scale, (241, 245, 249), text_thickness, cv2.LINE_AA,
                )
            for lx, ly in landmarks_5:
                cv2.circle(
                    draw, (int(round(lx)), int(round(ly))), max(1, iw // 1000),
                    box_color, -1, cv2.LINE_AA,
                )
            axes = pose_3d.get("axes") if isinstance(pose_3d, dict) else None
            if isinstance(axes, dict):
                ox, oy = int(round(axes["origin"][0])), int(round(axes["origin"][1]))
                axis_w = 1
                axis_alpha = 0.55
                axis_layer = draw.copy()
                cv2.line(axis_layer, (ox, oy), (int(round(axes["x"][0])), int(round(axes["x"][1]))), (82, 82, 220), axis_w, cv2.LINE_AA)
                cv2.line(axis_layer, (ox, oy), (int(round(axes["y"][0])), int(round(axes["y"][1]))), (113, 158, 16), axis_w, cv2.LINE_AA)
                cv2.line(axis_layer, (ox, oy), (int(round(axes["z"][0])), int(round(axes["z"][1]))), (234, 143, 22), axis_w, cv2.LINE_AA)
                cv2.addWeighted(axis_layer, axis_alpha, draw, 1.0 - axis_alpha, 0, draw)

            # Crisp 112x112 aligned face thumbnail (preserved without blur so re-embedding stays accurate)
            ok, buf = cv2.imencode('.jpg', aligned_bgr, [cv2.IMWRITE_JPEG_QUALITY, 92])

            portrait_b64 = None
            try:
                px1, py1, px2, py2 = _portrait_box_bounds(bx1, by1, bx2, by2, iw, ih, scale=3.0, margin=0.5)
                portrait_crop = bgr[py1:py2, px1:px2]
                if portrait_crop.size > 0:
                    okp, bufp = cv2.imencode('.jpg', portrait_crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    if okp:
                        portrait_b64 = f"data:image/jpeg;base64,{base64.b64encode(bufp).decode('ascii')}"
            except Exception:
                portrait_b64 = None

            lmk_thumb_b64 = None
            try:
                pad_lmk = int(max(bx2 - bx1, by2 - by1) * 0.35)
                lx1 = max(0, bx1 - pad_lmk)
                ly1 = max(0, by1 - pad_lmk)
                lx2 = min(iw, bx2 + pad_lmk)
                ly2 = min(ih, by2 + pad_lmk)
                lmk_region = draw[ly1:ly2, lx1:lx2]
                if lmk_region.size > 0:
                    lmk_resized = cv2.resize(lmk_region, (240, 240), interpolation=cv2.INTER_AREA)
                    ok_lmk, buf_lmk = cv2.imencode('.jpg', lmk_resized, [cv2.IMWRITE_JPEG_QUALITY, 88])
                    if ok_lmk:
                        lmk_thumb_b64 = f"data:image/jpeg;base64,{base64.b64encode(buf_lmk).decode('ascii')}"
            except Exception:
                pass

            face_data.append({
                "index": out_idx,
                "box": [bx1, by1, bx2, by2],
                "score": round(det_score, 4),
                "sharpness": sharpness_score,
                "is_blurry": is_blurry,
                "pose_yaw": round(pose_yaw, 3),
                "pose_3d": pose_3d,
                "landmarks_5": [[round(float(px), 2), round(float(py), 2)] for px, py in landmarks_5],
                "landmarks_3d": [],
                "min_sim": round(min_sim, 3),
                "suggestions": suggestions,
                "recognition_decision": decision,
                "duplicate_identity_conflict": bool(prepared.get("duplicate_identity_conflict")),
                "thumbs": {
                    "face": f"data:image/jpeg;base64,{base64.b64encode(buf).decode('ascii')}" if ok else None,
                    "portrait": portrait_b64,
                    "lmk": lmk_thumb_b64,
                },
                "emb_vec": emb_vec_b64,
                "struct_vec": "",
            })

        ok2, ann = cv2.imencode('.jpg', draw, [cv2.IMWRITE_JPEG_QUALITY, 85])
        annotated_b64 = f"data:image/jpeg;base64,{base64.b64encode(ann.tobytes()).decode('ascii')}" if ok2 else ''
        return face_data, annotated_b64
    except Exception:
        import traceback
        traceback.print_exc()
        return [], ''
