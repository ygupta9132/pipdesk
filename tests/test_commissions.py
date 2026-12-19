from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Commission
from app.services.commission_service import calculate_commissions, commission_amount
from app.services.mt5.base import DEAL_ENTRY_OUT
from conftest import events_named

LOGIN = 5012345


def _recent(minutes=30):
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


@pytest.mark.parametrize("lots, expected", [
    ("1.00", "5.00"),
    ("0.10", "0.50"),
    ("0.01", "0.05"),
    ("2.35", "11.75"),
    ("10.00", "50.00"),
])
def test_five_dollars_per_lot(lots, expected):
    assert commission_amount(Decimal(lots), Decimal("5.00")) == Decimal(expected)


def test_amounts_round_half_up_to_the_cent():
    assert commission_amount(Decimal("0.01"), Decimal("2.50")) == Decimal("0.03")   # 0.025 -> 0.03


def _sync(client, account_id):
    assert client.post(f"/api/broker-accounts/{account_id}/sync").status_code == 200


def test_calculate_charges_each_trade_once(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, volume="1.00", time=_recent())
    mt5.add_deal(LOGIN, volume="0.50", entry=DEAL_ENTRY_OUT, side="sell", time=_recent(5))
    _sync(client, account["id"])

    body = client.post("/api/commissions/calculate").get_json()
    assert body["created"] == 2
    assert body["total_amount"] == "7.50"
    assert body["rate_per_lot"] == "5.00"
    assert sorted(c["amount"] for c in body["commissions"]) == ["2.50", "5.00"]


def test_calculating_again_creates_nothing(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent())
    _sync(client, account["id"])
    assert client.post("/api/commissions/calculate").get_json()["created"] == 1
    second = client.post("/api/commissions/calculate").get_json()
    assert second["created"] == 0 and second["total_amount"] == "0.00"
    assert db.session.query(Commission).count() == 1


def test_only_new_trades_are_charged_after_a_later_sync(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent(20))
    _sync(client, account["id"])
    client.post("/api/commissions/calculate")
    mt5.add_deal(LOGIN, volume="2.00", time=_recent(1))
    _sync(client, account["id"])
    body = client.post("/api/commissions/calculate").get_json()
    assert body["created"] == 1 and body["total_amount"] == "10.00"


def test_calculation_can_be_limited_to_one_account(client, mt5, make_user, make_account):
    user = make_user()
    a = make_account(user["id"], login=1001)
    make_account(user["id"], login=1002)
    mt5.add_deal(1001, time=_recent())
    mt5.add_deal(1002, time=_recent())
    client.post("/api/trades/sync")
    body = client.post("/api/commissions/calculate", json={"broker_account_id": a["id"]}).get_json()
    assert body["created"] == 1
    assert body["commissions"][0]["broker_account_id"] == a["id"]


def test_calculate_for_unknown_account_is_404(client):
    response = client.post("/api/commissions/calculate", json={"broker_account_id": 999})
    assert response.status_code == 404


def test_opening_only_basis_charges_one_side_of_a_round_trip(app, client, mt5, make_user, make_account):
    app.config["COMMISSION_BASIS"] = "opening_only"
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, volume="1.00", time=_recent(20))                                # open
    mt5.add_deal(LOGIN, volume="1.00", side="sell", entry=DEAL_ENTRY_OUT, time=_recent())  # close
    _sync(client, account["id"])
    assert client.post("/api/commissions/calculate").get_json()["created"] == 1


def test_the_rate_is_stored_with_each_commission(app, client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent(20))
    _sync(client, account["id"])
    client.post("/api/commissions/calculate")
    app.config["COMMISSION_PER_LOT"] = Decimal("7.00")   # a later rate change
    mt5.add_deal(LOGIN, time=_recent(1))
    _sync(client, account["id"])
    client.post("/api/commissions/calculate")
    rates = sorted(c.rate_per_lot for c in db.session.query(Commission))
    assert rates == [Decimal("5.00"), Decimal("7.00")]   # the first charge is not rewritten


def test_commission_created_is_emitted_to_subscribers(app, client, sio, mt5, make_user, make_account):
    user = make_user()
    account = make_account(user["id"], login=LOGIN)
    mt5.add_deal(LOGIN, volume="0.20", time=_recent())
    _sync(client, account["id"])

    sio.emit("subscribe_commissions", {"user_id": user["id"]})
    sio.get_received()
    client.post("/api/commissions/calculate")

    events = events_named(sio.get_received(), "commission_created")
    assert len(events) == 1
    event = events[0]
    assert event["user_id"] == user["id"]
    assert event["broker_account_id"] == account["id"]
    assert event["lots"] == "0.20" and event["amount"] == "1.00"


def test_other_users_commissions_are_not_sent_to_a_user_room(app, client, sio, mt5, make_user, make_account):
    me = make_user(email="me@example.com")
    other = make_user(email="other@example.com")
    make_account(other["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent())
    client.post("/api/trades/sync")
    sio.emit("subscribe_commissions", {"user_id": me["id"]})
    sio.get_received()
    client.post("/api/commissions/calculate")
    assert events_named(sio.get_received(), "commission_created") == []


def test_the_all_commissions_room_receives_everything(app, client, sio, mt5, make_user, make_account):
    make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent())
    client.post("/api/trades/sync")
    sio.emit("subscribe_commissions", {})
    sio.get_received()
    client.post("/api/commissions/calculate")
    assert len(events_named(sio.get_received(), "commission_created")) == 1


def test_list_commissions_filters_by_user(client, mt5, make_user, make_account):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    make_account(a["id"], login=1001)
    make_account(b["id"], login=1002)
    mt5.add_deal(1001, time=_recent())
    mt5.add_deal(1001, time=_recent(5))
    mt5.add_deal(1002, time=_recent())
    client.post("/api/trades/sync")
    client.post("/api/commissions/calculate")
    assert client.get("/api/commissions").get_json()["total"] == 3
    body = client.get(f"/api/commissions?user_id={a['id']}").get_json()
    assert body["total"] == 2
    assert all(c["user_id"] == a["id"] for c in body["items"])


def test_user_summary_totals(client, mt5, make_user, make_account):
    user = make_user()
    make_account(user["id"], login=LOGIN)
    mt5.add_deal(LOGIN, volume="1.50", time=_recent())
    mt5.add_deal(LOGIN, volume="0.25", time=_recent(5))
    client.post("/api/trades/sync")
    client.post("/api/commissions/calculate")
    body = client.get(f"/api/users/{user['id']}/commissions/summary").get_json()
    assert body == {"user_id": user["id"], "commission_count": 2, "total_lots": "1.75",
                    "total_amount": "8.75", "currency": "USD"}


def test_summary_for_a_user_with_no_trades_is_zero(client, make_user):
    user = make_user()
    body = client.get(f"/api/users/{user['id']}/commissions/summary").get_json()
    assert body["commission_count"] == 0 and body["total_amount"] == "0.00"


def test_service_returns_created_rows(app, mt5, make_user, make_account, client):
    make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent())
    client.post("/api/trades/sync")
    created = calculate_commissions()
    assert len(created) == 1 and created[0].amount == Decimal("5.00")
