"""Persistence tests against a small in-memory fake of Supabase's REST + Storage APIs."""
import json
from collections import defaultdict
from urllib.parse import parse_qs

import httpx
import pytest

from app import store as store_mod
from app.engine import Engine
from app.models import TradingConfig
from app.persistence import restore_engine
from app.store import SupabaseStore

PK = {"app_state": ["key"], "paper_runs": ["id"], "paper_orders": ["id"], "paper_trades": ["id"],
      "paper_daily": ["run_id", "trade_date"], "audit_log": [], "backtest_results": ["id"], "ml_models": ["id"],
      "candles": ["symbol", "interval", "ts"]}


class FakeSupabase:
    def __init__(self):
        self.tables = defaultdict(list)
        self.files = {}
        self.requests = []
        self.fail_next = 0
        self.seq = 0

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.fail_next:
            self.fail_next -= 1
            return httpx.Response(503, text="temporarily unavailable")
        path = req.url.path
        q = {k: v[0] for k, v in parse_qs(req.url.query.decode()).items()}
        if path.startswith("/storage/v1/object/ml-models/"):
            name = path.rsplit("/", 1)[1]
            if req.method == "POST":
                self.files[name] = req.content
                return httpx.Response(200, json={})
            return httpx.Response(200, content=self.files[name]) if name in self.files else httpx.Response(404)
        table = path.rsplit("/", 1)[1]
        if req.method == "POST":
            rows = json.loads(req.content)
            if table == "app_state" and any(r.get("value") is None for r in rows):
                return httpx.Response(400, text='null value in column "value" violates not-null constraint')
            keys = set(rows[0])
            assert all(set(r) == keys for r in rows), "mixed column sets in one request"
            prefer = req.headers.get("Prefer", "")
            conflict = q.get("on_conflict", "").split(",") if q.get("on_conflict") else PK[table]
            for r in rows:
                if table == "audit_log":
                    self.seq += 1
                    r = {"id": self.seq, **r}
                existing = next((e for e in self.tables[table] if conflict and all(e.get(k) == r.get(k) for k in conflict)), None)
                if existing is not None:
                    if "ignore-duplicates" in prefer:
                        continue
                    if "merge-duplicates" not in prefer:
                        return httpx.Response(409, text="duplicate key")
                    existing.update(r)
                else:
                    self.tables[table].append(dict(r))
            return httpx.Response(201)
        rows = list(self.tables[table])
        for k, v in q.items():
            if v.startswith("eq."):
                rows = [r for r in rows if str(r.get(k)) == v[3:]]
        if "order" in q:
            col, _, d = q["order"].partition(".")
            rows.sort(key=lambda r: str(r.get(col)), reverse=d == "desc")
        off, lim = int(q.get("offset", 0)), int(q.get("limit", 1000))
        rows = rows[off:off + lim]
        if q.get("select", "*") != "*":
            cols = q["select"].split(",")
            rows = [{c: r.get(c) for c in cols} for r in rows]
        return httpx.Response(200, json=rows)


@pytest.fixture
def fake():
    return FakeSupabase()


def make_store(fake) -> SupabaseStore:
    return SupabaseStore("https://x.supabase.co", "sb_secret_test", transport=httpx.MockTransport(fake.handler))


CFG = TradingConfig(capital=100_000, max_daily_loss=2_000, max_loss_per_trade=500,
                    daily_profit_target=1_000, capital_per_trade_pct=20)


def test_publishable_key_is_refused():
    with pytest.raises(ValueError, match="SECRET"):
        SupabaseStore("https://x.supabase.co", "sb_publishable_abc")


def test_secret_key_sent_only_as_apikey(fake):
    st = make_store(fake)
    st.upsert("app_state", {"key": "k", "value": 1}, on_conflict="key")
    assert st.flush()
    r = fake.requests[-1]
    assert r.headers["apikey"] == "sb_secret_test" and "authorization" not in r.headers
    assert "merge-duplicates" in r.headers["Prefer"]


