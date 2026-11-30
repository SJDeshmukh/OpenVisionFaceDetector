import base64
import io

import numpy as np
from PIL import Image

from services.mobile_face_template import decode_face_template, encode_face_template
from services.parent_face_inference import ParentFaceInference, canonical_rgb, decode_capture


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
