"""FastAPI app. Run: uvicorn app.main:app --reload --port 8000"""
import asyncio
import os
import threading
import time
import uuid
from collections import defaultdict
from datetime import date
from typing import Dict, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel, Field

from .core.analysis import analyze
from .data.demo import DemoMarket
from .engine import market_labels, Engine
from .models import TradingConfig

TICK_SECONDS = float(os.getenv("TICK_SECONDS", "10"))  # demo: one 5-min bar per 10s

app = FastAPI(title="TradeGuard API", version="0.1.0")
# Login check first, CORS added after so it wraps it (401s still carry CORS headers)
from .store import load_env as _load_env  # noqa: E402
_load_env()
from .auth import AuthMiddleware, AuthService, MIN_PASSWORD, allowed_emails, setup_enabled  # noqa: E402

AUTH = AuthService()
app.add_middleware(AuthMiddleware, service=AUTH)

# Restoring saved state can mean downloading years of prices (Yahoo, Supabase). That runs in the
# background so the server answers at once; until it is done, /api calls get a clear 503.
READY = threading.Event()
STARTUP_ALLOWED = {"/api/health", "/api/auth/status"}


class StartingUpMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        p = request.url.path
        if READY.is_set() or request.method == "OPTIONS" or not p.startswith("/api/") or p in STARTUP_ALLOWED:
            return await call_next(request)
        return JSONResponse({"detail": "Starting up: restoring your paper trading and loading market data. Try again in a minute."},
                            status_code=503, headers={"Retry-After": "15"})


app.add_middleware(StartingUpMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",") if o.strip()],
    allow_methods=["*"], allow_headers=["*"],
)
engine = Engine(seed=int(os.getenv("DEMO_SEED", "7")))
engine.tick_seconds = TICK_SECONDS
STORE_REPORT: Dict = {}


def _background_sync():
    """Push new candles to the archive and pull research results made on other machines."""
    from .persistence import sync_candles_up, sync_research_down, sync_research_up
    from .store import get_store
    st = get_store()
    if not st:
        return
    try:
        STORE_REPORT["sync_running"] = True
        STORE_REPORT["candles"] = sync_candles_up(st)
        STORE_REPORT["research"] = sync_research_down(st)
        STORE_REPORT["research_uploaded"] = sync_research_up(st)
    except Exception as e:
        STORE_REPORT["sync_error"] = str(e)[:300]
    finally:
        STORE_REPORT["sync_running"] = False


def _init_persistence():
    from .persistence import restore_engine
    from .store import init_store
    st = init_store()
    if not st:
        engine.new_run()
        return
    ping = st.ping()
    STORE_REPORT["ping"] = ping
    if not ping["ok"]:
        engine.new_run()  # keep working locally; status shows the error
        return
    engine.store = st
    try:
        with engine.lock:
            STORE_REPORT["restored"] = restore_engine(engine, st)
    except Exception as e:
        STORE_REPORT["restore_error"] = str(e)[:300]
        if not engine.run_id:
            engine.new_run()
    threading.Thread(target=_background_sync, daemon=True).start()


def _startup_restore():
    try:
        _init_persistence()
    except Exception as e:  # never stay "starting" forever
        STORE_REPORT["restore_error"] = str(e)[:300]
        if not engine.run_id:
            engine.new_run()
    finally:
        STORE_REPORT["startup_seconds"] = round(time.monotonic() - _BOOT, 1)
        try:
            AUTOPILOT._load()  # its saved state lives in the database, which is only connected now
        except Exception:
            pass
        READY.set()


_BOOT = time.monotonic()

# ---------- broker (Phase 7: connect + read-only; no live orders) ----------
from .brokers.manager import BrokerManager, live_checklist  # noqa: E402

BROKER = BrokerManager()

# ---------- autopilot: trades paper money on its own 09:00-18:00 IST every day ----------
from .autopilot import Autopilot  # noqa: E402


def _autopilot_live_market():
    """The autopilot trades today's real NSE prices (Yahoo, real time). Switching starts a new paper run."""
    from .data.yahoo_live import YahooLiveMarket
    engine.set_market(YahooLiveMarket())


AUTOPILOT = Autopilot(engine, make_live_market=_autopilot_live_market)


