"""Walk-forward training/evaluation of ML models, validation gate and model registry.

For each fold (expanding window): train on all days before the test window, then
  1. score predictions on the unseen test days (AUC, Brier skill, calibration, range coverage)
  2. trade the unseen test days through the real engine with the model as signal source
Only these out-of-sample numbers decide whether a model is "validated". The flag is set
here, by the pipeline -- never by hand.
"""
import json
import os
import pickle
import time
import uuid
from collections import Counter
from typing import Callable, Dict, List, Optional

import numpy as np

from ..core.analysis import analyze
from ..backtest import compute_metrics, equity_curve, run_range, validate
from ..core.strategy import StrategyParams
from ..data.yahoo import CACHE_DIR
from ..models import TradingConfig
from .dataset import build_dataset
from .features import FEATURE_LABELS, FEATURE_VERSION, FEATURES
from .models import HAS_XGB, KIND_LABELS, KINDS, MLModel, classification_metrics, quantile_coverage
from .signals import MLSignaler

MODELS_DIR = os.path.join(CACHE_DIR, "models")
COVERAGE_RANGE = (0.70, 0.90)  # an 80% band should contain ~80% of outcomes


def evaluate_and_train(market, cfg: TradingConfig, params: StrategyParams, kinds: Optional[List[str]] = None,
                       min_train: int = 30, test: int = 10, step: int = 2, min_ev_R: float = 0.1,
                       progress: Optional[Callable[[float, str], None]] = None) -> Dict:
    kinds = kinds or KINDS
    n = len(market.sessions)
    if min_train + test > n:
        raise ValueError(f"Need at least {min_train + test} sessions; only {n} available")
    prog = progress or (lambda f, m: None)
    check_eligibility(market, params, cfg.max_atr_pct)
    df = build_dataset(market, params, step, progress=lambda f, m: prog(0.35 * f, m))
    if df.empty:
        raise ValueError("No training samples were produced")
    folds = [(t0, min(t0 + test - 1, n - 1)) for t0 in range(min_train, n - 1, test) if t0 + 1 < n]
    folds = [f for f in folds if f[1] - f[0] >= 1]
    total = len(kinds) * len(folds) + len(folds) + 1
    done = [0]

    def tick(msg):
        done[0] += 1
        prog(0.35 + 0.6 * done[0] / total, msg)

    # rule-based baseline on the same unseen windows
    base_trades, base_daily = [], []
    for t0, t1 in folds:
        r = run_range(market, cfg, params, t0, t1)
        base_trades += r["trades"]; base_daily += r["daily"]
        tick(f"Rule baseline on {market.sessions[t0]} → {market.sessions[t1]}")
    baseline = compute_metrics(base_trades, base_daily, cfg.capital)

    results = {}
    for kind in kinds:
        ys = {"long": [], "short": []}; ps = {"long": [], "short": []}
        fwd, q10, q90 = [], [], []
        trades, daily, fold_rows = [], [], []
        for k, (t0, t1) in enumerate(folds, 1):
            train_days = set(market.sessions[:t0])
            test_days = set(market.sessions[t0:t1 + 1])
            tr = df[df["date"].isin(train_days)]
            te = df[df["date"].isin(test_days)]
            model = MLModel(kind, params.stop_atr_mult, params.target_r_mult).fit(tr)
            pr = model.predict_frame(te)
            for side in ("long", "short"):
                ys[side] += te[f"y_{side}"].tolist(); ps[side] += pr[f"p_{side}"].tolist()
            fwd += te["fwd_ret"].tolist(); q10 += pr["q10"].tolist(); q90 += pr["q90"].tolist()
            r = run_range(market, cfg, params, t0, t1, signal_model=MLSignaler(model, min_ev_R))
            trades += r["trades"]; daily += r["daily"]
            fm = compute_metrics(r["trades"], r["daily"], cfg.capital)
            fold_rows.append({"fold": k, "train": [str(market.sessions[0]), str(market.sessions[t0 - 1])],
                              "test": [str(market.sessions[t0]), str(market.sessions[t1])], "train_samples": int(len(tr)),
                              "test_samples": int(len(te)), "trades": fm["trades"], "net_pnl": fm["net_pnl"]})
            tick(f"{KIND_LABELS[kind]}: fold {k}/{len(folds)}")
        cl = {s: classification_metrics(np.array(ys[s]), np.array(ps[s])) for s in ("long", "short")}
        tm = compute_metrics(trades, daily, cfg.capital)
        cov = quantile_coverage(np.array(fwd), np.array(q10), np.array(q90))
        skill = np.mean([cl[s]["brier_skill"] or 0 for s in cl])
        verdict = validate(tm, 0.0, cfg)
        verdict["checks"][f"Calibrated probabilities beat the base rate (Brier skill {skill:.4f} > 0)"] = bool(skill > 0)
        verdict["checks"][f"80% price range holds ~80% of outcomes (coverage {cov:.0%})"] = bool(COVERAGE_RANGE[0] <= cov <= COVERAGE_RANGE[1])
        verdict["passed"] = all(verdict["checks"].values())
        if not verdict["passed"] and tm["net_pnl"] > 0:
            verdict["summary"] = "Not validated: results are positive but not strong, long or reliable enough to rule out luck."
        results[kind] = {"label": KIND_LABELS[kind], "classification": cl, "trading": tm, "range_coverage": cov,
                         "brier_skill_avg": round(float(skill), 4), "folds": fold_rows, "verdict": verdict,
                         "equity": equity_curve(daily, cfg.capital)}

    # choose by probability quality (less selection bias than picking the best P&L)
    best = max(kinds, key=lambda k: results[k]["brier_skill_avg"])
    prog(0.97, f"Training final {KIND_LABELS[best]} on all {n} sessions")
    final = MLModel(best, params.stop_atr_mult, params.target_r_mult).fit(df)
    importance = _global_importance(final, df)
    mid = uuid.uuid4().hex[:10]
    meta = {
        "id": mid, "created_at": time.time(), "kind": best, "kind_label": KIND_LABELS[best],
        "market": getattr(getattr(market, "region", None), "code", "NSE"),
        "validated": bool(results[best]["verdict"]["passed"]),
        "xgboost_available": HAS_XGB, "feature_version": FEATURE_VERSION, "features": FEATURES,
        "label": {"stop_atr_mult": params.stop_atr_mult, "target_r_mult": params.target_r_mult,
                  "horizon": "until 15:15 square-off", "sampling_step_bars": step},
        "min_ev_R": min_ev_R, "data_range": [str(market.sessions[0]), str(market.sessions[-1])],
        "samples": int(len(df)), "sessions": n, "settings": {"min_train": min_train, "test": test},
        "results": results, "baseline": baseline, "baseline_equity": equity_curve(base_daily, cfg.capital),
        "importance": importance, "selection_rule": "highest out-of-sample Brier skill",
        "notes": ["Fundamentals are not used as features (no point-in-time history).",
                  "Expected value treats end-of-day exits as losses: a conservative simplification.",
                  "LSTM not trained: too little data for a sequence model to beat tree models."],
    }
    final.meta = meta
    save_model(final, meta)
    prog(1.0, "Done")
    return meta


