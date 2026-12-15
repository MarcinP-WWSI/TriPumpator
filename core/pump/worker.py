"""The pump worker thread: an Op queue + polling + error
classification.

PumpHandle — the object the GUI sees:
    submit(Op, **kw) -> bool     safe from the GUI thread
    signals (status/version/error/offline/online) — see PumpWorker
    close()                      a clean pump shutdown (Session calls it)

The loop: queued commands have priority; an empty queue -> POLL
every poll_period. One worker = one pump = one thread.
"""

from __future__ import annotations

import queue
import time

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot

from core.pump.base import Op, PumpStatus
from core.pump.demo import DemoDriver
from core.transport.serial_port import TransportError


class PumpHandle:
    """The GUI's warranty: push Ops, receive signals. Nothing
    more."""

    def __init__(self, worker: "PumpWorker", thread: QThread):
        self._worker = worker
        self._thread = thread
        self.capabilities = worker.driver.capabilities

        # signals forwarded 1:1 — the GUI hooks the handle, not the
        # worker
        self.status = worker.status
        self.version = worker.version
        self.error = worker.error
        self.online = worker.online
        self.offline = worker.offline

    def start(self) -> None:
        """Start the worker thread. Call AFTER hooking all slots:
        _identify emits version/online ONCE, immediately after the
        start — an earlier start = signals into the void."""
        self._thread.start()

    def submit(self, op: Op, **kw) -> bool:
        """Push an operation. False = the worker is already
        closed."""
        try:
            self._worker._queue.put((op, kw))
            return True
        except Exception:
            return False

    def validate_rate(self, value: float, unit: str) -> str | None:
        """Delegation to the driver (GUI/UX). Reads only the
        driver's cache (no I/O) — safe from the GUI thread under
        the GIL."""
        return self._worker.driver.validate_rate(value, unit)

    def close(self) -> None:
        """A clean shutdown — call from the GUI thread (Session).
        Closes the queue, the thread AND the transport (the port!)
        — without this the port stays held by a dead worker (a new
        session gets a PermissionError on COM)."""
        self._worker._queue.put((None, {}))
        self._thread.quit()
        self._thread.wait(2000)
        # transport: close the port (SerialTransport has close() —
        # nobody called it, hence "ports busy" after a session
        # shutdown)
        tr = getattr(self._worker.driver, "transport", None)
        if tr is not None:
            try:
                tr.close()
            except Exception:
                pass

    def status_seq(self) -> int:
        """The worker's current emission counter (read from the
        GUI thread, GIL-atomic)."""
        return self._worker._seq

    def pending_status(self) -> int:
        """Ops in the worker's queue (not yet taken) — for the gate
        threshold."""
        return self._worker._queue.qsize()

    def max_gap_s(self) -> float:
        """The worst interval between successful exchanges (SAF
        stats). Read from the GUI thread; reset by
        reset_safety_stats."""
        return self._worker.max_gap_s

    def reset_safety_stats(self) -> None:
        """Zero the gap statistics (before a load measurement)."""
        self._worker.max_gap_s = 0.0


