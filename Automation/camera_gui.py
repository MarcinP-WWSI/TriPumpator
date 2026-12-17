"""
camera_gui.py -- PyQt6 layer on top of camera_core.

Integration levels:

1. CameraService (QThread)  -- signal-based API, no widgets involved.
   One service = ONE camera index, for its whole life (the pump
   pattern: one pump = one port = one thread). Switching cameras
   means ANOTHER service, never reopening this one.

   Open idempotence: GUI-thread callers check is_camera_open()
   then open_camera() (bring_up, the runner) — while a slow DSHOW
   open (device handshake + warm-up, ~0.5-2 s) is in flight, the
   check must report "open" so the second request is not even sent.
   Invariant: _opening_index is armed ONLY in _open_device and
   cleared ONLY in its finally; _close_device never touches it.
   Service-thread commands are serial, so no command can ever
   meet an armed marker (the previous open's finally has run).

2. CameraManager            -- app-scoped owner of N services:
   manager.service(index) creates lazily (one per index),
   stop_all() ends them all. The Programator/main integration
   point for MULTI-camera work.

3. CameraPreviewWidget      -- embeddable widget: live view +
   controls. lock_camera=<index> binds it to ONE camera: the
   camera opens DIRECTLY at construction (no scan — scanning
   probes every index by opening it, seconds each on Windows
   DSHOW, colliding with the other cameras' services; found on
   hardware: 'both previews dead until the first procedure run').

4. CameraPreviewWindow      -- standalone PREVIEW window for a
   SHARED service: preview only. index= binds it to one camera
   (per-camera previews). bring_up() self-heals (a closed camera
   reopens; opens are idempotent). The ⟳ Reopen button forces a
   fresh close+open. X closes the camera but never the service.
   Geometry: camera{index}_geometry via the `settings` seam —
   restored in __init__ (before show), saved in closeEvent AND
   by the host's explicit save_geometry() (a parent close does
   not run child closeEvents in a useful order).

5. MainWindow / main()      -- standalone application (dev tool).

Test seams: CameraService(device_factory=..., scan_source=...);
CameraManager passes them through. Errors are translated via
QCoreApplication.translate("camera", ...); widget strings via
tr().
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
# 1. CameraService -- ONE camera, threaded, signal-based API
# ===========================================================================
class CameraService(QThread):
    """
    All OpenCV work for ONE camera index happens on this service's
    own thread; every public method is safe to call from the GUI
    thread. Commands are queued and results reported via signals.

    Signals:
        frame_ready(object)       np.ndarray (BGR), ~camera fps
        photo_saved(object)       Path of the saved JPEG
        capture_failed(str)      capture could not be made
        camera_opened(int,int,int) (index, width, height) in use
        cameras_found(object)     list[int] after scan_cameras()
        closed()                  camera closed
        error_occurred(str)       open failure, camera lost, etc.

    device_factory: test seam -- callable(index, resolution) -> an
    object with the CameraDevice interface. Default: the real one.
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
        # Idempotent opens: non-None while an open command is being
        # executed on this thread. Armed ONLY in _open_device,
        # cleared ONLY in its finally (see the class docstring
        # invariant — _close_device must never touch it).
        self._opening_index: Optional[int] = None

    # ------------------------------------------------ real device builder
    @staticmethod
    def _real_device(index: int, resolution) -> "CameraDevice":
        return CameraDevice(index, resolution)

    # ------------------------------------------------ public API (GUI thread)
    def open_camera(self, index: int,
                    resolution: Optional[Tuple[int, int]] = None) -> None:
        """Open THIS service's camera. Queue-serialized on the
        service thread; the in-flight guard makes duplicates
        no-ops. Result via camera_opened / error_occurred."""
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
        """Rescan (releases the camera during the scan, reopens
        after). Result via cameras_found. NOTE: probing every index
        by opening it is SLOW on Windows DSHOW — bound previews
        never scan (they know their camera)."""
        self._commands.put(("scan",))

    def stop(self) -> None:
        """Stop the thread and release the camera. Blocking."""
        self._run = False
        self.wait(5000)

    def is_camera_open(self) -> bool:
        """True when the device is open OR an open is in flight
        (the idempotence key for check-then-open callers: bring_up,
        the CAM_SNAP runner — they must not fire a second open into
        a slow DSHOW handshake; found on hardware as 'sometimes
        loads dead'). GUI-thread read: GIL-atomic."""
        return (self._device is not None and self._device.is_open) \
            or self._opening_index is not None

    def current_index(self) -> Optional[int]:
        """Index of the open camera; None when closed (and during
        an in-flight open — callers use is_camera_open for that).
        GUI-thread read (GIL-atomic reference)."""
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
        # Idempotence guards (check-then-open callers race a slow
        # open): an open in flight, or the device already open on
        # this index -> nothing to do.
        if self._opening_index is not None:
            return
        if self._device is not None and self._device.is_open \
                and self._device.index == index:
            return
        self._opening_index = index      # armed BEFORE the slow part
        try:
            self._close_device()         # release the previous one
            dev = self._device_factory(index, resolution)
            dev.open()  # slow: DSHOW handshake + warm-up — THIS thread
            self._device = dev
            self._last_resolution = resolution
            self._fail_streak = 0
            self.camera_opened.emit(index, *dev.resolution)
        except CameraError as exc:
            self.error_occurred.emit(_tr(str(exc)))
        finally:
            self._opening_index = None   # the ONLY clearing point

    def _close_device(self) -> None:
        # NOTE: _opening_index is deliberately NOT cleared here.
        # _open_device arms the marker and then calls this — clearing
        # it here would reset the marker MID-OPEN and kill the whole
        # idempotence guard (a bug found in review of the earlier
        # fragment fix). Commands are serial on this thread, so this
        # method never runs while an open command is in flight.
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
# 2. CameraManager -- one service PER CAMERA INDEX (app-scoped)
# ===========================================================================
class CameraManager:
    """Owns one CameraService per camera index — the pump pattern
    (one pump = one port = one thread; one camera = one index = one
    thread). A camera opened once STAYS open in its service: no
    reopen ping-pong between preview and CAM_SNAP steps (the
    slowness found with two cameras on a single shared service).

    service(index): lazily creates AND starts the service for that
    index; the same object every time. Also the runner's provider:
    ProcedureRunner(camera_provider=manager.service).
    stop_all(): ends every service (aboutToQuit in main.py).

    The manager holds no Qt parent — services are QThreads kept
    alive by the dict; stop_all() before app exit is the contract.
    """

    def __init__(self, *,
                 device_factory: Optional[Callable] = None,
                 scan_source: Optional[Callable] = None):
        self._device_factory = device_factory
        self._scan_source = scan_source
        self._services: dict[int, CameraService] = {}

    def service(self, index: int) -> CameraService:
        """The (started) service of ONE camera index. Created on
        first use; identity preserved afterwards."""
        if index not in self._services:
            svc = CameraService(device_factory=self._device_factory,
                                scan_source=self._scan_source)
            svc.start()
            self._services[index] = svc
        return self._services[index]

    def stop_all(self) -> None:
        """Stop every service, releasing every camera."""
        for svc in self._services.values():
            svc.stop()
        self._services.clear()


