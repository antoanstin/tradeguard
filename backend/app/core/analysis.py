"""Stock analysis: historical + intraday technicals, fundamentals and a 0-100 risk score.

v0 is rule-based and fully explainable. ML models (Phase 4/5) will add calibrated
probabilities only after walk-forward validation.
"""
import math
import statistics
from typing import Dict, List, Optional

from . import indicators as ind
from ..data.universe import DE_NOT_MEANINGFUL_SECTORS

MIN_AVG_TRADED_VALUE_CR = 50.0  # Rs crore/day; below this a stock is too illiquid for intraday


def _ret(closes: List[float], n: int) -> Optional[float]:
    if len(closes) <= n:
        return None
    return round((closes[-1] / closes[-1 - n] - 1) * 100, 2)


def _last(xs):
    for v in reversed(xs):
        if v is not None:
            return v
    return None


def fundamental_score(f: Dict, sector: str = "") -> Dict:
    """0 (weak) .. 100 (strong) with reasons. Missing values are skipped, not guessed."""
    pos: List[str] = []
    neg: List[str] = []
    if not f.get("available", True):
        return {"score": None, "positives": pos,
                "negatives": ["Fundamentals still loading" if f.get("pending") else "Fundamentals unavailable"]}
    score = 50
    rg, pg, de, pe, ocf = (f.get(k) for k in ("revenue_growth_yoy_pct", "profit_growth_yoy_pct",
                                              "debt_to_equity", "pe_ratio", "operating_cash_flow_positive"))
    UNUSUAL = 50  # % -- mergers, one-offs or data errors; don't reward or punish blindly
    if rg is not None and abs(rg) > UNUSUAL:
        neg.append(f"Revenue change of {rg:+}% YoY looks unusual: verify in the company's filings")
        rg = None
    if pg is not None and abs(pg) > UNUSUAL:
        neg.append(f"Profit change of {pg:+}% YoY looks unusual: verify in the company's filings")
        pg = None
    if rg is not None:
        if rg > 8:
            score += 12; pos.append(f"Revenue up {rg}% YoY")
        elif rg < 0:
            score -= 15; neg.append(f"Revenue down {abs(rg)}% YoY")
    if pg is not None:
        if pg > 8:
            score += 12; pos.append(f"Net profit up {pg}% YoY")
        elif pg < 0:
            score -= 15; neg.append(f"Net profit down {abs(pg)}% YoY")
    if de is not None and sector not in DE_NOT_MEANINGFUL_SECTORS:
        if de < 0.5:
            score += 12; pos.append(f"Low debt (D/E {de})")
        elif de > 1.5:
            score -= 20; neg.append(f"High debt (D/E {de})")
    if pe is not None:
        if pe > 70:
            score -= 10; neg.append(f"Expensive valuation (P/E {pe})")
        elif pe < 0:
            score -= 15; neg.append("Loss-making (negative P/E)")
    if ocf is False:
        score -= 15; neg.append("Negative operating cash flow")
    elif ocf is True:
        score += 6; pos.append("Positive operating cash flow")
    return {"score": max(0, min(100, score)), "positives": pos, "negatives": neg}


def _daily_profile(market, sym: str, max_atr_pct: float) -> Dict:
    """Everything that depends only on completed daily candles + fundamentals.
    Cached per (symbol, session) because it can't change during the day."""
    cache = getattr(market, "_profile_cache", None)
    if cache is None or cache.get("__date__") != market.session_date:
        cache = {"__date__": market.session_date}
        market._profile_cache = cache
    key = (sym, max_atr_pct)
    if key in cache and not cache[key]["fund_pending"]:
        return cache[key]
    daily = market.daily[sym]
    closes = [c.close for c in daily]
    highs = [c.high for c in daily]
    lows = [c.low for c in daily]
    vols = [c.volume for c in daily]
    daily_rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    vol20 = statistics.pstdev(daily_rets[-20:]) if len(daily_rets) >= 20 else 0.0
    avg_vol20 = sum(vols[-20:]) / 20
    atr_d = _last(ind.atr(highs[-60:], lows[-60:], closes[-60:], 14)) or 0
    meta = market.meta[sym]
    fund = market.fundamentals(sym)
    prof = {
        "closes": closes,
        "vol20": vol20,
        "ann_vol": vol20 * math.sqrt(252) * 100,
        "avg_vol20": avg_vol20,
        "avg_traded_cr": avg_vol20 * closes[-1] / 1e7,
        "sma50": _last(ind.sma(closes, 50)),
        "sma200": _last(ind.sma(closes, 200)),
        "ema20": _last(ind.ema(closes[-120:], 20)),
        "rsi14": _last(ind.rsi(closes[-120:], 14)),
        "macd": {k: _round(_last(v)) for k, v in ind.macd(closes[-150:]).items()},
        "hi52": max(highs[-252:]),
        "atr_pct": atr_d / closes[-1] * 100,
        "sr": ind.support_resistance(highs[-120:], lows[-120:]),
        "returns": {"1d": _ret(closes, 1), "1w": _ret(closes, 5), "1m": _ret(closes, 21),
                    "3m": _ret(closes, 63), "1y": _ret(closes, 250)},
        "fund": fund,
        "fs": fundamental_score(fund, meta["sector"]),
        "fund_pending": bool(fund.get("pending")),
    }
    cache[key] = prof
    return prof


