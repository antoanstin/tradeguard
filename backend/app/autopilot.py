"""Paper-trading autopilot: trades on its own every day between a start and an end time (IST).

At the start time (default 09:00) it makes sure the paper account is set up with the autopilot
capital (default Rs 1,00,000), switches the market to TODAY'S real NSE prices (Yahoo, real time),
and switches paper auto-execute ON (no approval needed). Trades happen while NSE is open
(09:15-15:30 IST; new entries from 09:30, square-off at 15:15). At the end time (default 18:00) it squares off every open paper position,
switches auto-execute OFF and pauses the market until the next morning.

PAPER ONLY: it refuses to do anything while live mode is on, and it respects the emergency stop.
Each daily window is recorded so the dashboard can show the autopilot's total profit.
"""
import json
import os
import threading
import time as _time
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from .models import TradingConfig

IST = ZoneInfo("Asia/Kolkata")
STATE_FILE = Path(__file__).resolve().parent.parent / ".cache" / "autopilot.json"
DEFAULTS = {
    "enabled": os.getenv("AUTOPILOT", "1") not in ("0", "false", "False"),
    "capital": float(os.getenv("AUTOPILOT_CAPITAL", "100000")),
    "start": os.getenv("AUTOPILOT_START", "09:00"),
    "end": os.getenv("AUTOPILOT_END", "18:00"),
}


def _hm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def _now() -> datetime:
    return datetime.now(IST)


