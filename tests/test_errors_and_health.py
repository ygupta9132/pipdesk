from datetime import datetime, timezone

import pytest

from app.utils.timeutil import from_mt5_time, iso


def test_unknown_route_is_json_404(client):
    response = client.get("/api/nope")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "not_found"


def test_wrong_method_is_json_405(client):
    response = client.delete("/api/users")
    assert response.status_code == 405
    assert response.get_json()["error"]["code"] == "method_not_allowed"


def test_unexpected_errors_are_generic_500s(app, client):
    @app.get("/api/_boom")
    def boom():
        raise RuntimeError("secret internals: password=hunter2")

    response = client.get("/api/_boom")
    assert response.status_code == 500
    body = response.get_json()
    assert body == {"error": {"code": "internal_error", "message": "Something went wrong on our side."}}
    assert "hunter2" not in response.get_data(as_text=True)


def test_health_ok(client):
    body = client.get("/api/health").get_json()
    assert body["status"] == "ok" and body["database"] == "ok"
    assert body["mt5"]["mode"] == "mock" and body["mt5"]["connected"] is True


def test_health_degraded_when_the_terminal_is_down(client, mt5):
    mt5.available = False
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.get_json()["status"] == "degraded"


def test_demo_page_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"socket.io" in response.data


def test_live_mode_refuses_to_start_without_an_encryption_key():
    from app import create_app
    from app.config import TestConfig

    class LiveNoKey(TestConfig):
        MT5_MODE = "live"
        FERNET_KEY = None

    with pytest.raises(RuntimeError, match="FERNET_KEY"):
        create_app(LiveNoKey)


def test_the_development_key_is_created_once_and_reused(tmp_path):
    """Regression: a fresh key per process made the CLI unable to read passwords
    saved by the server (and the server unable to read them after a restart)."""
    from cryptography.fernet import Fernet

    from app import _load_or_create_dev_key

    path = tmp_path / "instance" / "fernet.key"
    first = _load_or_create_dev_key(path)
    second = _load_or_create_dev_key(path)          # as a second process would
    assert first == second
    token = Fernet(first.encode()).encrypt(b"s3cret")
    assert Fernet(second.encode()).decrypt(token) == b"s3cret"


def test_bad_settings_are_rejected_at_startup():
    from app import create_app
    from app.config import TestConfig

    class BadBasis(TestConfig):
        COMMISSION_BASIS = "per_hour"

    with pytest.raises(RuntimeError, match="COMMISSION_BASIS"):
        create_app(BadBasis)


def test_mt5_server_time_converts_to_utc():
    server_noon = int(datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc).timestamp())
    assert from_mt5_time(server_noon, 2) == datetime(2026, 12, 18, 10, 0)
    assert from_mt5_time(server_noon, 0) == datetime(2026, 12, 18, 12, 0)


def test_iso_is_utc_with_z():
    assert iso(datetime(2026, 12, 18, 10, 0)) == "2026-12-18T10:00:00Z"
    assert iso(None) is None
