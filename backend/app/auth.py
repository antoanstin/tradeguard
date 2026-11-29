"""Login protection for the API (Supabase Auth, single owner).

* Every /api request needs `Authorization: Bearer <Supabase access token>` from a user whose
  email is in ALLOWED_EMAILS (backend/.env). Tokens are verified by asking Supabase Auth
  (GET /auth/v1/user); results are cached briefly so polling stays fast.
* Fail closed: if ALLOWED_EMAILS or Supabase settings are missing, protected endpoints refuse.
* Public endpoints: auth status, first-time setup, and Zerodha's login redirect (which is
  protected by its own single-use state code).
* First-time setup creates the owner account with the password the user types in the app.
  It only works from this computer (localhost), only for an allowed email, and only once.
  The password goes straight to Supabase and is never stored or logged here.
"""
import hashlib
import os
import threading
import time
from typing import Dict, Optional, Set, Tuple

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

PUBLIC_PATHS = {"/api/health", "/api/auth/status", "/api/auth/setup", "/api/broker/zerodha/callback"}
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
CACHE_SECONDS = 60
MIN_PASSWORD = 10


def setup_enabled() -> bool:
    """First-time owner setup. Always off on Railway (behind its proxy "this computer" can't be
    verified) or when ALLOW_OWNER_SETUP=false. Create your login locally before deploying."""
    if os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_ENVIRONMENT_NAME") or os.getenv("RAILWAY_PROJECT_ID"):
        return False
    return os.getenv("ALLOW_OWNER_SETUP", "").strip().lower() not in ("0", "false", "no", "off")


def allowed_emails() -> Set[str]:
    return {e.strip().lower() for e in os.getenv("ALLOWED_EMAILS", "").split(",") if e.strip()}


class AuthService:
    def __init__(self, url: Optional[str] = None, key: Optional[str] = None,
                 transport: Optional[httpx.BaseTransport] = None):
        self.url = (url if url is not None else os.getenv("SUPABASE_URL", "")).rstrip("/")
        self.key = key if key is not None else os.getenv("SUPABASE_SECRET_KEY", "")
        self.http = httpx.Client(timeout=10, transport=transport)
        self._cache: Dict[str, Tuple[float, Optional[str]]] = {}
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.url and self.key and allowed_emails())

    def _headers(self, bearer: Optional[str] = None) -> Dict[str, str]:
        h = {"apikey": self.key}
        if bearer:
            h["Authorization"] = f"Bearer {bearer}"
        elif self.key.startswith("eyJ"):
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def email_for_token(self, token: str) -> Optional[str]:
        """Returns the token's email if Supabase says it's valid, else None."""
        k = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        with self._lock:
            hit = self._cache.get(k)
            if hit and hit[0] > now:
                return hit[1]
        try:
            r = self.http.get(f"{self.url}/auth/v1/user", headers=self._headers(token))
            email = (r.json().get("email") or "").lower() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None  # don't cache network failures
        with self._lock:
            if len(self._cache) > 500:
                self._cache.clear()
            self._cache[k] = (now + (CACHE_SECONDS if email else 10), email)
        return email

    def check(self, auth_header: Optional[str]) -> Tuple[int, str, Optional[str]]:
        """(status, message, email). 200 = allowed."""
        if not self.configured:
            return 503, "Login is not configured: set ALLOWED_EMAILS and Supabase keys in backend/.env", None
        if not auth_header or not auth_header.lower().startswith("bearer "):
            return 401, "Please log in", None
        email = self.email_for_token(auth_header.split(" ", 1)[1].strip())
        if not email:
            return 401, "Session expired or invalid. Please log in again.", None
        if email not in allowed_emails():
            return 403, "This account is not allowed to use TradeGuard", None
        return 200, "ok", email

    def create_owner(self, email: str, password: str, client_host: str) -> Dict:
        email = email.strip().lower()
        if not setup_enabled():
            raise PermissionError("First-time setup is disabled on this server. Create your login on your own computer.")
        if client_host not in LOCAL_HOSTS:
            raise PermissionError("First-time setup only works from the computer running the backend")
        if email not in allowed_emails():
            raise PermissionError("That email is not in ALLOWED_EMAILS")
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"Use a password of at least {MIN_PASSWORD} characters")
        r = self.http.post(f"{self.url}/auth/v1/admin/users", headers=self._headers(),
                           json={"email": email, "password": password, "email_confirm": True})
        if r.status_code in (200, 201):
            return {"created": True, "email": email}
        try:
            msg = r.json().get("msg") or r.json().get("message") or r.text
        except ValueError:
            msg = r.text
        if r.status_code == 422 or "already" in str(msg).lower():
            raise FileExistsError("An account with this email already exists. Log in instead.")
        raise RuntimeError(f"Supabase refused to create the account ({r.status_code}): {str(msg)[:200]}")


class AuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, service: AuthService):
        super().__init__(app)
        self.service = service

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if request.method == "OPTIONS" or not path.startswith("/api/") or path in PUBLIC_PATHS:
            return await call_next(request)
        status, msg, email = await run_in_threadpool(self.service.check, request.headers.get("authorization"))
        if status != 200:
            return JSONResponse({"detail": msg}, status_code=status)
        request.state.user_email = email
        return await call_next(request)
