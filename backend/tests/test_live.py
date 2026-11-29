"""Phase 8 live manual-approval tests against a stateful simulated Zerodha (no real orders, ever)."""
from datetime import datetime, time, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from app.brokers.kite import IST, KiteBroker, KiteClient
from app.engine import Engine
from app.live import LiveExecutor
from app.models import Candle, Mode, Side, TradingConfig

KEY = "k"
SYM = "INFY"


class FakeZerodha:
    """Order book, positions and funds that behave like a broker's."""

    def __init__(self):
        self.price = {SYM: 100.0, "TCS": 200.0}
        self.orders = []
        self.positions = {}          # symbol -> signed qty (MIS)
        self.funds = 100_000.0
        self.reject_stops = False
        self.partial_entry = False
        self.fill_stop_on_cancel = False   # race: stop triggers just as we cancel it
        self.modifications = 0
        self.placed = []

    # -- helpers --
    def _fill(self, o, qty, px):
        o.update(status="COMPLETE" if qty == o["quantity"] else "OPEN", filled_quantity=qty, average_price=px)
        sign = 1 if o["transaction_type"] == "BUY" else -1
        self.positions[o["tradingsymbol"]] = self.positions.get(o["tradingsymbol"], 0) + sign * qty
        if self.positions[o["tradingsymbol"]] == 0:
            del self.positions[o["tradingsymbol"]]

    def move(self, sym, px):
        """Price moves; pending stops trigger like an exchange would."""
        self.price[sym] = px
        for o in self.orders:
            if o["tradingsymbol"] == sym and o["status"] == "TRIGGER PENDING":
                t = float(o["trigger_price"])
                if (o["transaction_type"] == "SELL" and px <= t) or (o["transaction_type"] == "BUY" and px >= t):
                    self._fill(o, o["quantity"], px)

    def working(self):
        return [o for o in self.orders if o["status"] in ("OPEN", "TRIGGER PENDING")]

    def handler(self, req: httpx.Request) -> httpx.Response:
        p, m = req.url.path, req.method
        ok = lambda data: httpx.Response(200, json={"status": "success", "data": data})  # noqa: E731
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()} if req.content else {}
        if p == "/orders/regular" and m == "POST":
            self.placed.append(form)
            o = {"order_id": str(5000 + len(self.orders)), "tradingsymbol": form["tradingsymbol"], "tag": form.get("tag"),
                 "transaction_type": form["transaction_type"], "order_type": form["order_type"], "quantity": int(form["quantity"]),
                 "product": form["product"], "filled_quantity": 0, "average_price": 0, "status": "OPEN", "status_message": "",
                 "trigger_price": form.get("trigger_price")}
            if form["order_type"] == "SL-M":
                if self.reject_stops:
                    o.update(status="REJECTED", status_message="Stop orders not allowed")
                else:
                    o["status"] = "TRIGGER PENDING"
            elif form["order_type"] == "MARKET":
                qty = o["quantity"] // 2 if (self.partial_entry and not self.positions) else o["quantity"]
                self._fill(o, qty, self.price[o["tradingsymbol"]])
            self.orders.append(o)
            return ok({"order_id": o["order_id"]})
        if p.startswith("/orders/regular/") and m == "DELETE":
            o = next(x for x in self.orders if x["order_id"] == p.rsplit("/", 1)[1])
            if self.fill_stop_on_cancel and o["status"] == "TRIGGER PENDING":
                self._fill(o, o["quantity"], self.price[o["tradingsymbol"]])
            if o["status"] in ("OPEN", "TRIGGER PENDING"):
                o["status"] = "CANCELLED"
                return ok({"order_id": o["order_id"]})
            return httpx.Response(400, json={"status": "error", "error_type": "OrderException",
                                             "message": f"Order is {o['status']}, cannot cancel"})
        if p.startswith("/orders/regular/") and m == "PUT":
            o = next(x for x in self.orders if x["order_id"] == p.rsplit("/", 1)[1])
            o["trigger_price"] = form["trigger_price"]
            self.modifications += 1
            return ok({"order_id": o["order_id"]})
        if p == "/orders":
            return ok(self.orders)
        if p.startswith("/orders/"):
            o = next(x for x in self.orders if x["order_id"] == p.rsplit("/", 1)[1])
            return ok([dict(o)])
        if p == "/portfolio/positions":
            return ok({"net": [{"tradingsymbol": s, "exchange": "NSE", "product": "MIS", "quantity": q}
                               for s, q in self.positions.items()]})
        if p == "/user/margins/equity":
            return ok({"available": {"live_balance": self.funds}})
        return httpx.Response(404, json={"status": "error", "error_type": "GeneralException", "message": p})


