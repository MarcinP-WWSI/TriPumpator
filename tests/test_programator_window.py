"""ProgramatorWindow tests — ported from __main__ (1–14) + the
camera (CAM_SNAP) suite.

Modular class factories; fresh handles per test; qapp everywhere
(windows + runner QTimers)."""

from __future__ import annotations

import types

import pytest

from PyQt6.QtCore import QObject, Qt, pyqtSignal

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
    """A handle collecting submits; signals like PumpHandle."""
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


class CamStub(QObject):
    """Full CameraService contract for tests: the four signals
    (constructor wiring) PLUS the methods the runner calls when a
    procedure actually RUNS."""

    photo_saved = pyqtSignal(object)
    capture_failed = pyqtSignal(str)
    camera_opened = pyqtSignal(int, int, int)
    error_occurred = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.calls: list = []

    def is_camera_open(self):
        return False

    def current_index(self):
        return None

    def open_camera(self, index, resolution=None):
        self.calls.append(("open", index))

    def request_capture(self, directory, basename,
                        start=1, step=1, quality=95):
        self.calls.append(("capture", directory, basename))


class _CamViewStub:
    """A per-camera preview window stand-in: records bring_up."""

    def __init__(self):
        self.brought = 0

    def bring_up(self):
        self.brought += 1


def test_palette_from_registry(w):
    """1. Palette = commands + a single IF… entry."""
    from core.proc.steps import PROC_COMMANDS
    assert w.palette.count() == len(PROC_COMMANDS) + 1
    labels = {w.palette.item(i).text()
              for i in range(w.palette.count())}
    assert "Start pumps" in labels and "IF…" in labels
    assert "pump stopped" not in labels    # conditions not on the palette
    assert w.steps_list.count() == 0
    assert w.run_btn.isEnabled() and not w.stop_btn.isEnabled()


def test_add_loop_and_edit_count(w):
    """2. Loop: a pair of steps; editing the count."""
    w._add_loop()
    assert w.steps_list.count() == 2
    assert w.steps_list.item(0).text() == "LOOP ×2"
    assert w.steps_list.item(1).text() == "END LOOP"
    w._steps[0] = LoopStartStep(5)
    w._refresh_list(0)
    assert w.steps_list.item(0).text() == "LOOP ×5"


def test_describe_on_list(w):
    """3. describe of a step on the list (via _steps)."""
    w._add_loop()                      # 2 steps, as after test 2
    w._steps.insert(2, CommandStep(ProcCmd.START, None))
    w._refresh_list(2)
    assert w.steps_list.item(2).text() == "Start pumps [all]"


def test_run_validation_error(w):
    """4. Validation from Run: an error -> label, runner idle."""
    w._steps.insert(3, CommandStep(ProcCmd.SET_FORCE, (1,),
                                   {"percent": 200}))
    w._refresh_list(3)
    w._on_run()
    assert "out of range" in w.error_label.text()
    assert not w._runner.is_running() and w.run_btn.isEnabled()


def test_run_full_and_cascade(w, handles):
    """5. A correct procedure: START ×5 on both (loop), SET_FORCE
    after it."""
    h1, h2 = handles[1], handles[2]
    w._steps.clear()
    w._steps.extend([
        LoopStartStep(5),
        CommandStep(ProcCmd.START, None),      # inside the loop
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
    assert w.status_label.text() == "finished"
    assert w.run_btn.isEnabled() and not w.stop_btn.isEnabled()


def test_stop_during_wait(qapp, handles, wait_for):
    """6. WAIT -> running; Stop -> stopped; buttons revert."""
    w2 = ProgramatorWindow(handles)
    w2._steps.append(
        CommandStep(ProcCmd.WAIT, None, {"seconds": 10.0}))
    w2._refresh_list()
    w2._on_run()
    assert w2._runner.is_running() and w2.stop_btn.isEnabled()
    assert not w2.run_btn.isEnabled()
    w2._on_stop()
    assert w2.status_label.text() == "stopped"
    assert w2.run_btn.isEnabled() and not w2.stop_btn.isEnabled()


def test_close_stops_runner(qapp, handles, wait_for):
    """7. Closing the window while running stops the runner."""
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
    """8. Deleting and moving steps."""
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
    """9. A condition on the list: describe."""
    w._steps.append(
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=60.0))
    w._refresh_list()
    assert w.steps_list.item(w.steps_list.count() - 1).text() == \
        "Wait until pump stopped [pump 1] (max 60 s)"


def test_gate_procedure_runs(qapp, handles, wait_for):
    """10. A procedure with a gate: validation + run + STOPPED
    releasing it."""
    h1b, h2b = handles[1], handles[2]
    wb = ProgramatorWindow({1: handles[1], 2: handles[2]})
    wb._steps.extend([
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=2.0),
        CommandStep(ProcCmd.STOP, (1,)),
    ])
    wb._refresh_list(0)
    wb._on_run()
    assert wb._runner.is_running()          # waiting on the gate
    h1b._s.status.emit(PumpStatus(running=True))
    assert wb._runner.is_running()          # running -> still waiting
    h1b._s.status.emit(PumpStatus(running=False))  # met
    assert h1b.ops[-1] == (Op.STOP, {})     # direct emit in the GUI thread
    assert wb.status_label.text() == "finished"
    wb.close()


def test_persistence_guard(w, tmp_path):
    """11. Storage round-trip + the save/load guard while running."""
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
    assert "stop the procedure" in w.error_label.text()
    w._on_load()
    assert "stop the procedure" in w.error_label.text()
    w._on_stop()
    assert not w._runner.is_running()


