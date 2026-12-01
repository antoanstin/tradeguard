"""Live NSE market data from Zerodha Kite (needs the Kite Connect plan that includes data).

Same interface as DemoMarket/ReplayMarket, so the engine, strategy and risk manager run
unchanged. A background thread refreshes data so the engine (and the STOP ALL button) are
never blocked by network calls:
  * today's COMPLETED 5-minute candles (the candle still forming is ignored),
  * last traded prices (one batched quote call every few seconds).
Daily history comes from Kite too, so live prices and history use the same (unadjusted) basis.

Data is considered unreliable -- and the engine will not open trades -- when the market is
closed, before 09:30, when the newest candle is more than 10 minutes old, when quotes are
older than 30 seconds, or after any failed refresh.
"""
import csv
import io
import logging
import threading
import time as _time
from datetime import date, datetime, time, timedelta
from typing import Callable, Dict, List, Optional

from ..models import Candle
from . import yahoo
from .quality import check_candles
from .universe import REAL_UNIVERSE

log = logging.getLogger("tradeguard.live")
IST = yahoo.IST
OPEN, CLOSE = time(9, 15), time(15, 30)
INDEX_SYMBOLS = {"NIFTY 50": "^NSEI", "NIFTY BANK": "^NSEBANK"}
MAX_BAR_AGE = timedelta(minutes=10)
MAX_QUOTE_AGE = timedelta(seconds=30)


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")


def _candles(rows: List[list]) -> List[Candle]:
    return [Candle(time=int(_parse_ts(r[0]).timestamp()), open=r[1], high=r[2], low=r[3], close=r[4], volume=int(r[5]))
            for r in rows]


