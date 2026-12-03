"""Testy DemoDriver — przeniesione wprost z __main__.

FakeClock jako fixture-fabryka; każdy scenariusz izolowany (w __main__
dzieliły stan — stąd tamtejsze clear-y).
"""

from __future__ import annotations

import pytest

from core.pump.base import Op
from core.pump.demo import DemoDriver


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, hours: float):
        self.t += hours * 3600.0

    def advance_s(self, seconds: float):
        self.t += seconds


@pytest.fixture
def clk():
    return FakeClock()


@pytest.fixture
def pump(clk):
    return DemoDriver(clock=clk)


def test_version(pump):
    assert pump.query_version() == "DEMO-1.0"


def test_infusion_accumulates(pump, clk):
    """120 mL/h przez 0.5 h -> 60 mL; stop mrozi."""
    d = pump
    d.execute(Op.SET_RATE, value=120, unit="mL/h")
    d.execute(Op.START)
    clk.advance(0.5)
    st = d.poll()
    assert st.running and st.direction == "INF"
    assert abs(st.dispensed - 60.0) < 1e-6 and st.dispensed_unit == "mL"

    d.execute(Op.STOP)
    clk.advance(1.0)                    # pauza: nic nie dokłada
    assert d.poll().dispensed == 60.0
    d.execute(Op.SET_RATE, value=60, unit="mL/h")
    d.execute(Op.START)
    clk.advance(1.0)
    assert abs(d.poll().dispensed - 120.0) < 1e-6


def test_wdr_separate_counter(clk):
    d = DemoDriver(clock=clk)
    d.execute(Op.SET_RATE, value=60, unit="mL/h")
    d.execute(Op.START)
    clk.advance(1.0)
    d.execute(Op.SET_DIRECTION, direction="WDR")
    d.execute(Op.START)
    clk.advance(1.0)
    st = d.poll()
    assert abs(st.dispensed - 60.0) < 1e-6      # WDR: 60
    d.execute(Op.SET_DIRECTION, direction="INF")
    assert d.poll().dispensed == 60.0           # INF: też 60 (osobno)


def test_clear_dispensed(pump):
    d = pump
    d.execute(Op.CLEAR_DISPENSED)
    assert d.poll().dispensed == 0.0
    d.execute(Op.SET_DIRECTION, direction="WDR")
    assert d.poll().dispensed == 0.0


def test_target_volume_auto_stop(pump, clk):
    """100 mL/h, target 10 mL -> auto-stop po 0.1 h."""
    d = pump
    d.execute(Op.SET_RATE, value=100, unit="mL/h")
    d.execute(Op.SET_TARGET_VOLUME, volume=10)
    d.execute(Op.START)
    clk.advance(0.05)
    assert d.poll().running                # 5 mL < 10
    clk.advance(0.05)
    st = d.poll()
    assert not st.running and abs(st.dispensed - 10.0) < 1e-6


def test_target_time_auto_stop(clk):
    """30 s biegu -> auto-stop; pauza mrozi odliczanie."""
    d = DemoDriver(clock=clk)
    d.execute(Op.SET_TARGET_TIME, seconds=30)
    d.execute(Op.START)
    clk.advance_s(20)
    assert d.poll().running                 # 20 < 30
    d.execute(Op.STOP)
    clk.advance_s(100)                      # pauza: zegar biegu stoi
    d.execute(Op.START)
    clk.advance_s(11)                       # 20+11=31 >= 30
    st = d.poll()
    assert not st.running and st.target_time == 30.0


def test_target_time_clear_window(clk):
    """CLEAR kasuje okno czasu — liczy od zera."""
    d = DemoDriver(clock=clk)
    d.execute(Op.SET_TARGET_TIME, seconds=30)
    d.execute(Op.START)
    clk.advance_s(30)
    assert not d.poll().running
    d.execute(Op.CLEAR_DISPENSED)
    d.execute(Op.START)
    clk.advance_s(10)
    assert d.poll().running                 # od zera: 10 < 30
    clk.advance_s(20)
    assert not d.poll().running


def test_target_time_zero_is_continuous(clk):
    d = DemoDriver(clock=clk)
    d.execute(Op.SET_TARGET_TIME, seconds=0)
    assert d.poll().target_time is None
    d.execute(Op.START)
    clk.advance_s(120)
    assert d.poll().running


def test_both_targets_first_hit_wins(clk):
    d = DemoDriver(clock=clk)
    d.execute(Op.SET_RATE, value=3600, unit="mL/h")   # 1 mL/s
    d.execute(Op.SET_TARGET_VOLUME, volume=100)
    d.execute(Op.SET_TARGET_TIME, seconds=10)
    d.execute(Op.START)
    clk.advance_s(10)
    st = d.poll()
    assert not st.running and abs(st.dispensed - 10.0) < 1e-6  # czas wygrał


def test_purge_max_rate(pump, clk):
    d = pump
    d.execute(Op.CLEAR_DISPENSED)
    d.execute(Op.PURGE)
    clk.advance(1.0)
    assert abs(d.poll().dispensed - 500.0) < 1e-6
    d.execute(Op.STOP)
    d.execute(Op.CLEAR_DISPENSED)
    clk.advance(1.0)
    assert d.poll().dispensed == 0.0


def test_rate_change_in_run(pump, clk):
    d = pump
    d.execute(Op.SET_RATE, value=200, unit="mL/h")
    d.execute(Op.START)
    clk.advance(1.0)
    assert abs(d.poll().dispensed - 200.0) < 1e-6


def test_diameter_clears_counters(pump):
    d = pump
    d.execute(Op.SET_DIAMETER, mm=20.0)
    assert d.poll().dispensed == 0.0 and d.diameter == 20.0


def test_force_roundtrip(pump):
    d = pump
    d.execute(Op.SET_FORCE, percent=45)
    st = d.poll()
    assert st.force == 45.0
    for bad in (0, 101):
        with pytest.raises(ValueError):
            d.execute(Op.SET_FORCE, percent=bad)
    d.execute(Op.SET_DIAMETER, mm=14.43)
    assert d.poll().force == 45.0 and d.diameter == 14.43


def test_alarm_once(pump):
    d = pump
    d.inject_alarm("S")
    assert d.poll().alarm == "S"
    assert d.poll().alarm is None


def test_validate_rate(pump):
    d = pump
    d.validate_rate  # noqa: B018 — sens linii niżej
    assert d.validate_rate(120.0, "mL/h") is None
    assert d.validate_rate(700.0, "mL/h") is not None
    assert d.validate_rate(2.0, "mL/min") is None
    assert d.validate_rate(1.0, "L/h") is not None
    assert d.validate_rate(120000.0, "µL/h") is None


def test_microliter_rate_and_target(pump, clk):
    d = pump
    d.execute(Op.SET_RATE, value=120000, unit="µL/h")
    d.execute(Op.START)
    clk.advance(0.5)
    st = d.poll()
    assert st.rate == 120000 and st.rate_unit == "µL/h"
    assert abs(st.dispensed - 60.0) < 1e-6
    d.execute(Op.STOP)
    d.execute(Op.SET_TARGET_VOLUME, volume=500, unit="µL")
    st = d.execute(Op.POLL)
    assert st.target_volume == 500 and st.target_volume_unit == "µL"