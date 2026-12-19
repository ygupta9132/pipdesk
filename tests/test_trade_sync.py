from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.extensions import db
from app.models import BrokerAccount, Trade
from app.services.mt5.base import DEAL_ENTRY_OUT, DEAL_TYPE_BALANCE
from app.services.trade_sync_service import _sync_lock, sync_account
from app.utils.timeutil import utcnow

LOGIN = 5012345


def _recent(minutes=30):
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def _trade_count():
    return db.session.query(Trade).count()


def test_sync_stores_buy_and_sell_deals_only(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, side="buy", volume="1.00", time=_recent())
    mt5.add_deal(LOGIN, side="sell", entry=DEAL_ENTRY_OUT, volume="1.00", time=_recent(10))
    mt5.add_deal(LOGIN, deal_type=DEAL_TYPE_BALANCE, volume="0", price="0", profit="10000", time=_recent())

    response = client.post(f"/api/broker-accounts/{account['id']}/sync")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["fetched"] == 3
    assert body["inserted"] == 2
    assert body["skipped_non_trade"] == 1
    assert _trade_count() == 2


def test_syncing_twice_never_duplicates(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    # Both inside the 10-minute overlap, so the second sync re-fetches them.
    mt5.add_deal(LOGIN, time=_recent(5))
    mt5.add_deal(LOGIN, time=_recent(3))

    first = client.post(f"/api/broker-accounts/{account['id']}/sync").get_json()
    second = client.post(f"/api/broker-accounts/{account['id']}/sync").get_json()
    assert first["inserted"] == 2
    assert second["inserted"] == 0
    assert second["skipped_existing"] == 2
    assert _trade_count() == 2


def test_a_new_deal_after_the_first_sync_is_picked_up(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=_recent(20))
    client.post(f"/api/broker-accounts/{account['id']}/sync")
    mt5.add_deal(LOGIN, time=_recent(1))
    body = client.post(f"/api/broker-accounts/{account['id']}/sync").get_json()
    assert body["inserted"] == 1
    assert _trade_count() == 2


def test_a_late_deal_inside_the_overlap_window_is_still_caught(mt5, make_user, make_account):
    """A deal timestamped a few minutes before the last sync must not be missed."""
    account_id = make_account(make_user()["id"], login=LOGIN)["id"]
    account = db.session.get(BrokerAccount, account_id)
    now = utcnow()
    sync_account(account, mt5, now=now)
    # Arrives late, stamped 5 minutes before the previous sync (overlap is 10 minutes).
    mt5.add_deal(LOGIN, time=(now - timedelta(minutes=5)).replace(tzinfo=timezone.utc))
    result = sync_account(account, mt5, now=now + timedelta(minutes=1))
    assert result.inserted == 1


def test_deals_outside_the_initial_lookback_are_ignored(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.add_deal(LOGIN, time=datetime.now(timezone.utc) - timedelta(days=90))
    mt5.add_deal(LOGIN, time=_recent())
    body = client.post(f"/api/broker-accounts/{account['id']}/sync").get_json()
    assert body["inserted"] == 1


def test_stored_values_are_exact_decimals(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    deal = mt5.add_deal(LOGIN, symbol="XAUUSD", volume="0.10", price="2350.55", profit="12.34",
                        time=_recent())
    client.post(f"/api/broker-accounts/{account['id']}/sync")
    trade = client.get(f"/api/trades?broker_account_id={account['id']}").get_json()["items"][0]
    assert trade["deal_ticket"] == deal.ticket
    assert trade["symbol"] == "XAUUSD"
    assert Decimal(trade["volume"]) == Decimal("0.10")
    assert Decimal(trade["price"]) == Decimal("2350.55")
    assert Decimal(trade["profit"]) == Decimal("12.34")
    assert trade["side"] == "buy" and trade["entry"] == "in"


def test_sync_records_its_progress_on_the_account(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    client.post(f"/api/broker-accounts/{account['id']}/sync")
    body = client.get(f"/api/broker-accounts/{account['id']}").get_json()
    assert body["last_sync_status"] == "ok"
    assert body["last_synced_at"] is not None


def test_rejected_login_is_502_and_recorded(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.failing_logins.add(LOGIN)
    response = client.post(f"/api/broker-accounts/{account['id']}/sync")
    assert response.status_code == 502
    assert response.get_json()["error"]["code"] == "mt5_login_failed"
    stored = client.get(f"/api/broker-accounts/{account['id']}").get_json()
    assert stored["last_sync_status"] == "login_failed"
    assert stored["last_synced_at"] is None   # progress does not move on a failure


def test_terminal_offline_is_503(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    mt5.available = False
    response = client.post(f"/api/broker-accounts/{account['id']}/sync")
    assert response.status_code == 503
    assert response.get_json()["error"]["code"] == "mt5_unavailable"


def test_sync_of_unknown_account_is_404(client):
    assert client.post("/api/broker-accounts/999/sync").status_code == 404


def test_a_sync_already_running_is_409(client, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    _sync_lock.acquire()
    try:
        response = client.post(f"/api/broker-accounts/{account['id']}/sync")
        assert response.status_code == 409
        assert client.post("/api/trades/sync").status_code == 409
    finally:
        _sync_lock.release()


def test_sync_all_reports_each_account_and_keeps_going(client, mt5, make_user, make_account):
    user = make_user()
    good = make_account(user["id"], login=1001)
    bad = make_account(user["id"], login=1002)
    mt5.add_deal(1001, time=_recent())
    mt5.failing_logins.add(1002)
    body = client.post("/api/trades/sync").get_json()
    assert body["accounts"] == 2
    assert body["trades_inserted"] == 1
    statuses = {r["broker_account_id"]: r["status"] for r in body["results"]}
    assert statuses == {good["id"]: "ok", bad["id"]: "login_failed"}


def _corrupt_password(account_id):
    """As if the account was saved under a different FERNET_KEY."""
    db.session.get(BrokerAccount, account_id).password_encrypted = "not-a-valid-token"
    db.session.commit()


def test_an_unreadable_password_does_not_stop_the_other_accounts(client, mt5, make_user, make_account):
    """Regression: one undecryptable account used to crash the whole sync run."""
    user = make_user()
    broken = make_account(user["id"], login=1001)
    good = make_account(user["id"], login=1002)
    _corrupt_password(broken["id"])
    mt5.add_deal(1002, time=_recent())

    body = client.post("/api/trades/sync").get_json()
    statuses = {r["broker_account_id"]: r["status"] for r in body["results"]}
    assert statuses == {broken["id"]: "credentials_error", good["id"]: "ok"}
    assert body["trades_inserted"] == 1
    stored = client.get(f"/api/broker-accounts/{broken['id']}").get_json()
    assert stored["last_sync_status"] == "credentials_error"
    assert "FERNET_KEY" in stored["last_sync_error"]


def test_an_unreadable_password_on_a_single_sync_is_a_500(client, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    _corrupt_password(account["id"])
    response = client.post(f"/api/broker-accounts/{account['id']}/sync")
    assert response.status_code == 500
    assert response.get_json()["error"]["code"] == "credentials_unreadable"


def test_inactive_accounts_are_not_synced(client, mt5, make_user, make_account):
    account = make_account(make_user()["id"], login=LOGIN)
    db.session.get(BrokerAccount, account["id"]).is_active = False
    db.session.commit()
    mt5.add_deal(LOGIN, time=_recent())
    assert client.post("/api/trades/sync").get_json()["accounts"] == 0


def test_trades_list_filters_and_paginates(client, mt5, make_user, make_account):
    user = make_user()
    a = make_account(user["id"], login=1001)
    b = make_account(user["id"], login=1002)
    for minutes in (30, 20, 10):
        mt5.add_deal(1001, symbol="EURUSD", time=_recent(minutes))
    mt5.add_deal(1002, symbol="XAUUSD", time=_recent())
    client.post("/api/trades/sync")

    body = client.get(f"/api/trades?broker_account_id={a['id']}&limit=2").get_json()
    assert body["total"] == 3 and len(body["items"]) == 2
    assert body["items"][0]["executed_at"] > body["items"][1]["executed_at"]   # newest first
    assert client.get("/api/trades?symbol=XAUUSD").get_json()["total"] == 1
    assert client.get(f"/api/trades?broker_account_id={b['id']}").get_json()["total"] == 1
    assert client.get("/api/trades?broker_account_id=999").status_code == 404


def test_server_clock_offset_is_converted_to_utc(app, mt5, make_user, make_account):
    app.config["MT5_SERVER_UTC_OFFSET_HOURS"] = 2
    account = db.session.get(BrokerAccount, make_account(make_user()["id"], login=LOGIN)["id"])
    server_clock = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)   # 12:00 on the server = 10:00 UTC
    mt5.add_deal(LOGIN, time=server_clock)
    sync_account(account, mt5, now=datetime(2026, 12, 18, 11, 0))
    trade = db.session.query(Trade).one()
    assert trade.executed_at == datetime(2026, 12, 18, 10, 0)
