"""Session: wires pumps (handles), pump windows and the main panel.

Lifecycle:
    Session()           — construction (pump_factory: a test seam)
    start(config)       — pumps + windows + MainPanel; worker threads
                          start AFTER all slots are subscribed
    remove_pump(pid)    — detach the window, close the thread,
                          rebuild the panel
    shutdown_all()      — everything down + session_ended.emit()

Cross-thread routing goes EXCLUSIVELY through _PumpRelay (a QObject
in the GUI thread): bound methods carry thread affinity, so Qt
automatically queues the delivery from the worker thread. Lambdas
on the between-thread path are forbidden (no receiver ->
undefined delivery).
"""

from __future__ import annotations


from collections.abc import Callable
import time
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMessageBox

from core.pump.base import Op, PumpStatus
from core.pump.worker import PumpHandle, make_pump
from ui.device_window import PumpWindow
from ui.main_panel import MainPanel
from ui.programator_window import ProgramatorWindow
from ui.selector_window import JsonSettings


class _PumpRelay(QObject):
    """Relay of one pump: worker thread -> GUI."""

    def __init__(self, pid: int, session: "Session"):
        super().__init__()          # no parent: lifetime via _relays
        self._pid = pid
        self._session = session

    def on_status(self, st: PumpStatus) -> None:
        self._session._on_status(self._pid, st)

    def on_error(self, msg: str) -> None:
        self._session._on_pump_error(self._pid, msg)

    def on_online(self) -> None:
        self._session._set_link(self._pid, True)

    def on_offline(self) -> None:
        self._session._set_link(self._pid, False)

    def on_version(self, v: str) -> None:
        self._session._on_version(self._pid, v)


