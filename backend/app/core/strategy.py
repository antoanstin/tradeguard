"""Intraday strategies.

  ema_vwap -- trend + VWAP + momentum + volume confirmation, ATR stop (the original baseline)
  orb      -- opening-range breakout: first close beyond the high/low of the first N 5-min
              bars, optionally only in stocks "in play" (heavy opening volume); stop inside
              the range, so stops are wider than a few 5-min ATRs and costs weigh less.

Both can use a trailing stop (trail_atr_mult > 0) so winners can run until 15:15 instead of
being capped at a fixed target. Everything stays transparent; every setup lists its reasons.
"""
from dataclasses import asdict, dataclass
from typing import Dict, Optional

from . import indicators as ind
from ..models import Side

NAME = "ema_vwap_momentum_v1"
FAMILY_NAMES = {"ema_vwap": "ema_vwap_momentum_v1", "orb": "opening_range_breakout_v1"}


@dataclass(frozen=True)
class StrategyParams:
    stop_atr_mult: float = 1.5        # stop distance in 5-min ATRs
    target_r_mult: float = 2.0        # target = this many times the stop distance
    rsi_long_min: float = 55
    rsi_long_max: float = 70
    rsi_short_min: float = 30
    rsi_short_max: float = 45
    min_bars: int = 21                # wait for ~11:00 so EMA21 is defined and opening noise passes
    last_entry_bar: int = 63          # no new entries after ~14:30
    volume_mult: float = 1.0          # last 3 bars' volume vs the 12 before
    require_daily_trend: bool = True  # trade only with the 50-day trend
    allow_shorts: bool = True
    family: str = "ema_vwap"          # ema_vwap | orb
    orb_bars: int = 6                 # opening range = first N 5-min bars (6 = 30 minutes)
    orb_stop_frac: float = 1.0        # stop at 1.0 = opposite side of the range, 0.5 = its middle
    min_rvol: float = 0.0             # orb: opening-range volume as a share of a normal day's volume (0 = off)
    trail_atr_mult: float = 0.0       # trailing stop distance in 5-min ATRs (0 = off)

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Optional[Dict]) -> "StrategyParams":
        if not d:
            return cls()
        fields = cls.__dataclass_fields__
        return cls(**{k: type(getattr(cls(), k))(v) for k, v in d.items() if k in fields})


DEFAULT_PARAMS = StrategyParams()


def strategy_name(p: StrategyParams) -> str:
    return FAMILY_NAMES.get(p.family, p.family)


def in_entry_window(market, sym: str, p: StrategyParams = DEFAULT_PARAMS) -> bool:
    n = len(market.session[sym])
    if p.family == "orb":
        return p.orb_bars + 1 <= n <= p.last_entry_bar
    return p.min_bars <= n <= p.last_entry_bar


def find_setup(market, sym: str, analysis: Dict, p: StrategyParams = DEFAULT_PARAMS) -> Optional[Dict]:
    if p.family == "orb":
        return _orb_setup(market, sym, analysis, p)
    return _ema_vwap_setup(market, sym, analysis, p)


def _exit_text(p: StrategyParams) -> str:
    if p.trail_atr_mult > 0:
        return f"trailing stop {p.trail_atr_mult:g}x ATR; target {p.target_r_mult:g}x risk or 15:15 square-off"
    return f"target {p.target_r_mult:g}x risk"


def _orb_setup(market, sym: str, analysis: Dict, p: StrategyParams) -> Optional[Dict]:
    bars = market.session[sym]
    n = len(bars)
    if n < p.orb_bars + 1 or n > p.last_entry_bar or not analysis["eligible"]:
        return None
    rng_bars = bars[:p.orb_bars]
    orh, orl = max(b.high for b in rng_bars), min(b.low for b in rng_bars)
    rng = orh - orl
    if rng <= 0:
        return None
    # only the FIRST close outside the range counts
    if any(b.close > orh or b.close < orl for b in bars[p.orb_bars:-1]):
        return None
    avg_vol = analysis["daily"]["avg_volume_20d"] or 0
    rvol = sum(b.volume for b in rng_bars) / avg_vol if avg_vol else 0.0
    if p.min_rvol and rvol < p.min_rvol:
        return None
    price = bars[-1].close
    sma50 = analysis["daily"]["sma50"]
    h = [b.high for b in bars]; l = [b.low for b in bars]; c = [b.close for b in bars]
    atr5 = ind.atr(h, l, c, min(14, n - 1))[-1] or rng / max(p.orb_bars, 1)
    mins = p.orb_bars * 5
    if price > orh and (not p.require_daily_trend or (sma50 and price > sma50)):
        side, stop = Side.BUY, orh - p.orb_stop_frac * rng
        what = f"First close above the opening {mins}-min range (₹{orl:.2f} – ₹{orh:.2f})"
    elif price < orl and p.allow_shorts and (not p.require_daily_trend or (sma50 and price < sma50)):
        side, stop = Side.SELL, orl + p.orb_stop_frac * rng
        what = f"First close below the opening {mins}-min range (₹{orl:.2f} – ₹{orh:.2f})"
    else:
        return None
    risk = abs(price - stop)
    if risk <= 0:
        return None
    target = price + p.target_r_mult * risk if side == Side.BUY else price - p.target_r_mult * risk
    reasons = [what,
               f"Opening {mins} min traded {rvol:.0%} of a normal day's volume" + (" (stock in play)" if p.min_rvol else ""),
               f"Stop {'at the other side' if p.orb_stop_frac >= 1 else 'inside'} of the range ({risk / price:.2%} away); {_exit_text(p)}"]
    if p.require_daily_trend:
        reasons.append("Breakout is in the direction of the 50-day trend")
    reasons.extend(analysis["positives"][:2])
    return {"side": side, "entry": round(price, 2), "stop": round(stop, 2), "target": round(target, 2),
            "reasons": reasons, "confidence": "low", "strategy": strategy_name(p), "rank": rvol,
            "trail_dist": p.trail_atr_mult * atr5 if p.trail_atr_mult > 0 else None}


