"""Synthetic market used for Phase 1 paper trading.

THIS IS NOT REAL MARKET DATA. It is a seeded random-walk simulation with realistic-ish
volatility so the UI, risk manager and paper engine can be exercised end to end.
Each simulated session has 75 five-minute bars (09:15-15:30 IST). The engine advances
one bar per tick, so a "day" can pass in a few minutes.
"""
import math
import random
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List

from ..models import Candle
from .universe import DEMO_UNIVERSE as UNIVERSE, demo_fundamentals

IST = timezone(timedelta(hours=5, minutes=30))
BARS_PER_SESSION = 75
SQUARE_OFF_BAR = 72  # 15:15
HISTORY_DAYS = 260


def _next_weekday(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _ts(d: date, bar: int) -> int:
    t = datetime.combine(d, time(9, 15), IST) + timedelta(minutes=5 * bar)
    return int(t.timestamp())


class DemoMarket:
    kind = "demo"
    source = "demo-simulation"
    label = "DEMO DATA · simulated prices"
    is_live = False
    is_real = False
    square_off_bar = SQUARE_OFF_BAR
    finished = False

    def __init__(self, seed: int = 7):
        self.seed = seed
        self.rng = random.Random(seed)
        self.meta = {u["symbol"]: u for u in UNIVERSE}
        self.daily: Dict[str, List[Candle]] = {}
        self.session: Dict[str, List[Candle]] = {}
        self.session_plan: Dict[str, Dict] = {}
        self.index_daily: List[Candle] = []
        self.index_session: List[Candle] = []
        self.session_date = date(2026, 1, 1)
        self.bar = -1
        self.day_number = 0
        self.data_outage = False  # flip to simulate a feed failure
        self._build_history()
        self.start_session()

    # ---------- history ----------
    def _build_history(self):
        d = date(2025, 11, 1)
        days = []
        for _ in range(HISTORY_DAYS):
            d = _next_weekday(d)
            days.append(d)
        self.session_date = _next_weekday(days[-1])  # first live session is the day after history
        idx_returns = [self.rng.gauss(0.0004, 0.009) for _ in days]
        idx = 24000.0
        for i, day in enumerate(days):
            o = idx
            idx *= 1 + idx_returns[i]
            hi, lo = max(o, idx) * (1 + abs(self.rng.gauss(0, 0.003))), min(o, idx) * (1 - abs(self.rng.gauss(0, 0.003)))
            self.index_daily.append(Candle(time=_ts(day, 0), open=o, high=hi, low=lo, close=idx, volume=0))

        for u in UNIVERSE:
            sym = u["symbol"]
            illiquid = sym == "SMALLCAPX"
            beta = 0.5 if illiquid else self.rng.uniform(0.7, 1.3)
            idio = 0.035 if illiquid else self.rng.uniform(0.008, 0.016)
            drift = self.rng.gauss(0.0003, 0.0004)
            p = float(u["base"]) * math.exp(-drift * HISTORY_DAYS)
            base_vol = 40_000 if illiquid else self.rng.randint(2_000_000, 15_000_000)
            candles = []
            for i, day in enumerate(days):
                o = p * (1 + self.rng.gauss(0, 0.003))
                ret = drift + beta * idx_returns[i] + self.rng.gauss(0, idio)
                c = o * (1 + ret)
                hi = max(o, c) * (1 + abs(self.rng.gauss(0, idio / 2)))
                lo = min(o, c) * (1 - abs(self.rng.gauss(0, idio / 2)))
                v = int(base_vol * math.exp(self.rng.gauss(0, 0.35)))
                candles.append(Candle(time=_ts(day, 0), open=round(o, 2), high=round(hi, 2),
                                      low=round(lo, 2), close=round(c, 2), volume=v))
                p = c
            self.daily[sym] = candles
            self.meta[sym].update(beta=beta, idio=idio, base_vol=base_vol, illiquid=illiquid)

    # ---------- sessions ----------
    def start_session(self):
        """Begin a new trading day. Previous day's session is folded into daily history."""
        if self.bar >= 0:
            self._fold_session_into_daily()
            self.session_date = _next_weekday(self.session_date)
        self.day_number += 1
        self.bar = -1
        self.session = {s: [] for s in self.meta}
        self.index_session = []
        idx_trend = self.rng.gauss(0, 0.00012)  # ~0.9%/day sd
        self.session_plan = {"__INDEX__": {"trend": idx_trend, "vol": 0.0009,
                                           "last": self.index_daily[-1].close}}
        for sym, m in self.meta.items():
            # some days trend, most chop
            trend = self.rng.gauss(0, 0.00025) if self.rng.random() < 0.35 else self.rng.gauss(0, 0.00005)
            self.session_plan[sym] = {
                "trend": trend + m["beta"] * idx_trend,
                "vol": m["idio"] / math.sqrt(BARS_PER_SESSION) * 1.1,
                "last": self.daily[sym][-1].close * (1 + self.rng.gauss(0, 0.004)),
            }

    def advance(self) -> bool:
        """Add one 5-minute bar to every symbol. Returns False when the session is over."""
        if self.bar >= BARS_PER_SESSION - 1:
            return False
        self.bar += 1
        ts = _ts(self.session_date, self.bar)
        # U-shaped intraday volume profile
        vol_shape = 1.8 - 1.4 * math.sin(math.pi * self.bar / (BARS_PER_SESSION - 1))
        ip = self.session_plan["__INDEX__"]
        io = ip["last"]
        ic = io * (1 + ip["trend"] + self.rng.gauss(0, ip["vol"]))
        self.index_session.append(Candle(time=ts, open=io, high=max(io, ic), low=min(io, ic), close=ic, volume=0))
        ip["last"] = ic
        for sym, m in self.meta.items():
            plan = self.session_plan[sym]
            o = plan["last"]
            c = o * (1 + plan["trend"] + self.rng.gauss(0, plan["vol"]))
            hi = max(o, c) * (1 + abs(self.rng.gauss(0, plan["vol"] / 2)))
            lo = min(o, c) * (1 - abs(self.rng.gauss(0, plan["vol"] / 2)))
            v = int(m["base_vol"] / BARS_PER_SESSION * vol_shape * math.exp(self.rng.gauss(0, 0.3)))
            self.session[sym].append(Candle(time=ts, open=round(o, 2), high=round(hi, 2),
                                            low=round(lo, 2), close=round(c, 2), volume=v))
            plan["last"] = c
        return True

    def _fold_session_into_daily(self):
        for sym, bars in self.session.items():
            if not bars:
                continue
            self.daily[sym].append(Candle(
                time=_ts(self.session_date, 0), open=bars[0].open, close=bars[-1].close,
                high=max(b.high for b in bars), low=min(b.low for b in bars),
                volume=sum(b.volume for b in bars)))
        if self.index_session:
            b = self.index_session
            self.index_daily.append(Candle(time=_ts(self.session_date, 0), open=b[0].open, close=b[-1].close,
                                           high=max(x.high for x in b), low=min(x.low for x in b), volume=0))

    # ---------- accessors ----------
    @property
    def session_over(self) -> bool:
        return self.bar >= BARS_PER_SESSION - 1

    @property
    def sim_time(self) -> datetime:
        return datetime.fromtimestamp(_ts(self.session_date, max(self.bar, 0)) + (300 if self.bar >= 0 else 0), IST)

    def ltp(self, sym: str) -> float:
        bars = self.session.get(sym)
        return bars[-1].close if bars else self.daily[sym][-1].close

    def prev_close(self, sym: str) -> float:
        return self.daily[sym][-1].close

    def index_change_pct(self) -> float:
        if not self.index_session:
            return 0.0
        return (self.index_session[-1].close / self.index_daily[-1].close - 1) * 100

    def index_ltp(self) -> float:
        return self.index_session[-1].close if self.index_session else self.index_daily[-1].close

    def data_health(self) -> Dict:
        ok = not self.data_outage and self.bar >= 2
        reason = ("Data feed outage (simulated)" if self.data_outage
                  else "Waiting for first 15 minutes of data" if self.bar < 2 else "")
        return {"ok": ok, "reason": reason, "source": self.source, "is_live": self.is_live}

    # ---------- shared market interface (also implemented by ReplayMarket) ----------
    def fundamentals(self, sym: str) -> Dict:
        return demo_fundamentals(sym, self.seed)

    def symbol_health(self, sym: str) -> Dict:
        return {"ok": True, "issues": []}

    def banknifty(self):
        return None

    def info(self) -> Dict:
        return {"kind": self.kind, "label": self.label, "source": self.source, "is_real": False,
                "is_live": False, "symbols": len(self.meta), "sessions_total": None,
                "session_index": self.day_number, "finished": False}
