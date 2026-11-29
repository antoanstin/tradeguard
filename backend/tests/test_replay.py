"""Replay market tests with fabricated candles (no network)."""
from datetime import date, datetime, time, timedelta

import pytest

from app.core.analysis import fundamental_score
from app.data import replay as rp
from app.data import yahoo
from app.data.quality import check_candles
from app.engine import Engine
from app.models import Candle, TradingConfig

IST = yahoo.IST
SYMS = [{"symbol": "AAA", "name": "Aaa Ltd", "sector": "IT"}, {"symbol": "BBB", "name": "Bbb Bank", "sector": "Banking"}]


def _days(n, end=date(2026, 11, 27)):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def _fake_fetch(symbols, kind, refresh=False, region=None):
    days = _days(300)
    out = {}
    for k, s in enumerate(symbols):
        base = 100 + 50 * k
        if kind == "daily":
            import math
            out[s] = []
            for i, d in enumerate(days):
                c = base + i * 0.1 + 0.2 + math.sin(i * 1.7)  # realistic-ish daily noise (~1%)
                o = c - 0.3
                out[s].append(Candle(time=int(datetime.combine(d, time(0, 0), IST).timestamp()), open=o,
                                     high=max(o, c) + 1, low=min(o, c) - 1, close=c, volume=5_000_000))
        else:
            cs = []
            for d in days[-5:]:
                for b in range(75):
                    t = int((datetime.combine(d, time(9, 15), IST) + timedelta(minutes=5 * b)).timestamp())
                    p = base + 30 + b * 0.01
                    cs.append(Candle(time=t, open=p, high=p + 0.2, low=p - 0.2, close=p + 0.1, volume=50_000))
            out[s] = cs
    return out


@pytest.fixture
def market(monkeypatch):
    monkeypatch.setattr(yahoo, "fetch_candles", _fake_fetch)
    monkeypatch.setattr(yahoo, "fetch_fundamentals", lambda s, refresh=False, region=None: {
        "is_demo": False, "available": True, "quarters": [], "revenue_growth_yoy_pct": 12.0,
        "profit_growth_yoy_pct": 10.0, "debt_to_equity": 3.0, "eps": 10.0, "pe_ratio": 20.0,
        "operating_cash_flow_positive": True})
    m = rp.ReplayMarket(universe=SYMS, prefetch_fundamentals=False)
    m._prefetch_fundamentals()
    return m


def test_no_lookahead_in_daily_history(market):
    for _ in range(3):
        for s in market.meta:
            assert all(datetime.fromtimestamp(c.time, IST).date() < market.session_date for c in market.daily[s])
        while market.advance():
            pass
        market.start_session()


def test_bars_revealed_one_at_a_time(market):
    market.advance(); market.advance()
    assert len(market.session["AAA"]) == 2
    assert market.sim_time.time() == time(9, 25)
    assert market.square_off_bar == 72


def test_replay_finishes_cleanly(market):
    e = Engine(market=market)
    e.set_config(TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                               daily_profit_target=1_000, capital_per_trade_pct=20))
    e.simulate_days(50)  # only 5 sessions exist
    assert market.finished
    assert not e.positions
    e.tick()  # must not crash after the end
    assert "Replay finished" in e.status_message
    assert len(e.daily) == 5


def test_bank_debt_not_penalised(market):
    it = fundamental_score(market.fundamentals("AAA"), "IT")
    bank = fundamental_score(market.fundamentals("BBB"), "Banking")
    assert any("High debt" in n for n in it["negatives"])
    assert not any("debt" in n.lower() for n in bank["negatives"])


def test_missing_and_unusual_fundamentals():
    assert fundamental_score({"available": False}, "IT")["score"] is None
    r = fundamental_score({"available": True, "revenue_growth_yoy_pct": 80.8, "profit_growth_yoy_pct": None,
                           "debt_to_equity": None, "pe_ratio": None, "operating_cash_flow_positive": None}, "IT")
    assert r["score"] == 50
    assert any("unusual" in n for n in r["negatives"])


def test_quality_flags_bad_data():
    good = [Candle(time=i * 300, open=100, high=101, low=99, close=100, volume=10) for i in range(10)]
    assert check_candles(good, expected=10)["ok"]
    assert not check_candles(good[:5], expected=10)["ok"]                       # missing bars
    bad = good[:5] + [Candle(time=1500, open=100, high=120, low=99, close=115, volume=10)]
    assert not check_candles(bad)["ok"]                                          # 15% jump in 5 minutes
    inverted = [Candle(time=0, open=100, high=99, low=101, close=100, volume=10)]
    assert not check_candles(inverted)["ok"]
    assert not check_candles([])["ok"]


def test_unadjusted_split_in_intraday_is_reconciled(monkeypatch):
    def fetch(symbols, kind, refresh=False, region=None):
        out = _fake_fetch(symbols, kind, refresh, region)
        if kind == "intraday":  # AAA intraday not split-adjusted: 2x the daily scale
            out["AAA"] = [Candle(time=c.time, open=c.open * 2, high=c.high * 2, low=c.low * 2, close=c.close * 2,
                                 volume=c.volume) for c in out["AAA"]]
            # make daily consistent with the unscaled intraday level
        return out
    monkeypatch.setattr(yahoo, "fetch_candles", fetch)
    # daily close for AAA is ~130 while intraday is ~260 -> factor ~0.5
    m = rp.ReplayMarket(universe=SYMS, prefetch_fundamentals=False)
    assert "AAA" in m.adjustments and "rescaled" in m.adjustments["AAA"]
    while m.advance():
        pass
    assert abs(m.ltp("AAA") / m.prev_close("AAA") - 1) < 0.5


def test_large_open_gap_blocks_symbol(market):
    market.advance()
    c = market.session["AAA"][0]
    market.session["AAA"][0] = Candle(time=c.time, open=c.open * 1.5, high=c.high * 1.5, low=c.low * 1.5,
                                      close=c.close * 1.5, volume=c.volume)
    h = market.symbol_health("AAA")
    assert not h["ok"] and any("gap" in i for i in h["issues"])


def test_adding_new_days_keeps_paper_history(market, monkeypatch):
    e = Engine(market=market)
    e.set_config(TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                               daily_profit_target=1_000, capital_per_trade_pct=20))
    e.new_run()
    run, n_days = e.run_id, None
    e.simulate_days(2)
    n_days, n_trades = len(e.daily), len(e.trades)
    last = e.last_completed_day()
    fresh = rp.ReplayMarket(universe=SYMS, prefetch_fundamentals=False)
    newer = [d for d in fresh.sessions if d > last]
    fresh.reset(fresh.sessions.index(newer[0]))
    e.extend_market(fresh)
    assert e.run_id == run and len(e.daily) == n_days and len(e.trades) == n_trades   # nothing lost
    assert e.market.session_date == newer[0]
    e.simulate_days(1)
    assert len(e.daily) == n_days + 1 and e.daily[-1]["date"] == str(newer[0])        # record keeps growing


def test_cannot_add_days_with_open_positions(market):
    from datetime import datetime, timezone
    from app.models import Position, Side
    e = Engine(market=market)
    e.positions["p"] = Position(id="p", symbol="AAA", side=Side.BUY, quantity=1, avg_price=1, stop_loss=0.5, target=2,
                                ltp=1, unrealized_pnl=0, opened_at=datetime.now(timezone.utc), strategy="t")
    with pytest.raises(ValueError, match="open paper positions"):
        e.extend_market(market)
