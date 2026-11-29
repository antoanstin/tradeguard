"""Supabase persistence (PostgREST + Storage over HTTPS).

- Uses the project's SECRET key from backend/.env (SUPABASE_URL, SUPABASE_SECRET_KEY).
  The key stays on the server; the browser never talks to Supabase directly.
- Writes go through a background queue so trading never waits on the network.
  Failed writes are retried with backoff; persistent failures are counted and shown in the UI.
- If no key is configured, the app runs exactly as before (local files only).
"""
import json
import logging
import os
import queue
import threading
import time
from typing import Any, Dict, List, Optional

import httpx

log = logging.getLogger("tradeguard.store")
BUCKET = "ml-models"
BATCH = 500
ENV_PATH = os.path.join(os.path.dirname(__file__), "..", ".env")


def load_env(path: str = ENV_PATH) -> None:
    """Minimal .env loader (KEY=VALUE lines). Real environment variables win."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _jsonable(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str))


class SupabaseStore:
    def __init__(self, url: str, key: str, transport: Optional[httpx.BaseTransport] = None, start_worker: bool = True):
        if key.startswith("sb_publishable_"):
            raise ValueError("That is the publishable key. The backend needs the SECRET key "
                             "(Project Settings → API Keys → Secret keys).")
        headers = {"apikey": key}
        if key.startswith("eyJ"):  # legacy service_role JWT
            headers["Authorization"] = f"Bearer {key}"
        self.url = url.rstrip("/")
        self.http = httpx.Client(base_url=self.url, headers=headers, timeout=20, transport=transport)
        self.q: "queue.Queue[Dict]" = queue.Queue()
        self.stats = {"written": 0, "failed": 0, "last_error": None, "last_ok_at": None}
        self._stop = False
        self._busy = threading.Event()
        if start_worker:
            threading.Thread(target=self._worker, daemon=True).start()

    # ---------------- writes (queued) ----------------
    def upsert(self, table: str, rows, on_conflict: Optional[str] = None, ignore_duplicates: bool = False) -> None:
        rows = rows if isinstance(rows, list) else [rows]
        if rows:
            self.q.put({"op": "upsert", "table": table, "rows": _jsonable(rows), "on_conflict": on_conflict,
                        "ignore": ignore_duplicates})

    def insert(self, table: str, rows) -> None:
        rows = rows if isinstance(rows, list) else [rows]
        if rows:
            self.q.put({"op": "insert", "table": table, "rows": _jsonable(rows)})

    def upload(self, path: str, data: bytes) -> None:
        self.q.put({"op": "upload", "path": path, "data": data})

    def _worker(self):
        while not self._stop:
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            self._busy.set()
            # coalesce consecutive writes to the same table into one request
            batch = [item]
            while item["op"] != "upload" and len(batch) < 50:
                try:
                    nxt = self.q.get_nowait()
                except queue.Empty:
                    break
                if nxt["op"] == item["op"] and nxt.get("table") == item.get("table") and \
                        nxt.get("on_conflict") == item.get("on_conflict") and nxt.get("ignore") == item.get("ignore"):
                    batch.append(nxt)
                else:
                    self._process([item] if len(batch) == 1 else self._merge(batch))
                    batch, item = [nxt], nxt
            self._process(self._merge(batch) if len(batch) > 1 else batch)
            self._busy.clear()

    @staticmethod
    def _merge(batch: List[Dict]) -> List[Dict]:
        first = dict(batch[0])
        first["rows"] = [r for b in batch for r in b["rows"]]
        return [first]

    def _process(self, items: List[Dict]):
        for item in items:
            if item["op"] == "upload":
                self._attempt(lambda: self._do_upload(item["path"], item["data"]), f"upload {item['path']}")
                continue
            rows = item["rows"]
            if item["op"] == "upsert" and item.get("on_conflict"):
                rows = self._dedupe(rows, item["on_conflict"].split(","))
            # PostgREST takes the column list from the first object, so rows with different
            # keys must go in separate requests (otherwise missing keys would be written as NULL).
            groups: Dict[tuple, List[Dict]] = {}
            for r in rows:
                groups.setdefault(tuple(sorted(r)), []).append(r)
            for same in groups.values():
                for i in range(0, len(same), BATCH):
                    chunk = same[i:i + BATCH]
                    self._attempt(lambda c=chunk: self._do_write(item, c), f"{item['op']} {item['table']}")

    @staticmethod
    def _dedupe(rows: List[Dict], keys: List[str]) -> List[Dict]:
        """PostgREST rejects an upsert that touches the same key twice. Merge repeated rows
        (later values win), which matches applying the upserts one after another."""
        seen: Dict[tuple, Dict] = {}
        for r in rows:
            k = tuple(r.get(x) for x in keys)
            seen[k] = {**seen.get(k, {}), **r}
        return list(seen.values())

    def _attempt(self, fn, what: str, tries: int = 4):
        delay = 1.0
        for n in range(tries):
            try:
                fn()
                self.stats["written"] += 1
                self.stats["last_ok_at"] = time.time()
                return
            except Exception as e:  # network or HTTP error
                msg = f"{what}: {e}"
                if isinstance(e, httpx.HTTPStatusError):
                    msg = f"{what}: HTTP {e.response.status_code} {e.response.text[:200]}"
                    if 400 <= e.response.status_code < 500 and e.response.status_code not in (408, 429):
                        tries = 0  # client errors won't fix themselves
                self.stats["last_error"] = msg
                log.warning(msg)
                if n + 1 >= tries:
                    break
                time.sleep(delay)
                delay *= 2
        self.stats["failed"] += 1

    def _do_write(self, item: Dict, rows: List[Dict]):
        params, prefer = {}, ["return=minimal"]
        if item["op"] == "upsert":
            prefer.append("resolution=ignore-duplicates" if item.get("ignore") else "resolution=merge-duplicates")
            if item.get("on_conflict"):
                params["on_conflict"] = item["on_conflict"]
        r = self.http.post(f"/rest/v1/{item['table']}", params=params, json=rows, headers={"Prefer": ",".join(prefer)})
        r.raise_for_status()

    def _do_upload(self, path: str, data: bytes):
        r = self.http.post(f"/storage/v1/object/{BUCKET}/{path}", content=data,
                           headers={"Content-Type": "application/octet-stream", "x-upsert": "true"})
        r.raise_for_status()

    def write_now(self, table: str, rows: List[Dict], on_conflict: Optional[str] = None,
                  ignore_duplicates: bool = False) -> bool:
        """Synchronous write (for background sync jobs that must know it succeeded)."""
        before = self.stats["failed"]
        item = {"op": "upsert", "table": table, "on_conflict": on_conflict, "ignore": ignore_duplicates}
        rows = _jsonable(rows)
        if on_conflict:
            rows = self._dedupe(rows, on_conflict.split(","))
        groups: Dict[tuple, List[Dict]] = {}
        for r in rows:
            groups.setdefault(tuple(sorted(r)), []).append(r)
        for same in groups.values():
            for i in range(0, len(same), BATCH):
                self._attempt(lambda c=same[i:i + BATCH]: self._do_write(item, c), f"sync {table}")
        return self.stats["failed"] == before

    # ---------------- reads (synchronous) ----------------
    def select(self, table: str, params: Optional[Dict[str, str]] = None, limit: Optional[int] = None) -> List[Dict]:
        out: List[Dict] = []
        page = 1000
        offset = 0
        while True:
            p = {"select": "*", **(params or {}), "offset": str(offset), "limit": str(page if limit is None else min(page, limit - len(out)))}
            r = self.http.get(f"/rest/v1/{table}", params=p)
            r.raise_for_status()
            rows = r.json()
            out += rows
            if len(rows) < page or (limit is not None and len(out) >= limit):
                return out
            offset += page

    def download(self, path: str) -> Optional[bytes]:
        r = self.http.get(f"/storage/v1/object/{BUCKET}/{path}")
        if r.status_code == 404 or r.status_code == 400:
            return None
        r.raise_for_status()
        return r.content

    def ping(self) -> Dict:
        try:
            r = self.http.get("/rest/v1/app_state", params={"select": "key", "limit": "1"})
            r.raise_for_status()
            return {"ok": True}
        except Exception as e:
            msg = f"HTTP {e.response.status_code} {e.response.text[:160]}" if isinstance(e, httpx.HTTPStatusError) else str(e)
            return {"ok": False, "error": msg}

    def flush(self, timeout: float = 30) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.q.empty() and not self._busy.is_set():
                return True
            time.sleep(0.05)
        return False

    def status(self) -> Dict:
        return {"configured": True, "url": self.url, "pending": self.q.qsize(), **self.stats}


_store: Optional[SupabaseStore] = None
_store_error: Optional[str] = None


def get_store() -> Optional[SupabaseStore]:
    return _store


def init_store() -> Optional[SupabaseStore]:
    """Create the global store from env. Returns None (local-only mode) if not configured."""
    global _store, _store_error
    load_env()
    url, key = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_SECRET_KEY", "")
    if not url or not key:
        _store_error = "Not configured: add SUPABASE_SECRET_KEY to backend/.env"
        return None
    try:
        _store = SupabaseStore(url, key)
        _store_error = None
    except ValueError as e:
        _store_error = str(e)
        _store = None
    return _store


def store_status() -> Dict:
    if _store is None:
        return {"configured": False, "error": _store_error or "Not configured"}
    return _store.status()