class StubLiveMarket:
    kind, label, source, is_live, is_real = "live", "LIVE", "stub", True, True
    square_off_bar, finished, seed, day_number = 71, False, 0, 1

    def __init__(self, z: FakeZerodha, now=datetime(2026, 12, 1, 10, 30, tzinfo=IST)):
        self.z, self.now = z, now
        self.meta = {SYM: {"name": "Infosys", "sector": "IT"}, "TCS": {"name": "TCS", "sector": "IT"}}
        self.session = {SYM: [Candle(time=0, open=100, high=100.5, low=99.5, close=100, volume=1000)], "TCS": []}
        self.session_date, self.bar, self.session_over, self.data_outage = now.date(), 30, False, False
        self.index_session = []

    sim_time = property(lambda self: self.now)
    def advance(self): return False
    def start_session(self): pass
    def ltp(self, s): return self.z.price[s]
    def data_health(self): return {"ok": True, "reason": "", "source": "stub", "is_live": True}
    def index_change_pct(self): return 0.0
    def index_ltp(self): return 1.0
    def banknifty(self): return None
    def info(self): return {}


CFG = TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500, daily_profit_target=1_000,
                    capital_per_trade_pct=20, max_trades_per_day=5)


def live_engine(z: FakeZerodha, **market_kw):
    client = KiteClient(KEY, "s", access_token="tok", transport=httpx.MockTransport(z.handler), min_interval=0,
                        sleep=lambda s: None)
    e = Engine(seed=3)
    e.set_config(CFG)
    ex = LiveExecutor(e, KiteBroker(client, poll_seconds=0, sleep=lambda s: None))
    e.enable_live(StubLiveMarket(z, **market_kw), ex)
    return e


def propose(e, sym=SYM, entry=100.0, stop=98.0, target=104.0, side=Side.BUY):
    s = e._make_signal(sym, {"side": side, "entry": entry, "stop": stop, "target": target, "reasons": ["test"],
                             "confidence": "low", "strategy": "test"})
    assert s is not None
    return s


def approve(e, s):
    return e.approve(s.id, live_confirmed=True, quantity=s.quantity)


# ---------------- approval ----------------
def test_live_mode_requires_explicit_confirmation_and_exact_quantity():
    z = FakeZerodha()
    e = live_engine(z)
    s = propose(e)
    with pytest.raises(ValueError, match="confirm"):
        e.approve(s.id)
    with pytest.raises(ValueError, match="confirm"):
        e.approve(s.id, live_confirmed=True, quantity=s.quantity + 1)
    assert z.placed == []
    assert e.cfg.mode == Mode.MANUAL_APPROVAL and e.cfg.live_enabled


def test_automated_live_mode_is_refused():
    with pytest.raises(ValueError, match="Phase 9"):
        TradingConfig(**{**CFG.model_dump(), "mode": "automated", "live_enabled": True})


def test_auto_execute_never_places_live_orders():
    z = FakeZerodha()
    e = live_engine(z)
    e.auto_execute_paper = True  # even if someone flips it
    e._scan = Engine._scan.__get__(e)
    propose(e)
    e._monitor_positions()
    assert z.placed == []


