"""Build the training table by replaying real sessions bar by bar (cached per session)."""
import os
import pickle
from typing import Callable, List, Optional

import pandas as pd

from ..core.analysis import analyze
from ..core.strategy import StrategyParams
from ..data.yahoo import CACHE_DIR
from .features import COST_PCT, FEATURE_VERSION, features_at, triple_barrier

ML_DIR = os.path.join(CACHE_DIR, "ml")


def _cache_path(day, p: StrategyParams, step: int, market_code: str = "NSE") -> str:
    os.makedirs(ML_DIR, exist_ok=True)
    prefix = "" if market_code == "NSE" else f"{market_code}_"  # NSE keeps its existing cache files
    return os.path.join(ML_DIR, f"{prefix}ds_v{FEATURE_VERSION}_k{p.stop_atr_mult}_r{p.target_r_mult}_s{step}_"
                                f"b{p.min_bars}-{p.last_entry_bar}_{day}.pkl")


def session_rows(market, si: int, p: StrategyParams, step: int = 2, max_atr_pct: float = 4.0) -> List[dict]:
    market.reset(si, si)
    day = market.session_date
    rows = []
    while market.advance():
        n = market.bar + 1
        if n < p.min_bars or n > p.last_entry_bar or (n - p.min_bars) % step:
            continue
        ts = market.timeline[market.bar]
        sq_ts = market.timeline[min(market.square_off_bar, len(market.timeline) - 1)]
        for sym in market.meta:
            if len(market.session[sym]) < n - 3 or market.session[sym][-1].time != ts:
                continue  # missing bars: skip rather than guess
            if not analyze(market, sym, max_atr_pct)["eligible"]:
                continue
            f = features_at(market, sym, max_atr_pct)
            if f is None:
                continue
            entry = market.session[sym][-1].close
            sd = p.stop_atr_mult * f.pop("_atr5")
            all_bars = market._intra[sym][day]
            future = [all_bars[t] for t in sorted(all_bars) if ts < t <= sq_ts]
            lg = triple_barrier(entry, sd, p.target_r_mult, future, "long")
            sh = triple_barrier(entry, sd, p.target_r_mult, future, "short")
            close_sq = future[-1].close if future else entry
            rows.append({**f, "date": day, "symbol": sym, "bar": n, "entry": entry, "stop_dist": sd,
                         "y_long": lg["win"], "R_long": lg["R"], "y_short": sh["win"], "R_short": sh["R"],
                         "fwd_ret": close_sq / entry - 1, "cost_R": COST_PCT * entry / sd})
    return rows


def build_dataset(market, p: StrategyParams, step: int = 2, indices: Optional[List[int]] = None,
                  progress: Optional[Callable[[float, str], None]] = None) -> pd.DataFrame:
    indices = list(range(len(market.sessions))) if indices is None else indices
    frames = []
    for k, si in enumerate(indices):
        day = market.sessions[si]
        path = _cache_path(day, p, step, getattr(getattr(market, "region", None), "code", "NSE"))
        rows = None
        if os.path.exists(path):
            try:
                with open(path, "rb") as fh:
                    rows = pickle.load(fh)
            except Exception:
                rows = None
        if rows is None:
            rows = session_rows(market, si, p, step)
            with open(path, "wb") as fh:
                pickle.dump(rows, fh)
        frames.append(pd.DataFrame(rows))
        if progress:
            progress((k + 1) / len(indices), f"Building features: {day}")
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return df
