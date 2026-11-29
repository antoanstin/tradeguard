"""Broker connection lifecycle: login URL + CSRF state, callback, encrypted token storage,
read-only account snapshot, disconnect, and the live-trading checklist.

Credentials:
  KITE_API_KEY / KITE_API_SECRET  -> backend/.env only (never the browser, never chat)
  TOKEN_ENCRYPTION_KEY            -> generated automatically into backend/.env if missing
The access token is stored encrypted (Supabase if connected, else a local file) and is never
sent to the frontend.
"""
import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Dict, Optional

import httpx
from cryptography.fernet import Fernet, InvalidToken

from ..data.yahoo import CACHE_DIR
from ..store import ENV_PATH, get_store
from .kite import KiteBroker, KiteClient, KiteError, TokenExpired, token_expiry

log = logging.getLogger("tradeguard.broker")
BROKER = "zerodha"
STATE_TTL = 600  # seconds a login link stays valid
LOCAL_FILE = os.path.join(CACHE_DIR, "broker_zerodha.json")

# Phase 8 (live manual approval) has not been built. Until it is, nothing can send a live order.
LIVE_ORDER_PLACEMENT_BUILT = True  # Phase 8 built; the other checklist items still gate it


def _fernet(env_path: str = ENV_PATH) -> Fernet:
    key = os.getenv("TOKEN_ENCRYPTION_KEY")
    if not key:
        key = Fernet.generate_key().decode()
        os.environ["TOKEN_ENCRYPTION_KEY"] = key
        try:  # persist so tokens survive restarts; the file is git-ignored and owner-only
            with open(env_path, "a") as f:
                f.write(f"\n# Encrypts the broker access token at rest (generated automatically)\nTOKEN_ENCRYPTION_KEY={key}\n")
            os.chmod(env_path, 0o600)
        except OSError as e:
            log.warning("Could not save TOKEN_ENCRYPTION_KEY to .env: %s", e)
    return Fernet(key.encode())


