"""
camera_gui.py -- PyQt6 layer on top of camera_core.

Three integration levels -- pick what fits your application:

1. CameraService (QThread)  -- signal-based API, no widgets involved.
   THIS is the Programator integration point (the PumpWorker
   pattern: a command queue, results via signals).
2. CameraPreviewWidget      -- embeddable widget: live view + camera /
                                resolution controls + capture button.
3. MainWindow / main()      -- standalone application (python camera_gui.py).

Test seams: CameraService(device_factory=...) -- tests inject a fake
that builds scripted CameraDevice-like objects (the make_pump /
pump_factory pattern from Session). Errors are translated via
QCoreApplication.translate("camera", ...) -- static, thread-safe.
"""

from __future__ import annotations

import argparse
import queue
import sys
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

import numpy as np
from PyQt6.QtCore import QCoreApplication, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QPushButton, QSpinBox, QVBoxLayout,
    QWidget, QSizePolicy,
)

from Automation.camera_core import (
    CameraDevice, CameraError, RESOLUTION_CANDIDATES, list_cameras,
)


def _tr(text: str) -> str:
    return QCoreApplication.translate("camera", text)


# ===========================================================================
# 1. CameraService -- threaded, signal-based API (main integration point)
# ===========================================================================
class CameraService(QThread):
    """
    All OpenCV work happens on this service's own thread; every public
    method is safe to call from the GUI thread. Commands are queued and
    results are reported via signals.

    Signals:
        frame_ready(object)       np.ndarray (BGR), ~camera fps
        photo_saved(object)       Path of the saved JPEG
        capture_failed(str)      capture could not be made
        camera_opened(int,int,int) (index, width, height) actually in use
        cameras_found(object)     list[int] after scan_cameras()
        closed()                  camera closed
        error_occurred(str)       open failure, camera lost, etc.

    device_factory: test seam -- callable(index, resolution) -> an
    object with the CameraDevice interface (open/close/is_open/
    read_frame/capture_to_file). Default: the real CameraDevice.
    scan_source: test seam for scan_cameras -- callable(max_index)
    -> list[int]; default: camera_core.list_cameras.
    """

    frame_ready = pyqtSignal(object)
    photo_saved = pyqtSignal(object)
    capture_failed = pyqtSignal(str)
    camera_opened = pyqtSignal(int, int, int)
    cameras_found = pyqtSignal(object)
    closed = pyqtSignal()
    error_occurred = pyqtSignal(str)

    def __init__(self, parent=None, *,
                 device_factory: Optional[Callable] = None,
                 scan_source: Optional[Callable] = None):
        super().__init__(parent)
        self._commands: "queue.Queue[tuple]" = queue.Queue()
        self._device_factory = device_factory or self._real_device
        self._scan_source = scan_source or list_cameras
        self._device: Optional[object] = None
        self._last_resolution: Optional[Tuple[int, int]] = None
        self._fail_streak = 0
        self._run = True

    # ------------------------------------------------ real device builder
    @staticmethod
    def _real_device(index: int, resolution) -> "CameraDevice":
        return CameraDevice(index, resolution)

    # ------------------------------------------------ public API (GUI thread)
    def open_camera(self, index: int,
                    resolution: Optional[Tuple[int, int]] = None) -> None:
        """Open a camera. resolution=None means 'Auto' (highest
        supported). Result via camera_opened / error_occurred."""
        self._commands.put(("open", index, resolution))

    def close_camera(self) -> None:
        self._commands.put(("close",))

    def request_capture(self, directory, basename: str, start: int = 1,
                        step: int = 1, quality: int = 95) -> None:
        """Save the latest frame using the auto-increment naming
        rules. Result via photo_saved / capture_failed. NOT
        debounced."""
        self._commands.put(("capture", str(directory), basename,
                            int(start), int(step), int(quality)))

    def scan_cameras(self) -> None:
        """Rescan cameras (releases the current one during the scan).
        Result via cameras_found."""
        self._commands.put(("scan",))

    def stop(self) -> None:
        """Stop the thread and release the camera. Blocking."""
        self._run = False
        self.wait(5000)

    def is_camera_open(self) -> bool:
        """True when a device is currently open. GUI-thread read:
        the reference read is GIL-atomic (like the worker counters);
        the worst race is a stale True right after close — harmless,
        request_capture on a closed device fails via its own signal.
        """
        return self._device is not None and self._device.is_open

    # ------------------------------------------------ worker thread
    def run(self) -> None:                       # QThread override
        while self._run:
            self._process_commands()
            if self._device is not None and self._device.is_open:
                frame = self._device.read_frame()
                if frame is not None:
                    self._fail_streak = 0
                    self.frame_ready.emit(frame)
                else:
                    self._on_read_failure()
            else:
                self.msleep(50)
        self._close_device()

    def _process_commands(self) -> None:
        while True:
            try:
                self._handle(self._commands.get_nowait())
            except queue.Empty:
                return

    def _handle(self, cmd: tuple) -> None:
        kind = cmd[0]
        if kind == "open":
            self._open_device(cmd[1], cmd[2])
        elif kind == "close":
            self._close_device()
            self.closed.emit()
        elif kind == "capture":
            self._capture(*cmd[1:])
        elif kind == "scan":
            self._scan()

    def _open_device(self, index, resolution) -> None:
        self._close_device()
        try:
            dev = self._device_factory(index, resolution)
            dev.open()                      # runs on this thread -- required
            self._device = dev
            self._last_resolution = resolution
            self._fail_streak = 0
            self.camera_opened.emit(index, *dev.resolution)
        except CameraError as exc:
            self.error_occurred.emit(_tr(str(exc)))

    def _close_device(self) -> None:
        if self._device is not None:
            self._device.close()
            self._device = None

    def _capture(self, directory, basename, start, step, quality) -> None:
        if self._device is None or not self._device.is_open:
            self.capture_failed.emit(_tr("No camera open."))
            return
        try:
            path = self._device.capture_to_file(
                directory, basename, start=start, step=step,
                quality=quality)
            self.photo_saved.emit(path)
        except CameraError as exc:
            self.capture_failed.emit(_tr(str(exc)))

    def _scan(self) -> None:
        previous = self._device.index if self._device else None
        self._close_device()
        found = self._scan_source()
        self.cameras_found.emit(found)
        # Reopen the camera we had, if it is still there.
        if previous is not None and previous in found:
            self._open_device(previous, self._last_resolution)

    def _on_read_failure(self) -> None:
        self._fail_streak += 1
        if self._fail_streak >= 15:           # ~0.5 s of dead frames
            self._close_device()
            self.error_occurred.emit(
                _tr("Lost image from camera (unplugged?). "
                    "Reopen or rescan."))
            self.closed.emit()
        else:
            self.msleep(20)