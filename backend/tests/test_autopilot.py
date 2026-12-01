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
