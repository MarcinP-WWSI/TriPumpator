"""
camera_core.py -- GUI-independent capture core for UVC cameras.

The INSKAM microscope in "PC camera" mode (and virtually any webcam)
works with this module. No Qt here: safe to use from any Python app,
with or without a GUI, on Windows / Linux / macOS.

Test seams (the port_scanner lesson: python -m creates separate
module copies — monkeypatching globals lands in the wrong one, so
dependencies are passed as parameters):
    CameraDevice(..., opener=...)   how to build a cv2 capture
    list_cameras(..., source=...)  how to probe an index
Tests on real hardware use the defaults (laptop camera = index 0);
the SIM fake injects its own opener/source.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

Resolution = Tuple[int, int]

# Tried top-down when resolution=None ("Auto"). Real UVC cameras
# accept a subset; the first accepted wins. Keep sorted descending
# (no duplicates, no typos — cleaned up from the original list).
RESOLUTION_CANDIDATES: List[Resolution] = [
    (5120, 2880),
    (3840, 2160),
    (3072, 1728),
    (2592, 1944),
    (2560, 1440),
    (2304, 1296),
    (2048, 1536),
    (1920, 1080),
    (1600, 1200),
    (1440, 1080),
    (1280, 1024),
    (1280, 720),
    (640, 480),
]

WARMUP_FRAMES = 10        # first frames after open are dark (auto-exposure)
DEFAULT_JPEG_QUALITY = 95

# seam type: index -> an object with the cv2.VideoCapture interface
# (open/isOpened/read/set/get/release). The real one is cv2-based;
# tests pass a fake.
Opener = Callable[[int], "object"]


class CameraError(RuntimeError):
    """Raised when a camera cannot be opened, read or written to."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _open_capture(index: int) -> cv2.VideoCapture:
    """Open cv2.VideoCapture with a platform-appropriate backend."""
    cap = (cv2.VideoCapture(index, cv2.CAP_DSHOW)
           if sys.platform.startswith("win")
           else cv2.VideoCapture(index))
    if not cap.isOpened():
        cap.release()
        raise CameraError(f"Cannot open camera index {index}.")
    return cap


def list_cameras(max_index: int = 4,
                 source: Optional[Opener] = None) -> List[int]:
    """Return indices of cameras that can be opened right now.

    source: test seam — a callable(index) that either returns a
    capture-like object or raises CameraError. Default: the real
    cv2 opener.

    Note: a camera already open in another handle (e.g. a running
    capture thread) may not show up on some platforms.
    """
    open_one = source if source is not None else _open_capture
    found: List[int] = []
    for i in range(max_index + 1):
        try:
            open_one(i).release()
            found.append(i)
        except CameraError:
            continue
    return found


def next_free_path(directory, basename: str, suffix: str = ".jpg",
                   start: int = 1, step: int = 1) -> Path:
    """Return a not-yet-existing path.

    '<dir>/<name>.jpg' exists  ->  '<dir>/<name>_1.jpg'
    that exists too            ->  '<dir>/<name>_<1+step>.jpg', etc.
    The counter advances by `step` (the [x] increment).
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)

    candidate = directory / f"{basename}{suffix}"
    n = start
    while candidate.exists():
        candidate = directory / f"{basename}_{n}{suffix}"
        n += step
    return candidate


# ---------------------------------------------------------------------------
# CameraDevice
# ---------------------------------------------------------------------------
class CameraDevice:
    """
    Minimal wrapper around cv2.VideoCapture.

    Thread affinity: OpenCV wants a capture handle to be created and used
    in the same thread. Construct (or call open()) inside the thread that
    will call read_frame()/capture_to_file().

    opener: test seam — callable(index) returning a capture-like
    object. Default: the real cv2 opener. The device takes ownership
    (close() releases it).
    """

    def __init__(self, index: int = 0,
                 resolution: Optional[Resolution] = None,
                 use_mjpg: bool = True,
                 opener: Optional[Opener] = None):
        self.index = index
        self.requested_resolution = resolution
        self.use_mjpg = use_mjpg
        self._opener = opener if opener is not None else _open_capture
        self.resolution: Optional[Resolution] = None   # measured, real
        self._cap: Optional[object] = None
        self._last_frame: Optional[np.ndarray] = None

    # context-manager sugar for headless one-shots
    def __enter__(self) -> "CameraDevice":
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def is_open(self) -> bool:
        return self._cap is not None and self._cap.isOpened()

    @property
    def last_frame(self) -> Optional[np.ndarray]:
        return self._last_frame

    def open(self) -> None:
        if self.is_open:
            return
        self._cap = self._opener(self.index)
        try:
            if self.use_mjpg:
                # Many UVC cameras only reach high resolutions with MJPG.
                # If colors/aspect look broken, pass use_mjpg=False.
                self._cap.set(cv2.CAP_PROP_FOURCC,
                              cv2.VideoWriter_fourcc(*"MJPG"))
            self._negotiate_resolution()
            self._warmup()
            frame = self.read_frame()
            if frame is None:
                raise CameraError("Camera opened but returns no frames.")
            h, w = frame.shape[:2]
            self.resolution = (w, h)   # trust the measured frame only
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        self._last_frame = None

    def _negotiate_resolution(self) -> None:
        targets = ([self.requested_resolution] if self.requested_resolution
                   else RESOLUTION_CANDIDATES)
        for w, h in targets:
            self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
            self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
            got = (round(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                   round(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
            if got == (w, h):
                return
        # Camera rejected every explicit request -- keep its default;
        # the real size is measured from the first frame anyway.

    def _warmup(self) -> None:
        for _ in range(WARMUP_FRAMES):
            self.read_frame()

    def read_frame(self) -> Optional[np.ndarray]:
        """Read one BGR frame (fresh array each call); None on failure."""
        if not self.is_open:
            return None
        ok, frame = self._cap.read()
        if ok and frame is not None:
            self._last_frame = frame
            return frame
        return None

    def capture_to_file(self, directory, basename: str, *,
                        start: int = 1, step: int = 1,
                        quality: int = DEFAULT_JPEG_QUALITY) -> Path:
        """Save the latest frame as JPEG with auto-incrementing name."""
        if self._last_frame is None:
            raise CameraError("No frame available yet (warm-up?).")
        path = next_free_path(directory, basename, ".jpg", start, step)
        ok = cv2.imwrite(str(path), self._last_frame,
                        [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
        if not ok:
            raise CameraError(f"Failed to write {path}")
        return path


def snap(index: int = 0, directory=".", basename: str = "snap",
         start: int = 1, step: int = 1,
         resolution: Optional[Resolution] = None,
         opener: Optional[Opener] = None) -> Path:
    """One-shot helper: open camera, grab a frame, save, close."""
    with CameraDevice(index, resolution, opener=opener) as cam:
        return cam.capture_to_file(directory, basename,
                                   start=start, step=step)