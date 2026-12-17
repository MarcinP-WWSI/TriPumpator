"""ProcedureRunner tests — ported from __main__ (13+1 scenarios).

Each test: fresh handles + fresh runner. wait_for from conftest
(qapp + processEvents). Ivium (12/12b) in SIM — env via .env.
"""

from __future__ import annotations

import os

import pytest
from PyQt6.QtCore import pyqtSignal, QObject

from core.pump.base import Op, PumpStatus
from core.pump.demo import DemoDriver
from core.proc.runner import ProcedureRunner
from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd,
)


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

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._s, name)

    def submit(self, op, **kw):
        self.ops.append((op, kw))
        return True

    def validate_rate(self, v, u):
        return None


@pytest.fixture
def handles():
    demo = DemoDriver.capabilities
    return {1: FakeHandle(demo), 2: FakeHandle(demo)}


class RunnerHarness:
    """Runner + listeners per test (zero shared state)."""

    def __init__(self, handles):
        self.handles = handles
        self.r = ProcedureRunner(handles)
        self.seen: list = []
        self.finished: list = []
        self.errors: list = []
        self.stopped: list = []
        self.r.step_changed.connect(
            lambda i, t, s: self.seen.append((i, s)))
        self.r.finished.connect(lambda: self.finished.append(True))
        self.r.error.connect(self.errors.append)
        self.r.stopped.connect(lambda: self.stopped.append(True))


@pytest.fixture
def hh(handles):
    return RunnerHarness(handles)


def test_start_wait_stop(hh, wait_for):
    """1/1a/1b: START -> WAIT 1 s -> STOP; step order + countdown."""
    h1, h2 = hh.handles[1], hh.handles[2]
    proc = [
        CommandStep(ProcCmd.START, None),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 1.0}),
        CommandStep(ProcCmd.STOP, (1,)),
    ]
    assert hh.r.run(proc)
    assert h1.ops[-1] == (Op.START, {}) and h2.ops[-1] == (Op.START, {})
    assert hh.r.is_running() and hh.r.is_waiting()
    assert wait_for(lambda: hh.finished == [True])
    assert h1.ops[-1] == (Op.STOP, {})
    assert h2.ops[-1] == (Op.START, {})
    assert hh.seen[0][1] == "Start pumps [all]"
    first_seen = []
    for i, s in hh.seen:
        if i not in first_seen:
            first_seen.append(i)
    assert first_seen == [0, 1, 2], f"order: {hh.seen}"
    waits = [s for i, s in hh.seen if "s left" in s]
    assert waits, f"no countdown in {hh.seen}"


def test_loop_x2(hh, wait_for):
    """2. Loop ×2: CLEAR, [START, STOP]×2, PURGE."""
    h1 = hh.handles[1]
    proc2 = [
        CommandStep(ProcCmd.CLEAR_DISPENSED, None),
        LoopStartStep(2),
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        CommandStep(ProcCmd.STOP, (1,)),
        LoopEndStep(),
        CommandStep(ProcCmd.PURGE, (1,)),
    ]
    assert hh.r.run(proc2)
    assert wait_for(lambda: hh.finished == [True])
    starts = [op for op, _ in h1.ops if op is Op.START]
    assert len(starts) == 2
    purges = [op for op, _ in h1.ops if op is Op.PURGE]
    assert len(purges) == 1
    seq = [op for op, _ in h1.ops if op is not Op.STOP]
    assert seq == [Op.CLEAR_DISPENSED, Op.START, Op.START, Op.PURGE]


def test_nested_loops(hh, wait_for):
    """3. Nested ×2/×2: START×2, STOP×2, WAIT×4."""
    h1 = hh.handles[1]
    proc3 = [
        LoopStartStep(2),
        CommandStep(ProcCmd.START, (1,)),
        LoopStartStep(2),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        LoopEndStep(),
        CommandStep(ProcCmd.STOP, (1,)),
        LoopEndStep(),
    ]
    assert hh.r.run(proc3)
    assert wait_for(lambda: hh.finished == [True])
    starts = [op for op, _ in h1.ops if op is Op.START]
    stops = [op for op, _ in h1.ops if op is Op.STOP]
    waits = [s for i, s in hh.seen if "Wait" in s]
    assert len(starts) == 2 and len(stops) == 2
    assert len(waits) == 4


