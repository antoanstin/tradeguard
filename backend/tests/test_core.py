import pytest

from app.brokers.base import BrokerError
from app.core import indicators as ind
from app.core import risk as rm
from app.core.charges import round_trip_charges
from app.engine import NO_TRADE_MSG, Engine
from app.models import Mode, Side, TradingConfig


def cfg(**kw):
    base = dict(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500, daily_profit_target=1_000,
                capital_per_trade_pct=20, max_exposure_pct=50, max_trades_per_day=3)
    base.update(kw)
    return TradingConfig(**base)


def check(c, st, **kw):
    args = dict(symbol="TCS", side=Side.BUY, entry=100.0, stop=98.0, target=104.0,
                idempotency_key="k1", data_ok=True)
    args.update(kw)
    return rm.check_entry(c, st, **args)


# ---------- config ----------
def test_live_modes_locked_by_default():
    with pytest.raises(ValueError):
        cfg(mode=Mode.AUTOMATED)
    with pytest.raises(ValueError):
        cfg(mode=Mode.MANUAL_APPROVAL)


def test_config_sanity():
    with pytest.raises(ValueError):
        cfg(max_loss_per_trade=5_000)  # > daily loss
    with pytest.raises(ValueError):
        cfg(max_daily_loss=200_000)    # > capital


# ---------- charges ----------
def test_charges_round_trip():
    ch = round_trip_charges(1000, 1010, 100)  # Rs 1L buy, 1.01L sell
    assert ch.brokerage == pytest.approx(40.0)          # capped Rs 20 each side
    assert ch.stt == 25                                   # 0.025% of sell, rounded
    assert ch.stamp == pytest.approx(3.0)                 # 0.003% of buy
    assert ch.gst == pytest.approx((ch.brokerage + ch.exchange + ch.sebi) * 0.18)
    assert ch.total == pytest.approx(82.48, abs=0.01)


def test_small_trade_brokerage_percent():
    ch = round_trip_charges(100, 101, 10)  # tiny trade: 0.03% < Rs 20
    assert ch.brokerage == pytest.approx(100 * 10 * 0.0003 + 101 * 10 * 0.0003)


# ---------- indicators ----------
def test_sma_ema_rsi():
    xs = [float(i) for i in range(1, 31)]
    assert ind.sma(xs, 5)[-1] == pytest.approx(28.0)
    assert ind.ema(xs, 5)[-1] == pytest.approx(28.0)  # linear series -> EMA lags by (n-1)/2
    assert ind.rsi(xs, 14)[-1] == 100.0
    down = list(reversed(xs))
    assert ind.rsi(down, 14)[-1] == pytest.approx(0.0)


def test_vwap():
    v = ind.vwap([11, 21], [9, 19], [10, 20], [100, 300])
    assert v[-1] == pytest.approx((10 * 100 + 20 * 300) / 400)


# ---------- risk manager ----------
def test_requires_stop_loss_on_correct_side():
    c, st = cfg(), rm.RiskState()
    assert not check(c, st, stop=None).allowed
    assert not check(c, st, stop=101.0).allowed
    assert not check(c, st, side=Side.SELL, stop=99.0, target=96.0).allowed
    assert check(c, st).allowed


def test_position_size_respects_risk_and_capital():
    c, st = cfg(), rm.RiskState()
    d = check(c, st)
    # risk 500 / (2 * 1.15) = 217; capital 20% = 200 shares at Rs100; exposure 50% = 500
    assert d.quantity == 200
    assert d.quantity * 2 * 1.15 <= c.max_loss_per_trade


def test_size_never_increases_after_losses():
    c = cfg(capital_per_trade_pct=100, max_exposure_pct=100)
    fresh = rm.position_size(c, rm.RiskState(), 100, 98)
    after_loss = rm.position_size(c, rm.RiskState(realized_pnl_today=-1_800), 100, 98)
    assert after_loss < fresh
    assert after_loss * 2 * 1.15 <= 200  # only 200 of the daily budget left


def test_daily_loss_suspends_trading():
    c, st = cfg(), rm.RiskState(realized_pnl_today=-2_000)
    rm.update_suspension(c, st)
    assert st.suspended
    assert not check(c, st).allowed


def test_duplicate_and_limits():
    c = cfg()
    assert not check(c, rm.RiskState(seen_keys={"k1"})).allowed
    assert not check(c, rm.RiskState(trades_today=3)).allowed
    assert not check(c, rm.RiskState(kill_switch=True)).allowed
    assert not check(c, rm.RiskState(open_symbols={"TCS"})).allowed
    assert not check(c, rm.RiskState(), data_ok=False, data_reason="stale").allowed
    assert not check(c, rm.RiskState(), target=101.0).allowed  # R:R 0.5


# ---------- engine ----------
def make_engine():
    e = Engine(seed=3)
    e.set_config(cfg())
    return e


def test_engine_runs_days_and_respects_limits():
    e = make_engine()
    r = e.simulate_days(10)
    assert len(e.daily) >= 10
    for d in e.daily:
        assert d["trades"] <= 3
        # one trade can overshoot the stop by slippage/gaps, so allow a margin -- stops do not guarantee max loss
        assert d["realized_pnl"] > -2_000 - 500
    assert not e.positions or e.market.bar < 72  # intraday: nothing carried overnight


def test_no_trade_message_when_nothing_qualifies():
    e = make_engine()
    e.market.data_outage = True
    for _ in range(30):
        e.tick()
    assert "Not trading" in e.status_message
    assert not e.positions
    e.market.data_outage = False
    assert NO_TRADE_MSG  # constant is exposed for the UI


def test_kill_switch_closes_everything_and_blocks():
    e = make_engine()
    e.auto_execute_paper = True
    for _ in range(60):
        e.tick()
        if e.positions:
            break
    e.kill_switch()
    assert not e.positions
    assert e.risk.kill_switch
    n = len(e.trades)
    for _ in range(20):
        e.tick()
    assert len(e.trades) == n  # nothing new opened
    e._end_of_day()
    assert e.risk.kill_switch  # persists into next day until reset


def test_broker_failure_is_handled():
    e = make_engine()
    for _ in range(800):
        e.tick()
        pending = [s for s in e.signals.values() if s.status == "proposed"]
        if pending:
            e.broker.fail_next = True
            e.approve(pending[0].id)
            assert pending[0].status == "blocked"
            assert any(o.status == "failed" for o in e.orders)
            assert not e.positions
            return
    pytest.skip("no signal appeared in this seed's session")


def test_cannot_approve_twice():
    e = make_engine()
    for _ in range(800):
        e.tick()
        pending = [s for s in e.signals.values() if s.status == "proposed"]
        if pending:
            e.approve(pending[0].id)
            with pytest.raises(ValueError):
                e.approve(pending[0].id)
            return
    pytest.skip("no signal appeared")


def test_daily_candles_strictly_increasing_across_sessions():
    e = make_engine()
    e.simulate_days(3)
    for sym, candles in e.market.daily.items():
        ts = [c.time for c in candles]
        assert all(a < b for a, b in zip(ts, ts[1:])), sym
