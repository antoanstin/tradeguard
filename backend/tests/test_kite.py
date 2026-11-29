"""Zerodha Kite adapter tests against a simulated Kite API (no network, no real account)."""
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet

from app.brokers import manager as mgr_mod
from app.brokers.base import BrokerError
from app.brokers.kite import IST, KiteBroker, KiteClient, TokenExpired, checksum, order_tag, token_expiry
from app.brokers.manager import BrokerManager, live_checklist
from app.engine import Engine

KEY, SECRET = "testkey", "testsecret"


class FakeKite:
    def __init__(self):
        self.orders = []
        self.place_calls = 0
        self.mode = "fill"           # fill | timeout_after_place | timeout_before_place | reject | error500_after_place
        self.rate_limit_next = 0
        self.valid_tokens = set()

    def handler(self, req: httpx.Request) -> httpx.Response:
        path, method = req.url.path, req.method
        assert req.headers.get("X-Kite-Version") == "3"
        if path == "/session/token" and method == "POST":
            f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            if f["checksum"] != hashlib.sha256((KEY + f["request_token"] + SECRET).encode()).hexdigest():
                return httpx.Response(403, json={"status": "error", "error_type": "TokenException", "message": "Invalid checksum"})
            self.valid_tokens.add("acc123")
            return httpx.Response(200, json={"status": "success", "data": {"access_token": "acc123", "user_id": "AB1234",
                                                                             "user_name": "Test User"}})
        if path == "/session/token" and method == "DELETE":
            self.valid_tokens.discard("acc123")
            return httpx.Response(200, json={"status": "success", "data": True})
        auth = req.headers.get("Authorization", "")
        if not auth.startswith(f"token {KEY}:") or auth.split(":", 1)[1] not in self.valid_tokens:
            return httpx.Response(403, json={"status": "error", "error_type": "TokenException", "message": "Session expired"})
        if self.rate_limit_next and method == "GET":
            self.rate_limit_next -= 1
            return httpx.Response(429, json={"status": "error", "error_type": "NetworkException", "message": "Too many requests"})
        if path == "/orders/regular" and method == "POST":
            self.place_calls += 1
            f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            if self.mode == "reject":
                return httpx.Response(400, json={"status": "error", "error_type": "InputException", "message": "Insufficient margin"})
            if self.mode == "timeout_before_place":
                raise httpx.ReadTimeout("timeout", request=req)
            oid = str(1000 + len(self.orders))
            self.orders.append({"order_id": oid, "status": "COMPLETE", "filled_quantity": int(f["quantity"]),
                                "average_price": 101.5, "tag": f.get("tag"), "params": f, "tradingsymbol": f["tradingsymbol"]})
            if self.mode == "timeout_after_place":
                raise httpx.ReadTimeout("timeout", request=req)
            if self.mode == "error500_after_place":
                return httpx.Response(502, json={"status": "error", "error_type": "NetworkException", "message": "OMS down"})
            return httpx.Response(200, json={"status": "success", "data": {"order_id": oid}})
        if path == "/orders" and method == "GET":
            return httpx.Response(200, json={"status": "success", "data": self.orders})
        if path.startswith("/orders/") and method == "GET":
            oid = path.rsplit("/", 1)[1]
            o = next(o for o in self.orders if o["order_id"] == oid)
            return httpx.Response(200, json={"status": "success", "data": [{**o, "status": "OPEN", "filled_quantity": 0}, o]})
        if path == "/user/profile":
            return httpx.Response(200, json={"status": "success", "data": {"user_id": "AB1234", "user_name": "Test User", "broker": "ZERODHA"}})
        if path == "/user/margins/equity":
            return httpx.Response(200, json={"status": "success", "data": {"net": 50000.0, "available": {"cash": 50000.0, "live_balance": 49000.0}, "utilised": {"debits": 1000.0}}})
        if path == "/portfolio/positions":
            return httpx.Response(200, json={"status": "success", "data": {"net": [], "day": []}})
        return httpx.Response(404, json={"status": "error", "error_type": "GeneralException", "message": "not found"})


@pytest.fixture
def kite():
    return FakeKite()


def client(kite, token="acc123"):
    kite.valid_tokens.add(token)
    return KiteClient(KEY, SECRET, access_token=token, transport=httpx.MockTransport(kite.handler),
                      min_interval=0, sleep=lambda s: None)


def broker(kite):
    return KiteBroker(client(kite), poll_seconds=0, sleep=lambda s: None)


