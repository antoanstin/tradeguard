"""Historical replay on REAL market data (Yahoo Finance): NSE, or US stocks (see data/regions.py).

Replays past trading sessions one 5-minute bar at a time through the same engine,
risk manager and paper broker used everywhere else. While replaying session D, the
engine only sees daily candles before D and intraday bars of D up to the current bar,
so there is no look-ahead in prices.

US prices are converted to INR at the previous day's USD/INR close, so all money in the
app stays in rupees.

Known limitation: fundamentals are the latest available, not as they were on D.
"""
import bisect
import logging
import threading
from collections import defaultdict
from datetime import date, datetime
from typing import Dict, List, Optional

from ..models import Candle
from . import yahoo
from .quality import check_candles
from .regions import NSE, Region

log = logging.getLogger("tradeguard.replay")
IST = yahoo.IST
NIFTY, BANKNIFTY = NSE.index, NSE.index2
MIN_SESSION_BARS = 70   # treat sessions with fewer index bars as incomplete
MIN_DAILY_HISTORY = 200
MISMATCH_PCT = 0.03     # intraday vs daily close disagreement that counts as a data mismatch
MAX_OPEN_GAP_PCT = 20.0 # first bar vs previous close; beyond this the data is treated as suspect


def _ist_date(ts: int) -> date:
    return datetime.fromtimestamp(ts, IST).date()


def _scale(c: Candle, f: float) -> Candle:
    return Candle(time=c.time, open=round(c.open * f, 2), high=round(c.high * f, 2), low=round(c.low * f, 2),
                  close=round(c.close * f, 2), volume=c.volume)


