"""Model zoo, calibration, quantile ranges and per-prediction explanations.

Kinds:
  logreg -- logistic regression (linear baseline; hard to overfit)
  rf     -- random forest
  gbm    -- gradient-boosted trees: XGBoost if its runtime is available, otherwise
            scikit-learn's HistGradientBoosting (same model family)

LSTM is intentionally not included: with ~60 days of 5-min data, a sequence model would
mostly memorise noise. Revisit only if the data archive grows a lot AND it beats the
tree models in walk-forward tests.
"""
import math
import warnings
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .features import FEATURES

# The engine predicts tiny batches (one row per stock) every bar; thread pools cost far more
# than they save at that size and made runs ~10x slower. Use one thread for BLAS/OpenMP.
try:
    from threadpoolctl import threadpool_limits
    threadpool_limits(1)
except Exception:  # pragma: no cover
    pass

try:  # XGBoost needs the OpenMP runtime (macOS: brew install libomp)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from xgboost import XGBClassifier  # type: ignore
    HAS_XGB = True
except Exception:
    HAS_XGB = False

KINDS = ["logreg", "rf", "gbm"]
KIND_LABELS = {"logreg": "Logistic regression", "rf": "Random forest",
               "gbm": "XGBoost" if HAS_XGB else "Gradient boosting (sklearn; XGBoost unavailable)"}
QUANTILES = (0.1, 0.5, 0.9)


def make_classifier(kind: str, seed: int = 0):
    if kind == "logreg":
        return make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=500))
    if kind == "rf":
        return RandomForestClassifier(n_estimators=150, max_depth=6, min_samples_leaf=100, n_jobs=1, random_state=seed)
    if kind == "gbm":
        if HAS_XGB:
            return XGBClassifier(n_estimators=200, max_depth=3, learning_rate=0.05, subsample=0.8,
                                 colsample_bytree=0.8, min_child_weight=50, random_state=seed, verbosity=0)
        return HistGradientBoostingClassifier(max_iter=200, max_depth=3, learning_rate=0.05,
                                              min_samples_leaf=100, l2_regularization=1.0, random_state=seed)
    raise ValueError(f"Unknown model kind {kind}")


P_MIN, P_MAX = 0.01, 0.99  # never claim certainty


class Calibrated:
    """Classifier + sigmoid (Platt) calibration fitted on later, held-out days.
    Isotonic calibration was tried first; with only a few thousand calibration samples it
    produced 0%/100% probabilities at the extremes, so the smoother sigmoid is used."""

    def __init__(self, kind: str):
        self.kind = kind
        self.clf = make_classifier(kind)
        self.iso: Optional[LogisticRegression] = None
        self.base_rate = 0.0

    def fit(self, X: np.ndarray, y: np.ndarray, dates: pd.Series):
        self.base_rate = float(y.mean())
        days = sorted(dates.unique())
        cut = days[max(1, int(len(days) * 0.8))] if len(days) >= 5 else None
        if cut is None or y.sum() < 20:
            self.clf.fit(X, y)
            return self
        fit_m = (dates < cut).values
        self.clf.fit(X[fit_m], y[fit_m])
        raw = self.clf.predict_proba(X[~fit_m])[:, 1]
        if len(np.unique(y[~fit_m])) == 2:
            self.iso = LogisticRegression(C=1.0).fit(_logit(raw), y[~fit_m])
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        p = self.clf.predict_proba(X)[:, 1]
        if self.iso is not None:
            p = self.iso.predict_proba(_logit(p))[:, 1]
        return np.clip(p, P_MIN, P_MAX)


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p)).reshape(-1, 1)


class MLModel:
    """Long + short win-probability models and return-quantile models, with the label geometry."""

    def __init__(self, kind: str, stop_atr_mult: float, target_r_mult: float):
        self.kind = kind
        self.stop_atr_mult = stop_atr_mult
        self.target_r_mult = target_r_mult
        self.features = list(FEATURES)
        self.long: Optional[Calibrated] = None
        self.short: Optional[Calibrated] = None
        self.quant: Dict[float, HistGradientBoostingRegressor] = {}
        self.medians: Dict[str, float] = {}
        self.meta: Dict = {}

    def fit(self, df: pd.DataFrame) -> "MLModel":
        X = df[self.features].values.astype(float)
        self.medians = {f: float(df[f].median()) for f in self.features}
        self.long = Calibrated(self.kind).fit(X, df["y_long"].values, df["date"])
        self.short = Calibrated(self.kind).fit(X, df["y_short"].values, df["date"])
        for q in QUANTILES:
            self.quant[q] = HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=150, max_depth=3,
                                                          learning_rate=0.05, min_samples_leaf=100).fit(X, df["fwd_ret"].values)
        return self

    def predict_frame(self, F: pd.DataFrame) -> pd.DataFrame:
        X = F[self.features].values.astype(float)
        out = pd.DataFrame(index=F.index)
        out["p_long"] = self.long.predict(X)
        out["p_short"] = self.short.predict(X)
        for q in QUANTILES:
            out[f"q{int(q * 100)}"] = self.quant[q].predict(X)
        return out

    def expected_R(self, p: float, cost_R: float) -> float:
        """Approximate expectancy in stop units: win -> +r, otherwise -1 (timeouts treated as losses)."""
        return p * self.target_r_mult - (1 - p) - cost_R

    def explain(self, row: Dict[str, float], side: str, top: int = 5) -> List[Dict]:
        """Local explanation: how much the probability changes if each feature is set to its typical value."""
        model = self.long if side == "long" else self.short
        x = np.array([[row[f] for f in self.features]], dtype=float)
        base = float(model.predict(x)[0])
        batch = np.repeat(x, len(self.features), axis=0)
        for i, f in enumerate(self.features):
            batch[i, i] = self.medians[f]
        alt = model.predict(batch)
        contrib = [{"feature": f, "value": row[f], "effect": round(base - float(alt[i]), 4)} for i, f in enumerate(self.features)]
        contrib.sort(key=lambda c: abs(c["effect"]), reverse=True)
        return [c for c in contrib[:top] if abs(c["effect"]) > 1e-4]


# ---------------- evaluation helpers ----------------
def classification_metrics(y: np.ndarray, p: np.ndarray) -> Dict:
    from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
    y = np.asarray(y); p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    if len(y) == 0:
        return {}
    base = float(y.mean())
    brier = float(brier_score_loss(y, p))
    brier_base = base * (1 - base)
    auc = float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None
    bins = []
    edges = np.linspace(0, 1, 11)
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if m.sum() >= 30:
            bins.append({"predicted": round(float(p[m].mean()), 3), "actual": round(float(y[m].mean()), 3), "count": int(m.sum())})
    return {"n": int(len(y)), "base_rate": round(base, 4), "auc": None if auc is None else round(auc, 4),
            "brier": round(brier, 5), "brier_skill": round(1 - brier / brier_base, 4) if brier_base > 0 else None,
            "log_loss": round(float(log_loss(y, p, labels=[0, 1])), 4), "reliability": bins}


def quantile_coverage(y: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> float:
    y = np.asarray(y)
    return round(float(((y >= lo) & (y <= hi)).mean()), 4) if len(y) else math.nan
