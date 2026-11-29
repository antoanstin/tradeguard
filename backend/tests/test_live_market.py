from datetime import date, datetime, time, timedelta

import httpx
import pytest

from app.brokers.kite import IST, KiteClient
from app.data.live import LiveMarket

CSV = ("instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
       "408065,1594,INFY,INFOSYS,0,,0,0.05,1,EQ,NSE,NSE\n"
       "256265,1001,NIFTY 50,NIFTY 50,0,,0,0,0,EQ,INDICES,NSE\n"
       "260105,1016,NIFTY BANK,NIFTY BANK,0,,0,0,0,EQ,INDICES,NSE\n"
       "999,1,INFY-BE,INFOSYS,0,,0,0.05,1,EQ,NSE,NSE\n")
TODAY = date(2026, 12, 1)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def handler(req: httpx.Request) -> httpx.Response:
    p = req.url.path
    if p == "/instruments/NSE":
        return httpx.Response(200, text=CSV, headers={"content-type": "text/csv"})
    if p.startswith("/instruments/historical/"):
        _, _, _, token, interval = p.split("/")
        frm = datetime.strptime(req.url.params["from"], "%Y-%m-%d %H:%M:%S")
        to = datetime.strptime(req.url.params["to"], "%Y-%m-%d %H:%M:%S")
        rows = []
        if interval == "day":
            d = frm.date()
            while d <= to.date() + timedelta(days=1):       # deliberately returns one extra (today) row
                if d.weekday() < 5:
                    rows.append([f"{d}T00:00:00+0530", 100, 101, 99, 100.5, 1_000_000])
                d += timedelta(days=1)
        else:
            t = datetime.combine(TODAY, time(9, 15))
            while t <= to:                                   # includes the still-forming candle
                rows.append([t.strftime("%Y-%m-%dT%H:%M:%S+0530"), 100, 100.4, 99.8, 100.2, 5000])
                t += timedelta(minutes=5)
        return httpx.Response(200, json={"status": "success", "data": {"candles": rows}})
    if p == "/quote/ltp":
        return httpx.Response(200, json={"status": "success", "data": {
            k: {"last_price": 101.0} for k in req.url.params.get_list("i")}})
    return httpx.Response(404, json={"status": "error", "message": p})


@pytest.fixture
def mk():
    clock = Clock(datetime.combine(TODAY, time(10, 2), IST))
    client = KiteClient("k", "s", access_token="t", transport=httpx.MockTransport(handler), min_interval=0, sleep=lambda s: None)
    m = LiveMarket(client, universe=[{"symbol": "INFY", "name": "Infosys", "sector": "IT"}], now=clock, background=False,
                   prefetch_fundamentals=False)
    return m, clock


def test_tokens_and_history_never_include_today(mk):
    m, _ = mk
    assert m.tokens == {"INFY": 408065, "^NSEI": 256265, "^NSEBANK": 260105}   # INFY-BE ignored
    assert all(datetime.fromtimestamp(c.time, IST).date() < TODAY for c in m.daily["INFY"])


def test_only_completed_bars_are_used(mk):
    m, _ = mk
    m.refresh_bars(); m.refresh_quotes(); m.advance()
    # 10:02 -> bars 09:15 .. 09:55 are complete (9); the 10:00 candle is still forming
    assert len(m.session["INFY"]) == 9 and m.bar == 8
    assert datetime.fromtimestamp(m.session["INFY"][-1].time, IST).time() == time(9, 55)
    assert m.data_health()["ok"] and m.ltp("INFY") == 101.0


def test_stale_data_blocks_trading(mk):
    m, clock = mk
    m.refresh_bars(); m.refresh_quotes(); m.advance()
    clock.t += timedelta(minutes=12)          # refresh thread stalled
    h = m.data_health()
    assert not h["ok"] and "stale" in h["reason"]


def test_closed_market_and_end_of_day(mk):
    m, clock = mk
    clock.t = datetime.combine(TODAY, time(15, 31), IST)
    assert not m.data_health()["ok"] and "closed" in m.data_health()["reason"]
    assert m.session_over
    m.start_session()
    assert not m.session_over                 # end-of-day runs once
    clock.t = datetime.combine(TODAY + timedelta(days=1), time(9, 10), IST)
    m.advance()
    assert m.session_date == TODAY + timedelta(days=1) and m.bar == -1
