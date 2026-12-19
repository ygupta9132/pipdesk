"""Shared fixtures.

Runs on in-memory SQLite by default. Set TEST_DATABASE_URL to run the same suite
on MySQL, for example:
    TEST_DATABASE_URL=mysql+pymysql://crm:crm@127.0.0.1:3307/trading_crm_test pytest
"""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.config import TestConfig
from app.extensions import db, socketio


class _Config(TestConfig):
    FERNET_KEY = Fernet.generate_key().decode()


@pytest.fixture
def app():
    app = create_app(_Config)
    with app.app_context():
        db.drop_all()
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def mt5(app):
    """The simulated terminal, with auto-seeding off so each test controls its deals."""
    fake = app.extensions["mt5_client"]
    fake.auto_seed = False
    return fake


@pytest.fixture
def feed(app):
    return app.extensions["market_feed"]


@pytest.fixture
def sio(app):
    """A Socket.IO test client connected to the app."""
    client = socketio.test_client(app)
    assert client.is_connected()
    client.get_received()  # drop the 'connected' greeting
    yield client
    if client.is_connected():
        client.disconnect()


@pytest.fixture
def make_user(client):
    def _make(name="Asha Verma", email="asha@example.com"):
        response = client.post("/api/users", json={"name": name, "email": email})
        assert response.status_code == 201, response.get_json()
        return response.get_json()
    return _make


@pytest.fixture
def make_account(client):
    def _make(user_id, login=5012345, server="Demo-Server", password="s3cret"):
        response = client.post(f"/api/users/{user_id}/broker-accounts",
                               json={"login": login, "password": password, "server": server})
        assert response.status_code == 201, response.get_json()
        return response.get_json()
    return _make


@pytest.fixture
def make_link(client):
    """A copy link. With start=True its first run happens now, so copying has begun."""
    def _make(master_id, slave_id, multiplier="1.00", start=True):
        response = client.post("/api/copy-links", json={
            "master_account_id": master_id, "slave_account_id": slave_id,
            "volume_multiplier": multiplier,
        })
        assert response.status_code == 201, response.get_json()
        link = response.get_json()
        if start:
            run = client.post(f"/api/copy-links/{link['id']}/run")
            assert run.status_code == 200, run.get_json()
        return link
    return _make


def events_named(received: list[dict], name: str) -> list:
    return [event["args"][0] for event in received if event["name"] == name]
