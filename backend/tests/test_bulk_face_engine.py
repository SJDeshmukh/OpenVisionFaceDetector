import os
import sqlite3
import sys
from pathlib import Path

import cv2
import numpy as np

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.batch_recognition import EMBEDDING_MODEL_VERSION, classify_face_decision
from services.bulk_face_engine.config import (
    DEFAULT_CONF_THRESHOLD,
    DEFAULT_DETECTOR,
    DEFAULT_NMS_THRESHOLD,
    DEFAULT_RECOGNIZER,
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_SIMILARITY_THRESHOLD_01,
    DEFAULT_TILING,
    EMBEDDING_DIM,
)
from services.bulk_face_engine.image_ops import (
    align_face_5pt,
    compute_face_sharpness,
    estimate_head_pose_3d,
    estimate_pose_yaw_ratio,
    generate_enrollment_views,
    generate_synthetic_views,
    generate_tiles,
    l2_normalize,
    nms_boxes,
)
from services.bulk_face_engine.recognizers import (
    _preprocess_recognizer,
    find_consistent_observation_cluster,
    fuse_consistent_enrollment_embeddings,
)
from services.bulk_face_engine.registry import ModelRegistry
from services.model_lifecycle_service import reconcile_loaded_models


def test_engine_defaults_match_specification():
    assert DEFAULT_DETECTOR == "scrfd_34g"
    assert DEFAULT_TILING == "none"
    assert DEFAULT_RECOGNIZER == "adaface_ir101"
    assert DEFAULT_CONF_THRESHOLD == 0.45
    assert DEFAULT_NMS_THRESHOLD == 0.40
    assert DEFAULT_SIMILARITY_THRESHOLD == 0.35
    assert abs(DEFAULT_SIMILARITY_THRESHOLD_01 - 0.675) < 1e-9
    assert EMBEDDING_DIM == 512
    assert EMBEDDING_MODEL_VERSION == "adaface-ir101-webface12m-v1"


def test_full_image_only_tiling_returns_single_tile():
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    tiles = generate_tiles(img, grid_size=1, overlap=0.20, include_full=True)
    assert len(tiles) == 1
    tile, x_off, y_off = tiles[0]
    assert tile.shape == img.shape
    assert (x_off, y_off) == (0, 0)


def test_nms_boxes_respects_iou_threshold():
    boxes = np.array(
        [
            [10.0, 10.0, 110.0, 110.0],
            [15.0, 15.0, 115.0, 115.0],
            [300.0, 300.0, 400.0, 400.0],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.92, 0.75, 0.88], dtype=np.float32)
    keep = nms_boxes(boxes, scores, iou_threshold=DEFAULT_NMS_THRESHOLD)
    assert keep == [0, 2]


def test_adaface_preprocessing_preserves_bgr_and_normalizes():
    # Pure blue pixel in BGR = [255, 0, 0] -> normalized to [+1.0, -1.0, -1.0]
    bgr = np.zeros((112, 112, 3), dtype=np.uint8)
    bgr[:, :, 0] = 255
    blob = _preprocess_recognizer(bgr, is_adaface=True)
    assert blob.shape == (1, 3, 112, 112)
    assert blob.dtype == np.float32
    assert np.isclose(blob[0, 0, 0, 0], 1.0, atol=1e-5)
    assert np.isclose(blob[0, 1, 0, 0], -1.0, atol=1e-5)
    assert np.isclose(blob[0, 2, 0, 0], -1.0, atol=1e-5)


def test_synthetic_views_and_pose_helpers():
    face = np.full((112, 112, 3), 120, dtype=np.uint8)
    views = generate_synthetic_views(face)
    assert len(views) == 10
    assert all(v.shape == (112, 112, 3) for v in views)

    frontal_5pt = np.array(
        [
            [38.3, 51.7],
            [73.5, 51.5],
            [56.0, 71.7],
            [41.5, 92.4],
            [70.7, 92.2],
        ],
        dtype=np.float32,
    )
    yaw_ratio = estimate_pose_yaw_ratio(frontal_5pt)
    assert 0.0 <= yaw_ratio < 0.05

    pose = estimate_head_pose_3d(frontal_5pt.tolist(), (200, 200, 3))
    assert "yaw" in pose and "pitch" in pose and "roll" in pose

    aligned = align_face_5pt(np.zeros((200, 200, 3), dtype=np.uint8), frontal_5pt)
    assert aligned.shape == (112, 112, 3)
    assert compute_face_sharpness(aligned) == 0.0
    assert np.isclose(np.linalg.norm(l2_normalize(np.array([3.0, 4.0], dtype=np.float32))), 1.0)


def test_enrollment_views_are_mild_weighted_and_fixed_size():
    face = np.full((112, 112, 3), 120, dtype=np.uint8)
    views = generate_enrollment_views(face)
    assert [name for name, _, _ in views] == [
        "original", "horizontal_flip", "rotate_minus_5", "rotate_plus_5",
        "brighter", "darker", "mild_blur", "low_resolution",
    ]
    assert [weight for _, _, weight in views] == [1.0, 0.9, 0.8, 0.8, 0.7, 0.7, 0.5, 0.5]
    assert all(image.shape == (112, 112, 3) for _, image, _ in views)


def test_enrollment_fusion_rejects_identity_inconsistent_view():
    original = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    consistent = np.array([0.9, 0.1, 0.0], dtype=np.float32)
    inconsistent = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    prototype, diagnostics = fuse_consistent_enrollment_embeddings(
        [original, consistent, inconsistent],
        [1.0, 0.8, 0.7],
        ["original", "rotate_plus_5", "brighter"],
        min_similarity=0.68,
    )
    assert diagnostics["accepted_views"] == ["original", "rotate_plus_5"]
    assert diagnostics["rejected_views"] == ["brighter"]
    assert np.isclose(np.linalg.norm(prototype), 1.0)
    assert prototype[0] > 0.99