@app.on_event("startup")
async def _start_loop():
    threading.Thread(target=_startup_restore, name="startup-restore", daemon=True).start()

    async def loop():
        while True:
            await asyncio.sleep(max(engine.tick_seconds, 5) if getattr(engine.market, "is_live", False) else engine.tick_seconds)
            if READY.is_set() and not getattr(engine, "paused", False):
                await asyncio.to_thread(engine.tick)
    asyncio.create_task(loop())

    async def autopilot_loop():
        while True:
            try:
                if READY.is_set():
                    await asyncio.to_thread(AUTOPILOT.check)
            except Exception as e:  # never let the scheduler die
                AUTOPILOT.status = f"Autopilot error: {e}"
            await asyncio.sleep(15)
    asyncio.create_task(autopilot_loop())


# ---------- health (public, for the hosting platform) ----------
@app.get("/api/health")
def health():
    return {"ok": True, "ready": READY.is_set(), "market": engine.market.kind, "database": engine.store is not None,
            "startup_seconds": STORE_REPORT.get("startup_seconds")}


# ---------- login ----------
class SetupReq(BaseModel):
    email: str
    password: str


@app.get("/api/auth/status")
def auth_status(request: Request):
    return {"configured": AUTH.configured,
            "setup_available": setup_enabled() and request.client.host in ("127.0.0.1", "::1", "localhost"),
            "min_password": MIN_PASSWORD}


@app.post("/api/auth/setup")
def auth_setup(r: SetupReq, request: Request):
    """Create the owner account (once, from this computer, allowed email only)."""
    try:
        out = AUTH.create_owner(r.email, r.password, request.client.host)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, str(e))
    engine._log("user", "owner_account_created", {"email": out["email"]})
    return out


@app.get("/api/auth/me")
def auth_me(request: Request):
    return {"email": getattr(request.state, "user_email", None)}


# ---------- summary & config ----------
@app.get("/api/summary")
def summary():
    return engine.summary()


@app.get("/api/config")
def get_config():
    return engine.cfg.model_dump(mode="json") if engine.cfg else None


@app.get("/api/config/suggest")
def suggest(capital: float):
    if capital <= 0:
        raise HTTPException(400, "Capital must be positive")
    return engine.suggest_config(capital)


@app.put("/api/config")
def put_config(cfg: TradingConfig):
    # Live mode can ONLY be switched on through /api/live/enable, which checks the full checklist.
    if cfg.mode != "paper" or cfg.live_enabled:
        raise HTTPException(403, "Live trading can only be enabled from the Live trading page after every check passes")
    if engine.live is not None:
        cfg = TradingConfig(**{**cfg.model_dump(), "mode": "manual_approval", "live_enabled": True})
    engine.set_config(cfg)
    return cfg.model_dump(mode="json")


class Toggle(BaseModel):
    enabled: bool


@app.post("/api/settings/auto-execute")
def auto_execute(t: Toggle):
    if engine.live is not None and t.enabled:
        raise HTTPException(403, "Auto-execute is paper-only. Live mode requires your approval for every order.")
    with engine.lock:
        engine.auto_execute_paper = t.enabled
        engine._log("user", "auto_execute_paper", {"enabled": t.enabled})
    return {"auto_execute_paper": t.enabled}


class Speed(BaseModel):
    seconds: float = Field(ge=0.2, le=60)


@app.post("/api/settings/speed")
def speed(r: Speed):
    """Seconds of real time per 5-minute market bar (demo and replay only)."""
    engine.tick_seconds = r.seconds
    engine.save_state("tick_seconds", r.seconds)
    return {"tick_seconds": r.seconds}


# ---------- data source ----------
class DataSourceReq(BaseModel):
    kind: str = Field(pattern="^(demo|replay|replay_us|live_yahoo)$")  # replay = NSE, replay_us = US, live_yahoo = today's NSE
    start_date: Optional[str] = None   # replay: first session to replay (YYYY-MM-DD)
    refresh: bool = False              # replay: ignore cache and re-download


@app.get("/api/data-source")
def data_source():
    with engine.lock:
        return {**engine.market.info(), "tick_seconds": engine.tick_seconds}


