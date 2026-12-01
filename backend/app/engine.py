"""Trading engine: scan -> propose -> (approve) -> risk check -> execute -> monitor -> exit.

Paper mode simulates fills. Live manual-approval mode (Phase 8) hands execution to
LiveExecutor (app/live.py), and only after the user approves each signal with an explicit
confirmation. Live mode can only be switched on via enable_live(), which the API calls after
the full live checklist passes. Automated live trading (Phase 9) is refused by TradingConfig.
"""
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from .brokers.base import BrokerError
from .brokers.paper import PaperBroker
from .core import risk as rm
from .core import strategy
from .core.analysis import analyze
from .core.charges import DEFAULT_RATES, round_trip_charges
from .data.demo import DemoMarket
from .models import AuditEntry, Mode, Order, Position, Side, Signal, Trade, TradingConfig

NO_TRADE_MSG = "No suitable trading opportunity. No trade recommended."
SIGNAL_TTL_BARS = 3
MAX_ENTRY_DRIFT_PCT = 0.3  # reject approval if price moved this much from proposed entry

PAPER_GATE = {"min_days": 60, "min_trades": 100}


def market_labels(market) -> Dict:
    """Which market is loaded, for the UI (NSE unless the market says otherwise)."""
    region = getattr(market, "region", None)
    return {"market": region.code if region else "NSE",
            "index_name": getattr(market, "index_name", "NIFTY 50"),
            "index2_name": getattr(market, "index2_name", "NIFTY BANK"),
            "tz": region.tz_name if region else "Asia/Kolkata",
            "tz_label": region.tz_label if region else "IST",
            "fx_rate": round(market.fx_rate(market.session_date), 2) if region and region.fx_ticker else None}


def _now():
    return datetime.now(timezone.utc)


