"""PumpWorker tests — ported from __main__.

FaultyDemo as a modular class; every test gets a fresh worker
(its own lists, its own driver — zero shared state).
DirectConnection: the slots run in the emitting thread (the
worker) — no event loop needed in the main thread.
"""

from __future__ import annotations

import threading
import time

import pytest

from PyQt6.QtCore import Qt

from core.pump.base import Op
from core.pump.demo import DemoDriver
from core.pump.worker import PumpWorker
from core.transport.serial_port import TransportError


class FaultyDemo(DemoDriver):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fault_mode = None
        self._n = 0
        self.pause_polls = False          # SAF test: suspend exchanges

    def poll(self):
        if self.pause_polls:
            return None
        if self.fault_mode == "timeout":
            self.fault_mode = None
            return None                  # a single silence
        if self.fault_mode == "timeout3":
            self._n += 1
            if self._n >= 3:
                self.fault_mode = None
                self._n = 0
            return None                  # silence 3 times in a row
        return super().poll()

    def execute(self, op, **kw):
        if self.fault_mode == "transport":
            self.fault_mode = None
            raise TransportError("test port failure")
        return super().execute(op, **kw)


def _wait_for(cond, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return False


class WorkerHarness:
    """Worker + listeners (DirectConnection) + thread — fresh per
    test."""

    def __init__(self):
        self.driver = FaultyDemo()
        self.worker = PumpWorker(self.driver, poll_period=0.05)
        self.got_status: list = []
        self.versions: list = []
        self.errors: list = []
        self.events: list = []
        direct = Qt.ConnectionType.DirectConnection
        self.worker.status.connect(
            lambda st: self.got_status.append(st), direct)
        self.worker.version.connect(
            lambda v: self.versions.append(v), direct)
        self.worker.error.connect(
            lambda e: self.errors.append(e), direct)
        self.worker.online.connect(
            lambda: self.events.append("online"), direct)
        self.worker.offline.connect(
            lambda: self.events.append("offline"), direct)
        self.thread = threading.Thread(
            target=self.worker.run, daemon=True)
        self.thread.start()

    def join(self, timeout: float = 3.0) -> None:
        self.worker._queue.put((None, {}))
        self.thread.join(timeout=timeout)


@pytest.fixture
def wh():
    h = WorkerHarness()
    yield h
    h.join()


def test_identify_and_poll(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    assert wh.versions == ["DEMO-1.0"]
    assert wh.events == ["online"]


def test_single_silence_no_offline(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    n1 = len(wh.got_status)
    wh.driver.fault_mode = "timeout"
    assert _wait_for(lambda: len(wh.got_status) > n1)
    assert wh.worker._link_up and wh.events == ["online"]


def test_three_silences_offline(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    wh.driver.fault_mode = "timeout3"
    assert _wait_for(lambda: "offline" in wh.events)
    assert wh.worker._link_up is False


def test_probe_recovers_link(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    wh.driver.fault_mode = "timeout3"
    assert _wait_for(lambda: "offline" in wh.events)
    assert _wait_for(lambda: wh.worker._link_up)
    assert wh.versions == ["DEMO-1.0", "DEMO-1.0"]
    assert wh.events[-1] == "online"


def test_transport_error_in_command(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    wh.driver.fault_mode = "transport"
    wh.worker._queue.put((Op.START, {}))
    assert _wait_for(lambda: wh.errors)
    assert wh.worker._link_up is False
    assert wh.events[-1] == "offline"


def test_recovery_after_transport_error(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    wh.driver.fault_mode = "transport"
    wh.worker._queue.put((Op.START, {}))
    assert _wait_for(lambda: wh.worker._link_up is False)
    wh.worker._queue.put((Op.START, {}))
    assert _wait_for(lambda: wh.worker._link_up)


def test_clean_shutdown(wh):
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    wh.worker._queue.put((None, {}))
    wh.thread.join(timeout=3)
    assert not wh.thread.is_alive()


def test_saf_gap_stats(wh):
    """SAF: max_gap is the MAXIMUM over gaps — the test forces an
    EXPLICIT gap (polling suspended); it does not rely on
    accumulation (polling every poll_period gives a ~constant gap —
    the max does not grow)."""
    assert _wait_for(lambda: len(wh.got_status) >= 2)
    g1 = wh.worker.max_gap_s
    assert g1 > 0.0                        # already measured (identify/polls)

    # force a gap > the current maximum: suspend exchanges for a
    # moment — simplest via the driver's pause_polls:
    wh.driver.pause_polls = True          # FaultyDemo must support this
    time.sleep(0.3)                        # 300 ms of silence > poll_period
    wh.driver.pause_polls = False
    assert _wait_for(lambda: wh.worker.max_gap_s > g1, timeout=2.0)
    assert wh.worker.max_gap_s >= 0.3 - 0.05   # a really measured gap