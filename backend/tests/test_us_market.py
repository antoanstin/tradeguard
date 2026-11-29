"""US stocks replay: dates, hours, USD->INR conversion, no shorting, US charges (no network)."""
from datetime import datetime, time, timedelta, timezone

import pytest

from app.core.charges import ChargeRates, USChargeRates, round_trip_charges
from app.data import replay as rp
from app.data import yahoo
from app.data.regions import NSE, US
from app.engine import Engine, market_labels
from app.models import Candle, Side, TradingConfig
from tests.test_replay import _days

SYMS = [{"symbol": "AAA", "name": "Aaa Inc", "sector": "Software"}, {"symbol": "BBB", "name": "Bbb Corp", "sector": "EV & Auto"}]
FX = {}  # date -> INR per USD, filled by the fake


def _fx_for(i):
    return 90.0 + i * 0.01


def _fake_us_fetch(symbols, kind, refresh=False, region=None):
    assert region is US
    days = _days(300)
    out = {}
    for k, s in enumerate(symbols):
        base = 100 + 50 * k
        if kind == "daily":
            out[s] = []
            for i, d in enumerate(days):
                if s == "INR=X":
                    FX[d] = _fx_for(i)
                    c = FX[d]
                else:
                    c = base + i * 0.1 + 0.4
                # Yahoo stamps daily candles at MIDNIGHT UTC: the previous evening in New York.
                t = int(datetime.combine(d, time(0, 0), timezone.utc).timestamp())
                out[s].append(Candle(time=t, open=c - 0.3, high=c + 1, low=c - 1, close=c, volume=5_000_000))
        else:
            cs = []
            for d in days[-5:]:
                for b in range(78):  # 09:30-16:00 New York
                    t = int((datetime.combine(d, time(9, 30), US.tz) + timedelta(minutes=5 * b)).timestamp())
                    i = days.index(d)
                    p = base + i * 0.1 + 0.4 - 0.39 + b * 0.005  # ends the day at the daily close
                    cs.append(Candle(time=t, open=p, high=p + 0.2, low=p - 0.2, close=p, volume=50_000))
            out[s] = cs
    return out


@pytest.fixture
def us_market(monkeypatch):
    monkeypatch.setattr(yahoo, "fetch_candles", _fake_us_fetch)
    monkeypatch.setattr(yahoo, "fetch_fundamentals", lambda s, refresh=False, region=None: {
        "is_demo": False, "available": True, "quarters": [{"quarter": "Sep 2026", "revenue_cr": 10.0, "net_profit_cr": 2.0}],
        "revenue_growth_yoy_pct": 12.0, "profit_growth_yoy_pct": 10.0, "debt_to_equity": 0.5, "eps": 10.0,
        "pe_ratio": 20.0, "operating_cash_flow_positive": True, "market_cap_cr": 100.0})
    m = rp.ReplayMarket(universe=SYMS, prefetch_fundamentals=False, region=US)
    m._prefetch_fundamentals()
    return m


def test_daily_candles_land_on_the_right_new_york_day(us_market):
    # Midnight UTC is 19:00/20:00 the day before in New York; read naively, every daily candle would
    # shift a day and disagree with the intraday bars (days would be dropped as "mismatched").
    assert us_market.adjustments == {}
    d = us_market.sessions[-1]
    assert us_market.region.daily_date(us_market._daily_full["AAA"][-1].time) == d


def test_prices_are_converted_to_rupees_at_the_previous_days_rate(us_market):
    days = _days(300)
    us_market.reset(len(us_market.sessions) - 1)
    d = us_market.session_date
    prev = days[days.index(d) - 1]
    assert us_market.fx_rate(d) == pytest.approx(FX[prev])            # no look-ahead into d's own rate
    usd_prev_close = 100 + (days.index(d) - 1) * 0.1 + 0.4
    # every candle uses the rate from the day before its own date, so yesterday's close uses the day before's
    assert us_market.prev_close("AAA") == pytest.approx(usd_prev_close * FX[days[days.index(d) - 2]], abs=0.05)
    us_market.advance()
    assert us_market.ltp("AAA") > 1000                                  # ~$100 stock is ~Rs 9,000
    f = us_market.fundamentals("AAA")
    assert f["market_cap_cr"] == pytest.approx(100.0 * us_market._fx[-1][1], abs=0.1)