@app.post("/api/data-source")
def set_data_source(r: DataSourceReq):
    """Switching resets paper positions/trades/analytics so results from different data never mix."""
    if engine.live is not None:
        raise HTTPException(409, "Leave live mode before changing the data source")
    if r.kind == "demo":
        market = DemoMarket(seed=int(os.getenv("DEMO_SEED", "7")))
    elif r.kind == "live_yahoo":
        from .data.yahoo_live import YahooLiveMarket
        try:
            market = YahooLiveMarket()
        except Exception as e:
            raise HTTPException(502, f"Could not load today's market data: {e}")
    else:
        from .data.regions import BY_KIND
        from .data.replay import ReplayMarket  # needs yfinance
        try:
            market = ReplayMarket(start_date=r.start_date, refresh=r.refresh, region=BY_KIND[r.kind])
        except Exception as e:  # network / provider failure: keep current source
            raise HTTPException(502, f"Could not load real market data: {e}")
    engine.set_market(market)
    if r.kind in ("replay", "replay_us") and engine.store:
        threading.Thread(target=_background_sync, daemon=True).start()  # archive newly downloaded bars
    return {**engine.market.info(), "tick_seconds": engine.tick_seconds}


@app.post("/api/data-source/add-days")
def add_new_days():
    """Fetch the latest real data and continue the replay with days not yet played,
    keeping the paper-trading history (unlike switching data source, which starts over)."""
    if engine.live is not None:
        raise HTTPException(409, "Not available in live mode")
    region = getattr(engine.market, "region", None)
    if region is None:
        raise HTTPException(400, "Switch to real-data replay first")
    from .data.replay import ReplayMarket
    last = engine.last_completed_day()
    try:
        fresh = ReplayMarket(refresh=True, region=region)
    except Exception as e:
        raise HTTPException(502, f"Could not download new data: {e}")
    new_days = [d for d in fresh.sessions if last is None or d > last]
    if not new_days:
        return {"new_days": 0, "last_played": str(last) if last else None,
                "message": f"No new trading days yet. {region.data_ready_note}"}
    fresh.reset(fresh.sessions.index(new_days[0]))
    try:
        engine.extend_market(fresh)
    except ValueError as e:
        raise HTTPException(409, str(e))
    if engine.store:
        threading.Thread(target=_background_sync, daemon=True).start()  # archive the new bars
    return {"new_days": len(new_days), "first_new_day": str(new_days[0]), "last_new_day": str(new_days[-1]),
            "message": f"Added {len(new_days)} new trading day(s); the replay continues from {new_days[0]}."}


@app.get("/api/storage/status")
def storage_status():
    from .store import store_status
    return {**store_status(), "connected": engine.store is not None, "run_id": engine.run_id, "report": STORE_REPORT}


@app.post("/api/storage/sync")
def storage_sync():
    if not engine.store:
        raise HTTPException(400, "Supabase is not connected")
    if STORE_REPORT.get("sync_running"):
        raise HTTPException(409, "A sync is already running")
    threading.Thread(target=_background_sync, daemon=True).start()
    return {"started": True}


@app.get("/api/market/overview")
def market_overview():
    """Indices and sector performance for the current (replayed or simulated) moment."""
    with engine.lock:
        m = engine.market
        sectors: Dict[str, list] = defaultdict(list)
        for sym, meta in m.meta.items():
            if m.daily.get(sym):
                sectors[meta["sector"]].append((m.ltp(sym) / m.prev_close(sym) - 1) * 100)
        return {
            "nifty": {"ltp": round(m.index_ltp(), 2), "change_pct": round(m.index_change_pct(), 2)},
            **market_labels(m),
            "banknifty": m.banknifty(),
            "sectors": sorted(({"sector": k, "change_pct": round(sum(v) / len(v), 2), "stocks": len(v)}
                               for k, v in sectors.items()), key=lambda x: -x["change_pct"]),
            "breadth": {"advancing": sum(1 for v in sectors.values() for x in v if x > 0),
                        "declining": sum(1 for v in sectors.values() for x in v if x < 0)},
        }


class AutopilotReq(BaseModel):
    enabled: Optional[bool] = None
    capital: Optional[float] = Field(default=None, gt=0)
    start: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


@app.get("/api/autopilot")
def autopilot_status():
    return AUTOPILOT.summary()


@app.post("/api/autopilot")
def autopilot_update(r: AutopilotReq):
    AUTOPILOT.update(enabled=r.enabled, capital=r.capital, start=r.start, end=r.end)
    return AUTOPILOT.summary()


@app.post("/api/autopilot/reset")
def autopilot_reset():
    """Start counting the autopilot's total profit from zero again."""
    AUTOPILOT.reset_history()
    return AUTOPILOT.summary()


@app.post("/api/settings/pause")
def pause(t: Toggle):
    engine.paused = t.enabled
    return {"paused": t.enabled}


