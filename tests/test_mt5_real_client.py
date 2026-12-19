"""RealMt5Client, driven by a stand-in for the MetaTrader5 module.

The stand-in mimics the package's contract: functions that return False or None
on failure and report details through last_error(). So these tests run on any
OS, with no terminal installed.
"""

from collections import namedtuple
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.services.mt5.base import (
    Credentials,
    Mt5Error,
    Mt5LoginFailed,
    Mt5OrderRejected,
    Mt5Unavailable,
    Position,
)
from app.services.mt5.real import RealMt5Client

TradeDeal = namedtuple("TradeDeal", "ticket order time type entry position_id volume price "
                                    "commission swap profit symbol")
TickRow = namedtuple("TickRow", "time bid ask")
TerminalInfo = namedtuple("TerminalInfo", "connected")
TradePosition = namedtuple("TradePosition", "ticket time type magic volume price_open symbol comment")
SymbolInfo = namedtuple("SymbolInfo", "volume_min volume_max volume_step filling_mode visible")
OrderSendResult = namedtuple("OrderSendResult", "retcode deal order volume price comment")

CREDS = Credentials(login=5012345, password="pw", server="Demo-Server")
WINDOW = (datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 19, tzinfo=timezone.utc))


class FakeModule:
    def __init__(self):
        self.calls = []
        self.init_ok = True
        self.login_ok = True
        self.deals = ()
        self.error = (1, "Success")
        self.ticks = {"EURUSD": TickRow(1766140000, 1.0851, 1.0852)}
        self.selected = set()
        self.positions = ()
        self.symbols = {"EURUSD": SymbolInfo(0.01, 100.0, 0.01, 2, True)}   # 2 = IOC only
        self.sent = []
        self.order_result = OrderSendResult(10009, 777, 555, 0.5, 1.0852, "Request executed")

    def initialize(self, *args, **kwargs):
        self.calls.append(("initialize", args, kwargs))
        if not self.init_ok:
            self.error = (-10003, "IPC initialize failed, MetaTrader 5 x64 not found")
        return self.init_ok

    def login(self, login, **kwargs):
        self.calls.append(("login", login))
        if not self.login_ok:
            self.error = (-6, "Terminal: Authorization failed")
        return self.login_ok

    def history_deals_get(self, date_from, date_to):
        self.calls.append(("history_deals_get", date_from, date_to))
        return self.deals

    def symbol_info_tick(self, symbol):
        return self.ticks.get(symbol) if symbol in self.selected or symbol == "EURUSD" else None

    def symbol_select(self, symbol, enable):
        self.selected.add(symbol)
        return symbol in self.ticks

    def positions_get(self):
        return self.positions

    def symbol_info(self, symbol):
        return self.symbols.get(symbol)

    def order_send(self, request):
        self.sent.append(request)
        return self.order_result

    def terminal_info(self):
        return TerminalInfo(connected=True)

    def last_error(self):
        return self.error

    def shutdown(self):
        self.calls.append(("shutdown",))

    def count(self, name):
        return sum(1 for call in self.calls if call[0] == name)


@pytest.fixture
def module():
    return FakeModule()


@pytest.fixture
def client(module):
    return RealMt5Client(terminal_path=None, timeout_ms=5000, module=module)


def _deal(ticket, **kw):
    base = dict(ticket=ticket, order=ticket + 1, time=1766140000, type=0, entry=0, position_id=ticket,
                volume=0.1, price=1.08512, commission=-0.7, swap=0.0, profit=0.0, symbol="EURUSD")
    base.update(kw)
    return TradeDeal(**base)


def test_deals_are_mapped_to_exact_decimals(client, module):
    module.deals = (_deal(1), _deal(2, type=1, entry=1, volume=0.3, profit=-12.5))
    deals = client.fetch_deals(CREDS, *WINDOW)
    assert [d.ticket for d in deals] == [1, 2]
    assert deals[0].volume == Decimal("0.1")       # not 0.1000000000000000055...
    assert deals[0].price == Decimal("1.08512")
    assert deals[0].side == "buy" and deals[0].entry_name == "in"
    assert deals[1].side == "sell" and deals[1].entry_name == "out"
    assert deals[1].profit == Decimal("-12.5")


