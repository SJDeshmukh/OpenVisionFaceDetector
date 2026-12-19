"""AdaFace IR101 WebFace12M (512-d) face recognition inference & enrollment helpers."""

from typing import List, Optional

import cv2
import numpy as np

from .config import DEFAULT_DETECTOR, DEFAULT_RECOGNIZER, DEFAULT_TILING
from .detectors import run_detection
from .image_ops import align_face_5pt, generate_synthetic_views, l2_normalize
from .registry import LoadedModel, registry


def _preprocess_recognizer(aligned_bgr: np.ndarray, is_adaface: bool = True) -> np.ndarray:
    """
    Preprocess 112x112 aligned face for AdaFace (BGR, (x/255.0 - 0.5)/0.5)
    or ArcFace (RGB, (x - 127.5)/127.5).
    """
    img = cv2.resize(aligned_bgr, (112, 112)).astype(np.float32)
    if not is_adaface:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        img = (img - 127.5) / 127.5
    else:
        img = (img / 255.0 - 0.5) / 0.5
    img = np.transpose(img, (2, 0, 1))[None, ...]  # [1, 3, 112, 112]
    return img.astype(np.float32)


def _extract_single(model: LoadedModel, aligned_bgr: np.ndarray, is_adaface: bool = True) -> np.ndarray:
    blob = _preprocess_recognizer(aligned_bgr, is_adaface=is_adaface)
    out = model.session.run(model.output_names, {model.input_name: blob})[0]
    emb = out.reshape(-1).astype(np.float32)
    return l2_normalize(emb)


def extract_embedding(aligned_bgr: np.ndarray, recognizer_id: str = DEFAULT_RECOGNIZER) -> np.ndarray:
    """Extract L2-normalized 512-d embedding from a 112x112 aligned BGR face."""
    if aligned_bgr is None or aligned_bgr.size == 0:
        return np.zeros((0,), dtype=np.float32)
    with registry.inference_session(recognizer_id) as model:
        return _extract_single(model, aligned_bgr, is_adaface=(recognizer_id == "adaface_ir101"))


def extract_embeddings_batch(
    aligned_list: List[np.ndarray],
    recognizer_id: str = DEFAULT_RECOGNIZER,
) -> List[np.ndarray]:
    """Batch-extract L2-normalized embeddings for N aligned 112x112 BGR faces in one ONNX call."""
    if not aligned_list:
        return []
    if len(aligned_list) == 1:
        return [extract_embedding(aligned_list[0], recognizer_id=recognizer_id)]

    is_ada = recognizer_id == "adaface_ir101"
    blobs = np.concatenate([_preprocess_recognizer(img, is_adaface=is_ada) for img in aligned_list], axis=0)
    with registry.inference_session(recognizer_id) as model:
        embs = model.session.run(model.output_names, {model.input_name: blobs})[0].astype(np.float32)
    normed = l2_normalize(embs)
    return [normed[i] for i in range(len(aligned_list))]


def align_crop_for_recognition(
    image_bgr: np.ndarray,
    landmarks: Optional[np.ndarray] = None,
    conf_thresh: float = 0.35,
) -> np.ndarray:
    """
    Produce a canonical 112x112 aligned BGR crop for AdaFace from either:
    1. Explicit 5-point landmarks,
    2. SCRFD-34G detection on the input image (with reflection-padded retry for tight crops), or
    3. Direct 112x112 resize fallback when the input is already a tight pre-aligned face crop.
    """
    if image_bgr is None or image_bgr.size == 0:
        return image_bgr

    if landmarks is not None:
        pts = np.asarray(landmarks, dtype=np.float32)
        if pts.shape == (5, 2) or pts.size == 10:
            return align_face_5pt(image_bgr, pts.reshape(5, 2), output_size=112)

    detections = run_detection(
        image_bgr,
        detector_id=DEFAULT_DETECTOR,
        tiling=DEFAULT_TILING,
        conf_thresh=conf_thresh,
    )
    if detections:
        best = max(detections, key=lambda d: d["score"])
        return align_face_5pt(image_bgr, np.array(best["landmarks"], dtype=np.float32), output_size=112)

    # Tight pre-cropped thumbnails often have too little border context for SCRFD;
    # pad with reflected border pixels and retry once before falling back.
    h, w = image_bgr.shape[:2]
    pad_y, pad_x = max(16, int(h * 0.4)), max(16, int(w * 0.4))
    padded = cv2.copyMakeBorder(image_bgr, pad_y, pad_y, pad_x, pad_x, borderType=cv2.BORDER_REFLECT_101)
    padded_dets = run_detection(
        padded,
        detector_id=DEFAULT_DETECTOR,
        tiling=DEFAULT_TILING,
        conf_thresh=max(0.25, conf_thresh - 0.10),
    )
    if padded_dets:
        best = max(padded_dets, key=lambda d: d["score"])
        return align_face_5pt(padded, np.array(best["landmarks"], dtype=np.float32), output_size=112)

    return cv2.resize(image_bgr, (112, 112), interpolation=cv2.INTER_LANCZOS4)


def extract_gallery_embeddings_from_bgr(
    image_bgr: np.ndarray,
    *,
    use_synthetic: bool = True,
    conf_thresh: float = 0.35,
    already_aligned: bool = False,
) -> List[np.ndarray]:
    """
    Enroll/extract AdaFace IR101 512-d embeddings from a BGR portrait or aligned crop.
    Uses SCRFD-34G + 5-point alignment + 10 synthetic views matching C:\\bulk-attendance.
    """
    if image_bgr is None or image_bgr.size == 0:
        return []
    if already_aligned:
        aligned = cv2.resize(image_bgr, (112, 112), interpolation=cv2.INTER_LANCZOS4)
    else:
        aligned = align_crop_for_recognition(image_bgr, conf_thresh=conf_thresh)
    views = generate_synthetic_views(aligned) if use_synthetic else [aligned]
    embs = extract_embeddings_batch(views, recognizer_id=DEFAULT_RECOGNIZER)
    return [e for e in embs if e is not None and e.size > 0]
