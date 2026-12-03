"""Testy ProgramatorWindow — przeniesione wprost z __main__ (1–14).

Fabryki klas modułowe; świeże handl'e per test; qapp wszędzie
(okna + QTimery runnera).
"""

from __future__ import annotations

import pytest

from PyQt6.QtCore import Qt, pyqtSignal

from core.pump.base import Op, PumpStatus
from core.pump.demo import DemoDriver
from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd,
)
from core.proc.storage import load_procedure, save_procedure
from ui.programator_window import ProgramatorWindow, _StepDialog
from PyQt6.QtWidgets import QLineEdit


class FakeHandle:
    """Handle zbierający submity; sygnały jak PumpHandle."""
    from PyQt6.QtCore import QObject, pyqtSignal

    class _S(QObject):
        status = pyqtSignal(object)
        version = pyqtSignal(str)
        error = pyqtSignal(str)
        online = pyqtSignal()
        offline = pyqtSignal()

    def __init__(self, caps):
        self._s = FakeHandle._S()
        self.capabilities = caps
        self.ops: list = []
        self.validate_result: str | None = None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._s, name)

    def submit(self, op, **kw):
        self.ops.append((op, kw))
        return True

    def validate_rate(self, v, u):
        return self.validate_result


@pytest.fixture
def handles():
    demo = DemoDriver.capabilities
    return {1: FakeHandle(demo), 2: FakeHandle(demo)}


@pytest.fixture
def w(qapp, handles):
    win = ProgramatorWindow(handles)
    return win


def test_palette_from_registry(w):
    """1. Paleta = komendy + jedno wejście Warunek…"""
    from core.proc.steps import PROC_COMMANDS
    assert w.palette.count() == len(PROC_COMMANDS) + 1
    labels = {w.palette.item(i).text()
              for i in range(w.palette.count())}
    assert "Start pomp" in labels and "Warunek…" in labels
    assert "pompa zatrzymana" not in labels    # warunki nie na palecie
    assert w.steps_list.count() == 0
    assert w.run_btn.isEnabled() and not w.stop_btn.isEnabled()


def test_add_loop_and_edit_count(w):
    """2. Pętla: para kroków; edycja licznika."""
    w._add_loop()
    assert w.steps_list.count() == 2
    assert w.steps_list.item(0).text() == "PĘTLA ×2"
    assert w.steps_list.item(1).text() == "KONIEC PĘTLI"
    w._steps[0] = LoopStartStep(5)
    w._refresh_list(0)
    assert w.steps_list.item(0).text() == "PĘTLA ×5"


def test_describe_on_list(w):
    """3. describe kroku na liście (przez _steps)."""
    w._add_loop()                      # 2 kroki, jak po tescie 2 w __main__
    w._steps.insert(2, CommandStep(ProcCmd.START, None))
    w._refresh_list(2)
    assert w.steps_list.item(2).text() == "Start pomp [wszystkie]"


def test_run_validation_error(w):
    """4. Walidacja z Run: błąd -> label, runner stoi."""
    w._steps.insert(3, CommandStep(ProcCmd.SET_FORCE, (1,),
                                   {"percent": 200}))
    w._refresh_list(3)
    w._on_run()
    assert "zakresem" in w.error_label.text()
    assert not w._runner.is_running() and w.run_btn.isEnabled()


def test_run_full_and_cascade(w, handles):
    """5. Popraw procedura: START ×5 na obu (pętla), SET_FORCE za nią."""
    h1, h2 = handles[1], handles[2]
    w._steps.clear()
    w._steps.extend([
        LoopStartStep(5),
        CommandStep(ProcCmd.START, None),      # wewnątrz pętli
        LoopEndStep(),
        CommandStep(ProcCmd.SET_FORCE, (1,), {"percent": 50}),
    ])
    w._refresh_list(0)
    w._on_run()
    assert h1.ops[-1] == (Op.SET_FORCE, {"percent": 50.0})
    starts1 = [op for op, _ in h1.ops if op is Op.START]
    assert len(starts1) == 5
    starts2 = [op for op, _ in h2.ops if op is Op.START]
    assert len(starts2) == 5
    assert w.status_label.text() == "zakończono"
    assert w.run_btn.isEnabled() and not w.stop_btn.isEnabled()


def test_stop_during_wait(qapp, handles, wait_for):
    """6. WAIT -> bieg; Stop -> przerwano; przyciski wracają."""
    w2 = ProgramatorWindow(handles)
    w2._steps.append(
        CommandStep(ProcCmd.WAIT, None, {"seconds": 10.0}))
    w2._refresh_list()
    w2._on_run()
    assert w2._runner.is_running() and w2.stop_btn.isEnabled()
    assert not w2.run_btn.isEnabled()
    w2._on_stop()
    assert w2.status_label.text() == "przerwano"
    assert w2.run_btn.isEnabled() and not w2.stop_btn.isEnabled()


def test_close_stops_runner(qapp, handles, wait_for):
    """7. Zamknięcie okna w biegu zatrzymuje runnera."""
    w3 = ProgramatorWindow(handles)
    w3._steps.append(
        CommandStep(ProcCmd.WAIT, None, {"seconds": 30.0}))
    w3._refresh_list()
    w3._on_run()
    assert w3._runner.is_running()
    w3.close()
    assert not w3._runner.is_running()
    got_close: list = []
    w4 = ProgramatorWindow(handles)
    w4.closed.connect(lambda: got_close.append(True))
    w4.close()
    assert got_close == [True]


