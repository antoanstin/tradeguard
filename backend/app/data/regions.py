"""Markets the historical replay can run on.

Everything market-specific lives here: exchange suffix on Yahoo, trading hours and time zone,
the index used as a market gauge, the stock list, trading costs and whether short selling is
realistic. The engine, strategy and risk manager stay market-agnostic.

Money is always in rupees. For US stocks, prices are converted to INR at the previous day's
USD/INR close, so the capital and risk limits on the Setup page keep their meaning.
"""
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as dtime
from datetime import timedelta, timezone, tzinfo
from typing import Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
    NEW_YORK: tzinfo = ZoneInfo("America/New_York")
except Exception:  # no tz database: fixed EST is wrong for half the year, so fail loudly when used
    NEW_YORK = None  # type: ignore

from ..core.charges import DEFAULT_RATES, ChargeRates, USChargeRates
from .universe import REAL_UNIVERSE

IST = timezone(timedelta(hours=5, minutes=30))

US_UNIVERSE: List[Dict] = [
    {"symbol": s, "name": n, "sector": sec} for s, n, sec in [
        # Apple, Tesla and the companies around them: big tech, their chip suppliers, other EV makers.
        ("AAPL", "Apple", "Consumer tech"), ("MSFT", "Microsoft", "Software"), ("GOOGL", "Alphabet (Google)", "Internet"),
        ("AMZN", "Amazon", "Internet"), ("META", "Meta Platforms", "Internet"), ("NFLX", "Netflix", "Internet"),
        ("ORCL", "Oracle", "Software"), ("ADBE", "Adobe", "Software"), ("CRM", "Salesforce", "Software"),
        ("NVDA", "NVIDIA", "Semiconductors"), ("AVGO", "Broadcom", "Semiconductors"), ("QCOM", "Qualcomm", "Semiconductors"),
        ("AMD", "Advanced Micro Devices", "Semiconductors"), ("INTC", "Intel", "Semiconductors"),
        ("MU", "Micron Technology", "Semiconductors"), ("TXN", "Texas Instruments", "Semiconductors"),
        ("TSM", "Taiwan Semiconductor (ADR)", "Semiconductors"),
        ("TSLA", "Tesla", "EV & Auto"), ("RIVN", "Rivian Automotive", "EV & Auto"), ("LCID", "Lucid Group", "EV & Auto"),
        ("NIO", "NIO (ADR)", "EV & Auto"), ("F", "Ford Motor", "EV & Auto"), ("GM", "General Motors", "EV & Auto"),
        ("UBER", "Uber Technologies", "Internet"), ("PLTR", "Palantir Technologies", "Software"),
    ]
]


@dataclass(frozen=True)
class Region:
    code: str                    # "NSE" | "US"
    kind: str                    # market.kind of its replay: "replay" | "replay_us"
    name: str
    label: str                   # header badge
    tz: tzinfo
    tz_name: str                 # IANA name for the browser
    tz_label: str
    yahoo_suffix: str
    cache_prefix: str            # keeps cache files and archived candles of different markets apart
    open_time: dtime
    square_off: dtime
    index: str
    index_name: str
    index2: str
    index2_name: str
    universe: List[Dict] = field(default_factory=list)
    fx_ticker: Optional[str] = None   # Yahoo ticker quoting INR per 1 unit of the market currency
    currency: str = "INR"
    allow_shorts: bool = True
    charge_rates: ChargeRates = DEFAULT_RATES
    qty_step: float = 1               # 1 = whole shares only; 0.0001 = fractional shares
    min_order_value: float = 0        # smallest order the platform accepts, in INR
    data_ready_note: str = ""

    def yahoo_ticker(self, sym: str) -> str:
        return sym if sym.startswith("^") or "=" in sym else f"{sym}{self.yahoo_suffix}"

    def cache_key(self, sym: str) -> str:
        return f"{self.cache_prefix}{sym}"

    def market_date(self, ts: int):
        return datetime.fromtimestamp(ts, self.tz).date()

    def daily_date(self, ts: int):
        """Trading date of a DAILY candle. Yahoo stamps these at midnight (UTC or exchange time); midnight
        UTC is the previous evening in New York, so read the date at midday instead of at the stamp."""
        return self.market_date(ts + 12 * 3600)


NSE = Region(
    code="NSE", kind="replay", name="India (NSE)", label="REAL DATA · historical replay",
    tz=IST, tz_name="Asia/Kolkata", tz_label="IST", yahoo_suffix=".NS", cache_prefix="",
    open_time=dtime(9, 15), square_off=dtime(15, 15),
    index="^NSEI", index_name="NIFTY 50", index2="^NSEBANK", index2_name="NIFTY BANK",
    universe=REAL_UNIVERSE,
    data_ready_note="New days appear after each market close (about 4-5 PM IST, Mon-Fri).",
)

US = Region(
    code="US", kind="replay_us", name="United States (NYSE/Nasdaq)", label="REAL DATA · US replay",
    tz=NEW_YORK, tz_name="America/New_York", tz_label="ET", yahoo_suffix="", cache_prefix="US_",
    open_time=dtime(9, 30), square_off=dtime(15, 45),
    index="^GSPC", index_name="S&P 500", index2="^NDX", index2_name="NASDAQ 100",
    universe=US_UNIVERSE, fx_ticker="INR=X", currency="USD",
    # Indian residents reach US stocks through overseas (LRS) accounts, which are cash accounts:
    # no short selling. Paper trading follows the same rule.
    allow_shorts=False, charge_rates=USChargeRates(),
    # US platforms (including Indian LRS ones) sell fractional shares, typically from about $1 per order.
    qty_step=0.0001, min_order_value=100.0,
    data_ready_note="New days appear after each US market close (about 2:30-3:30 AM IST, Tue-Sat).",
)

REGIONS = {r.code: r for r in (NSE, US)}
BY_KIND = {r.kind: r for r in (NSE, US)}
