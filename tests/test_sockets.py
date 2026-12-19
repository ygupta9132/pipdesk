import threading

from app.extensions import socketio
from conftest import events_named


def test_connect_greets_the_client(app):
    client = socketio.test_client(app)
    events = events_named(client.get_received(), "connected")
    assert len(events) == 1 and events[0]["sid"]
    client.disconnect()


def test_subscribe_then_receive_market_data_every_tick(sio, feed):
    sio.emit("subscribe", {"symbols": ["EURUSD", "XAUUSD"]})
    assert events_named(sio.get_received(), "subscribed") == [{"symbols": ["EURUSD", "XAUUSD"]}]

    assert feed.tick_once() == 2
    data = events_named(sio.get_received(), "market_data")
    assert sorted(d["symbol"] for d in data) == ["EURUSD", "XAUUSD"]
    for item in data:
        assert item["ask"] > item["bid"]
        assert item["spread"] > 0
        assert item["time"].endswith("Z")


def test_only_subscribed_symbols_are_sent(app, sio, feed):
    other = socketio.test_client(app)
    other.get_received()
    sio.emit("subscribe", {"symbols": ["EURUSD"]})
    other.emit("subscribe", {"symbols": ["XAUUSD"]})
    sio.get_received()
    other.get_received()

    feed.tick_once()
    assert [d["symbol"] for d in events_named(sio.get_received(), "market_data")] == ["EURUSD"]
    assert [d["symbol"] for d in events_named(other.get_received(), "market_data")] == ["XAUUSD"]
    other.disconnect()


def test_one_price_read_per_symbol_however_many_clients(app, sio, feed, mt5):
    """The broadcaster polls per symbol, not per client."""
    clients = [socketio.test_client(app) for _ in range(5)]
    for c in clients + [sio]:
        c.emit("subscribe", {"symbols": ["EURUSD"]})
    calls = []
    original = mt5.get_tick
    mt5.get_tick = lambda symbol: calls.append(symbol) or original(symbol)
    try:
        feed.tick_once()
    finally:
        mt5.get_tick = original
    assert calls == ["EURUSD"]
    for c in clients:
        assert len(events_named(c.get_received(), "market_data")) == 1
        c.disconnect()


def test_unknown_symbol_is_rejected(sio, feed):
    sio.emit("subscribe", {"symbols": ["EURUSD", "NOPE"]})
    errors = events_named(sio.get_received(), "subscription_error")
    assert errors and "NOPE" in errors[0]["error"]
    assert feed.active_symbols() == []          # nothing half-subscribed


def test_malformed_subscriptions_are_rejected(sio):
    for payload in (None, {}, {"symbols": []}, {"symbols": [123]}, {"symbols": ["bad symbol!"]}):
        sio.emit("subscribe", payload)
        assert events_named(sio.get_received(), "subscription_error"), payload


def test_symbol_limit_per_connection(app, sio, feed):
    feed.max_symbols = 2
    sio.emit("subscribe", {"symbols": ["EURUSD", "GBPUSD", "XAUUSD"]})
    assert events_named(sio.get_received(), "subscription_error")


def test_unsubscribe_stops_the_data(sio, feed):
    sio.emit("subscribe", {"symbols": ["EURUSD", "XAUUSD"]})
    sio.emit("unsubscribe", {"symbols": ["EURUSD"]})
    acks = events_named(sio.get_received(), "subscribed")
    assert acks[-1] == {"symbols": ["XAUUSD"]}
    feed.tick_once()
    assert [d["symbol"] for d in events_named(sio.get_received(), "market_data")] == ["XAUUSD"]

    sio.emit("unsubscribe", {})
    sio.get_received()
    assert feed.tick_once() == 0


def test_disconnect_cleans_up_subscriptions(app, feed):
    client = socketio.test_client(app)
    client.emit("subscribe", {"symbols": ["EURUSD"]})
    assert feed.active_symbols() == ["EURUSD"]
    client.disconnect()
    assert feed.active_symbols() == []


def test_terminal_outage_is_reported_and_the_feed_recovers(sio, feed, mt5):
    sio.emit("subscribe", {"symbols": ["EURUSD"]})
    sio.get_received()
    mt5.available = False
    assert feed.tick_once() == 0
    assert events_named(sio.get_received(), "market_data_error")
    mt5.available = True
    assert feed.tick_once() == 1


def test_subscribe_while_terminal_is_down_gives_an_error(sio, mt5):
    mt5.available = False
    sio.emit("subscribe", {"symbols": ["EURUSD"]})
    errors = events_named(sio.get_received(), "subscription_error")
    assert errors and "unavailable" in errors[0]["error"]


def test_invalid_commission_subscription(sio):
    for payload in ({"user_id": "3"}, {"user_id": -1}, {"user_id": True}):
        sio.emit("subscribe_commissions", payload)
        assert events_named(sio.get_received(), "subscription_error"), payload


def test_the_broadcast_loop_runs_and_stops(sio, feed):
    """The real loop, briefly: it should emit within one interval and stop cleanly."""
    sio.emit("subscribe", {"symbols": ["EURUSD"]})
    sio.get_received()
    feed.interval = 0.05
    stop = threading.Event()
    thread = threading.Thread(target=feed.run, args=(stop,))
    thread.start()
    try:
        stop.wait(0.3)
    finally:
        stop.set()
        thread.join(timeout=2)
    assert not thread.is_alive()
    assert len(events_named(sio.get_received(), "market_data")) >= 2
