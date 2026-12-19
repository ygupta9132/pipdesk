"""Copy link endpoints, open positions, and the mock-only simulator endpoints."""

import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.config import TestConfig
from app.services.mt5.fake import FakeMt5Client


@pytest.fixture
def accounts(make_user, make_account):
    user = make_user()
    return [make_account(user["id"], login=login)["id"] for login in (8001, 8002, 8003)]


def _create(client, master, slave, **extra):
    return client.post("/api/copy-links",
                       json={"master_account_id": master, "slave_account_id": slave, **extra})


def _error(response):
    return response.get_json()["error"]


# ---------------------------------------------------------------------- create

def test_create_a_copy_link(client, accounts):
    response = _create(client, accounts[0], accounts[1], volume_multiplier=0.5)
    assert response.status_code == 201
    body = response.get_json()
    assert response.headers["Location"].endswith(f"/api/copy-links/{body['id']}")
    assert body["master_account_id"] == accounts[0] and body["slave_account_id"] == accounts[1]
    assert body["volume_multiplier"] == "0.50"
    assert body["is_active"] is True and body["copying_since"] is None


def test_the_multiplier_defaults_to_one(client, accounts):
    assert _create(client, accounts[0], accounts[1]).get_json()["volume_multiplier"] == "1.00"


def test_an_account_cannot_copy_itself(client, accounts):
    response = _create(client, accounts[0], accounts[0])
    assert response.status_code == 422
    assert "different accounts" in _error(response)["details"][0]["message"]


@pytest.mark.parametrize("multiplier", [0, -1, 100.5, 0.123, "abc", True])
def test_a_bad_multiplier_is_rejected(client, accounts, multiplier):
    response = _create(client, accounts[0], accounts[1], volume_multiplier=multiplier)
    assert response.status_code == 422
    assert _error(response)["details"][0]["field"] == "volume_multiplier"


def test_unknown_fields_and_accounts(client, accounts):
    assert _create(client, accounts[0], accounts[1], mode="mirror").status_code == 422
    response = _create(client, accounts[0], 999)
    assert response.status_code == 404 and _error(response)["code"] == "not_found"


def test_the_same_pair_cannot_be_linked_twice(client, accounts):
    _create(client, accounts[0], accounts[1])
    response = _create(client, accounts[0], accounts[1])
    assert response.status_code == 409 and "already copies" in _error(response)["message"]


def test_an_account_is_a_master_or_a_slave_never_both(client, accounts):
    a, b, c = accounts
    assert _create(client, a, b).status_code == 201
    chain = _create(client, b, c)          # b already copies a
    assert chain.status_code == 409 and "cannot be a master" in _error(chain)["message"]
    loop = _create(client, c, a)           # a is already a master
    assert loop.status_code == 409 and "cannot copy another account" in _error(loop)["message"]
    assert _create(client, a, c).status_code == 201     # one master, two slaves: fine


# ---------------------------------------------------------------------- read and update

def test_list_get_and_filter(client, accounts):
    first = _create(client, accounts[0], accounts[1]).get_json()
    _create(client, accounts[0], accounts[2])
    listing = client.get("/api/copy-links").get_json()
    assert listing["total"] == 2 and [l["id"] for l in listing["items"]] == [first["id"], first["id"] + 1]
    only = client.get(f"/api/copy-links?slave_account_id={accounts[2]}").get_json()
    assert only["total"] == 1 and only["items"][0]["slave_account_id"] == accounts[2]
    assert client.get(f"/api/copy-links/{first['id']}").get_json() == first
    assert client.get("/api/copy-links/999").status_code == 404


def test_pause_resume_and_change_the_multiplier(client, accounts):
    link = _create(client, accounts[0], accounts[1]).get_json()
    paused = client.patch(f"/api/copy-links/{link['id']}", json={"is_active": False}).get_json()
    assert paused["is_active"] is False
    changed = client.patch(f"/api/copy-links/{link['id']}",
                           json={"is_active": True, "volume_multiplier": "2.5"}).get_json()
    assert changed["is_active"] is True and changed["volume_multiplier"] == "2.50"


