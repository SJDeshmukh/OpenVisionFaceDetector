"""Image tiling, NMS, 5-point face alignment, pose estimation, and vector utilities."""

from typing import Dict, List, Tuple
import cv2
import numpy as np

# Standard ArcFace / AdaFace 112x112 5-point reference landmarks
ARCFACE_DST_PTS = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

# Generic 3D face model points (in mm) corresponding to the 5 SCRFD landmarks:
# [left_eye, right_eye, nose_tip, left_mouth, right_mouth]
MODEL_3D_5PT = np.array(
    [
        [-30.0, 30.0, -30.0],
        [30.0, 30.0, -30.0],
        [0.0, 0.0, 0.0],
        [-25.0, -30.0, -25.0],
        [25.0, -30.0, -25.0],
    ],
    dtype=np.float64,
)


def generate_tiles(
    image: np.ndarray,
    grid_size: int = 1,
    overlap: float = 0.20,
    include_full: bool = True,
) -> List[Tuple[np.ndarray, int, int]]:
    """
    Split an image into overlapping tiles (grid_size x grid_size) plus the full image.
    With grid_size=1 (tiling='none'), returns ONLY [(image, 0, 0)] (Full Image Only).
    """
    h, w = image.shape[:2]
    tiles: List[Tuple[np.ndarray, int, int]] = []

    if include_full:
        tiles.append((image, 0, 0))

    if grid_size <= 1:
        return tiles

    tile_w = int(np.ceil(w / (grid_size - (grid_size - 1) * overlap)))
    tile_h = int(np.ceil(h / (grid_size - (grid_size - 1) * overlap)))
    stride_w = max(1, int(tile_w * (1.0 - overlap)))
    stride_h = max(1, int(tile_h * (1.0 - overlap)))

    for row in range(grid_size):
        y1 = min(row * stride_h, max(0, h - tile_h))
        y2 = min(h, y1 + tile_h)
        for col in range(grid_size):
            x1 = min(col * stride_w, max(0, w - tile_w))
            x2 = min(w, x1 + tile_w)
            tiles.append((image[y1:y2, x1:x2], x1, y1))

    return tiles


def nms_boxes(
    boxes: np.ndarray,
    scores: np.ndarray,
    iou_threshold: float = 0.40,
) -> List[int]:
    """
    Standard Non-Maximum Suppression on [x1, y1, x2, y2] boxes with overlap-over-min suppression.
    Returns indices of kept boxes sorted by descending confidence score.
    """
    if len(boxes) == 0:
        return []

    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]

    keep: List[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break

        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])

        inter_w = np.maximum(0.0, xx2 - xx1)
        inter_h = np.maximum(0.0, yy2 - yy1)
        inter = inter_w * inter_h
        union = areas[i] + areas[order[1:]] - inter
        iou = np.where(union > 0, inter / union, 0.0)
        min_area = np.minimum(areas[i], areas[order[1:]])
        io_min = np.where(min_area > 0, inter / min_area, 0.0)

        inds = np.where((iou <= iou_threshold) & (io_min <= 0.65))[0]
        order = order[inds + 1]

    return keep


def align_face_5pt(
    image: np.ndarray,
    landmarks: np.ndarray,
    output_size: int = 112,
) -> np.ndarray:
    """Align a face to 112x112 using 5-point facial landmarks (similarity transform)."""
    src = np.array(landmarks, dtype=np.float32).reshape(5, 2)
    dst = ARCFACE_DST_PTS * (output_size / 112.0)
    tform, _ = cv2.estimateAffinePartial2D(src, dst, method=cv2.LMEDS)
    if tform is None:
        return cv2.resize(image, (output_size, output_size))
    return cv2.warpAffine(image, tform, (output_size, output_size), borderValue=0.0)


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    """L2-normalize a 1D or 2D embedding vector."""
    arr = np.asarray(vec, dtype=np.float32)
    if arr.size == 0:
        return arr
    norm = np.linalg.norm(arr, axis=-1, keepdims=True)
    return (arr / np.maximum(norm, 1e-12)).astype(np.float32)


def compute_face_sharpness(aligned_bgr: np.ndarray) -> float:
    """Compute Laplacian variance sharpness score on a 112x112 aligned face."""
    if aligned_bgr is None or aligned_bgr.size == 0:
        return 0.0
    gray = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 1)


def generate_synthetic_views(aligned_bgr: np.ndarray) -> List[np.ndarray]:
    """
    Generate synthetically augmented views of a 112x112 aligned BGR face
    (horizontal flip, small rotations, yaw perspective warps, blur, brightness/contrast)
    to improve multi-angle and low-resolution re-identification.
    """
    h, w = aligned_bgr.shape[:2]
    views: List[np.ndarray] = [aligned_bgr]

    # 1. Horizontal flip
    views.append(cv2.flip(aligned_bgr, 1))

    # 2. Small in-plane rotations (-12 deg, +12 deg)
    center = (w / 2.0, h / 2.0)
    for angle in (-12.0, 12.0):
        mat = cv2.getRotationMatrix2D(center, angle, 1.0)
        views.append(cv2.warpAffine(aligned_bgr, mat, (w, h), borderMode=cv2.BORDER_REFLECT_101))

    # 3. Synthetic yaw perspective warps (~15 deg left/right turn)
    src_pts = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dx = w * 0.10
    dy = h * 0.06
    dst_left = np.float32([[dx, dy], [w, 0], [w, h], [dx, h - dy]])
    dst_right = np.float32([[0, 0], [w - dx, dy], [w - dx, h - dy], [0, h]])
    for dst in (dst_left, dst_right):
        persp = cv2.getPerspectiveTransform(src_pts, dst)
        views.append(cv2.warpPerspective(aligned_bgr, persp, (w, h), borderMode=cv2.BORDER_REFLECT_101))

    # 4. Slight Gaussian blur + horizontal motion blur (back-row simulation)
    views.append(cv2.GaussianBlur(aligned_bgr, (3, 3), 0.8))
    motion_kernel = np.zeros((5, 5), dtype=np.float32)
    motion_kernel[2, :] = 1.0 / 5.0
    views.append(cv2.filter2D(aligned_bgr, -1, motion_kernel))

    # 5. Brightness / contrast jitter
    darker = np.clip(aligned_bgr.astype(np.float32) * 0.80, 0, 255).astype(np.uint8)
    brighter = np.clip(aligned_bgr.astype(np.float32) * 1.20, 0, 255).astype(np.uint8)
    views.extend([darker, brighter])

    return views


