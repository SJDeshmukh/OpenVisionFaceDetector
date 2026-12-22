"""Configuration and model catalog for the SCRFD-34G + AdaFace IR101 bulk face engine."""

import os
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).resolve().parents[2]
WEIGHTS_DIR = Path(
    os.environ.get("BULK_FACE_WEIGHTS_DIR") or (BASE_DIR / "models" / "bulk_face")
)

DEFAULT_DETECTOR = "scrfd_34g"
DEFAULT_TILING = "none"  # Full Image Only
DEFAULT_RECOGNIZER = "adaface_ir101"

DEFAULT_TILE_OVERLAP = 0.20
DEFAULT_CONF_THRESHOLD = 0.45
DEFAULT_NMS_THRESHOLD = 0.40
DEFAULT_SIMILARITY_THRESHOLD = 0.35  # Raw cosine similarity [-1, 1]
DEFAULT_SIMILARITY_THRESHOLD_01 = (DEFAULT_SIMILARITY_THRESHOLD + 1.0) / 2.0  # 0.675 in [0, 1]
# Product safety floor for automatic attendance assignment. Candidates below
# this score remain visible for review but must never be auto-selected.
AUTO_MAP_MIN_SIMILARITY_01 = 0.58
DEFAULT_AMBIGUITY_MARGIN = 0.05  # Raw cosine margin

EMBEDDING_DIM = 512
EMBEDDING_MODEL_VERSION = "adaface-ir101-webface12m-v1"

MODEL_CATALOG: Dict[str, Dict[str, Any]] = {
    "scrfd_34g": {
        "id": "scrfd_34g",
        "name": "SCRFD-34G (34g_gnkps)",
        "type": "detector",
        "description": "Most accurate SCRFD variant (96.17 / 95.19 / 84.88 on easy/medium/hard). Best for back-row & small faces.",
        "filename": "scrfd_34g_gnkps.onnx",
        "hf_repo": "public-data/insightface",
        "hf_filename": "models/buffalo_l/det_10g.onnx",
        "input_size": (640, 640),
    },
    "adaface_ir101": {
        "id": "adaface_ir101",
        "name": "AdaFace IR101 (WebFace12M)",
        "type": "recognizer",
        "description": "Robust on blurry and low-resolution faces (512-d).",
        "filename": "adaface_ir101_webface12m.onnx",
        "hf_repo": "Evn9172/cvlface_adaface_ir101_webface12m_onnx",
        "hf_filename": "adaface_ir101.onnx",
        "embedding_dim": 512,
    },
}
