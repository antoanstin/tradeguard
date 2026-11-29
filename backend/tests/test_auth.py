import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.auth import AuthMiddleware, AuthService

OWNER = "owner@example.com"


class FakeAuth:
    def __init__(self):
        self.tokens = {"good": OWNER, "intruder": "someone@else.com"}
        self.user_calls = 0
        self.created = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/auth/v1/user":
            self.user_calls += 1
            tok = req.headers.get("authorization", "").split(" ", 1)[-1]
            if tok in self.tokens:
                return httpx.Response(200, json={"email": self.tokens[tok]})
            return httpx.Response(401, json={"msg": "invalid JWT"})
        if req.url.path == "/auth/v1/admin/users":
            body = json.loads(req.content)
            assert req.headers["apikey"] == "sb_secret_x"
            if body["email"] in self.created:
                return httpx.Response(422, json={"msg": "A user with this email address has already been registered"})
            self.created.append(body["email"])
            assert body["email_confirm"] is True
            return httpx.Response(200, json={"id": "u1", "email": body["email"]})
        return httpx.Response(404)


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", f"{OWNER.upper()}, ")
    fake = FakeAuth()
    svc = AuthService("https://x.supabase.co", "sb_secret_x", transport=httpx.MockTransport(fake.handler))
    app = FastAPI()
    app.add_middleware(AuthMiddleware, service=svc)
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000"], allow_methods=["*"], allow_headers=["*"])

    @app.get("/api/secret")
    def secret():
        return {"ok": True}

    @app.get("/api/auth/status")
    def status():
        return {"public": True}

    @app.get("/api/broker/zerodha/callback")
    def callback():
        return {"public": True}

    return fake, svc, TestClient(app)


def test_requests_without_login_are_refused(setup):
    _, _, c = setup
    assert c.get("/api/secret").status_code == 401
    assert c.get("/api/secret", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_owner_gets_in_and_others_are_forbidden(setup):
    _, _, c = setup
    assert c.get("/api/secret", headers={"Authorization": "Bearer good"}).json() == {"ok": True}
    assert c.get("/api/secret", headers={"Authorization": "Bearer intruder"}).status_code == 403


def test_public_endpoints_and_preflight(setup):
    _, _, c = setup
    assert c.get("/api/auth/status").status_code == 200
    assert c.get("/api/broker/zerodha/callback").status_code == 200       # protected by its own state code
    pre = c.options("/api/secret", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"})
    assert pre.status_code == 200


def test_refusals_still_carry_cors_headers(setup):
    _, _, c = setup
    r = c.get("/api/secret", headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 401 and r.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_token_checks_are_cached(setup):
    fake, _, c = setup
    for _ in range(5):
        c.get("/api/secret", headers={"Authorization": "Bearer good"})
    assert fake.user_calls == 1


def test_fails_closed_without_allowed_emails(setup, monkeypatch):
    _, _, c = setup
    monkeypatch.setenv("ALLOWED_EMAILS", "")
    r = c.get("/api/secret", headers={"Authorization": "Bearer good"})
    assert r.status_code == 503 and "ALLOWED_EMAILS" in r.json()["detail"]


def test_owner_setup_rules(setup):
    fake, svc, _ = setup
    with pytest.raises(PermissionError):
        svc.create_owner(OWNER, "a-long-password", "203.0.113.9")        # not from this computer
    with pytest.raises(PermissionError):
        svc.create_owner("someone@else.com", "a-long-password", "127.0.0.1")
    with pytest.raises(ValueError):
        svc.create_owner(OWNER, "short", "127.0.0.1")
    assert svc.create_owner(f"  {OWNER.upper()} ", "a-long-password", "127.0.0.1")["created"]
    assert fake.created == [OWNER]
    with pytest.raises(FileExistsError):
        svc.create_owner(OWNER, "a-long-password", "127.0.0.1")         # only once


def test_setup_is_disabled_on_railway_and_by_setting(setup, monkeypatch):
    from app.auth import setup_enabled
    _, svc, c = setup
    assert setup_enabled()
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    assert not setup_enabled()
    with pytest.raises(PermissionError, match="disabled"):
        svc.create_owner(OWNER, "a-long-password", "127.0.0.1")
    monkeypatch.delenv("RAILWAY_ENVIRONMENT")
    monkeypatch.setenv("ALLOW_OWNER_SETUP", "false")
    assert not setup_enabled()


def test_health_is_public(setup):
    from app.auth import PUBLIC_PATHS
    assert "/api/health" in PUBLIC_PATHS