# ---------- market / explorer ----------
@app.get("/api/stocks")
def stocks():
    with engine.lock:
        cfg_atr = engine.cfg.max_atr_pct if engine.cfg else 4.0
        out = []
        for sym in engine.market.meta:
            a = analyze(engine.market, sym, cfg_atr)
            out.append({k: a[k] for k in ("symbol", "name", "sector", "ltp", "change_pct", "risk_score",
                                         "risk_level", "eligible", "ineligible_reasons", "fundamental_score")}
                       | {"avg_traded_value_cr": a["daily"]["avg_traded_value_cr"],
                          "signal": next((s.side.value for s in engine.signals.values()
                                          if s.symbol == sym and s.status == "proposed"), None)})
        return {"stocks": out, "source": engine.market.source, "is_live": engine.market.is_live}


@app.get("/api/stocks/{sym}")
def stock(sym: str):
    sym = sym.upper()
    with engine.lock:
        if sym not in engine.market.meta:
            raise HTTPException(404, "Unknown symbol")
        a = analyze(engine.market, sym, engine.cfg.max_atr_pct if engine.cfg else 4.0)
        a["daily_candles"] = [c.model_dump() for c in engine.market.daily[sym]]
        a["intraday_candles"] = [c.model_dump() for c in engine.market.session[sym]]
        a["signal"] = next((s.model_dump(mode="json") for s in engine.signals.values()
                            if s.symbol == sym and s.status == "proposed"), None)
        return a


# ---------- trading ----------
@app.get("/api/signals")
def signals():
    with engine.lock:
        return sorted((s.model_dump(mode="json") for s in engine.signals.values()),
                      key=lambda s: s["created_at"], reverse=True)[:50]


class ApproveReq(BaseModel):
    live_confirmed: bool = False   # required in live mode: "I want to place this REAL order"
    quantity: Optional[int] = None  # must equal the signal's quantity in live mode


@app.post("/api/signals/{sid}/approve")
def approve(sid: str, r: Optional[ApproveReq] = None):
    r = r or ApproveReq()
    try:
        return engine.approve(sid, live_confirmed=r.live_confirmed, quantity=r.quantity).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, "Signal not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/signals/{sid}/reject")
def reject(sid: str):
    try:
        return engine.reject(sid).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, "Signal not found")


@app.get("/api/positions")
def positions():
    with engine.lock:
        return [p.model_dump(mode="json") for p in engine.positions.values()]


@app.post("/api/positions/{pid}/close")
def close(pid: str):
    try:
        engine.close_position(pid)
    except KeyError:
        raise HTTPException(404, "Position not found")
    return {"ok": True}


@app.get("/api/orders")
def orders():
    with engine.lock:
        return [o.model_dump(mode="json") for o in reversed(engine.orders[-200:])]


@app.get("/api/trades")
def trades():
    with engine.lock:
        return [t.model_dump(mode="json") for t in reversed(engine.trades[-500:])]


@app.post("/api/kill-switch")
def kill():
    return engine.kill_switch()


@app.post("/api/kill-switch/reset")
def kill_reset():
    engine.reset_kill_switch()
    return {"ok": True}


# ---------- live manual-approval trading (Phase 8) ----------
LIVE_CONFIRM_TEXT = "I UNDERSTAND THIS USES REAL MONEY"


class LiveEnableReq(BaseModel):
    confirm: str


@app.get("/api/live/status")
def live_status():
    ex = engine.live
    return {"enabled": ex is not None, "checklist": live_checklist(engine, BROKER), "confirm_text": LIVE_CONFIRM_TEXT,
            "alerts": ex.alerts[-20:] if ex else [], "reconcile_ok": ex.reconcile_ok if ex else None,
            "positions": [p.model_dump(mode="json") for p in engine.positions.values()] if ex else [],
            "suspended": engine.risk.suspended, "suspend_reason": engine.risk.suspend_reason,
            "restart_note": STORE_REPORT.get("restored", {}).get("live_note") if isinstance(STORE_REPORT.get("restored"), dict) else None}


