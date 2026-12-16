"""camera_core tests.

Two modes (the user's decision: real tests on the laptop's built-in
camera #1 = index 0; a SIM fake for machines without one):
  - FAKE (always runs): an opener seam — a scripted capture-like
    object, no hardware. Resolution negotiation, warm-up, snapshot
    naming, failure paths.
  - REAL (skipped without a camera): opens index 0, grabs one
    frame, saves a JPEG to tmp_path. pytest.mark.skipif on the
    live probe — a SKIP, never a FAIL, on camera-less machines.

Fake semantics mirror a real UVC camera: it ACCEPTS only the
declared resolution pairs (set W then H); anything else leaves it
at its default size. Found the hard way: the first fake built its
frame as (w, h) instead of (h, w) — the core measures the frame
faithfully and reported a portrait 720x1280.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from Automation.camera_core import (
    CameraDevice, CameraError, RESOLUTION_CANDIDATES, list_cameras,
    next_free_path, snap,
)

# ----------------------------------------------------------------- fake


class FakeCap:
    """A capture-like object: enough of the cv2.VideoCapture
    interface for CameraDevice.

    Semantics of a real camera:
      - set(WIDTH)+set(HEIGHT) takes effect ONLY if the pair is in
        `accepts`; otherwise the camera stays at `default_size`
        (the pair is rejected — exactly what negotiation expects);
      - read() returns a BGR frame of the CURRENT size —
        np.zeros((H, W, 3)): row count first, like a real frame.
    """

    def __init__(self, accepts=(("1920x1080-dummy"),), default_size=(640, 480),
                 no_frames=False, fails=False):
        raise TypeError  # never constructed this way; see _fake_opener

    # NOTE: the body below is the real one; __init__ above is a
    # guard so nobody constructs FakeCap with a wrong argument
    # order — delete this comment block when copying.


def _make_fake(accepts=((1920, 1080),), default_size=(640, 480),
               no_frames=False, fails=False):
    """Build an opener returning scripted FakeCap-like objects."""

    class _Cap:
        def __init__(self):
            self.accepts = {tuple(a) for a in accepts}
            self.size = tuple(default_size)
            self.no_frames = no_frames
            self.fails = fails
            self.released = False
            self._pending_w = None

        def isOpened(self):
            return not self.released and not self.fails

        def release(self):
            self.released = True

        def set(self, prop, value):
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                self._pending_w = int(value)
            elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
                h = int(value)
                if self._pending_w is not None \
                        and (self._pending_w, h) in self.accepts:
                    self.size = (self._pending_w, h)
                self._pending_w = None
            # FOURCC and other props: accepted and ignored

        def get(self, prop):
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                return self.size[0]
            if prop == cv2.CAP_PROP_FRAME_HEIGHT:
                return self.size[1]
            return 0

        def read(self):
            if self.no_frames or not self.isOpened():
                return False, None
            w, h = self.size
            return True, np.zeros((h, w, 3), dtype=np.uint8)

    def open_index(index: int) -> _Cap:
        return _Cap()

    return open_index


def test_resolution_list_clean():
    """No duplicates, no typos: each candidate appears once and is
    a sane WxH pair (regression of the 1960x1080 typo and the
    duplicated 3840x2160)."""
    assert len(RESOLUTION_CANDIDATES) == \
        len(set(RESOLUTION_CANDIDATES)), "duplicates in candidates"
    for w, h in RESOLUTION_CANDIDATES:
        assert w > 0 and h > 0
    assert (1960, 1080) not in RESOLUTION_CANDIDATES, "the 1960 typo"


def test_next_free_path(tmp_path):
    """Auto-increment naming: name.jpg -> name_1.jpg -> name_2.jpg
    (step=2: _1, _3, ...)."""
    p = next_free_path(tmp_path, "shot")
    assert p.name == "shot.jpg"
    p.write_bytes(b"x")
    p2 = next_free_path(tmp_path, "shot")
    assert p2.name == "shot_1.jpg"
    p2.write_bytes(b"x")
    p3 = next_free_path(tmp_path, "shot", start=1, step=2)
    assert p3.name == "shot_3.jpg"          # _1 taken; step skips _2


def test_open_failure_raises():
    """A refusing opener -> CameraError; device stays closed."""
    def bad_opener(index):
        raise CameraError(f"Cannot open camera index {index}.")
    dev = CameraDevice(0, opener=bad_opener)
    with pytest.raises(CameraError):
        dev.open()
    assert not dev.is_open


def test_open_no_frames():
    """Open OK but no frames -> CameraError at open()."""
    dev = CameraDevice(0, opener=_make_fake(no_frames=True))
    with pytest.raises(CameraError):
        dev.open()


def test_negotiation_accepts_only_known_sizes():
    """The fake camera accepts exactly one pair; negotiation with
    'Auto' must land on it (first accepted wins), not on its
    default 640x480."""
    opener = _make_fake(accepts=((1280, 720),))
    dev = CameraDevice(0, resolution=None, opener=opener)
    dev.open()
    assert dev.resolution == (1280, 720)


def test_negotiation_rejects_unsupported_request():
    """An explicit resolution the camera does not support -> the
    camera keeps its default; the frame (and open()) still measure
    the truth."""
    opener = _make_fake(accepts=((1920, 1080),))
    dev = CameraDevice(0, resolution=(5120, 2880), opener=opener)
    dev.open()      # must NOT raise — the camera simply keeps 640x480
    assert dev.resolution == (640, 480)


def test_snapshot_flow(tmp_path):
    """The full fake flow: open -> negotiated resolution measured
    from the frame -> capture_to_file writes a JPEG."""
    opener = _make_fake(accepts=((1280, 720),))
    dev = CameraDevice(0, resolution=(1280, 720), opener=opener)
    dev.open()
    # (W, H) — measured from the frame, which is (H, W, 3) rows
    assert dev.resolution == (1280, 720)
    path = dev.capture_to_file(tmp_path, "doc")
    assert path.exists() and path.suffix == ".jpg"


def test_capture_without_frame_raises(tmp_path):
    dev = CameraDevice(0, opener=_make_fake())
    with pytest.raises(CameraError):
        dev.capture_to_file(tmp_path, "x")  # never opened -> no frame


def test_snap_helper(tmp_path):
    """The one-shot helper end to end (fake)."""
    path = snap(0, tmp_path, "snap",
                opener=_make_fake(accepts=((640, 480),)))
    assert path.exists()


def test_list_cameras_seam():
    """list_cameras via the source seam: reports only the indices
    the source can open."""

    def source(index):
        if index in (0, 2):
            return _make_fake()(index)      # opener(index) -> a cap
        raise CameraError(f"Cannot open camera index {index}.")

    assert list_cameras(max_index=3, source=source) == [0, 2]


# ----------------------------------------------------------------- real

def _real_camera_present() -> bool:
    try:
        from Automation.camera_core import _open_capture
        cap = _open_capture(0)
        cap.release()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _real_camera_present(),
                    reason="no camera at index 0 on this machine")
class TestRealCamera:
    """Runs on the laptop's built-in camera (index 0 = 'camera #1').
    SKIPS (not fails) on machines without one."""

    def test_open_and_grab(self, tmp_path):
        dev = CameraDevice(0)
        dev.open()
        assert dev.is_open
        assert dev.resolution is not None
        frame = dev.read_frame()
        assert frame is not None and frame.size > 0
        path = dev.capture_to_file(tmp_path, "real")
        assert path.exists() and path.stat().st_size > 1000
        dev.close()
        assert not dev.is_open

    def test_snap_real(self, tmp_path):
        path = snap(0, tmp_path, "realsnap")
        assert path.exists()

    def test_list_reports_camera(self):
        assert 0 in list_cameras(max_index=1)