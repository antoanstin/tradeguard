"""Yahoo Finance fetcher (via yfinance) with an on-disk cache.

Use: research, backtests and historical replay. NOT for live execution:
- unofficial API that can change or rate-limit without notice,
- NSE quotes are delayed,
- 5-minute history only goes back ~60 days.
Live data will come from the broker API (Angel One SmartAPI / Kite Connect) in Phase 7.
"""
import json
import logging
import math
import os
import time
import warnings
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from ..models import Candle

log = logging.getLogger("tradeguard.yahoo")
IST = timezone(timedelta(hours=5, minutes=30))
CACHE_DIR = os.getenv("DATA_CACHE_DIR", os.path.join(os.path.dirname(__file__), "..", "..", ".cache"))
TTL = {"daily": 12 * 3600, "intraday": 30 * 60, "fund": 7 * 24 * 3600}

INDEX_TICKERS = {"NIFTY 50": "^NSEI", "NIFTY BANK": "^NSEBANK"}


def yahoo_symbol(sym: str, region=None) -> str:
    if region is not None:
        return region.yahoo_ticker(sym)
    return sym if sym.startswith("^") else f"{sym}.NS"


def _key(sym: str, region=None) -> str:
    """Cache/archive key. NSE keeps bare symbols (existing caches and archives stay valid)."""
    return region.cache_key(sym) if region is not None else sym


# ---------------- cache ----------------
def _path(kind: str, key: str) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    safe = key.replace("^", "IDX_").replace("&", "and").replace("/", "_")
    return os.path.join(CACHE_DIR, f"{kind}_{safe}.json")


def _read(kind: str, key: str, max_age: Optional[int]) -> Optional[dict]:
    p = _path(kind, key)
    if not os.path.exists(p):
        return None
    try:
        with open(p) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if max_age is not None and time.time() - d.get("fetched_at", 0) > max_age:
        return None
    return d


def _write(kind: str, key: str, payload: dict) -> None:
    payload["fetched_at"] = time.time()
    tmp = _path(kind, key) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(payload, f)
    os.replace(tmp, _path(kind, key))


# ---------------- candles ----------------
def _frame_to_candles(df) -> List[Candle]:
    out: List[Candle] = []
    for ts, row in df.iterrows():
        vals = [row.get("Open"), row.get("High"), row.get("Low"), row.get("Close")]
        if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in vals):
            continue
        vol = row.get("Volume")
        vol = 0 if vol is None or (isinstance(vol, float) and math.isnan(vol)) else int(vol)
        out.append(Candle(time=int(ts.timestamp()), open=round(float(vals[0]), 2), high=round(float(vals[1]), 2),
                          low=round(float(vals[2]), 2), close=round(float(vals[3]), 2), volume=vol))
    return out


def fetch_candles(symbols: List[str], kind: str, refresh: bool = False, region=None) -> Dict[str, List[Candle]]:
    """kind: 'daily' (2 years, 1d) or 'intraday' (60 days, 5m). Returns {symbol: candles}.
    region: a data.regions.Region (None = NSE). Prices are returned in the market's own currency."""
    period, interval = ("2y", "1d") if kind == "daily" else ("60d", "5m")
    result: Dict[str, List[Candle]] = {}
    missing = []
    for s in symbols:
        c = None if refresh else _read(kind, _key(s, region), TTL[kind])
        if c:
            result[s] = [Candle(**x) for x in c["candles"]]
        else:
            missing.append(s)
    if missing:
        import yfinance as yf  # imported lazily so the demo works without it
        tickers = [yahoo_symbol(s, region) for s in missing]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = yf.download(tickers, period=period, interval=interval, group_by="ticker",
                             auto_adjust=False, progress=False, threads=True)
        for s, t in zip(missing, tickers):
            try:
                sub = df[t] if len(tickers) > 1 else df.droplevel(0, axis=1) if df.columns.nlevels > 1 else df
                candles = _frame_to_candles(sub)
            except (KeyError, ValueError) as e:
                log.warning("No %s data for %s: %s", kind, s, e)
                candles = []
            if candles and kind == "intraday":
                # Yahoo only serves ~60 days of 5-min bars. Merge with what we already archived so
                # history keeps growing each time data is refreshed (more data -> better backtests).
                old = _read(kind, _key(s, region), None)
                if not old:
                    old = _pull_archive(_key(s, region))
                if old:
                    merged = {c["time"]: c for c in old["candles"]}
                    merged.update({c.time: c.model_dump() for c in candles})
                    candles = [Candle(**merged[t]) for t in sorted(merged)]
            if candles:
                _write(kind, _key(s, region), {"candles": [c.model_dump() for c in candles]})
                result[s] = candles
            else:
                stale = _read(kind, _key(s, region), None)  # fall back to stale cache rather than nothing
                if stale:
                    result[s] = [Candle(**x) for x in stale["candles"]]
    return result