# ---------------- entry + broker stop ----------------
def test_entry_fills_then_stop_is_placed_at_the_broker():
    z = FakeZerodha()
    e = live_engine(z)
    s = propose(e)
    approve(e, s)
    p = next(iter(e.positions.values()))
    assert p.live and p.quantity == s.quantity and p.entry_order_id and p.stop_order_id
    stop = next(o for o in z.orders if o["order_type"] == "SL-M")
    assert stop["status"] == "TRIGGER PENDING" and float(stop["trigger_price"]) == 98.0
    assert stop["transaction_type"] == "SELL" and stop["quantity"] == s.quantity
    assert z.positions == {SYM: s.quantity}
    assert e.live.reconcile()["ok"]


def test_partial_entry_cancels_remainder_and_protects_only_filled_quantity():
    z = FakeZerodha()
    z.partial_entry = True
    e = live_engine(z)
    s = propose(e)
    approve(e, s)
    entry = z.orders[0]
    assert entry["status"] == "CANCELLED" and entry["filled_quantity"] == s.quantity // 2
    p = next(iter(e.positions.values()))
    assert p.quantity == s.quantity // 2
    assert next(o for o in z.orders if o["order_type"] == "SL-M")["quantity"] == s.quantity // 2


def test_failed_stop_closes_position_immediately_and_pauses_entries():
    z = FakeZerodha()
    z.reject_stops = True
    e = live_engine(z)
    approve(e, propose(e))
    assert z.positions == {}                  # flattened at once
    assert not e.positions and e.trades[-1].exit_reason == "stop_failed"
    assert e.risk.suspended and any(a["level"] == "critical" for a in e.live.alerts)


@pytest.mark.parametrize("setup,why", [
    (lambda z, e: setattr(z, "funds", 500.0), "funds"),
    (lambda z, e: z.price.update({SYM: 100.5}), "moved"),
])
def test_entry_blocked_before_any_order(setup, why):
    """Funds short or price moved: nothing is sent, and a smaller quantity is never substituted."""
    z = FakeZerodha()
    e = live_engine(z)
    s = propose(e)
    setup(z, e)
    approve(e, s)
    assert s.status == "blocked" and why in s.block_reason and z.placed == []


def test_no_new_entries_after_3pm():
    z = FakeZerodha()
    e = live_engine(z, now=datetime(2026, 12, 1, 15, 1, tzinfo=IST))
    s = propose(e)
    approve(e, s)
    assert s.status == "blocked" and "15:00" in s.block_reason and z.placed == []


# ---------------- exits ----------------
def test_target_cancels_stop_then_exits():
    z = FakeZerodha()
    e = live_engine(z)
    s = propose(e)
    approve(e, s)
    z.move(SYM, 104.5)
    e._monitor_positions()
    assert not e.positions and e.trades[-1].exit_reason == "target"
    assert z.positions == {} and z.working() == []
    assert next(o for o in z.orders if o["order_type"] == "SL-M")["status"] == "CANCELLED"


def test_broker_stop_fill_is_recorded_without_sending_another_order():
    z = FakeZerodha()
    e = live_engine(z)
    approve(e, propose(e))
    n = len(z.placed)
    z.move(SYM, 97.5)                         # exchange triggers the stop at Zerodha
    e._monitor_positions()
    assert len(z.placed) == n                 # nothing new sent
    assert e.trades[-1].exit_reason == "stop_loss" and e.trades[-1].exit_price == 97.5
    assert z.positions == {}


def test_stop_filling_during_exit_never_creates_a_reverse_position():
    z = FakeZerodha()
    e = live_engine(z)
    approve(e, propose(e))
    z.fill_stop_on_cancel = True              # race: stop fills as we try to cancel it
    n = len(z.placed)
    e.close_position(next(iter(e.positions)))
    assert len(z.placed) == n                 # no exit order sent
    assert z.positions == {}                  # flat, not short
    assert e.trades[-1].exit_reason == "stop_loss"


