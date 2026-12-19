"""SCRFD-34G (34g_gnkps) face detection inference with Full Image Only default and NMS."""

from typing import Any, Dict, List, Tuple

import cv2
import numpy as np

from .config import DEFAULT_CONF_THRESHOLD, DEFAULT_DETECTOR, DEFAULT_NMS_THRESHOLD, DEFAULT_TILING
from .image_ops import generate_tiles, nms_boxes
from .registry import LoadedModel, registry


def _preprocess_detector(image_bgr: np.ndarray, input_size: Tuple[int, int] = (640, 640)) -> Tuple[np.ndarray, float]:
    """Letterbox resize to input_size and normalize for InsightFace/SCRFD ONNX."""
    h, w = image_bgr.shape[:2]
    target_w, target_h = input_size
    scale = min(target_w / max(w, 1), target_h / max(h, 1))
    new_w, new_h = max(1, int(w * scale)), max(1, int(h * scale))
    resized = cv2.resize(image_bgr, (new_w, new_h))

    canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
    canvas[:new_h, :new_w, :] = resized

    blob = cv2.dnn.blobFromImage(
        canvas,
        scalefactor=1.0 / 128.0,
        size=(target_w, target_h),
        mean=(127.5, 127.5, 127.5),
        swapRB=True,
    )
    return blob, scale


