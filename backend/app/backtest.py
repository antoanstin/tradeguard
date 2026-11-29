"""Backtesting and walk-forward validation on real historical data.

Every backtest runs the *same* Engine used for paper trading -- same risk manager, position
sizing, charges, slippage and stop/target logic -- with the strategy auto-executing.

Walk-forward:
    [ train (tune params) ][ test (unseen) ]
              [ train          ][ test ]
                        [ train          ][ test ]
Only the concatenated *test* windows count. In-sample results are shown to expose overfitting.
"""
import itertools
import json
import math
import os
import time
import uuid
from typing import Callable, Dict, List, Optional

from .core.strategy import DEFAULT_PARAMS, StrategyParams
from .data.yahoo import CACHE_DIR
from .engine import Engine
from .models import TradingConfig

RESULTS_DIR = os.path.join(CACHE_DIR, "backtests")

# What "validated" means. Deliberately strict: most strategies should fail.
GATE = {
    "min_oos_trades": 100,
    "min_oos_sessions": 60,
    "min_profit_factor": 1.2,
    "min_t_stat": 2.0,          # mean daily P&L about 2 standard errors above zero
    "max_drawdown_pct": 10.0,   # of capital
    "min_oos_vs_is": 0.5,       # out-of-sample expectancy must keep >= 50% of in-sample
}

DEFAULT_GRID = {
    "stop_atr_mult": [1.0, 1.5, 2.0],
    "target_r_mult": [1.5, 2.0, 3.0],
    "require_daily_trend": [True, False],
}
MAX_COMBOS = 36


# ---------------- single run ----------------
def run_range(market, cfg: TradingConfig, params: StrategyParams, start: int, end: int, signal_model=None) -> Dict:
    """Replay sessions [start, end] inclusive with auto-execution. Returns trades + daily rows."""
    market.reset(start, end)
    e = Engine(market=market)
    e.set_config(cfg)
    e.strategy_params = params
    e.signal_model = signal_model
    e.auto_execute_paper = True
    guard = 0
    while not market.finished and guard < 200_000:
        e.tick()
        guard += 1
    trades = [{"symbol": t.symbol, "side": t.side.value, "qty": t.quantity, "entry": t.entry_price,
               "exit": t.exit_price, "gross": t.gross_pnl, "charges": t.charges["total"], "net": t.net_pnl,
               "exit_reason": t.exit_reason, "date": t.closed_at.date().isoformat()} for t in e.trades]
    return {"trades": trades, "daily": list(e.daily), "sessions": [str(market.sessions[i]) for i in range(start, end + 1)]}


def compute_metrics(trades: List[Dict], daily: List[Dict], capital: float) -> Dict:
    n = len(trades)
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    net = sum(nets)
    gross = sum(t["gross"] for t in trades)
    charges = sum(t["charges"] for t in trades)
    dp = [d["realized_pnl"] for d in daily]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for x in dp:
        eq += x
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    mean = sum(dp) / len(dp) if dp else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in dp) / (len(dp) - 1)) if len(dp) > 1 else 0.0
    t_stat = mean / (sd / math.sqrt(len(dp))) if sd > 0 else 0.0
    exits: Dict[str, int] = {}
    for t in trades:
        exits[t["exit_reason"]] = exits.get(t["exit_reason"], 0) + 1
    return {
        "sessions": len(daily),
        "trades": n,
        "trades_per_day": round(n / len(daily), 2) if daily else 0,
        "win_rate": round(len(wins) / n * 100, 1) if n else None,
        "gross_pnl": round(gross, 2),
        "charges": round(charges, 2),
        "net_pnl": round(net, 2),
        "return_pct": round(net / capital * 100, 2) if capital else None,
        "profit_factor": round(sum(wins) / abs(sum(losses)), 2) if losses and sum(losses) != 0 else (None if not wins else 99.0),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0,
        "expectancy": round(net / n, 2) if n else 0,
        "max_drawdown": round(mdd, 2),
        "max_drawdown_pct": round(mdd / capital * 100, 2) if capital else None,
        "sharpe": round(mean / sd * math.sqrt(252), 2) if sd > 0 else None,
        "t_stat": round(t_stat, 2),
        "best_day": round(max(dp), 2) if dp else 0,
        "worst_day": round(min(dp), 2) if dp else 0,
        "suspended_days": sum(1 for d in daily if d.get("suspended")),
        "exit_reasons": exits,
    }


def equity_curve(daily: List[Dict], capital: float) -> List[Dict]:
    eq, out = capital, []
    for d in daily:
        eq += d["realized_pnl"]
        out.append({"date": d["date"], "equity": round(eq, 2), "pnl": d["realized_pnl"]})
    return out


