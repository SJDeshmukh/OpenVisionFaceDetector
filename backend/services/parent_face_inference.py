"""Low-memory, server-authoritative parent face verification.

The preprocessing in this module intentionally mirrors the Android
``com.example.faceid.ml`` pipeline.  Browser uploads are transport images only;
all crops, colour conversion, normalization and model decisions happen here.
"""

from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps, UnidentifiedImageError


MAX_UPLOAD_BYTES = int(os.environ.get("PARENT_FACE_MAX_UPLOAD_BYTES", 2_000_000))
MAX_IMAGE_PIXELS = int(os.environ.get("PARENT_FACE_MAX_IMAGE_PIXELS", 2_500_000))
MIN_IMAGE_SIDE = int(os.environ.get("PARENT_FACE_MIN_IMAGE_SIDE", 240))
MAX_CAPTURE_FRAMES = max(7, int(os.environ.get("PARENT_FACE_MAX_CAPTURE_FRAMES", 7)))
LIVENESS_THRESHOLD = float(os.environ.get("PARENT_FACE_LIVENESS_THRESHOLD", 0.78))
MOIRE_THRESHOLD = float(os.environ.get("PARENT_FACE_MOIRE_THRESHOLD", 2.2))
MATCH_THRESHOLD = float(os.environ.get("PARENT_FACE_MATCH_THRESHOLD", 0.62))
TURN_HEAD_DELTA_THRESHOLD = max(
    0.06,
    min(float(os.environ.get("PARENT_FACE_TURN_HEAD_DELTA_THRESHOLD", "0.08")), 0.2),
)
MOVE_CLOSER_RATIO_THRESHOLD = max(
    1.08,
    min(float(os.environ.get("PARENT_FACE_MOVE_CLOSER_RATIO_THRESHOLD", "1.10")), 1.5),
)
MODEL_FAMILY = "mobilefacenet-arcface-v1"
PIPELINE_VERSION = "android-onnx-parent-face-v1"
MODEL_SHA256 = {
    "scrfd_500m.onnx": "5e4447f50245bbd7966bd6c0fa52938c61474a04ec7def48753668a9d8b4ea3a",
    "mobilefacenet_arcface.onnx": "9cc6e4a75f0e2bf0b1aed94578f144d15175f357bdc05e815e5c4a02b319eb4f",
    "minifasnet_v1se.onnx": "a25886a85cdcfa2c4ea23edb71de35f250c17827b4cadd253a972b28c80fdf1e",
    "minifasnet_v2.onnx": "0cbe5caec95c31de9d2ef845cb85407d76aecd1b6a2c0e343f7d35306bfbccb8",
}


class ParentFaceError(ValueError):
    """A safe, user-displayable face capture rejection."""


@dataclass(frozen=True)
class FrameAnalysis:
    embedding: np.ndarray
    live_score: float
    moire_score: float
    yaw_ratio: float
    face_area_ratio: float
    quality: dict | None = None


@dataclass(frozen=True)
class CaptureAnalysis:
    embedding: np.ndarray
    live_score: float
    moire_score: float
    challenge_passed: bool
    quality: dict | None = None


def encode_fid1(embedding: np.ndarray) -> str:
    vector = np.asarray(embedding, dtype=np.float32).reshape(-1)
    if vector.size != 512 or not np.all(np.isfinite(vector)):
        raise ParentFaceError("Invalid face template")
    norm = float(np.linalg.norm(vector))
    if norm < 1e-8:
        raise ParentFaceError("Invalid face template")
    vector = vector / norm
    payload = b"FID1" + struct.pack(">I", vector.size) + vector.astype(">f4").tobytes()
    return base64.b64encode(payload).decode("ascii")


