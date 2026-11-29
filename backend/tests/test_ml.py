import numpy as np
import pandas as pd
import pytest

from app.engine import Engine
from app.ml.features import FEATURES, features_at, triple_barrier
from app.ml.models import MLModel, classification_metrics, quantile_coverage
from app.ml.signals import MLSignaler
from app.models import Candle, TradingConfig
from tests.test_backtest import CFG, market  # noqa: F401  (fixture)


def bar(o, h, l, c):
    return Candle(time=0, open=o, high=h, low=l, close=c, volume=1)


def test_triple_barrier_long_and_short():
    up = [bar(100, 100.5, 99.8, 100.4), bar(100.4, 102.1, 100.3, 102)]
    assert triple_barrier(100, 1.0, 2.0, up, "long") == {"win": 1, "R": 2.0}
    assert triple_barrier(100, 1.0, 2.0, up, "short")["win"] == 0
    both = [bar(100, 102.5, 98.5, 101)]          # stop and target in the same bar -> conservative loss
    assert triple_barrier(100, 1.0, 2.0, both, "long")["win"] == 0
    gap = [bar(97, 97.5, 96.5, 97)]               # gap through the stop -> loss larger than 1R
    assert triple_barrier(100, 1.0, 2.0, gap, "long")["R"] == pytest.approx(-3.0)
    flat = [bar(100, 100.2, 99.9, 100.5)]         # neither barrier -> mark to square-off close
    assert triple_barrier(100, 1.0, 2.0, flat, "long") == {"win": 0, "R": pytest.approx(0.5)}


def test_features_do_not_change_when_future_bars_arrive(market):
    for _ in range(30):
        market.advance()
    f1 = features_at(market, "AAA")
    snapshot = list(market.session["AAA"])
    market.advance()
    market.session["AAA"] = snapshot  # roll back to the earlier view
    market.index_session = market.index_session[:-1]
    market.bank_session = market.bank_session[:-1]
    market.bar -= 1
    f2 = features_at(market, "AAA")
    assert f1 == f2 and set(FEATURES) <= set(f1)


def _synthetic(n_days=40, per_day=200, seed=0):
    rng = np.random.default_rng(seed)
    days = pd.date_range("2026-01-01", periods=n_days, freq="B").date
    rows = []
    for d in days:
        X = rng.normal(size=(per_day, len(FEATURES)))
        logit = 1.5 * X[:, 0] - 1.0
        y = (rng.random(per_day) < 1 / (1 + np.exp(-logit))).astype(int)
        for i in range(per_day):
            rows.append({**dict(zip(FEATURES, X[i])), "date": d, "y_long": y[i], "y_short": 1 - y[i],
                         "fwd_ret": 0.002 * X[i, 0] + rng.normal(0, 0.003)})
    return pd.DataFrame(rows)


@pytest.mark.parametrize("kind", ["logreg", "rf", "gbm"])
def test_models_learn_real_signal_and_are_calibrated(kind):
    df = _synthetic()
    tr, te = df[df["date"] < df["date"].unique()[30]], df[df["date"] >= df["date"].unique()[30]]
    m = MLModel(kind, 1.5, 2.0).fit(tr)
    p = m.predict_frame(te)
    cm = classification_metrics(te["y_long"].values, p["p_long"].values)
    assert cm["auc"] > 0.7 and cm["brier_skill"] > 0.05
    for b in cm["reliability"]:                      # calibrated: predicted ~= observed
        assert abs(b["predicted"] - b["actual"]) < 0.15
    cov = quantile_coverage(te["fwd_ret"].values, te["fwd_ret"].values * 0 + p["q10"].values, p["q90"].values)
    assert 0.65 < cov < 0.95


def test_no_signal_model_learns_nothing():
    df = _synthetic()
    df["y_long"] = np.random.default_rng(1).integers(0, 2, len(df))
    tr, te = df.iloc[: len(df) * 3 // 4], df.iloc[len(df) * 3 // 4:]
    p = MLModel("logreg", 1.5, 2.0).fit(tr).predict_frame(te)
    assert classification_metrics(te["y_long"].values, p["p_long"].values)["brier_skill"] < 0.02


def test_explanations_point_at_the_informative_feature():
    df = _synthetic()
    m = MLModel("logreg", 1.5, 2.0).fit(df)
    row = {f: 0.0 for f in FEATURES}; row[FEATURES[0]] = 2.0
    top = m.explain(row, "long", top=1)[0]
    assert top["feature"] == FEATURES[0] and top["effect"] > 0


def test_engine_uses_ml_signals_through_the_risk_manager(market):
    class Always:
        """Stub model: always very confident long."""
        kind, stop_atr_mult, target_r_mult = "logreg", 1.5, 2.0
        def predict_frame(self, F):
            return pd.DataFrame({"p_long": 0.9, "p_short": 0.05, "q10": -0.01, "q50": 0.0, "q90": 0.01}, index=F.index)
        def expected_R(self, p, cost_R):
            return MLModel.expected_R(self, p, cost_R)
        def explain(self, row, side, top=5):
            return []
    e = Engine(market=market)
    e.set_config(TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                               daily_profit_target=1_000, capital_per_trade_pct=20, max_trades_per_day=2))
    e.signal_model = MLSignaler(Always(), 0.1, "stub", validated=False)
    e.auto_execute_paper = True
    e.simulate_days(1)
    assert e.trades and all(t.strategy == "ml_logreg" for t in e.trades)
    assert max(d["trades"] for d in e.daily) <= 2       # risk limits still apply
    assert all(s.probability == 0.9 for s in e.signals.values())
    assert any("NOT validated" in r for s in e.signals.values() for r in s.reasons)


def test_training_refuses_when_no_stock_is_eligible(market, monkeypatch):
    from app.core.strategy import DEFAULT_PARAMS
    from app.data import yahoo
    from app.data import replay as rp
    from app.ml import pipeline
    from tests.test_replay import SYMS
    pipeline.check_eligibility(market, DEFAULT_PARAMS, CFG.max_atr_pct)  # fundamentals loaded: passes
    monkeypatch.setattr(yahoo, "fetch_fundamentals", lambda s, refresh=False, region=None: {"available": False})
    bare = rp.ReplayMarket(universe=SYMS, prefetch_fundamentals=False)  # fundamentals never loaded
    with pytest.raises(ValueError, match="fundamentals not available"):
        pipeline.evaluate_and_train(bare, CFG, DEFAULT_PARAMS, ["logreg"], min_train=5, test=3)
