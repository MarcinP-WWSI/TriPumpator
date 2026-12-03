"""testy core.pump.base — przeniesione wprost z __main__."""
import pytest
from core.pump.base import (
    PumpCapabilities, PumpCommandError, BasePumpDriver,
    norm_unit, to_ml, fmt_volume_ml, fmt_dispensed,
    time_to_seconds, fmt_duration, Op, PumpStatus,
)


def test_norm_unit():
    assert norm_unit("μL/h") == "µL/h"
    assert norm_unit(" mL/h ") == "mL/h"


def test_rate_conversions():
    assert BasePumpDriver.to_base_unit(2.0, "mL/min", "mL/h") == 120.0
    assert BasePumpDriver.to_base_unit(120.0, "mL/h", "mL/min") == 2.0
    assert BasePumpDriver.to_base_unit(1.0, "µL/h", "mL/h") == 0.001
    assert BasePumpDriver.to_base_unit(1.0, "mL/h", "mL/h") == 1.0


def test_volume_formats():
    assert to_ml(500.0, "µL") == 0.5
    assert to_ml(0.5, "mL") == 0.5 and to_ml(0.5, None) == 0.5
    assert fmt_volume_ml(1.5) == "1.500 mL"
    assert fmt_volume_ml(0.1) == "0.100 mL"
    assert fmt_volume_ml(0.0999) == "99.900 µL"
    assert fmt_volume_ml(0.0004) == "0.400 µL"
    assert fmt_dispensed(50.0, "µL") == "50.000 µL"
    assert fmt_dispensed(1.25, "mL") == "1.250 mL"


def test_durations():
    assert time_to_seconds(30, "s") == 30.0
    assert time_to_seconds(2, "min") == 120.0
    assert time_to_seconds(1.5, "h") == 5400.0
    assert fmt_duration(45) == "45 s"
    assert fmt_duration(90) == "1.5 min"
    assert fmt_duration(300) == "5.0 min"
    assert fmt_duration(3600) == "1.00 h"
    assert fmt_duration(7260) == "2.02 h"


def test_ops_and_status_fields():
    assert Op.SET_TARGET_TIME and Op.SET_FORCE \
        and Op.SET_SAFETY_TIMEOUT
    st = PumpStatus()
    assert st.target_time is None and st.force is None
    assert st.safety_fault is False


def test_caps_defaults():
    caps = PumpCapabilities()
    assert caps.target_time is False
    assert caps.force_setting is False
    assert caps.force_range == (1.0, 100.0)
    assert caps.safety_timeout is False
    assert caps.safety_timeout_range == (1, 255)
    caps_q = PumpCapabilities(dispensed_query=True)
    assert caps_q.dispensed_query is True


def test_validate_rate():
    class _T(BasePumpDriver):
        capabilities = PumpCapabilities(
            name="t", rate_units=("mL/h",), rate_min=0.01, rate_max=500.0)
        def query_version(self): return "x"
        def execute(self, op, **kw): ...
        def poll(self): ...

    d = _T(transport=None)
    assert d.validate_rate(250.0, "mL/h") is None
    assert d.validate_rate(600.0, "mL/h") is not None
    assert "jednostka" in d.validate_rate(1.0, "L/h")
    assert d.validate_rate(2.0, "mL/min") is not None

    class _T2(_T):
        capabilities = PumpCapabilities(
            name="t2", rate_units=("mL/h", "mL/min"),
            rate_min=0.01, rate_max=500.0)

    d2 = _T2(transport=None)
    assert d2.validate_rate(2.0, "mL/min") is None
    assert d2.validate_rate(20.0, "mL/min") is not None