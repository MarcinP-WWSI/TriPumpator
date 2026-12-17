"""CameraService tests -- the Programator integration layer.

The service is tested against a FAKE device factory (the make_pump
pattern): scripted open/capture/fail behaviors, zero hardware. The
real-camera tests live in test_camera_core.py; here only the
thread+signal mechanics — plus the CameraPreviewWindow wiring and
the CameraManager on the REAL service class with fake devices.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from Automation.camera_core import CameraError
from Automation.camera_gui import (
    CameraManager, CameraPreviewWindow, CameraService,
)


class FakeDevice:
    """A CameraDevice-like object, scriptable per test."""

    def __init__(self, index=0, resolution=None, *,
                 fail_open=False, fail_capture=False,
                 open_delay_frames=0, real_files=True):
        self.index = index
        self.requested_resolution = resolution
        self.resolution = resolution or (640, 480)
        self.fail_open = fail_open
        self.fail_capture = fail_capture
        self._open = False
        self._delay = open_delay_frames
        self._real_files = real_files
        self.open_calls = 0
        self.close_calls = 0
        self.read_calls = 0
        self.capture_calls: list = []

    def open(self):
        self.open_calls += 1
        if self.fail_open:
            raise CameraError(f"Cannot open camera index {self.index}.")
        self._open = True

    def close(self):
        self.close_calls += 1
        self._open = False

    @property
    def is_open(self):
        return self._open

    def read_frame(self):
        self.read_calls += 1
        if not self._open:
            return None
        if self._delay > 0:
            self._delay -= 1
            return None
        w, h = self.resolution
        return np.zeros((h, w, 3), dtype=np.uint8)

    def capture_to_file(self, directory, basename, *, start=1, step=1,
                        quality=95):
        self.capture_calls.append((directory, basename, start, step))
        if self.fail_capture:
            raise CameraError("No frame available yet (warm-up?).")
        path = Path(directory) / f"{basename}.jpg"
        if self._real_files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fake-jpeg")
        return path


def _factory(**kw):
    """device_factory seam: builds one FakeDevice per open; the last
    one lands in svc._device for inspection."""
    made: list = []

    def factory(index, resolution):
        dev = FakeDevice(index, resolution, **kw)
        made.append(dev)
        return dev

    return factory, made


@pytest.fixture
def svc(qapp):
    """A service on a real QThread with a fake factory; stopped on
    teardown."""
    factory, made = _factory()
    s = CameraService(device_factory=factory,
                      scan_source=lambda: [0])
    s.start()
    yield s, made
    s.stop()


def test_open_and_capture(svc, qapp, wait_for):
    """open_camera -> camera_opened; request_capture ->
    photo_saved with the path from the fake device."""
    s, made = svc
    got: list = []
    s.camera_opened.connect(lambda i, w, h: got.append((i, w, h)))
    s.photo_saved.connect(lambda p: got.append(p))
    s.open_camera(0, (1280, 720))
    assert wait_for(lambda: any(isinstance(g, tuple) for g in got)), \
        "no camera_opened"
    s.request_capture("out", "doc")
    assert wait_for(lambda: any(not isinstance(g, tuple) for g in got)), \
        "no photo_saved"
    dev = made[-1]
    assert dev.capture_calls == [("out", "doc", 1, 1)]


def test_capture_without_camera_fails(svc, wait_for):
    """request_capture with no device open -> capture_failed."""
    s, _ = svc
    failed: list = []
    s.capture_failed.connect(failed.append)
    s.request_capture("out", "x")
    assert wait_for(lambda: bool(failed)), "no capture_failed"


def test_open_failure_emits_error(qapp, wait_for):
    """A device refusing to open -> error_occurred."""
    factory, _ = _factory(fail_open=True)
    s = CameraService(device_factory=factory, scan_source=lambda: [])
    s.start()
    errors: list = []
    s.error_occurred.connect(errors.append)
    s.open_camera(0)
    assert wait_for(lambda: bool(errors)), "no error_occurred"
    s.stop()


def test_scan_reopens_previous(svc, wait_for):
    """scan_cameras: emits the found list and reopens the camera we
    had."""
    s, made = svc
    found_lists: list = []
    s.cameras_found.connect(found_lists.append)
    s.open_camera(0)
    assert wait_for(lambda: len(made) == 1), "no open"
    s.scan_cameras()
    assert wait_for(lambda: len(found_lists) == 1), "no cameras_found"
    assert wait_for(lambda: len(made) == 2), "no reopen"
    assert found_lists[0] == [0]


def test_close_emits_closed(svc, wait_for):
    s, _ = svc
    closed: list = []
    s.closed.connect(lambda: closed.append(True))
    s.open_camera(0)
    s.close_camera()
    assert wait_for(lambda: closed == [True]), "no closed"


def test_current_index(svc, wait_for):
    """current_index: None closed, the open camera's index
    otherwise (the CAM_SNAP match key)."""
    s, _ = svc
    assert s.current_index() is None
    s.open_camera(0)
    assert wait_for(lambda: s.current_index() == 0)
    s.close_camera()
    assert wait_for(lambda: s.current_index() is None)


def test_preview_window_wiring(qapp, wait_for):
    """FREE window (index=None) on a REAL service with fake
    devices: construction scans (no auto-open), show_camera opens
    the requested camera and switches, X closes the camera but NOT
    the service."""
    factory, made = _factory()
    s = CameraService(device_factory=factory,
                      scan_source=lambda: [0, 1])
    s.start()
    win = CameraPreviewWindow(service=s)

    # construction: scan fills the combo; no camera auto-opened
    assert wait_for(lambda: win.preview.cam_combo.count() == 2), \
        "no scan results in the combo"
    assert s.current_index() is None          # no auto-open

    win.show_camera(1)
    assert wait_for(lambda: s.current_index() == 1), "camera 1 not open"
    assert made[-1].index == 1

    # switching: the service closes the old one first
    win.show_camera(0)
    assert wait_for(lambda: s.current_index() == 0), "camera 0 not open"
    assert made[-2].close_calls >= 1          # the old one got closed

    # X: camera closed, the shared service keeps running
    win.close()
    assert wait_for(lambda: not s.is_camera_open()), "camera still open"
    assert s.isRunning(), "X must NOT stop the shared service"

    s.stop()


def test_preview_window_is_pure_preview(qapp):
    """show_capture=False: no capture button (manual photos are the
    procedure's business)."""
    factory, _ = _factory()
    s = CameraService(device_factory=factory, scan_source=lambda: [])
    s.start()
    win = CameraPreviewWindow(service=s)
    assert win.preview.capture_btn is None
    s.stop()


# ------------------------------------------------------- multi-camera


def test_camera_manager_lazy_unique(qapp, wait_for):
    """service(index): created once per index, started; different
    indices -> different services. stop_all ends every thread."""
    m = CameraManager(device_factory=_factory()[0],
                      scan_source=lambda: [0, 1])
    s0a = m.service(0)
    s0b = m.service(0)
    s1 = m.service(1)
    assert s0a is s0b                      # one service per index
    assert s0a is not s1
    assert s0a.isRunning() and s1.isRunning()

    # services actually work: open their OWN camera on their index
    s0a.open_camera(0)
    assert wait_for(lambda: s0a.current_index() == 0)
    s1.open_camera(1)
    assert wait_for(lambda: s1.current_index() == 1)

    m.stop_all()
    assert not s0a.isRunning() and not s1.isRunning()
    fresh = m.service(0)
    assert fresh is not s0a        # a fresh one after stop_all
    fresh.stop()                   # leave NOTHING running (GC would
                                   # destroy a live QThread — found by
                                   # 'QThread: Destroyed while running')


def test_preview_window_bound_to_camera(qapp, wait_for):
    """index=1: the window is BOUND — combo hidden, camera 1 opens,
    X closes the camera but not the service; show_camera(i) on a
    bound window only raises (no switch)."""
    factory, made = _factory()
    m = CameraManager(device_factory=factory,
                      scan_source=lambda: [0, 1])
    svc = m.service(1)
    win = CameraPreviewWindow(service=svc, index=1)

    # bound: no switching combo visible
    assert not win.preview.cam_combo.isVisibleTo(win)

    # THE bound camera is open
    assert wait_for(lambda: svc.current_index() == 1), \
        "the bound camera did not open"
    assert made[-1].index == 1

    # show_camera on a bound window: raise only, never a switch
    win.show_camera(0)
    assert svc.current_index() == 1       # binding wins

    # X: camera closed, the shared service keeps running
    win.close()
    assert wait_for(lambda: not svc.is_camera_open()), "camera still open"
    assert svc.isRunning(), "X must NOT stop the shared service"

    m.stop_all()


def test_bound_widget_opens_directly_no_scan(qapp, wait_for):
    """THE FIX for 'both previews dead until the first procedure
    run': a bound window opens its camera DIRECTLY — the scan
    (list_cameras probing every index by opening it — seconds each
    on Windows DSHOW, colliding with other cameras' services) is
    never fired."""
    factory, made = _factory()
    scans: list = []

    def recording_scan(max_index=4):
        scans.append(max_index)
        return [0]

    m = CameraManager(device_factory=factory,
                      scan_source=recording_scan)
    svc = m.service(0)
    win = CameraPreviewWindow(service=svc, index=0)

    assert wait_for(lambda: svc.current_index() == 0), \
        "no direct open"
    assert made[-1].index == 0
    assert scans == [], "a bound preview must NOT scan"
    m.stop_all()


def test_bring_up_reopens_closed_camera(qapp, wait_for):
    """bring_up SELF-HEALS: a camera closed earlier (X, unplug)
    reopens when the window is raised — the preview never sits
    dead."""
    factory, made = _factory()
    m = CameraManager(device_factory=factory, scan_source=lambda: [0])
    svc = m.service(0)
    win = CameraPreviewWindow(service=svc, index=0)
    assert wait_for(lambda: svc.current_index() == 0)

    svc.close_camera()
    assert wait_for(lambda: not svc.is_camera_open())

    win.bring_up()                       # self-heal: reopen
    assert wait_for(lambda: svc.current_index() == 0), \
        "bring_up did not reopen the closed camera"
    m.stop_all()


def test_reopen_button_refreshes(qapp, wait_for):
    """The ⟳ Reopen button: a full close+open even while the
    camera is running (a fresh device handle)."""
    factory, made = _factory()
    m = CameraManager(device_factory=factory, scan_source=lambda: [0])
    svc = m.service(0)
    win = CameraPreviewWindow(service=svc, index=0)
    assert wait_for(lambda: svc.current_index() == 0)
    n_made = len(made)

    win.refresh_btn.click()
    assert wait_for(lambda: len(made) == n_made + 1), \
        "no fresh device after Reopen"
    assert wait_for(lambda: svc.current_index() == 0)
    assert made[-2].close_calls >= 1          # the old handle closed
    m.stop_all()


def test_open_in_flight_second_open_is_noop(qapp, wait_for):
    """The 'sometimes loads dead' FIX, verified: while the first
    open of a camera is in flight (a slow factory = the DSHOW
    window), is_camera_open() reports True and a racing second open
    (the check-then-open pattern of bring_up / the runner) is a
    NO-OP — exactly one device gets built. A later manual reopen
    still works (the marker clears in the open's finally)."""
    import time as _t

    made: list = []

    def slow_factory(index, resolution):
        _t.sleep(0.2)             # the in-flight window (DSHOW+warm-up)
        dev = FakeDevice(index, resolution)
        made.append(dev)          # THE fix vs the draft: append HERE
        return dev

    s = CameraService(device_factory=slow_factory,
                      scan_source=lambda: [0])
    s.start()
    try:
        s.open_camera(0)          # the first open — slow
        # wait until the open is IN FLIGHT (the marker armed). A
        # fixed sleep here would race the thread's msleep(50) wake
        # — a coin flip (my flaw in the earlier version).
        assert wait_for(lambda: s.is_camera_open(), timeout=2.0), \
            "the first open never went in flight"
        s.open_camera(0)          # the racing second open (bring_up)
        assert wait_for(lambda: len(made) == 1), \
            "the second open built another device!"
        assert wait_for(lambda: s.current_index() == 0)
        # a manual reopen after everything: close, then a fresh
        # open -> a NEW device (the marker cleared in finally)
        s.close_camera()
        s.open_camera(0)
        assert wait_for(lambda: len(made) == 2)
    finally:
        s.stop()                  # NEVER leak a running QThread (a
                                   # leaked one destabilizes the whole
                                   # pytest process — the suspected
                                   # cause of the test_worker flake)