def analyze(market, sym: str, max_atr_pct: float = 4.0) -> Dict:
    P = _daily_profile(market, sym, max_atr_pct)
    closes = P["closes"]
    session = market.session[sym]
    ltp = market.ltp(sym)
    prev = market.prev_close(sym)
    vol20, ann_vol, avg_vol20, avg_traded_cr = P["vol20"], P["ann_vol"], P["avg_vol20"], P["avg_traded_cr"]
    sma50, sma200, hi52, atr_pct = P["sma50"], P["sma200"], P["hi52"], P["atr_pct"]
    drawdown = (ltp / hi52 - 1) * 100
    day_change = (ltp / prev - 1) * 100

    intraday: Dict = {}
    if len(session) >= 2:
        sh = [b.high for b in session]; sl = [b.low for b in session]
        sc = [b.close for b in session]; sv = [b.volume for b in session]
        intraday = {
            "vwap": _round(_last(ind.vwap(sh, sl, sc, sv))),
            "ema9": _round(_last(ind.ema(sc, 9))),
            "ema21": _round(_last(ind.ema(sc, 21))),
            "rsi14": _round(_last(ind.rsi(sc, 14))),
            "atr14": _round(_last(ind.atr(sh, sl, sc, 14))),
            "bars": len(session),
        }

    meta = market.meta[sym]
    fund = P["fund"]
    fs = P["fs"]
    fscore = fs["score"] if fs["score"] is not None else 50  # neutral for the risk maths only
    health = market.symbol_health(sym)

    # ---- risk score (0 low risk .. 100 high risk) ----
    risk, reasons_pos, reasons_neg = 0.0, list(fs["positives"]), list(fs["negatives"])
    risk += min(35, ann_vol * 0.9)                     # volatility
    risk += (100 - fscore) * 0.30                 # fundamentals
    if avg_traded_cr < MIN_AVG_TRADED_VALUE_CR:
        risk += 20; reasons_neg.append(f"Low liquidity (avg traded value Rs {avg_traded_cr:.1f} cr/day)")
    else:
        reasons_pos.append(f"Liquid (avg traded value Rs {avg_traded_cr:,.0f} cr/day)")
    if drawdown < -25:
        risk += 10; reasons_neg.append(f"{abs(drawdown):.0f}% below 52-week high")
    unusual = vol20 > 0 and abs(day_change) > 4 * vol20 * 100
    if unusual:
        risk += 15; reasons_neg.append(f"Unusual move today ({day_change:+.1f}%) vs normal volatility")
    if sma50 and sma200:
        if ltp > sma50 > sma200:
            reasons_pos.append("Uptrend: price above 50 & 200-day averages")
        elif ltp < sma50 < sma200:
            risk += 5; reasons_neg.append("Downtrend: price below 50 & 200-day averages")
    risk_score = round(max(0, min(100, risk)), 1)

    eligible_reasons = []
    if not health["ok"]:
        eligible_reasons.append("data quality: " + ", ".join(health["issues"]))
    if fs["score"] is None:
        eligible_reasons.append("fundamentals not available")
    if avg_traded_cr < MIN_AVG_TRADED_VALUE_CR:
        eligible_reasons.append("insufficient liquidity")
    if fs["score"] is not None and fs["score"] < 40:
        eligible_reasons.append("weak fundamentals")
    if unusual:
        eligible_reasons.append("unusual price movement")
    if atr_pct > max_atr_pct:
        eligible_reasons.append(f"volatility too high (ATR {atr_pct:.1f}%)")

    return {
        "symbol": sym,
        "name": meta["name"],
        "sector": meta["sector"],
        "ltp": round(ltp, 2),
        "prev_close": round(prev, 2),
        "change_pct": round(day_change, 2),
        "returns": P["returns"],
        "daily": {
            "sma50": _round(sma50), "sma200": _round(sma200),
            "ema20": _round(P["ema20"]),
            "rsi14": _round(P["rsi14"]),
            "macd": P["macd"],
            "atr_pct": round(atr_pct, 2),
            "annual_volatility_pct": round(ann_vol, 1),
            "avg_volume_20d": int(avg_vol20),
            "avg_traded_value_cr": round(avg_traded_cr, 1),
            "high_52w": round(hi52, 2),
            "drawdown_from_high_pct": round(drawdown, 1),
            **P["sr"],
        },
        "intraday": intraday,
        "fundamentals": fund,
        "fundamental_score": fs["score"],
        "risk_score": risk_score,
        "risk_level": "low" if risk_score < 30 else "medium" if risk_score < 55 else "high",
        "data_health": health,
        "eligible": not eligible_reasons,
        "ineligible_reasons": eligible_reasons,
        "positives": reasons_pos,
        "negatives": reasons_neg,
        "data_source": market.source,
        "disclaimer": "Analysis is probabilistic and can be wrong. No stock is risk-free.",
    }


def _round(v, n=2):
    return None if v is None else round(v, n)