class LiveMarket:
    kind = "live"
    source = "Zerodha Kite (live)"
    label = "LIVE DATA · Zerodha"
    is_live = True
    is_real = True
    square_off_bar = 71        # the 15:10-15:15 bar; square-off runs once it completes at 15:15
    seed = 0
    feed_name = "Zerodha"
    max_quote_age = MAX_QUOTE_AGE
    max_bar_age = MAX_BAR_AGE

    def __init__(self, client, universe: Optional[List[Dict]] = None, now: Callable[[], datetime] = None,
                 background: bool = True, quote_every: float = 5.0, history_days: int = 420,
                 prefetch_fundamentals: bool = True):
        self.client = client
        self.now = now or (lambda: datetime.now(IST))
        self.quote_every = quote_every
        self.data_outage = False
        self.finished = False
        self.day_number = 0
        self._lock = threading.Lock()
        self._error: Optional[str] = None
        self._quotes: Dict[str, float] = {}
        self._quote_time: Optional[datetime] = None
        self._eod_done = False
        self._fund: Dict[str, Dict] = {}

        universe = universe or REAL_UNIVERSE
        tokens = self._load_tokens([u["symbol"] for u in universe])
        self.tokens = tokens
        self.meta: Dict[str, Dict] = {}
        self.daily: Dict[str, List[Candle]] = {}
        self.load_issues: Dict[str, str] = {}
        today = self.now().date()
        start = datetime.combine(today - timedelta(days=history_days), time(0, 0))
        end = datetime.combine(today - timedelta(days=1), time(23, 59))
        for u in universe + [{"symbol": s} for s in INDEX_SYMBOLS.values()]:
            sym = u["symbol"]
            if sym not in tokens:
                self.load_issues[sym] = "not found in Zerodha instrument list"
                continue
            rows = client.historical(tokens[sym], "day", start, end)
            candles = [c for c in _candles(rows) if datetime.fromtimestamp(c.time, IST).date() < today]
            self.daily[sym] = candles
            if not sym.startswith("^"):
                if len(candles) < 200:
                    self.load_issues[sym] = "insufficient daily history"
                else:
                    self.meta[sym] = dict(u)
        if "^NSEI" not in self.daily or not self.daily["^NSEI"]:
            raise RuntimeError("Could not load NIFTY 50 from Zerodha. Is the Kite Connect data plan active?")
        self.index_daily = self.daily["^NSEI"]
        self._start_day(today)
        if prefetch_fundamentals:
            threading.Thread(target=self._prefetch_fundamentals, daemon=True).start()
        if background:
            threading.Thread(target=self._loop, daemon=True).start()

    # ---------------- setup ----------------
    def _load_tokens(self, symbols: List[str]) -> Dict[str, int]:
        text = self.client.instruments_csv("NSE")
        want = set(symbols)
        out: Dict[str, int] = {}
        for row in csv.DictReader(io.StringIO(text)):
            ts = row.get("tradingsymbol", "")
            if row.get("segment") == "INDICES" and ts in INDEX_SYMBOLS:
                out[INDEX_SYMBOLS[ts]] = int(row["instrument_token"])
            elif ts in want and row.get("instrument_type") == "EQ":
                out[ts] = int(row["instrument_token"])
        return out

    def _prefetch_fundamentals(self):
        for s in list(self.meta):
            try:
                self._fund[s] = yahoo.fetch_fundamentals(s)
            except Exception as e:  # fundamentals are optional context; never block trading data
                log.warning("fundamentals %s: %s", s, e)

    def _start_day(self, d: date):
        self.session_date = d
        self.day_number += 1
        self.bar = -1
        self.session: Dict[str, List[Candle]] = {s: [] for s in self.meta}
        self.index_session: List[Candle] = []
        self.bank_session: List[Candle] = []
        self._pending: Optional[Dict] = None
        self._eod_done = False
        self._profile_cache = None

    # ---------------- background refresh ----------------
    # After a failed refresh, wait longer before the next try (2 s doubling to 2 min), and every
    # RESET_AFTER_FAILURES failures in a row ask the feed to reconnect from scratch.
    RETRY_MAX_SECONDS = 120.0
    RESET_AFTER_FAILURES = 3

    def _loop(self):
        while True:
            _time.sleep(self._poll_once())

    def _poll_once(self) -> float:
        """One refresh attempt. Returns how long to sleep before the next one."""
        if not hasattr(self, "_fails"):
            self._fails, self._last_quote = 0, float("-inf")
        try:
            if _time.monotonic() - self._last_quote >= self.quote_every and self._market_open():
                self.refresh_quotes()
                self._last_quote = _time.monotonic()
            self.refresh_bars()
            if self._fails:
                log.info("%s data feed recovered after %d failed refresh(es)", self.feed_name, self._fails)
            self._fails = 0
            return 2.0
        except Exception as e:
            self._fails += 1
            with self._lock:
                self._error = f"{type(e).__name__}: {e}"
            log.warning("live refresh failed (%d in a row): %s", self._fails, e)
            if self._fails % self.RESET_AFTER_FAILURES == 0:
                try:
                    self._reset_feed()
                except Exception as re:
                    log.warning("feed reset failed: %s", re)
            return min(2.0 * 2 ** self._fails, self.RETRY_MAX_SECONDS)

    def _reset_feed(self) -> None:
        """Reconnect the data feed after repeated failures. Kite sessions need a new login, so no-op here."""

    def _market_open(self) -> bool:
        n = self.now()
        return n.weekday() < 5 and OPEN <= n.time() <= CLOSE

    def _completed_bars_due(self) -> int:
        n = self.now()
        if n.date() != self.session_date or n.time() < OPEN:
            return 0
        mins = (datetime.combine(n.date(), min(n.time(), CLOSE)) - datetime.combine(n.date(), OPEN)).seconds // 60
        return min(mins // 5, 75)

    def refresh_quotes(self):
        prices = self.client.ltp(list(self.meta) + ["NIFTY 50", "NIFTY BANK"])
        with self._lock:
            self._quotes = prices
            self._quote_time = self.now()
            self._error = None

    def refresh_bars(self):
        due = self._completed_bars_due()
        with self._lock:
            have = self._pending["count"] if self._pending else self.bar + 1
        if due <= have:
            return
        n = self.now()
        start = datetime.combine(n.date(), OPEN)
        cutoff = int(datetime.combine(n.date(), OPEN, IST).timestamp()) + due * 300  # end of last completed bar
        fresh: Dict[str, List[Candle]] = {}
        for sym in list(self.meta) + ["^NSEI", "^NSEBANK"]:
            if sym not in self.tokens:
                continue
            rows = self.client.historical(self.tokens[sym], "5minute", start, n.replace(tzinfo=None))
            fresh[sym] = [c for c in _candles(rows) if c.time + 300 <= cutoff]
        with self._lock:
            self._pending = {"count": due, "data": fresh}
            self._error = None

    # ---------------- engine interface ----------------
    def advance(self) -> bool:
        n = self.now()
        if n.date() != self.session_date:
            self._start_day(n.date())
        with self._lock:
            pend, self._pending = self._pending, None
        if not pend:
            return False
        data = pend["data"]
        for sym in self.meta:
            self.session[sym] = data.get(sym, self.session.get(sym, []))
        self.index_session = data.get("^NSEI", self.index_session)
        self.bank_session = data.get("^NSEBANK", self.bank_session)
        self.bar = max(len(self.index_session), 1) - 1 if self.index_session else -1
        return True

    def start_session(self):
        self._eod_done = True  # stay closed until the date changes (advance() rolls the day)

    @property
    def session_over(self) -> bool:
        n = self.now()
        return n.date() == self.session_date and n.time() >= CLOSE and not self._eod_done

    @property
    def sim_time(self) -> datetime:
        return self.now()

    def ltp(self, sym: str) -> float:
        with self._lock:
            q = self._quotes.get(sym)
            fresh = self._quote_time and self.now() - self._quote_time <= self.max_quote_age
        if q and fresh:
            return float(q)
        bars = self.session.get(sym)
        return bars[-1].close if bars else self.daily[sym][-1].close

    def prev_close(self, sym: str) -> float:
        return self.daily[sym][-1].close

    def index_ltp(self) -> float:
        with self._lock:
            q = self._quotes.get("NIFTY 50")
        return float(q) if q else (self.index_session[-1].close if self.index_session else self.index_daily[-1].close)

    def index_change_pct(self) -> float:
        return (self.index_ltp() / self.index_daily[-1].close - 1) * 100

    def banknifty(self) -> Optional[Dict]:
        bd = self.daily.get("^NSEBANK")
        if not bd:
            return None
        with self._lock:
            q = self._quotes.get("NIFTY BANK")
        ltp = float(q) if q else (self.bank_session[-1].close if self.bank_session else bd[-1].close)
        return {"ltp": round(ltp, 2), "change_pct": round((ltp / bd[-1].close - 1) * 100, 2)}

    def data_health(self) -> Dict:
        n = self.now()
        with self._lock:
            err, qt = self._error, self._quote_time
        reason = ""
        if self.data_outage:
            reason = "Data feed outage (simulated)"
        elif n.weekday() >= 5 or not (OPEN <= n.time() <= CLOSE):
            reason = "Market is closed"
        elif err:
            reason = f"{self.feed_name} data refresh failed ({err})"
        elif self.bar < 2:
            reason = "Waiting for the first 15 minutes of live data"
        elif self.index_session and n - datetime.fromtimestamp(self.index_session[-1].time + 300, IST) > self.max_bar_age:
            reason = "Latest 5-minute candle is stale"
        elif not qt or n - qt > self.max_quote_age:
            reason = "Live quotes are stale"
        return {"ok": not reason, "reason": reason, "source": self.source, "is_live": True}

    def symbol_health(self, sym: str) -> Dict:
        res = check_candles(self.session.get(sym, []), expected=self.bar + 1) if self.bar >= 0 else {"ok": True, "issues": []}
        bars = self.session.get(sym)
        if bars and self.daily.get(sym):
            gap = abs(bars[0].open / self.daily[sym][-1].close - 1) * 100
            if gap > 20:
                res = {"ok": False, "issues": res["issues"] + [f"{gap:.0f}% gap vs previous close"]}
        return res

    def fundamentals(self, sym: str) -> Dict:
        f = self._fund.get(sym)
        if f is None:
            return {"is_demo": False, "available": False, "pending": True, "source": "Yahoo Finance", "quarters": [],
                    "revenue_growth_yoy_pct": None, "profit_growth_yoy_pct": None, "debt_to_equity": None,
                    "eps": None, "pe_ratio": None, "operating_cash_flow_positive": None}
        return f

    def info(self) -> Dict:
        return {"kind": self.kind, "label": self.label, "source": self.source, "is_real": True, "is_live": True,
                "symbols": len(self.meta), "skipped_symbols": self.load_issues, "sessions_total": None,
                "session_index": self.day_number, "finished": False, "health": self.data_health(),
                "notes": ["Real-time prices from Zerodha. Orders are only placed when you approve them."]}