def test_rows_with_different_columns_are_not_mixed(fake):
    st = make_store(fake)
    st.upsert("paper_runs", {"id": "r1", "data_source": "demo", "config": {"a": 1}}, on_conflict="id")
    st.upsert("paper_runs", {"id": "r1", "data_source": "demo", "last_session": "2026-11-27"}, on_conflict="id")
    assert st.flush() and st.stats["failed"] == 0
    row = fake.tables["paper_runs"][0]
    assert row["config"] == {"a": 1} and row["last_session"] == "2026-11-27"  # nothing nulled out


def test_transient_errors_are_retried_and_client_errors_are_not(fake, monkeypatch):
    monkeypatch.setattr(store_mod.time, "sleep", lambda s: None)
    st = make_store(fake)
    fake.fail_next = 2
    st.insert("audit_log", {"actor": "t", "event": "e", "details": {}})
    assert st.flush() and st.stats["failed"] == 0 and len(fake.tables["audit_log"]) == 1
    fake_handler = fake.handler
    calls = []
    def bad(req):
        calls.append(req)
        return httpx.Response(400, text="bad column")
    st.http._transport = httpx.MockTransport(bad)
    st.insert("audit_log", {"actor": "t", "event": "e2", "details": {}})
    assert st.flush()
    assert len(calls) == 1 and st.stats["failed"] >= 1 and "HTTP 400" in st.stats["last_error"]
    st.http._transport = httpx.MockTransport(fake_handler)


def test_engine_history_persists_and_restores(fake):
    st = make_store(fake)
    e = Engine(seed=3)
    e.store = st
    e.new_run()
    e.set_config(CFG)
    e.simulate_days(3)
    assert st.flush() and st.stats["failed"] == 0
    assert len(fake.tables["paper_trades"]) == len(e.trades) > 0
    assert len(fake.tables["paper_daily"]) == len(e.daily)
    assert fake.tables["audit_log"] and {r["key"] for r in fake.tables["app_state"]} >= {"config", "active_run"}
    assert fake.tables["paper_runs"][0]["last_session"] == e.daily[-1]["date"]

    fresh = Engine(seed=3)                       # simulates a backend restart
    rep = restore_engine(fresh, make_store(fake))
    assert rep["config"] and rep["run"] == e.run_id
    assert fresh.cfg == CFG
    assert [t.id for t in fresh.trades] == [t.id for t in e.trades]
    assert [d["realized_pnl"] for d in fresh.daily] == [d["realized_pnl"] for d in e.daily]
    assert {o.idempotency_key for o in e.orders} <= fresh.risk.seen_keys  # duplicate protection survives restart


def test_switching_data_source_starts_a_new_run(fake):
    from app.data.demo import DemoMarket
    st = make_store(fake)
    e = Engine(seed=3)
    e.store = st
    first = e.new_run()
    e.set_config(CFG)
    e.set_market(DemoMarket(seed=4))
    assert st.flush() and st.stats["failed"] == 0
    assert e.run_id != first
    runs = {r["id"]: r for r in fake.tables["paper_runs"]}
    assert runs[first].get("ended_at") and e.run_id in runs
    active = next(r for r in fake.tables["app_state"] if r["key"] == "active_run")
    assert active["value"]["run_id"] == e.run_id


def test_backtest_engines_never_persist(fake, monkeypatch):
    st = make_store(fake)
    monkeypatch.setattr(store_mod, "_store", st)
    e = Engine(seed=3)
    e.set_config(CFG)
    e.simulate_days(1)  # an engine without .store (like every backtest engine)
    assert st.flush()
    assert not fake.tables["paper_trades"] and not fake.tables["audit_log"]


@pytest.mark.parametrize("raw,us", [("2026-11-29T06:35:57.77975+00:00", 779750), ("2026-11-29T06:35:57.1+00:00", 100000),
                                    ("2026-11-29T06:35:57+00:00", 0), ("2026-11-29T06:35:57.123456Z", 123456)])
def test_parses_supabase_timestamps(raw, us):
    from app.persistence import _dt
    d = _dt(raw)
    assert d.microsecond == us and d.utcoffset().total_seconds() == 0
