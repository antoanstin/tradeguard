"""Turns model predictions into trade setups for the engine. The risk manager still decides."""
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..models import Side
from .features import COST_PCT, FEATURE_LABELS, features_at
from .models import KIND_LABELS, MLModel


def describe_effect(c: Dict) -> str:
    name = FEATURE_LABELS.get(c["feature"], c["feature"])
    direction = "raises" if c["effect"] > 0 else "lowers"
    return f"{name} ({c['value']:.3g}) {direction} the probability by {abs(c['effect']) * 100:.1f} pts"


def predict_one(model: MLModel, market, sym: str, max_atr_pct: float = 4.0) -> Optional[Dict]:
    f = features_at(market, sym, max_atr_pct)
    if f is None:
        return None
    atr5 = f.pop("_atr5")
    price = market.ltp(sym)
    sd = model.stop_atr_mult * atr5
    cost_R = COST_PCT * price / sd
    pr = model.predict_frame(pd.DataFrame([f])).iloc[0]
    out = {"price": round(price, 2), "stop_dist": round(sd, 2), "cost_R": round(cost_R, 3),
           "breakeven_prob": round((1 + cost_R) / (1 + model.target_r_mult), 3),
           "range_low": round(price * (1 + pr["q10"]), 2), "range_mid": round(price * (1 + pr["q50"]), 2),
           "range_high": round(price * (1 + pr["q90"]), 2), "sides": {}}
    for side, key in (("long", "p_long"), ("short", "p_short")):
        p = float(pr[key])
        ev = model.expected_R(p, cost_R)
        out["sides"][side] = {
            "probability": round(p, 4),
            "expected_R": round(ev, 3),
            "expected_return_pct": round(ev * sd / price * 100, 3),
            "downside_pct": round(-sd / price * 100, 3),
            "stop": round(price - sd if side == "long" else price + sd, 2),
            "target": round(price + model.target_r_mult * sd if side == "long" else price - model.target_r_mult * sd, 2),
            "reasons": [describe_effect(c) for c in model.explain(f, side)],
        }
    return out


class MLSignaler:
    def __init__(self, model: MLModel, min_ev_R: float = 0.1, model_id: Optional[str] = None, validated: bool = False):
        self.model = model
        self.min_ev_R = min_ev_R
        self.model_id = model_id
        self.validated = validated
        self.name = f"ml_{model.kind}"

    def setups(self, market, candidates: List[Tuple[str, Dict]], max_atr_pct: float = 4.0) -> List[Tuple[str, Dict]]:
        rows, syms = [], []
        for sym, analysis in candidates:
            if not analysis["eligible"]:
                continue
            f = features_at(market, sym, max_atr_pct)
            if f is not None:
                rows.append(f); syms.append(sym)
        if not rows:
            return []
        F = pd.DataFrame(rows)
        P = self.model.predict_frame(F)
        out = []
        r = self.model.target_r_mult
        for i, sym in enumerate(syms):
            price = market.ltp(sym)
            sd = self.model.stop_atr_mult * F.iloc[i]["_atr5"]
            cost_R = COST_PCT * price / sd
            best = None
            for side, key in (("long", "p_long"), ("short", "p_short")):
                p = float(P.iloc[i][key])
                ev = self.model.expected_R(p, cost_R)
                if ev >= self.min_ev_R and (best is None or ev > best[2]):
                    best = (side, p, ev)
            if not best:
                continue
            side, p, ev = best
            feats = {k: float(v) for k, v in F.iloc[i].items() if k != "_atr5"}
            reasons = [
                f"{KIND_LABELS[self.model.kind]} estimates a {p:.0%} chance the target is hit before the stop "
                f"(break-even after costs: {(1 + cost_R) / (1 + r):.0%})",
                f"Expected value {ev:+.2f}R after charges and slippage (R = planned risk per share)",
                f"Likely range by 15:15: ₹{price * (1 + P.iloc[i]['q10']):.2f} – ₹{price * (1 + P.iloc[i]['q90']):.2f} (80% band)",
            ] + [describe_effect(c) for c in self.model.explain(feats, side, top=3)]
            if not self.validated:
                reasons.append("Model NOT validated: research / paper trading only")
            out.append((sym, {
                "side": Side.BUY if side == "long" else Side.SELL,
                "entry": round(price, 2),
                "stop": round(price - sd if side == "long" else price + sd, 2),
                "target": round(price + r * sd if side == "long" else price - r * sd, 2),
                "reasons": reasons,
                "confidence": "medium" if ev >= 0.3 else "low",
                "strategy": self.name,
                "probability": round(p, 4),
                "expected_return_pct": round(ev * sd / price * 100, 3),
                "downside_pct": round(-sd / price * 100, 3),
                "range_low": round(price * (1 + P.iloc[i]["q10"]), 2),
                "range_high": round(price * (1 + P.iloc[i]["q90"]), 2),
                "model_id": self.model_id,
            }))
        return out
