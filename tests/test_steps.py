"""Tests for core.proc.steps — validation + describe (from __main__)."""

from __future__ import annotations

import pytest

from core.pump.base import PumpCapabilities
from core.pump.demo import DemoDriver
from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd, describe, validate,
)


@pytest.fixture
def caps():
    demo = DemoDriver.capabilities
    al = PumpCapabilities(name="AL-like", rate_units=("mL/h",),
                          rate_min=0.1, rate_max=50.0,
                          directions=("INF", "WDR"),
                          volume_units=("mL", "µL"),
                          target_volume=True,
                          dispensed_query=True,  # AL-1000 has DIS
                          diameter_setting=True,
                          diameter_range=(0.1, 50.0))
    return {1: demo, 2: al}


@pytest.fixture
def full_proc(caps):
    return [
        CommandStep(ProcCmd.SET_DIAMETER, None, {"mm": 14.43}),
        CommandStep(ProcCmd.SET_FORCE, (1,), {"percent": 45}),
        CommandStep(ProcCmd.SET_RATE, None,
                    {"value": 100, "unit": "mL/h"}),
        CommandStep(ProcCmd.SET_DIRECTION, (1,), {"direction": "WDR"}),
        CommandStep(ProcCmd.SET_TARGET_VOLUME, (2,),
                   {"volume": 5.0, "unit": "mL"}),
        LoopStartStep(3),
        CommandStep(ProcCmd.START),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 30}),
        CommandStep(ProcCmd.STOP),
        CommandStep(ProcCmd.CLEAR_DISPENSED),
        LoopEndStep(),
    ]


def test_full_procedure_valid(full_proc, caps):
    assert validate(full_proc, caps) == []


def test_describe(caps):
    assert describe(LoopStartStep(3)) == "LOOP ×3"
    assert describe(LoopEndStep()) == "END LOOP"
    assert describe(CommandStep(ProcCmd.SET_RATE, (1, 2),
                                 {"value": 100, "unit": "mL/h"})) == \
        "Set rate: 100 mL/h [1,2]"
    assert describe(CommandStep(ProcCmd.WAIT, None,
                                {"seconds": 30})) == "Wait: 30 s"
    assert describe(ConditionStep(CondCmd.STOPPED, 1)) == \
        "Wait until pump stopped [pump 1] (max 60 s)"
    assert describe(ConditionStep(CondCmd.DISPENSED_GE, 2,
                                   {"value": 5, "unit": "mL"},
                                   timeout_s=120.0)) == \
        "Wait until dispensed >= 5 mL [pump 2] (max 120 s)"


def test_loop_structure_errors(caps):
    assert any("without end" in e for e in
               validate([LoopStartStep(2)], caps))
    assert any("without loop start" in e for e in
               validate([LoopEndStep()], caps))
    deep = [LoopStartStep(), LoopStartStep(), LoopStartStep(),
            LoopStartStep(), LoopEndStep(), LoopEndStep(),
            LoopEndStep(), LoopEndStep()]
    assert any("deeper" in e for e in validate(deep, caps))
    assert any("out of range" in e for e in
               validate([LoopStartStep(0)], caps))
    assert any("out of range" in e for e in
               validate([LoopStartStep(1000)], caps))


def test_wait_bounds(caps):
    assert any("out of range" in e for e in validate(
        [CommandStep(ProcCmd.WAIT, None, {"seconds": 0.01})], caps))
    assert any("missing duration" in e for e in validate(
        [CommandStep(ProcCmd.WAIT, None, {})], caps))


def test_pump_errors(caps):
    assert any("not in" in e for e in validate(
        [CommandStep(ProcCmd.START, (9,))], caps))
    assert any("does not support" in e for e in validate(
        [CommandStep(ProcCmd.SET_FORCE, (2,), {"percent": 40})], caps))
    assert any("does not support" in e for e in validate(
        [CommandStep(ProcCmd.PURGE, (2,))], caps))


