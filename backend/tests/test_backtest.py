import pytest

from app import backtest as bt
from app.core.strategy import DEFAULT_PARAMS, StrategyParams
from app.data import replay as rp
from app.data import yahoo
from app.models import TradingConfig
from tests.test_replay import SYMS, _fake_fetch

CFG = TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                    daily_profit_target=1_000, capital_per_trade_pct=20)


@pytest.fixture
def market(monkeypatch):
    def fetch(symbols, kind, refresh=False, region=None):
        out = _fake_fetch(symbols, kind, refresh, region)
        if kind == "intraday":  # extend to 12 sessions for walk-forward
            from tests.test_replay import _days, IST, Candle
            from datetime import datetime, time, timedelta
            for k, s in enumerate(symbols):
                base = 100 + 50 * k
                cs = []
                for d in _days(12):
                    for b in range(75):
                        t = int((datetime.combine(d, time(9, 15), IST) + timedelta(minutes=5 * b)).timestamp())
                        p = base + 30 + b * 0.01
                        cs.append(Candle(time=t, open=p, high=p + 0.2, low=p - 0.2, close=p + 0.1, volume=50_000))
                out[s] = cs
        return out
    monkeypatch.setattr(yahoo, "fetch_candles", fetch)
    monkeypatch.setattr(yahoo, "fetch_fundamentals", lambda s, refresh=False, region=None: {
        "available": True, "quarters": [], "revenue_growth_yoy_pct": 12.0, "profit_growth_yoy_pct": 10.0,
        "debt_to_equity": 0.2, "eps": 10.0, "pe_ratio": 20.0, "operating_cash_flow_positive": True})
    m = rp.ReplayMarket(universe=SYMS, prefetch_fundamentals=False)
    m._prefetch_fundamentals()
    return m


def test_metrics_math():
    trades = [{"net": 100, "gross": 120, "charges": 20, "exit_reason": "target"},
              {"net": -50, "gross": -30, "charges": 20, "exit_reason": "stop_loss"},
              {"net": -50, "gross": -30, "charges": 20, "exit_reason": "stop_loss"}]
    daily = [{"realized_pnl": 100}, {"realized_pnl": -100}, {"realized_pnl": 0}]
    m = bt.compute_metrics(trades, daily, 10_000)
    assert m["net_pnl"] == 0 and m["charges"] == 60 and m["gross_pnl"] == 60
    assert m["profit_factor"] == 1.0
    assert m["win_rate"] == pytest.approx(33.3)
    assert m["max_drawdown"] == -100
    assert m["expectancy"] == 0


def test_backtest_runs_requested_range_only(market):
    r = bt.backtest(market, CFG, DEFAULT_PARAMS, 2, 5)
    assert r["metrics"]["sessions"] == 4
    assert r["range"] == [str(market.sessions[2]), str(market.sessions[5])]


def test_walk_forward_test_windows_follow_training_and_never_overlap(market):
    grid = {"stop_atr_mult": [1.0, 2.0]}
    w = bt.walk_forward(market, CFG, train=5, test=2, grid=grid, min_train_trades=0)
    assert len(w["folds"]) == 3
    seen = set()
    for f in w["folds"]:
        assert f["train"][1] < f["test"][0]          # test strictly after training
        assert f["test"][0] not in seen               # each test window is new data
        seen.add(f["test"][0])
    assert w["out_of_sample"]["sessions"] == 6
    assert not w["verdict"]["passed"]                 # far too little data to validate


def test_grid_size_is_capped():
    with pytest.raises(ValueError):
        bt._grid({"stop_atr_mult": [1, 2, 3, 4], "target_r_mult": [1, 2, 3], "min_bars": [10, 15, 20, 25]})


def test_validate_requires_everything():
    good = {"trades": 300, "sessions": 120, "net_pnl": 5000, "profit_factor": 1.5, "t_stat": 2.5,
            "max_drawdown_pct": -4.0, "expectancy": 16.0}
    assert bt.validate(good, 20.0, CFG)["passed"]
    assert not bt.validate({**good, "t_stat": 1.2}, 20.0, CFG)["passed"]          # could be luck
    assert not bt.validate({**good, "expectancy": 5.0}, 20.0, CFG)["passed"]      # big IS->OOS decay
    assert not bt.validate({**good, "sessions": 30}, 20.0, CFG)["passed"]


def test_validate_with_no_trades_does_not_claim_a_loss():
    none = {"trades": 0, "sessions": 30, "net_pnl": 0, "profit_factor": None, "t_stat": 0.0,
            "max_drawdown_pct": 0.0, "expectancy": 0}
    v = bt.validate(none, 0.0, CFG)
    assert not v["passed"] and "no trades" in v["summary"] and "lost money" not in v["summary"]


def test_params_roundtrip():
    p = StrategyParams.from_dict({"stop_atr_mult": 2, "allow_shorts": False, "unknown": 1})
    assert p.stop_atr_mult == 2.0 and p.allow_shorts is False
