"""Strategy lab: compare a small, PRE-REGISTERED set of strategies honestly.

Method
  1. Split the real sessions into DEVELOPMENT days and a final HOLDOUT (the most recent days).
  2. Run every candidate on development days only.
  3. Pick ONE winner by a rule fixed in advance (highest t-stat of daily P&L, with enough trades).
  4. Run only the winner (and the baseline, for comparison) on the holdout -- once.

Trying many ideas on the same few days will always find something that "worked" by luck.
The holdout is the protection against that. Re-running the lab after tweaking candidates
because of a holdout result makes the holdout no longer unseen; the UI says so.
"""
from typing import Callable, Dict, List, Optional

from .backtest import compute_metrics, equity_curve, run_range, validate
from .core.strategy import StrategyParams, strategy_name
from .models import TradingConfig

CANDIDATES: List[Dict] = [
    {"key": "A", "name": "Baseline: EMA/VWAP momentum (tight 1.5 ATR stop, 2R)",
     "params": {}},
    {"key": "B", "name": "EMA/VWAP with a wider stop (3 ATR, 2R)",
     "params": {"stop_atr_mult": 3.0}},
    {"key": "C", "name": "EMA/VWAP trend runner (2.5 ATR stop, trailing 2.5 ATR, let winners run)",
     "params": {"stop_atr_mult": 2.5, "target_r_mult": 6.0, "trail_atr_mult": 2.5}},
    {"key": "D", "name": "30-min opening-range breakout, stop at other side, 2R target",
     "params": {"family": "orb", "orb_bars": 6, "orb_stop_frac": 1.0, "target_r_mult": 2.0,
                "last_entry_bar": 24, "require_daily_trend": False}},
    {"key": "E", "name": "30-min opening-range breakout, hold to 15:15",
     "params": {"family": "orb", "orb_bars": 6, "orb_stop_frac": 1.0, "target_r_mult": 10.0,
                "last_entry_bar": 24, "require_daily_trend": False}},
    {"key": "F", "name": "30-min breakout, stocks in play only, mid-range stop, trailing 3 ATR",
     "params": {"family": "orb", "orb_bars": 6, "orb_stop_frac": 0.5, "min_rvol": 0.25, "target_r_mult": 10.0,
                "trail_atr_mult": 3.0, "last_entry_bar": 24, "require_daily_trend": False}},
    {"key": "G", "name": "15-min breakout, stocks in play only, trailing 3 ATR",
     "params": {"family": "orb", "orb_bars": 3, "orb_stop_frac": 1.0, "min_rvol": 0.15, "target_r_mult": 10.0,
                "trail_atr_mult": 3.0, "last_entry_bar": 18, "require_daily_trend": False}},
    {"key": "H", "name": "30-min breakout with the 50-day trend, stocks in play, 3R",
     "params": {"family": "orb", "orb_bars": 6, "orb_stop_frac": 1.0, "min_rvol": 0.2, "target_r_mult": 3.0,
                "last_entry_bar": 24, "require_daily_trend": True}},
]
SELECTION_RULE = "highest t-stat of daily P&L on development days, among candidates with at least 20 trades"
MIN_DEV_TRADES = 20


def candidate_params(c: Dict) -> StrategyParams:
    return StrategyParams.from_dict(c["params"])


def _summary(m: Dict) -> Dict:
    keys = ("sessions", "trades", "win_rate", "gross_pnl", "charges", "net_pnl", "return_pct", "profit_factor",
            "expectancy", "max_drawdown_pct", "t_stat", "avg_win", "avg_loss", "exit_reasons")
    out = {k: m[k] for k in keys}
    out["charges_share_of_gross"] = round(m["charges"] / abs(m["gross_pnl"]), 2) if m["gross_pnl"] else None
    return out


def run_lab(market, cfg: TradingConfig, holdout: int = 20,
            progress: Optional[Callable[[float, str], None]] = None) -> Dict:
    n = len(market.sessions)
    if holdout < 5 or n - holdout < 15:
        raise ValueError(f"Need at least 15 development days plus a holdout of 5+; have {n} sessions")
    dev_end = n - holdout - 1
    prog = progress or (lambda f, m: None)
    rows = []
    for i, c in enumerate(CANDIDATES):
        prog(i / (len(CANDIDATES) + 2), f"Development days: {c['key']} – {c['name']}")
        r = run_range(market, cfg, candidate_params(c), 0, dev_end)
        m = compute_metrics(r["trades"], r["daily"], cfg.capital)
        rows.append({"key": c["key"], "name": c["name"], "strategy": strategy_name(candidate_params(c)),
                     "params": candidate_params(c).to_dict(), "dev": _summary(m),
                     "dev_equity": equity_curve(r["daily"], cfg.capital)})
    eligible = [r for r in rows if r["dev"]["trades"] >= MIN_DEV_TRADES]
    winner = max(eligible, key=lambda r: r["dev"]["t_stat"]) if eligible else None

    hold: Dict = {}
    if winner:
        for label, row in (("winner", winner), ("baseline", rows[0])):
            prog((len(CANDIDATES) + (0 if label == "winner" else 1)) / (len(CANDIDATES) + 2),
                 f"Holdout days (opened once): {row['key']}")
            r = run_range(market, cfg, StrategyParams.from_dict(row["params"]), dev_end + 1, n - 1)
            m = compute_metrics(r["trades"], r["daily"], cfg.capital)
            hold[label] = {"key": row["key"], "metrics": _summary(m), "equity": equity_curve(r["daily"], cfg.capital),
                           "trades": r["trades"]}
    verdict = None
    if winner:
        hm = hold["winner"]["metrics"]
        full = {**hm, "sessions": hm["sessions"]}
        verdict = validate({**full, "max_drawdown_pct": hm["max_drawdown_pct"]}, winner["dev"]["expectancy"], cfg)
        if hm["net_pnl"] > 0 and not verdict["passed"]:
            verdict["summary"] = ("Promising but NOT validated: the winner made money on the unseen holdout, but there "
                                  "are too few days/trades to rule out luck. Paper trade it and re-test as data grows.")
    prog(1.0, "Done")
    return {
        "type": "strategy_lab",
        "range": [str(market.sessions[0]), str(market.sessions[-1])],
        "development": [str(market.sessions[0]), str(market.sessions[dev_end])],
        "holdout": [str(market.sessions[dev_end + 1]), str(market.sessions[-1])],
        "selection_rule": SELECTION_RULE,
        "candidates": rows,
        "winner": winner["key"] if winner else None,
        "holdout_results": hold,
        "metrics": hold["winner"]["metrics"] if winner else {},  # for result listings
        "verdict": verdict,
        "trades": hold["winner"]["trades"] if winner else [],
        "equity": hold["winner"]["equity"] if winner else [],
        "notes": [
            f"{len(CANDIDATES)} candidates were fixed before looking at results; only the winner saw the holdout.",
            "Each time candidates are changed after seeing holdout results, the holdout stops being unseen.",
            "About 60 days of 5-minute data is very little; treat any winner as a hypothesis for paper trading.",
        ],
    }