def backtest(market, cfg: TradingConfig, params: StrategyParams, start: int = 0, end: Optional[int] = None) -> Dict:
    end = len(market.sessions) - 1 if end is None else end
    r = run_range(market, cfg, params, start, end)
    return {"type": "backtest", "params": params.to_dict(), "range": [r["sessions"][0], r["sessions"][-1]],
            "metrics": compute_metrics(r["trades"], r["daily"], cfg.capital),
            "equity": equity_curve(r["daily"], cfg.capital), "trades": r["trades"]}


# ---------------- walk-forward ----------------
def _grid(grid: Dict[str, List]) -> List[StrategyParams]:
    keys = list(grid)
    combos = [dict(zip(keys, vals)) for vals in itertools.product(*(grid[k] for k in keys))]
    if len(combos) > MAX_COMBOS:
        raise ValueError(f"{len(combos)} combinations; limit is {MAX_COMBOS}. More combinations = more overfitting.")
    return [StrategyParams.from_dict({**DEFAULT_PARAMS.to_dict(), **c}) for c in combos]


def _score(m: Dict, min_trades: int) -> float:
    if m["trades"] < min_trades:
        return -1e12  # too few trades to judge
    return m["net_pnl"]


def walk_forward(market, cfg: TradingConfig, train: int = 30, test: int = 10, grid: Optional[Dict] = None,
                 min_train_trades: int = 20, progress: Optional[Callable[[float, str], None]] = None) -> Dict:
    n = len(market.sessions)
    if train < 5 or test < 2:
        raise ValueError("Train must be >= 5 sessions and test >= 2 sessions")
    if train + test > n:
        raise ValueError(f"Need at least {train + test} sessions; only {n} available")
    candidates = _grid(grid or DEFAULT_GRID)
    folds_idx = [(s, s + train - 1, s + train, min(s + train + test - 1, n - 1)) for s in range(0, n - train - test + 1, test)]
    total_runs = len(folds_idx) * (len(candidates) + 2)
    done = 0

    def tick(msg):
        nonlocal done
        done += 1
        if progress:
            progress(done / total_runs, msg)

    folds, oos_trades, oos_daily, base_trades, base_daily, is_exp = [], [], [], [], [], []
    for k, (tr0, tr1, te0, te1) in enumerate(folds_idx, 1):
        best, best_score, best_is = None, -float("inf"), None
        for p in candidates:
            r = run_range(market, cfg, p, tr0, tr1)
            m = compute_metrics(r["trades"], r["daily"], cfg.capital)
            sc = _score(m, min_train_trades)
            if sc > best_score:
                best, best_score, best_is = p, sc, m
            tick(f"Fold {k}/{len(folds_idx)}: tuning on {market.sessions[tr0]} → {market.sessions[tr1]}")
        oos = run_range(market, cfg, best, te0, te1)
        tick(f"Fold {k}: testing on unseen {market.sessions[te0]} → {market.sessions[te1]}")
        base = run_range(market, cfg, DEFAULT_PARAMS, te0, te1)
        tick(f"Fold {k}: baseline")
        om = compute_metrics(oos["trades"], oos["daily"], cfg.capital)
        folds.append({
            "fold": k,
            "train": [str(market.sessions[tr0]), str(market.sessions[tr1])],
            "test": [str(market.sessions[te0]), str(market.sessions[te1])],
            "chosen_params": {key: getattr(best, key) for key in (grid or DEFAULT_GRID)},
            "in_sample": _brief(best_is),
            "out_of_sample": _brief(om),
            "baseline_oos": _brief(compute_metrics(base["trades"], base["daily"], cfg.capital)),
        })
        oos_trades += oos["trades"]; oos_daily += oos["daily"]
        base_trades += base["trades"]; base_daily += base["daily"]
        if best_is and best_is["trades"]:
            is_exp.append(best_is["expectancy"])

    oos_m = compute_metrics(oos_trades, oos_daily, cfg.capital)
    base_m = compute_metrics(base_trades, base_daily, cfg.capital)
    avg_is_exp = sum(is_exp) / len(is_exp) if is_exp else 0.0
    return {
        "type": "walk_forward",
        "settings": {"train": train, "test": test, "grid": grid or DEFAULT_GRID, "combinations": len(candidates),
                     "min_train_trades": min_train_trades},
        "range": [str(market.sessions[0]), str(market.sessions[-1])],
        "folds": folds,
        "out_of_sample": oos_m,
        "baseline_out_of_sample": base_m,
        "avg_in_sample_expectancy": round(avg_is_exp, 2),
        "equity": equity_curve(oos_daily, cfg.capital),
        "baseline_equity": equity_curve(base_daily, cfg.capital),
        "trades": oos_trades,
        "verdict": validate(oos_m, avg_is_exp, cfg),
    }