def test_the_window_is_passed_through(client, module):
    client.fetch_deals(CREDS, *WINDOW)
    call = next(c for c in module.calls if c[0] == "history_deals_get")
    assert call[1:] == WINDOW


def test_no_deals_reported_as_none_with_success_is_an_empty_list(client, module):
    module.deals = None
    module.error = (1, "Success")
    assert client.fetch_deals(CREDS, *WINDOW) == []


def test_a_real_history_error_raises_and_forces_a_reconnect(client, module):
    module.deals = None
    module.error = (-10004, "No IPC connection")
    with pytest.raises(Mt5Error):
        client.fetch_deals(CREDS, *WINDOW)
    module.deals = ()
    client.fetch_deals(CREDS, *WINDOW)
    assert module.count("initialize") == 2       # reconnected after the failure


def test_terminal_not_found_is_unavailable(client, module):
    module.init_ok = False
    with pytest.raises(Mt5Unavailable, match="not found"):
        client.fetch_deals(CREDS, *WINDOW)


def test_rejected_login_is_login_failed_and_never_leaks_the_password(client, module):
    module.login_ok = False
    with pytest.raises(Mt5LoginFailed) as info:
        client.fetch_deals(CREDS, *WINDOW)
    assert "Authorization failed" in str(info.value)
    assert "pw" not in str(info.value)
    assert "pw" not in repr(CREDS)


def test_login_is_reused_for_the_same_account_and_switched_for_another(client, module):
    client.fetch_deals(CREDS, *WINDOW)
    client.fetch_deals(CREDS, *WINDOW)
    assert module.count("login") == 1
    client.fetch_deals(Credentials(login=999, password="x", server="Demo-Server"), *WINDOW)
    assert module.count("login") == 2


def test_initialize_uses_the_terminal_path_when_given(module):
    client = RealMt5Client(terminal_path=r"C:\MT5\terminal64.exe", module=module)
    client.fetch_deals(CREDS, *WINDOW)
    init = next(c for c in module.calls if c[0] == "initialize")
    assert init[1] == (r"C:\MT5\terminal64.exe",)


def test_tick_for_a_known_symbol(client):
    tick = client.get_tick("EURUSD")
    assert tick.bid == 1.0851 and tick.ask == 1.0852


def test_a_symbol_is_selected_into_market_watch_when_needed(client, module):
    module.ticks["XAUUSD"] = TickRow(1766140000, 2350.1, 2350.4)
    assert client.get_tick("XAUUSD").ask == 2350.4
    assert "XAUUSD" in module.selected


def test_unknown_symbol_is_none(client):
    assert client.get_tick("NOPE") is None


def test_status_reports_the_connection(client, module):
    assert client.status()["connected"] is True
    module.init_ok = False
    fresh = RealMt5Client(module=module)
    assert fresh.status()["connected"] is False


def test_missing_package_gives_a_clear_error(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "MetaTrader5", None)   # makes the import fail
    with pytest.raises(Mt5Unavailable, match="Windows only"):
        RealMt5Client()


# ---------------------------------------------------------------------- trading (the copier)

def _position(ticket=42, **kw):
    base = dict(ticket=ticket, time=1766140000, type=0, magic=7300001, volume=0.3,
                price_open=1.08512, symbol="EURUSD", comment="cp1:9")
    base.update(kw)
    return TradePosition(**base)


def test_positions_are_mapped_to_exact_decimals(client, module):
    module.positions = (_position(42), _position(43, type=1, volume=1.1, magic=0, comment=""))
    positions = client.get_positions(CREDS)
    assert [(p.ticket, p.side, p.volume) for p in positions] == [
        (42, "buy", Decimal("0.3")), (43, "sell", Decimal("1.1"))]
    assert positions[0].magic == 7300001 and positions[0].comment == "cp1:9"


