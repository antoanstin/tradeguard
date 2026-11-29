"""Live execution with manual approval (Phase 8).

Every live entry happens only after the user approves that specific signal, with an explicit
confirmation. The executor then:

  1. re-checks everything with fresh data: data health, time of day, real broker funds
     (no leverage), price drift since the proposal, the full risk manager, and that the app's
     positions agree with the broker's;
  2. places the entry (protected MARKET, MIS) and cancels any unfilled remainder;
  3. IMMEDIATELY places a stop-loss order AT THE BROKER for the filled quantity. If that fails,
     the position is closed at once and new entries are suspended -- the app never holds an
     unprotected position;
  4. monitors: broker-side stop fills, target, trailing-stop modifications (capped), and
     periodic reconciliation with the broker's positions;
  5. exits by cancelling the stop FIRST, and only sends an exit order if the stop had not
     already filled (otherwise it would open a reverse position).

Nothing here retries an order blindly; see KiteBroker for duplicate protection and lost-response
reconciliation.
"""
import logging
import uuid
from datetime import datetime, time
from typing import Dict, List, Optional

from .brokers.base import BrokerError
from .brokers.kite import KiteBroker, TokenExpired
from .core import risk as rm
from .core import strategy
from .models import Mode, Order, Position, Side, Signal

log = logging.getLogger("tradeguard.live")
LAST_ENTRY_TIME = time(15, 0)
MAX_STOP_MODIFICATIONS = 20          # Kite allows 25 per order; keep a margin
MIN_TRAIL_MOVE_PCT = 0.05            # don't modify the broker stop for tiny moves
RECONCILE_EVERY_TICKS = 6


