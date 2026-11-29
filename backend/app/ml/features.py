"""Features and labels for the ML models.

`features_at` uses only what the engine can see at the current bar: today's bars so far,
completed daily candles, and index bars so far. The SAME function runs in training, in
backtests and in paper trading, so there is no training/serving mismatch.

Fundamentals are deliberately NOT model features: we only have today's values, so using
them on past dates would leak the future. They remain an eligibility filter.

Labels ("triple barrier"): from the bar's close, does price reach the target (r x stop)
before the stop (k x 5-min ATR), before the 15:15 square-off? Ties within a bar count as
a stop (conservative). Same geometry as the real trades.
"""
import math
from typing import Dict, List, Optional

from ..core import indicators as ind
from ..core.analysis import _daily_profile

FEATURE_VERSION = 1
FEATURES: List[str] = [
    "tod", "ret_open", "gap", "ret_1", "ret_3", "ret_6", "vwap_dist_atr", "ema_spread_atr", "ema9_slope_atr",
    "rsi5m", "atr_pct", "vol_ratio", "day_range_pos", "dist_high_atr", "dist_low_atr",
    "d_ret_1", "d_ret_5", "d_ret_21", "d_sma50_dist", "d_sma200_dist", "d_rsi", "d_ann_vol", "d_drawdown",
    "log_traded_value", "nifty_ret_day", "nifty_ret_3", "bank_ret_day", "rel_strength",
]
COST_PCT = 0.0018  # approx. round-trip charges (~0.08%) + slippage (0.05% x 2) as a fraction of price

FEATURE_LABELS = {
    "tod": "Time of day", "ret_open": "Move since today's open", "gap": "Opening gap", "ret_1": "Last 5-min move",
    "ret_3": "Last 15-min move", "ret_6": "Last 30-min move", "vwap_dist_atr": "Distance from VWAP",
    "ema_spread_atr": "EMA9 vs EMA21", "ema9_slope_atr": "EMA9 slope", "rsi5m": "RSI (5-min)",
    "atr_pct": "Intraday volatility (ATR %)", "vol_ratio": "Recent volume surge", "day_range_pos": "Position in day's range",
    "dist_high_atr": "Distance below day high", "dist_low_atr": "Distance above day low", "d_ret_1": "Yesterday's return",
    "d_ret_5": "1-week return", "d_ret_21": "1-month return", "d_sma50_dist": "Distance from 50-day avg",
    "d_sma200_dist": "Distance from 200-day avg", "d_rsi": "Daily RSI", "d_ann_vol": "Annual volatility",
    "d_drawdown": "Below 52-week high", "log_traded_value": "Liquidity", "nifty_ret_day": "Index today (NIFTY / S&P 500)",
    "nifty_ret_3": "Index last 15 min", "bank_ret_day": "2nd index today (BANK NIFTY / NASDAQ 100)", "rel_strength": "Strength vs index",
}


def _last(xs):
    for v in reversed(xs):
        if v is not None:
            return v
    return None


def features_at(market, sym: str, max_atr_pct: float = 4.0) -> Optional[Dict[str, float]]:
    bars = market.session.get(sym) or []
    n = len(bars)
    if n < 15:
        return None
    h = [b.high for b in bars]; l = [b.low for b in bars]; c = [b.close for b in bars]; v = [b.volume for b in bars]
    atr5 = _last(ind.atr(h, l, c, 14))
    if not atr5 or atr5 <= 0:
        return None
    vw = ind.vwap(h, l, c, v)[-1]
    e9, e21 = ind.ema(c, 9), ind.ema(c, 21)
    e9l = e9[-1] if e9[-1] is not None else c[-1]
    e21l = e21[-1] if e21[-1] is not None else e9l
    e9p = e9[-4] if n >= 4 and e9[-4] is not None else e9l
    r = _last(ind.rsi(c, 14)) or 50.0
    P = _daily_profile(market, sym, max_atr_pct)
    prev = market.prev_close(sym)
    hi, lo = max(h), min(l)
    base_vol = sum(v[-15:-3]) / 12 if n >= 15 else 0
    idx = market.index_session
    nifty_day = market.index_change_pct() / 100
    nifty_3 = (idx[-1].close / idx[-4].close - 1) if len(idx) >= 4 else 0.0
    bn = market.banknifty() if hasattr(market, "banknifty") else None
    d = P["returns"]
    sma50, sma200 = P["sma50"], P["sma200"]
    price = c[-1]
    f = {
        "tod": n / 75,
        "ret_open": price / bars[0].open - 1,
        "gap": bars[0].open / prev - 1,
        "ret_1": price / c[-2] - 1,
        "ret_3": price / c[-4] - 1,
        "ret_6": price / c[-7] - 1,
        "vwap_dist_atr": (price - vw) / atr5 if vw else 0.0,
        "ema_spread_atr": (e9l - e21l) / atr5,
        "ema9_slope_atr": (e9l - e9p) / atr5,
        "rsi5m": r,
        "atr_pct": atr5 / price * 100,
        "vol_ratio": (sum(v[-3:]) / 3) / base_vol if base_vol else 1.0,
        "day_range_pos": (price - lo) / (hi - lo) if hi > lo else 0.5,
        "dist_high_atr": (hi - price) / atr5,
        "dist_low_atr": (price - lo) / atr5,
        "d_ret_1": (d["1d"] or 0) / 100,
        "d_ret_5": (d["1w"] or 0) / 100,
        "d_ret_21": (d["1m"] or 0) / 100,
        "d_sma50_dist": price / sma50 - 1 if sma50 else 0.0,
        "d_sma200_dist": price / sma200 - 1 if sma200 else 0.0,
        "d_rsi": P["rsi14"] or 50.0,
        "d_ann_vol": P["ann_vol"],
        "d_drawdown": price / P["hi52"] - 1,
        "log_traded_value": math.log10(max(P["avg_traded_cr"], 0.01)),
        "nifty_ret_day": nifty_day,
        "nifty_ret_3": nifty_3,
        "bank_ret_day": (bn["change_pct"] / 100) if bn else 0.0,
        "rel_strength": (price / prev - 1) - nifty_day,
    }
    if any(x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) for x in f.values()):
        return None
    f["_atr5"] = atr5
    return f


def triple_barrier(entry: float, stop_dist: float, r_mult: float, future, side: str) -> Dict:
    """future: bars after entry up to square-off. Returns {'win': 0/1, 'R': outcome in stop units}."""
    if not future:
        return {"win": 0, "R": 0.0}
    up = side == "long"
    stop = entry - stop_dist if up else entry + stop_dist
    target = entry + r_mult * stop_dist if up else entry - r_mult * stop_dist
    for b in future:
        if up:
            if b.low <= stop:
                return {"win": 0, "R": (min(stop, b.open) - entry) / stop_dist}
            if b.high >= target:
                return {"win": 1, "R": r_mult}
        else:
            if b.high >= stop:
                return {"win": 0, "R": (entry - max(stop, b.open)) / stop_dist}
            if b.low <= target:
                return {"win": 1, "R": r_mult}
    last = future[-1].close
    return {"win": 0, "R": ((last - entry) if up else (entry - last)) / stop_dist}