class Engine:
    def __init__(self, seed: int = 7, market=None):
        self.lock = threading.RLock()
        self.cfg: Optional[TradingConfig] = None
        self.auto_execute_paper = False  # paper: False = you approve each signal (practice manual mode)
        self.strategy_params = strategy.DEFAULT_PARAMS
        self.signal_model = None  # optional MLSignaler; None = rule-based strategy
        self.store = None         # optional SupabaseStore (main engine only; backtests never persist)
        self.run_id: Optional[str] = None
        self.live = None          # LiveExecutor when live manual-approval mode is on
        self._state_cache: Dict = {}
        self._reset_state(market or DemoMarket(seed=seed))

    def _reset_state(self, market):
        self.market = market
        self.broker = PaperBroker(self.market)
        self.risk = rm.RiskState()
        self.signals: Dict[str, Signal] = {}
        self._signal_bar: Dict[str, int] = {}
        self.orders: List[Order] = []
        self.positions: Dict[str, Position] = {}
        self._pos_strategy: Dict[str, str] = {}
        self._sig_trail: Dict[str, Optional[float]] = {}
        self.trades: List[Trade] = []
        self.daily: List[Dict] = []
        self.audit: List[AuditEntry] = []
        self.status_message = "Complete investment setup to begin."
        self.market.advance()

    def last_completed_day(self):
        """Date of the last session whose end-of-day was booked in this run (None if none)."""
        from datetime import date as _date
        return _date.fromisoformat(self.daily[-1]["date"]) if self.daily else None

    def extend_market(self, market) -> None:
        """Swap in a market with newer data WITHOUT starting a new run: paper trades, daily P&L,
        orders and the audit log are kept, so the paper record keeps growing."""
        with self.lock:
            if self.positions:
                raise ValueError("Close open paper positions first (or wait for the 15:15 square-off)")
            if self.live is not None:
                raise ValueError("Not available in live mode")
            old = self.market.kind
            self.market = market
            self.broker = PaperBroker(market)
            self.signals, self._signal_bar = {}, {}
            self.risk = rm.RiskState(kill_switch=self.risk.kill_switch, seen_keys=self.risk.seen_keys)
            self.market.advance()
            self._log("user", "new_days_added", {"from": old, "resume_at": str(market.session_date)})

    def set_market(self, market) -> None:
        """Switch data source. Paper history is cleared so results from different data never mix."""
        with self.lock:
            old = self.market.kind
            audit = self.audit
            self._reset_state(market)
            self.audit = audit
            self.signal_model = None
            if self.store and self.run_id:
                self.store.upsert("paper_runs", {"id": self.run_id, "data_source": old, "ended_at": _now().isoformat()},
                                  on_conflict="id")
            self.new_run()
            self._log("user", "data_source_changed", {"from": old, "to": market.kind})
            self.save_state("signal_source", None)

    # ---------------- config ----------------
    def set_config(self, cfg: TradingConfig):
        with self.lock:
            self.cfg = cfg
            self._log("user", "config_updated", cfg.model_dump(mode="json"))
            self.save_state("config", cfg.model_dump(mode="json"))

    # ---------------- persistence ----------------
    def save_state(self, key: str, value) -> None:
        if value is None:
            value = {}  # app_state.value is NOT NULL; an empty object means "unset"
        self._state_cache[key] = value
        if self.store:
            self.store.upsert("app_state", {"key": key, "value": value, "updated_at": _now().isoformat()}, on_conflict="key")

    POSITIONS_KEY = "paper_positions"

    def _save_positions(self) -> None:
        """Snapshot open PAPER positions and today's risk counters so a restart (e.g. a redeploy)
        mid-session can pick them up again. Only for live-paced data: a replay restarts at a new
        session, and live (real-money) positions are tracked by the LiveExecutor instead."""
        if self.live is not None or not getattr(self.market, "is_live", False):
            return
        self.save_state(self.POSITIONS_KEY, {
            "run_id": self.run_id, "date": str(self.market.session_date),
            "positions": [p.model_dump(mode="json") for p in self.positions.values() if not p.live],
            "trades_today": self.risk.trades_today, "realized_pnl_today": self.risk.realized_pnl_today,
            "suspended": self.risk.suspended, "suspend_reason": self.risk.suspend_reason,
        })

    def restore_positions(self, snap: Optional[Dict]) -> int:
        """Re-open paper positions saved by _save_positions, if they belong to this run and today's
        session. Returns how many were restored."""
        if not snap or snap.get("run_id") != self.run_id or snap.get("date") != str(self.market.session_date):
            return 0
        with self.lock:
            for d in snap.get("positions") or []:
                p = Position(**d)
                self.positions[p.id] = p
                self.risk.open_symbols.add(p.symbol)
                self.risk.open_exposure += p.avg_price * p.quantity
            self.risk.trades_today = max(self.risk.trades_today, int(snap.get("trades_today") or 0))
            self.risk.realized_pnl_today = float(snap.get("realized_pnl_today") or 0.0)
            if snap.get("suspended"):
                self.risk.suspended, self.risk.suspend_reason = True, snap.get("suspend_reason")
        return len(snap.get("positions") or [])

    def store_state(self, key: str):
        """Read back a saved app_state value (local cache first, then Supabase)."""
        if key in self._state_cache:
            return self._state_cache[key]
        if self.store:
            try:
                rows = self.store.select("app_state", {"key": f"eq.{key}"})
                return rows[0]["value"] if rows else None
            except Exception:
                return None
        return None

    def new_run(self, run_id: Optional[str] = None) -> str:
        """A 'run' groups paper history on one data source; switching source starts a new one."""
        self.run_id = run_id or f"run_{uuid.uuid4().hex[:10]}"
        if self.store:
            self.store.upsert("paper_runs", {"id": self.run_id, "data_source": self.market.kind,
                                             "config": self.cfg.model_dump(mode="json") if self.cfg else None},
                              on_conflict="id")
            self.save_state("active_run", {"run_id": self.run_id, "data_source": self.market.kind})
        return self.run_id

    def _save_order(self, o: Order) -> None:
        if self.store and self.run_id:
            self.store.upsert("paper_orders", {**o.model_dump(mode="json", exclude={"price"}), "run_id": self.run_id,
                                               "side": o.side.value, "mode": o.mode.value}, on_conflict="id")

    @staticmethod
    def suggest_config(capital: float) -> Dict:
        """Conservative beginner defaults. Suggestions only -- the user decides."""
        return {
            "capital": capital,
            "max_daily_loss": round(capital * 0.02, 0),
            "max_loss_per_trade": round(capital * 0.005, 0),
            "daily_profit_target": round(capital * 0.01, 0),
            "capital_per_trade_pct": 20,
            "max_exposure_pct": 50,
            "max_trades_per_day": 3,
            "notes": [
                "Only trade money you can afford to lose entirely.",
                "Risking 0.5% of capital per trade means 20 losing trades in a row are needed to lose 10%.",
                "A 2% daily loss limit stops a bad day from becoming a disaster.",
                "Profit targets are a discipline tool, not an expected return.",
                "Charges (brokerage, STT, GST, stamp duty) matter a lot on small intraday trades.",
            ],
        }

    # ---------------- main loop ----------------
    def tick(self) -> None:
        """Advance the demo market one 5-minute bar and run the engine."""
        with self.lock:
            if self.market.finished:
                self.status_message = "Replay finished: no more historical sessions. Pick an earlier start date."
                return
            if self.market.session_over:
                self._end_of_day()
                self.market.start_session()
                if self.market.finished:
                    return
                self._log("engine", "session_start", {"date": str(self.market.session_date)})
            self.market.advance()
            if not self.cfg:
                return
            self._monitor_positions()
            if self.market.bar >= self.market.square_off_bar:
                self._square_off_all("square_off")
            self._expire_signals()
            self._scan()

    def _scan(self):
        cfg = self.cfg
        health = self.market.data_health()
        if self.risk.kill_switch:
            self.status_message = "Emergency stop active. All trading halted."
            return
        if self.risk.suspended:
            self.status_message = self.risk.suspend_reason
            return
        if not health["ok"]:
            self.status_message = f"Not trading: {health['reason']}."
            return
        if self.risk.trades_today >= cfg.max_trades_per_day:
            self.status_message = f"Max trades for today ({cfg.max_trades_per_day}) reached. Staying in cash."
            return
        idx = self.market.index_change_pct()
        if abs(idx) > cfg.max_index_move_pct:
            self.status_message = f"Not trading: {getattr(self.market, 'index_name', 'NIFTY')} moved {idx:+.2f}% today (volatility protection)."
            return
        found = 0
        if self.signal_model is not None:
            cands = []
            for sym in self.market.meta:
                if not strategy.in_entry_window(self.market, sym, self.strategy_params):
                    continue
                if sym in self.risk.open_symbols or any(s.symbol == sym and s.status == "proposed" for s in self.signals.values()):
                    continue
                cands.append((sym, analyze(self.market, sym, cfg.max_atr_pct)))
            setups = self.signal_model.setups(self.market, cands, cfg.max_atr_pct)
        else:
            setups = None
        rule_setups = []
        for sym in ([] if setups is not None else self.market.meta):
            if not strategy.in_entry_window(self.market, sym, self.strategy_params):
                continue
            if sym in self.risk.open_symbols or any(s.symbol == sym and s.status == "proposed" for s in self.signals.values()):
                continue
            a = analyze(self.market, sym, cfg.max_atr_pct)
            setup = strategy.find_setup(self.market, sym, a, self.strategy_params)
            if setup:
                rule_setups.append((sym, setup))
        rule_setups.sort(key=lambda x: -(x[1].get("rank") or 0))  # e.g. strongest opening volume first
        for sym, setup in rule_setups:
            if self.risk.trades_today >= cfg.max_trades_per_day:
                break
            sig = self._make_signal(sym, setup)
            if sig is None:
                continue
            found += 1
            self._log("engine", "signal_proposed", {"id": sig.id, "symbol": sym, "side": sig.side.value,
                                                     "qty": sig.quantity, "entry": sig.entry})
            if self.auto_execute_paper and cfg.mode == Mode.PAPER:
                self._execute(sig, actor="engine")
        for sym, setup in (setups or []):
            if self.risk.trades_today >= cfg.max_trades_per_day:
                break
            sig = self._make_signal(sym, setup)
            if sig is None:
                continue
            found += 1
            self._log("engine", "signal_proposed", {"id": sig.id, "symbol": sym, "side": sig.side.value,
                                                     "qty": sig.quantity, "entry": sig.entry, "model": setup.get("model_id"),
                                                     "probability": setup.get("probability")})
            if self.auto_execute_paper and cfg.mode == Mode.PAPER:
                self._execute(sig, actor="engine")
        pending = [s for s in self.signals.values() if s.status == "proposed"]
        self.status_message = (f"{len(pending)} trade proposal(s) awaiting your review." if pending
                               else NO_TRADE_MSG)

    def _qty_rules(self) -> Dict:
        """Whole shares unless the market allows fractions (US stocks)."""
        return {"qty_step": getattr(self.market, "qty_step", 1), "min_order_value": getattr(self.market, "min_order_value", 0)}

    def _charge_rates(self):
        return getattr(self.market, "charge_rates", DEFAULT_RATES)

    def _make_signal(self, sym: str, setup: Dict) -> Optional[Signal]:
        sid = uuid.uuid4().hex[:10]
        if setup["side"] == Side.SELL and not getattr(self.market, "allow_shorts", True):
            return None  # e.g. US stocks via an Indian overseas account: cash account, no short selling
        d = rm.check_entry(self.cfg, self.risk, symbol=sym, side=setup["side"], entry=setup["entry"],
                           stop=setup["stop"], target=setup["target"], idempotency_key=f"sig-{sid}",
                           data_ok=True, **self._qty_rules())
        if not d.allowed:
            self._log("risk_manager", "signal_blocked", {"symbol": sym, "reasons": d.reasons})
            return None
        qty = d.quantity
        risk_amt = abs(setup["entry"] - setup["stop"]) * qty
        reward_amt = abs(setup["target"] - setup["entry"]) * qty
        buy, sell = ((setup["entry"], setup["target"]) if setup["side"] == Side.BUY
                     else (setup["target"], setup["entry"]))
        charges = round_trip_charges(buy, sell, qty, self._charge_rates()).total
        net_reward = reward_amt - charges
        if net_reward <= risk_amt:  # after charges the trade must still pay more than it risks
            self._log("risk_manager", "signal_blocked", {"symbol": sym, "reasons": ["Charges make reward too small"]})
            return None
        now = _now()
        sig = Signal(id=sid, symbol=sym, side=setup["side"], entry=setup["entry"], stop_loss=setup["stop"],
                     target=setup["target"], quantity=qty, risk_amount=round(risk_amt, 2),
                     reward_amount=round(reward_amt, 2), risk_reward=round(reward_amt / risk_amt, 2),
                     est_charges=charges, net_reward_after_charges=round(net_reward, 2),
                     confidence=setup["confidence"], reasons=setup["reasons"], created_at=now,
                     expires_at=now + timedelta(minutes=5 * SIGNAL_TTL_BARS), strategy=setup.get("strategy"),
                     **{k: setup.get(k) for k in ("probability", "expected_return_pct", "downside_pct",
                                                  "range_low", "range_high", "model_id")})
        self.signals[sid] = sig
        self._signal_bar[sid] = self.market.bar
        self._pos_strategy[sid] = setup["strategy"]
        self._sig_trail[sid] = setup.get("trail_dist")
        return sig

    def _expire_signals(self):
        for sid, s in self.signals.items():
            if s.status == "proposed" and self.market.bar - self._signal_bar[sid] >= SIGNAL_TTL_BARS:
                s.status = "expired"

    # ---------------- user actions ----------------
    def approve(self, sid: str, live_confirmed: bool = False, quantity: Optional[float] = None) -> Signal:
        with self.lock:
            s = self.signals.get(sid)
            if not s:
                raise KeyError("Signal not found")
            if s.status != "proposed":
                raise ValueError(f"Signal is {s.status}, cannot approve")
            if self.live is not None and (not live_confirmed or quantity != s.quantity):
                raise ValueError("Live order: confirm the real-money order and its exact quantity to approve it")
            self._execute(s, actor="user")
            return s

    # ---------------- live mode (Phase 8) ----------------
    def enable_live(self, market, executor) -> None:
        """Switch to LIVE manual-approval mode. The API calls this only after the live checklist passes."""
        with self.lock:
            if self.positions:
                raise ValueError("Close all paper positions first")
            if self.signal_model is not None and not self.signal_model.validated:
                raise ValueError("An unvalidated AI model is active; switch back to the rule-based strategy first")
            self.set_market(market)
            self.live = executor
            self.auto_execute_paper = False
            self.cfg = TradingConfig(**{**self.cfg.model_dump(), "mode": Mode.MANUAL_APPROVAL, "live_enabled": True})
            self._log("user", "live_mode_enabled", {"run": self.run_id})
            self.save_state("config", self.cfg.model_dump(mode="json"))

    def disable_live(self) -> None:
        with self.lock:
            if self.live is None:
                return
            if self.positions:
                raise ValueError("Live positions are still open. Close them (or use STOP ALL) before leaving live mode.")
            self.live = None
            self.cfg = TradingConfig(**{**self.cfg.model_dump(), "mode": Mode.PAPER, "live_enabled": False})
            self._log("user", "live_mode_disabled", {})
            self.save_state("config", self.cfg.model_dump(mode="json"))

    def reject(self, sid: str) -> Signal:
        with self.lock:
            s = self.signals[sid]
            if s.status == "proposed":
                s.status = "rejected"
                self._log("user", "signal_rejected", {"id": sid})
            return s

    def close_position(self, pid: str) -> None:
        with self.lock:
            p = self.positions.get(pid)
            if not p:
                raise KeyError("Position not found")
            self._exit(p, self.market.ltp(p.symbol), "manual")

    def kill_switch(self) -> Dict:
        with self.lock:
            self.risk.kill_switch = True
            n = len(self.positions)
            extra = self.live.kill_all() if self.live is not None else {}
            if self.live is None:
                self._square_off_all("kill_switch")
            for s in self.signals.values():
                if s.status == "proposed":
                    s.status = "expired"
            self.status_message = "Emergency stop active. All trading halted."
            self._log("kill_switch", "stop_all", {"positions_closed": n - len(self.positions), **extra})
            return {"positions_closed": n - len(self.positions), **extra}

    def reset_kill_switch(self) -> None:
        with self.lock:
            self.risk.kill_switch = False
            self._log("user", "kill_switch_reset", {})

    # ---------------- execution ----------------
    def _execute(self, s: Signal, actor: str):
        cfg = self.cfg
        if self.live is not None:
            return self.live.enter(s, actor)
        if cfg.mode != Mode.PAPER:
            raise RuntimeError("Live execution requires live mode to be enabled through the live checklist")
        ltp = self.market.ltp(s.symbol)
        drift = abs(ltp / s.entry - 1) * 100
        health = self.market.data_health()
        key = f"sig-{s.id}"
        d = rm.check_entry(cfg, self.risk, symbol=s.symbol, side=s.side, entry=ltp, stop=s.stop_loss,
                           target=s.target, idempotency_key=key, data_ok=health["ok"],
                           data_reason=health["reason"], requested_qty=s.quantity, **self._qty_rules())
        if drift > MAX_ENTRY_DRIFT_PCT:
            d.allowed, d.reasons = False, [f"Price moved {drift:.2f}% since proposal; re-evaluate"]
        if not d.allowed:
            s.status, s.block_reason = "blocked", d.message
            self._log("risk_manager", "order_blocked", {"signal": s.id, "reasons": d.reasons})
            return
        self.risk.seen_keys.add(key)
        order = Order(id=uuid.uuid4().hex[:10], idempotency_key=key, signal_id=s.id, symbol=s.symbol,
                      side=s.side, quantity=d.quantity, order_type="MARKET", price=None, status="pending",
                      mode=cfg.mode, created_at=_now())
        self.orders.append(order)
        try:
            res = self.broker.place_order(symbol=s.symbol, side=s.side.value, quantity=d.quantity,
                                          order_type="MARKET", price=None, idempotency_key=key)
        except BrokerError as e:
            # Real brokers: a timeout may still have placed the order -> reconcile before any retry.
            order.status, order.message = "failed", str(e)
            s.status, s.block_reason = "blocked", f"Broker error: {e}"
            self._log("engine", "order_failed", {"order": order.id, "error": str(e)})
            self._save_order(order)
            return
        order.status, order.filled_qty, order.avg_fill_price, order.message = (
            res.status, res.filled_qty, res.avg_price, res.message)
        self._save_order(order)
        self._log(actor, "order_placed", order.model_dump(mode="json"))
        if res.filled_qty <= 0:
            s.status, s.block_reason = "blocked", res.message
            return
        s.status = "executed"
        pid = uuid.uuid4().hex[:10]
        self.positions[pid] = Position(id=pid, symbol=s.symbol, side=s.side, quantity=res.filled_qty,
                                       avg_price=res.avg_price, stop_loss=s.stop_loss, target=s.target,
                                       ltp=ltp, unrealized_pnl=0.0, opened_at=self.market.sim_time,
                                       strategy=self._pos_strategy.get(s.id, strategy.NAME),
                                       trail_dist=self._sig_trail.get(s.id))
        self.risk.trades_today += 1
        self.risk.open_symbols.add(s.symbol)
        self.risk.open_exposure += res.avg_price * res.filled_qty
        self._save_positions()

    def _monitor_positions(self):
        if self.live is not None:
            return self.live.monitor()
        for p in list(self.positions.values()):
            if not self.market.session.get(p.symbol):  # restored after a restart, bars not loaded yet
                continue
            bar = self.market.session[p.symbol][-1]
            stop_reason = "trailing_stop" if p.stop_moved else "stop_loss"
            if p.side == Side.BUY:
                if bar.low <= p.stop_loss:      # stop checked first (conservative)
                    self._exit(p, min(p.stop_loss, bar.open), stop_reason)
                elif bar.high >= p.target:
                    self._exit(p, max(p.target, bar.open), "target")  # gap up fills at open
            else:
                if bar.high >= p.stop_loss:
                    self._exit(p, max(p.stop_loss, bar.open), stop_reason)
                elif bar.low <= p.target:
                    self._exit(p, min(p.target, bar.open), "target")
        # ratchet trailing stops AFTER this bar's exits were checked (no peeking within the bar)
        moved = False
        for p in self.positions.values():
            if not p.trail_dist or not self.market.session.get(p.symbol):
                continue
            bar = self.market.session[p.symbol][-1]
            if p.side == Side.BUY and bar.high - p.trail_dist > p.stop_loss:
                p.stop_loss, p.stop_moved, moved = round(bar.high - p.trail_dist, 2), True, True
            elif p.side == Side.SELL and bar.low + p.trail_dist < p.stop_loss:
                p.stop_loss, p.stop_moved, moved = round(bar.low + p.trail_dist, 2), True, True
        if moved:
            self._save_positions()
        for p in self.positions.values():
            p.ltp = self.market.ltp(p.symbol)
            sign = 1 if p.side == Side.BUY else -1
            p.unrealized_pnl = round(sign * (p.ltp - p.avg_price) * p.quantity, 2)

    def _square_off_all(self, reason: str):
        for p in list(self.positions.values()):
            self._exit(p, self.market.ltp(p.symbol), reason)

    def _exit(self, p: Position, price: float, reason: str):
        if self.live is not None:
            return self.live.exit(p, reason)
        exit_side = "SELL" if p.side == Side.BUY else "BUY"
        key = f"exit-{p.id}"
        res = self.broker.fill_at(symbol=p.symbol, side=exit_side, quantity=p.quantity, price=price,
                                  idempotency_key=key)
        self.orders.append(Order(id=uuid.uuid4().hex[:10], idempotency_key=key, signal_id=None, symbol=p.symbol,
                                 side=Side(exit_side), quantity=p.quantity, order_type="MARKET", price=None,
                                 status=res.status, filled_qty=res.filled_qty, avg_fill_price=res.avg_price,
                                 message=reason, mode=self.cfg.mode, created_at=_now()))
        self._save_order(self.orders[-1])
        self._record_trade(p, res.avg_price, reason)

    def _record_trade(self, p: Position, exit_price: float, reason: str):
        """Book a closed position (paper or live): trade row, P&L, limits, audit."""
        res_avg = exit_price
        buy, sell = (p.avg_price, res_avg) if p.side == Side.BUY else (res_avg, p.avg_price)
        gross = (sell - buy) * p.quantity
        ch = round_trip_charges(buy, sell, p.quantity, self._charge_rates())
        net = round(gross - ch.total, 2)
        self.trades.append(Trade(id=uuid.uuid4().hex[:10], symbol=p.symbol, side=p.side, quantity=p.quantity,
                                 entry_price=p.avg_price, exit_price=res_avg, gross_pnl=round(gross, 2),
                                 charges=ch.to_dict(), net_pnl=net, exit_reason=reason, strategy=p.strategy,
                                 opened_at=p.opened_at, closed_at=self.market.sim_time))
        if self.store and self.run_id:
            t = self.trades[-1]
            self.store.insert("paper_trades", {**t.model_dump(mode="json"), "run_id": self.run_id, "side": t.side.value})
        self.positions.pop(p.id, None)
        if not any(q.symbol == p.symbol for q in self.positions.values()):
            self.risk.open_symbols.discard(p.symbol)
        self.risk.open_exposure = max(0.0, self.risk.open_exposure - p.avg_price * p.quantity)
        self.risk.realized_pnl_today += net
        self._log("engine", "position_closed", {"symbol": p.symbol, "reason": reason, "net_pnl": net, "live": p.live})
        rm.update_suspension(self.cfg, self.risk)
        if self.risk.suspended:
            self._log("risk_manager", "trading_suspended", {"reason": self.risk.suspend_reason})
        self._save_positions()

    def _end_of_day(self):
        if self.cfg:
            self._square_off_all("square_off")
        day_trades = [t for t in self.trades if t.closed_at.date() == self.market.session_date]
        self.daily.append({
            "date": str(self.market.session_date),
            "realized_pnl": round(sum(t.net_pnl for t in day_trades), 2),
            "charges": round(sum(t.charges["total"] for t in day_trades), 2),
            "trades": len(day_trades),
            "wins": sum(1 for t in day_trades if t.net_pnl > 0),
            "suspended": self.risk.suspended,
        })
        if self.store and self.run_id:
            d = self.daily[-1]
            self.store.upsert("paper_daily", {"run_id": self.run_id, "trade_date": d["date"], **{k: d[k] for k in
                              ("realized_pnl", "charges", "trades", "wins", "suspended")}}, on_conflict="run_id,trade_date")
            self.store.upsert("paper_runs", {"id": self.run_id, "data_source": self.market.kind, "last_session": d["date"]},
                              on_conflict="id")
        kill = self.risk.kill_switch
        seen = self.risk.seen_keys
        self.risk = rm.RiskState(kill_switch=kill, seen_keys=seen)  # kill switch persists until you reset it
        self.signals = {k: v for k, v in self.signals.items() if v.status == "executed"}

    # ---------------- simulation ----------------
    def simulate_days(self, days: int) -> Dict:
        """Fast-forward synthetic sessions with the strategy auto-executing in paper mode.
        This tests the strategy + risk rules on SIMULATED data; it says nothing about real markets."""
        with self.lock:
            if not self.cfg:
                raise ValueError("Complete setup first")
            prev = self.auto_execute_paper
            self.auto_execute_paper = True
            start_trades = len(self.trades)
            try:
                target_day = self.market.day_number + days
                while self.market.day_number < target_day or not self.market.session_over:
                    if self.market.finished:
                        break
                    self.tick()
                    if self.market.day_number >= target_day and self.market.session_over:
                        break
            finally:
                self.auto_execute_paper = prev
            new = self.trades[start_trades:]
            return {"days": days, "trades": len(new), "net_pnl": round(sum(t.net_pnl for t in new), 2)}

    # ---------------- reporting ----------------
    def summary(self) -> Dict:
        with self.lock:
            cap = self.cfg.capital if self.cfg else 0
            realized = sum(t.net_pnl for t in self.trades)
            unreal = sum(p.unrealized_pnl for p in self.positions.values())
            exposure = sum(p.avg_price * p.quantity for p in self.positions.values())
            wins = sum(1 for t in self.trades if t.net_pnl > 0)
            charges = sum(t.charges["total"] for t in self.trades)
            today_unreal = unreal
            return {
                "configured": self.cfg is not None,
                "mode": self.cfg.mode.value if self.cfg else "paper",
                "live_enabled": bool(self.cfg and self.cfg.live_enabled),
                "auto_execute_paper": self.auto_execute_paper,
                "total_investment": cap,
                "available_balance": round(cap + realized - exposure, 2),
                "portfolio_value": round(cap + realized + unreal, 2),
                "today_pnl": round(self.risk.realized_pnl_today + today_unreal, 2),
                "today_realized": round(self.risk.realized_pnl_today, 2),
                "realized_pnl": round(realized, 2),
                "unrealized_pnl": round(unreal, 2),
                "active_positions": len(self.positions),
                "completed_trades": len(self.trades),
                "win_rate": round(wins / len(self.trades) * 100, 1) if self.trades else None,
                "total_charges": round(charges, 2),
                "trades_today": self.risk.trades_today,
                "max_trades_per_day": self.cfg.max_trades_per_day if self.cfg else None,
                "loss_budget_left": round(rm.remaining_loss_budget(self.cfg, self.risk), 2) if self.cfg else None,
                "suspended": self.risk.suspended,
                "kill_switch": self.risk.kill_switch,
                "live": ({"enabled": True, "alerts": self.live.alerts[-10:], "reconcile_ok": self.live.reconcile_ok}
                         if self.live is not None else {"enabled": False}),
                "status_message": self.status_message,
                "signal_source": ({"type": "ml", "model_id": self.signal_model.model_id, "name": self.signal_model.name,
                                   "validated": self.signal_model.validated} if self.signal_model
                                  else {"type": "rule", "name": strategy.strategy_name(self.strategy_params)}),
                "market": {
                    "sim_time": self.market.sim_time.isoformat(),
                    "session_date": str(self.market.session_date),
                    "bar": self.market.bar,
                    "nifty": round(self.market.index_ltp(), 2),
                    "nifty_change_pct": round(self.market.index_change_pct(), 2),
                    "banknifty": self.market.banknifty(),
                    **market_labels(self.market),
                    "label": self.market.label,
                    "kind": self.market.kind,
                    "is_real": self.market.is_real,
                    "finished": self.market.finished,
                    **self.market.data_health(),
                },
                "paper_gate": self.paper_gate(),
            }

    def paper_gate(self) -> Dict:
        days = len(self.daily)
        net = sum(d["realized_pnl"] for d in self.daily)
        eq, peak, mdd = 0.0, 0.0, 0.0
        for d in self.daily:
            eq += d["realized_pnl"]; peak = max(peak, eq); mdd = min(mdd, eq - peak)
        limit = -(self.cfg.max_daily_loss * 5) if self.cfg else 0
        checks = {
            f"At least {PAPER_GATE['min_days']} paper-trading days": days >= PAPER_GATE["min_days"],
            f"At least {PAPER_GATE['min_trades']} paper trades": len(self.trades) >= PAPER_GATE["min_trades"],
            "Positive net P&L after charges": net > 0,
            "Max drawdown within 5x daily loss limit": mdd >= limit,
            "Strategy validated by walk-forward test on real data": self._validated(),
            "Broker connected via official login + static IP registered (Phase 7)": False,
        }
        return {"passed": all(checks.values()), "checks": checks, "days": days,
                "trades": len(self.trades), "net_pnl": round(net, 2), "max_drawdown": round(mdd, 2)}

    @staticmethod
    def _validated() -> bool:
        from .backtest import latest_validation  # lazy: backtest imports engine
        v = latest_validation()
        return bool(v and v.get("passed"))

    def _log(self, actor: str, event: str, details: Dict):
        self.audit.append(AuditEntry(at=_now(), actor=actor, event=event,
                                     details={**details, "sim_time": self.market.sim_time.isoformat()}))
        if self.store:
            a = self.audit[-1]
            self.store.insert("audit_log", {"run_id": self.run_id, "at": a.at.isoformat(), "actor": actor,
                                            "event": event, "details": a.details})
        if len(self.audit) > 5000:
            self.audit = self.audit[-5000:]