class LiveExecutor:
    def __init__(self, engine, broker: KiteBroker):
        self.e = engine
        self.broker = broker
        self.alerts: List[Dict] = []
        self.reconcile_ok = True
        self._ticks = 0

    # ---------------- helpers ----------------
    def alert(self, level: str, text: str):
        self.alerts.append({"at": self.e.market.sim_time.isoformat(), "level": level, "text": text})
        self.alerts = self.alerts[-50:]
        self.e._log("live", f"alert_{level}", {"text": text})

    def _halt_entries(self, reason: str):
        self.e.risk.suspended = True
        self.e.risk.suspend_reason = reason
        self.alert("critical", reason)

    def _order(self, key: str, sid: Optional[str], symbol: str, side: Side, qty: int, otype: str, res, note: str) -> Order:
        o = Order(id=uuid.uuid4().hex[:10], idempotency_key=key, signal_id=sid, symbol=symbol, side=side,
                  quantity=qty, order_type=otype, price=None, status=res.status if res else "failed",
                  filled_qty=res.filled_qty if res else 0, avg_fill_price=res.avg_price if res else None,
                  message=f"{note} · broker #{res.broker_order_id}" if res and res.broker_order_id else note,
                  mode=Mode.MANUAL_APPROVAL, created_at=datetime.now().astimezone())
        self.e.orders.append(o)
        self.e._save_order(o)
        return o

    def save_positions(self):
        self.e.save_state("live_positions", {"positions": [p.model_dump(mode="json") for p in self.e.positions.values()]})

    def adopt_saved(self) -> int:
        """After a restart: re-attach saved live positions that Zerodha confirms are still open with a working stop."""
        saved = (self.e.store_state("live_positions") or {}).get("positions", []) if hasattr(self.e, "store_state") else []
        if not saved:
            return 0
        try:
            broker_pos = self.broker.net_intraday_positions()
        except Exception as ex:
            self.alert("warning", f"Could not verify saved positions with Zerodha: {ex}")
            return 0
        n = 0
        for d in saved:
            p = Position(**d)
            signed = p.quantity if p.side == Side.BUY else -p.quantity
            if broker_pos.get(p.symbol) != signed:
                self.alert("warning", f"Saved position {p.symbol} x{p.quantity} is not open at Zerodha; not adopted.")
                continue
            if p.stop_order_id and self.broker.get_order(p.stop_order_id).get("status") not in ("OPEN", "TRIGGER PENDING"):
                p.stop_order_id = None  # monitor() will place a fresh stop or close it
            self.e.positions[p.id] = p
            self.e.risk.open_symbols.add(p.symbol)
            self.e.risk.open_exposure += p.avg_price * p.quantity
            n += 1
        if n:
            self.alert("info", f"Resumed monitoring {n} live position(s) from before the restart.")
        return n

    # ---------------- entry ----------------
    def enter(self, s: Signal, actor: str) -> None:
        e, cfg = self.e, self.e.cfg
        key = f"sig-{s.id}"

        def block(reason: str):
            s.status, s.block_reason = "blocked", reason
            e._log("risk_manager", "live_order_blocked", {"signal": s.id, "reason": reason})

        now = e.market.sim_time
        if now.time() >= LAST_ENTRY_TIME:
            return block("No new live entries after 15:00 (intraday positions are squared off at 15:15)")
        if not self.reconcile_ok:
            return block("App and Zerodha positions disagree. Review on the Broker page first.")
        health = e.market.data_health()
        ltp = e.market.ltp(s.symbol)
        drift = abs(ltp / s.entry - 1) * 100
        try:
            funds = float((self.broker.client.margins("equity") or {}).get("available", {}).get("live_balance") or 0)
        except TokenExpired:
            return block("Zerodha session expired. Log in again on the Broker page.")
        except Exception as ex:
            return block(f"Could not read Zerodha funds ({ex})")
        d = rm.check_entry(cfg, e.risk, symbol=s.symbol, side=s.side, entry=ltp, stop=s.stop_loss, target=s.target,
                           idempotency_key=key, data_ok=health["ok"], data_reason=health["reason"],
                           requested_qty=s.quantity)
        if drift > 0.3:
            d.allowed, d.reasons = False, [f"Price moved {drift:.2f}% since the proposal; not placing"]
        if d.allowed:
            # Never place a different quantity from the one you approved.
            affordable = int(funds // ltp) if ltp > 0 else 0  # no leverage: position value <= free cash
            if affordable < s.quantity:
                d.allowed, d.reasons = False, [f"Not enough free funds at Zerodha (₹{funds:,.0f} buys {affordable}, "
                                               f"you approved {s.quantity}); not placing"]
            elif d.quantity != s.quantity:
                d.allowed, d.reasons = False, [f"Risk limits now allow {d.quantity} shares, not the {s.quantity} you "
                                               "approved; wait for a fresh proposal"]
        if not d.allowed:
            return block(d.message)
        e.risk.seen_keys.add(key)

        # 1) entry
        try:
            res = self.broker.place_order(symbol=s.symbol, side=s.side.value, quantity=d.quantity,
                                          order_type="MARKET", price=None, idempotency_key=key)
        except BrokerError as ex:
            self._order(key, s.id, s.symbol, s.side, d.quantity, "MARKET", None, f"entry failed: {ex}")
            self._halt_entries(f"Entry order for {s.symbol} has an unknown outcome: {ex} New entries are paused.")
            return block(str(ex))
        if res.status in ("open", "partially_filled") and res.broker_order_id:
            try:  # don't leave a working remainder that could fill later without a stop
                self.broker.cancel_order(res.broker_order_id)
            except Exception as ex:
                self.alert("warning", f"Could not cancel unfilled part of {s.symbol} entry: {ex}")
            res = self.broker.result_of(res.broker_order_id)
        self._order(key, s.id, s.symbol, s.side, d.quantity, "MARKET", res, "live entry")
        if res.filled_qty <= 0:
            return block(f"Entry not filled: {res.message}")
        s.status = "executed"

        # 2) protective stop at the broker
        exit_side = "SELL" if s.side == Side.BUY else "BUY"
        stop_key = f"stop-{s.id}"
        stop_res = None
        try:
            stop_res = self.broker.place_stop(symbol=s.symbol, side=exit_side, quantity=res.filled_qty,
                                              trigger=s.stop_loss, idempotency_key=stop_key)
        except BrokerError as ex:
            stop_err = str(ex)
        else:
            stop_err = None if stop_res.status in ("open", "filled") else stop_res.message
        self._order(stop_key, s.id, s.symbol, Side(exit_side), res.filled_qty, "SL-M", stop_res, "protective stop")

        pid = uuid.uuid4().hex[:10]
        p = Position(id=pid, symbol=s.symbol, side=s.side, quantity=res.filled_qty, avg_price=res.avg_price,
                     stop_loss=s.stop_loss, target=s.target, ltp=ltp, unrealized_pnl=0.0, opened_at=now,
                     strategy=e._pos_strategy.get(s.id, strategy.NAME), trail_dist=e._sig_trail.get(s.id),
                     live=True, entry_order_id=res.broker_order_id,
                     stop_order_id=stop_res.broker_order_id if stop_res and not stop_err else None)
        e.positions[pid] = p
        e.risk.trades_today += 1
        e.risk.open_symbols.add(s.symbol)
        e.risk.open_exposure += res.avg_price * res.filled_qty
        e._log(actor, "live_entry_filled", {"symbol": s.symbol, "qty": res.filled_qty, "avg": res.avg_price,
                                             "stop_order": p.stop_order_id})
        if stop_err:
            self._halt_entries(f"Protective stop for {s.symbol} could not be placed ({stop_err}). "
                               "Closing the position now; new entries are paused.")
            self.exit(p, "stop_failed")
        self.save_positions()

    # ---------------- monitoring ----------------
    def monitor(self) -> None:
        e = self.e
        self._ticks += 1
        for p in list(e.positions.values()):
            p.ltp = e.market.ltp(p.symbol)
            sign = 1 if p.side == Side.BUY else -1
            p.unrealized_pnl = round(sign * (p.ltp - p.avg_price) * p.quantity, 2)
            try:
                if p.stop_order_id:
                    st = self.broker.get_order(p.stop_order_id)
                    status = st.get("status")
                    if status == "COMPLETE":  # broker stop filled: just record it
                        self._record(p, float(st.get("average_price") or p.stop_loss),
                                     int(st.get("filled_quantity") or p.quantity),
                                     "trailing_stop" if p.stop_moved else "stop_loss")
                        continue
                    if status in ("CANCELLED", "REJECTED"):
                        self._replace_stop(p, f"stop order was {status.lower()} at Zerodha")
                        if p.id not in e.positions:
                            continue
                elif p.live:
                    self._replace_stop(p, "position had no protective stop")
                    if p.id not in e.positions:
                        continue
                hit_target = p.ltp >= p.target if p.side == Side.BUY else p.ltp <= p.target
                if hit_target:
                    self.exit(p, "target")
                    continue
                self._trail(p)
            except TokenExpired:
                self._halt_entries("Zerodha session expired while positions are open. Stops remain at Zerodha; "
                                   "log in again to resume monitoring.")
                return
            except BrokerError as ex:
                self.alert("warning", f"Monitoring {p.symbol}: {ex}")
        if self._ticks % RECONCILE_EVERY_TICKS == 0:
            self.reconcile()
        self.save_positions()

    def _replace_stop(self, p: Position, why: str):
        exit_side = "SELL" if p.side == Side.BUY else "BUY"
        try:
            r = self.broker.place_stop(symbol=p.symbol, side=exit_side, quantity=p.quantity, trigger=p.stop_loss,
                                       idempotency_key=f"stop-{p.id}-{uuid.uuid4().hex[:6]}")
            if r.status in ("open", "filled"):
                p.stop_order_id = r.broker_order_id
                self.alert("warning", f"{p.symbol}: {why}; a new protective stop was placed.")
                return
            raise BrokerError(r.message)
        except BrokerError as ex:
            self._halt_entries(f"{p.symbol}: {why} and a new stop could not be placed ({ex}). Closing the position.")
            self.exit(p, "stop_failed")

    def _trail(self, p: Position):
        if not p.trail_dist or not p.stop_order_id or p.stop_mods >= MAX_STOP_MODIFICATIONS:
            return
        bars = self.e.market.session.get(p.symbol) or []
        if not bars:
            return
        bar = bars[-1]
        new = round(bar.high - p.trail_dist, 2) if p.side == Side.BUY else round(bar.low + p.trail_dist, 2)
        better = new > p.stop_loss if p.side == Side.BUY else new < p.stop_loss
        if better and abs(new / p.stop_loss - 1) * 100 >= MIN_TRAIL_MOVE_PCT:
            self.broker.modify_stop(p.stop_order_id, new)
            p.stop_loss, p.stop_moved, p.stop_mods = new, True, p.stop_mods + 1

    def reconcile(self) -> Dict:
        """Compare the app's live positions with Zerodha's open MIS positions."""
        try:
            broker_pos = self.broker.net_intraday_positions()
        except Exception as ex:
            self.alert("warning", f"Could not check positions at Zerodha: {ex}")
            return {"ok": None}
        mine: Dict[str, int] = {}
        for p in self.e.positions.values():
            mine[p.symbol] = mine.get(p.symbol, 0) + (p.quantity if p.side == Side.BUY else -p.quantity)
        diffs = {s: {"app": mine.get(s, 0), "zerodha": broker_pos.get(s, 0)}
                 for s in set(mine) | set(broker_pos) if mine.get(s, 0) != broker_pos.get(s, 0)}
        ok = not diffs
        if not ok and self.reconcile_ok:
            self._halt_entries(f"Positions differ between the app and Zerodha: {diffs}. New entries are paused. "
                               "Check Kite and resolve before trading.")
        self.reconcile_ok = ok
        return {"ok": ok, "differences": diffs}

    # ---------------- exits ----------------
    def exit(self, p: Position, reason: str) -> None:
        """Cancel the broker stop FIRST; only send an exit order if the stop had not already filled."""
        if p.stop_order_id:
            try:
                self.broker.cancel_order(p.stop_order_id)
            except BrokerError:
                pass  # may already be complete; checked next
            st = self.broker.get_order(p.stop_order_id)
            if st.get("status") == "COMPLETE":
                self._record(p, float(st.get("average_price") or p.stop_loss),
                             int(st.get("filled_quantity") or p.quantity), "stop_loss")
                return
            if st.get("status") not in ("CANCELLED", "REJECTED"):
                self.alert("critical", f"{p.symbol}: stop order still {st.get('status')} after cancel; not sending "
                                       "an exit to avoid a double fill. Check Kite now.")
                self._halt_entries(f"{p.symbol} stop could not be cancelled")
                return
        exit_side = "SELL" if p.side == Side.BUY else "BUY"
        key = f"exit-{p.id}-{reason}"
        try:
            res = self.broker.place_order(symbol=p.symbol, side=exit_side, quantity=p.quantity,
                                          order_type="MARKET", price=None, idempotency_key=key)
        except BrokerError as ex:
            self._order(key, None, p.symbol, Side(exit_side), p.quantity, "MARKET", None, f"exit failed: {ex}")
            self._halt_entries(f"EXIT for {p.symbol} failed ({ex}). The position is OPEN at Zerodha with no "
                               "stop. Close it in Kite immediately.")
            p.stop_order_id = None
            return
        self._order(key, None, p.symbol, Side(exit_side), p.quantity, "MARKET", res, f"live exit ({reason})")
        if res.filled_qty <= 0:
            self._halt_entries(f"EXIT for {p.symbol} not filled ({res.message}). Close it in Kite immediately.")
            p.stop_order_id = None
            return
        self._record(p, res.avg_price, res.filled_qty, reason)

    def _record(self, p: Position, price: float, qty: int, reason: str):
        e = self.e
        if qty < p.quantity:  # partial: keep the rest open and say so loudly
            rest = p.quantity - qty
            self.alert("critical", f"{p.symbol}: only {qty} of {p.quantity} closed; {rest} still open at Zerodha.")
            p.quantity = qty
            e._record_trade(p, price, reason)
            remaining = p.model_copy(update={"id": uuid.uuid4().hex[:10], "quantity": rest, "stop_order_id": None})
            e.positions[remaining.id] = remaining
            e.risk.open_symbols.add(p.symbol)
            self._halt_entries(f"Partial exit on {p.symbol}")
        else:
            e._record_trade(p, price, reason)
        self.save_positions()

    def kill_all(self) -> Dict:
        """STOP ALL: cancel this app's working orders, then close every live position safely."""
        cancelled = 0
        stop_ids = {p.stop_order_id for p in self.e.positions.values()}
        try:
            for o in self.broker.open_app_orders():
                if o["order_id"] not in stop_ids:  # position stops are handled by exit() to avoid races
                    self.broker.cancel_order(o["order_id"])
                    cancelled += 1
        except BrokerError as ex:
            self.alert("critical", f"STOP ALL: could not list/cancel orders ({ex}). Check Kite.")
        for p in list(self.e.positions.values()):
            self.exit(p, "kill_switch")
        return {"orders_cancelled": cancelled, "positions_left": len(self.e.positions)}