# ---------------- fundamentals ----------------
def _pct(a, b) -> Optional[float]:
    try:
        if a is None or b in (None, 0) or math.isnan(a) or math.isnan(b):
            return None
        return round((a / b - 1) * 100, 1)
    except TypeError:
        return None


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def fetch_fundamentals(sym: str, refresh: bool = False, region=None) -> dict:
    """Amounts ("_cr" fields) are in crore of the market's own currency; the replay converts to INR."""
    cached = None if refresh else _read("fund", _key(sym, region), TTL["fund"])
    if cached:
        return cached["data"]
    import yfinance as yf
    out = {"is_demo": False, "available": False, "source": "Yahoo Finance", "quarters": [],
           "revenue_growth_yoy_pct": None, "profit_growth_yoy_pct": None, "debt_to_equity": None,
           "eps": None, "pe_ratio": None, "operating_cash_flow_positive": None, "market_cap_cr": None,
           "as_of": datetime.now(IST).date().isoformat()}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            t = yf.Ticker(yahoo_symbol(sym, region))
            info = t.info or {}
            q = t.quarterly_income_stmt
            bs = t.balance_sheet
            cf = t.cashflow
        out["pe_ratio"] = _round(_num(info.get("trailingPE")), 1)
        out["eps"] = _round(_num(info.get("trailingEps")), 2)
        mc = _num(info.get("marketCap"))
        out["market_cap_cr"] = round(mc / 1e7) if mc else None
        if q is not None and not q.empty:
            cols = sorted(q.columns)[-8:]
            for c in cols:
                rev = _num(q.at["Total Revenue", c]) if "Total Revenue" in q.index else None
                ni = _num(q.at["Net Income", c]) if "Net Income" in q.index else None
                out["quarters"].append({"quarter": c.strftime("%b %Y"),
                                        "revenue_cr": round(rev / 1e7, 1) if rev else None,
                                        "net_profit_cr": round(ni / 1e7, 1) if ni else None})
            # YoY: latest quarter vs the quarter ~1 year earlier, when present
            latest = cols[-1]
            prior = [c for c in cols if abs((latest - c).days - 365) <= 20]
            if prior and "Total Revenue" in q.index:
                out["revenue_growth_yoy_pct"] = _pct(_num(q.at["Total Revenue", latest]), _num(q.at["Total Revenue", prior[0]]))
            if prior and "Net Income" in q.index:
                out["profit_growth_yoy_pct"] = _pct(_num(q.at["Net Income", latest]), _num(q.at["Net Income", prior[0]]))
        if out["revenue_growth_yoy_pct"] is None and _num(info.get("revenueGrowth")) is not None:
            out["revenue_growth_yoy_pct"] = round(_num(info["revenueGrowth"]) * 100, 1)
        if out["profit_growth_yoy_pct"] is None and _num(info.get("earningsGrowth")) is not None:
            out["profit_growth_yoy_pct"] = round(_num(info["earningsGrowth"]) * 100, 1)
        if bs is not None and not bs.empty:
            c = sorted(bs.columns)[-1]
            debt = _num(bs.at["Total Debt", c]) if "Total Debt" in bs.index else None
            eq = _num(bs.at["Stockholders Equity", c]) if "Stockholders Equity" in bs.index else None
            if debt is not None and eq:
                out["debt_to_equity"] = round(debt / eq, 2)
        if cf is not None and not cf.empty and "Operating Cash Flow" in cf.index:
            ocf = _num(cf.at["Operating Cash Flow", sorted(cf.columns)[-1]])
            out["operating_cash_flow_positive"] = None if ocf is None else ocf > 0
        out["available"] = any(out[k] is not None for k in ("pe_ratio", "revenue_growth_yoy_pct", "debt_to_equity"))
    except Exception as e:  # network, parsing, rate limit
        log.warning("Fundamentals failed for %s: %s", sym, e)
        stale = _read("fund", _key(sym, region), None)
        if stale:
            return stale["data"]
        out["error"] = str(e)[:200]
        return out
    _write("fund", _key(sym, region), {"data": out})
    return out


def _round(v, n):
    return None if v is None else round(v, n)


def _pull_archive(sym: str) -> Optional[dict]:
    """Older 5-min bars Yahoo no longer serves may exist in the Supabase archive."""
    try:
        from ..store import get_store
        st = get_store()
        if not st:
            return None
        from ..persistence import pull_intraday
        candles = pull_intraday(st, sym)
        return {"candles": [c.model_dump() for c in candles]} if candles else None
    except Exception as e:
        log.warning("Archive pull failed for %s: %s", sym, e)
        return None