class Session(QObject):
    session_ended = pyqtSignal()
    safety_alert = pyqtSignal(str)     # SAFETY message to the GUI/panel

    def __init__(self, pump_factory: Callable = make_pump,
                 camera_provider=None, parent=None):
        super().__init__(parent)
        self._factory = pump_factory
        self._camera_provider = camera_provider
        # callable(index) -> a CameraService of that index (the
        # CameraManager 'one camera = one thread' pattern). Passed
        # through to the Programator (runner CAM_SNAP + previews).
        # None = camera procedures rejected at Run. App-scoped
        # (main.py owns the manager); Session never stops it.
        self._pumps: dict[int, PumpHandle] = {}
        self._relays: dict[int, _PumpRelay] = {}
        self._windows: dict[int, PumpWindow] = {}
        self._link_state: dict[int, bool] = {}
        self._last_version: dict[int, str] = {}
        self.main_panel: MainPanel | None = None
        self._programator: ProgramatorWindow | None = None
        self._shutting_down = False
        self._handling_failure = False    # re-entrancy guard (cascade)
        self._settings = JsonSettings()

    # ------------------------------------------------------------- start

    def start(self, config: list) -> None:
        """config from the selector:
        [(port|None, model_id, setup|None), ...]."""
        if self._pumps:
            raise RuntimeError("session already started")

        safe_mode = bool(
            self._settings_value("al1000_safe_mode", False))
        poll_period = float(
            self._settings_value("poll_period", 0.25))

        for pid, item in enumerate(config, start=1):
            port, model_key = item[0], item[1]
            setup = item[2] if len(item) > 2 else None
            try:
                handle = self._factory(port, model_key,
                                       poll_period=poll_period,
                                       safe_mode=safe_mode)
            except Exception:
                self.shutdown_all()
                raise


            relay = _PumpRelay(pid, self)
            handle.status.connect(relay.on_status)
            handle.error.connect(relay.on_error)      # T2: error -> stop
            handle.online.connect(relay.on_online)
            handle.offline.connect(relay.on_offline)
            handle.version.connect(relay.on_version)
            self._relays[pid] = relay

            self._pumps[pid] = handle

            win = PumpWindow(pid, handle, settings=self._settings)
            win.closed.connect(lambda pid=pid: self.remove_pump(pid))
            self._windows[pid] = win
            if (geo := self._stored_geometry(f"pump{pid}")) is not None:
                win.restoreGeometry(geo)  # BEFORE show — knows the frame
            win.show()

            handle.start()                  # thread up LAST

            if setup:
                if "diameter" in setup:
                    handle.submit(Op.SET_DIAMETER, mm=setup["diameter"])
                if "force" in setup:
                    handle.submit(Op.SET_FORCE, percent=setup["force"])

        self.main_panel = MainPanel()
        self.main_panel.set_pumps(
            [(pid, h.capabilities.name)
             for pid, h in sorted(self._pumps.items())])
        for pid, up in self._link_state.items():
            if pid in self._pumps:
                self.main_panel.set_link(pid, up)

        self.main_panel.start_all.connect(self.start_all)
        self.main_panel.stop_all.connect(self.stop_all)
        self.main_panel.end_session.connect(self.shutdown_all)
        self.main_panel.open_programator.connect(self.open_programator)
        self.main_panel.show_safety_report.connect(
            self._show_safety_report)
        self.main_panel.raise_tools.connect(self._raise_tools)
        self.main_panel.clear_failure_requested.connect(
            self.clear_failure)

        # T4->GUI: safety/failure alerts to the panel (banner)
        self.safety_alert.connect(self.main_panel.show_safety_alert)


        if (geo := self._stored_geometry("main")) is not None:
            self.main_panel.restoreGeometry(geo)  # knows the frame
        self.main_panel.show()

    def _raise_tools(self) -> None:
        for win in self._windows.values():
            win.show()
            win.raise_()
            win.activateWindow()
        if self._programator is not None:
            self._programator.show()
            self._programator.raise_()
            self._programator.activateWindow()

    def _settings_value(self, key: str, default):
        """Read from tripumpator.json (test seam: _settings
        swappable)."""
        return self._settings.value(key, default)

    def _save_window_positions(self) -> None:
        """Save window geometries to tripumpator.json (base64
        saveGeometry).

        saveGeometry/restoreGeometry (never manual x,y!): on show of
        a Tool window DWM converts client<->frame and nudges y by
        the frame height (found by print: 46 -> 16 -> -14,
        cumulative). saveGeometry knows the frame — no drift.
        """
        for pid, win in self._windows.items():
            self._settings.setValue(
                f"pump{pid}_geometry",
                win.saveGeometry().toBase64().data().decode("ascii"))
        if self.main_panel is not None:
            self._settings.setValue(
                "main_geometry",
                self.main_panel.saveGeometry().toBase64()
                .data().decode("ascii"))
        if self._programator is not None:
            self._settings.setValue(
                "programator_geometry",
                self._programator.saveGeometry().toBase64()
                .data().decode("ascii"))

    def _stored_geometry(self, key: str) -> bytes | None:
        """A stored geometry (base64 QByteArray from saveGeometry)."""
        b64 = self._settings.value(f"{key}_geometry")
        if not b64 or not isinstance(b64, str):
            return None
        try:
            from PyQt6.QtCore import QByteArray
            return QByteArray.fromBase64(b64.encode("ascii"))
        except Exception:
            return None

    # --------------------------------------------------- global operations

    def start_all(self) -> None:
        # SAF WITHDRAWN: see al1000.py — SAF>0 = Safe Mode = the Basic
        # parser dies. Plan A (protocol_al1000_safe) will restore the
        # arming here.
        for h in self._pumps.values():
            h.submit(Op.START)

    def stop_all(self, drain: bool = False) -> None:
        """STOP to all pumps.

        drain=True: after the submits, WAIT briefly until the
        workers take the STOPs off their queues — called before
        killing threads (T3), because a dead thread will not
        execute a STOP and the pump would be left running.
        The worker always takes a command off the queue before a
        POLL, so a short deadline (1 s) is enough for healthy pumps;
        hanging ones (offline) just exceed the deadline and go down.
        """
        for h in self._pumps.values():
            h.submit(Op.STOP)
        if drain:
            self._drain(deadline_s=1.0)

    def _drain(self, deadline_s: float) -> None:
        """Give the worker threads time to take the STOPs off the
        queues.

        Waits until pending_status()==0 for ALL pumps or the
        deadline. time.sleep in the GUI thread is legal here: the
        workers live in their own threads and do not need our event
        loop to work.
        """
        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            if all(h.pending_status() == 0
                   for h in self._pumps.values()):
                return
            time.sleep(0.02)

    # -------------------------------------------------------- programator

    def open_programator(self) -> None:
        """Show the Programator (one instance per session).

        Geometry via saveGeometry/restoreGeometry — manual x,y is
        re-computed by DWM on every show of a Tool window (y drifts
        by the frame height, cumulatively; found by print
        46->16->-14). restoreGeometry knows the frame — no drift.
        """
        geo = self._stored_geometry("programator")
        if self._programator is None:
            prog = ProgramatorWindow(
                self._pumps, camera_provider=self._camera_provider,
                settings=self._settings)
            prog._runner.finished.connect(self.stop_all)
            prog._runner.stopped.connect(self.stop_all)
            self._programator = prog
        if geo is not None:
            self._programator.restoreGeometry(geo)  # always BEFORE show
        self._programator.show()
        self._programator.raise_()
        self._programator.activateWindow()

    def safety_report(self) -> str:
        """Interval report for SAF: per pump + a suggested SAF."""
        lines = [self.tr(
                     "Safety probe — worst interval of successful "
                     "exchanges:"),
                 f"{self.tr('pump'):>6} {self.tr('model'):<24} "
                 f"{self.tr('max gap'):>10} "
                 f"{self.tr('suggested SAF'):>14}"]
        worst = 0.0
        for pid, h in sorted(self._pumps.items()):
            gap = h.max_gap_s()
            worst = max(worst, gap)
            sug = max(2 * gap, 5.0) if h.capabilities.safety_timeout else 0.0
            lines.append(f"{pid:>6} {h.capabilities.name:<24} "
                         f"{gap:>9.2f}s "
                         f"{'—' if not sug else f'{sug:.0f}s':>14}")
        lines.append("")
        lines.append(self.tr(
            "Suggested safety_timer = max(2 × {g:.2f}s, 5) = {s:.0f} s"
        ).format(g=worst, s=max(2 * worst, 5.0)))
        return "\n".join(lines)

    # ------------------------------------------------------- safety (T2)

    def _on_pump_error(self, pid: int, msg: str) -> None:
        """A pump command error => stop everything + the procedure.

        The message travels via safety_alert (the GUI receives it);
        we do NOT touch main_panel directly — its widgets are not
        our business (see: status_label does not exist in MainPanel
        — found via a 0xC0000409 traceback on a pump failure).
        """
        if self._shutting_down or self._handling_failure:
            return
        self._handling_failure = True
        try:
            self.stop_all()
            if self._programator is not None:
                self._programator._runner.stop()
            self.safety_alert.emit(
                self.tr("Pump {} failure: {}").format(pid, msg))
        finally:
            self._handling_failure = False

    def clear_failure(self) -> None:
        """Clear the failure state (T2): banner down, restart
        allowed."""
        if self._shutting_down:
            return
        self._handling_failure = False
        if self.main_panel is not None:
            self.main_panel.clear_safety_banner()

    def _show_safety_report(self) -> None:
        """SAF probe: gap report + suggested SAF — shown by Session
        (the panel only emits; it knows no session — the stage-11
        principle)."""
        QMessageBox.information(
            self.main_panel, self.tr("Safety probe"),
            self.safety_report())

    # --------------------------------------------------- routing to the panel

    def _on_status(self, pid: int, st: PumpStatus) -> None:
        if st.safety_fault and not self._handling_failure \
                and not self._shutting_down:
            # SAFETY fault = a terminal pump state: stop the
            # procedure and everything; ONE message (no doubled
            # alerts).
            self._on_pump_error(
                pid, self.tr(
                    "SAFETY: disabled by the safety timer (SAF)"))
        if self.main_panel is not None and pid in self._pumps:
            self.main_panel.update_pump(pid, st)

    def _set_link(self, pid: int, online: bool) -> None:
        self._link_state[pid] = online
        if self.main_panel is not None and pid in self._pumps:
            self.main_panel.set_link(pid, online)

    def _on_version(self, pid: int, v: str) -> None:
        self._last_version[pid] = v

    # -------------------------------------------------------- removal

    def remove_pump(self, pid: int) -> None:
        if pid not in self._pumps:
            return                     # already removed (recursion guard)
        handle = self._pumps[pid]
        # T3: STOP before the thread dies — the pump must not keep
        # running.
        handle.submit(Op.STOP)
        win = self._windows.pop(pid)
        win.detach()
        try:
            win.closed.disconnect()
        except TypeError:
            pass
        win.close()
        self._pumps.pop(pid)
        self._relays.pop(pid, None)
        handle.close()                 # sentinel + quit + wait(2000)
        self._link_state.pop(pid, None)
        self._last_version.pop(pid, None)
        self._rebuild_panel()

    def _rebuild_panel(self) -> None:
        if self.main_panel is None:
            return
        self.main_panel.set_pumps(
            [(pid, h.capabilities.name)
             for pid, h in sorted(self._pumps.items())])
        for pid, up in self._link_state.items():
            if pid in self._pumps:
                self.main_panel.set_link(pid, up)

    # -------------------------------------------------------- session end

    def shutdown_all(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        # full B: window positions to tripumpator.json BEFORE closing
        self._save_window_positions()
        self.stop_all(drain=True)
        for pid in list(self._pumps):
            self.remove_pump(pid)
        if self._programator is not None:
            prog, self._programator = self._programator, None
            prog.close()  # closeEvent stops the runner if it runs
        if self.main_panel is not None:
            panel, self.main_panel = self.main_panel, None
            panel.close()              # end_session -> shutdown_all: no-op
        self.session_ended.emit()