def generate_enrollment_views(aligned_bgr: np.ndarray) -> List[Tuple[str, np.ndarray, float]]:
    """Return conservative ``(name, image, reliability)`` enrollment views."""
    face = cv2.resize(aligned_bgr, (112, 112), interpolation=cv2.INTER_LANCZOS4)
    h, w = face.shape[:2]
    center = (w / 2.0, h / 2.0)
    views: List[Tuple[str, np.ndarray, float]] = [
        ("original", face, 1.0),
        ("horizontal_flip", cv2.flip(face, 1), 0.9),
    ]

    for angle, name in ((-5.0, "rotate_minus_5"), (5.0, "rotate_plus_5")):
        matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(face, matrix, (w, h), borderMode=cv2.BORDER_REFLECT_101)
        views.append((name, rotated, 0.8))

    brighter = cv2.convertScaleAbs(face, alpha=1.15, beta=10)
    darker = np.clip(face.astype(np.float32) * 0.85 - 10.0, 0, 255).astype(np.uint8)
    views.extend([
        ("brighter", brighter, 0.7),
        ("darker", darker, 0.7),
        ("mild_blur", cv2.GaussianBlur(face, (3, 3), 0.6), 0.5),
    ])

    reduced = cv2.resize(face, (64, 64), interpolation=cv2.INTER_AREA)
    restored = cv2.resize(reduced, (112, 112), interpolation=cv2.INTER_LINEAR)
    views.append(("low_resolution", restored, 0.5))
    return views


def estimate_pose_yaw_ratio(landmarks_5pt) -> float:
    """
    Estimate normalized horizontal yaw ratio in [0.0, 1.0] from 5 SCRFD keypoints:
    [left_eye, right_eye, nose_tip, left_mouth, right_mouth].
    Scaled to match the legacy outer-eye-corner asymmetry range (~0.0 frontal, >0.45 extreme).
    """
    try:
        pts = np.asarray(landmarks_5pt, dtype=np.float32).reshape(5, 2)
        left_eye_x = float(pts[0, 0])
        right_eye_x = float(pts[1, 0])
        nose_x = float(pts[2, 0])
        eye_center_span = abs(right_eye_x - left_eye_x)
        if eye_center_span < 1.0:
            return 0.0
        eye_center_x = (left_eye_x + right_eye_x) / 2.0
        outer_eye_span = eye_center_span * 1.35
        return float(min(1.0, abs(nose_x - eye_center_x) / outer_eye_span))
    except Exception:
        return 0.0


def estimate_head_pose_3d(landmarks: List[List[float]], image_shape: Tuple[int, ...]) -> Dict[str, object]:
    """
    Estimate 3D head pose (yaw, pitch, roll in degrees) from 5-point facial landmarks
    using cv2.solvePnP (~0.1 ms overhead).
    """
    h, w = image_shape[:2]
    focal_length = float(w)
    camera_matrix = np.array(
        [[focal_length, 0.0, w / 2.0], [0.0, focal_length, h / 2.0], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    dist_coeffs = np.zeros((4, 1), dtype=np.float64)
    image_pts = np.array(landmarks, dtype=np.float64).reshape(5, 2)

    try:
        ok, rvec, tvec = cv2.solvePnP(
            MODEL_3D_5PT,
            image_pts,
            camera_matrix,
            dist_coeffs,
            flags=cv2.SOLVEPNP_SQPNP,
        )
    except cv2.error:
        return {"yaw": 0.0, "pitch": 0.0, "roll": 0.0}
    if not ok:
        return {"yaw": 0.0, "pitch": 0.0, "roll": 0.0}

    rmat, _ = cv2.Rodrigues(rvec)
    angles, _, _, _, _, _ = cv2.RQDecomp3x3(rmat)
    pitch, yaw, roll = [float(a) for a in angles]
    if pitch > 90.0:
        pitch -= 180.0
    elif pitch < -90.0:
        pitch += 180.0
    pitch, yaw, roll = round(pitch, 1), round(yaw, 1), round(roll, 1)

    axis_pts = np.float32([[45, 0, 0], [0, 45, 0], [0, 0, 45]])
    proj, _ = cv2.projectPoints(axis_pts, rvec, tvec, camera_matrix, dist_coeffs)
    nose = image_pts[2]
    return {
        "yaw": yaw,
        "pitch": pitch,
        "roll": roll,
        "axes": {
            "origin": [round(float(nose[0]), 1), round(float(nose[1]), 1)],
            "x": [round(float(proj[0][0][0]), 1), round(float(proj[0][0][1]), 1)],
            "y": [round(float(proj[1][0][0]), 1), round(float(proj[1][0][1]), 1)],
            "z": [round(float(proj[2][0][0]), 1), round(float(proj[2][0][1]), 1)],
        },
    }
