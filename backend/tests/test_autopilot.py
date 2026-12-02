from datetime import datetime

import pytest

from app import autopilot as ap
from app.engine import Engine


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "STATE_FILE", tmp_path / "autopilot.json")
    eng = Engine(seed=3)
    p = ap.Autopilot(eng)
    p.settings.update(enabled=True, capital=100000, start="09:00", end="18:00")
    return p


def at(h, m=0, day=1):
    return datetime(2026, 12, day, h, m, tzinfo=ap.IST)


def test_opens_at_nine_and_closes_at_six(pilot):
    eng = pilot.engine
    pilot.check(at(8, 59))
    assert pilot.current is None and not eng.auto_execute_paper

    pilot.check(at(9, 0))
    assert pilot.current is not None
    assert eng.auto_execute_paper and not eng.paused
    assert eng.cfg.capital == 100000

    for _ in range(300):  # several simulated sessions, trading on its own
        eng.tick()

    pilot.check(at(18, 0))
    assert pilot.current is None
    assert not eng.auto_execute_paper and eng.paused
    assert not eng.positions  # everything squared off
    s = pilot.summary()
    assert s["days"] == 1
    assert s["total_trades"] == len(eng.trades)
    assert s["total_profit"] == pytest.approx(sum(t.net_pnl for t in eng.trades), abs=0.05)
    assert s["current_value"] == pytest.approx(100000 + s["total_profit"], abs=0.05)


def test_total_profit_accumulates_across_days(pilot):
    eng = pilot.engine
    for day in (1, 2):
        pilot.check(at(9, 0, day))
        for _ in range(200):
            eng.tick()
        pilot.check(at(18, 0, day))
    s = pilot.summary()
    assert s["days"] == 2
    assert s["total_profit"] == pytest.approx(sum(t.net_pnl for t in eng.trades), abs=0.05)


def test_respects_emergency_stop(pilot):
    pilot.engine.risk.kill_switch = True
    pilot.check(at(10))
    assert pilot.current is None and not pilot.engine.auto_execute_paper


def test_switches_to_todays_prices_at_open(pilot):
    from app.data.demo import DemoMarket
    eng = pilot.engine
    calls = []

    def make_live():
        m = DemoMarket(seed=5)
        m.kind = "live_yahoo"  # stand-in for the Yahoo real-time market (no network in tests)
        eng.set_market(m)
        calls.append(1)

    pilot.make_live_market = make_live
    pilot.check(at(9, 0))
    assert calls and eng.market.kind == "live_yahoo"
    assert pilot.current["run_id"] == eng.run_id and pilot.current["start_trades"] == 0
    pilot.check(at(9, 1))
    assert len(calls) == 1  # already on live prices: no second switch


def test_live_market_failure_is_reported(pilot):
    def boom():
        raise RuntimeError("network down")
    pilot.make_live_market = boom
    pilot.check(at(9, 0))
    assert pilot.current is not None
    assert "network down" in pilot.summary()["status"]


def test_window_left_open_overnight_is_closed_before_today(pilot):
    """Server down at 18:00: next morning the old window is closed as of 18:00 and a new one opens."""
    pilot.check(at(9, 0, 1))
    assert pilot.current["date"] == "2026-12-01"
    pilot.check(at(10, 6, 2))  # first check after the outage, inside today's window
    assert len(pilot.sessions) == 1
    assert pilot.sessions[0]["date"] == "2026-12-01"
    assert pilot.sessions[0]["ended_at"].startswith("2026-12-01T18:00")
    assert pilot.current["date"] == "2026-12-02"
    assert pilot.engine.auto_execute_paper and not pilot.engine.paused