def test_no_positions_and_a_positions_error(client, module):
    module.positions = None
    module.error = (1, "Success")
    assert client.get_positions(CREDS) == []
    module.error = (-10004, "No IPC connection")
    with pytest.raises(Mt5Error):
        client.get_positions(CREDS)


def test_symbol_volume_limits(client):
    spec = client.get_symbol_spec(CREDS, "EURUSD")
    assert (spec.volume_min, spec.volume_max, spec.volume_step) == (
        Decimal("0.01"), Decimal("100.0"), Decimal("0.01"))
    assert client.get_symbol_spec(CREDS, "NOPE") is None


def test_a_buy_is_sent_at_the_ask_as_a_market_order(client, module):
    result = client.open_position(CREDS, symbol="EURUSD", side="buy", volume=Decimal("0.5"),
                                  magic=7300001, comment="cp1:9")
    [request] = module.sent
    assert request["action"] == 1 and request["type"] == 0         # TRADE_ACTION_DEAL, BUY
    assert request["price"] == 1.0852 and request["volume"] == 0.5
    assert (request["magic"], request["comment"], request["deviation"]) == (7300001, "cp1:9", 20)
    assert request["type_filling"] == 1                            # IOC, what the symbol accepts
    assert "position" not in request
    assert (result.order, result.volume) == (555, Decimal("0.5"))


def test_a_sell_is_sent_at_the_bid(client, module):
    client.open_position(CREDS, symbol="EURUSD", side="sell", volume=Decimal("0.5"), magic=1, comment="")
    assert module.sent[0]["type"] == 1 and module.sent[0]["price"] == 1.0851


@pytest.mark.parametrize("filling_mode, expected", [(1, 0), (3, 0), (2, 1), (0, 2)])
def test_the_filling_type_follows_the_symbol(client, module, filling_mode, expected):
    module.symbols["EURUSD"] = SymbolInfo(0.01, 100.0, 0.01, filling_mode, True)
    client.open_position(CREDS, symbol="EURUSD", side="buy", volume=Decimal("0.1"), magic=1, comment="")
    assert module.sent[0]["type_filling"] == expected


def test_closing_a_buy_sells_at_the_bid_against_that_position(client, module):
    position = Position(ticket=42, symbol="EURUSD", type=0, volume=Decimal("0.3"),
                        price_open=Decimal("1.08"), time=0, magic=7300001, comment="cp1:9")
    client.close_position(CREDS, position, Decimal("0.1"), magic=7300001, comment="cp1:9")
    [request] = module.sent
    assert (request["position"], request["type"], request["price"], request["volume"]) == (42, 1, 1.0851, 0.1)


def test_a_refused_order_raises_with_its_retcode(client, module):
    module.order_result = OrderSendResult(10018, 0, 0, 0.0, 0.0, "Market closed")
    with pytest.raises(Mt5OrderRejected) as info:
        client.open_position(CREDS, symbol="EURUSD", side="buy", volume=Decimal("0.1"), magic=1, comment="")
    assert info.value.retcode == 10018 and "Market closed" in str(info.value)


def test_an_order_that_never_reaches_the_server_raises_and_reconnects(client, module):
    module.order_result = None
    module.error = (-2, "Invalid arguments")
    with pytest.raises(Mt5Error, match="order_send failed"):
        client.open_position(CREDS, symbol="EURUSD", side="buy", volume=Decimal("0.1"), magic=1, comment="")
    assert module.count("shutdown") == 1


def test_an_unknown_symbol_is_refused_before_sending(client, module):
    with pytest.raises(Mt5OrderRejected):
        client.open_position(CREDS, symbol="NOPE", side="buy", volume=Decimal("0.1"), magic=1, comment="")
    assert module.sent == []


def test_trading_logs_in_as_the_account_first(client, module):
    other = Credentials(login=999, password="x", server="Demo-Server")
    client.get_positions(CREDS)
    client.open_position(other, symbol="EURUSD", side="buy", volume=Decimal("0.1"), magic=1, comment="")
    assert [c[1] for c in module.calls if c[0] == "login"] == [CREDS.login, 999]
