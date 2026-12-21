"""SCRFD-34G + AdaFace IR101 WebFace12M bulk face detection and recognition engine."""

from .config import (
    DEFAULT_AMBIGUITY_MARGIN,
    DEFAULT_CONF_THRESHOLD,
    DEFAULT_DETECTOR,
    DEFAULT_NMS_THRESHOLD,
    DEFAULT_RECOGNIZER,
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_SIMILARITY_THRESHOLD_01,
    DEFAULT_TILING,
    EMBEDDING_DIM,
    EMBEDDING_MODEL_VERSION,
    MODEL_CATALOG,
    WEIGHTS_DIR,
)
from .detectors import run_detection
from .image_ops import (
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
from .recognizers import (
    align_crop_for_recognition,
    extract_consistent_enrollment_prototype,
    extract_embedding,
    extract_embeddings_batch,
    extract_gallery_embeddings_from_bgr,
    find_consistent_observation_cluster,
    fuse_consistent_enrollment_embeddings,
)
from .registry import LoadedModel, ModelRegistry, registry


def prewarm_models() -> None:
    """Load SCRFD-34G and AdaFace IR101 into memory."""
    registry.ensure_loaded(DEFAULT_DETECTOR)
    registry.ensure_loaded(DEFAULT_RECOGNIZER)


def unload_models() -> bool:
    """Release all loaded bulk face engine ONNX sessions from memory."""
    return registry.unload_all()


__all__ = [
    "DEFAULT_AMBIGUITY_MARGIN",
    "DEFAULT_CONF_THRESHOLD",
    "DEFAULT_DETECTOR",
    "DEFAULT_NMS_THRESHOLD",
    "DEFAULT_RECOGNIZER",
    "DEFAULT_SIMILARITY_THRESHOLD",
    "DEFAULT_SIMILARITY_THRESHOLD_01",
    "DEFAULT_TILING",
    "EMBEDDING_DIM",
    "EMBEDDING_MODEL_VERSION",
    "LoadedModel",
    "MODEL_CATALOG",
    "ModelRegistry",
    "WEIGHTS_DIR",
    "align_crop_for_recognition",
    "align_face_5pt",
    "compute_face_sharpness",
    "estimate_head_pose_3d",
    "estimate_pose_yaw_ratio",
    "extract_consistent_enrollment_prototype",
    "extract_embedding",
    "extract_embeddings_batch",
    "extract_gallery_embeddings_from_bgr",
    "find_consistent_observation_cluster",
    "fuse_consistent_enrollment_embeddings",
    "generate_enrollment_views",
    "generate_synthetic_views",
    "generate_tiles",
    "l2_normalize",
    "nms_boxes",
    "prewarm_models",
    "registry",
    "run_detection",
    "unload_models",
]
