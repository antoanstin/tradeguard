"""Restore engine state from Supabase on startup, and keep local caches in sync with it."""
import bisect
import json
import logging
import os
import pickle
from datetime import date, datetime, timedelta
from typing import Dict, Optional

from .data import yahoo
from .models import AuditEntry, Order, Side, Trade, TradingConfig
from .store import SupabaseStore

log = logging.getLogger("tradeguard.persistence")


_FRACTION = __import__("re").compile(r"\.(\d{1,6})(?=[+-]|$)")


def _dt(v: str) -> datetime:
    """Parse Postgres timestamps. Supabase trims trailing zeros from microseconds
    ('...57.77975+00:00'), which Python 3.9's fromisoformat rejects, so pad to 6 digits."""
    v = v.replace("Z", "+00:00")
    v = _FRACTION.sub(lambda m: "." + m.group(1).ljust(6, "0"), v)
    return datetime.fromisoformat(v)


def load_state(store: SupabaseStore) -> Dict:
    return {r["key"]: r["value"] for r in store.select("app_state")}


def restore_engine(engine, store: SupabaseStore) -> Dict:
    """Reload config, the active paper run (trades, daily P&L, orders, audit) and the signal source.
    Returns a short report for the UI/logs."""
    state = load_state(store)
    report: Dict = {"config": False, "run": None, "trades": 0, "days": 0}
    sp = (state.get("strategy_params") or {}).get("params")
    if sp:
        try:
            from .core.strategy import StrategyParams
            engine.strategy_params = StrategyParams.from_dict(sp)
            report["strategy"] = (state["strategy_params"].get("label") or sp.get("family"))
        except (TypeError, ValueError):
            pass
    if state.get("config"):
        try:
            engine.cfg = TradingConfig(**state["config"])
            report["config"] = True
            if engine.cfg.live_enabled:
                # Never resume live trading automatically after a restart.
                engine.cfg = TradingConfig(**{**engine.cfg.model_dump(), "mode": "paper", "live_enabled": False})
                open_live = len((state.get("live_positions") or {}).get("positions", []))
                report["live_note"] = ("Live mode was on before the restart and is now OFF. "
                                       + (f"{open_live} live position(s) were open; their stop-losses stay at Zerodha. "
                                          "Re-enable live mode to resume monitoring, or manage them in Kite."
                                          if open_live else "No live positions were open."))
        except Exception as e:  # schema drift: keep running with no config
            report["config_error"] = str(e)
    ar = state.get("active_run")
    if not ar:
        engine.new_run()
        return report
    rid = ar["run_id"]
    runs = store.select("paper_runs", {"id": f"eq.{rid}"})
    if not runs:
        engine.new_run()
        return report
    run = runs[0]
    trades = store.select("paper_trades", {"run_id": f"eq.{rid}", "order": "closed_at.asc"})
    daily = store.select("paper_daily", {"run_id": f"eq.{rid}", "order": "trade_date.asc"})
    orders = store.select("paper_orders", {"run_id": f"eq.{rid}", "order": "created_at.desc"}, limit=200)
    audit = store.select("audit_log", {"run_id": f"eq.{rid}", "order": "id.desc"}, limit=300)

    from .data.regions import BY_KIND
    if run["data_source"] in BY_KIND:  # "replay" (NSE) or "replay_us"
        try:
            from .data.replay import ReplayMarket
            last = date.fromisoformat(run["last_session"]) if run.get("last_session") else None
            start = (last + timedelta(days=1)).isoformat() if last else None
            market = ReplayMarket(start_date=start, region=BY_KIND[run["data_source"]])
            if last and last >= market.sessions[-1]:
                market.finished = True  # nothing new to replay until more data is archived
            engine._reset_state(market)
            report["resumed_from"] = str(market.session_date)
        except Exception as e:
            report["replay_error"] = f"Could not reload real data ({e}); history restored, market is demo"
    elif run["data_source"] == "live_yahoo":
        try:
            from .data.yahoo_live import YahooLiveMarket
            engine._reset_state(YahooLiveMarket())
        except Exception as e:
            report["replay_error"] = f"Could not reload today's prices ({e}); history restored, market is demo"
    engine.run_id = rid
    engine.trades = [Trade(id=t["id"], symbol=t["symbol"], side=Side(t["side"]), quantity=t["quantity"],
                           entry_price=t["entry_price"], exit_price=t["exit_price"], gross_pnl=t["gross_pnl"],
                           charges=t["charges"], net_pnl=t["net_pnl"], exit_reason=t["exit_reason"],
                           strategy=t["strategy"], opened_at=_dt(t["opened_at"]), closed_at=_dt(t["closed_at"]))
                     for t in trades]
    engine.daily = [{"date": d["trade_date"], "realized_pnl": d["realized_pnl"], "charges": d["charges"],
                     "trades": d["trades"], "wins": d["wins"], "suspended": d["suspended"]} for d in daily]
    engine.orders = [Order(id=o["id"], idempotency_key=o["idempotency_key"], signal_id=o.get("signal_id"),
                           symbol=o["symbol"], side=Side(o["side"]), quantity=o["quantity"], order_type=o["order_type"],
                           price=None, status=o["status"], filled_qty=o["filled_qty"], avg_fill_price=o.get("avg_fill_price"),
                           message=o.get("message"), mode=o.get("mode", "paper"), created_at=_dt(o["created_at"]))
                     for o in reversed(orders)]
    engine.risk.seen_keys |= {o.idempotency_key for o in engine.orders}
    engine.audit = [AuditEntry(at=_dt(a["at"]), actor=a["actor"], event=a["event"], details=a["details"])
                    for a in reversed(audit)]
    report.update(run=rid, trades=len(trades), days=len(daily), data_source=run["data_source"])
    if run["data_source"] == "live_yahoo" and engine.market.kind == "live_yahoo":
        # Same trading day: pick up the paper positions that were open before the restart.
        restored = engine.restore_positions(state.get(engine.POSITIONS_KEY))
        if restored:
            report["positions_restored"] = restored

    sig = state.get("signal_source") or {}
    if sig.get("model_id") and engine.market.is_real:
        try:
            from .ml.pipeline import load_meta, load_model
            from .ml.signals import MLSignaler
            model, meta = load_model(sig["model_id"]), load_meta(sig["model_id"])
            market_code = getattr(getattr(engine.market, "region", None), "code", "NSE")
            if model and meta and meta.get("market", "NSE") == market_code:
                engine.signal_model = MLSignaler(model, sig.get("min_ev_R", 0.1), meta["id"], meta["validated"])
                report["model"] = meta["id"]
        except Exception as e:
            report["model_error"] = str(e)
    if state.get("live_positions"):
        engine._state_cache["live_positions"] = state["live_positions"]
    if state.get("tick_seconds"):
        engine.tick_seconds = float(state["tick_seconds"])
    return report