class ReplayMarket:
    is_live = False
    is_real = True

    def __init__(self, universe: Optional[List[Dict]] = None, start_date: Optional[str] = None,
                 refresh: bool = False, prefetch_fundamentals: bool = True, region: Region = NSE):
        if region.tz is None:
            raise RuntimeError("Time zone data is missing (install the 'tzdata' package).")
        self.region = region
        self.kind, self.label = region.kind, region.label
        self.source = "Yahoo Finance (historical replay)" if region is NSE else f"Yahoo Finance ({region.name}, historical replay)"
        self.index_name, self.index2_name = region.index_name, region.index2_name
        self.allow_shorts, self.charge_rates = region.allow_shorts, region.charge_rates
        self.qty_step, self.min_order_value = region.qty_step, region.min_order_value
        self._idx, self._idx2 = region.index, region.index2
        universe = universe or region.universe
        syms = [u["symbol"] for u in universe]
        extra = [region.fx_ticker] if region.fx_ticker else []
        daily = yahoo.fetch_candles(syms + [self._idx, self._idx2] + extra, "daily", refresh, region=region)
        intra = yahoo.fetch_candles(syms + [self._idx, self._idx2], "intraday", refresh, region=region)
        if self._idx not in daily or self._idx not in intra:
            raise RuntimeError(f"Could not load {region.index_name} data from Yahoo Finance; check your internet connection.")
        self._fx: List = []  # [(date, INR per unit)] sorted, for converting prices to rupees
        if region.fx_ticker:
            from datetime import timezone as _tz
            fx = daily.pop(region.fx_ticker, [])
            if not fx:
                raise RuntimeError(f"Could not load the {region.currency}/INR exchange rate from Yahoo Finance.")
            self._fx = sorted((datetime.fromtimestamp(c.time + 12 * 3600, _tz.utc).date(), c.close) for c in fx if c.close > 0)
            self._fx_dates = [d for d, _ in self._fx]
            daily = {s: self._to_inr(cs, daily=True) for s, cs in daily.items() if not s.startswith("^")} | \
                    {s: cs for s, cs in daily.items() if s.startswith("^")}
            intra = {s: self._to_inr(cs) for s, cs in intra.items() if not s.startswith("^")} | \
                    {s: cs for s, cs in intra.items() if s.startswith("^")}

        self.load_issues: Dict[str, str] = {}
        self.meta: Dict[str, Dict] = {}
        for u in universe:
            s = u["symbol"]
            if len(daily.get(s, [])) < MIN_DAILY_HISTORY:
                self.load_issues[s] = "insufficient daily history"
            elif not intra.get(s):
                self.load_issues[s] = "no intraday data"
            else:
                self.meta[s] = dict(u)
        self._daily_full = {s: daily[s] for s in list(self.meta) + [self._idx, self._idx2] if s in daily}
        self._daily_dates = {s: [region.daily_date(c.time) for c in cs] for s, cs in self._daily_full.items()}
        self._intra: Dict[str, Dict[date, Dict[int, Candle]]] = defaultdict(lambda: defaultdict(dict))
        for s, cs in intra.items():
            for c in cs:
                self._intra[s][region.market_date(c.time)][c.time] = c

        self.adjustments: Dict[str, str] = {}
        for sym in list(self.meta):
            self._reconcile(sym)

        today = datetime.now(region.tz).date()
        self.sessions: List[date] = sorted(d for d, bars in self._intra[self._idx].items()
                                           if len(bars) >= MIN_SESSION_BARS and d < today)
        if not self.sessions:
            raise RuntimeError("No complete intraday sessions available for replay.")
        self.si = 0
        if start_date:
            sd = date.fromisoformat(start_date)
            self.si = max(0, min(bisect.bisect_left(self.sessions, sd), len(self.sessions) - 1))

        self.end_si = len(self.sessions) - 1
        self.finished = False
        self.data_outage = False
        self.day_number = 0
        self.bar = -1
        self.seed = 0
        self._fund: Dict[str, Dict] = {}
        self._fund_lock = threading.Lock()
        self._load_session()
        if prefetch_fundamentals:
            threading.Thread(target=self._prefetch_fundamentals, daemon=True).start()

    # ---------- currency ----------
    def fx_rate(self, d: date) -> float:
        """INR per unit of the market currency for session d: the last close BEFORE d (no look-ahead)."""
        if not self._fx:
            return 1.0
        k = bisect.bisect_left(self._fx_dates, d)
        return self._fx[max(k - 1, 0)][1]

    def _to_inr(self, candles: List[Candle], daily: bool = False) -> List[Candle]:
        day = self.region.daily_date if daily else self.region.market_date
        return [_scale(c, self.fx_rate(day(c.time))) for c in candles]

    # ---------- data reconciliation ----------
    def _reconcile(self, sym: str):
        """Yahoo sometimes adjusts daily candles for splits/bonuses but not intraday ones (or vice versa).
        Compare each day's last 5-min close with that day's daily close. NSE's official close is a
        30-minute weighted average, so small gaps are normal; large ones mean a mismatch."""
        dclose = {d: c.close for d, c in zip(self._daily_dates[sym], self._daily_full[sym])}
        off = {}
        for d, bars in self._intra[sym].items():
            if d in dclose and bars:
                last = bars[max(bars)].close
                r = dclose[d] / last if last else 0
                if abs(r - 1) > MISMATCH_PCT:
                    off[d] = r
        if not off:
            return
        factor = sorted(off.values())[len(off) // 2]
        # rescale only split/bonus-sized, steady factors; anything else is unexplained -> drop those days
        consistent = abs(factor - 1) > 0.10 and all(abs(r / factor - 1) < 0.02 for r in off.values())
        for d in off:
            if consistent:
                self._intra[sym][d] = {t: Candle(time=c.time, open=round(c.open * factor, 2), high=round(c.high * factor, 2),
                                                 low=round(c.low * factor, 2), close=round(c.close * factor, 2),
                                                 volume=int(c.volume / factor))
                                       for t, c in self._intra[sym][d].items()}
            else:
                del self._intra[sym][d]
        self.adjustments[sym] = (f"intraday prices rescaled x{factor:.3f} on {len(off)} day(s) to match "
                                 f"corporate-action-adjusted daily data" if consistent
                                 else f"{len(off)} day(s) dropped: intraday and daily prices disagree")
        log.warning("%s: %s", sym, self.adjustments[sym])

    # ---------- sessions ----------
    def _load_session(self):
        d = self.sessions[self.si]
        self.session_date = d
        self.day_number += 1
        self.bar = -1
        self.timeline = sorted(self._intra[self._idx][d])
        self.square_off_bar = next((i for i, t in enumerate(self.timeline)
                                    if datetime.fromtimestamp(t, self.region.tz).time() >= self.region.square_off), len(self.timeline) - 3)
        self.daily = {}
        for s in list(self.meta) + [self._idx, self._idx2]:
            if s in self._daily_full:
                k = bisect.bisect_left(self._daily_dates[s], d)
                self.daily[s] = self._daily_full[s][:k]
        self.session: Dict[str, List[Candle]] = {s: [] for s in self.meta}
        self.index_session: List[Candle] = []
        self.bank_session: List[Candle] = []
        self.index_daily = self.daily.get(self._idx, [])

    def reset(self, start_index: int = 0, end_index: Optional[int] = None):
        """Rewind to session `start_index` and stop after `end_index` (inclusive). Used by backtests."""
        self.si = max(0, min(start_index, len(self.sessions) - 1))
        self.end_si = len(self.sessions) - 1 if end_index is None else max(self.si, min(end_index, len(self.sessions) - 1))
        self.finished = False
        self.data_outage = False
        self.day_number = 0
        self._profile_cache = None
        self._load_session()

    def start_session(self):
        if self.bar >= 0:
            if self.si + 1 > self.end_si:
                self.finished = True
                return
            self.si += 1
        self._load_session()

    def advance(self) -> bool:
        if self.finished or self.bar >= len(self.timeline) - 1:
            return False
        self.bar += 1
        ts = self.timeline[self.bar]
        d = self.session_date
        for s in self.meta:
            c = self._intra[s][d].get(ts)
            if c:
                self.session[s].append(c)
        self.index_session.append(self._intra[self._idx][d][ts])
        bc = self._intra[self._idx2][d].get(ts) if self._idx2 in self._intra else None
        if bc:
            self.bank_session.append(bc)
        return True

    @property
    def session_over(self) -> bool:
        return self.bar >= len(self.timeline) - 1

    @property
    def sim_time(self) -> datetime:
        if self.bar < 0:
            return datetime.combine(self.session_date, self.region.open_time, self.region.tz)
        return datetime.fromtimestamp(self.timeline[self.bar] + 300, self.region.tz)

    # ---------- prices ----------
    def ltp(self, sym: str) -> float:
        bars = self.session.get(sym)
        return bars[-1].close if bars else self.daily[sym][-1].close

    def prev_close(self, sym: str) -> float:
        return self.daily[sym][-1].close

    def index_ltp(self) -> float:
        return self.index_session[-1].close if self.index_session else self.index_daily[-1].close

    def index_change_pct(self) -> float:
        if not self.index_session or not self.index_daily:
            return 0.0
        return (self.index_session[-1].close / self.index_daily[-1].close - 1) * 100

    def banknifty(self) -> Optional[Dict]:
        bd = self.daily.get(self._idx2)
        if not bd:
            return None
        ltp = self.bank_session[-1].close if self.bank_session else bd[-1].close
        return {"ltp": round(ltp, 2), "change_pct": round((ltp / bd[-1].close - 1) * 100, 2)}

    # ---------- health ----------
    def data_health(self) -> Dict:
        if self.data_outage:
            ok, reason = False, "Data feed outage (simulated)"
        elif self.finished:
            ok, reason = False, "Replay finished: no more historical sessions"
        elif self.bar < 2:
            ok, reason = False, "Waiting for first 15 minutes of data"
        else:
            ok, reason = True, ""
        return {"ok": ok, "reason": reason, "source": self.source, "is_live": False}

    def symbol_health(self, sym: str) -> Dict:
        res = check_candles(self.session.get(sym, []), expected=self.bar + 1) if self.bar >= 0 else {"ok": True, "issues": []}
        if len(self.daily.get(sym, [])) < MIN_DAILY_HISTORY:
            res = {"ok": False, "issues": res["issues"] + ["insufficient daily history"]}
        bars = self.session.get(sym)
        if bars and self.daily.get(sym):
            gap = abs(bars[0].open / self.daily[sym][-1].close - 1) * 100
            if gap > MAX_OPEN_GAP_PCT:
                res = {"ok": False, "issues": res["issues"] + [f"{gap:.0f}% gap vs previous close (possible unadjusted split)"]}
        return res

    # ---------- fundamentals ----------
    def _prefetch_fundamentals(self):
        for s in list(self.meta):
            if s not in self._fund:
                f = yahoo.fetch_fundamentals(s, region=self.region)
                if self._fx:
                    f = self._fund_to_inr(f)
                with self._fund_lock:
                    self._fund[s] = f

    def _fund_to_inr(self, f: Dict) -> Dict:
        r = self._fx[-1][1]
        cv = lambda v: round(v * r, 1) if isinstance(v, (int, float)) else v
        return {**f, "market_cap_cr": cv(f.get("market_cap_cr")),
                "quarters": [{**q, "revenue_cr": cv(q.get("revenue_cr")), "net_profit_cr": cv(q.get("net_profit_cr"))}
                             for q in f.get("quarters") or []],
                "currency_note": f"Converted from {self.region.currency} at ₹{r:.2f} per {self.region.currency}"}

    def fundamentals(self, sym: str) -> Dict:
        with self._fund_lock:
            f = self._fund.get(sym)
        if f is None:
            return {"is_demo": False, "available": False, "pending": True, "source": "Yahoo Finance", "quarters": [],
                    "revenue_growth_yoy_pct": None, "profit_growth_yoy_pct": None, "debt_to_equity": None,
                    "eps": None, "pe_ratio": None, "operating_cash_flow_positive": None}
        return f

    def info(self) -> Dict:
        notes = (["Prices are real historical NSE data (Yahoo Finance) replayed bar by bar."] if self.region is NSE else
                 [f"Prices are real historical {self.region.name} data (Yahoo Finance) replayed bar by bar, "
                  f"converted to rupees at the previous day's {self.region.currency}/INR rate "
                  f"(now ₹{self.fx_rate(self.session_date):.2f}).",
                  "No short selling: US stocks bought from India through an overseas (LRS) account sit in a cash account.",
                  "Trading costs are an assumed low-cost platform (0.05% per order + GST, SEC fee). Check your platform's rates."])
        return {"kind": self.kind, "label": self.label, "source": self.source, "is_real": True, "is_live": False,
                "market": self.region.code, "market_name": self.region.name, "currency": self.region.currency,
                "fx_rate": round(self.fx_rate(self.session_date), 4) if self._fx else None,
                "index_name": self.index_name, "data_ready_note": self.region.data_ready_note,
                "symbols": len(self.meta), "skipped_symbols": self.load_issues, "adjustments": self.adjustments,
                "sessions_total": len(self.sessions), "session_index": self.si + 1,
                "first_session": str(self.sessions[0]), "last_session": str(self.sessions[-1]),
                "finished": self.finished, "fundamentals_loaded": len(self._fund),
                "notes": notes + [
                          "Fundamentals are the latest available, not as of the replayed date.",
                          "Replay is not live trading; Yahoo data is unofficial and can contain errors."]}