def _brief(m: Optional[Dict]) -> Optional[Dict]:
    if not m:
        return None
    return {k: m[k] for k in ("sessions", "trades", "win_rate", "net_pnl", "profit_factor", "expectancy",
                              "max_drawdown_pct", "t_stat")}


def validate(oos: Dict, avg_is_expectancy: float, cfg: TradingConfig) -> Dict:
    g = GATE
    pf = oos["profit_factor"] or 0
    degr_ok = (avg_is_expectancy <= 0) or (oos["expectancy"] >= g["min_oos_vs_is"] * avg_is_expectancy)
    checks = {
        f"At least {g['min_oos_trades']} out-of-sample trades ({oos['trades']})": oos["trades"] >= g["min_oos_trades"],
        f"At least {g['min_oos_sessions']} out-of-sample sessions ({oos['sessions']})": oos["sessions"] >= g["min_oos_sessions"],
        f"Positive net P&L after charges ({oos['net_pnl']:+.2f})": oos["net_pnl"] > 0,
        f"Profit factor at least {g['min_profit_factor']} ({pf})": pf >= g["min_profit_factor"],
        f"Edge is statistically distinguishable from luck (t-stat {oos['t_stat']} vs {g['min_t_stat']})": oos["t_stat"] >= g["min_t_stat"],
        f"Max drawdown within {g['max_drawdown_pct']}% of capital ({oos['max_drawdown_pct']}%)": abs(oos["max_drawdown_pct"] or 0) <= g["max_drawdown_pct"],
        f"Out-of-sample keeps at least {int(g['min_oos_vs_is'] * 100)}% of in-sample performance": degr_ok and oos["expectancy"] > 0,
    }
    passed = all(checks.values())
    if passed:
        summary = "Passed. The strategy can move to extended paper trading. This is not a guarantee of future profit."
    elif oos["trades"] == 0:
        summary = ("Not validated: no trades were placed on data it had not seen, so there is nothing to judge. "
                   "Check that stocks are eligible (data, fundamentals, liquidity) and that the filters are not too strict.")
    elif oos["net_pnl"] <= 0:
        summary = "Not validated: the strategy lost money on data it had not seen. Do not trade it with real money."
    else:
        summary = "Not validated: results are positive but not strong or long enough to rule out luck."
    return {"passed": passed, "checks": checks, "summary": summary}


# ---------------- storage ----------------
def save_result(result: Dict) -> str:
    os.makedirs(RESULTS_DIR, exist_ok=True)
    rid = result.get("id") or uuid.uuid4().hex[:10]
    result["id"] = rid
    result.setdefault("created_at", time.time())
    with open(os.path.join(RESULTS_DIR, f"{rid}.json"), "w") as f:
        json.dump(result, f)
    from .store import get_store
    st = get_store()
    if st:
        from datetime import datetime, timezone
        m = result.get("out_of_sample") or result.get("metrics") or {}
        st.upsert("backtest_results", {"id": rid, "type": result["type"],
                                       "created_at": datetime.fromtimestamp(result["created_at"], timezone.utc).isoformat(),
                                       "net_pnl": m.get("net_pnl"), "trades": m.get("trades"),
                                       "passed": (result.get("verdict") or {}).get("passed"), "result": result},
                  on_conflict="id")
    return rid


def list_results() -> List[Dict]:
    if not os.path.isdir(RESULTS_DIR):
        return []
    out = []
    for fn in os.listdir(RESULTS_DIR):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(RESULTS_DIR, fn)) as f:
                    r = json.load(f)
            except (OSError, ValueError):
                continue
            m = r.get("out_of_sample") or r.get("metrics") or {}
            out.append({"id": r["id"], "type": r["type"], "created_at": r.get("created_at"), "range": r.get("range"),
                        "net_pnl": m.get("net_pnl"), "trades": m.get("trades"),
                        "passed": (r.get("verdict") or {}).get("passed")})
    return sorted(out, key=lambda x: x["created_at"] or 0, reverse=True)


def load_result(rid: str) -> Optional[Dict]:
    p = os.path.join(RESULTS_DIR, f"{os.path.basename(rid)}.json")
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)


def latest_validation() -> Optional[Dict]:
    for r in list_results():
        if r["type"] == "walk_forward":
            return r
    return None
