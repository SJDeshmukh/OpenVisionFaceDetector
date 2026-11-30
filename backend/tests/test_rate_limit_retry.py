import math

from flask import Flask

from middleware import handlers
from routes import auth


def _limited_app():
    app = Flask(__name__)

    @app.get("/limited")
    @handlers.rate_limit(key_func=lambda: "test-parent", limit=2, window=15)
    def limited():
        return {"status": "ok"}

    return app


def test_local_limit_reports_countdown_without_extending_it(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(handlers, "redis_client", None)
    monkeypatch.setattr(handlers.time, "time", lambda: now[0])
    handlers._local_buckets.clear()
    client = _limited_app().test_client()

    assert client.get("/limited").status_code == 200
    assert client.get("/limited").status_code == 200
    blocked = client.get("/limited")
    assert blocked.status_code == 429
    assert blocked.get_json()["retry_after"] == 15
    assert blocked.headers["Retry-After"] == "15"

    now[0] += 5
    still_blocked = client.get("/limited")
    assert still_blocked.get_json()["retry_after"] == 10

    now[0] += 10
    assert client.get("/limited").status_code == 200


class _FakeRedis:
    def __init__(self):
        self.now = 2_000.0
        self.values = {}
        self.expires = {}

    def _remove_expired(self, key):
        if key in self.expires and self.expires[key] <= self.now:
            self.values.pop(key, None)
            self.expires.pop(key, None)

    def incr(self, key):
        self._remove_expired(key)
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    def expire(self, key, seconds):
        self.expires[key] = self.now + seconds
        return True

    def ttl(self, key):
        self._remove_expired(key)
        if key not in self.values:
            return -2
        if key not in self.expires:
            return -1
        return max(0, math.floor(self.expires[key] - self.now))


def test_redis_limit_does_not_refresh_expiry_on_rejected_retry(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr(handlers, "redis_client", fake_redis)
    client = _limited_app().test_client()

    assert client.get("/limited").status_code == 200
    assert client.get("/limited").status_code == 200
    assert client.get("/limited").get_json()["retry_after"] == 15

    fake_redis.now += 5
    assert client.get("/limited").get_json()["retry_after"] == 10
    assert next(iter(fake_redis.expires.values())) == 2_015.0

    fake_redis.now += 9.5
    almost_ready = client.get("/limited")
    assert almost_ready.get_json()["retry_after"] == 1
    assert next(iter(fake_redis.expires.values())) == 2_015.0

    fake_redis.now += 0.5
    assert client.get("/limited").status_code == 200


def test_redis_limiter_does_not_retry_a_failing_handler(monkeypatch):
    fake_redis = _FakeRedis()
    monkeypatch.setattr(handlers, "redis_client", fake_redis)
    app = Flask(__name__)
    app.config["TESTING"] = True
    calls = []

    @app.get("/fails")
    @handlers.rate_limit(limit=2, window=15)
    def fails():
        calls.append("called")
        raise RuntimeError("endpoint failed")

    try:
        app.test_client().get("/fails")
    except RuntimeError:
        pass

    assert calls == ["called"]


def test_parent_login_rate_key_normalizes_and_hashes_student_email():
    app = Flask(__name__)
    headers = {"X-Forwarded-For": "203.0.113.50"}
    with app.test_request_context(
        "/parents/login",
        method="POST",
        json={"student_email": " Student@Example.com "},
        headers=headers,
    ):
        first = auth._parent_login_rate_key()
    with app.test_request_context(
        "/parents/login",
        method="POST",
        json={"student_email": "student@example.com"},
        headers=headers,
    ):
        second = auth._parent_login_rate_key()

    assert first == second
    assert "student@example.com" not in first
    assert first.startswith("parent-login:identity:203.0.113.50:")