@app.post("/api/live/enable")
def live_enable(r: LiveEnableReq):
    if r.confirm.strip().upper() != LIVE_CONFIRM_TEXT:
        raise HTTPException(400, f'Type exactly: "{LIVE_CONFIRM_TEXT}"')
    if not engine.cfg:
        raise HTTPException(400, "Complete investment setup first")
    gate = live_checklist(engine, BROKER)
    if not gate["allowed"]:
        missing = [k for k, ok in gate["checks"].items() if not ok]
        raise HTTPException(403, "Live trading is locked. Missing: " + "; ".join(missing))
    from .data.live import LiveMarket
    from .live import LiveExecutor
    try:
        market = LiveMarket(BROKER.client)
    except Exception as e:
        raise HTTPException(502, f"Could not load live data from Zerodha ({e}). Is the Kite Connect data plan active?")
    ex = LiveExecutor(engine, BROKER.broker())
    try:
        engine.enable_live(market, ex)
    except ValueError as e:
        raise HTTPException(409, str(e))
    with engine.lock:
        adopted = ex.adopt_saved()
        rec = ex.reconcile()
    return {"enabled": True, "adopted_positions": adopted, "reconcile": rec}


@app.post("/api/live/disable")
def live_disable():
    try:
        engine.disable_live()
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"enabled": False}


@app.post("/api/live/reconcile")
def live_reconcile():
    if engine.live is None:
        raise HTTPException(400, "Live mode is off")
    with engine.lock:
        return engine.live.reconcile()


@app.post("/api/live/resume-entries")
def live_resume():
    """After you resolve an alert: allow new entries again, only if Zerodha and the app agree."""
    if engine.live is None:
        raise HTTPException(400, "Live mode is off")
    with engine.lock:
        rec = engine.live.reconcile()
        if not rec.get("ok"):
            raise HTTPException(409, f"Positions still differ: {rec.get('differences')}")
        if engine.risk.realized_pnl_today <= -engine.cfg.max_daily_loss:
            raise HTTPException(409, "Daily loss limit reached; trading stays suspended until tomorrow")
        engine.risk.suspended, engine.risk.suspend_reason = False, None
        engine._log("user", "live_entries_resumed", {})
    return {"resumed": True}


class SimReq(BaseModel):
    days: int = Field(ge=1, le=60)


@app.post("/api/simulate")
def simulate(r: SimReq):
    if engine.live is not None:
        raise HTTPException(409, "Simulation is not available in live mode")
    try:
        return engine.simulate_days(r.days)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/sim/outage")
def outage(t: Toggle):
    engine.market.data_outage = t.enabled
    return {"outage": t.enabled}


@app.get("/api/audit")
def audit():
    with engine.lock:
        return [a.model_dump(mode="json") for a in reversed(engine.audit[-300:])]


# ---------- backtesting ----------
JOBS: Dict[str, Dict] = {}
_bt_lock = threading.Lock()  # one backtest at a time: they are CPU-heavy


class BacktestReq(BaseModel):
    kind: str = Field(pattern="^(backtest|walk_forward|strategy_lab)$")
    holdout: int = Field(default=20, ge=5, le=120)   # strategy_lab: most recent sessions kept unseen
    params: Optional[Dict] = None         # backtest: strategy params (defaults if omitted)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    train: int = Field(default=30, ge=5, le=250)
    test: int = Field(default=10, ge=2, le=120)
    grid: Optional[Dict[str, list]] = None


@app.get("/api/strategy/params")
def strategy_params():
    from .backtest import DEFAULT_GRID, GATE
    from .core.strategy import DEFAULT_PARAMS, FAMILY_NAMES, strategy_name
    from .research import CANDIDATES, SELECTION_RULE
    return {"defaults": DEFAULT_PARAMS.to_dict(), "current": engine.strategy_params.to_dict(),
            "current_name": strategy_name(engine.strategy_params), "families": list(FAMILY_NAMES),
            "default_grid": DEFAULT_GRID, "gate": GATE, "lab_candidates": CANDIDATES, "lab_selection_rule": SELECTION_RULE}


class ActiveStrategyReq(BaseModel):
    params: Dict
    label: Optional[str] = None


@app.post("/api/strategy/active")
def set_active_strategy(r: ActiveStrategyReq):
    """Choose the rule-based strategy used for PAPER proposals. Live trading stays locked."""
    from .core.strategy import StrategyParams, strategy_name
    try:
        p = StrategyParams.from_dict(r.params)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, f"Invalid strategy parameters: {e}")
    if p.family not in ("ema_vwap", "orb"):
        raise HTTPException(400, "Unknown strategy family")
    with engine.lock:
        engine.strategy_params = p
        engine._log("user", "strategy_changed", {"name": strategy_name(p), "label": r.label, "params": p.to_dict()})
        engine.save_state("strategy_params", {"params": p.to_dict(), "label": r.label})
    return {"name": strategy_name(p), "params": p.to_dict(), "label": r.label,
            "note": "An active AI model overrides this until you switch the model off." if engine.signal_model else None}


