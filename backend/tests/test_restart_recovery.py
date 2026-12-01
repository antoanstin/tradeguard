"""A restart mid-session must not lose open paper positions, and a failing live feed must recover."""
from datetime import datetime

import pytest

from app import autopilot as ap
from app.data.live import LiveMarket
from app.engine import Engine


@pytest.fixture
def trading_engine(tmp_path, monkeypatch):
    """A demo engine that behaves like a live-paced market and trades on its own until it holds a position."""
    monkeypatch.setattr(ap, "STATE_FILE", tmp_path / "autopilot.json")
    eng = Engine(seed=3)
    eng.market.is_live = True
    pilot = ap.Autopilot(eng)
    pilot.settings.update(enabled=True, capital=100000, start="09:00", end="18:00")
    pilot.check(datetime(2026, 12, 1, 10, tzinfo=ap.IST))
    eng.new_run()
    for _ in range(2000):
        eng.tick()
        if eng.positions:
            return eng
    pytest.skip("demo data opened no position")


def test_open_positions_are_saved_and_restored(trading_engine):
    eng = trading_engine
    snap = eng._state_cache[Engine.POSITIONS_KEY]
    assert snap["run_id"] == eng.run_id
    assert {p["id"] for p in snap["positions"]} == set(eng.positions)
    assert snap["trades_today"] == eng.risk.trades_today

    fresh = Engine(seed=3)  # what a restart builds before restoring
    fresh.run_id = eng.run_id
    fresh.market.session_date = eng.market.session_date
    assert fresh.restore_positions(snap) == len(eng.positions)
    assert set(fresh.positions) == set(eng.positions)
    p = next(iter(fresh.positions.values()))
    assert p.avg_price == eng.positions[p.id].avg_price and p.stop_loss == eng.positions[p.id].stop_loss
    assert fresh.risk.trades_today == eng.risk.trades_today
    assert p.symbol in fresh.risk.open_symbols
    assert fresh.risk.open_exposure == pytest.approx(eng.risk.open_exposure)


def test_closing_a_position_updates_the_snapshot(trading_engine):
    eng = trading_engine
    with eng.lock:
        eng._square_off_all("square_off")
    snap = eng._state_cache[Engine.POSITIONS_KEY]
    assert snap["positions"] == []
    assert snap["realized_pnl_today"] == pytest.approx(eng.risk.realized_pnl_today)


def test_snapshot_from_another_day_or_run_is_ignored(trading_engine):
    snap = trading_engine._state_cache[Engine.POSITIONS_KEY]
    fresh = Engine(seed=3)
    fresh.run_id = "run_other"
    fresh.market.session_date = trading_engine.market.session_date
    assert fresh.restore_positions(snap) == 0
    fresh.run_id = snap["run_id"]
    assert fresh.restore_positions({**snap, "date": "2000-01-03"}) == 0
    assert not fresh.positions


def test_restored_position_waits_for_bars(trading_engine):
    eng = trading_engine
    sym = next(iter(eng.positions.values())).symbol
    eng.market.session[sym] = []  # bars not loaded yet right after a restart
    eng._monitor_positions()      # must not crash or close anything
    assert any(p.symbol == sym for p in eng.positions.values())


# ---------------- live feed recovery ----------------
class FlakyFeed(LiveMarket):
    """Only the refresh loop; no network."""
    feed_name = "Test"

    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.calls = self.resets = 0
        self.quote_every = 0
        self._error = None
        import threading
        self._lock = threading.Lock()

    def _market_open(self):
        return True

    def refresh_quotes(self):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("no NIFTY 50 quote")

    def refresh_bars(self):
        pass

    def _reset_feed(self):
        self.resets += 1


def test_feed_backs_off_resets_and_recovers():
    f = FlakyFeed(fail_times=4)
    delays = [f._poll_once() for _ in range(4)]
    assert delays == sorted(delays) and delays[0] > 2 and delays[-1] <= LiveMarket.RETRY_MAX_SECONDS
    assert f.resets == 1  # reconnects after 3 failures in a row
    assert f._error
    assert f._poll_once() == 2.0  # recovered: back to normal polling
    assert f._fails == 0


def test_backoff_is_capped():
    f = FlakyFeed(fail_times=100)
    for _ in range(20):
        d = f._poll_once()
    assert d == LiveMarket.RETRY_MAX_SECONDS


def test_yahoo_session_reset_drops_the_shared_session():
    from yfinance.data import SingletonMeta, YfData
    from app.data.yahoo_live import reset_yahoo_session
    first = YfData()
    reset_yahoo_session()
    assert YfData not in SingletonMeta._instances
    assert YfData() is not first
