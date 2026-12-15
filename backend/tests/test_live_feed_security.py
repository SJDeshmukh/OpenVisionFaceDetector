import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from services import live_feed_policy


SESSION = {
    "id": "session-1",
    "vendor_id": 9,
    "device_id": "kiosk-a",
    "viewer_username": "rector@example.com",
    "viewer_role": "rector",
    "status": "accepted",
    "expires_at": "2099-01-01T00:00:00",
}


def test_live_feed_participants_are_scoped_to_viewer_or_authenticated_device():
    assert live_feed_policy.is_live_session_participant(
        {
            "username": "rector@example.com",
            "role": "rector",
            "vendor_id": 9,
            "platform": "web",
            "device_id": None,
        },
        SESSION,
    )
    assert live_feed_policy.is_live_session_participant(
        {
            "username": "kiosk@example.com",
            "role": "user",
            "vendor_id": 9,
            "platform": "kiosk",
            "device_id": "kiosk-a",
        },
        SESSION,
    )


def test_live_feed_rejects_other_users_devices_and_tenants():
    identities = [
        {"username": "other@example.com", "role": "rector", "vendor_id": 9, "platform": "web"},
        {"username": "kiosk@example.com", "role": "user", "vendor_id": 9, "platform": "kiosk", "device_id": "kiosk-b"},
        {"username": "kiosk@example.com", "role": "user", "vendor_id": 10, "platform": "kiosk", "device_id": "kiosk-a"},
        {"username": "kiosk@example.com", "role": "user", "vendor_id": 9, "platform": "web", "device_id": "kiosk-a"},
    ]
    assert all(not live_feed_policy.is_live_session_participant(identity, SESSION) for identity in identities)


def test_ice_configuration_comes_from_environment_and_is_bounded(monkeypatch):
    monkeypatch.setenv(
        "WEBRTC_ICE_SERVERS_JSON",
        json.dumps([
            {"urls": "turns:turn.example.com:5349", "username": "temporary", "credential": "secret"},
            {"unexpected": "ignored"},
        ]),
    )
    assert live_feed_policy.live_feed_ice_servers() == [
        {"urls": "turns:turn.example.com:5349", "username": "temporary", "credential": "secret"}
    ]


def test_live_feed_duration_is_safely_capped(monkeypatch):
    monkeypatch.setenv("LIVE_FEED_MAX_SECONDS", "99999")
    assert live_feed_policy.live_feed_duration_seconds() == 600
    monkeypatch.setenv("LIVE_FEED_MAX_SECONDS", "1")
    assert live_feed_policy.live_feed_duration_seconds() == 30