class PumpWorker(QObject):
    # statuses and command results (the GUI draws from these)
    status = pyqtSignal(object)                  # PumpStatus
    version = pyqtSignal(str)                    # from query_version()
    error = pyqtSignal(str)                      # command error text
    online = pyqtSignal()                        # the pump answered
    offline = pyqtSignal()                       # the pump went silent (after N tries)
    closed = pyqtSignal()                        # the loop has ended

    _OFFLINE_THRESHOLD = 3       # consecutive silences -> offline
    _RECONNECT_DELAY = 1.0       # s between probes while offline

    def __init__(self, driver, poll_period: float = 0.5, parent=None):
        super().__init__(parent)
        self.driver = driver
        self._poll_period = poll_period
        self._queue: queue.Queue = queue.Queue()
        self._running = True
        self._silent = 0            # counter of consecutive non-responses
        self._link_up = False
        self._seq = 0
        # SAFETY: the worst interval between successful exchanges —
        # for the WantedSafetyTimer (an empirical measurement under
        # SAF n)
        self._last_ok = time.monotonic()
        self.max_gap_s = 0.0  # read from the GUI (GIL-atomic float)


    # ------------------------------------------------------------- loop

    @pyqtSlot()
    def run(self):
        self._identify()
        while self._running:
            if not self._link_up:
                self._probe()
                continue
            try:
                item = self._queue.get(timeout=self._poll_period)
            except queue.Empty:
                item = (Op.POLL, {})
            if item[0] is None:                       # the close sentinel
                break
            op, kw = item
            self._dispatch(op, kw)
        self.closed.emit()

    # ------------------------------------------------------------- helpers

    def _identify(self):
        """Identify the pump at startup; failure -> offline mode."""
        try:
            v = self.driver.query_version()
        except Exception:
            # start without a pump — we enter offline and live on
            # (auto-reconnect)
            self._link_up = False
            self.offline.emit()
            return

        self._link_up = True
        self._last_ok = time.monotonic()  # SAF: identification = success
        self.version.emit(v)
        self.online.emit()

    def _probe(self):
        """A recovery attempt; called in the loop while the link is
        down."""
        time.sleep(self._RECONNECT_DELAY)
        try:
            v = self.driver.query_version()
        except Exception:
            return
        # SAF-stats: a probe CLOSES a long silence with a successful
        # exchange — the interval it closes counts into max_gap_s
        # (this is exactly the worst case for SAF tuning: offline ->
        # reconnect). Without this, _last_ok=now would reset the
        # clock and the silence would vanish from the measurement
        # (found by the saf_gap_stats test).
        now = time.monotonic()
        self.max_gap_s = max(self.max_gap_s, now - self._last_ok)
        self._link_up = True
        self._last_ok = now
        self._silent = 0
        self.version.emit(v)
        self.online.emit()

    def _dispatch(self, op: Op, kw: dict):
        self._seq += 1  # RESERVED when dequeued
        _seq = self._seq  # (the counter covers the op in flight)
        try:

            if op is Op.POLL:
                # silence counted in _do_poll — _mark_online must
                # NOT be called here (it would zero the hysteresis
                # counter)
                if (st := self._do_poll()) is None:
                    return
            else:
                st = self.driver.execute(op, **kw)

            st.seq = _seq
            # SAFETY: a successful exchange -> gap statistics (for
            # SAF n)
            now = time.monotonic()
            self.max_gap_s = max(self.max_gap_s, now - self._last_ok)
            self._last_ok = now
            self.status.emit(st)
            self._mark_online()

        except TransportError as e:
            self._mark_offline(str(e), try_reopen=True)
        except TimeoutError:
            self._count_silence()      # a command can also time out
        except Exception as e:         # PumpCommandError etc. — the worker lives on
            self.error.emit(f"{self.driver.capabilities.name}: {e}")

    def _do_poll(self) -> PumpStatus | None:
        st = self.driver.poll()
        if st is None:
            self._count_silence()
            return None
        return st

    def _mark_online(self):
        if not self._link_up:
            self._link_up = True
            self.online.emit()
        self._silent = 0

    def _count_silence(self):
        self._silent += 1
        if self._silent >= self._OFFLINE_THRESHOLD and self._link_up:
            self._link_up = False
            self.offline.emit()

    def _mark_offline(self, msg: str, try_reopen: bool = False):
        was_up = self._link_up
        self._link_up = False
        if was_up:
            self.offline.emit()
            self.error.emit(msg)
        if try_reopen and hasattr(self.driver.transport, "reopen"):
            try:
                self.driver.transport.reopen()
            except TransportError:
                pass                                  # next attempt in _probe


def make_pump(port: str | None, model_key: str,
              poll_period: float = 0.5,
              safe_mode: bool = False) -> PumpHandle:
    """The factory: (port|None, model) -> handle. Called from the
    GUI thread.

    safe_mode: the communication protocol for drivers that support
    it (AL-1000: CRC16 frames + auto-alarms + the SAF watchdog). A
    driver without support (P11, demo) ignores the flag. The caller
    (Session) reads the toggle from tripumpator.json — the factory
    never touches files.

    Returns a handle with the thread NOT started — the caller hooks
    the slots, then calls handle.start() (otherwise _identify
    shoots into the void).

    Fail-fast (BEFORE starting anything):
      - a real model without a port  -> RuntimeError
      - demo with a port             -> RuntimeError
      - a model without TRANSPORT_CONF -> RuntimeError
    """
    from core.pump.registry import REGISTRY
    from core.transport.serial_port import SerialTransport

    driver_cls = REGISTRY[model_key]

    if driver_cls is DemoDriver:
        if port is not None:
            raise RuntimeError("The demo pump uses no COM port")
        transport = None
    else:
        if port is None:
            raise RuntimeError(f"{model_key}: the model requires a COM port")
        conf = driver_cls.TRANSPORT_CONF
        if not conf:
            raise RuntimeError(
                f"{model_key}: no TRANSPORT_CONF — define the "
                f"transport parameters in the model driver")
        transport = SerialTransport(port, **conf)

    driver = driver_cls(transport)
    if safe_mode and hasattr(driver, "safe_mode"):
        driver.safe_mode = True

    worker = PumpWorker(driver, poll_period=poll_period)
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    return PumpHandle(worker, thread)