def test_argument_errors(caps):
    assert any("missing argument" in e for e in validate(
        [CommandStep(ProcCmd.SET_RATE, None, {"value": 1})], caps))
    assert any("not in" in e for e in validate(
        [CommandStep(ProcCmd.SET_RATE, (2,),
                     {"value": 1, "unit": "µL/min"})], caps))
    assert any("not in" in e for e in validate(
        [CommandStep(ProcCmd.SET_TARGET_VOLUME, (2,),
                     {"volume": 1, "unit": "nL"})], caps))
    assert any("not available" in e for e in validate(
        [CommandStep(ProcCmd.SET_DIRECTION, (2,),
                    {"direction": "XXX"})], caps))
    assert any("out of range" in e and "mm" in e for e in validate(
        [CommandStep(ProcCmd.SET_DIAMETER, None, {"mm": 99})], caps))
    assert any("out of range" in e and "%" in e for e in validate(
        [CommandStep(ProcCmd.SET_FORCE, (1,), {"percent": 200})], caps))
    assert any("must be > 0" in e for e in validate(
        [CommandStep(ProcCmd.SET_TARGET_TIME, (1,), {"seconds": 0})],
        caps))


def test_empty_pump_selection(caps):
    assert any("no pumps" in e for e in validate(
        [CommandStep(ProcCmd.START, ())], caps))


def test_mu_normalization(caps):
    ok = [CommandStep(ProcCmd.SET_RATE, (1,),
                      {"value": 500, "unit": "μL/min"})]   # U+03BC
    assert validate(ok, caps) == []


def test_if_target_procedure(caps):
    proc_if = [
        CommandStep(ProcCmd.SET_TARGET_VOLUME, (1,),
                    {"volume": 5.0, "unit": "mL"}),
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=3600.0),
        CommandStep(ProcCmd.START, (2,)),
    ]
    assert validate(proc_if, caps) == []


def test_condition_errors(caps):
    assert any("not in" in e for e in validate(
        [ConditionStep(CondCmd.STOPPED, 9)], caps))
    assert any("timeout out of range" in e for e in validate(
        [ConditionStep(CondCmd.STOPPED, 1, timeout_s=0.01)], caps))
    assert any("on_timeout" in e for e in validate(
        [ConditionStep(CondCmd.STOPPED, 1, on_timeout="skip")], caps))
    assert any("missing argument" in e for e in validate(
        [ConditionStep(CondCmd.DISPENSED_GE, 1, {"value": 5})], caps))
    assert any("not in" in e for e in validate(
        [ConditionStep(CondCmd.DISPENSED_GE, 1,
                       {"value": 5, "unit": "nL"})], caps))


def test_condition_dispensed_not_supported(caps):
    """Pump WITHOUT dispensed_query (al-like has True) — negative
    case on explicitly built caps (lesson from 'does not report')."""
    caps_bare = PumpCapabilities(name="Bare", rate_units=("mL/h",),
                                 rate_min=0.1, rate_max=50.0)
    caps3 = dict(caps)
    caps3[3] = caps_bare
    assert any("does not report" in e for e in validate(
        [ConditionStep(CondCmd.DISPENSED_GE, 3,
                       {"value": 5, "unit": "mL"})], caps3))


def test_meas_conditions_valid_without_pump(caps):
    assert validate([ConditionStep(CondCmd.MEAS_RUNNING, None),
                     ConditionStep(CondCmd.MEAS_FINISHED, None)],
                    caps) == []
    assert any("requires a pump" in e for e in validate(
        [ConditionStep(CondCmd.STOPPED, None)], caps))

def test_cam_snap_validation(caps):
    """CAM_SNAP: directory/basename required, camera >= 0."""
    ok = [CommandStep(ProcCmd.CAM_SNAP, None,
                      {"camera": 0, "directory": "d", "basename": "s"})]
    assert validate(ok, caps) == []
    assert any("missing 'directory'" in e for e in validate(
        [CommandStep(ProcCmd.CAM_SNAP, None,
                     {"camera": 0, "basename": "s"})], caps))
    assert any("missing 'basename'" in e for e in validate(
        [CommandStep(ProcCmd.CAM_SNAP, None,
                     {"camera": 0, "directory": "d"})], caps))
    assert any("camera index must be" in e for e in validate(
        [CommandStep(ProcCmd.CAM_SNAP, None,
                     {"camera": -1, "directory": "d",
                      "basename": "s"})], caps))


def test_cam_snap_describe(caps):
    s = CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 1, "directory": "d", "basename": "s"})
    d = describe(s)
    assert "Camera snapshot" in d and "d/s" in d and "cam 1" in d