def check_eligibility(market, params: StrategyParams, max_atr_pct: float) -> None:
    """Fail fast if no stock can be traded (e.g. fundamentals failed to load). Otherwise training
    produces no samples or a model that never trades, which looks like a result but is not one."""
    last = len(market.sessions) - 1
    market.reset(last, last)
    while market.bar + 1 < params.min_bars and market.advance():
        pass
    reasons: Counter = Counter()
    for sym in market.meta:
        a = analyze(market, sym, max_atr_pct)
        if a["eligible"]:
            return
        reasons.update(r.split(" (")[0] for r in a["ineligible_reasons"])
    why = ", ".join(f"{r} ({c})" for r, c in reasons.most_common(3)) or "no stocks loaded"
    raise ValueError(f"No stock is eligible to trade on {market.sessions[-1]}, so there is nothing to learn from: "
                     f"{why}. Fix the data (e.g. reload fundamentals) before training.")


def _global_importance(model: MLModel, df, sample: int = 150) -> List[Dict]:
    rows = df.sample(min(sample, len(df)), random_state=0)
    acc: Dict[str, float] = {f: 0.0 for f in FEATURES}
    for _, r in rows.iterrows():
        for c in model.explain({f: float(r[f]) for f in FEATURES}, "long", top=len(FEATURES)):
            acc[c["feature"]] += abs(c["effect"])
    tot = sum(acc.values()) or 1
    out = [{"feature": f, "label": FEATURE_LABELS.get(f, f), "importance": round(v / tot, 4)} for f, v in acc.items()]
    return sorted(out, key=lambda x: -x["importance"])[:12]


# ---------------- registry ----------------
def save_model(model: MLModel, meta: Dict) -> None:
    os.makedirs(MODELS_DIR, exist_ok=True)
    with open(os.path.join(MODELS_DIR, f"{meta['id']}.pkl"), "wb") as f:
        pickle.dump(model, f)
    with open(os.path.join(MODELS_DIR, f"{meta['id']}.json"), "w") as f:
        json.dump(meta, f)
    from ..store import get_store
    st = get_store()
    if st:
        from datetime import datetime, timezone
        with open(os.path.join(MODELS_DIR, f"{meta['id']}.pkl"), "rb") as f:
            st.upload(f"{meta['id']}.pkl", f.read())
        st.upsert("ml_models", {"id": meta["id"], "kind": meta["kind"], "validated": meta["validated"],
                                "created_at": datetime.fromtimestamp(meta["created_at"], timezone.utc).isoformat(),
                                "storage_path": f"{meta['id']}.pkl", "meta": meta}, on_conflict="id")


def list_models() -> List[Dict]:
    if not os.path.isdir(MODELS_DIR):
        return []
    out = []
    for fn in os.listdir(MODELS_DIR):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(MODELS_DIR, fn)) as f:
                    m = json.load(f)
            except (OSError, ValueError):
                continue
            r = m["results"][m["kind"]]
            out.append({"id": m["id"], "created_at": m["created_at"], "kind": m["kind"], "kind_label": m["kind_label"],
                        "market": m.get("market", "NSE"),
                        "validated": m["validated"], "data_range": m["data_range"],
                        "oos_net_pnl": r["trading"]["net_pnl"], "brier_skill": r["brier_skill_avg"]})
    return sorted(out, key=lambda x: -x["created_at"])


def load_meta(mid: str) -> Optional[Dict]:
    p = os.path.join(MODELS_DIR, f"{os.path.basename(mid)}.json")
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)


def load_model(mid: str) -> Optional[MLModel]:
    p = os.path.join(MODELS_DIR, f"{os.path.basename(mid)}.pkl")  # only files this app wrote
    if not os.path.exists(p):
        from ..store import get_store
        st = get_store()
        if not st:
            return None
        from ..persistence import fetch_model_file
        os.makedirs(MODELS_DIR, exist_ok=True)
        if not fetch_model_file(st, os.path.basename(mid), p):
            return None
    with open(p, "rb") as f:
        return pickle.load(f)
