"""
camera_gui.py -- PyQt6 layer on top of camera_core.

Integration levels:

1. CameraService (QThread)  -- signal-based API, no widgets involved.
   The Programator integration point (the PumpWorker pattern: a
   command queue, results via signals).
2. CameraPreviewWidget      -- embeddable widget: live view + camera /
                                resolution controls + capture button.
3. CameraPreviewWindow      -- a standalone PREVIEW window around the
                                widget for a SHARED service (the
                                Programator's live view): preview
                                only, X closes the camera but never
                                stops the service.
4. MainWindow / main()      -- standalone application (python camera_gui.py).

Test seams: CameraService(device_factory=..., scan_source=...) --
tests inject fakes (the make_pump / pump_factory pattern). Errors
are translated via QCoreApplication.translate("camera", ...) --
static, thread-safe. Widget/window strings go through tr().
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
        the reference read is GIL-atomic; the worst race is a stale
        True right after close — harmless, request_capture on a
        closed device fails via its own signal."""
        return self._device is not None and self._device.is_open

    def current_index(self) -> Optional[int]:
        """Index of the open camera; None when closed. GUI-thread
        read (GIL-atomic reference). The CAM_SNAP runner compares
        this with the step's camera arg — a preview window may
        hold a DIFFERENT camera open than the step wants."""
        dev = self._device
        return dev.index if dev is not None else None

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


