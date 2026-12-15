"""Pure validation helpers for tenant-scoped live camera sessions."""

import json
import logging
import os

logger = logging.getLogger(__name__)


def row_value(row, key, index=None):
    if row is None:
        return None
    if hasattr(row, "keys"):
        return row[key]
    return row[index]


def live_feed_duration_seconds():
    try:
        return max(30, min(int(os.environ.get("LIVE_FEED_MAX_SECONDS", "120")), 600))
    except (TypeError, ValueError):
        return 120


def live_feed_ice_servers():
    """Return bounded deploy-time ICE configuration without hardcoded secrets."""
    raw = os.environ.get("WEBRTC_ICE_SERVERS_JSON", "")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cleaned = []
                for item in parsed[:5]:
                    if not isinstance(item, dict):
                        continue
                    urls = item.get("urls")
                    if not isinstance(urls, (str, list)):
                        continue
                    safe = {"urls": urls}
                    if isinstance(item.get("username"), str):
                        safe["username"] = item["username"]
                    if isinstance(item.get("credential"), str):
                        safe["credential"] = item["credential"]
                    cleaned.append(safe)
                if cleaned:
                    return cleaned
        except (TypeError, ValueError, json.JSONDecodeError):
            logger.warning("Ignoring invalid WEBRTC_ICE_SERVERS_JSON")
    return [{"urls": "stun:stun.l.google.com:19302"}]


def is_live_session_participant(identity, row):
    if not identity or not row:
        return False
    vendor_id = row_value(row, "vendor_id", 1)
    device_id = str(row_value(row, "device_id", 2) or "")
    viewer_username = str(row_value(row, "viewer_username", 3) or "")
    is_viewer = str(identity.get("username") or "") == viewer_username
    is_device = (
        identity.get("platform") in ("mobile", "kiosk")
        and str(identity.get("device_id") or "") == device_id
    )
    if identity.get("role") == "super_admin":
        return is_viewer
    return str(identity.get("vendor_id")) == str(vendor_id) and (is_viewer or is_device)