def test_dialogs_result_steps(handles):
    """12. Dialogs without exec(): result_step of all step types
    (regression of the 0xC0000409 crash — a forgotten count_spin)."""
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
    # switch the condition via item DATA (translation-proof lookup,
    # like the dialog itself does)
    d_cond.cond_combo.setCurrentIndex(
        d_cond.cond_combo.findData(CondCmd.DISPENSED_GE))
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
    """13. MEAS_START (QLineEdit) and MEAS conditions (pump None)."""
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
    assert d_meas._all_box is None     # needs_pumps=False -> no combo

    d_mcond = _StepDialog(ConditionStep(CondCmd.MEAS_RUNNING, None),
                          pids, caps_map)
    assert d_mcond.cond_pump_combo.currentData() is None  # position 0
    st = d_mcond._cond_result_step(d_mcond._step)
    assert st.pump is None and st.cond is CondCmd.MEAS_RUNNING
    d_mcond.cond_timeout_spin.setValue(45.0)
    st = d_mcond._cond_result_step(d_mcond._step)
    assert st.timeout_s == 45.0


def test_tool_flag(qapp, handles):
    """14. Programator is a Tool window too (option B — Tool only,
    WITHOUT StaysOnTopHint: the z-order stage decision)."""
    w2 = ProgramatorWindow(handles)
    assert bool(w2.windowFlags() & Qt.WindowType.Tool)


# ------------------------------------------------------------- cameras


def test_cam_snap_dialog_fields(handles):
    """CAM_SNAP dialog: camera spin (int), directory/basename
    edits; result_step round-trips the args."""
    caps_map = {p: h.capabilities for p, h in handles.items()}
    pids = list(handles)

    d = _StepDialog(
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 1, "directory": "d", "basename": "s"}),
        pids, caps_map)
    st = d.result_step()
    assert st.args == {"camera": 1, "directory": "d", "basename": "s"}
    assert d._all_box is None              # needs_pumps=False

    # defaults for a fresh step: camera 0, empty strings (validation
    # at Run will demand directory/basename — by design)
    d2 = _StepDialog(CommandStep(ProcCmd.CAM_SNAP, None), pids, caps_map)
    st2 = d2.result_step()
    assert st2.args["camera"] == 0
    assert st2.args["directory"] == "" and st2.args["basename"] == ""


def test_programator_gets_camera_provider(qapp, handles):
    """The provider lands in the runner; None by default (CAM_SNAP
    rejected at Run — tested in test_runner)."""
    cam = CamStub()
    w = ProgramatorWindow(handles, camera_provider=lambda i: cam)
    assert w._runner._camera_provider(0) is cam
    w2 = ProgramatorWindow(handles)
    assert w2._runner._camera_provider is None


def test_run_opens_preview_for_every_camera(qapp, handles):
    """A procedure using cameras 2 and 5 (2 twice): Run raises the
    preview of EACH used camera — once per camera, in step order."""
    w = ProgramatorWindow(handles, camera_provider=lambda i: CamStub())
    w._steps = [
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 2, "directory": "d", "basename": "a"}),
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 5, "directory": "d", "basename": "b"}),
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 2, "directory": "d", "basename": "c"}),
    ]
    view2, view5 = _CamViewStub(), _CamViewStub()
    w._camera_views = {2: view2, 5: view5}    # injected: no real windows
    w._on_run()
    assert view2.brought == 1 and view5.brought == 1   # once each
    w._runner.stop()

    # no provider + no injected windows: no view, Run is safe anyway
    w2 = ProgramatorWindow(handles)
    assert w2._ensure_camera_view(0) is None


def test_show_camera_raises_bound_window(qapp, handles):
    """show_camera (the dialog's live spin hook) raises the window
    of THAT camera (injected; no real window is created here — the
    provider path would need a real service)."""
    w = ProgramatorWindow(handles, camera_provider=lambda i: CamStub())
    view = _CamViewStub()
    w._camera_views = {3: view}
    w.show_camera(3)
    assert view.brought == 1

def test_close_closes_cameras_and_saves_geometry(qapp, handles):
    """closeEvent (session end): every preview WINDOW closes (not
    just the camera — found on hardware), geometry saved, cameras
    released, no stale references left."""
    w = ProgramatorWindow(handles, camera_provider=lambda i: CamStub())

    class _GeoView:
        def __init__(self):
            self.saved = False
            self.cam_closed = False
            self.win_closed = False
            self.preview = types.SimpleNamespace(
                service=types.SimpleNamespace(
                    close_camera=lambda: setattr(self, "cam_closed",
                                                  True)))

        def save_geometry(self):
            self.saved = True

        def close(self):
            self.win_closed = True
            # a real closeEvent does both; the stub mirrors it
            self.save_geometry()
            self.preview.service.close_camera()

    view = _GeoView()
    w._camera_views = {0: view}
    w.close()
    assert view.win_closed and view.saved and view.cam_closed
    assert w._camera_views == {}          # no stale windows

def test_load_opens_camera_previews(qapp, handles):
    """LOADING a procedure with camera steps raises the previews of
    its cameras (found: they only opened at Run)."""
    w = ProgramatorWindow(handles, camera_provider=lambda i: CamStub())
    view2, view5 = _CamViewStub(), _CamViewStub()
    w._camera_views = {2: view2, 5: view5}
    w._steps = [
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 2, "directory": "d", "basename": "a"}),
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 5, "directory": "d", "basename": "b"}),
    ]
    w._open_camera_previews()
    assert view2.brought == 1 and view5.brought == 1