@app.post("/api/backtests")
def start_backtest(r: BacktestReq):
    if not engine.cfg:
        raise HTTPException(400, "Complete investment setup first: backtests use your risk limits")
    if any(j["status"] == "running" for j in JOBS.values()):
        raise HTTPException(409, "A backtest is already running")
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "status": "running", "progress": 0.0, "message": "Loading real market data…",
                 "started_at": time.time(), "result_id": None, "error": None}
    cfg = engine.cfg  # live modes are locked, so this is always a paper config
    region = _research_region()

    def work():
        from .backtest import backtest, save_result, walk_forward
        from .core.strategy import StrategyParams
        from .data.replay import ReplayMarket
        job = JOBS[jid]
        try:
            with _bt_lock:
                m = ReplayMarket(prefetch_fundamentals=False, region=region)
                m._prefetch_fundamentals()
                import bisect
                from datetime import date as _d
                i0 = bisect.bisect_left(m.sessions, _d.fromisoformat(r.start_date)) if r.start_date else 0
                i1 = bisect.bisect_right(m.sessions, _d.fromisoformat(r.end_date)) - 1 if r.end_date else len(m.sessions) - 1
                if i1 - i0 < 1:
                    raise ValueError("Date range contains fewer than 2 sessions")
                def prog(f, msg):
                    job["progress"], job["message"] = round(f, 3), msg
                if r.kind == "backtest":
                    job["message"] = "Replaying sessions…"
                    res = backtest(m, cfg, StrategyParams.from_dict(r.params), i0, i1)
                elif r.kind == "strategy_lab":
                    from .research import run_lab
                    m.sessions = m.sessions[i0:i1 + 1]
                    res = run_lab(m, cfg, r.holdout, progress=prog)
                else:
                    m.sessions = m.sessions[i0:i1 + 1]
                    res = walk_forward(m, cfg, r.train, r.test, r.grid, progress=prog)
                res["config"] = cfg.model_dump(mode="json")
                res["data_source"] = m.source
                res["data_notes"] = {"adjustments": m.adjustments, "skipped": m.load_issues,
                                     "fundamentals": "latest available, not point-in-time"}
                job["result_id"] = save_result(res)
                job["status"], job["progress"], job["message"] = "done", 1.0, "Finished"
                engine._log("user", "backtest_finished", {"kind": r.kind, "result": job["result_id"]})
        except Exception as e:
            job["status"], job["error"] = "failed", str(e)[:300]

    threading.Thread(target=work, daemon=True).start()
    return JOBS[jid]


@app.get("/api/backtests/jobs/{jid}")
def backtest_job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "Job not found")
    return JOBS[jid]


@app.get("/api/backtests")
def backtests_list():
    from .backtest import list_results
    return list_results()


@app.get("/api/backtests/{rid}")
def backtest_result(rid: str):
    from .backtest import load_result
    r = load_result(rid)
    if not r:
        raise HTTPException(404, "Result not found")
    return r


# ---------- broker ----------
from fastapi.responses import RedirectResponse  # noqa: E402


@app.get("/api/broker/status")
def broker_status():
    return {**BROKER.status(), "live": live_checklist(engine, BROKER)}


@app.get("/api/broker/zerodha/login")
def broker_login():
    try:
        return {"url": BROKER.login_url()}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/broker/zerodha/callback")
def broker_callback(request_token: Optional[str] = None, state: Optional[str] = None, status: Optional[str] = None):
    """Zerodha redirects the browser here after login. The token never reaches the browser."""
    from urllib.parse import quote
    try:
        if status and status != "success":
            raise ValueError(f"Zerodha login was not completed ({status})")
        who = BROKER.handle_callback(request_token, state)
        engine._log("user", "broker_connected", {"broker": "zerodha", "user_id": who.get("user_id")})
        return RedirectResponse(f"{BROKER.frontend_url}/broker?connected=1", status_code=302)
    except ValueError as e:
        engine._log("engine", "broker_login_failed", {"error": str(e)})
        return RedirectResponse(f"{BROKER.frontend_url}/broker?error={quote(str(e))}", status_code=302)


@app.get("/api/broker/account")
def broker_account():
    try:
        return BROKER.account()
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # network / broker outage
        raise HTTPException(502, f"Zerodha unreachable: {e}")


