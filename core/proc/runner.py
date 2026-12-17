"""Procedure runner of the Programator: executes steps without its own
thread, except the IviumSoft measurement start (blocks ~3 s — a
one-shot thread).

Design: the runner lives in the GUI thread; its work is PumpHandle
.submit (thread-safe) and QTimer. IviumSoft steps:
  MEAS_START   -> ivium.start(path) in a one-shot thread (GUI never
  MEAS_RUNNING -> freezes); gates evaluated by a 0.5 s tick (Ivium
  MEAS_FINISHED   does not push statuses like pumps do)

Camera steps (CAM_SNAP) BLOCK the procedure until the snapshot is
saved. MULTI-CAMERA contract: the runner holds a camera PROVIDER —
callable(index) -> a service bound to that index (the CameraManager
'one camera = one thread' pattern). Each service's signals are
hooked lazily on first use; a camera opened once STAYS open — no
reopen ping-pong (the two-camera slowness found on hardware).
A closed camera is opened first; safety timeout CAM_SNAP_TIMEOUT_S.

Step status (step_changed signal) is REFRESHED every 250 ms:
  WAIT          -> "... — X s left"             (countdown)
  pump gate     -> "... — timeout: X s left"
  MEAS_* gate   -> "... — points: N | timeout: X s left"

Loops: index + counter stack. States: idle -> running ->
finished | stopped. Ivium imported LAZILY (SIM is read at import
time — the env must be set before first use in the process).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.pump.base import Op, PumpStatus, to_ml
from core.pump.worker import PumpHandle
from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd, describe, validate,
)

MAX_TOTAL_STEPS = 100_000    # guard against runaway loops
MEAS_TICK_MS = 500           # tick for evaluating MEAS gates
STATUS_TICK_MS = 250         # tick for countdown/points in step status
CAM_SNAP_TIMEOUT_S = 30.0    # safety: photo must land within this

MEAS_CONDS = (CondCmd.MEAS_RUNNING, CondCmd.MEAS_FINISHED)

_CMD_TO_OP = {
    ProcCmd.START: (Op.START, {}),
    ProcCmd.STOP: (Op.STOP, {}),
    ProcCmd.PURGE: (Op.PURGE, {}),
    ProcCmd.SET_RATE: (Op.SET_RATE, ("value", "unit")),
    ProcCmd.SET_DIRECTION: (Op.SET_DIRECTION, ("direction",)),
    ProcCmd.SET_TARGET_VOLUME: (Op.SET_TARGET_VOLUME, ("volume", "unit")),
    ProcCmd.SET_TARGET_TIME: (Op.SET_TARGET_TIME, ("seconds",)),
    ProcCmd.SET_DIAMETER: (Op.SET_DIAMETER, ("mm",)),
    ProcCmd.SET_FORCE: (Op.SET_FORCE, ("percent",)),
    ProcCmd.CLEAR_DISPENSED: (Op.CLEAR_DISPENSED, {}),
}


def _ivium():
    """Import ivium_measurement (lazy — SIM read at import time)."""
    from Automation import ivium_measurement
    return ivium_measurement


class ProcedureRunner(QObject):
    step_changed = pyqtSignal(int, int, str)   # (index, total, step text)
    finished = pyqtSignal()
    stopped = pyqtSignal()
    error = pyqtSignal(str)
    meas_started = pyqtSignal(int, int, str)  # from the start thread
    meas_failed = pyqtSignal(str)  # from the start thread
    flow_progress = pyqtSignal(dict)

    def __init__(self, handles: dict[int, PumpHandle],
                 camera_provider=None, parent=None):
        super().__init__(parent)
        self._handles = dict(handles)       # pid -> handle (snapshot)
        self._steps: list = []
        self._pos = -1                       # current step index
        self._loop_stack: list[list] = []    # [start_idx, remaining]
        self._running = False
        # WAIT
        self._timer: QTimer | None = None          # single-shot: WAIT end
        self._wait_deadline: float | None = None    # monotonic

        self._flow: dict[int, float] = {}  # pid -> mL in this procedure
        self._flow_offset: dict[int, float] = {}  # pid -> mL before start

        # gates
        self._cond: tuple[ConditionStep, float] | None = None
        self._cond_seq0 = 0
        self._cond_timer: QTimer | None = None     # single-shot: gate timeout
        self._tick_timer: QTimer | None = None     # tick for MEAS gates
        self.meas_started.connect(self._on_meas_started)
        self.meas_failed.connect(self._on_meas_failed)
        # step status (countdown / points)
        self._status_timer: QTimer | None = None
        # listening to statuses of ALL pumps (live gate evaluation)
        self._relays: list = []
        for pid, h in self._handles.items():
            relay = _CondRelay(pid, self)
            h.status.connect(relay.on_status)
            self._relays.append(relay)

        # camera (CAM_SNAP): PROVIDER callable(index) -> a service of
        # that camera. None = camera steps rejected at Run. Services'
        # signals are hooked lazily on first use (per camera).
        self._camera_provider = camera_provider
        self._cam_services: list = []     # services with signals hooked
        self._cam_step: CommandStep | None = None
        self._cam_pending: str | None = None   # "opening" | "capturing"
        self._cam_timer: QTimer | None = None

    # ------------------------------------------------------------- API

    def is_running(self) -> bool:
        return self._running

    def is_waiting(self) -> bool:
        """True while the procedure is paused on a WAIT (timer active)."""
        return self._timer is not None

    def run(self, steps: list) -> bool:
        """Validate and execute a procedure. False = rejected."""
        if self._running:
            self.error.emit("runner already running")
            return False
        caps = {pid: h.capabilities for pid, h in self._handles.items()}
        errs = validate(steps, caps)
        if errs:
            self.error.emit(";\n".join(errs))
            return False
        if self._camera_provider is None and any(
                isinstance(s, CommandStep) and s.cmd is ProcCmd.CAM_SNAP
                for s in steps):
            self.error.emit("camera service not available — "
                            "CAM_SNAP steps require a camera")
            return False
        self._steps = list(steps)
        self._pos = -1
        self._loop_stack = []
        self._running = True
        self._flow = {pid: 0.0 for pid in self._handles}
        self._flow_offset = {pid: None for pid in self._handles}
        self._advance()
        return True

    def stop(self) -> None:
        """Abort the run: tears down WAIT/gate/camera/status ticker,
        sends nothing to pumps or IviumSoft."""
        if not self._running:
            return
        self._running = False
        self._leave_condition()
        self._stop_wait()
        self._clear_camera_step()
        self._stop_status_ticker()
        self.stopped.emit()

    # ------------------------------------------------------------ engine

    def _advance(self) -> None:
        """Execute steps until a WAIT/gate/camera/end."""
        if not self._running:
            return
        guard = 0
        while self._running:
            guard += 1
            if guard > MAX_TOTAL_STEPS:
                self._fail(f"step limit exceeded "
                           f"({MAX_TOTAL_STEPS}) — aborting")
                return
            self._pos += 1
            if self._pos >= len(self._steps):
                self._running = False
                self._stop_status_ticker()
                self.finished.emit()
                return
            step = self._steps[self._pos]
            if isinstance(step, LoopStartStep):
                # [start_idx, remaining, total, current]; current=1:
                # the first iteration starts RIGHT AFTER LoopStart
                self._loop_stack.append(
                    [self._pos, step.count, step.count, 1])
                self._emit_progress(step)
                continue
            if isinstance(step, LoopEndStep):
                self._emit_progress(step)
                if not self._loop_stack:
                    self._fail("loop without start")  # fail-safe
                    return
                top = self._loop_stack[-1]
                top[1] -= 1
                if top[1] > 0:
                    top[3] += 1  # entering the next iteration
                    self._pos = top[0]  # jump behind LoopStart
                else:
                    self._loop_stack.pop()
                continue
            if isinstance(step, ConditionStep):
                self._emit_progress(step)
                self._enter_condition(step)
                return                          # _advance from timer/status
            # CommandStep
            self._emit_progress(step)
            if step.cmd is ProcCmd.WAIT:
                self._start_wait(float(step.args["seconds"]))
                return                          # _advance from timer
            if step.cmd is ProcCmd.CAM_SNAP:
                self._start_camera_snap(step)
                return              # _advance from photo_saved
            self._dispatch(step)

    def _dispatch(self, step: CommandStep) -> None:
        if step.cmd is ProcCmd.MEAS_START:
            self._start_measurement(step)
            return
        op, arg_names = _CMD_TO_OP[step.cmd]
        kw = {name: step.args[name] for name in arg_names}
        pids = list(self._handles) if step.pumps is None \
            else [p for p in step.pumps if p in self._handles]
        for pid in pids:
            self._handles[pid].submit(op, **kw)

    def _fail(self, msg: str) -> None:
        """End with an error (from anywhere, incl. a thread)."""
        self._running = False
        self._leave_condition()
        self._stop_wait()
        self._clear_camera_step()
        self._stop_status_ticker()
        self.error.emit(msg)
        self.stopped.emit()

    # ----------------------------------------------------------- WAIT

    def _start_wait(self, seconds: float) -> None:
        self._wait_deadline = time.monotonic() + seconds
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_wait_done)
        self._timer.start(int(seconds * 1000))
        self._start_status_ticker()

    def _stop_wait(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        self._wait_deadline = None

    def _on_wait_done(self) -> None:
        self._stop_wait()
        self._stop_status_ticker()
        self._advance()

    # -------------------------------------------------- IviumSoft measurement

    def _start_measurement(self, step: CommandStep) -> None:
        """MEAS_START: ivium.start() blocks for ~3 s — one-shot thread.

        The thread NEVER calls runner methods directly (race on fields
        — see meas_started/meas_failed): it emits signals, slots in
        the GUI thread do _fail/step_changed sequentially with
        _advance."""
        path = step.args.get("file_path", "")

        def worker():
            try:
                iv = _ivium()
            except Exception as e:
                self.meas_failed.emit(
                    f"measurement module missing (pyvium/IviumSoft): {e}")
                return
            try:
                iv.start(path)
                self.meas_started.emit(
                    self._pos, len(self._steps),
                    f"{describe(step)} — started")
            except Exception as e:
                self.meas_failed.emit(
                    f"measurement failed to start: {e}")

        threading.Thread(target=worker, daemon=True,
                         name="ivium-start").start()

    def _on_meas_started(self, index: int, total: int, text: str) -> None:
        """Slot in the GUI thread (signal queued from the start thread)."""
        self.step_changed.emit(index, total, text)

    def _on_meas_failed(self, msg: str) -> None:
        """Slot in the GUI thread — _fail sequentially with _advance,
        zero races."""
        self._fail(msg)

    # ------------------------------------------------------- camera (CAM_SNAP)

    def _cam_service_for(self, want: int):
        """The service of camera `want` from the PROVIDER, with its
        signals hooked on first use (per camera — a service created
        by another step earlier in the same procedure is reused)."""
        svc = self._camera_provider(want)
        if svc not in self._cam_services:
            svc.photo_saved.connect(self._on_photo_saved)
            svc.capture_failed.connect(self._on_capture_failed)
            svc.camera_opened.connect(self._on_camera_opened)
            svc.error_occurred.connect(self._on_camera_error)
            self._cam_services.append(svc)
        return svc

    def _start_camera_snap(self, step: CommandStep) -> None:
        """Order a snapshot and HOLD the procedure until the service
        reports the result. The provider hands out the service BOUND
        to the step's camera ('camera' arg, default 0) — a camera
        opened once stays open in its own service, so consecutive
        steps on different cameras do NOT reopen anything (the
        two-camera ping-pong found on hardware)."""
        self._cam_step = step
        self._arm_camera_timeout()
        want = int(step.args.get("camera", 0))
        svc = self._cam_service_for(want)
        if svc.is_camera_open() and svc.current_index() == want:
            self._cam_pending = "capturing"
            self._cam_request()
        else:
            self._cam_pending = "opening"
            svc.open_camera(want)

    def _cam_request(self) -> None:
        s = self._cam_step
        svc = self._cam_service_for(int(s.args.get("camera", 0)))
        svc.request_capture(s.args.get("directory", "."),
                            s.args.get("basename", "snap"))

    def _on_camera_opened(self, index: int, w: int, h: int) -> None:
        """A camera became open — if we were waiting for that, shoot.
        (index/w/h from ANY hooked service; _cam_pending gates.)"""
        if self._cam_pending == "opening":
            self._cam_pending = "capturing"
            self._cam_request()

    def _on_photo_saved(self, path) -> None:
        if self._cam_pending == "capturing":
            step = self._cam_step
            self._clear_camera_step()
            self.step_changed.emit(
                self._pos, len(self._steps),
                f"{self._loop_prefix()}{describe(step)} "
                f"— saved {Path(path).name}")
            self._advance()

    def _on_capture_failed(self, msg: str) -> None:
        if self._cam_pending is not None:
            self._fail(f"camera snapshot failed: {msg}")

    def _on_camera_error(self, msg: str) -> None:
        # error_occurred also fires on an unplugged camera during a
        # normal run — react ONLY while we wait for OUR open
        if self._cam_pending == "opening":
            self._fail(f"camera snapshot failed: {msg}")

    def _arm_camera_timeout(self) -> None:
        self._disarm_camera_timeout()
        self._cam_timer = QTimer(self)
        self._cam_timer.setSingleShot(True)
        self._cam_timer.timeout.connect(self._on_camera_timeout)
        self._cam_timer.start(int(CAM_SNAP_TIMEOUT_S * 1000))

    def _disarm_camera_timeout(self) -> None:
        if self._cam_timer is not None:
            self._cam_timer.stop()
            self._cam_timer.deleteLater()
            self._cam_timer = None

    def _on_camera_timeout(self) -> None:
        if self._cam_pending is not None:
            self._fail(f"camera snapshot timed out after "
                       f"{CAM_SNAP_TIMEOUT_S:g} s")

    def _clear_camera_step(self) -> None:
        self._cam_step = None
        self._cam_pending = None
        self._disarm_camera_timeout()

    # ------------------------------------------------------- gates

    def _enter_condition(self, step: ConditionStep) -> None:
        """Open a gate: timeout always; MEAS_* additionally a tick."""

        self._cond = (step, time.monotonic() + step.timeout_s)
        # THRESHOLD: responses to commands dispatched in THIS SAME
        # _advance series (CLEAR/SET_TARGET/START before the gate) are
        # emitted by the worker AFTER arming — the old threshold (the
        # bare counter) did not catch them (found in procedures3). seq
        # is reserved when dequeued, so the counter covers the op in
        # flight and threshold = counter + qsize is EXACTLY "past the
        # series".
        self._cond_seq0 = 0
        if step.pump is not None:
            h = self._handles.get(step.pump)
            if h is not None and hasattr(h, "status_seq") \
                    and hasattr(h, "pending_status"):
                self._cond_seq0 = h.status_seq() + h.pending_status()
        # gate timeout (ALWAYS — for pumps and for MEAS)
        self._cond_timer = QTimer(self)
        self._cond_timer.setSingleShot(True)
        self._cond_timer.timeout.connect(self._on_cond_timeout)
        self._cond_timer.start(int(step.timeout_s * 1000))

        # evaluation tick — MEAS only (pumps evaluate on statuses)
        if self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer.deleteLater()
            self._tick_timer = None
        if step.cond in MEAS_CONDS:
            self._tick_timer = QTimer(self)
            self._tick_timer.timeout.connect(self._tick)
            self._tick_timer.start(MEAS_TICK_MS)

        self._start_status_ticker()

    def _leave_condition(self) -> None:
        """Close the gate — clean up all three timers."""
        self._cond = None
        for t in (self._cond_timer, self._tick_timer):
            if t is not None:
                t.stop()
                t.deleteLater()
        self._cond_timer = None
        self._tick_timer = None
        self._stop_status_ticker()

    def _tick(self) -> None:
        """Tick evaluating a MEAS gate (every 0.5 s)."""
        if self._cond is None or not self._running:
            return
        step, _ = self._cond
        try:
            iv = _ivium()
            if step.cond is CondCmd.MEAS_RUNNING:
                met = iv.is_running()
            elif step.cond is CondCmd.MEAS_FINISHED:
                met = iv.is_finished()
            else:
                return
        except Exception:
            return          # temporary comms loss — next tick in 0.5 s
        if met:
            self._leave_condition()
            self._advance()

    def _on_pump_status(self, pid: int, st: PumpStatus) -> None:
        # "Cycle": accumulate on EVERY status (not only for gates)
        if self._running:
            self._accumulate_flow(pid, st)
            self.flow_progress.emit(dict(self._flow))
        if self._cond is None or not self._running:
            return
        step, _ = self._cond
        if step.pump != pid:
            return
        if st.seq is not None and st.seq <= self._cond_seq0:
            return

        if self._cond_met(step, st):
            self._leave_condition()
            self._advance()

    @staticmethod
    def _cond_met(step: ConditionStep, st: PumpStatus) -> bool:
        match step.cond:
            case CondCmd.STOPPED:
                return st.running is False
            case CondCmd.RUNNING:
                return st.running is True
            case CondCmd.ALARM:
                return st.alarm is not None
            case CondCmd.DISPENSED_GE:
                if st.dispensed is None:
                    return False
                target = to_ml(float(step.args["value"]),
                               step.args.get("unit"))
                have = to_ml(st.dispensed, st.dispensed_unit)
                return have >= target
        return False

    def _on_cond_timeout(self) -> None:
        step, _ = self._cond if self._cond else (None, 0.0)
        self._leave_condition()
        if not self._running or step is None:
            return
        if step.on_timeout == "continue":
            self._advance()  # policy: keep going
        else:
            self._fail(f"condition '{describe(step)}' not met after "
                       f"{step.timeout_s:g} s")

    # --------------------------------------------- step status (ticker)

    def _start_status_ticker(self) -> None:
        self._stop_status_ticker()
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._on_status_tick)
        self._status_timer.start(STATUS_TICK_MS)

    def _stop_status_ticker(self) -> None:
        if self._status_timer is not None:
            self._status_timer.stop()
            self._status_timer.deleteLater()
            self._status_timer = None

    def _on_status_tick(self) -> None:
        """Refresh the status of the CURRENT step (countdown/points)."""
        if not self._running or self._status_timer is None:
            return
        if not 0 <= self._pos < len(self._steps):
            return
        step = self._steps[self._pos]
        text = self._status_text(step)
        if text is not None:
            self.step_changed.emit(self._pos, len(self._steps), text)

    def _status_text(self, step) -> str | None:
        base = f"{self._loop_prefix()}{describe(step)}"
        if isinstance(step, CommandStep) and step.cmd is ProcCmd.WAIT:
            left = self._left_of(self._wait_deadline)
            return f"{base} — {left:.0f} s left"
        if isinstance(step, ConditionStep):
            _, deadline = self._cond if self._cond else (None, None)
            left = self._left_of(deadline)
            if step.cond in MEAS_CONDS:
                pts = None
                try:
                    pts = _ivium().get_point_count()
                except Exception:
                    pass
                pts_s = f"points: {pts}" if pts is not None \
                    else "points: ?"
                return f"{base} — {pts_s} | timeout: {left:.0f} s left"
            return f"{base} — timeout: {left:.0f} s left"
        return None

    @staticmethod
    def _left_of(deadline: float | None) -> float:
        if deadline is None:
            return 0.0
        return max(0.0, deadline - time.monotonic())

    def _accumulate_flow(self, pid: int, st: PumpStatus) -> None:
        """Cycle [mL]: total flow in the procedure, CLD-proof.

        Baseline from the first status (offset); the delta adds to
        _flow. When a pump resets its counter (CLD/DIA in the
        procedure), dispensed drops below the offset — we move the
        baseline (zeros are NOT subtracted: 'what was dispensed'
        only counts upward).
        """
        if st.dispensed is None or pid not in self._flow:
            return
        ml = to_ml(st.dispensed, st.dispensed_unit)
        off = self._flow_offset.get(pid)
        if off is None:
            self._flow_offset[pid] = ml  # baseline from 1st status
            return
        if ml < off:  # counter reset on the pump
            self._flow_offset[pid] = ml  # new baseline
            return
        self._flow[pid] += ml - off
        self._flow_offset[pid] = ml

    def _emit_progress(self, step) -> None:
        """Emit: '[Loop c/t] <description>' (prefix only in a loop).

        The 'Step i/n' numbering is assembled by the Programator from
        the (index, total) of the signal — the runner does not inject
        it (UX pattern: [Loop 3/10] Step 11/20: description).
        """
        text = f"{self._loop_prefix()}{describe(step)}"
        self.step_changed.emit(self._pos, len(self._steps), text)

    def _loop_prefix(self) -> str:
        """Prefix of the current (innermost) loop: '[Loop c/t] ' or ''.
        Protocol token between runner and Programator — stays
        untranslated by design."""
        if not self._loop_stack:
            return ""
        _, _, total, current = self._loop_stack[-1]
        return f"[Loop {current}/{total}] "


class _CondRelay(QObject):
    """Status relay of one pump to the runner (GUI thread)."""

    def __init__(self, pid: int, runner: "ProcedureRunner"):
        super().__init__()
        self._pid = pid
        self._runner = runner

    def on_status(self, st: PumpStatus) -> None:
        self._runner._on_pump_status(self._pid, st)