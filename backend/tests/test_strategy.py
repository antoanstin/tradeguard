from datetime import datetime, timezone

import pytest

from app.core.strategy import StrategyParams, find_setup, in_entry_window
from app.engine import Engine
from app.models import Candle, Position, Side, TradingConfig

ORB = StrategyParams.from_dict({"family": "orb", "orb_bars": 3, "orb_stop_frac": 1.0, "target_r_mult": 2.0,
                                "last_entry_bar": 20, "require_daily_trend": False})


def c(o, h, l, cl, v=1000):
    return Candle(time=0, open=o, high=h, low=l, close=cl, volume=v)


class M:
    def __init__(self, bars):
        self.session = {"X": bars}


ANALYSIS = {"eligible": True, "daily": {"avg_volume_20d": 10_000, "sma50": 90.0}, "positives": []}
RANGE = [c(100, 101, 99, 100), c(100, 100.8, 99.2, 100.5), c(100.5, 100.9, 99.5, 100)]  # range 99..101


def test_no_signal_inside_opening_range_period():
    assert not in_entry_window(M(RANGE), "X", ORB)
    assert find_setup(M(RANGE), "X", ANALYSIS, ORB) is None


def test_first_close_above_range_is_a_long_with_stop_at_other_side():
    s = find_setup(M(RANGE + [c(100, 101.6, 100, 101.5)]), "X", ANALYSIS, ORB)
    assert s["side"] == Side.BUY and s["entry"] == 101.5 and s["stop"] == 99.0
    assert s["target"] == pytest.approx(101.5 + 2 * 2.5)
    mid = StrategyParams.from_dict({**ORB.to_dict(), "orb_stop_frac": 0.5})
    assert find_setup(M(RANGE + [c(100, 101.6, 100, 101.5)]), "X", ANALYSIS, mid)["stop"] == 100.0


def test_only_the_first_breakout_counts():
    bars = RANGE + [c(100, 101.6, 100, 101.5), c(101.5, 102, 101, 101.8)]
    assert find_setup(M(bars), "X", ANALYSIS, ORB) is None


def test_short_breakout_and_shorts_can_be_disabled():
    bars = RANGE + [c(99.5, 99.6, 98, 98.5)]
    assert find_setup(M(bars), "X", ANALYSIS, ORB)["side"] == Side.SELL
    longs_only = StrategyParams.from_dict({**ORB.to_dict(), "allow_shorts": False})
    assert find_setup(M(bars), "X", ANALYSIS, longs_only) is None


def test_in_play_filter_uses_only_opening_range_volume():
    bars = RANGE + [c(100, 101.6, 100, 101.5, v=10**9)]   # huge volume AFTER the range must not count
    inplay = StrategyParams.from_dict({**ORB.to_dict(), "min_rvol": 0.5})  # needs 5,000 in range; has 3,000
    assert find_setup(M(bars), "X", ANALYSIS, inplay) is None
    heavy = [c(b.open, b.high, b.low, b.close, v=2000) for b in RANGE] + [bars[-1]]
    assert find_setup(M(heavy), "X", ANALYSIS, inplay) is not None


def test_ineligible_stock_never_trades():
    assert find_setup(M(RANGE + [c(100, 101.6, 100, 101.5)]), "X", {**ANALYSIS, "eligible": False}, ORB) is None


def test_trailing_stop_ratchets_after_the_bar_and_exits_as_trailing_stop():
    e = Engine(seed=3)
    e.set_config(TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                               daily_profit_target=1_000, capital_per_trade_pct=20))
    sym = next(iter(e.market.meta))
    p = Position(id="p1", symbol=sym, side=Side.BUY, quantity=10, avg_price=100, stop_loss=98, target=200,
                 ltp=100, unrealized_pnl=0, opened_at=datetime.now(timezone.utc), strategy="t", trail_dist=2.0)
    e.positions["p1"] = p
    e.risk.open_symbols.add(sym)
    e.market.session[sym].append(c(100, 105, 99, 104))      # high 105 -> stop moves to 103 after the bar
    e._monitor_positions()
    assert e.positions["p1"].stop_loss == 103 and e.positions["p1"].stop_moved
    e.market.session[sym].append(c(104, 104.5, 102.5, 103))  # low 102.5 hits the trailed stop
    e._monitor_positions()
    assert "p1" not in e.positions
    assert e.trades[-1].exit_reason == "trailing_stop" and e.trades[-1].exit_price < 103.01


def test_same_bar_high_cannot_save_a_stop_hit_in_that_bar():
    e = Engine(seed=3)
    e.set_config(TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                               daily_profit_target=1_000, capital_per_trade_pct=20))
    sym = next(iter(e.market.meta))
    e.positions["p1"] = Position(id="p1", symbol=sym, side=Side.BUY, quantity=10, avg_price=100, stop_loss=98,
                                 target=200, ltp=100, unrealized_pnl=0, opened_at=datetime.now(timezone.utc),
                                 strategy="t", trail_dist=2.0)
    e.market.session[sym].append(c(100, 110, 97, 108))  # hit 98 AND made a high of 110 in the same bar
    e._monitor_positions()
    assert e.trades[-1].exit_reason == "stop_loss"       # conservative: stop first, no trailing from this bar
