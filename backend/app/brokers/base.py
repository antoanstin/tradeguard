"""Broker adapter interface. Paper and live brokers implement the same methods so the
engine runs identical code in every mode.

Live adapters (Phase 7) -- Zerodha Kite Connect, Upstox, Angel One SmartAPI -- will:
  * authenticate via the broker's official OAuth/redirect login (user logs in on the
    broker's site; this app never sees password/PIN/OTP),
  * keep access tokens encrypted server-side,
  * send orders only from the registered static IP with the broker-assigned algo tag,
  * respect rate limits with backoff, and reconcile order status after any timeout
    (a timed-out request may still have placed the order -- never blindly retry).
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


class BrokerError(Exception):
    pass


@dataclass
class OrderResult:
    broker_order_id: str
    status: str            # filled | partially_filled | open | rejected | failed
    filled_qty: int
    avg_price: Optional[float]
    message: str = ""


class Broker(ABC):
    name: str

    @abstractmethod
    def place_order(self, *, symbol: str, side: str, quantity: int, order_type: str,
                    price: Optional[float], idempotency_key: str) -> OrderResult: ...

    @abstractmethod
    def cancel_order(self, broker_order_id: str) -> bool: ...