class BrokerManager:
    def __init__(self, transport: Optional[httpx.BaseTransport] = None, store=None, local_file: str = LOCAL_FILE,
                 env_path: str = ENV_PATH, frontend_url: Optional[str] = None):
        self.api_key = os.getenv("KITE_API_KEY", "").strip()
        self.api_secret = os.getenv("KITE_API_SECRET", "").strip()
        self.redirect_url = os.getenv("KITE_REDIRECT_URL", "http://127.0.0.1:8000/api/broker/zerodha/callback")
        self.frontend_url = frontend_url or os.getenv("FRONTEND_URL", "http://localhost:3000")
        self.transport, self.local_file, self.env_path = transport, local_file, env_path
        self._store = store
        self.states: Dict[str, float] = {}
        self.conn: Dict = {"broker": BROKER, "static_ip_confirmed": False, "algo_rules_read": False}
        self.client: Optional[KiteClient] = None
        self.last_error: Optional[str] = None
        if self.configured:
            self.client = KiteClient(self.api_key, self.api_secret, transport=transport)
            self._load()

    @property
    def store(self):
        return self._store if self._store is not None else get_store()

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    # ---------------- persistence ----------------
    def _save(self) -> None:
        row = {k: self.conn.get(k) for k in ("broker", "broker_user_id", "broker_user_name", "token_encrypted",
                                              "expires_at", "connected_at", "static_ip_confirmed", "algo_rules_read")}
        row["updated_at"] = datetime.now(timezone.utc).isoformat()
        st = self.store
        if st:
            st.write_now("broker_connections", [row], on_conflict="broker")
        os.makedirs(os.path.dirname(self.local_file), exist_ok=True)
        with open(self.local_file, "w") as f:
            json.dump(row, f)
        os.chmod(self.local_file, 0o600)

    def _load(self) -> None:
        row = None
        st = self.store
        if st:
            try:
                rows = st.select("broker_connections", {"broker": f"eq.{BROKER}"})
                row = rows[0] if rows else None
            except Exception as e:
                log.warning("Could not read broker connection from Supabase: %s", e)
        if row is None and os.path.exists(self.local_file):
            with open(self.local_file) as f:
                row = json.load(f)
        if not row:
            return
        self.conn.update({k: v for k, v in row.items() if k != "updated_at"})
        if self.connected and self.conn.get("token_encrypted"):
            try:
                self.client.access_token = _fernet(self.env_path).decrypt(self.conn["token_encrypted"].encode()).decode()
            except InvalidToken:
                self.last_error = "Saved session could not be decrypted (encryption key changed). Please log in again."
                self._clear_token()

    def _clear_token(self) -> None:
        self.conn.update(token_encrypted=None, expires_at=None)
        if self.client:
            self.client.access_token = None
        self._save()

    # ---------------- state ----------------
    @property
    def connected(self) -> bool:
        exp = self.conn.get("expires_at")
        if not (self.configured and self.conn.get("token_encrypted") and exp):
            return False
        return datetime.fromisoformat(str(exp).replace("Z", "+00:00")) > datetime.now(timezone.utc)

    def status(self) -> Dict:
        return {
            "broker": BROKER, "configured": self.configured, "connected": self.connected,
            "user_id": self.conn.get("broker_user_id"), "user_name": self.conn.get("broker_user_name"),
            "connected_at": self.conn.get("connected_at"), "expires_at": self.conn.get("expires_at") if self.connected else None,
            "static_ip_confirmed": bool(self.conn.get("static_ip_confirmed")),
            "algo_rules_read": bool(self.conn.get("algo_rules_read")),
            "redirect_url": self.redirect_url, "last_error": self.last_error,
            "api_key_hint": (self.api_key[:4] + "…") if self.api_key else None,
        }

    # ---------------- login ----------------
    def login_url(self) -> str:
        if not self.configured:
            raise ValueError("Add KITE_API_KEY and KITE_API_SECRET to backend/.env first")
        now = time.time()
        self.states = {s: t for s, t in self.states.items() if now - t < STATE_TTL}
        state = secrets.token_urlsafe(24)
        self.states[state] = now
        return self.client.login_url(state)

    def handle_callback(self, request_token: Optional[str], state: Optional[str]) -> Dict:
        created = self.states.pop(state or "", None)
        if not created or time.time() - created > STATE_TTL:
            raise ValueError("Login link expired or not started from this app. Please click 'Log in with Zerodha' again.")
        if not request_token:
            raise ValueError("Zerodha did not return a request token (login cancelled?)")
        try:
            data = self.client.create_session(request_token)
        except KiteError as e:
            self.last_error = f"Login failed: {e}"
            raise ValueError(self.last_error)
        now = datetime.now(timezone.utc)
        self.conn.update(broker_user_id=data.get("user_id"), broker_user_name=data.get("user_name"),
                         token_encrypted=_fernet(self.env_path).encrypt(data["access_token"].encode()).decode(),
                         expires_at=token_expiry(now).isoformat(), connected_at=now.isoformat())
        self.last_error = None
        self._save()
        return {"user_id": data.get("user_id"), "user_name": data.get("user_name")}

    def disconnect(self) -> None:
        if self.client and self.client.access_token:
            try:
                self.client.invalidate()
            except (KiteError, httpx.TransportError) as e:
                log.warning("Logout call failed (token is discarded anyway): %s", e)
        self._clear_token()

    def set_checklist(self, static_ip_confirmed: Optional[bool], algo_rules_read: Optional[bool]) -> None:
        if static_ip_confirmed is not None:
            self.conn["static_ip_confirmed"] = static_ip_confirmed
        if algo_rules_read is not None:
            self.conn["algo_rules_read"] = algo_rules_read
        self._save()

    # ---------------- read-only account view ----------------
    def account(self) -> Dict:
        if not self.connected:
            raise ValueError("Not connected to Zerodha")
        try:
            prof = self.client.profile()
            eq = self.client.margins("equity") or {}
            pos = (self.client.positions() or {}).get("net", [])
            orders = self.client.orders()
        except TokenExpired:
            self.last_error = "Zerodha session expired. Please log in again."
            self._clear_token()
            raise ValueError(self.last_error)
        avail = eq.get("available", {})
        return {
            "profile": {k: prof.get(k) for k in ("user_id", "user_name", "broker", "exchanges", "products", "order_types")},
            "funds": {"net": eq.get("net"), "cash": avail.get("cash"), "live_balance": avail.get("live_balance"),
                      "used": (eq.get("utilised") or {}).get("debits")},
            "positions": [{k: p.get(k) for k in ("tradingsymbol", "exchange", "product", "quantity", "average_price",
                                                  "last_price", "pnl", "m2m")} for p in pos],
            "orders": [{k: o.get(k) for k in ("order_id", "order_timestamp", "tradingsymbol", "transaction_type",
                                               "order_type", "product", "quantity", "filled_quantity", "average_price",
                                               "status", "status_message", "tag")} for o in orders][-50:],
        }

    def broker(self) -> KiteBroker:
        """Order adapter. Only the Phase 8 execution path may use it, after live_checklist() allows."""
        if not self.connected:
            raise ValueError("Not connected to Zerodha")
        return KiteBroker(self.client)


def live_checklist(engine, mgr: Optional[BrokerManager]) -> Dict:
    gate = engine.paper_gate()["checks"]
    paper_days = next((v for k, v in gate.items() if "paper-trading days" in k), False)
    paper_trades = next((v for k, v in gate.items() if "paper trades" in k), False)
    paper_pnl = next((v for k, v in gate.items() if "Positive net P&L" in k), False)
    st = mgr.status() if mgr else {}
    checks = {
        "Live order placement is built (Phase 8: you approve every order)": LIVE_ORDER_PLACEMENT_BUILT,
        "Zerodha account connected and logged in today": bool(st.get("connected")),
        "Static IP registered with Zerodha for API orders (you confirmed)": bool(st.get("static_ip_confirmed")),
        "You read Zerodha's API terms and SEBI's retail algo rules (you confirmed)": bool(st.get("algo_rules_read")),
        "Strategy validated by walk-forward test on real data": engine._validated(),
        "At least 60 paper-trading days and 100 paper trades": bool(paper_days and paper_trades),
        "Paper trading profitable after charges": bool(paper_pnl),
    }
    return {"allowed": all(checks.values()), "checks": checks}
