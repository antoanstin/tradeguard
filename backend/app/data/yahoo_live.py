"""Today's real NSE prices from Yahoo Finance, for PAPER trading in real time.

Same engine interface as LiveMarket (it reuses its session, health and square-off logic);
only the data feed differs:
  * daily history: Yahoo daily candles (2 years, cached),
  * today's COMPLETED 5-minute candles: one batched Yahoo download (the forming candle is ignored),
  * last prices: the latest 1-minute close for every stock, one batched download.

Paper only. Yahoo is unofficial and can lag or rate-limit, so the engine will not open trades
when the market is closed, before 09:30, or when bars/quotes go stale (see LiveMarket.data_health).
"""
import logging
import threading
import time as _time
import warnings
from datetime import date, datetime, timedelta
from typing import Callable, Dict, List, Optional

from ..models import Candle
from . import yahoo
from .live import CLOSE, IST, OPEN, LiveMarket
from .universe import REAL_UNIVERSE

log = logging.getLogger("tradeguard.yahoo_live")
INDEX_NAMES = {"^NSEI": "NIFTY 50", "^NSEBANK": "NIFTY BANK"}


def _download(tickers: List[str], interval: str):
    import yfinance as yf
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return yf.download(tickers, period="1d", interval=interval, group_by="ticker",
                           auto_adjust=False, progress=False, threads=True)


def reset_yahoo_session() -> None:
    """Forget yfinance's shared session, cookie and crumb. yfinance keeps one per process; once
    Yahoo rejects it (e.g. after rate limiting) every download in this process keeps failing,
    while a fresh process works. The next download then starts a new session."""
    from yfinance.data import SingletonMeta, YfData
    with SingletonMeta._lock:
        SingletonMeta._instances.pop(YfData, None)


def _sub(df, ticker: str, many: bool):
    if not many:
        return df.droplevel(0, axis=1) if df.columns.nlevels > 1 else df
    return df[ticker]


class YahooLiveMarket(LiveMarket):
    kind = "live_yahoo"
    source = "Yahoo Finance (real-time, unofficial)"
    label = "REAL DATA · live today"
    is_live = True
    is_real = True
    feed_name = "Yahoo"
    max_quote_age = timedelta(seconds=90)
    max_bar_age = timedelta(minutes=12)
    BAR_REFRESH_SECONDS = 20

    def __init__(self, universe: Optional[List[Dict]] = None, now: Callable[[], datetime] = None,
                 background: bool = True, quote_every: float = 20.0, prefetch_fundamentals: bool = True):
        self.client = None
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
        self._last_bar_fetch = float("-inf")
        self.universe = universe or REAL_UNIVERSE
        self.tokens = {u["symbol"]: u["symbol"] for u in self.universe}
        self.tokens.update({s: s for s in INDEX_NAMES})
        self.meta: Dict[str, Dict] = {}
        self.daily: Dict[str, List[Candle]] = {}
        self.load_issues: Dict[str, str] = {}
        self._load_daily(self.now().date(), refresh=False)
        self._start_day(self.now().date())
        if prefetch_fundamentals:
            threading.Thread(target=self._prefetch_fundamentals, daemon=True).start()
        if background:
            threading.Thread(target=self._loop, daemon=True).start()

    # ---------------- history ----------------
    def _load_daily(self, today: date, refresh: bool) -> None:
        syms = [u["symbol"] for u in self.universe] + list(INDEX_NAMES)
        data = yahoo.fetch_candles(syms, "daily", refresh=refresh)
        meta, daily, issues = {}, {}, {}
        for u in self.universe + [{"symbol": s} for s in INDEX_NAMES]:
            sym = u["symbol"]
            candles = [c for c in data.get(sym, []) if datetime.fromtimestamp(c.time, IST).date() < today]
            daily[sym] = candles
            if not sym.startswith("^"):
                if len(candles) < 200:
                    issues[sym] = "insufficient daily history"
                else:
                    meta[sym] = dict(u)
        if not daily.get("^NSEI"):
            raise RuntimeError("Could not load NIFTY 50 from Yahoo Finance. Check the internet connection.")
        self.meta, self.daily, self.load_issues = meta, daily, issues
        self.index_daily = daily["^NSEI"]

    def _start_day(self, d: date):
        if self.day_number:  # a new calendar day while running: yesterday's close is now history
            try:
                self._load_daily(d, refresh=True)
            except Exception as e:
                log.warning("daily refresh failed: %s", e)
        super()._start_day(d)

    # ---------------- feed ----------------
    def _tickers(self) -> List[str]:
        return [yahoo.yahoo_symbol(s) for s in self.meta] + list(INDEX_NAMES)

    def _names(self) -> List[str]:
        return list(self.meta) + list(INDEX_NAMES)

    def refresh_quotes(self):
        tickers, names = self._tickers(), self._names()
        df = _download(tickers, "1m")
        prices: Dict[str, float] = {}
        for name, t in zip(names, tickers):
            try:
                closes = _sub(df, t, len(tickers) > 1)["Close"].dropna()
            except (KeyError, ValueError):
                continue
            if len(closes):
                prices[INDEX_NAMES.get(name, name)] = round(float(closes.iloc[-1]), 2)
        if "NIFTY 50" not in prices:
            raise RuntimeError("no NIFTY 50 quote")
        with self._lock:
            self._quotes = prices
            self._quote_time = self.now()
            self._error = None

    def refresh_bars(self):
        due = self._completed_bars_due()
        with self._lock:
            have = self._pending["count"] if self._pending else self.bar + 1
        if due <= have or _time.monotonic() - self._last_bar_fetch < self.BAR_REFRESH_SECONDS:
            return
        self._last_bar_fetch = _time.monotonic()
        n = self.now()
        cutoff = int(datetime.combine(n.date(), OPEN, IST).timestamp()) + due * 300  # end of last completed bar
        tickers, names = self._tickers(), self._names()
        df = _download(tickers, "5m")
        fresh: Dict[str, List[Candle]] = {}
        for name, t in zip(names, tickers):
            try:
                candles = yahoo._frame_to_candles(_sub(df, t, len(tickers) > 1))
            except (KeyError, ValueError):
                continue
            fresh[name] = [c for c in candles if c.time + 300 <= cutoff
                           and datetime.fromtimestamp(c.time, IST).date() == n.date()]
        if not fresh.get("^NSEI"):
            raise RuntimeError("no 5-minute NIFTY 50 bars yet")
        with self._lock:
            self._pending = {"count": len(fresh["^NSEI"]), "data": fresh}
            self._error = None

    def _reset_feed(self) -> None:
        log.warning("Yahoo downloads keep failing; starting a fresh Yahoo session")
        reset_yahoo_session()

    def info(self) -> Dict:
        n = self.now()
        return {"kind": self.kind, "label": self.label, "source": self.source, "is_real": True, "is_live": True,
                "symbols": len(self.meta), "skipped_symbols": self.load_issues, "sessions_total": None,
                "session_index": self.day_number, "finished": False, "health": self.data_health(),
                "market_open": n.weekday() < 5 and OPEN <= n.time() <= CLOSE,
                "notes": ["Today's real NSE prices from Yahoo Finance, at the real market pace (09:15-15:30 IST).",
                          "Paper only: virtual money. Yahoo is unofficial and can lag by a minute or more.",
                          "New trades start after 09:30; open positions are squared off at 15:15."]}
