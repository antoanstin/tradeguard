"""Zerodha Kite Connect v3 client and broker adapter.

Login: the user signs in on Zerodha's own page (kite.zerodha.com). Zerodha redirects back to
our backend with a short-lived request_token, which the backend exchanges (with the API secret,
server-side) for an access token. This app never sees the user's password, PIN or OTP.
The access token expires at 06:00 IST the next day, so a fresh login is needed every day.

Order safety:
  * every order carries a deterministic `tag` derived from its idempotency key;
  * before placing, the day's order book is checked for that tag (no duplicates after restarts);
  * if placement times out or the broker errors with 5xx, the outcome is UNKNOWN: we look the
    tag up in the order book and NEVER blindly resend;
  * an order is "filled" only when Kite reports it COMPLETE (or partially filled quantities).
"""
import hashlib
import threading
import time
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Callable, Dict, List, Optional
from urllib.parse import quote, urlencode

import httpx

from .base import Broker, BrokerError, OrderResult

KITE_LOGIN_URL = "https://kite.zerodha.com/connect/login"
KITE_API_URL = "https://api.kite.trade"
IST = timezone(timedelta(hours=5, minutes=30))


class KiteError(BrokerError):
    def __init__(self, message: str, error_type: str = "GeneralException", status: int = 0):
        super().__init__(message)
        self.error_type, self.status = error_type, status


class TokenExpired(KiteError):
    """Session expired or invalidated: the user must log in again on Zerodha's page."""


def checksum(api_key: str, request_token: str, api_secret: str) -> str:
    return hashlib.sha256(f"{api_key}{request_token}{api_secret}".encode()).hexdigest()


def order_tag(idempotency_key: str) -> str:
    """Kite tags: alphanumeric, max 20 chars. Same key -> same tag, so duplicates can be detected."""
    return "TG" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:18].upper()


def token_expiry(login_time: Optional[datetime] = None) -> datetime:
    """Kite access tokens expire at 06:00 IST on the next day."""
    t = (login_time or datetime.now(IST)).astimezone(IST)
    day = t.date() + timedelta(days=1) if t.time() >= dtime(6, 0) else t.date()
    return datetime.combine(day, dtime(6, 0), IST)