def test_stop_during_wait(handles, wait_for):
    """4. Stop during WAIT: interrupted, no finish."""
    fin, stopped = [], []
    r2 = ProcedureRunner(handles)
    r2.finished.connect(lambda: fin.append(True))
    r2.stopped.connect(lambda: stopped.append(True))
    r2.error.connect(lambda e: None)
    assert r2.run([
        CommandStep(ProcCmd.START, None),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 5.0}),
        CommandStep(ProcCmd.STOP, None),
    ])
    assert r2.is_running() and r2.is_waiting()
    r2.stop()
    assert stopped == [True] and fin == []
    assert not r2.is_running() and not r2.is_waiting()


def test_run_after_stop_validation_empty(handles, wait_for):
    """5. Run after a stop; validation error; empty -> finish."""
    fin, errors = [], []
    r2 = ProcedureRunner(handles)
    r2.finished.connect(lambda: fin.append(True))
    r2.error.connect(errors.append)
    r2.stopped.connect(lambda: None)
    assert r2.run([CommandStep(ProcCmd.START, (1,))])
    assert wait_for(lambda: fin == [True])
    handles[1].ops.clear()
    n0 = len(errors)
    assert not r2.run(
        [CommandStep(ProcCmd.SET_RATE, (1,), {"value": 1})])  # no unit
    assert len(errors) > n0
    fin.clear()
    assert r2.run([])
    assert wait_for(lambda: fin == [True])


def test_wait_at_min_bound(handles, wait_for):
    """6. WAIT at the MIN_WAIT_S bound (short, no countdown asserts)."""
    fin = []
    r2 = ProcedureRunner(handles)
    r2.finished.connect(lambda: fin.append(True))
    r2.error.connect(lambda e: None)
    r2.stopped.connect(lambda: None)
    assert r2.run([
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        CommandStep(ProcCmd.STOP, (1,)),
    ])
    assert wait_for(lambda: fin == [True])


def test_stopped_gate_with_countdown(hh, wait_for):
    """7. STOPPED gate + timeout countdown in the status text."""
    h1, h2 = hh.handles[1], hh.handles[2]
    proc4 = [
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=5.0),
        CommandStep(ProcCmd.START, (2,)),
    ]
    assert hh.r.run(proc4)
    assert hh.r.is_running() and not hh.r.is_waiting()
    h1._s.status.emit(PumpStatus(running=True))
    assert wait_for(
        lambda: any("timeout:" in s and "s left" in s
                    for _, s in hh.seen),
        timeout=2.0), "no timeout countdown ticks"
    h1._s.status.emit(PumpStatus(running=False))
    assert wait_for(lambda: hh.finished == [True])
    assert h2.ops[-1] == (Op.START, {})


def test_gate_timeout_error(handles, wait_for):
    """8. Timeout error: gate not met -> error+stop."""
    fin, stopped, errors = [], [], []
    r4 = ProcedureRunner(handles)
    r4.finished.connect(lambda: fin.append(True))
    r4.stopped.connect(lambda: stopped.append(True))
    r4.error.connect(errors.append)
    assert r4.run([
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=0.2),
    ])
    assert wait_for(lambda: stopped == [True])
    assert any("not met" in e for e in errors)
    assert fin == []


def test_gate_timeout_continue(handles, wait_for):
    """9. Timeout continue: policy keeps going."""
    fin, errors = [], []
    r5 = ProcedureRunner(handles)
    r5.finished.connect(lambda: fin.append(True))
    r5.error.connect(errors.append)
    r5.stopped.connect(lambda: None)
    assert r5.run([
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=0.2,
                     on_timeout="continue"),
        CommandStep(ProcCmd.STOP, (2,)),
    ])
    assert wait_for(lambda: fin == [True])
    assert handles[2].ops[-1] == (Op.STOP, {})