@pytest.mark.parametrize("body", [{}, {"is_active": "no"}, {"is_active": 1}, {"volume_multiplier": 0}])
def test_a_bad_update_is_rejected(client, accounts, body):
    link = _create(client, accounts[0], accounts[1]).get_json()
    assert client.patch(f"/api/copy-links/{link['id']}", json=body).status_code == 422


def test_copied_positions_can_be_filtered_by_status(client, mt5, accounts, make_link):
    link = make_link(accounts[0], accounts[1])
    mt5.place(8001, volume="1.00")
    mt5.place(8001, volume="0.50")
    client.post(f"/api/copy-links/{link['id']}/run")
    every = client.get(f"/api/copy-links/{link['id']}/positions").get_json()
    assert every["total"] == 2 and {p["status"] for p in every["items"]} == {"open"}
    assert client.get(f"/api/copy-links/{link['id']}/positions?status=closed").get_json()["total"] == 0
    assert client.get(f"/api/copy-links/{link['id']}/positions?status=gone").status_code == 422
    assert client.get("/api/copy-links/999/positions").status_code == 404


# ---------------------------------------------------------------------- open positions

def test_an_accounts_open_positions_are_read_live(client, mt5, accounts):
    position = mt5.place(8001, symbol="GBPUSD", side="sell", volume="0.30")
    body = client.get(f"/api/broker-accounts/{accounts[0]}/positions").get_json()
    assert body["total"] == 1
    item = body["items"][0]
    assert (item["ticket"], item["symbol"], item["side"], item["volume"]) == (
        position.ticket, "GBPUSD", "sell", "0.30")
    assert item["opened_at"].endswith("Z")
    mt5.available = False
    assert client.get(f"/api/broker-accounts/{accounts[0]}/positions").status_code == 503


# ---------------------------------------------------------------------- simulator (mock mode)

def test_the_simulator_opens_and_closes_positions(client, mt5, accounts):
    url = f"/api/simulator/accounts/{accounts[0]}/positions"
    opened = client.post(url, json={"symbol": "EURUSD", "side": "buy", "volume": 1})
    assert opened.status_code == 201
    ticket = opened.get_json()["ticket"]

    part = client.post(f"{url}/{ticket}/close", json={"volume": 0.4}).get_json()
    assert part == {"ticket": ticket, "closed": False, "remaining_volume": "0.60"}
    rest = client.post(f"{url}/{ticket}/close").get_json()
    assert rest["closed"] is True and mt5.positions(8001) == []
    assert client.post(f"{url}/{ticket}/close").status_code == 404


def test_the_simulator_validates_orders(client, accounts):
    url = f"/api/simulator/accounts/{accounts[0]}/positions"
    assert client.post(url, json={"symbol": "EURUSD", "side": "long", "volume": 1}).status_code == 422
    unknown = client.post(url, json={"symbol": "NOPE", "side": "buy", "volume": 1})
    assert unknown.status_code == 422 and _error(unknown)["code"] == "order_rejected"
    assert client.post("/api/simulator/accounts/999/positions",
                       json={"symbol": "EURUSD", "side": "buy", "volume": 1}).status_code == 404


def test_the_simulator_does_not_exist_in_live_mode(monkeypatch):
    class LiveConfig(TestConfig):
        MT5_MODE = "live"
        FERNET_KEY = Fernet.generate_key().decode()

    # A stand-in client, so the test needs no MetaTrader installed.
    monkeypatch.setattr("app.services.mt5.build_mt5_client", lambda config: FakeMt5Client())
    app = create_app(LiveConfig)
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert not any(rule.startswith("/api/simulator") for rule in rules)
    assert "/api/copy-links" in rules
