import os
import base64
import hashlib
from collections import OrderedDict
from io import BytesIO
from threading import Lock
try:
    import boto3
    from botocore.client import Config
except Exception:
    boto3 = None
    Config = None
try:
    from PIL import Image
except Exception:
    Image = None

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:
    pass
from datetime import timedelta

AWS_ACCESS_KEY_ID = os.environ.get("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
S3_BUCKET = os.environ.get("S3_BUCKET")
OBJECT_STORAGE_ENABLED = bool(S3_BUCKET and boto3)
_thumbnail_cache = OrderedDict()
_thumbnail_cache_lock = Lock()
_THUMBNAIL_CACHE_LIMIT = 512

def get_s3():
    if not OBJECT_STORAGE_ENABLED:
        return None
    params = {"region_name": AWS_REGION}
    if AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY:
        params["aws_access_key_id"] = AWS_ACCESS_KEY_ID
        params["aws_secret_access_key"] = AWS_SECRET_ACCESS_KEY
    if Config:
        params["config"] = Config(signature_version="s3v4")
    return boto3.client("s3", **params)

def compress_image(body, format="WEBP", quality=60, max_size=640):
    if Image is None:
        return body
    try:
        img = Image.open(BytesIO(body))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((max_size, max_size))
        buf = BytesIO()
        # WebP is generally much smaller than JPEG
        img.save(buf, format=format, quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:
        return body

def compact_image_data_url(value, max_size=128, quality=50):
    """Return a compact WebP data URL for list views without changing storage.

    Remote/object-storage URLs are already efficient to transport and are left
    untouched. Invalid image payloads also fall back to their original value.
    The bounded hash cache avoids recompressing the same stored image on every
    attendance or payroll request without retaining the large source string.
    """
    if not value or not isinstance(value, str):
        return value
    if value.startswith(("http://", "https://", "s3://")):
        return value

    encoded = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception:
        return value

    cache_key = (hashlib.sha256(raw).hexdigest(), int(max_size), int(quality))
    with _thumbnail_cache_lock:
        cached = _thumbnail_cache.get(cache_key)
        if cached is not None:
            _thumbnail_cache.move_to_end(cache_key)
            return cached

    compact = compress_image(raw, format="WEBP", quality=quality, max_size=max_size)
    if compact is raw:
        return value
    result = "data:image/webp;base64," + base64.b64encode(compact).decode("ascii")

    with _thumbnail_cache_lock:
        _thumbnail_cache[cache_key] = result
        _thumbnail_cache.move_to_end(cache_key)
        while len(_thumbnail_cache) > _THUMBNAIL_CACHE_LIMIT:
            _thumbnail_cache.popitem(last=False)
    return result

def upload_base64_image(name, b64_data):
    s3 = get_s3()
    if not s3:
        return None
    
    # Prefer WebP for better compression
    ext = "webp"
    content_type = "image/webp"
    
    key = f"faces/{name}.{ext}"
    data = b64_data.split(",")[-1] if "," in b64_data else b64_data
    body = base64.b64decode(data)
    
    if Image is not None:
        max_size = int(os.environ.get("IMAGE_MAX_SIZE", "640"))
        quality = int(os.environ.get("IMAGE_QUALITY", "60"))
        body = compress_image(body, format="WEBP", quality=quality, max_size=max_size)
    
    s3.put_object(Bucket=S3_BUCKET, Key=key, Body=body, ContentType=content_type, ACL="private")
    return f"s3://{S3_BUCKET}/{key}"

def presigned_url_for_key(s3_url, expires_seconds=3600):
    s3 = get_s3()
    if not s3 or not s3_url or not s3_url.startswith("s3://"):
        return None
    _, _, rest = s3_url.partition("s3://")
    bucket, _, key = rest.partition("/")
    return s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=expires_seconds,
    )


def download_image_bytes(s3_url):
    """Fetch raw image bytes for an ``s3://bucket/key`` object URL."""
    s3 = get_s3()
    if not s3 or not s3_url or not str(s3_url).startswith("s3://"):
        return None
    _, _, rest = str(s3_url).partition("s3://")
    bucket, _, key = rest.partition("/")
    if not bucket or not key:
        return None
    resp = s3.get_object(Bucket=bucket, Key=key)
    body = resp.get("Body")
    return body.read() if body is not None else None
