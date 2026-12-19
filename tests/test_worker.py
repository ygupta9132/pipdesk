import threading
from datetime import datetime, timedelta, timezone

from app.extensions import db
from app.models import Commission, Trade
from app.workers.sync_worker import SyncWorker
from conftest import events_named


def _recent(minutes=30):
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def test_one_cycle_syncs_then_charges(app, mt5, sio, make_user, make_account):
    make_account(make_user()["id"], login=1001)
    mt5.add_deal(1001, volume="1.00", time=_recent())
    mt5.add_deal(1001, volume="0.50", time=_recent(5))
    sio.emit("subscribe_commissions", {})
    sio.get_received()

    summary = SyncWorker(app, 60).run_once()
    assert summary == {"status": "ok", "accounts": 1, "trades_inserted": 2,
                       "failed_accounts": [], "commissions_created": 2}
    # The worker committed through its own session. On MySQL (REPEATABLE READ) this
    # test's session would keep reading its older snapshot, so end that transaction.
    db.session.rollback()
    assert db.session.query(Trade).count() == 2
    assert db.session.query(Commission).count() == 2
    assert len(events_named(sio.get_received(), "commission_created")) == 2


def test_repeated_cycles_are_idempotent(app, mt5, make_user, make_account):
    make_account(make_user()["id"], login=1001)
    mt5.add_deal(1001, time=_recent())
    worker = SyncWorker(app, 60)
    worker.run_once()
    second = worker.run_once()
    assert second["trades_inserted"] == 0 and second["commissions_created"] == 0


def test_a_failing_account_does_not_stop_the_others(app, mt5, make_user, make_account):
    user = make_user()
    make_account(user["id"], login=1001)
    bad = make_account(user["id"], login=1002)
    mt5.add_deal(1001, time=_recent())
    mt5.failing_logins.add(1002)
    summary = SyncWorker(app, 60).run_once()
    assert summary["trades_inserted"] == 1
    assert summary["failed_accounts"] == [bad["id"]]


def test_terminal_down_skips_the_cycle_without_crashing(app, mt5, make_user, make_account):
    make_account(make_user()["id"], login=1001)
    mt5.available = False
    assert SyncWorker(app, 60).run_once()["status"] == "mt5_unavailable"


def test_the_loop_survives_an_exception_and_stops_on_request(app, monkeypatch):
    worker = SyncWorker(app, 0.01)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return {"status": "ok"}

    monkeypatch.setattr(worker, "run_once", flaky)
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(stop,))
    thread.start()
    stop.wait(0.2)
    stop.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert len(calls) >= 2          # kept going after the exception