def test_kill_switch_flattens_everything_at_the_broker():
    z = FakeZerodha()
    e = live_engine(z)
    approve(e, propose(e, SYM))
    approve(e, propose(e, "TCS", entry=200, stop=196, target=208))
    assert len(z.positions) == 2
    e.kill_switch()
    assert z.positions == {} and z.working() == [] and not e.positions and e.risk.kill_switch
    # and nothing new can even be proposed
    assert e._make_signal(SYM, {"side": Side.BUY, "entry": 100, "stop": 98, "target": 104, "reasons": [],
                                "confidence": "low", "strategy": "t"}) is None


def test_short_entry_stop_and_exit_are_mirrored():
    z = FakeZerodha()
    e = live_engine(z)
    s = propose(e, side=Side.SELL, entry=100, stop=102, target=96)
    approve(e, s)
    stop = next(o for o in z.orders if o["order_type"] == "SL-M")
    assert stop["transaction_type"] == "BUY" and float(stop["trigger_price"]) == 102.0
    assert z.positions == {SYM: -s.quantity}
    z.move(SYM, 95.5)
    e._monitor_positions()
    assert z.positions == {} and e.trades[-1].exit_reason == "target" and e.trades[-1].gross_pnl > 0


# ---------------- monitoring ----------------
def test_trailing_stop_is_modified_at_the_broker():
    z = FakeZerodha()
    e = live_engine(z)
    s = propose(e)
    e._sig_trail[s.id] = 1.0
    approve(e, s)
    e.market.session[SYM].append(Candle(time=1, open=100, high=103, low=100, close=102.8, volume=1))
    z.price[SYM] = 102.8
    e._monitor_positions()
    stop = next(o for o in z.orders if o["order_type"] == "SL-M")
    assert z.modifications == 1 and float(stop["trigger_price"]) == 102.0
    assert next(iter(e.positions.values())).stop_moved


def test_externally_cancelled_stop_is_replaced():
    z = FakeZerodha()
    e = live_engine(z)
    approve(e, propose(e))
    next(o for o in z.orders if o["order_type"] == "SL-M")["status"] = "CANCELLED"   # someone cancelled it in Kite
    e._monitor_positions()
    assert len([o for o in z.working() if o["order_type"] == "SL-M"]) == 1
    assert e.positions and any("new protective stop" in a["text"] for a in e.live.alerts)


def test_position_mismatch_pauses_entries_until_resolved():
    z = FakeZerodha()
    e = live_engine(z)
    z.positions["TCS"] = 10                   # a trade made by hand in Kite
    rec = e.live.reconcile()
    assert not rec["ok"] and e.risk.suspended
    s = propose_blocked = e._make_signal(SYM, {"side": Side.BUY, "entry": 100, "stop": 98, "target": 104,
                                               "reasons": [], "confidence": "low", "strategy": "t"})
    assert propose_blocked is None            # suspended: no new proposals pass the risk manager


def test_cannot_leave_live_mode_with_open_positions():
    z = FakeZerodha()
    e = live_engine(z)
    approve(e, propose(e))
    with pytest.raises(ValueError, match="still open"):
        e.disable_live()
    e.kill_switch()
    e.disable_live()
    assert e.live is None and e.cfg.mode == Mode.PAPER and not e.cfg.live_enabled


def test_positions_are_adopted_after_restart_only_if_zerodha_confirms():
    z = FakeZerodha()
    e = live_engine(z)
    approve(e, propose(e))
    saved = e._state_cache["live_positions"]
    # simulate restart: fresh engine + executor, saved state available
    e2 = live_engine(z)
    e2._state_cache["live_positions"] = saved
    assert e2.live.adopt_saved() == 1 and e2.positions
    z.positions.clear()                       # now Zerodha says flat (e.g. you closed it in Kite)
    e3 = live_engine(z)
    e3._state_cache["live_positions"] = saved
    assert e3.live.adopt_saved() == 0 and not e3.positions