@pytest.fixture
def manager(kite, tmp_path, monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", KEY)
    monkeypatch.setenv("KITE_API_SECRET", SECRET)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    env = tmp_path / ".env"
    env.write_text("")
    m = BrokerManager(transport=httpx.MockTransport(kite.handler), store=False, local_file=str(tmp_path / "b.json"),
                      env_path=str(env))
    m.client.min_interval = 0
    m.client.sleep = lambda s: None
    return m


# ---------------- pure helpers ----------------
def test_checksum_and_tag():
    assert checksum("a", "b", "c") == hashlib.sha256(b"abc").hexdigest()
    t = order_tag("sig-abc123")
    assert t == order_tag("sig-abc123") and t != order_tag("sig-abc124")
    assert len(t) == 20 and t.isalnum()


def test_token_expires_at_6am_ist():
    after = datetime(2026, 11, 30, 10, 0, tzinfo=IST)
    assert token_expiry(after) == datetime(2026, 12, 1, 6, 0, tzinfo=IST)
    before = datetime(2026, 11, 30, 3, 0, tzinfo=IST)
    assert token_expiry(before) == datetime(2026, 11, 30, 6, 0, tzinfo=IST)


# ---------------- login ----------------
def test_login_flow_with_state_and_encrypted_token(manager, kite, tmp_path):
    url = manager.login_url()
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://kite.zerodha.com/connect/login") and q["api_key"] == [KEY] and q["v"] == ["3"]
    state = parse_qs(q["redirect_params"][0])["state"][0]
    with pytest.raises(ValueError):
        manager.handle_callback("req1", "forged-state")            # CSRF: unknown state refused
    who = manager.handle_callback("req1", state)
    assert who["user_id"] == "AB1234" and manager.connected
    with pytest.raises(ValueError):
        manager.handle_callback("req1", state)                     # state is single-use
    saved = (tmp_path / "b.json").read_text()
    assert "acc123" not in saved                                   # token encrypted at rest
    assert "acc123" not in json.dumps(manager.status())            # never exposed to the UI
    assert oct(os.stat(tmp_path / "b.json").st_mode)[-3:] == "600"


def test_session_restored_after_restart(manager, kite, tmp_path):
    manager.handle_callback("req1", parse_qs(parse_qs(urlparse(manager.login_url()).query)["redirect_params"][0])["state"][0])
    again = BrokerManager(transport=httpx.MockTransport(kite.handler), store=False, local_file=str(tmp_path / "b.json"),
                          env_path=str(tmp_path / ".env"))
    assert again.connected and again.client.access_token == "acc123"
    assert again.account()["funds"]["live_balance"] == 49000.0


def test_expired_session_marks_disconnected(manager, kite):
    manager.handle_callback("req1", parse_qs(parse_qs(urlparse(manager.login_url()).query)["redirect_params"][0])["state"][0])
    kite.valid_tokens.clear()                                      # e.g. 6 AM expiry or logout elsewhere
    with pytest.raises(ValueError, match="log in again"):
        manager.account()
    assert not manager.connected


def test_missing_credentials_means_not_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("KITE_API_KEY", "")
    monkeypatch.setenv("KITE_API_SECRET", "")
    m = BrokerManager(store=False, local_file=str(tmp_path / "b.json"))
    assert not m.configured and not m.connected
    with pytest.raises(ValueError, match="KITE_API_KEY"):
        m.login_url()


# ---------------- orders ----------------
def test_market_order_is_protected_intraday_and_tagged(kite):
    r = broker(kite).place_order(symbol="INFY", side="BUY", quantity=5, order_type="MARKET", price=None,
                                 idempotency_key="sig-1")
    assert r.status == "filled" and r.filled_qty == 5 and r.avg_price == 101.5
    p = kite.orders[0]["params"]
    assert p["market_protection"] == "-1" and p["product"] == "MIS" and p["exchange"] == "NSE"
    assert p["tag"] == order_tag("sig-1")


def test_same_order_is_never_placed_twice(kite):
    b = broker(kite)
    b.place_order(symbol="INFY", side="BUY", quantity=5, order_type="MARKET", price=None, idempotency_key="sig-1")
    b.place_order(symbol="INFY", side="BUY", quantity=5, order_type="MARKET", price=None, idempotency_key="sig-1")
    assert kite.place_calls == 1 and len(kite.orders) == 1


def test_lost_response_is_reconciled_not_resent(kite):
    kite.mode = "timeout_after_place"                              # order reached Kite, reply was lost
    r = broker(kite).place_order(symbol="INFY", side="BUY", quantity=5, order_type="MARKET", price=None,
                                 idempotency_key="sig-2")
    assert r.status == "filled" and kite.place_calls == 1 and len(kite.orders) == 1


def test_broker_5xx_after_placing_is_reconciled(kite):
    kite.mode = "error500_after_place"
    r = broker(kite).place_order(symbol="INFY", side="SELL", quantity=3, order_type="MARKET", price=None,
                                 idempotency_key="sig-3")
    assert r.status == "filled" and kite.place_calls == 1


def test_unknown_outcome_raises_and_does_not_retry(kite):
    kite.mode = "timeout_before_place"                             # nothing reached the order book
    with pytest.raises(BrokerError, match="NOT re-sent"):
        broker(kite).place_order(symbol="INFY", side="BUY", quantity=5, order_type="MARKET", price=None,
                                 idempotency_key="sig-4")
    assert kite.place_calls == 1 and kite.orders == []


def test_rejection_is_reported_not_retried(kite):
    kite.mode = "reject"
    r = broker(kite).place_order(symbol="INFY", side="BUY", quantity=5, order_type="MARKET", price=None,
                                 idempotency_key="sig-5")
    assert r.status == "rejected" and "Insufficient margin" in r.message and kite.place_calls == 1


def test_stop_loss_lives_at_the_broker(kite):
    broker(kite).place_stop(symbol="INFY", side="SELL", quantity=5, trigger=98.4, idempotency_key="stop-1")
    p = kite.orders[0]["params"]
    assert p["order_type"] == "SL-M" and p["trigger_price"] == "98.40" and p["transaction_type"] == "SELL"


def test_rate_limited_reads_are_retried(kite):
    kite.rate_limit_next = 2
    assert client(kite).profile()["user_id"] == "AB1234"


def test_expired_token_raises_token_expired(kite):
    c = client(kite, token="old")
    kite.valid_tokens.clear()
    with pytest.raises(TokenExpired):
        c.orders()
    assert c.access_token is None


# ---------------- live gate ----------------
def test_live_trading_stays_locked(manager):
    e = Engine(seed=3)
    gate = live_checklist(e, manager)
    assert gate["allowed"] is False
    assert gate["checks"]["Live order placement is built (Phase 8: you approve every order)"] is True
    assert gate["checks"]["Strategy validated by walk-forward test on real data"] is False
    manager.set_checklist(True, True)                              # user confirmations alone never unlock it
    assert live_checklist(e, manager)["allowed"] is False