def _decode_scrfd_outputs(
    outputs: List[np.ndarray],
    input_size: Tuple[int, int],
    scale: float,
    conf_thresh: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Decode multi-stride SCRFD / InsightFace ONNX outputs into boxes [N,4], scores [N], kps [N,5,2].
    Supports standard 3-stride (8, 16, 32) with 2 anchors per location.
    """
    fmc = 3
    strides = [8, 16, 32]
    num_anchors = 2
    input_w, input_h = input_size

    all_boxes, all_scores, all_kps = [], [], []
    if len(outputs) < 6:
        return np.empty((0, 4), dtype=np.float32), np.empty((0,), dtype=np.float32), np.empty((0, 5, 2), dtype=np.float32)

    has_kps = len(outputs) >= 9
    for idx, stride in enumerate(strides):
        scores = outputs[idx].reshape(-1)
        bbox_preds = outputs[idx + fmc].reshape(-1, 4) * stride
        kps_preds = outputs[idx + fmc * 2].reshape(-1, 10) * stride if has_kps else None

        fm_h = input_h // stride
        fm_w = input_w // stride
        anchor_centers = np.stack(np.mgrid[:fm_h, :fm_w][::-1], axis=-1).astype(np.float32)
        anchor_centers = (anchor_centers * stride).reshape(-1, 2)
        if num_anchors > 1:
            anchor_centers = np.stack([anchor_centers] * num_anchors, axis=1).reshape(-1, 2)

        n = min(len(scores), len(anchor_centers), len(bbox_preds))
        scores = scores[:n]
        anchor_centers = anchor_centers[:n]
        bbox_preds = bbox_preds[:n]

        pos_inds = np.where(scores >= conf_thresh)[0]
        if len(pos_inds) == 0:
            continue

        pos_scores = scores[pos_inds]
        pos_centers = anchor_centers[pos_inds]
        pos_bbox = bbox_preds[pos_inds]

        x1 = (pos_centers[:, 0] - pos_bbox[:, 0]) / scale
        y1 = (pos_centers[:, 1] - pos_bbox[:, 1]) / scale
        x2 = (pos_centers[:, 0] + pos_bbox[:, 2]) / scale
        y2 = (pos_centers[:, 1] + pos_bbox[:, 3]) / scale
        boxes = np.stack([x1, y1, x2, y2], axis=-1)

        if kps_preds is not None:
            pos_kps = kps_preds[:n][pos_inds].reshape(-1, 5, 2)
            kps = (pos_centers[:, None, :] + pos_kps) / scale
        else:
            bw = x2 - x1
            bh = y2 - y1
            kps = np.stack(
                [
                    np.stack([x1 + 0.3 * bw, y1 + 0.35 * bh], axis=-1),
                    np.stack([x1 + 0.7 * bw, y1 + 0.35 * bh], axis=-1),
                    np.stack([x1 + 0.5 * bw, y1 + 0.55 * bh], axis=-1),
                    np.stack([x1 + 0.35 * bw, y1 + 0.75 * bh], axis=-1),
                    np.stack([x1 + 0.65 * bw, y1 + 0.75 * bh], axis=-1),
                ],
                axis=1,
            )

        all_boxes.append(boxes)
        all_scores.append(pos_scores)
        all_kps.append(kps)

    if not all_boxes:
        return np.empty((0, 4), dtype=np.float32), np.empty((0,), dtype=np.float32), np.empty((0, 5, 2), dtype=np.float32)

    return (
        np.concatenate(all_boxes, axis=0),
        np.concatenate(all_scores, axis=0),
        np.concatenate(all_kps, axis=0),
    )


def _detect_single_image(
    model: LoadedModel,
    image_bgr: np.ndarray,
    conf_thresh: float,
    input_size: Tuple[int, int] = (640, 640),
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    blob, scale = _preprocess_detector(image_bgr, input_size=input_size)
    outputs = model.session.run(model.output_names, {model.input_name: blob})
    return _decode_scrfd_outputs(outputs, input_size, scale, conf_thresh)


def run_detection(
    image_bgr: np.ndarray,
    detector_id: str = DEFAULT_DETECTOR,
    tiling: str = DEFAULT_TILING,
    conf_thresh: float = DEFAULT_CONF_THRESHOLD,
    nms_thresh: float = DEFAULT_NMS_THRESHOLD,
    input_size: Tuple[int, int] = (640, 640),
) -> List[Dict[str, Any]]:
    """
    Run face detection using SCRFD-34G (`scrfd_34g`) on Full Image Only (`tiling="none"`).
    Automatically ensures the detector ONNX model is loaded in memory.
    """
    if image_bgr is None or image_bgr.size == 0:
        return []

    grid_size = {"none": 1, "full": 1, "2x2": 2, "3x3": 3}.get(str(tiling or "none").lower(), 1)
    tiles = generate_tiles(image_bgr, grid_size=grid_size, overlap=0.20, include_full=True)

    all_boxes, all_scores, all_kps, all_sources = [], [], [], []
    img_h, img_w = image_bgr.shape[:2]

    with registry.inference_session(detector_id) as model:
        for tile_img, x_off, y_off in tiles:
            boxes, scores, kps = _detect_single_image(
                model, tile_img, conf_thresh=float(conf_thresh), input_size=input_size
            )
            if len(boxes) == 0:
                continue
            boxes[:, [0, 2]] += x_off
            boxes[:, [1, 3]] += y_off
            kps[:, :, 0] += x_off
            kps[:, :, 1] += y_off

            # Clip boxes to image bounds and drop degenerate regions
            boxes[:, 0] = np.clip(boxes[:, 0], 0.0, float(img_w))
            boxes[:, 1] = np.clip(boxes[:, 1], 0.0, float(img_h))
            boxes[:, 2] = np.clip(boxes[:, 2], 0.0, float(img_w))
            boxes[:, 3] = np.clip(boxes[:, 3], 0.0, float(img_h))
            valid = (boxes[:, 2] - boxes[:, 0] >= 4.0) & (boxes[:, 3] - boxes[:, 1] >= 4.0)
            if not np.any(valid):
                continue

            boxes = boxes[valid]
            scores = scores[valid]
            kps = kps[valid]

            all_boxes.append(boxes)
            all_scores.append(scores)
            all_kps.append(kps)
            all_sources.extend([detector_id] * len(boxes))

    if not all_boxes:
        return []

    boxes_cat = np.concatenate(all_boxes, axis=0)
    scores_cat = np.concatenate(all_scores, axis=0)
    kps_cat = np.concatenate(all_kps, axis=0)

    keep = nms_boxes(boxes_cat, scores_cat, iou_threshold=float(nms_thresh))
    results: List[Dict[str, Any]] = []
    for idx in keep:
        results.append(
            {
                "bbox": [round(float(v), 2) for v in boxes_cat[idx]],
                "score": round(float(scores_cat[idx]), 4),
                "landmarks": [[round(float(x), 2), round(float(y), 2)] for x, y in kps_cat[idx]],
                "detector": all_sources[idx],
            }
        )
    return results