class KiteClient:
    def __init__(self, api_key: str, api_secret: str, access_token: Optional[str] = None,
                 transport: Optional[httpx.BaseTransport] = None, base_url: str = KITE_API_URL,
                 min_interval: float = 0.11, sleep: Callable[[float], None] = time.sleep):
        self.api_key, self.api_secret, self.access_token = api_key, api_secret, access_token
        self.http = httpx.Client(base_url=base_url, timeout=10, transport=transport,
                                 headers={"X-Kite-Version": "3"})
        self.min_interval = min_interval   # stay under Kite's 10 requests/second
        self._last = 0.0
        self._lock = threading.Lock()
        self.sleep = sleep

    # ---------------- auth ----------------
    def login_url(self, state: str) -> str:
        return f"{KITE_LOGIN_URL}?v=3&api_key={quote(self.api_key)}&redirect_params={quote(urlencode({'state': state}))}"

    def create_session(self, request_token: str) -> Dict:
        data = self._request("POST", "/session/token", data={
            "api_key": self.api_key, "request_token": request_token,
            "checksum": checksum(self.api_key, request_token, self.api_secret)}, auth=False)
        self.access_token = data["access_token"]
        return data

    def invalidate(self) -> None:
        if self.access_token:
            try:
                self._request("DELETE", "/session/token", params={"api_key": self.api_key,
                                                                   "access_token": self.access_token}, auth=False)
            finally:
                self.access_token = None

    # ---------------- transport ----------------
    def _request(self, method: str, path: str, data: Optional[Dict] = None, params=None,
                 auth: bool = True, retry_429: bool = True, raw: bool = False):
        headers = {}
        if auth:
            if not self.access_token:
                raise TokenExpired("Not logged in to Zerodha", "TokenException", 403)
            headers["Authorization"] = f"token {self.api_key}:{self.access_token}"
        for attempt in range(4):
            with self._lock:  # simple client-side rate limiter
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    self.sleep(wait)
                self._last = time.monotonic()
            r = self.http.request(method, path, data=data, params=params, headers=headers)
            if r.status_code == 429 and retry_429 and attempt < 3:
                self.sleep(0.5 * 2 ** attempt)
                continue
            break
        if raw and r.status_code < 400:
            return r.text
        try:
            body = r.json()
        except ValueError:
            body = {"status": "error", "message": r.text[:200], "error_type": "GeneralException"}
        if r.status_code >= 400 or body.get("status") == "error":
            et = body.get("error_type", "GeneralException")
            msg = body.get("message", f"HTTP {r.status_code}")
            if r.status_code == 403 or et == "TokenException":
                self.access_token = None
                raise TokenExpired(msg, et, r.status_code)
            raise KiteError(msg, et, r.status_code)
        return body.get("data")

    # ---------------- read-only ----------------
    def profile(self) -> Dict:
        return self._request("GET", "/user/profile")

    def margins(self, segment: str = "equity") -> Dict:
        return self._request("GET", f"/user/margins/{segment}")

    def positions(self) -> Dict:
        return self._request("GET", "/portfolio/positions")

    def orders(self) -> List[Dict]:
        return self._request("GET", "/orders") or []

    def order_history(self, order_id: str) -> List[Dict]:
        return self._request("GET", f"/orders/{order_id}") or []

    def trades(self) -> List[Dict]:
        return self._request("GET", "/trades") or []

    def ltp(self, symbols: List[str]) -> Dict[str, float]:
        data = self._request("GET", "/quote/ltp", params=[("i", f"NSE:{s}") for s in symbols]) or {}
        return {k.split(":", 1)[1]: v["last_price"] for k, v in data.items()}

    def instruments_csv(self, exchange: str = "NSE") -> str:
        """Instrument master (CSV). Includes equities and indices such as 'NIFTY 50'."""
        return self._request("GET", f"/instruments/{exchange}", raw=True)

    def historical(self, token: int, interval: str, start: datetime, end: datetime) -> List[list]:
        """Candles [[timestamp, open, high, low, close, volume], ...]. Needs the Kite Connect data plan."""
        fmt = "%Y-%m-%d %H:%M:%S"
        data = self._request("GET", f"/instruments/historical/{token}/{interval}",
                             params={"from": start.strftime(fmt), "to": end.strftime(fmt)})
        return (data or {}).get("candles", [])

    # ---------------- orders (only reachable through KiteBroker) ----------------
    def place_order(self, params: Dict, variety: str = "regular") -> str:
        # never auto-retried: a lost response may still mean the order was placed
        return self._request("POST", f"/orders/{variety}", data=params, retry_429=False)["order_id"]

    def cancel_order(self, order_id: str, variety: str = "regular") -> str:
        return self._request("DELETE", f"/orders/{variety}/{order_id}")["order_id"]

    def modify_order(self, order_id: str, params: Dict, variety: str = "regular") -> str:
        return self._request("PUT", f"/orders/{variety}/{order_id}", data=params)["order_id"]


STATUS_MAP = {"COMPLETE": "filled", "REJECTED": "rejected", "CANCELLED": "cancelled"}


def _result(o: Dict) -> OrderResult:
    filled = int(o.get("filled_quantity") or 0)
    st = STATUS_MAP.get(o.get("status", ""), "open")
    if st == "open" and filled > 0:
        st = "partially_filled"
    if st == "cancelled" and filled > 0:
        st = "partially_filled"  # e.g. remaining quantity cancelled after a partial fill
    return OrderResult(broker_order_id=str(o["order_id"]), status=st, filled_qty=filled,
                       avg_price=float(o["average_price"]) if filled and o.get("average_price") else None,
                       message=o.get("status_message") or o.get("status", ""))