def test_dispensed_gate(handles, wait_for):
    """10. DISPENSED_GE: a physical value releases the gate."""
    h2 = handles[2]
    fin = []
    r6 = ProcedureRunner(handles)
    r6.finished.connect(lambda: fin.append(True))
    r6.error.connect(lambda e: None)
    r6.stopped.connect(lambda: None)
    assert r6.run([
        CommandStep(ProcCmd.START, (2,)),
        ConditionStep(CondCmd.DISPENSED_GE, 2,
                      {"value": 1.0, "unit": "mL"}, timeout_s=5.0),
    ])
    h2._s.status.emit(PumpStatus(running=True, dispensed=0.5,
                                 dispensed_unit="mL"))
    assert r6.is_running()
    h2._s.status.emit(PumpStatus(running=True, dispensed=1500.0,
                                 dispensed_unit="µL"))
    assert wait_for(lambda: fin == [True])


def test_foreign_pump_does_not_release(handles):
    """11. A foreign pump's status does not release the gate (pid
    mismatch)."""
    fin = []
    r7 = ProcedureRunner(handles)
    r7.finished.connect(lambda: fin.append(True))
    r7.error.connect(lambda e: None)
    r7.stopped.connect(lambda: None)
    assert r7.run([
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=30.0),
    ])
    handles[2]._s.status.emit(PumpStatus(running=False))  # pump 2 — wrong one
    assert r7.is_running()
    r7.stop()
    assert not r7.is_running()

@pytest.fixture
def imf_file(tmp_path):
    """An .imf file for MEAS_START (the fake does not read contents)."""
    f = tmp_path / "runner_test.imf"
    f.write_text("fake imf", "utf-8")
    return f


def test_meas_start_and_gates(hh, wait_for, imf_file):
    """12. MEAS_START (thread) + MEAS_* gates + points in status."""
    from Automation import ivium_measurement as iv
    h1 = hh.handles[1]

    # TEST timings set on the INSTANCE — not env (the fake reads env
    # once, at import; the test must be deterministic regardless of
    # .env):
    # STARTUP 0.6 => the RUNNING gate hangs > 1 tick (points visible);
    # PREPHASE 0.4 + DURATION 1.2 => measurement ends ~2.2 s < the
    # FINISHED gate timeout (10 s) => the procedure REACHES finished.
    iv.sim.startup_delay = 0.6
    iv.sim.prephase_s = 0.4
    iv.sim.duration_s = 1.2
    iv.sim.total_points = 40
    iv.sim.fail_mode = ""
    iv.sim.reset()
    iv.shutdown(abort=False)

    proc_m = [
        CommandStep(ProcCmd.MEAS_START, None,
                    {"file_path": str(imf_file)}),
        ConditionStep(CondCmd.MEAS_RUNNING, None, timeout_s=5.0),
        ConditionStep(CondCmd.MEAS_FINISHED, None, timeout_s=10.0),
        CommandStep(ProcCmd.START, (1,)),
    ]
    assert hh.r.run(proc_m)
    assert wait_for(lambda: hh.finished == [True], timeout=15.0)
    assert ("start_method",
            str(imf_file).replace("\\", "/")) in iv.sim.calls
    assert h1.ops[-1] == (Op.START, {})
    pts_states = [s for i, s in hh.seen if "points:" in s]
    assert pts_states, f"no 'points:' in statuses: {hh.seen}"
    assert any("started" in s for i, s in hh.seen)
    assert not hh.r.is_running()
    iv.shutdown(abort=False)