def test_delete_and_move(w):
    """8. Usuwanie i przesuwanie."""
    w._steps.clear()
    w._steps.extend([
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.STOP, (1,)),
        CommandStep(ProcCmd.START, (2,)),
        CommandStep(ProcCmd.STOP, (2,)),
    ])
    w._refresh_list()
    n = w.steps_list.count()
    w.steps_list.setCurrentRow(3)
    w._on_delete()
    assert w.steps_list.count() == n - 1
    w.steps_list.setCurrentRow(0)
    before = w.steps_list.item(0).text()
    w._move(+1)
    assert w.steps_list.item(1).text() == before


def test_condition_describe(w):
    """9. Warunek na liście: describe."""
    w._steps.append(
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=60.0))
    w._refresh_list()
    assert w.steps_list.item(w.steps_list.count() - 1).text() == \
        "Czekaj aż pompa zatrzymana [pompa 1] (max 60 s)"


def test_gate_procedure_runs(qapp, handles, wait_for):
    """10. Procedura z bramką: walidacja + bieg + STOPPED puszczający."""
    h1b, h2b = handles[1], handles[2]
    wb = ProgramatorWindow({1: handles[1], 2: handles[2]})
    wb._steps.extend([
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=2.0),
        CommandStep(ProcCmd.STOP, (1,)),
    ])
    wb._refresh_list(0)
    wb._on_run()
    assert wb._runner.is_running()          # czeka na bramkę
    h1b._s.status.emit(PumpStatus(running=True))
    assert wb._runner.is_running()          # pracuje -> czeka
    h1b._s.status.emit(PumpStatus(running=False))  # spełnione
    assert h1b.ops[-1] == (Op.STOP, {})     # direct-emit w GUI-wątku
    assert wb.status_label.text() == "zakończono"
    wb.close()


def test_persistence_guard(w, tmp_path):
    """11. Round-trip storage + guard zapisu/wczytywania w biegu."""
    f = tmp_path / "t.proc.json"
    w._steps = [CommandStep(ProcCmd.START, None),
                ConditionStep(CondCmd.STOPPED, 1, timeout_s=15.0)]
    w._refresh_list()
    save_procedure(w._steps, f)
    w._steps = []
    w._refresh_list()
    loaded = load_procedure(f)
    assert len(loaded) == 2
    assert isinstance(loaded[1], ConditionStep)
    assert loaded[1].timeout_s == 15.0
    w._steps = loaded
    w._refresh_list()
    assert w.save_btn is not None and w.load_btn is not None
    w._on_run()
    assert w._runner.is_running()
    w._on_save()
    assert "stop procedury" in w.error_label.text()
    w._on_load()
    assert "stop procedury" in w.error_label.text()
    w._on_stop()
    assert not w._runner.is_running()


def test_dialogs_result_steps(handles):
    """12. Dialogi bez exec(): result_step wszystkich typów kroków
    (regresja crasha 0xC0000409 — zapomniany count_spin)."""
    caps_map = {p: h.capabilities for p, h in handles.items()}
    pids = list(handles)

    d_loop = _StepDialog(LoopStartStep(2), pids, caps_map)
    d_loop.count_spin.setValue(7)
    assert d_loop.result_step() == LoopStartStep(7)

    d_cmd = _StepDialog(CommandStep(ProcCmd.SET_RATE, (1,)), pids,
                        caps_map)
    d_cmd._fields["value"].setValue(120.0)
    d_cmd._fields["unit"].setCurrentText("µL/min")
    st = d_cmd.result_step()
    assert isinstance(st, CommandStep)
    assert st.args["value"] == 120.0 and st.args["unit"] == "µL/min"
    assert st.pumps == (1,)

    d_cond = _StepDialog(ConditionStep(CondCmd.STOPPED, 1), pids,
                         caps_map)
    d_cond.cond_combo.setCurrentText("dozowane >=")
    d_cond.cond_value_spin.setValue(2.5)
    d_cond.cond_unit_combo.setCurrentText("mL")
    d_cond.cond_timeout_spin.setValue(30.0)
    d_cond.cond_on_timeout_combo.setCurrentText("continue")
    st = d_cond.result_step()
    assert isinstance(st, ConditionStep)
    assert st.cond is CondCmd.DISPENSED_GE and st.pump == 1
    assert st.args == {"value": 2.5, "unit": "mL"}
    assert st.timeout_s == 30.0 and st.on_timeout == "continue"


def test_dialogs_meas_and_pump_none(handles):
    """13. MEAS_START (QLineEdit) i warunki MEAS (pompa None)."""
    caps_map = {p: h.capabilities for p, h in handles.items()}
    pids = list(handles)

    d_meas = _StepDialog(
        CommandStep(ProcCmd.MEAS_START, None, {"file_path": "C:/m.imf"}),
        pids, caps_map)
    assert "file_path" in d_meas._fields
    assert isinstance(d_meas._fields["file_path"], QLineEdit)
    d_meas._fields["file_path"].setText("D:/test.imf")
    st = d_meas.result_step()
    assert isinstance(st, CommandStep)
    assert st.args["file_path"] == "D:/test.imf"
    assert d_meas._all_box is None     # needs_pumps=False -> brak combo

    d_mcond = _StepDialog(ConditionStep(CondCmd.MEAS_RUNNING, None),
                          pids, caps_map)
    assert d_mcond.cond_pump_combo.currentData() is None  # pozycja 0
    st = d_mcond._cond_result_step(d_mcond._step)
    assert st.pump is None and st.cond is CondCmd.MEAS_RUNNING
    d_mcond.cond_timeout_spin.setValue(45.0)
    st = d_mcond._cond_result_step(d_mcond._step)
    assert st.timeout_s == 45.0


def test_tool_flag(qapp, handles):
    """14. Programator też Tool window (opcja B — tylko Tool, BEZ
    StaysOnTopHint: ustalenie z etapu z-order)."""
    w2 = ProgramatorWindow(handles)
    assert bool(w2.windowFlags() & Qt.WindowType.Tool)