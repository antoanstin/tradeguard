"""Simulated broker. Fills market orders at last price plus slippage. No real money."""
import itertools
from typing import Dict, Optional

from .base import Broker, BrokerError, OrderResult

SLIPPAGE_PCT = 0.0005  # 0.05% adverse slippage on every fill


class PaperBroker(Broker):
    name = "paper"

    def __init__(self, market):
        self.market = market
        self._ids = itertools.count(1)
        self._by_key: Dict[str, OrderResult] = {}
        self.fail_next = False  # test hook: simulate an API failure

    def place_order(self, *, symbol: str, side: str, quantity: int, order_type: str,
                    price: Optional[float], idempotency_key: str) -> OrderResult:
        if idempotency_key in self._by_key:  # broker-side dedupe, like a real tag/reference
            return self._by_key[idempotency_key]
        if self.fail_next:
            self.fail_next = False
            raise BrokerError("Simulated broker API timeout")
        if not self.market.data_health()["ok"] and order_type == "MARKET" and not idempotency_key.startswith("exit-"):
            return OrderResult(f"P{next(self._ids)}", "rejected", 0, None, "No reliable price")
        ltp = self.market.ltp(symbol)
        fill = ltp * (1 + SLIPPAGE_PCT) if side == "BUY" else ltp * (1 - SLIPPAGE_PCT)
        if order_type == "LIMIT" and price is not None:
            if (side == "BUY" and fill > price) or (side == "SELL" and fill < price):
                res = OrderResult(f"P{next(self._ids)}", "open", 0, None, "Limit not reached")
                self._by_key[idempotency_key] = res
                return res
        res = OrderResult(f"P{next(self._ids)}", "filled", quantity, round(fill, 2), "Simulated fill")
        self._by_key[idempotency_key] = res
        return res

    def fill_at(self, *, symbol: str, side: str, quantity: int, price: float, idempotency_key: str) -> OrderResult:
        """Exit fills at a specific trigger price (stop/target) with slippage."""
        if idempotency_key in self._by_key:
            return self._by_key[idempotency_key]
        fill = price * (1 + SLIPPAGE_PCT) if side == "BUY" else price * (1 - SLIPPAGE_PCT)
        res = OrderResult(f"P{next(self._ids)}", "filled", quantity, round(fill, 2), "Simulated fill")
        self._by_key[idempotency_key] = res
        return res

    def cancel_order(self, broker_order_id: str) -> bool:
        return True