def test_meas_start_fail_stops_procedure(hh, wait_for, imf_file):
    """12b. Measurement start fails -> _fail from the thread; the
    gate holds back finish."""
    from Automation import ivium_measurement as iv
    iv.sim.fail_mode = "start"
    iv.sim.reset()
    h1 = hh.handles[1]
    assert hh.r.run([
        CommandStep(ProcCmd.MEAS_START, None,
                    {"file_path": str(imf_file)}),
        ConditionStep(CondCmd.MEAS_RUNNING, None, timeout_s=5.0),
        CommandStep(ProcCmd.START, (1,)),
    ])
    assert wait_for(lambda: hh.stopped == [True], timeout=5.0)
    assert any("failed to start" in e for e in hh.errors)
    assert hh.finished == []          # the gate held back finish
    assert not hh.r.is_running()
    iv.sim.fail_mode = ""
    iv.shutdown(abort=False)


def test_gate_seq_threshold(wait_for):
    """13. Responses to arming-series commands (seq == threshold) are
    filtered out; only a poll past the series (seq > threshold)
    has a voice."""
    import queue as _queue

    demo = DemoDriver.capabilities

    class SeqFake(FakeHandle):
        def __init__(self, caps):
            super().__init__(caps)
            self._seq = 0
            self._q = _queue.Queue()

        def status_seq(self):
            return self._seq

        def pending_status(self):
            return self._q.qsize()

        def submit(self, op, **kw):
            self.ops.append((op, kw))
            self._q.put((op, kw))
            return True

    hs = SeqFake(demo)
    hs._seq = 3                    # history: 3 polls before the procedure
    fin = []
    r10 = ProcedureRunner({1: hs})
    r10.finished.connect(lambda: fin.append(True))
    r10.error.connect(lambda e: None)
    r10.stopped.connect(lambda: None)
    assert r10.run([
        CommandStep(ProcCmd.START, (1,)),       # series = 1 command
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=10.0),
    ])
    # arming: threshold = 3 (counter) + 1 (queue) = 4
    stale = PumpStatus(running=False)
    stale.seq = 4                  # series response == threshold
    hs._s.status.emit(stale)
    assert r10.is_running(), "series response released the gate!"
    for run_, seq in ((True, 5), (False, 6)):
        st13 = PumpStatus(running=run_)
        st13.seq = seq
        hs._s.status.emit(st13)
    assert wait_for(lambda: fin == [True])

def test_loop_counter_in_status(handles, wait_for):
    """Loop counter in step status: [Loop c/t] per UX decision #2."""
    seen, fin = [], []
    r = ProcedureRunner(handles)
    r.step_changed.connect(lambda i, t, s: seen.append((i, s)))
    r.finished.connect(lambda: fin.append(True))
    r.error.connect(lambda e: None)
    r.stopped.connect(lambda: None)
    proc = [
        LoopStartStep(3),
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        LoopEndStep(),
    ]
    assert r.run(proc)
    assert wait_for(lambda: fin == [True])
    starts = [s for _, s in seen
              if "Start pumps" in s and "[Loop" in s]
    assert len(starts) == 3
    assert any("[Loop 1/3]" in s for s in starts)
    assert any("[Loop 2/3]" in s for s in starts)
    assert any("[Loop 3/3]" in s for s in starts)

    ends = [s for _, s in seen if "END LOOP" in s]
    assert len(ends) == 3
    assert "[Loop 1/3]" in ends[0]
    assert "[Loop 2/3]" in ends[1]
    assert "[Loop 3/3]" in ends[2]

    loop_starts = [s for _, s in seen if "LOOP ×3" in s]
    assert loop_starts and "[Loop 1/3]" in loop_starts[0]


