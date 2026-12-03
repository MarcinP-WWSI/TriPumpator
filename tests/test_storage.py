"""Testy storage procedur — przeniesione wprost z __main__.

tmp_path z pytesta zamiast tempfile (fixture wbudowany).
"""

from __future__ import annotations

import json

import pytest

from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd, validate,
)
from core.proc.storage import (
    ProcStorageError, load_procedure, save_procedure,
)
from core.pump.demo import DemoDriver


@pytest.fixture
def proc():
    """Pełna paleta typów kroków (spójna struktura pętli)."""
    return [
        CommandStep(ProcCmd.SET_RATE, (1, 2),
                    {"value": 100.5, "unit": "mL/h"}),
        CommandStep(ProcCmd.START, None),
        LoopStartStep(3),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 30}),
        ConditionStep(CondCmd.DISPENSED_GE, 1,
                      {"value": 5.0, "unit": "mL"},
                      timeout_s=120.0, on_timeout="continue"),
        LoopEndStep(),
        CommandStep(ProcCmd.STOP, (1,)),
    ]


def test_round_trip(proc, tmp_path):
    p = tmp_path / "demo.proc.json"
    save_procedure(proc, p)
    loaded = load_procedure(p)
    assert loaded == proc


def test_suffix_added(proc, tmp_path):
    p2 = tmp_path / "noext"
    save_procedure(proc, p2)
    assert (tmp_path / "noext.proc.json").exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_schema_version_rejected(proc, tmp_path):
    p = tmp_path / "demo.proc.json"
    save_procedure(proc, p)
    raw = json.loads(p.read_text("utf-8"))
    raw["version"] = 99
    p3 = tmp_path / "future.proc.json"
    p3.write_text(json.dumps(raw), "utf-8")
    with pytest.raises(ProcStorageError, match="wersja"):
        load_procedure(p3)


@pytest.mark.parametrize("mutate,needle", [
    (lambda r: r["steps"][0].update(cmd="BOGUS"), "komenda"),
    (lambda r: r["steps"][4].update(cond="BOGUS"), "warunek"),
    (lambda r: r["steps"][0].update(kind="bogus"), "rodzaj"),
])
def test_strict_kinds(proc, tmp_path, mutate, needle):
    p = tmp_path / "demo.proc.json"
    save_procedure(proc, p)
    raw = json.loads(p.read_text("utf-8"))
    mutate(raw)
    bad = tmp_path / "bad.proc.json"
    bad.write_text(json.dumps(raw), "utf-8")
    with pytest.raises(ProcStorageError, match=needle):
        load_procedure(bad)


def test_defaults_on_load(proc, tmp_path):
    p = tmp_path / "demo.proc.json"
    save_procedure(proc, p)
    raw = json.loads(p.read_text("utf-8"))
    cond = raw["steps"][4]
    del cond["timeout_s"]
    del cond["on_timeout"]
    p5 = tmp_path / "def.proc.json"
    p5.write_text(json.dumps(raw), "utf-8")
    loaded5 = load_procedure(p5)
    c = loaded5[4]
    assert isinstance(c, ConditionStep)
    assert c.timeout_s == 60.0 and c.on_timeout == "error"


def test_missing_broken_no_steps(tmp_path):
    with pytest.raises(ProcStorageError, match="brak pliku"):
        load_procedure(tmp_path / "missing.proc.json")

    (tmp_path / "broken.proc.json").write_text("{nie", "utf-8")
    with pytest.raises(ProcStorageError, match="odczyt"):
        load_procedure(tmp_path / "broken.proc.json")

    (tmp_path / "nosteps.proc.json").write_text(
        '{"version": 1}', "utf-8")
    with pytest.raises(ProcStorageError, match="'steps'"):
        load_procedure(tmp_path / "nosteps.proc.json")


def test_loaded_validates(proc, tmp_path):
    p = tmp_path / "demo.proc.json"
    save_procedure(proc, p)
    loaded = load_procedure(p)
    caps = {1: DemoDriver.capabilities, 2: DemoDriver.capabilities}
    assert validate(loaded, caps) == []


def test_empty_round_trip(tmp_path):
    p8 = tmp_path / "empty.proc.json"
    save_procedure([], p8)
    assert load_procedure(p8) == []


def test_pump_none_and_legacy(tmp_path):
    st1 = ConditionStep(CondCmd.MEAS_RUNNING, None, timeout_s=30.0)
    save_procedure([st1], tmp_path / "meas.proc.json")
    back = load_procedure(tmp_path / "meas.proc.json")
    assert back[0].pump is None and back[0].timeout_s == 30.0

    raw = json.loads((tmp_path / "meas.proc.json").read_text("utf-8"))
    del raw["steps"][0]["pump"]             # legacy: brak klucza
    (tmp_path / "legacy.proc.json").write_text(
        json.dumps(raw), "utf-8")
    back2 = load_procedure(tmp_path / "legacy.proc.json")
    assert back2[0].pump is None           # default z dataclassy