def _ema_vwap_setup(market, sym: str, analysis: Dict, p: StrategyParams) -> Optional[Dict]:
    bars = market.session[sym]
    n = len(bars)
    if n < p.min_bars or n > p.last_entry_bar or not analysis["eligible"]:
        return None
    h = [b.high for b in bars]; l = [b.low for b in bars]
    c = [b.close for b in bars]; v = [b.volume for b in bars]
    vw = ind.vwap(h, l, c, v)[-1]
    e9, e21 = ind.ema(c, 9), ind.ema(c, 21)
    r = ind.rsi(c, 14)[-1]
    a = ind.atr(h, l, c, 14)[-1]
    if None in (vw, e9[-1], e9[-2], e21[-1], r, a) or a <= 0:
        return None
    recent_vol = sum(v[-3:]) / 3
    base_vol = sum(v[-15:-3]) / 12
    vol_ok = recent_vol >= p.volume_mult * base_vol
    idx = market.index_change_pct()
    ix = getattr(market, "index_name", "NIFTY")
    sma50 = analysis["daily"]["sma50"]
    price = c[-1]

    long_checks = {
        "Price above VWAP": price > vw,
        "EMA9 above EMA21 and rising": e9[-1] > e21[-1] and e9[-1] > e9[-2],
        f"RSI between {p.rsi_long_min:g} and {p.rsi_long_max:g} (momentum, not overbought)": p.rsi_long_min <= r <= p.rsi_long_max,
        "Volume confirming": vol_ok,
        f"{ix} not falling (> -0.3%)": idx > -0.3,
        "Daily trend up (above 50-day average)": (not p.require_daily_trend) or (sma50 is not None and price > sma50),
    }
    short_checks = {
        "Price below VWAP": price < vw,
        "EMA9 below EMA21 and falling": e9[-1] < e21[-1] and e9[-1] < e9[-2],
        f"RSI between {p.rsi_short_min:g} and {p.rsi_short_max:g} (weak, not oversold)": p.rsi_short_min <= r <= p.rsi_short_max,
        "Volume confirming": vol_ok,
        f"{ix} not rising (< +0.3%)": idx < 0.3,
        "Daily trend down (below 50-day average)": (not p.require_daily_trend) or (sma50 is not None and price < sma50),
    }
    sides = ((Side.BUY, long_checks), (Side.SELL, short_checks)) if p.allow_shorts else ((Side.BUY, long_checks),)
    for side, checks in sides:
        if all(checks.values()):
            risk = p.stop_atr_mult * a
            stop = price - risk if side == Side.BUY else price + risk
            target = price + p.target_r_mult * risk if side == Side.BUY else price - p.target_r_mult * risk
            reasons = list(checks.keys())
            reasons.append(f"Stop {p.stop_atr_mult:g}x ATR ({a:.2f}) away; {_exit_text(p)}")
            reasons.extend(analysis["positives"][:3])
            fs = analysis["fundamental_score"] or 0
            confidence = "medium" if fs >= 65 and analysis["risk_score"] < 40 else "low"
            return {"side": side, "entry": round(price, 2), "stop": round(stop, 2),
                    "target": round(target, 2), "reasons": reasons, "confidence": confidence,
                    "strategy": NAME, "rank": 0.0,
                    "trail_dist": p.trail_atr_mult * a if p.trail_atr_mult > 0 else None}
    return None