def test_flow_accumulates_despite_clear(handles, wait_for):
    """Cycle [mL]: accumulation CLD-proof (baseline carried over)."""
    flow_snap: list = []
    fin: list = []
    r = ProcedureRunner(handles)
    r.flow_progress.connect(lambda f: flow_snap.append(dict(f)))
    r.finished.connect(lambda: fin.append(True))
    r.error.connect(lambda e: None)
    r.stopped.connect(lambda: None)
    h1 = handles[1]
    proc = [
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=5.0),
    ]
    assert r.run(proc)
    # simulation: the pump dispensed 2.5 mL, then CLD (drop to 0)
    h1._s.status.emit(PumpStatus(running=True, dispensed=1.0,
                                 dispensed_unit="mL"))
    h1._s.status.emit(PumpStatus(running=True, dispensed=2.5,
                                 dispensed_unit="mL"))
    h1._s.status.emit(PumpStatus(running=False, dispensed=0.0,
                                 dispensed_unit="mL"))  # CLD on the pump
    # CLD does not subtract: flow holds 1.5 (1.0->2.5 = +1.5)
    assert wait_for(lambda: flow_snap
                    and abs(flow_snap[-1][1] - 1.5) < 1e-6), \
        flow_snap[-3:] if len(flow_snap) >= 3 else flow_snap
    # stop via the gate (not an error)
    assert wait_for(lambda: fin == [True])

class FakeCamService(QObject):
    """A CameraService stand-in: the signal API without a thread.
    Scriptable failures; calls recorded. Direct emits — the runner
    slots run in the same (GUI) thread, like the real queued
    delivery ends up. current_index() mirrors the service contract
    (the CAM_SNAP match key)."""

    photo_saved = pyqtSignal(object)
    capture_failed = pyqtSignal(str)
    camera_opened = pyqtSignal(int, int, int)
    error_occurred = pyqtSignal(str)

    def __init__(self, *, is_open=False, fail_open=False,
                 fail_capture=False, current=None):
        super().__init__()
        self.is_open = is_open
        self.fail_open = fail_open
        self.fail_capture = fail_capture
        # the index of the "open" camera; when is_open and None,
        # default 0 (a preview left camera 0 open)
        self.current = 0 if (is_open and current is None) else current
        self.calls: list = []

    def is_camera_open(self):
        return self.is_open

    def current_index(self):
        return self.current

    def open_camera(self, index, resolution=None):
        self.calls.append(("open", index))
        if self.fail_open:
            self.error_occurred.emit(
                f"Cannot open camera index {index}.")
            return
        self.is_open = True
        self.current = index
        self.camera_opened.emit(index, 640, 480)

    def request_capture(self, directory, basename, start=1, step=1,
                        quality=95):
        self.calls.append(("capture", directory, basename))
        if self.fail_capture:
            self.capture_failed.emit(
                "No frame available yet (warm-up?).")
        else:
            self.photo_saved.emit(f"{directory}/{basename}.jpg")


_CAM_ARGS = {"camera": 0, "directory": "d", "basename": "shot"}


def _cam_runner(cam, wait_for):
    h = FakeHandle(DemoDriver.capabilities)
    r = ProcedureRunner({1: h}, camera_provider=lambda i: cam)
    fin, errs, stopped = [], [], []
    r.finished.connect(lambda: fin.append(True))
    r.error.connect(errs.append)
    r.stopped.connect(lambda: stopped.append(True))
    return r, h, fin, errs, stopped


def test_cam_snap_saved(wait_for):
    """CAM_SNAP on an open camera: photo_saved releases the step;
    the procedure continues (STOP lands AFTER the snapshot)."""
    cam = FakeCamService(is_open=True)
    r, h, fin, errs, stopped = _cam_runner(cam, wait_for)
    assert r.run([CommandStep(ProcCmd.CAM_SNAP, None, dict(_CAM_ARGS)),
                  CommandStep(ProcCmd.STOP, (1,))])
    assert wait_for(lambda: fin == [True])
    assert ("capture", "d", "shot") in cam.calls
    assert h.ops[-1] == (Op.STOP, {})          # advanced past CAM_SNAP
    assert errs == []


