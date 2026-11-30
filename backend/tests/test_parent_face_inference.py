import base64
import io
import threading

import numpy as np
import pytest
from PIL import Image

from services.mobile_face_template import decode_face_template, encode_face_template
from services.parent_face_inference import (
    MOVE_CLOSER_RATIO_THRESHOLD,
    TURN_HEAD_DELTA_THRESHOLD,
    FrameAnalysis,
    ParentFaceError,
    ParentFaceInference,
    canonical_rgb,
    decode_capture,
)


def test_fid1_server_encoding_is_android_compatible():
    vector = np.arange(1, 513, dtype=np.float32)
    encoded = encode_face_template(vector)
    decoded, family = decode_face_template(encoded)
    assert family == "mobilefacenet-arcface-v1"
    assert decoded.shape == (512,)
    assert np.isclose(np.linalg.norm(decoded), 1.0)
    assert np.allclose(decoded, vector / np.linalg.norm(vector), atol=1e-6)


def test_browser_data_uri_is_canonicalized_to_rgb():
    image = Image.new("RGB", (320, 240), (12, 34, 56))
    stream = io.BytesIO()
    image.save(stream, format="JPEG", quality=95)
    uri = "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode("ascii")
    rgb = canonical_rgb(decode_capture(uri))
    assert rgb.shape == (240, 320, 3)
    assert np.allclose(rgb[120, 160], [12, 34, 56], atol=3)


def test_scrfd_letterbox_uses_android_dimensions_and_grey_padding():
    rgb = np.full((240, 320, 3), (10, 20, 30), dtype=np.uint8)
    canvas, scale, pad_x, pad_y = ParentFaceInference.letterbox(rgb, 640)
    assert canvas.shape == (640, 640, 3)
    assert scale == 2.0
    assert pad_x == 0.0
    assert pad_y == 80.0
    assert np.array_equal(canvas[0, 0], [114, 114, 114])
    assert np.array_equal(canvas[320, 320], [10, 20, 30])


def _frame_analysis(*, yaw=0.0, area=0.2):
    embedding = np.ones(512, dtype=np.float32)
    embedding /= np.linalg.norm(embedding)
    return FrameAnalysis(
        embedding=embedding,
        live_score=0.95,
        moire_score=0.1,
        yaw_ratio=yaw,
        face_area_ratio=area,
    )


def _capture_engine(analyses):
    engine = object.__new__(ParentFaceInference)
    engine._lock = threading.RLock()
    iterator = iter(analyses)
    engine.analyze_frame = lambda _frame, **_kwargs: next(iterator)
    return engine


def test_seven_similar_straight_frames_are_accepted():
    analyses = [_frame_analysis() for _ in range(7)]

    result = _capture_engine(analyses).analyze_capture(["frame"] * 7, "straight_face")

    assert result.challenge_passed is True


def test_three_similar_approval_frames_are_accepted():
    analyses = [_frame_analysis() for _ in range(3)]

    result = _capture_engine(analyses).analyze_capture(["frame"] * 3, "straight_face_3")

    assert result.challenge_passed is True


def test_approval_challenge_requires_exactly_three_frames():
    analyses = [_frame_analysis() for _ in range(4)]

    with pytest.raises(ParentFaceError, match="Exactly 3 valid face frames"):
        _capture_engine(analyses).analyze_capture(["frame"] * 4, "straight_face_3")


def test_web_guide_requires_the_face_to_be_centered_in_the_oval():
    centered_box = np.array([220, 100, 420, 380], dtype=np.float32)
    centered_landmarks = np.array([
        270, 210, 370, 210, 320, 260, 280, 320, 360, 320,
    ], dtype=np.float32)
    outside_box = centered_box + np.array([250, 0, 250, 0], dtype=np.float32)
    outside_landmarks = centered_landmarks + np.tile([250, 0], 5)
    clipped_box = np.array([80, 30, 560, 450], dtype=np.float32)

    assert ParentFaceInference.face_inside_guide(centered_box, centered_landmarks, 640, 480)
    assert not ParentFaceInference.face_inside_guide(outside_box, outside_landmarks, 640, 480)
    assert not ParentFaceInference.face_inside_guide(clipped_box, centered_landmarks, 640, 480)


def test_five_frame_turn_head_challenge_accepts_guided_movement():
    analyses = [_frame_analysis() for _ in range(5)]
    analyses[3] = _frame_analysis(yaw=TURN_HEAD_DELTA_THRESHOLD * 1.05)

    result = _capture_engine(analyses).analyze_capture(["frame"] * 5, "turn_head")

    assert result.challenge_passed is True


def test_five_frame_move_closer_challenge_accepts_guided_movement():
    analyses = [_frame_analysis() for _ in range(5)]
    analyses[4] = _frame_analysis(area=0.2 * MOVE_CLOSER_RATIO_THRESHOLD * 1.02)

    result = _capture_engine(analyses).analyze_capture(["frame"] * 5, "move_closer")

    assert result.challenge_passed is True


def test_movement_challenge_still_rejects_static_frames():
    analyses = [_frame_analysis() for _ in range(5)]

    with pytest.raises(ParentFaceError, match="Turn your head farther"):
        _capture_engine(analyses).analyze_capture(["frame"] * 5, "turn_head")

    with pytest.raises(ParentFaceError, match="Move closer to the camera"):
        _capture_engine(analyses).analyze_capture(["frame"] * 5, "move_closer")