class Autopilot:
    LIVE_KIND = "live_yahoo"
    RETRY_SECONDS = 300

    def __init__(self, engine, make_live_market=None):
        self.engine = engine
        self.make_live_market = make_live_market  # callable that switches the engine to today's real prices
        self._last_switch_try = float("-inf")
        self._market_error: Optional[str] = None
        self.lock = threading.RLock()
        self.settings: Dict = dict(DEFAULTS)
        self.sessions: List[Dict] = []       # finished daily windows
        self.current: Optional[Dict] = None  # the window running now
        self.status = "Waiting for the start time."
        self._load()

    # ---------------- persistence ----------------
    def _load(self) -> None:
        data = None
        try:
            data = self.engine.store_state("autopilot") or None
        except Exception:
            data = None
        if not data and STATE_FILE.exists():
            try:
                data = json.loads(STATE_FILE.read_text())
            except Exception:
                data = None
        if data:
            self.settings.update(data.get("settings") or {})
            self.sessions = data.get("sessions") or []
            self.current = data.get("current") or None

    def _save(self) -> None:
        data = {"settings": self.settings, "sessions": self.sessions[-1000:], "current": self.current}
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps(data))
        except Exception:
            pass
        try:
            self.engine.save_state("autopilot", data)
        except Exception:
            pass

    # ---------------- schedule ----------------
    def in_window(self, now: Optional[datetime] = None) -> bool:
        t = (now or _now()).time()
        start, end = _hm(self.settings["start"]), _hm(self.settings["end"])
        return start <= t < end if start < end else (t >= start or t < end)  # supports overnight windows

    def _is_stale(self, now: datetime) -> bool:
        """A window left open from an earlier day (windows that run past midnight are left alone)."""
        start, end = _hm(self.settings["start"]), _hm(self.settings["end"])
        return start < end and self.current.get("date", now.date().isoformat()) < now.date().isoformat()

    def check(self, now: Optional[datetime] = None) -> None:
        """Called every few seconds by the server loop."""
        now = now or _now()
        with self.lock:
            if not self.settings["enabled"]:
                if self.current:
                    self.close_window(now, reason="autopilot_off")
                return
            if self.current and self._is_stale(now):
                # The server was down when this window should have closed (e.g. at 18:00 yesterday):
                # close it as of its scheduled end so today's trades are not booked to that day.
                end = datetime.combine(date.fromisoformat(self.current["date"]), _hm(self.settings["end"]), now.tzinfo)
                self.close_window(end)
            if self.in_window(now):
                if not self.current:
                    self.open_window(now)
                else:
                    self._keep_running()
            elif self.current:
                self.close_window(now)
            else:
                self.status = f"Sleeping. Next start {self.settings['start']} IST."

    def _ensure_live_market(self) -> None:
        """Switch to today's real prices (starts a new paper run). Retries every few minutes on failure."""
        eng = self.engine
        if not self.make_live_market or eng.market.kind == self.LIVE_KIND or eng.live is not None:
            return
        if _time.monotonic() - self._last_switch_try < self.RETRY_SECONDS:
            return
        self._last_switch_try = _time.monotonic()
        try:
            self.make_live_market()
            self._market_error = None
            if self.current:  # history restarted on the new data source
                self.current = {**self.current, "run_id": eng.run_id, "start_trades": len(eng.trades)}
                self._save()
        except Exception as e:
            self._market_error = f"Could not load today's market prices ({e}). Retrying in a few minutes."

    def open_window(self, now: datetime) -> None:
        eng = self.engine
        if eng.live is None and not eng.risk.kill_switch:
            self._ensure_live_market()
        with eng.lock:
            if eng.live is not None:
                self.status = "Live mode is on: the autopilot only trades paper money, so it is not running."
                return
            if eng.risk.kill_switch:
                self.status = "Emergency stop is active. Reset it to let the autopilot trade."
                return
            cap = float(self.settings["capital"])
            if not eng.cfg or eng.cfg.capital != cap:
                s = eng.suggest_config(cap)
                eng.set_config(TradingConfig(**{k: v for k, v in s.items() if k != "notes"}))
            eng.auto_execute_paper = True
            eng.paused = False
            eng._log("autopilot", "autopilot_start", {"capital": cap, "at": now.isoformat()})
            self.current = {"date": now.date().isoformat(), "started_at": now.isoformat(),
                            "run_id": eng.run_id, "start_trades": len(eng.trades)}
        self._keep_running()
        self._save()

    def _keep_running(self) -> None:
        """Re-assert auto mode during the window, keep today's real prices loaded, and say what it is doing."""
        eng = self.engine
        if eng.live is not None:
            self.status = "Live mode is on: the autopilot only trades paper money, so it is paused."
            return
        if eng.risk.kill_switch:
            self.status = "Emergency stop is active. Reset it to let the autopilot trade."
            return
        self._ensure_live_market()
        with eng.lock:
            eng.auto_execute_paper = True
            eng.paused = False
            health = eng.market.data_health()
            suspended, reason = eng.risk.suspended, eng.risk.suspend_reason
        end = self.settings["end"]
        if self._market_error:
            self.status = self._market_error
        elif eng.market.kind != self.LIVE_KIND:
            self.status = f"Trading automatically on {eng.market.label} until {end} IST."
        elif suspended:
            self.status = f"Running, no new trades: {reason}"
        elif health["ok"]:
            self.status = f"Trading automatically on today's NSE prices until {end} IST."
        else:
            self.status = f"Running, waiting: {health['reason']}. NSE trades 09:15-15:30 IST (new trades from 09:30)."

    def close_window(self, now: datetime, reason: str = "autopilot_close") -> None:
        eng = self.engine
        with eng.lock:
            if eng.cfg and eng.live is None:
                eng._square_off_all(reason)
                for s in eng.signals.values():
                    if s.status == "proposed":
                        s.status = "expired"
            eng.auto_execute_paper = False
            if eng.live is None:
                eng.paused = True
            res = self._window_result()
            eng._log("autopilot", "autopilot_stop", {"reason": reason, **res})
        self.sessions.append({**self.current, "ended_at": now.isoformat(), **res})
        self.current = None
        self.status = (f"Closed for today. Next start {self.settings['start']} IST."
                       if reason == "autopilot_close" else "Autopilot switched off.")
        self._save()

    # ---------------- reporting ----------------
    def _window_trades(self):
        eng = self.engine
        if not self.current:
            return []
        start = self.current["start_trades"]
        if self.current.get("run_id") != eng.run_id or len(eng.trades) < start:
            start = 0  # data source was switched mid-window: history restarted
        return eng.trades[start:]

    def _window_result(self) -> Dict:
        trades = self._window_trades()
        return {"trades": len(trades), "wins": sum(1 for t in trades if t.net_pnl > 0),
                "net_pnl": round(sum(t.net_pnl for t in trades), 2),
                "charges": round(sum(t.charges["total"] for t in trades), 2)}

    def summary(self) -> Dict:
        with self.lock, self.engine.lock:
            closed_pnl = sum(s["net_pnl"] for s in self.sessions)
            closed_trades = sum(s["trades"] for s in self.sessions)
            closed_wins = sum(s.get("wins", 0) for s in self.sessions)
            today = None
            if self.current:
                r = self._window_result()
                unreal = sum(p.unrealized_pnl for p in self.engine.positions.values())
                today = {**self.current, **r, "unrealized_pnl": round(unreal, 2),
                         "pnl": round(r["net_pnl"] + unreal, 2)}
            total = closed_pnl + (today["pnl"] if today else 0)
            trades = closed_trades + (today["trades"] if today else 0)
            wins = closed_wins + (today["wins"] if today else 0)
            cap = float(self.settings["capital"])
            return {
                **self.settings,
                "timezone": "IST",
                "running": self.current is not None,
                "status": self.status,
                "now": _now().isoformat(),
                "total_profit": round(total, 2),
                "total_return_pct": round(total / cap * 100, 2) if cap else None,
                "current_value": round(cap + total, 2),
                "total_trades": trades,
                "win_rate": round(wins / trades * 100, 1) if trades else None,
                "days": len(self.sessions) + (1 if today else 0),
                "today": today,
                "history": [{k: s.get(k) for k in ("date", "trades", "wins", "net_pnl", "charges")}
                            for s in self.sessions[-60:]],
            }

    def update(self, enabled: Optional[bool] = None, capital: Optional[float] = None,
               start: Optional[str] = None, end: Optional[str] = None) -> None:
        with self.lock:
            if start is not None:
                _hm(start)
                self.settings["start"] = start
            if end is not None:
                _hm(end)
                self.settings["end"] = end
            if capital is not None:
                self.settings["capital"] = float(capital)
            if enabled is not None:
                self.settings["enabled"] = enabled
            self._save()
        self.check()

    def reset_history(self) -> None:
        with self.lock:
            self.sessions = []
            if self.current:
                self.current = {**self.current, "run_id": self.engine.run_id, "start_trades": len(self.engine.trades)}
            self._save()