def test_cam_snap_opens_camera_first(wait_for):
    """A closed camera: CAM_SNAP opens it (arg camera=0), waits for
    camera_opened, THEN captures."""
    cam = FakeCamService(is_open=False)
    r, h, fin, errs, stopped = _cam_runner(cam, wait_for)
    assert r.run([CommandStep(ProcCmd.CAM_SNAP, None, dict(_CAM_ARGS)),
                  CommandStep(ProcCmd.STOP, (1,))])
    assert wait_for(lambda: fin == [True])
    assert ("open", 0) in cam.calls
    assert ("capture", "d", "shot") in cam.calls
    # open BEFORE capture
    assert cam.calls.index(("open", 0)) < \
        cam.calls.index(("capture", "d", "shot"))


def test_cam_snap_capture_fails(wait_for):
    cam = FakeCamService(is_open=True, fail_capture=True)
    r, h, fin, errs, stopped = _cam_runner(cam, wait_for)
    assert r.run([CommandStep(ProcCmd.CAM_SNAP, None, dict(_CAM_ARGS))])
    assert wait_for(lambda: stopped == [True])
    assert any("snapshot failed" in e for e in errs)
    assert fin == []                    # the gate-back held finish


def test_cam_snap_open_fails(wait_for):
    cam = FakeCamService(is_open=False, fail_open=True)
    r, h, fin, errs, stopped = _cam_runner(cam, wait_for)
    assert r.run([CommandStep(ProcCmd.CAM_SNAP, None, dict(_CAM_ARGS))])
    assert wait_for(lambda: stopped == [True])
    assert any("snapshot failed" in e for e in errs)
    assert fin == []


def test_cam_snap_without_service_rejected(wait_for):
    """No camera service (tests, old callers) -> the run is
    REJECTED at validation, nothing hangs."""
    r = ProcedureRunner({1: FakeHandle(DemoDriver.capabilities)})
    errs: list = []
    r.error.connect(errs.append)
    r.finished.connect(lambda: None)
    r.stopped.connect(lambda: None)
    assert not r.run([CommandStep(ProcCmd.CAM_SNAP, None,
                                  dict(_CAM_ARGS))])
    assert any("camera" in e for e in errs)
    assert not r.is_running()

def test_cam_snap_switches_from_other_camera(wait_for):
    """The preview window left camera 3 open; the step wants 0 —
    the runner REOPENS the requested one (the current_index
    match), then captures."""
    cam = FakeCamService(is_open=True, current=3)
    r, h, fin, errs, stopped = _cam_runner(cam, wait_for)
    assert r.run([CommandStep(ProcCmd.CAM_SNAP, None, dict(_CAM_ARGS)),
                  CommandStep(ProcCmd.STOP, (1,))])
    assert wait_for(lambda: fin == [True])
    assert ("open", 0) in cam.calls             # switch to the step's
    assert ("capture", "d", "shot") in cam.calls
    assert cam.current == 0

def test_cam_snap_multi_camera_no_reopens(wait_for):
    """Two cameras, each in its own service (the provider resolves
    per index): steps on cam 0 and cam 1 run WITHOUT any reopen of
    the other one (the ping-pong regression found on hardware)."""
    cam0 = FakeCamService(is_open=True, current=0)
    cam1 = FakeCamService(is_open=True, current=1)
    services = {0: cam0, 1: cam1}
    h = FakeHandle(DemoDriver.capabilities)
    r = ProcedureRunner({1: h}, camera_provider=lambda i: services[i])
    fin, errs, stopped = [], [], []
    r.finished.connect(lambda: fin.append(True))
    r.error.connect(errs.append)
    r.stopped.connect(lambda: stopped.append(True))
    assert r.run([
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 0, "directory": "d", "basename": "a"}),
        CommandStep(ProcCmd.CAM_SNAP, None,
                    {"camera": 1, "directory": "d", "basename": "b"}),
    ])
    assert wait_for(lambda: fin == [True])
    # both cameras took their shot — and NEITHER was reopened
    assert ("capture", "d", "a") in cam0.calls
    assert ("capture", "d", "b") in cam1.calls
    assert ("open", 0) not in cam0.calls      # was already open
    assert ("open", 1) not in cam1.calls