class KiteBroker(Broker):
    name = "zerodha"

    def __init__(self, client: KiteClient, exchange: str = "NSE", product: str = "MIS",
                 poll_seconds: float = 5.0, sleep: Callable[[float], None] = time.sleep):
        self.client, self.exchange, self.product = client, exchange, product
        self.poll_seconds, self.sleep = poll_seconds, sleep

    def find_by_tag(self, tag: str) -> Optional[Dict]:
        matches = [o for o in self.client.orders() if o.get("tag") == tag or tag in (o.get("tags") or [])]
        return matches[-1] if matches else None

    def _await(self, order_id: str) -> OrderResult:
        """Poll briefly for a terminal status; return whatever is known (open orders are reconciled later)."""
        deadline = time.monotonic() + self.poll_seconds
        last: Optional[Dict] = None
        while True:
            hist = self.client.order_history(order_id)
            last = hist[-1] if hist else last
            if last and last.get("status") in ("COMPLETE", "REJECTED", "CANCELLED"):
                break
            if time.monotonic() >= deadline:
                break
            self.sleep(0.5)
        return _result(last or {"order_id": order_id, "status": "OPEN"})

    def _place(self, params: Dict, idempotency_key: str) -> OrderResult:
        tag = order_tag(idempotency_key)
        existing = self.find_by_tag(tag)
        if existing:  # already placed earlier (e.g. before a restart): never place twice
            return _result(existing)
        params = {**params, "tag": tag}
        try:
            order_id = self.client.place_order(params)
        except TokenExpired:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as e:
            return self._reconcile(tag, f"network problem while placing ({type(e).__name__})")
        except KiteError as e:
            if e.status >= 500:
                return self._reconcile(tag, f"broker error {e.status}: {e}")
            return OrderResult("", "rejected", 0, None, f"{e.error_type}: {e}")
        return self._await(order_id)

    def _reconcile(self, tag: str, why: str) -> OrderResult:
        for _ in range(3):
            self.sleep(1.0)
            try:
                found = self.find_by_tag(tag)
            except (httpx.TransportError, KiteError):
                found = None
            if found:
                return self._await(str(found["order_id"]))
        raise BrokerError(f"Order outcome unknown ({why}) and not found in the order book. "
                          "It was NOT re-sent. Check the Kite order book before doing anything else.")

    # ---- Broker interface ----
    def place_order(self, *, symbol: str, side: str, quantity: int, order_type: str,
                    price: Optional[float], idempotency_key: str) -> OrderResult:
        if quantity <= 0:
            raise BrokerError("Quantity must be positive")
        params = {"tradingsymbol": symbol, "exchange": self.exchange, "transaction_type": side,
                  "quantity": str(quantity), "product": self.product, "validity": "DAY"}
        if order_type == "MARKET":
            # converted by Kite to a protected limit order (no unlimited slippage)
            params.update(order_type="MARKET", market_protection="-1")
        elif order_type == "LIMIT":
            if price is None:
                raise BrokerError("LIMIT order needs a price")
            params.update(order_type="LIMIT", price=f"{price:.2f}")
        else:
            raise BrokerError(f"Unsupported order type {order_type}")
        return self._place(params, idempotency_key)

    def place_stop(self, *, symbol: str, side: str, quantity: int, trigger: float, idempotency_key: str) -> OrderResult:
        """Stop-loss held AT THE BROKER, so it still works if this app or server goes down."""
        params = {"tradingsymbol": symbol, "exchange": self.exchange, "transaction_type": side,
                  "quantity": str(quantity), "product": self.product, "validity": "DAY",
                  "order_type": "SL-M", "trigger_price": f"{trigger:.2f}", "market_protection": "-1"}
        return self._place(params, idempotency_key)

    def cancel_order(self, broker_order_id: str) -> bool:
        self.client.cancel_order(broker_order_id)
        return True

    # ---- helpers used by the live executor ----
    def get_order(self, order_id: str) -> Dict:
        hist = self.client.order_history(order_id)
        return hist[-1] if hist else {"order_id": order_id, "status": "UNKNOWN"}

    def result_of(self, order_id: str) -> OrderResult:
        return _result(self.get_order(order_id))

    def modify_stop(self, order_id: str, trigger: float) -> None:
        self.client.modify_order(order_id, {"order_type": "SL-M", "trigger_price": f"{trigger:.2f}"})

    def open_app_orders(self) -> List[Dict]:
        """Today's still-working orders that this app placed (tag starts with TG)."""
        return [o for o in self.client.orders() if str(o.get("tag") or "").startswith("TG")
                and o.get("status") in ("OPEN", "TRIGGER PENDING", "AMO REQ RECEIVED", "VALIDATION PENDING",
                                        "OPEN PENDING", "MODIFY PENDING", "PUT ORDER REQ RECEIVED")]

    def net_intraday_positions(self) -> Dict[str, int]:
        """{symbol: signed quantity} for open MIS positions on this exchange."""
        out: Dict[str, int] = {}
        for p in (self.client.positions() or {}).get("net", []):
            if p.get("product") == self.product and p.get("exchange") == self.exchange and int(p.get("quantity") or 0):
                out[p["tradingsymbol"]] = int(p["quantity"])
        return out
