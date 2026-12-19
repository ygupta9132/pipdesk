"""The trade copier, end to end against the simulated terminal."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import CopiedPosition
from app.services.mt5.base import SymbolSpec
from app.services.trade_copier import copy_tag, copy_volume, parse_tag, run_all
from app.workers.copier_worker import CopierWorker
from conftest import events_named

MASTER, SLAVE, SLAVE_2 = 7001, 7002, 7003
MAGIC = 7300001
D = Decimal


@pytest.fixture
def pair(mt5, make_user, make_account, make_link):
    """A master account copied onto a slave at half the volume, copying already started."""
    trader = make_user(name="Master Trader", email="master@example.com")
    follower = make_user(name="Follower", email="follower@example.com")
    master = make_account(trader["id"], login=MASTER)
    slave = make_account(follower["id"], login=SLAVE)
    link = make_link(master["id"], slave["id"], multiplier="0.50")
    return SimpleNamespace(master=master, slave=slave, link=link, user=follower)


def _run(client, link_id):
    response = client.post(f"/api/copy-links/{link_id}/run")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _rows(link_id):
    db.session.rollback()     # read what the copier committed, even on MySQL
    return db.session.scalars(
        select(CopiedPosition).where(CopiedPosition.copy_link_id == link_id).order_by(CopiedPosition.id)
    ).all()


def _counts(result):
    keys = ("opened", "closed", "partially_closed", "adopted", "skipped", "failed")
    return {k: result[k] for k in keys if result[k]}


# ---------------------------------------------------------------------- the rules

@pytest.mark.parametrize("master, multiplier, spec, expected", [
    ("1.00", "0.5", ("0.01", "100", "0.01"), "0.50"),
    ("0.33", "0.5", ("0.01", "100", "0.01"), "0.16"),    # 0.165 rounds DOWN
    ("1.00", "2.5", ("0.01", "100", "0.01"), "2.50"),
    ("0.01", "0.5", ("0.01", "100", "0.01"), "0"),       # 0.005 is below the minimum lot
    ("1.00", "3", ("0.01", "1.00", "0.01"), "1.00"),     # capped at the maximum
    ("0.35", "1", ("0.10", "100", "0.10"), "0.3"),       # a 0.1 lot step
])
def test_copy_volume_rounds_down_to_the_lot_step(master, multiplier, spec, expected):
    symbol_spec = SymbolSpec("EURUSD", D(spec[0]), D(spec[1]), D(spec[2]))
    assert copy_volume(D(master), D(multiplier), symbol_spec) == D(expected)


def test_tags_identify_the_link_and_the_master_position():
    assert copy_tag(3, 123456) == "cp3:123456"
    assert parse_tag(copy_tag(3, 123456), 3) == 123456
    assert parse_tag(copy_tag(3, 123456), 4) is None       # another link's copy
    assert parse_tag("manual", 3) is None
    assert parse_tag(None, 3) is None
    assert len(copy_tag(999_999, 2**64 - 1)) <= 31          # MT5's comment limit


# ---------------------------------------------------------------------- copying

def test_a_new_master_position_is_copied_with_the_multiplier(client, mt5, pair):
    master = mt5.place(MASTER, symbol="XAUUSD", side="sell", volume="1.00")
    result = _run(client, pair.link["id"])
    assert _counts(result) == {"opened": 1}

    [copy] = mt5.positions(SLAVE)
    assert (copy.symbol, copy.side, copy.volume) == ("XAUUSD", "sell", D("0.50"))
    assert copy.magic == MAGIC and copy.comment == copy_tag(pair.link["id"], master.ticket)

    [row] = _rows(pair.link["id"])
    assert row.status == "open" and row.slave_position_id == copy.ticket
    assert (row.master_volume, row.slave_volume, row.multiplier) == (D("1.00"), D("0.50"), D("0.50"))


def test_running_again_changes_nothing(client, mt5, pair):
    mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    assert _counts(_run(client, pair.link["id"])) == {}
    assert len(mt5.positions(SLAVE)) == 1


def test_closing_the_master_closes_the_copy(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    mt5.close(MASTER, master.ticket)
    assert _counts(_run(client, pair.link["id"])) == {"closed": 1}
    assert mt5.positions(SLAVE) == []
    [row] = _rows(pair.link["id"])
    assert (row.status, row.reason) == ("closed", "master_closed") and row.closed_at is not None


def test_a_partial_close_is_mirrored(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])                       # copy: 0.50
    mt5.close(MASTER, master.ticket, "0.40")            # master: 0.60, so the copy should be 0.30
    assert _counts(_run(client, pair.link["id"])) == {"partially_closed": 1}
    [copy] = mt5.positions(SLAVE)
    assert copy.volume == D("0.30")
    [row] = _rows(pair.link["id"])
    assert (row.status, row.master_volume, row.slave_volume) == ("open", D("0.60"), D("0.30"))

    mt5.close(MASTER, master.ticket)
    assert _counts(_run(client, pair.link["id"])) == {"closed": 1}
    assert mt5.positions(SLAVE) == []


def test_one_master_can_have_many_slaves(client, mt5, pair, make_account, make_link):
    second = make_account(pair.user["id"], login=SLAVE_2)
    make_link(pair.master["id"], second["id"], multiplier="2")
    mt5.place(MASTER, volume="0.30")
    CopierWorker(client.application, 2).run_once()
    assert [p.volume for p in mt5.positions(SLAVE)] == [D("0.15")]
    assert [p.volume for p in mt5.positions(SLAVE_2)] == [D("0.60")]


def test_copied_trades_reach_the_crm_like_any_other(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    mt5.close(MASTER, master.ticket)
    _run(client, pair.link["id"])

    sync = client.post(f"/api/broker-accounts/{pair.slave['id']}/sync").get_json()
    assert sync["inserted"] == 2                         # the copy's opening and closing deals
    charged = client.post("/api/commissions/calculate",
                          json={"broker_account_id": pair.slave["id"]}).get_json()
    assert charged["total_amount"] == "5.00"            # 0.50 + 0.50 lots at $5


# ---------------------------------------------------------------------- what is not copied

def test_positions_already_open_when_copying_starts_are_not_copied(
        client, mt5, make_user, make_account, make_link):
    user = make_user()
    master = make_account(user["id"], login=MASTER)
    slave = make_account(user["id"], login=SLAVE)
    mt5.place(MASTER, volume="1.00")                     # open before the link's first run
    link = make_link(master["id"], slave["id"], start=False)

    assert _counts(_run(client, link["id"])) == {"skipped": 1}
    assert _counts(_run(client, link["id"])) == {}
    assert mt5.positions(SLAVE) == []
    [row] = _rows(link["id"])
    assert (row.status, row.reason) == ("skipped", "opened_before_link")
    assert client.get(f"/api/copy-links/{link['id']}").get_json()["copying_since"] is not None


def test_a_position_older_than_the_delay_limit_is_not_copied(client, mt5, pair):
    mt5.place(MASTER, volume="1.00", time=datetime.now(timezone.utc) - timedelta(minutes=10))
    assert _counts(_run(client, pair.link["id"])) == {"skipped": 1}
    assert _rows(pair.link["id"])[0].reason == "too_old"
    assert mt5.positions(SLAVE) == []


def test_a_copy_below_the_minimum_lot_is_skipped(client, mt5, pair):
    mt5.place(MASTER, volume="0.01")                     # x 0.5 = 0.005, below 0.01
    assert _counts(_run(client, pair.link["id"])) == {"skipped": 1}
    assert _rows(pair.link["id"])[0].reason == "volume_below_minimum"


def test_copies_are_never_copied_again(client, mt5, pair):
    mt5.place(MASTER, volume="1.00", magic=MAGIC, comment="cp99:1")
    assert _counts(_run(client, pair.link["id"])) == {}
    assert mt5.positions(SLAVE) == [] and _rows(pair.link["id"]) == []


# ---------------------------------------------------------------------- failures and recovery

def test_a_refused_order_is_retried_then_given_up(client, mt5, pair):
    mt5.place(MASTER, volume="1.00")
    mt5.rejecting_orders.add(SLAVE)
    for _ in range(3):
        assert _counts(_run(client, pair.link["id"])) == {"failed": 1}
    assert _counts(_run(client, pair.link["id"])) == {}     # three attempts, then it stops
    [row] = _rows(pair.link["id"])
    assert (row.status, row.attempts) == ("failed", 3) and "Market closed" in row.error
    link = client.get(f"/api/copy-links/{pair.link['id']}").get_json()
    assert link["last_run_status"] == "ok"


def test_a_refused_order_succeeds_on_a_later_attempt(client, mt5, pair):
    mt5.place(MASTER, volume="1.00")
    mt5.rejecting_orders.add(SLAVE)
    _run(client, pair.link["id"])
    mt5.rejecting_orders.clear()
    assert _counts(_run(client, pair.link["id"])) == {"opened": 1}
    [row] = _rows(pair.link["id"])
    assert (row.status, row.attempts, row.error) == ("open", 2, None)


def test_an_order_sent_just_before_a_crash_is_adopted_not_duplicated(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    # The copy order went through, but the process died before saving the row.
    mt5.place(SLAVE, volume="0.50", magic=MAGIC, comment=copy_tag(pair.link["id"], master.ticket))
    assert _counts(_run(client, pair.link["id"])) == {"adopted": 1}
    assert len(mt5.positions(SLAVE)) == 1
    [row] = _rows(pair.link["id"])
    assert row.status == "open" and row.slave_position_id == mt5.positions(SLAVE)[0].ticket


def test_a_claim_left_pending_by_a_crash_is_sent_again(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    # Claimed (committed as pending), then the process died before the order went out.
    db.session.add(CopiedPosition(copy_link_id=pair.link["id"], master_position_id=master.ticket,
                                  symbol="EURUSD", side="buy", status="pending", attempts=1))
    db.session.commit()
    assert _counts(_run(client, pair.link["id"])) == {"opened": 1}
    [row] = _rows(pair.link["id"])
    assert (row.status, row.attempts) == ("open", 2)
    assert len(mt5.positions(SLAVE)) == 1


def test_an_orphan_copy_is_closed_when_its_master_is_gone(client, mt5, pair):
    # A tagged copy of a master position that has already closed, with no record of it.
    mt5.place(SLAVE, volume="0.50", magic=MAGIC, comment=copy_tag(pair.link["id"], 424242))
    assert _counts(_run(client, pair.link["id"])) == {"adopted": 1, "closed": 1}
    assert mt5.positions(SLAVE) == []
    [row] = _rows(pair.link["id"])
    assert (row.master_position_id, row.status, row.reason) == (424242, "closed", "master_closed")


def test_a_copy_closed_on_the_slave_is_not_reopened(client, mt5, pair):
    mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    mt5.close(SLAVE, mt5.positions(SLAVE)[0].ticket)     # the follower closed it by hand
    assert _counts(_run(client, pair.link["id"])) == {"closed": 1}
    assert _rows(pair.link["id"])[0].reason == "closed_on_slave"
    _run(client, pair.link["id"])
    assert mt5.positions(SLAVE) == []


def test_a_failed_close_is_retried_on_the_next_run(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    mt5.close(MASTER, master.ticket)
    mt5.rejecting_orders.add(SLAVE)
    assert _counts(_run(client, pair.link["id"])) == {"failed": 1}
    assert _rows(pair.link["id"])[0].status == "open"
    mt5.rejecting_orders.clear()
    assert _counts(_run(client, pair.link["id"])) == {"closed": 1}


def test_a_paused_link_opens_nothing_but_still_closes(client, mt5, pair):
    first = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    client.patch(f"/api/copy-links/{pair.link['id']}", json={"is_active": False})
    mt5.place(MASTER, volume="1.00")
    mt5.close(MASTER, first.ticket)

    [result] = run_all(mt5)            # the worker still visits it: it has an open copy
    assert (result.closed, result.opened) == (1, 0)
    assert mt5.positions(SLAVE) == []
    assert run_all(mt5) == []          # nothing left to follow: the paused link is idle


def test_a_new_multiplier_applies_to_new_copies_only(client, mt5, pair):
    master = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])                        # copied at 0.5: 0.50
    client.patch(f"/api/copy-links/{pair.link['id']}", json={"volume_multiplier": 2})
    mt5.close(MASTER, master.ticket, "0.50")             # still 0.5 for this copy: 0.25
    _run(client, pair.link["id"])
    assert mt5.positions(SLAVE)[0].volume == D("0.25")
    mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    assert sorted(p.volume for p in mt5.positions(SLAVE)) == [D("0.25"), D("2.00")]


def test_a_login_failure_is_recorded_and_other_links_still_run(
        client, mt5, pair, make_account, make_link):
    second = make_account(pair.user["id"], login=SLAVE_2)
    other = make_link(pair.master["id"], second["id"])
    mt5.failing_logins.add(SLAVE)
    mt5.place(MASTER, volume="1.00")

    summary = CopierWorker(client.application, 2).run_once()
    assert summary["failed_links"] == [pair.link["id"]] and summary["opened"] == 1
    assert len(mt5.positions(SLAVE_2)) == 1
    db.session.rollback()
    link = client.get(f"/api/copy-links/{pair.link['id']}").get_json()
    assert link["last_run_status"] == "slave_login_failed" and "Authorization failed" in link["last_run_error"]
    assert client.get(f"/api/copy-links/{other['id']}").get_json()["last_run_status"] == "ok"

    response = client.post(f"/api/copy-links/{pair.link['id']}/run")
    assert response.status_code == 502
    assert response.get_json()["error"]["code"] == "mt5_login_failed"


def test_the_terminal_down_is_a_503_and_the_worker_skips_the_cycle(client, mt5, pair):
    mt5.available = False
    response = client.post(f"/api/copy-links/{pair.link['id']}/run")
    assert response.status_code == 503
    assert response.get_json()["error"]["code"] == "mt5_unavailable"
    assert CopierWorker(client.application, 2).run_once()["status"] == "mt5_unavailable"


# ---------------------------------------------------------------------- live events

def test_copier_updates_are_pushed_over_websockets(client, mt5, pair, sio):
    sio.emit("subscribe_copier", {"copy_link_id": pair.link["id"]})
    assert events_named(sio.get_received(), "copier_subscribed") == [
        {"scope": "link", "copy_link_id": pair.link["id"]}]

    master = mt5.place(MASTER, volume="1.00")
    _run(client, pair.link["id"])
    mt5.close(MASTER, master.ticket)
    _run(client, pair.link["id"])

    updates = events_named(sio.get_received(), "copier_update")
    assert [u["action"] for u in updates] == ["opened", "closed"]
    assert updates[0]["copy"]["master_position_id"] == master.ticket
    assert updates[0]["copy"]["slave_volume"] == "0.50"


def test_subscribe_copier_validates_the_link_id(sio):
    sio.emit("subscribe_copier", {"copy_link_id": "one"})
    assert events_named(sio.get_received(), "subscription_error")
    sio.emit("subscribe_copier", {})
    assert events_named(sio.get_received(), "copier_subscribed") == [{"scope": "all"}]