# ---------------- candle archive ----------------
def _symbol_from_cache_file(fn: str):
    # files look like  intraday_RELIANCE.json, daily_IDX_NSEI.json, intraday_MandM.json
    kind, rest = fn.split("_", 1)
    sym = rest[:-5].replace("IDX_", "^").replace("and", "&")
    return kind, sym


def sync_candles_up(store: SupabaseStore) -> Dict:
    """Push locally cached candles newer than what was already pushed (idempotent)."""
    if not os.path.isdir(yahoo.CACHE_DIR):
        return {"pushed": 0}
    state = load_state(store)
    markers: Dict[str, int] = dict(state.get("candle_sync") or {})
    pushed = 0
    for fn in sorted(os.listdir(yahoo.CACHE_DIR)):
        if not fn.endswith(".json") or not (fn.startswith("daily_") or fn.startswith("intraday_")):
            continue
        kind, sym = _symbol_from_cache_file(fn)
        try:
            with open(os.path.join(yahoo.CACHE_DIR, fn)) as f:
                candles = json.load(f)["candles"]
        except (OSError, ValueError, KeyError):
            continue
        key = f"{kind}:{sym}"
        new = [c for c in candles if c["time"] > markers.get(key, 0)]
        if not new:
            continue
        interval = "1d" if kind == "daily" else "5m"
        rows = [{"symbol": sym, "interval": interval, "ts": datetime.utcfromtimestamp(c["time"]).isoformat() + "+00:00",
                 "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"],
                 "volume": c["volume"], "source": "yahoo"} for c in new]
        if store.write_now("candles", rows, on_conflict="symbol,interval,ts", ignore_duplicates=True):
            markers[key] = max(c["time"] for c in new)
            pushed += len(rows)
            store.write_now("app_state", [{"key": "candle_sync", "value": markers, "updated_at": datetime.utcnow().isoformat() + "+00:00"}],
                            on_conflict="key")
    return {"pushed": pushed}