def test_three_independent_consistent_observations_are_required_for_trust():
    base = l2_normalize(np.array([1.0, 0.0, 0.0], dtype=np.float32))
    close_a = l2_normalize(np.array([0.98, 0.08, 0.0], dtype=np.float32))
    close_b = l2_normalize(np.array([0.97, -0.06, 0.0], dtype=np.float32))
    outlier = l2_normalize(np.array([0.0, 1.0, 0.0], dtype=np.float32))
    assert find_consistent_observation_cluster([(1, base), (2, close_a)]) == []
    assert find_consistent_observation_cluster(
        [(1, base), (2, close_a), (3, close_b), (4, outlier)]
    ) == [1, 2, 3]


def test_blurry_adaface_match_above_035_is_not_rejected_for_quality():
    face = {"sharpness": 42.0, "pose_yaw": 0.08}
    suggestions = [{"person_id": 10, "similarity": 0.70, "score_margin": 0.08, "is_ambiguous": False}]
    assert classify_face_decision(face, suggestions) == "matched"

    low_sim_suggestions = [{"person_id": 10, "similarity": 0.65, "score_margin": 0.08, "is_ambiguous": False}]
    assert classify_face_decision(face, low_sim_suggestions) == "unknown"


def test_reconcile_unloads_bulk_onnx_registry_when_feature_disabled(monkeypatch):
    import importlib
    reg_module = importlib.import_module("services.bulk_face_engine.registry")

    fake_registry = ModelRegistry()
    fake_registry._loaded["scrfd_34g"] = object()  # type: ignore[assignment]
    monkeypatch.setattr(reg_module, "registry", fake_registry)

    def disabled_db():
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            """
            CREATE TABLE vendors (id INTEGER PRIMARY KEY, status TEXT);
            CREATE TABLE subscriptions (vendor_id INTEGER, features TEXT);
            INSERT INTO vendors VALUES (1, 'active');
            INSERT INTO subscriptions VALUES (1, '["mobile_app"]');
            """
        )
        return conn

    result = reconcile_loaded_models(connection_factory=disabled_db)
    assert result["bulk_image_attendance_enabled"] is False
    assert result["face_models_unloaded"] is True
    assert not fake_registry.any_loaded()


def test_real_onnx_inference_if_weights_available():
    bulk_weights = Path(r"C:\bulk-attendance\backend\weights")
    if not (bulk_weights / "_hf_cache" / "adaface_ir101.onnx").exists():
        return

    os.environ["BULK_FACE_WEIGHTS_DIR"] = str(bulk_weights)
    from services.bulk_face_engine import (
        extract_embedding,
        extract_gallery_embeddings_from_bgr,
        run_detection,
    )

    audit_dir = BACKEND / "audit_images"
    img_a = cv2.imread(str(audit_dir / "1773122323477_1bb5dbb3_sud1.jpeg"))
    img_b = cv2.imread(str(audit_dir / "1773122416493_f1df9d7e_sudh4.jpeg"))
    img_other = cv2.imread(str(audit_dir / "1773122150163_cbecfe41_student2.png"))
    assert img_a is not None and img_b is not None and img_other is not None

    dets_a = run_detection(img_a, detector_id="scrfd_34g", tiling="none", conf_thresh=0.45, nms_thresh=0.40)
    dets_b = run_detection(img_b, detector_id="scrfd_34g", tiling="none", conf_thresh=0.45, nms_thresh=0.40)
    dets_o = run_detection(img_other, detector_id="scrfd_34g", tiling="none", conf_thresh=0.45, nms_thresh=0.40)
    assert len(dets_a) >= 1 and len(dets_b) >= 1 and len(dets_o) >= 1

    gallery_a = extract_gallery_embeddings_from_bgr(img_a, use_synthetic=True, conf_thresh=0.35)
    assert len(gallery_a) == 10
    assert gallery_a[0].shape == (512,)

    probe_b = extract_embedding(
        align_face_5pt(img_b, np.array(dets_b[0]["landmarks"], dtype=np.float32)),
        recognizer_id="adaface_ir101",
    )
    probe_o = extract_embedding(
        align_face_5pt(img_other, np.array(dets_o[0]["landmarks"], dtype=np.float32)),
        recognizer_id="adaface_ir101",
    )
    same_cos = max(float(np.dot(probe_b, ref)) for ref in gallery_a)
    diff_cos = max(float(np.dot(probe_o, ref)) for ref in gallery_a)
    assert same_cos >= DEFAULT_SIMILARITY_THRESHOLD, f"Expected same person >= 0.35, got {same_cos}"
    assert same_cos > diff_cos, f"Expected same ({same_cos}) > diff ({diff_cos})"


def test_registry_unload_waits_for_active_inference():
    import threading
    import time

    reg = ModelRegistry()
    reg._loaded["scrfd_34g"] = object()  # type: ignore[assignment]
    events = []
    entered = threading.Event()

    def worker():
        with reg.inference_session("scrfd_34g"):
            entered.set()
            events.append("inference_start")
            time.sleep(0.15)
            events.append("inference_end")

    t = threading.Thread(target=worker)
    t.start()
    assert entered.wait(timeout=2.0)
    unloaded = reg.unload_all()
    events.append("unloaded")
    t.join(timeout=2.0)

    assert unloaded is True
    assert not reg.any_loaded()
    assert events == ["inference_start", "inference_end", "unloaded"]
