from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_ROOT = REPOSITORY_ROOT / "web-dashboard"

# Product and architecture names must remain server-side. Generic terms such as
# "recognition engine" are intentionally allowed in user-facing explanations.
FORBIDDEN_IDENTIFIERS = (
    "adaface",
    "arcface",
    "blaze_face",
    "blaze face",
    "insightface",
    "mediapipe",
    "mobilefacenet",
    "scrfd",
    "3ddfa",
    "whisper",
)


def _public_text_files():
    for path in (FRONTEND_ROOT / "src").rglob("*"):
        if path.suffix.lower() in {".js", ".jsx", ".ts", ".tsx", ".html"}:
            yield path
    public_root = FRONTEND_ROOT / "public"
    for path in public_root.rglob("*"):
        if "libs" in path.parts:
            continue
        if path.suffix.lower() in {".js", ".jsx", ".ts", ".tsx", ".html"}:
            yield path


def test_frontend_does_not_disclose_engine_identifiers():
    disclosures = []
    for path in _public_text_files():
        content = path.read_text(encoding="utf-8").lower()
        for identifier in FORBIDDEN_IDENTIFIERS:
            if identifier in content:
                disclosures.append(f"{path.relative_to(REPOSITORY_ROOT)}: {identifier}")

    assert not disclosures, "UI contains private engine identifiers:\n" + "\n".join(disclosures)


def test_unused_browser_recognition_worker_is_not_published():
    assert not (FRONTEND_ROOT / "public" / "ai-worker.js").exists()