# ===========================================================================
# 3. CameraPreviewWidget -- embeddable widget
# ===========================================================================
class CameraPreviewWidget(QWidget):
    """
    Live view + capture button + (optional) camera/resolution
    controls.

    The widget either creates its own CameraService or reuses one
    passed in the constructor (a shared service: never stopped by
    the widget — the host owns the lifecycle).

    lock_camera=<index>: bind the widget to ONE camera — the
    switching combo hides and the bound camera opens DIRECTLY at
    construction (no scan: probing every index by opening it takes
    seconds each on Windows DSHOW and collides with the other
    cameras' services — the 'dead previews until first Run' found
    on hardware). This is the per-camera preview mode.
    show_capture=False: a pure preview (no button, no Space) — the
    CameraPreviewWindow mode.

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
                 debounce_s: float = 0.3, show_capture: bool = True,
                 lock_camera: Optional[int] = None):
        super().__init__(parent)
        self.owns_service = service is None
        self.service = service or CameraService(self)
        self._debounce_s = debounce_s
        self._last_shot_at = 0.0
        self._last_frame: Optional[np.ndarray] = None
        self._pixmap: Optional[QPixmap] = None
        self._lock = lock_camera
        # a locked widget opens ITS camera directly at construction
        self._initial_camera = lock_camera if lock_camera is not None \
            else initial_camera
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
        if self._lock is not None:
            # BOUND: open directly. A scan here probes EVERY index
            # by opening it — seconds each on Windows DSHOW,
            # colliding with the other cameras' services (found on
            # hardware: 'both previews dead until the first
            # procedure run'; CAM_SNAP opened directly, hence
            # worked after Run).
            self.status.setText(self.tr("Opening camera…"))
            self.service.open_camera(self._lock)
        else:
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
        """Stop the underlying service thread. Only meaningful when
        the widget OWNS the service; an injected (shared) service
        is the host's business — this widget must never stop it."""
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

        cam_label = QLabel(self.tr("Camera:"))
        ch.addWidget(cam_label)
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

        if self._lock is not None:
            # bound to one camera: no switching UI (opening another
            # camera = another window, another service)
            cam_label.hide()
            self.cam_combo.hide()
            rescan.hide()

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
        # Debounced: a focused button also fires on Space, and
        # holding Space auto-repeats -- this prevents accidental
        # double shots.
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
        # (Free widgets only — bound widgets open directly at
        # construction and never scan.)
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
        if self._lock is not None:
            # bound: always OUR camera (the combo is hidden anyway)
            self.service.open_camera(self._lock,
                                     self._selected_resolution())
            return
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
# 4. CameraPreviewWindow -- standalone preview for a SHARED service
# ===========================================================================
class CameraPreviewWindow(QWidget):
    """Live preview window for an injected (shared) CameraService —
    the Programator's camera view.

    index=<int>: the window is BOUND to that camera (per-camera
    previews): the combo hides, the camera opens DIRECTLY at
    construction (no scan), the title carries the index.

    index=None: the free mode (the switching combo stays) — kept
    for the standalone/dev usage; the Programator uses bound
    windows.

    Geometry: camera{index}_geometry in tripumpator.json via the
    `settings` seam (the Programator passes its JsonSettings).
    Restored in __init__ BEFORE show (the DWM frame lesson);
    saved in OUR closeEvent (manual X) AND by the host's explicit
    save_geometry() loop — a parent close does NOT run child
    closeEvents in a useful order, so the Programator handles the
    session-end path itself.

    Rules (product decision):
      - PREVIEW ONLY: no capture button/shortcut;
      - bring_up() SELF-HEALS: a closed camera (X earlier, an
        unplug) reopens — opens are idempotent on the service, so
        the check-then-open race is harmless;
      - the ⟳ Reopen button: a manual fresh close+open (driver
        hiccups, replug). NOTE: reopening during an in-flight
        CAM_SNAP makes that step fail — a deliberate user action;
      - X closes the CAMERA (the service stops reading frames) but
        never the shared service itself;
      - parented to the host — closes with it (hence with the
        session); survives a procedure end.
    """

    def __init__(self, service, index: Optional[int] = None,
                 parent=None, settings=None):
        super().__init__(parent)
        self._index = index
        self._settings = settings      # JsonSettings-like; None = dev mode
        self.setWindowFlag(Qt.WindowType.Tool, True)
        if index is None:
            self.setWindowTitle(self.tr("Camera preview"))
            self.refresh_btn = None    # free mode: no reopen UI
        else:
            self.setWindowTitle(
                self.tr("Camera preview — {}").format(index))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        if index is not None:
            bar = QHBoxLayout()
            bar.setContentsMargins(4, 4, 4, 0)
            self.refresh_btn = QPushButton(self.tr("⟳ Reopen"))
            self.refresh_btn.setToolTip(self.tr(
                "Close and reopen the camera — for hiccups, replugs "
                "or after closing it.\nNOTE: clicking during a running "
                "procedure's camera step fails that step."))
            self.refresh_btn.clicked.connect(self.reopen)
            bar.addWidget(self.refresh_btn)
            bar.addStretch()
            lay.addLayout(bar)
        self.preview = CameraPreviewWidget(
            service=service, parent=self,
            initial_camera=None,      # lock/index decides the open
            show_capture=False,
            lock_camera=index)
        lay.addWidget(self.preview)
        # GEOMETRY: restore BEFORE show. A broken/missing record
        # falls back to defaults — silently by design.
        if self._settings is not None and self._index is not None:
            from PyQt6.QtCore import QByteArray
            b64 = self._settings.value(
                f"camera{self._index}_geometry")
            if isinstance(b64, str) and b64:
                try:
                    self.restoreGeometry(
                        QByteArray.fromBase64(b64.encode("ascii")))
                except Exception:
                    pass

    @property
    def index(self) -> Optional[int]:
        return self._index

    def save_geometry(self) -> None:
        """Persist the geometry. Called from OUR closeEvent (manual
        X) and from the host's close loop (session end — child
        closeEvents are not run in a useful order on parent
        close)."""
        if self._settings is not None and self._index is not None:
            self._settings.setValue(
                f"camera{self._index}_geometry",
                self.saveGeometry().toBase64().data().decode("ascii"))

    def show_camera(self, index: int) -> None:
        """Compat API. On a BOUND window: raise only — the binding
        wins. On a free window: the old switch behavior."""
        if self._index is not None:
            self.bring_up()
            return
        if self.preview.service.current_index() != index:
            self.preview.service.open_camera(index)
        self.show()
        self.raise_()
        self.activateWindow()

    def bring_up(self) -> None:
        """Show + raise; on a BOUND window also SELF-HEAL: a closed
        camera (X earlier, an unplug) reopens. The open is
        IDEMPOTENT on the service (is_camera_open reports True
        while an open is in flight), so a check during another
        in-flight open is a harmless no-op, not a kill."""
        if self._index is not None \
                and not self.preview.service.is_camera_open():
            self.preview.service.open_camera(self._index)
        self.show()
        self.raise_()
        self.activateWindow()

    def reopen(self) -> None:
        """Manual refresh of a BOUND camera: close + open (a fresh
        device handle). The command queue guarantees the order on
        the service thread."""
        if self._index is not None:
            self.preview.service.close_camera()
            self.preview.service.open_camera(self._index)

    def closeEvent(self, event) -> None:
        # Manual X: save the geometry FIRST (read it while the
        # window is intact), then close the camera so the service
        # stops reading frames — the shared service thread itself
        # keeps running (its owner manages it).
        self.save_geometry()
        self.preview.service.close_camera()
        event.accept()


# ===========================================================================
# 5. Standalone application (dev tool, not part of the product UI)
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