def _model_directory() -> Path:
    configured = os.environ.get("PARENT_FACE_MODEL_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    backend_models = Path(__file__).resolve().parents[1] / "models" / "parent_face"
    if backend_models.is_dir():
        return backend_models
    # Developer checkout fallback. Production images copy these assets into the
    # backend model directory, so the Android source tree is not required there.
    return (
        Path(__file__).resolve().parents[2]
        / "FaceRecognition-Android"
        / "app"
        / "src"
        / "main"
        / "assets"
        / "models"
    )


def decode_capture(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        raw = value
    elif isinstance(value, str):
        encoded = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise ParentFaceError("Captured image is not valid Base64") from exc
    else:
        raise ParentFaceError("Captured image is required")
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise ParentFaceError("Captured image is empty or too large")
    return raw


def canonical_rgb(image_bytes: bytes) -> np.ndarray:
    """Decode, orient and canonicalize an untrusted browser/mobile image."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise ParentFaceError("Use a JPEG, PNG or WebP camera image")
            width, height = source.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise ParentFaceError("Captured image dimensions are not allowed")
            if min(width, height) < MIN_IMAGE_SIDE:
                raise ParentFaceError("Move closer and capture a clearer image")
            oriented = ImageOps.exif_transpose(source)
            rgb = np.asarray(oriented.convert("RGB"), dtype=np.uint8).copy()
    except ParentFaceError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ParentFaceError("Captured image could not be decoded") from exc
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ParentFaceError("Captured image has an unsupported pixel format")
    return rgb


def _nchw(rgb: np.ndarray, mean: float, std: float, *, bgr: bool = False) -> np.ndarray:
    pixels = rgb[:, :, ::-1] if bgr else rgb
    tensor = (pixels.astype(np.float32) - mean) / std
    return np.ascontiguousarray(tensor.transpose(2, 0, 1)[None, ...])


def _softmax(logits: np.ndarray) -> np.ndarray:
    values = np.asarray(logits, dtype=np.float32).reshape(-1)
    shifted = values - float(np.max(values))
    exps = np.exp(shifted)
    return exps / float(np.sum(exps))


def _iou(first: np.ndarray, second: np.ndarray) -> float:
    left = max(float(first[0]), float(second[0]))
    top = max(float(first[1]), float(second[1]))
    right = min(float(first[2]), float(second[2]))
    bottom = min(float(first[3]), float(second[3]))
    intersection = max(0.0, right - left) * max(0.0, bottom - top)
    area_a = max(0.0, float(first[2] - first[0])) * max(0.0, float(first[3] - first[1]))
    area_b = max(0.0, float(second[2] - second[0])) * max(0.0, float(second[3] - second[1]))
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def _safe_crop(rgb: np.ndarray, box: np.ndarray, scale: float) -> np.ndarray:
    height, width = rgb.shape[:2]
    box_width = float(box[2] - box[0])
    box_height = float(box[3] - box[1])
    dx = box_width * (scale - 1.0) / 2.0
    dy = box_height * (scale - 1.0) / 2.0
    # Kotlin Float.toInt truncates toward zero, which differs from floor for a
    # negative expanded coordinate.  ``int`` has the same behavior in Python.
    left = min(max(int(float(box[0]) - dx), 0), width - 1)
    top = min(max(int(float(box[1]) - dy), 0), height - 1)
    right = min(max(int(float(box[2]) + dx), left + 1), width)
    bottom = min(max(int(float(box[3]) + dy), top + 1), height)
    return rgb[top:bottom, left:right].copy()


class ParentFaceInference:
    """Four small ONNX sessions, serialized for a 1 GiB t3.micro host."""

    def __init__(self, model_dir: Path | str | None = None):
        self.model_dir = Path(model_dir) if model_dir else _model_directory()
        required = {
            "detector": "scrfd_500m.onnx",
            "recognizer": "mobilefacenet_arcface.onnx",
            "v1se": "minifasnet_v1se.onnx",
            "v2": "minifasnet_v2.onnx",
        }
        missing = [name for name in required.values() if not (self.model_dir / name).is_file()]
        if missing:
            raise RuntimeError(f"Parent face models are unavailable: {', '.join(missing)}")
        for filename, expected_digest in MODEL_SHA256.items():
            digest = hashlib.sha256((self.model_dir / filename).read_bytes()).hexdigest()
            if digest != expected_digest:
                raise RuntimeError(f"Parent face model checksum mismatch: {filename}")

        options = ort.SessionOptions()
        options.intra_op_num_threads = int(os.environ.get("PARENT_FACE_INTRA_OP_THREADS", "1"))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        providers = ["CPUExecutionProvider"]
        self.detector = ort.InferenceSession(str(self.model_dir / required["detector"]), options, providers=providers)
        self.recognizer = ort.InferenceSession(str(self.model_dir / required["recognizer"]), options, providers=providers)
        self.v1se = ort.InferenceSession(str(self.model_dir / required["v1se"]), options, providers=providers)
        self.v2 = ort.InferenceSession(str(self.model_dir / required["v2"]), options, providers=providers)
        if len(self.detector.get_outputs()) != 9:
            raise RuntimeError("SCRFD model output contract is incompatible")
        if self.recognizer.get_outputs()[0].shape[-1] != 512:
            raise RuntimeError("Face recognition model output contract is incompatible")
        if self.v1se.get_outputs()[0].shape[-1] != 3 or self.v2.get_outputs()[0].shape[-1] != 3:
            raise RuntimeError("Anti-spoof model output contract is incompatible")
        self._lock = threading.RLock()

    @staticmethod
    def letterbox(rgb: np.ndarray, target: int = 640) -> tuple[np.ndarray, float, float, float]:
        height, width = rgb.shape[:2]
        scale = min(target / float(width), target / float(height))
        new_width, new_height = int(width * scale), int(height * scale)
        pad_x = (target - new_width) / 2.0
        pad_y = (target - new_height) / 2.0
        transform = np.array([[scale, 0.0, pad_x], [0.0, scale, pad_y]], dtype=np.float32)
        canvas = cv2.warpAffine(
            rgb,
            transform,
            (target, target),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(114, 114, 114),
        )
        return canvas, scale, pad_x, pad_y

    def detect(self, rgb: np.ndarray, score_threshold: float = 0.5, nms_iou: float = 0.4):
        letterboxed, scale, pad_x, pad_y = self.letterbox(rgb)
        input_name = self.detector.get_inputs()[0].name
        outputs = self.detector.run(None, {input_name: _nchw(letterboxed, 127.5, 128.0)})
        candidates: list[tuple[np.ndarray, np.ndarray, float]] = []
        for index, stride in enumerate((8, 16, 32)):
            scores = np.asarray(outputs[index], dtype=np.float32).reshape(-1)
            bboxes = np.asarray(outputs[3 + index], dtype=np.float32).reshape(-1, 4)
            keypoints = np.asarray(outputs[6 + index], dtype=np.float32).reshape(-1, 10)
            feature_width = 640 // stride
            anchor = 0
            for y in range(640 // stride):
                for x in range(feature_width):
                    for _ in range(2):
                        score = float(scores[anchor])
                        if score >= score_threshold:
                            center_x, center_y = x * float(stride), y * float(stride)
                            distances = bboxes[anchor] * stride
                            box = np.array([
                                center_x - distances[0], center_y - distances[1],
                                center_x + distances[2], center_y + distances[3],
                            ], dtype=np.float32)
                            landmarks = np.empty(10, dtype=np.float32)
                            for point in range(5):
                                landmarks[point * 2] = center_x + keypoints[anchor, point * 2] * stride
                                landmarks[point * 2 + 1] = center_y + keypoints[anchor, point * 2 + 1] * stride
                            candidates.append((box, landmarks, score))
                        anchor += 1

        candidates.sort(key=lambda item: item[2], reverse=True)
        kept: list[tuple[np.ndarray, np.ndarray, float]] = []
        while candidates:
            best = candidates.pop(0)
            kept.append(best)
            candidates = [candidate for candidate in candidates if _iou(best[0], candidate[0]) <= nms_iou]

        mapped = []
        for box, landmarks, score in kept:
            box = box.copy()
            box[[0, 2]] = (box[[0, 2]] - pad_x) / scale
            box[[1, 3]] = (box[[1, 3]] - pad_y) / scale
            landmarks = landmarks.copy()
            landmarks[0::2] = (landmarks[0::2] - pad_x) / scale
            landmarks[1::2] = (landmarks[1::2] - pad_y) / scale
            mapped.append((box, landmarks, score))
        return mapped

    @staticmethod
    def align(rgb: np.ndarray, landmarks: np.ndarray) -> np.ndarray:
        destination = np.array([
            [38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
            [41.5493, 92.3655], [70.7299, 92.2041],
        ], dtype=np.float32)
        source = np.asarray(landmarks, dtype=np.float32).reshape(5, 2)
        source_mean, destination_mean = source.mean(axis=0), destination.mean(axis=0)
        source_centered, destination_centered = source - source_mean, destination - destination_mean
        covariance = destination_centered.T @ source_centered / 5.0
        a = float(covariance[0, 0] + covariance[1, 1])
        b = float(covariance[1, 0] - covariance[0, 1])
        source_variance = float(np.sum(source_centered * source_centered) / 5.0)
        magnitude = math.sqrt(a * a + b * b)
        scale = magnitude / source_variance if source_variance > 1e-6 else 1.0
        angle = math.atan2(b, a)
        cosine, sine = math.cos(angle), math.sin(angle)
        linear = scale * np.array([[cosine, -sine], [sine, cosine]], dtype=np.float32)
        translation = destination_mean - linear @ source_mean
        matrix = np.concatenate([linear, translation[:, None]], axis=1)
        return cv2.warpAffine(rgb, matrix, (112, 112), flags=cv2.INTER_LINEAR)

    def _embedding(self, aligned_rgb: np.ndarray) -> np.ndarray:
        input_name = self.recognizer.get_inputs()[0].name
        raw = self.recognizer.run(None, {input_name: _nchw(aligned_rgb, 127.5, 127.5)})[0]
        vector = np.asarray(raw, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if vector.size != 512 or not np.isfinite(norm) or norm < 1e-8:
            raise ParentFaceError("Face model returned an invalid template")
        return vector / norm

    def _liveness(self, rgb: np.ndarray, box: np.ndarray) -> tuple[float, float]:
        # Match the executable Android mapping: V1SE receives 4x; V2 and the
        # moire detector receive 2.7x.  Some old comments state the reverse.
        crop_4x = cv2.resize(_safe_crop(rgb, box, 4.0), (80, 80), interpolation=cv2.INTER_LINEAR)
        crop_27x_rgb = _safe_crop(rgb, box, 2.7)
        crop_27x = cv2.resize(crop_27x_rgb, (80, 80), interpolation=cv2.INTER_LINEAR)
        score_1 = _softmax(self.v1se.run(None, {self.v1se.get_inputs()[0].name: _nchw(crop_4x, 0.0, 1.0, bgr=True)})[0])
        score_2 = _softmax(self.v2.run(None, {self.v2.get_inputs()[0].name: _nchw(crop_27x, 0.0, 1.0, bgr=True)})[0])
        fused = (score_1 + score_2) / 2.0
        live_score = float(fused[1])
        if int(np.argmax(fused)) != 1:
            live_score = min(live_score, LIVENESS_THRESHOLD - 1e-6)
        return live_score, self._moire_score(crop_27x_rgb)

    @staticmethod
    def _moire_score(rgb: np.ndarray, size: int = 128) -> float:
        resized = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_LINEAR).astype(np.float64)
        gray = 0.299 * resized[:, :, 0] + 0.587 * resized[:, :, 1] + 0.114 * resized[:, :, 2]
        window = np.hanning(size)
        magnitude = np.abs(np.fft.fft2(gray * np.outer(window, window)))
        shifted = np.fft.fftshift(magnitude)
        yy, xx = np.indices((size, size))
        radius = np.rint(np.sqrt((yy - size // 2) ** 2 + (xx - size // 2) ** 2)).astype(np.int32)
        profile = np.zeros(size // 2 + 1, dtype=np.float64)
        for value in range(profile.size):
            samples = shifted[radius == value]
            if samples.size:
                profile[value] = float(np.mean(np.log1p(samples)))
        baseline = np.array([
            np.mean(profile[max(0, i - 7):min(profile.size, i + 8)]) for i in range(profile.size)
        ])
        low, high = int(profile.size * 0.08), int(profile.size * 0.85)
        valid = baseline[low:high + 1] > 1e-6
        if not np.any(valid):
            return 0.0
        excess = (profile[low:high + 1] - baseline[low:high + 1]) / np.maximum(baseline[low:high + 1], 1e-6)
        return float(max(0.0, np.max(excess[valid])))

    @staticmethod
    def face_inside_guide(box: np.ndarray, landmarks: np.ndarray, width: int, height: int) -> bool:
        """Match the centered web oval while allowing a small rendering tolerance."""
        center_x = float(box[0] + box[2]) / 2.0
        center_y = float(box[1] + box[3]) / 2.0
        center_metric = (
            ((center_x - width * 0.5) / max(width * 0.24, 1.0)) ** 2
            + ((center_y - height * 0.5) / max(height * 0.32, 1.0)) ** 2
        )
        points = np.asarray(landmarks, dtype=np.float32).reshape(5, 2)
        point_metrics = (
            ((points[:, 0] - width * 0.5) / max(width * 0.30, 1.0)) ** 2
            + ((points[:, 1] - height * 0.5) / max(height * 0.41, 1.0)) ** 2
        )
        face_boundary = np.array([
            [box[0], center_y], [box[2], center_y],
            [center_x, box[1]], [center_x, box[3]],
        ], dtype=np.float32)
        boundary_metrics = (
            ((face_boundary[:, 0] - width * 0.5) / max(width * 0.30, 1.0)) ** 2
            + ((face_boundary[:, 1] - height * 0.5) / max(height * 0.41, 1.0)) ** 2
        )
        return (
            center_metric <= 1.0
            and bool(np.all(point_metrics <= 1.0))
            and bool(np.all(boundary_metrics <= 1.0))
        )

    def analyze_frame(self, image: str | bytes, *, require_guide: bool = False) -> FrameAnalysis:
        with self._lock:
            rgb = canonical_rgb(decode_capture(image))
            detections = self.detect(rgb)
            if len(detections) != 1:
                if not detections:
                    raise ParentFaceError("No face was detected. Center your face and try again")
                raise ParentFaceError("Only one person may appear during verification")
            box, landmarks, score = detections[0]
            height, width = rgb.shape[:2]
            clipped = np.array([
                np.clip(box[0], 0, width), np.clip(box[1], 0, height),
                np.clip(box[2], 0, width), np.clip(box[3], 0, height),
            ], dtype=np.float32)
            face_width, face_height = float(clipped[2] - clipped[0]), float(clipped[3] - clipped[1])
            if score < 0.5 or min(face_width, face_height) < min(width, height) * 0.12:
                raise ParentFaceError("Move closer and keep your full face inside the guide")
            if require_guide and not self.face_inside_guide(clipped, landmarks, width, height):
                raise ParentFaceError("Center your whole face inside the oval")
            live_score, moire_score = self._liveness(rgb, clipped)
            if live_score < LIVENESS_THRESHOLD:
                raise ParentFaceError("Liveness check failed. Use your live camera and try again")
            if moire_score >= MOIRE_THRESHOLD:
                raise ParentFaceError("A screen replay pattern was detected")
            eye_distance = max(abs(float(landmarks[2] - landmarks[0])), 1.0)
            yaw_ratio = (float(landmarks[4]) - float(landmarks[0] + landmarks[2]) / 2.0) / eye_distance
            area_ratio = (face_width * face_height) / float(width * height)
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            brightness = float(np.mean(gray) / 255.0)
            sharpness_variance = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            # A score of 50 is the minimum accepted boundary; values closer to
            # the capture ideal rise toward 100. This keeps the UI score and
            # the server's sufficient/insufficient decision consistent.
            lighting_score = max(0.0, min(1.0, 1.0 - abs(brightness - 0.52) / 0.72))
            sharpness_score = max(0.0, min(1.0, sharpness_variance / 48.0))
            face_size_score = max(0.0, min(1.0, area_ratio / 0.07))
            pose_score = max(0.0, min(1.0, 1.0 - abs(yaw_ratio) / 0.70))
            overall_score = (
                lighting_score * 0.25
                + sharpness_score * 0.30
                + face_size_score * 0.25
                + pose_score * 0.20
            )
            quality = {
                "overall": round(overall_score, 4),
                "lighting": round(lighting_score, 4),
                "sharpness": round(sharpness_score, 4),
                "face_size": round(face_size_score, 4),
                "pose": round(pose_score, 4),
                "sufficient": bool(
                    0.16 <= brightness <= 0.88
                    and sharpness_variance >= 24.0
                    and area_ratio >= 0.035
                    and abs(yaw_ratio) <= 0.35
                ),
            }
            embedding = self._embedding(self.align(rgb, landmarks))
            return FrameAnalysis(embedding, live_score, moire_score, yaw_ratio, area_ratio, quality)

    def analyze_capture(self, frames: Iterable[str | bytes], challenge_action: str) -> CaptureAnalysis:
        values = list(frames)
        if len(values) < 3 or len(values) > MAX_CAPTURE_FRAMES:
            raise ParentFaceError(f"Exactly 3 to {MAX_CAPTURE_FRAMES} live camera frames are required")
        straight_face_counts = {"straight_face": 7, "straight_face_3": 3}
        required_straight_frames = straight_face_counts.get(challenge_action)
        if required_straight_frames is not None and len(values) != required_straight_frames:
            raise ParentFaceError(f"Exactly {required_straight_frames} valid face frames are required")
        # One inference at a time prevents ONNX/OpenCV from exhausting a t3.micro.
        with self._lock:
            analyses = [self.analyze_frame(frame, require_guide=True) for frame in values]
        first = analyses[0]
        if challenge_action in straight_face_counts:
            challenge_passed = True
        elif challenge_action == "turn_head":
            challenge_passed = (
                max(abs(item.yaw_ratio - first.yaw_ratio) for item in analyses[1:])
                >= TURN_HEAD_DELTA_THRESHOLD
            )
        elif challenge_action == "move_closer":
            challenge_passed = (
                max(item.face_area_ratio for item in analyses[1:])
                >= first.face_area_ratio * MOVE_CLOSER_RATIO_THRESHOLD
            )
        else:
            raise ParentFaceError("Face challenge is invalid")
        if not challenge_passed:
            if challenge_action == "turn_head":
                raise ParentFaceError(
                    "Turn your head farther to one side and hold it there until capture completes"
                )
            raise ParentFaceError(
                "Move closer to the camera and hold that position until capture completes"
            )
        embedding = np.mean([item.embedding for item in analyses], axis=0)
        norm = float(np.linalg.norm(embedding))
        if norm < 1e-8:
            raise ParentFaceError("Unable to create a stable face template")
        embedding = (embedding / norm).astype(np.float32)
        quality_keys = ("lighting", "sharpness", "face_size", "pose", "overall")
        quality = {
            key: round(min(float((item.quality or {}).get(key, 0.0)) for item in analyses), 4)
            for key in quality_keys
        }
        quality["sufficient"] = all(bool((item.quality or {}).get("sufficient")) for item in analyses)
        return CaptureAnalysis(
            embedding=embedding,
            live_score=min(item.live_score for item in analyses),
            moire_score=max(item.moire_score for item in analyses),
            challenge_passed=True,
            quality=quality,
        )


_singleton: ParentFaceInference | None = None
_singleton_lock = threading.Lock()


def get_parent_face_inference() -> ParentFaceInference:
    global _singleton
    if _singleton is None:
        with _singleton_lock:
            if _singleton is None:
                _singleton = ParentFaceInference()
    return _singleton
