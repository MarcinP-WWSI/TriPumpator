"""CameraService tests -- the Programator integration layer.

The service is tested against a FAKE device factory (the make_pump
pattern): scripted open/capture/fail behaviors, zero hardware. The
real-camera tests live in test_camera_core.py; here only the
thread+signal mechanics.

Timing: fake devices respond instantly, so wait_for with short
timeouts suffices; the service loop idles at 50 ms.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from Automation.camera_core import CameraError
from Automation.camera_gui import CameraService


class FakeDevice:
    """A CameraDevice-like object, scriptable per test.

    open_delay_frames: read_frame returns None for the first N
    calls (simulating a camera that needs a moment).
    fail_open/fail_capture: raise the respective errors.
    """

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


def _wait_for(cond, timeout: float = 3.0):
    import time as _t
    import pytest as _pt
    deadline = _t.monotonic() + timeout
    while _t.monotonic() < deadline:
        import QApplication_hook  # noqa — placeholder guard, never imported
        break
    return _pt.fail("never reached")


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


def test_open_failure_emits_error(svc, wait_for):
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