@app.post("/api/broker/disconnect")
def broker_disconnect():
    BROKER.disconnect()
    engine._log("user", "broker_disconnected", {"broker": "zerodha"})
    return BROKER.status()


class ChecklistReq(BaseModel):
    static_ip_confirmed: Optional[bool] = None
    algo_rules_read: Optional[bool] = None


@app.post("/api/broker/checklist")
def broker_checklist(r: ChecklistReq):
    BROKER.set_checklist(r.static_ip_confirmed, r.algo_rules_read)
    engine._log("user", "broker_checklist", r.model_dump())
    return {**BROKER.status(), "live": live_checklist(engine, BROKER)}


def _research_region():
    """Backtests and training use the market currently loaded (NSE when on demo data)."""
    from .data.regions import NSE
    return getattr(engine.market, "region", None) or NSE


# ---------- machine learning ----------
class TrainReq(BaseModel):
    kinds: Optional[list] = None
    min_train: int = Field(default=30, ge=10, le=500)
    test: int = Field(default=10, ge=2, le=120)
    min_ev_R: float = Field(default=0.1, ge=0, le=2)


@app.post("/api/ml/train")
def ml_train(r: TrainReq):
    if not engine.cfg:
        raise HTTPException(400, "Complete investment setup first")
    if any(j["status"] == "running" for j in JOBS.values()):
        raise HTTPException(409, "Another job is already running")
    from .ml.models import KINDS
    kinds = r.kinds or KINDS
    if any(k not in KINDS for k in kinds):
        raise HTTPException(400, f"Model kinds must be among {KINDS}")
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "kind": "ml_train", "status": "running", "progress": 0.0, "message": "Loading real market data…",
                 "started_at": time.time(), "result_id": None, "error": None}
    cfg, params = engine.cfg, engine.strategy_params
    region = _research_region()

    def work():
        from .data.replay import ReplayMarket
        from .ml.pipeline import evaluate_and_train
        job = JOBS[jid]
        try:
            with _bt_lock:
                m = ReplayMarket(prefetch_fundamentals=False, region=region)
                m._prefetch_fundamentals()
                def prog(f, msg):
                    job["progress"], job["message"] = round(f, 3), msg
                meta = evaluate_and_train(m, cfg, params, kinds, r.min_train, r.test, min_ev_R=r.min_ev_R, progress=prog)
                job["result_id"] = meta["id"]
                job["status"], job["progress"], job["message"] = "done", 1.0, "Finished"
                engine._log("user", "ml_model_trained", {"model": meta["id"], "kind": meta["kind"], "validated": meta["validated"]})
        except Exception as e:
            job["status"], job["error"] = "failed", str(e)[:300]

    threading.Thread(target=work, daemon=True).start()
    return JOBS[jid]


@app.get("/api/ml/models")
def ml_models():
    from .ml.pipeline import list_models
    active = engine.signal_model.model_id if engine.signal_model else None
    return {"models": list_models(), "active": active}


@app.get("/api/ml/models/{mid}")
def ml_model(mid: str):
    from .ml.pipeline import load_meta
    m = load_meta(mid)
    if not m:
        raise HTTPException(404, "Model not found")
    return m


class ActivateReq(BaseModel):
    model_id: Optional[str] = None   # None = back to the rule-based strategy
    min_ev_R: float = Field(default=0.1, ge=0, le=2)


@app.post("/api/ml/activate")
def ml_activate(r: ActivateReq):
    """Use a model as the paper-trading signal source. Live trading stays locked regardless."""
    from .ml.pipeline import load_meta, load_model
    from .ml.signals import MLSignaler
    with engine.lock:
        if r.model_id is None:
            engine.signal_model = None
            engine._log("user", "ml_deactivated", {})
            engine.save_state("signal_source", None)
            return {"active": None}
        if not engine.market.is_real:
            raise HTTPException(400, "Models are trained on real market data. Switch to real-data replay first.")
        meta, model = load_meta(r.model_id), load_model(r.model_id)
        if not meta or not model:
            raise HTTPException(404, "Model not found")
        here = _research_region().code
        if meta.get("market", "NSE") != here:
            raise HTTPException(400, f"This model was trained on {meta.get('market', 'NSE')} data; the loaded market is {here}. "
                                     "Train a model on this market first.")
        engine.signal_model = MLSignaler(model, r.min_ev_R, meta["id"], meta["validated"])
        engine._log("user", "ml_activated", {"model": meta["id"], "validated": meta["validated"], "min_ev_R": r.min_ev_R})
        engine.save_state("signal_source", {"model_id": meta["id"], "min_ev_R": r.min_ev_R})
        return {"active": meta["id"], "validated": meta["validated"]}