# ===========================================================================
# 2. CameraPreviewWidget -- embeddable widget
# ===========================================================================
class CameraPreviewWidget(QWidget):
    """
    Live view + capture button + (optional) camera/resolution controls.

    The widget either creates its own CameraService or reuses one passed
    in the constructor (a shared service: it is then NEVER stopped by
    the widget — the host owns the lifecycle). Capture output settings
    (directory, name base, counter start/step) are configurable via
    set_output_settings(). show_capture=False builds a pure preview
    (no button, no Space shortcut) — the CameraPreviewWindow mode.

    Resolution identity rides in item DATA ('Auto' -> None); the
    displayed text is translatable and never used for lookups.
    """

    photo_saved = pyqtSignal(object)          # Path (re-emitted)
    error_occurred = pyqtSignal(str)
    camera_opened = pyqtSignal(int, int, int)  # index, w, h
    capture_failed = pyqtSignal(str)

    def __init__(self, service: Optional[CameraService] = None,
                 parent: Optional[QWidget] = None, *,
                 initial_camera: Optional[int] = 0, show_controls: bool = True,
                 debounce_s: float = 0.3, show_capture: bool = True):
        super().__init__(parent)
        self.owns_service = service is None
        self.service = service or CameraService(self)
        self._debounce_s = debounce_s
        self._last_shot_at = 0.0
        self._last_frame: Optional[np.ndarray] = None
        self._pixmap: Optional[QPixmap] = None
        self._initial_camera = initial_camera
        self._show_capture = show_capture

        # capture output defaults -- override with set_output_settings()
        self.out_directory = Path(".")
        self.out_basename = "capture"
        self.out_start = 1
        self.out_step = 1

        self._build_ui(show_controls)

        # wire service signals (queued -> handled in the GUI thread)
        s = self.service
        s.frame_ready.connect(self._on_frame)
        s.photo_saved.connect(self._on_photo_saved)
        s.error_occurred.connect(self._on_error)
        s.capture_failed.connect(self._on_capture_failed)
        s.camera_opened.connect(self._on_camera_opened)
        s.cameras_found.connect(self._on_cameras_found)
        s.closed.connect(self._on_closed)

        if self.owns_service:
            # Make sure the thread stops when the host app quits.
            QApplication.instance().aboutToQuit.connect(self.shutdown)

        if not self.service.isRunning():
            self.service.start()      # shared service: already running
        self.service.scan_cameras()

    # ------------------------------------------------------ public API
    def set_output_settings(self, directory, basename: str,
                            start: int = 1, step: int = 1) -> None:
        """Where and how captured files are named."""
        self.out_directory = Path(directory)
        self.out_basename = basename
        self.out_start = start
        self.out_step = step

    def capture(self) -> None:
        """Request a capture with the configured output settings.
        NOT debounced -- every call means one file."""
        self.service.request_capture(self.out_directory, self.out_basename,
                                     self.out_start, self.out_step)

    def open_camera(self, index: int,
                    resolution: Optional[Tuple[int, int]] = None) -> None:
        self.service.open_camera(index, resolution)

    def scan_cameras(self) -> None:
        self.service.scan_cameras()

    def shutdown(self) -> None:
        """Stop the underlying service thread. The standalone app and
        aboutToQuit (when the widget owns the service) do this for you;
        with an INJECTED (shared) service the host manages it — this
        widget must never stop it."""
        if self.service is not None and self.service.isRunning():
            self.service.stop()

    # ------------------------------------------------------ UI construction
    def _build_ui(self, show_controls: bool) -> None:
        self.setMinimumSize(480, 320)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        # -- controls row (always built, optionally hidden) --
        controls = QWidget()
        ch = QHBoxLayout(controls)
        ch.setContentsMargins(0, 0, 0, 0)

        ch.addWidget(QLabel(self.tr("Camera:")))
        self.cam_combo = QComboBox()
        self.cam_combo.setMinimumWidth(70)
        self.cam_combo.currentTextChanged.connect(
            lambda _t: self._open_current_camera())
        ch.addWidget(self.cam_combo)

        rescan = QPushButton(self.tr("Rescan"))
        rescan.clicked.connect(self.service.scan_cameras)
        ch.addWidget(rescan)

        ch.addSpacing(12)
        ch.addWidget(QLabel(self.tr("Resolution:")))
        self.res_combo = QComboBox()
        # DATA = the pair (None = Auto): identity never through
        # (translatable) text — the same rule as the pump target
        # modes.
        self.res_combo.addItem(self.tr("Auto"), None)
        for w, h in RESOLUTION_CANDIDATES:
            self.res_combo.addItem(f"{w}x{h}", (w, h))
        self.res_combo.currentIndexChanged.connect(
            lambda _i: self._open_current_camera())
        ch.addWidget(self.res_combo)
        ch.addStretch(1)

        controls.setVisible(show_controls)
        root.addWidget(controls)

        # -- live view --
        self.view = QLabel(self.tr("No camera"))
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setStyleSheet("background-color: #000;")
        self.view.setSizePolicy(QSizePolicy.Policy.Ignored,
                                 QSizePolicy.Policy.Ignored)
        root.addWidget(self.view, 1)

        # -- bottom row --
        bottom = QHBoxLayout()
        if self._show_capture:
            self.capture_btn = QPushButton(self.tr("Capture  (Space)"))
            self.capture_btn.clicked.connect(self._on_capture_clicked)
            bottom.addWidget(self.capture_btn)
            # Space works when the widget (or its children) has
            # focus, so it does not hijack Space from the host app.
            sc = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(self._on_capture_clicked)
        else:
            self.capture_btn = None      # pure preview (window mode)
        self.status = QLabel(self.tr("Scanning for cameras…"))
        bottom.addWidget(self.status, 1)
        root.addLayout(bottom)

    # ------------------------------------------------------ slots
    def _on_capture_clicked(self) -> None:
        # Debounced: a focused button also fires on Space, and holding
        # Space auto-repeats -- this prevents accidental double shots.
        now = time.monotonic()
        if now - self._last_shot_at < self._debounce_s:
            return
        self._last_shot_at = now
        self.capture()

    def _on_frame(self, frame: np.ndarray) -> None:
        self._last_frame = frame             # full-res BGR, for API users
        self._pixmap = self._frame_to_pixmap(frame)
        self._render()

    def _on_photo_saved(self, path) -> None:
        self.status.setText(
            self.tr("Saved: {}").format(Path(path).name))
        self.photo_saved.emit(path)

    def _on_error(self, msg: str) -> None:
        self.status.setText(self.tr("Error: {}").format(msg))
        self.error_occurred.emit(msg)

    def _on_capture_failed(self, msg: str) -> None:
        self.status.setText(self.tr("Capture failed: {}").format(msg))
        self.capture_failed.emit(msg)

    def _on_camera_opened(self, index: int, w: int, h: int) -> None:
        self.status.setText(self.tr("Camera {} @ {}x{}").format(
            index, w, h))
        # Reflect reality in the combos without triggering a reopen.
        self._set_combo_silently(self.cam_combo, str(index))
        self._set_combo_silently(self.res_combo, f"{w}x{h}")
        self.camera_opened.emit(index, w, h)

    def _on_cameras_found(self, indexes) -> None:
        indexes = list(indexes)
        self.cam_combo.blockSignals(True)
        self.cam_combo.clear()
        self.cam_combo.addItems(str(i) for i in indexes)
        self.cam_combo.blockSignals(False)

        if not indexes:
            self.status.setText(
                self.tr("No cameras found -- connect one, Rescan"))
            return

        # First scan only: auto-open the requested (or first) camera.
        if self._initial_camera is not None:
            target = (self._initial_camera
                      if self._initial_camera in indexes else indexes[0])
            self._initial_camera = None
            self._set_combo_silently(self.cam_combo, str(target))
            self._open_current_camera()

    def _on_closed(self) -> None:
        self.status.setText(self.tr("Camera closed"))
        self._pixmap = None
        self._last_frame = None
        self.view.setText(self.tr("No camera"))

    # ------------------------------------------------------ helpers
    def _open_current_camera(self) -> None:
        text = self.cam_combo.currentText()
        if text:
            self.service.open_camera(int(text), self._selected_resolution())

    def _selected_resolution(self) -> Optional[Tuple[int, int]]:
        return self.res_combo.currentData()

    @staticmethod
    def _set_combo_silently(combo: QComboBox, text: str) -> None:
        combo.blockSignals(True)
        if combo.findText(text) < 0:
            combo.addItem(text)
        combo.setCurrentText(text)
        combo.blockSignals(False)

    @staticmethod
    def _frame_to_pixmap(frame: np.ndarray) -> QPixmap:
        h, w, _ = frame.shape
        # Format_BGR888 -> no BGR->RGB conversion needed.
        img = QImage(frame.data, w, h, int(frame.strides[0]),
                     QImage.Format.Format_BGR888)
        return QPixmap.fromImage(img)        # deep copy, safe to keep

    def _render(self) -> None:
        if self._pixmap is None:
            return
        self.view.setPixmap(self._pixmap.scaled(
            self.view.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render()


# ===========================================================================
# 3. CameraPreviewWindow -- standalone preview for a SHARED service
# ===========================================================================
class CameraPreviewWindow(QWidget):
    """Live preview window for an injected (shared) CameraService —
    the Programator's camera view.

    Rules (per the product decision):
      - PREVIEW ONLY: no capture button/shortcut (show_capture=False);
      - show_camera(index): opens the requested camera on the SHARED
        service (switching if another one is open) and raises the
        window;
      - X (closeEvent) closes the CAMERA (the service stops reading
        frames — zero traffic) but NEVER stops the service itself:
        its lifecycle belongs to main.py; CAM_SNAP reopens the
        camera on demand;
      - parented to the host (the Programator) — closes with it,
        and with the session; survives procedure end by design.

    KNOWN EDGE: a manual X during an in-flight CAM_SNAP makes that
    step fail (capture_failed) — a deliberate user action.
    """

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setWindowTitle(self.tr("Camera preview"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.preview = CameraPreviewWidget(
            service=service, parent=self,
            initial_camera=None,      # no auto-open: show_camera() decides
            show_capture=False)
        lay.addWidget(self.preview)

    def show_camera(self, index: int) -> None:
        """Open (or switch to) the requested camera, then raise the
        window. Safe to call repeatedly (Run, dialog edits)."""
        if self.preview.service.current_index() != index:
            self.preview.service.open_camera(index)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        # The user turned the preview off: close the camera so the
        # service stops reading frames — but the shared service
        # thread itself keeps running (main.py owns it).
        self.preview.service.close_camera()
        event.accept()


# ===========================================================================
# 4. Standalone application (dev tool, not part of the product UI)
# ===========================================================================
class MainWindow(QMainWindow):
    """Demo app: preview widget + output settings form."""

    def __init__(self, args=None):
        super().__init__()
        if args is None:
            args = argparse.Namespace(camera=0, dir="captures",
                                      name="capture", start=1, step=1)
        self.setWindowTitle("UVC camera capture (PyQt6)")
        self.resize(1000, 700)

        central = QWidget()
        root = QVBoxLayout(central)

        self.preview = CameraPreviewWidget(initial_camera=args.camera)
        self.preview.set_output_settings(args.dir, args.name,
                                         args.start, args.step)
        root.addWidget(self.preview, 1)

        # -- output settings form --
        form = QFormLayout()

        self.dir_edit = QLineEdit(str(args.dir))
        browse = QPushButton("…")
        browse.setFixedWidth(36)
        browse.clicked.connect(self._browse)
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse)
        form.addRow("Output directory:", dir_row)

        self.name_edit = QLineEdit(args.name)
        form.addRow("File name base:", self.name_edit)

        self.start_spin = QSpinBox()
        self.start_spin.setRange(0, 1_000_000)
        self.start_spin.setValue(args.start)
        self.step_spin = QSpinBox()
        self.step_spin.setRange(1, 1_000_000)
        self.step_spin.setValue(args.step)
        nums = QHBoxLayout()
        nums.addWidget(QLabel("start:"))
        nums.addWidget(self.start_spin)
        nums.addSpacing(12)
        nums.addWidget(QLabel("step [x]:"))
        nums.addWidget(self.step_spin)
        nums.addStretch(1)
        form.addRow("Numbering:", nums)

        root.addLayout(form)
        self.setCentralWidget(central)

        self.statusBar().showMessage("Space = capture, Esc = quit")
        self.preview.photo_saved.connect(
            lambda p: self.statusBar().showMessage(f"Saved: {p}", 5000))
        self.preview.error_occurred.connect(
            lambda m: self.statusBar().showMessage(f"Error: {m}", 5000))

        # form -> widget settings, live
        self.dir_edit.textChanged.connect(lambda _t: self._sync_output())
        self.name_edit.textChanged.connect(lambda _t: self._sync_output())
        self.start_spin.valueChanged.connect(lambda _v: self._sync_output())
        self.step_spin.valueChanged.connect(lambda _v: self._sync_output())

        sc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        sc.activated.connect(self.close)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Output directory", self.dir_edit.text() or ".")
        if d:
            self.dir_edit.setText(d)

    def _sync_output(self) -> None:
        self.preview.set_output_settings(
            self.dir_edit.text().strip() or ".",
            self.name_edit.text().strip() or "capture",
            self.start_spin.value(), self.step_spin.value())

    def closeEvent(self, event) -> None:
        self.preview.shutdown()
        super().closeEvent(event)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Standalone camera capture app (PyQt6).")
    parser.add_argument("--camera", type=int, default=0,
                        help="camera index to open at startup")
    parser.add_argument("--dir", default="captures",
                        help="output directory")
    parser.add_argument("--name", default="capture",
                        help="file name base")
    parser.add_argument("--start", type=int, default=1,
                        help="first counter value when file exists")
    parser.add_argument("--step", type=int, default=1,
                        help="counter increment [x]")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv if argv is None else argv)
    win = MainWindow(args)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())