def pull_intraday(store: SupabaseStore, sym: str):
    rows = store.select("candles", {"symbol": f"eq.{sym}", "interval": "eq.5m", "order": "ts.asc"})
    from .models import Candle
    return [Candle(time=int(_dt(r["ts"]).timestamp()), open=r["open"], high=r["high"], low=r["low"],
                   close=r["close"], volume=r["volume"]) for r in rows]


# ---------------- research results ----------------
def sync_research_down(store: SupabaseStore) -> Dict:
    """Copy backtest results and model metadata that exist in Supabase but not locally."""
    from .backtest import RESULTS_DIR
    from .ml.pipeline import MODELS_DIR
    os.makedirs(RESULTS_DIR, exist_ok=True)
    os.makedirs(MODELS_DIR, exist_ok=True)
    got = {"backtests": 0, "models": 0}
    for r in store.select("backtest_results", {"select": "id"}):
        p = os.path.join(RESULTS_DIR, f"{os.path.basename(r['id'])}.json")
        if not os.path.exists(p):
            full = store.select("backtest_results", {"id": f"eq.{r['id']}"})
            if full:
                with open(p, "w") as f:
                    json.dump(full[0]["result"], f)
                got["backtests"] += 1
    for r in store.select("ml_models", {"select": "id"}):
        p = os.path.join(MODELS_DIR, f"{os.path.basename(r['id'])}.json")
        if not os.path.exists(p):
            full = store.select("ml_models", {"id": f"eq.{r['id']}"})
            if full:
                with open(p, "w") as f:
                    json.dump(full[0]["meta"], f)
                got["models"] += 1
    return got


def fetch_model_file(store: SupabaseStore, mid: str, dest: str) -> bool:
    data = store.download(f"{mid}.pkl")
    if not data:
        return False
    pickle.loads(data)  # validate before writing (our own bucket, private)
    with open(dest, "wb") as f:
        f.write(data)
    return True


def sync_research_up(store: SupabaseStore) -> Dict:
    """Upload backtest results and models created before Supabase was connected."""
    from datetime import timezone
    from .backtest import RESULTS_DIR
    from .ml.pipeline import MODELS_DIR
    sent = {"backtests": 0, "models": 0}
    have_bt = {r["id"] for r in store.select("backtest_results", {"select": "id"})}
    have_ml = {r["id"] for r in store.select("ml_models", {"select": "id"})}
    for d, have, kind in ((RESULTS_DIR, have_bt, "backtests"), (MODELS_DIR, have_ml, "models")):
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith(".json") or fn[:-5] in have:
                continue
            try:
                with open(os.path.join(d, fn)) as f:
                    doc = json.load(f)
            except (OSError, ValueError):
                continue
            created = datetime.fromtimestamp(doc.get("created_at", 0), timezone.utc).isoformat()
            if kind == "backtests":
                m = doc.get("out_of_sample") or doc.get("metrics") or {}
                ok = store.write_now("backtest_results", [{"id": doc["id"], "type": doc["type"], "created_at": created,
                                     "net_pnl": m.get("net_pnl"), "trades": m.get("trades"),
                                     "passed": (doc.get("verdict") or {}).get("passed"), "result": doc}], on_conflict="id")
            else:
                pkl = os.path.join(d, f"{doc['id']}.pkl")
                if not os.path.exists(pkl):
                    continue
                with open(pkl, "rb") as f:
                    data = f.read()
                ok = True
                try:
                    store._do_upload(f"{doc['id']}.pkl", data)
                except Exception as e:
                    store.stats["last_error"] = f"upload {doc['id']}.pkl: {e}"
                    ok = False
                ok = ok and store.write_now("ml_models", [{"id": doc["id"], "kind": doc["kind"], "validated": doc["validated"],
                                            "created_at": created, "storage_path": f"{doc['id']}.pkl", "meta": doc}],
                                            on_conflict="id")
            sent[kind] += 1 if ok else 0
    return sent