def test_us_hours_index_and_labels(us_market):
    us_market.reset(len(us_market.sessions) - 1)
    assert us_market.sim_time.time() == time(9, 30) and us_market.sim_time.tzinfo is US.tz
    assert len(us_market.timeline) == 78
    sq = datetime.fromtimestamp(us_market.timeline[us_market.square_off_bar], US.tz).time()
    assert sq == time(15, 45)
    lab = market_labels(us_market)
    assert lab["market"] == "US" and lab["index_name"] == "S&P 500" and lab["tz_label"] == "ET" and lab["fx_rate"] > 80
    info = us_market.info()
    assert info["kind"] == "replay_us" and info["currency"] == "USD" and "No short selling" in " ".join(info["notes"])


def test_no_short_selling_on_us_stocks(us_market):
    e = Engine(market=us_market)
    e.set_config(TradingConfig(capital=1_000_000, max_daily_loss=20_000, max_loss_per_trade=5_000,
                               daily_profit_target=10_000, capital_per_trade_pct=20))
    us_market.reset(len(us_market.sessions) - 1)
    for _ in range(25):
        us_market.advance()
    p = us_market.ltp("AAA")
    short = {"side": Side.SELL, "entry": p, "stop": p * 1.01, "target": p * 0.97, "reasons": [], "confidence": "low",
             "strategy": "test"}
    assert e._make_signal("AAA", short) is None
    assert e._make_signal("AAA", {**short, "side": Side.BUY, "stop": p * 0.99, "target": p * 1.03}) is not None


def test_us_charges_have_no_indian_levies():
    us = round_trip_charges(10_000, 10_100, 2, USChargeRates())
    assert us.stt == us.exchange == us.sebi == us.stamp == 0
    assert us.brokerage == pytest.approx((20_000 + 20_200) * 0.0005)
    assert us.regulatory == pytest.approx(20_200 * 0.0000278)
    nse = round_trip_charges(10_000, 10_100, 2, ChargeRates())
    assert nse.regulatory == 0 and nse.stt > 0


def test_markets_keep_separate_caches():
    assert yahoo._key("AAPL", US) == "US_AAPL" and yahoo._key("RELIANCE", None) == "RELIANCE"
    assert yahoo.yahoo_symbol("AAPL", US) == "AAPL" and yahoo.yahoo_symbol("INR=X", US) == "INR=X"
    assert yahoo.yahoo_symbol("RELIANCE") == "RELIANCE.NS" and NSE.yahoo_ticker("^NSEI") == "^NSEI"


def test_fractional_shares_on_us_whole_shares_on_nse():
    from app.core import risk as rm
    cfg = TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                        daily_profit_target=1_000, capital_per_trade_pct=20)
    st = rm.RiskState()
    # an Rs 32,000 share (Apple-like) with an Rs 20,000 per-trade cap: 0 whole shares, 0.625 of a share
    assert rm.position_size(cfg, st, 32_000, 31_800) == 0
    q = rm.position_size(cfg, st, 32_000, 31_800, qty_step=0.0001)
    assert q == pytest.approx(0.625) and q * 32_000 <= 20_000
    assert isinstance(rm.position_size(cfg, st, 1_000, 990), int)        # NSE quantities stay ints
    assert rm.floor_qty(0.3, 0.0001) == pytest.approx(0.3)                 # no float drift down to 0.2999
    d = rm.check_entry(cfg, st, symbol="AAPL", side=Side.BUY, entry=32_000, stop=31_800, target=32_600,
                       idempotency_key="k1", data_ok=True, qty_step=0.0001, min_order_value=100)
    assert d.allowed and d.quantity == pytest.approx(0.625)
    tiny = rm.check_entry(cfg, rm.RiskState(open_exposure=49_950), symbol="AAPL", side=Side.BUY, entry=32_000,
                          stop=31_800, target=32_600, idempotency_key="k2", data_ok=True, qty_step=0.0001, min_order_value=100)
    assert not tiny.allowed and "platform minimum" in tiny.message   # Rs 50 left: below the ~$1 minimum


def test_whole_share_quantities_still_serialize_as_integers():
    from app.models import Trade
    from datetime import datetime as _dt
    t = Trade(id="t", symbol="X", side=Side.BUY, quantity=2, entry_price=1, exit_price=1, gross_pnl=0, charges={},
              net_pnl=0, exit_reason="target", strategy="s", opened_at=_dt.now(), closed_at=_dt.now())
    assert t.model_dump(mode="json")["quantity"] == 2 and isinstance(t.model_dump()["quantity"], int)
    assert t.model_copy(update={"quantity": 0.6214}).quantity == 0.6214