@app.get("/api/ml/predict/{sym}")
def ml_predict(sym: str, model_id: Optional[str] = None):
    from .ml.pipeline import list_models, load_meta, load_model
    from .ml.signals import predict_one
    sym = sym.upper()
    with engine.lock:
        if not engine.market.is_real:
            return {"available": False, "reason": "Predictions need real market data. Switch to real-data replay in Setup."}
        mid = model_id or (engine.signal_model.model_id if engine.signal_model else None)
        if not mid:
            here = _research_region().code
            ms = [m for m in list_models() if m.get("market", "NSE") == here]
            if not ms:
                return {"available": False, "reason": f"No model trained on {'US' if here == 'US' else 'NSE'} data yet. Train one on the Models page."}
            mid = ms[0]["id"]
        if sym not in engine.market.meta:
            raise HTTPException(404, "Unknown symbol")
        model, meta = load_model(mid), load_meta(mid)
        if not model:
            raise HTTPException(404, "Model not found")
        if (meta or {}).get("market", "NSE") != _research_region().code:
            return {"available": False, "reason": "The selected model was trained on another market. Train one on this market."}
        pred = predict_one(model, engine.market, sym, engine.cfg.max_atr_pct if engine.cfg else 4.0)
        if pred is None:
            return {"available": False, "reason": "Not enough of today's bars yet (needs ~75 minutes of data)."}
        return {"available": True, "model_id": mid, "kind_label": meta["kind_label"], "validated": meta["validated"],
                "target_r_mult": model.target_r_mult, "brier_skill": meta["results"][meta["kind"]]["brier_skill_avg"],
                "range_coverage": meta["results"][meta["kind"]]["range_coverage"], **pred}


# ---------- analytics ----------
@app.get("/api/analytics")
def analytics():
    with engine.lock:
        daily = list(engine.daily)
        trades = list(engine.trades)
        cap = engine.cfg.capital if engine.cfg else 0
    weekly: Dict[str, float] = defaultdict(float)
    monthly: Dict[str, float] = defaultdict(float)
    equity, eq = [], cap
    for d in daily:
        dt = date.fromisoformat(d["date"])
        y, w, _ = dt.isocalendar()
        weekly[f"{y}-W{w:02d}"] += d["realized_pnl"]
        monthly[dt.strftime("%Y-%m")] += d["realized_pnl"]
        eq += d["realized_pnl"]
        equity.append({"date": d["date"], "equity": round(eq, 2)})
    by_stock: Dict[str, Dict] = defaultdict(lambda: {"trades": 0, "net_pnl": 0.0, "wins": 0})
    by_strategy: Dict[str, Dict] = defaultdict(lambda: {"trades": 0, "net_pnl": 0.0, "wins": 0})
    by_exit: Dict[str, int] = defaultdict(int)
    charges: Dict[str, float] = defaultdict(float)
    for t in trades:
        for bucket in (by_stock[t.symbol], by_strategy[t.strategy]):
            bucket["trades"] += 1
            bucket["net_pnl"] = round(bucket["net_pnl"] + t.net_pnl, 2)
            bucket["wins"] += 1 if t.net_pnl > 0 else 0
        by_exit[t.exit_reason] += 1
        for k, v in t.charges.items():
            charges[k] = round(charges[k] + v, 2)
    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in trades if t.net_pnl <= 0]
    gross = sum(t.gross_pnl for t in trades)
    return {
        "daily": [{"period": d["date"], "pnl": d["realized_pnl"]} for d in daily],
        "weekly": [{"period": k, "pnl": round(v, 2)} for k, v in weekly.items()],
        "monthly": [{"period": k, "pnl": round(v, 2)} for k, v in monthly.items()],
        "equity": equity,
        "by_stock": [{"symbol": k, **v} for k, v in sorted(by_stock.items(), key=lambda kv: kv[1]["net_pnl"])],
        "by_strategy": [{"strategy": k, **v} for k, v in by_strategy.items()],
        "exit_reasons": dict(by_exit),
        "wins": len(wins), "losses": len(losses),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0,
        "gross_pnl": round(gross, 2),
        "charges": dict(charges),
        "data_source": engine.market.source,
    }
