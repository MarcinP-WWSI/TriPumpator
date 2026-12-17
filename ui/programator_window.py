"""Programator: designing and running pump procedures step by step.

Palette (from PROC_COMMANDS) -> step strip (describe) -> Run.
Step editing: _StepDialog (arguments per CommandSpec, pumps as
checkboxes, validation against session capabilities on OK).

Runner: ProcedureRunner (GUI thread, WAIT on QTimer). The window
shows step-by-step progress; closing the window while running ->
stop.

camera_provider: callable(index) -> a CameraService of that index
(the CameraManager pattern; Session hands in manager.service).
None = CAM_SNAP procedures are rejected at Run. Multi-camera
previews: one CameraPreviewWindow PER CAMERA (bound, index=), all
parented to this window — hence closing with the session.
  - EDITING a CAM_SNAP step: the dialog live-follows the camera
    spin -> show_camera() raises the window of that camera;
  - Run: previews open for EVERY camera the procedure uses
    (in step order; each camera lives in its own service — cheap).
X on a preview closes only that camera; the procedure reopens it
on demand.

Localization: user-facing strings are wound in tr() (English is
the source language; Polish comes from a .qm catalog). Lookups of
commands/conditions go through item DATA, never through translated
label text.
"""

from __future__ import annotations

import re
from pathlib import Path

from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from core.pump.base import PumpCapabilities
from core.pump.worker import PumpHandle
from core.proc.runner import ProcedureRunner
from core.proc.steps import (
    CommandStep, CommandSpec, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd, PROC_COMMANDS, CONDITIONS, describe, CondCmd
)
from core.proc.storage import (
    PROC_DIR, PROC_SUFFIX, ProcStorageError, load_procedure,
    save_procedure,
)

from ui.selector_window import JsonSettings

def _spin(lo=0.0, hi=99999.0, dec=3, val=1.0) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(lo, hi)
    sb.setDecimals(dec)
    sb.setValue(val)
    return sb

def _pick_imf(edit: QLineEdit) -> None:
    # Module-level helper: QApplication.translate with the window
    # context (tr() is only available on QObject subclasses).
    path, _ = QFileDialog.getOpenFileName(
        edit,
        QApplication.translate(
            "ProgramatorWindow", "Select IviumSoft measurement file"),
        str(PROC_DIR),
        QApplication.translate(
            "ProgramatorWindow",
            "IviumSoft measurements (*.imf);;All files (*)"))
    if path:
        edit.setText(path)


def _pick_dir(edit: QLineEdit) -> None:
    # CAM_SNAP output directory picker (module-level for the same
    # reason as _pick_imf).
    d = QFileDialog.getExistingDirectory(
        edit,
        QApplication.translate(
            "ProgramatorWindow", "Output directory"),
        edit.text().strip() or str(PROC_DIR))
    if d:
        edit.setText(d)


class _StepDialog(QDialog):
    """Editing a single CommandStep (or a loop). OK = validation
    against caps.

    camera_view: anything with show_camera(index) — the Programator
    itself. When the edited step is CAM_SNAP, the dialog live-follows
    the camera spin (valueChanged -> show_camera), so the user aims
    the shot while typing the path. None = no preview (tests)."""

    def __init__(self, step, pids: list[int],
                 caps: dict[int, PumpCapabilities], parent=None,
                 camera_view=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Step"))
        self._step = step
        self._pids = pids
        self._caps = caps
        self._camera_view = camera_view
        self.count_spin = None
        self.extra_box = None
        self._fields: dict[str, QWidget] = {}
        self._pump_checks: dict[int, QCheckBox] = {}
        self._all_box = None
        lay = QVBoxLayout(self)

        if isinstance(step, LoopStartStep):
            lay.addWidget(QLabel(self.tr("Loop repetitions:")))
            self.count_spin = _spin(1, 999, 0, float(step.count))
            lay.addWidget(self.count_spin)
        elif isinstance(step, ConditionStep):
            from core.proc.steps import ON_TIMEOUT
            lay.addWidget(QLabel(self.tr("IF:")))
            self.cond_combo = QComboBox()
            # DATA = CondCmd: identity lookups never go through
            # (translatable) label text.
            for cond, spec in CONDITIONS.items():
                self.cond_combo.addItem(self.tr(spec.label), cond)
            self.cond_combo.setCurrentIndex(
                max(self.cond_combo.findData(step.cond), 0))
            lay.addWidget(self.cond_combo)

            lay.addWidget(QLabel(self.tr("Pump:")))
            self.cond_pump_combo = QComboBox()
            self.cond_pump_combo.addItem(
                self.tr("— measurement (no pump) —"), None)
            for pid in pids:
                self.cond_pump_combo.addItem(
                    self.tr("pump {}").format(pid), pid)
            if step.pump is None:
                self.cond_pump_combo.setCurrentIndex(0)
            else:
                i = self.cond_pump_combo.findData(step.pump)
                self.cond_pump_combo.setCurrentIndex(max(i, 0))
            lay.addWidget(self.cond_pump_combo)

            # arguments (visible only for conditions that have them)
            self.cond_value_spin = _spin(val=float(
                step.args.get("value", 1.0)))
            self.cond_unit_combo = QComboBox()
            ref = caps[pids[0]] if pids else None
            if ref:
                self.cond_unit_combo.addItems(list(ref.volume_units))
            self.cond_unit_combo.setCurrentText(
                step.args.get("unit", ref.volume_units[0] if ref
                else "mL"))
            lay.addWidget(self.cond_value_spin)
            lay.addWidget(self.cond_unit_combo)
            self.cond_combo.currentIndexChanged.connect(
                self._on_cond_changed)
            self._on_cond_changed(self.cond_combo.currentIndex())

            lay.addWidget(QLabel(self.tr("Timeout [s]:")))
            self.cond_timeout_spin = _spin(0.1, 99999.0, 1,
                                           float(step.timeout_s))
            lay.addWidget(self.cond_timeout_spin)

            lay.addWidget(QLabel(self.tr("On timeout:")))
            self.cond_on_timeout_combo = QComboBox()
            # "error"/"continue" are PROTOCOL values (stored in JSON)
            # — deliberately not translated.
            self.cond_on_timeout_combo.addItems(list(ON_TIMEOUT))
            self.cond_on_timeout_combo.setCurrentText(step.on_timeout)
            lay.addWidget(self.cond_on_timeout_combo)
            self.extra_box = None
        else:
            self.count_spin = None
            spec = PROC_COMMANDS[step.cmd]
            grid = QGridLayout()
            lay.addLayout(grid)
            self._fields: dict[str, QWidget] = {}
            row = 0
            for name in spec.args:
                if name == "file_path":
                    grid.addWidget(QLabel(self.tr(".imf file:")),
                                   row, 0)
                    w = QLineEdit(str(step.args.get(name, "")))
                    browse = QPushButton("…")
                    browse.setFixedWidth(34)
                    browse.clicked.connect(
                        lambda _, le=w: _pick_imf(le))
                    box = QHBoxLayout()
                    box.addWidget(w)
                    box.addWidget(browse)
                    wrap = QWidget()
                    wrap.setLayout(box)
                    self._fields[name] = w
                    w._browse_btn = browse  # keep the reference
                    grid.addWidget(wrap, row, 1)
                    row += 1
                    continue
                if name == "camera":
                    grid.addWidget(QLabel(self.tr("Camera:")), row, 0)
                    w = QSpinBox()
                    w.setRange(0, 9)
                    w.setValue(int(step.args.get(name, 0)))
                    self._fields[name] = w
                    grid.addWidget(w, row, 1)
                    row += 1
                    continue
                if name == "directory":
                    grid.addWidget(QLabel(self.tr("Directory:")), row, 0)
                    w = QLineEdit(str(step.args.get(name, "")))
                    browse = QPushButton("…")
                    browse.setFixedWidth(34)
                    browse.clicked.connect(
                        lambda _, le=w: _pick_dir(le))
                    box = QHBoxLayout()
                    box.addWidget(w)
                    box.addWidget(browse)
                    wrap = QWidget()
                    wrap.setLayout(box)
                    self._fields[name] = w
                    w._browse_btn = browse  # keep the reference
                    grid.addWidget(wrap, row, 1)
                    row += 1
                    continue
                if name == "basename":
                    grid.addWidget(QLabel(self.tr("File name base:")),
                                   row, 0)
                    w = QLineEdit(str(step.args.get(name, "")))
                    self._fields[name] = w
                    grid.addWidget(w, row, 1)
                    row += 1
                    continue
                grid.addWidget(QLabel(f"{name}:"), row, 0)
                if name in ("unit",) and step.cmd is ProcCmd.SET_RATE:
                    ref_caps = caps[pids[0]] if pids else None
                    w = QComboBox()
                    if ref_caps:
                        w.addItems(list(ref_caps.rate_units))
                    self._fields[name] = w
                elif name == "unit" and step.cmd is ProcCmd.SET_TARGET_VOLUME:
                    ref_caps = caps[pids[0]] if pids else None
                    w = QComboBox()
                    if ref_caps:
                        w.addItems(list(ref_caps.volume_units))
                    self._fields[name] = w
                elif name == "direction":
                    ref_caps = caps[pids[0]] if pids else None
                    w = QComboBox()
                    if ref_caps:
                        w.addItems(list(ref_caps.directions))
                    self._fields[name] = w
                elif name == "seconds":
                    w = _spin(0.1, 99999.0, 1,
                              float(step.args.get(name, 1.0)))
                    self._fields[name] = w
                else:
                    v = float(step.args.get(name, 1.0))
                    w = _spin(val=v)
                    self._fields[name] = w
                grid.addWidget(w, row, 1)
                row += 1

            # CAM_SNAP editing: the camera spin drives the preview
            # live (aim the shot while typing the path)
            if step.cmd is ProcCmd.CAM_SNAP and self._camera_view:
                self._fields["camera"].valueChanged.connect(
                    lambda i, cv=self._camera_view: cv.show_camera(i))

            # pumps: checkboxes + "all"
            if PROC_COMMANDS[step.cmd].needs_pumps:
                lay.addWidget(QLabel(self.tr("Pumps:")))
                self._pump_checks: dict[int, QCheckBox] = {}
                all_box = QCheckBox(self.tr("all"))
                if step.pumps is None:
                    all_box.setChecked(True)
                lay.addWidget(all_box)
                for pid in pids:
                    cb = QCheckBox(self.tr("pump {} ({})").format(
                        pid, caps[pid].name))
                    if step.pumps is not None and pid in step.pumps:
                        cb.setChecked(True)
                    self._pump_checks[pid] = cb
                    lay.addWidget(cb)
                self._all_box = all_box

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        # CAM_SNAP editing: show the preview up front (the current
        # spin value) — the user sees the camera before touching
        # anything
        if isinstance(step, CommandStep) \
                and step.cmd is ProcCmd.CAM_SNAP \
                and self._camera_view:
            self._camera_view.show_camera(
                self._fields["camera"].value())

    def _on_cond_changed(self, index: int) -> None:
        """Show/hide argument fields per condition (DISPENSED_GE
        only). Decides on the item DATA — the label text is
        translatable."""
        from core.proc.steps import CondCmd
        cond = self.cond_combo.itemData(index)
        has_args = cond is CondCmd.DISPENSED_GE
        self.cond_value_spin.setVisible(has_args)
        self.cond_unit_combo.setVisible(has_args)
        # UX touch: describe the value (the spin appears right
        # under "Pump:", no label needed)
        self.cond_value_spin.setToolTip(
            self.tr("dispensed volume threshold (mL/µL)")
            if has_args else "")

    def _cond_result_step(self, step: ConditionStep) -> ConditionStep:
        cond = self.cond_combo.currentData()
        pump = self.cond_pump_combo.currentData()
        args: dict = {}
        if cond is CondCmd.DISPENSED_GE:
            args = {"value": self.cond_value_spin.value(),
                    "unit": self.cond_unit_combo.currentText()}
        return ConditionStep(cond, pump, args,
                             timeout_s=self.cond_timeout_spin.value(),
                             on_timeout=self.cond_on_timeout_combo
                             .currentText())
    def result_step(self):
        """A new step from the dialog fields (no validation — the
        caller does that)."""
        if self.count_spin is not None:
            return LoopStartStep(int(self.count_spin.value()))
        if isinstance(self._step, ConditionStep):
            return self._cond_result_step(self._step)
        args = {}
        for name, w in self._fields.items():
            if isinstance(w, QComboBox):
                args[name] = w.currentText()
            elif isinstance(w, QLineEdit):
                args[name] = w.text().strip()
            elif isinstance(w, QSpinBox):
                args[name] = int(w.value())   # camera index: int
            else:
                args[name] = w.value()
        if getattr(self, "_all_box", None) is not None:
            if self._all_box.isChecked():
                pumps = None
            else:
                pumps = tuple(pid for pid, cb in self._pump_checks.items()
                              if cb.isChecked())
        else:
            pumps = self._step.pumps
        return CommandStep(self._step.cmd, pumps, args)


class ProgramatorWindow(QMainWindow):
    closed = pyqtSignal()

    def __init__(self, handles: dict[int, PumpHandle],
                 camera_provider=None, parent=None, settings=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.setWindowTitle(self.tr("TriPumpator — Programator"))
        self._handles = dict(handles)
        self._camera_provider = camera_provider
        self._camera_views: dict[int, object] = {}  # index -> window
        # ONE settings instance for the whole session (passed by
        # Session): preview geometries go through the SAME dict
        # Session writes. A SECOND JsonSettings here would write a
        # STALE dict on prog close and atomically wipe Session's
        # fresh geometries — found as 'the whole geometry sometimes
        # doesn't stick'. The collapse-toggle lesson, not repeated
        # this time.
        if settings is not None:
            self._cam_settings = settings
        else:
            from ui.selector_window import JsonSettings
            self._cam_settings = JsonSettings()  # standalone/tests
        self._runner = ProcedureRunner(self._handles,
                                       camera_provider=camera_provider)
        self._steps: list = []

        self._runner.step_changed.connect(self._on_step)
        self._runner.finished.connect(self._on_finished)
        self._runner.stopped.connect(self._on_stopped)
        self._runner.error.connect(self._on_runner_error)

        central = QWidget()
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self.status_label = QLabel(self.tr("ready"))
        top.addWidget(self.status_label)
        top.addStretch()
        self.add_loop_btn = QPushButton(self.tr("+ Loop"))
        self.add_loop_btn.clicked.connect(self._add_loop)
        top.addWidget(self.add_loop_btn)
        root.addLayout(top)

        cols = QHBoxLayout()
        # palette
        pal_col = QVBoxLayout()
        pal_col.addWidget(QLabel(self.tr("Commands:")))
        self.palette = QListWidget()
        # QListWidget.addItem has NO (text, data) overload (unlike
        # QComboBox) — the command identity rides in
        # QListWidgetItem.setData.
        for cmd, spec in PROC_COMMANDS.items():
            it = QListWidgetItem(self.tr(spec.label))
            it.setData(Qt.ItemDataRole.UserRole, cmd)
            self.palette.addItem(it)
        it = QListWidgetItem(self.tr("IF…"))
        it.setData(Qt.ItemDataRole.UserRole, None)
        self.palette.addItem(it)
        self.palette.itemClicked.connect(self._on_palette)
        pal_col.addWidget(self.palette)
        cols.addLayout(pal_col, 1)

        # procedure strip
        proc_col = QVBoxLayout()
        proc_col.addWidget(QLabel(self.tr("Procedure:")))
        self.steps_list = QListWidget()
        self.steps_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.steps_list.itemDoubleClicked.connect(self._on_edit)
        proc_col.addWidget(self.steps_list)
        edit_row = QHBoxLayout()
        self.up_btn = QPushButton("▲")
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn = QPushButton("▼")
        self.down_btn.clicked.connect(lambda: self._move(+1))
        self.edit_btn = QPushButton(self.tr("Edit"))
        self.edit_btn.clicked.connect(self._on_edit_btn)
        self.del_btn = QPushButton(self.tr("Delete"))
        self.del_btn.clicked.connect(self._on_delete)
        for b in (self.up_btn, self.down_btn, self.edit_btn, self.del_btn):
            edit_row.addWidget(b)
        proc_col.addLayout(edit_row)
        cols.addLayout(proc_col, 3)
        root.addLayout(cols)

        run_row = QHBoxLayout()
        self.run_btn = QPushButton(self.tr("▶ Run"))
        self.run_btn.setStyleSheet("font-weight: bold;")
        self.run_btn.clicked.connect(self._on_run)
        self.stop_btn = QPushButton(self.tr("■ Stop"))
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop)
        run_row.addWidget(self.run_btn)
        run_row.addWidget(self.stop_btn)
        self.save_btn = QPushButton(self.tr("💾 Save"))
        self.save_btn.clicked.connect(self._on_save)
        self.load_btn = QPushButton(self.tr("📂 Load"))
        self.load_btn.clicked.connect(self._on_load)
        run_row.addWidget(self.save_btn)
        run_row.addWidget(self.load_btn)
        run_row.addStretch()
        root.addLayout(run_row)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #e65100;")
        root.addWidget(self.error_label)

        self.setCentralWidget(central)

    # ------------------------------------------------------------ camera

    def _ensure_camera_view(self, index: int):
        """The BOUND preview window of ONE camera, created lazily.
        Parented to self: closes with the Programator (hence with
        the session). X closes only that camera. Geometry restored
        from camera{index}_geometry (BEFORE show), saved on close.

        Injected windows (tests) win over creation — checked FIRST,
        so a stub in _camera_views works without any provider.
        """
        if index in self._camera_views:
            return self._camera_views[index]
        if self._camera_provider is None:
            return None
        from Automation.camera_gui import CameraPreviewWindow
        win = CameraPreviewWindow(self._camera_provider(index),
                                  index=index, parent=self,
                                  settings=self._cam_settings)
        self._camera_views[index] = win
        return win

    def show_camera(self, index: int) -> None:
        """Raise the preview window of the given camera (creating it
        lazily). The _StepDialog calls this live on spin changes."""
        if (view := self._ensure_camera_view(index)) is not None:
            view.bring_up()

    def _camera_indices(self) -> list[int]:
        """Camera indices used by the procedure, in step order,
        without duplicates."""
        seen: list[int] = []
        for s in self._steps:
            if isinstance(s, CommandStep) and s.cmd is ProcCmd.CAM_SNAP:
                i = int(s.args.get("camera", 0))
                if i not in seen:
                    seen.append(i)
        return seen

    def _open_camera_previews(self) -> None:
        """Raise the preview window of EVERY camera the procedure
        uses (creating lazily) — used at Run AND after LOADING a
        procedure (found: a loaded procedure with camera steps left
        the previews closed until Run)."""
        for index in self._camera_indices():
            if (view := self._ensure_camera_view(index)) is not None:
                view.bring_up()

    # ------------------------------------------------------------ list

    def _refresh_list(self, select: int | None = None) -> None:
        self.steps_list.clear()
        for step in self._steps:
            self.steps_list.addItem(describe(step))
        if select is not None and 0 <= select < len(self._steps):
            self.steps_list.setCurrentRow(select)

    def _sel(self) -> int:
        return self.steps_list.currentRow() if self.steps_list.count() else -1

    def _on_palette(self, item) -> None:
        if self._runner.is_running():
            return
        cmd = item.data(Qt.ItemDataRole.UserRole)
        pos = self._sel() + 1 if self._sel() >= 0 else len(self._steps)
        caps_map = {p: h.capabilities for p, h in self._handles.items()}
        pids = list(self._handles)
        if cmd is None:            # the "IF…" palette entry
            step = ConditionStep(CondCmd.STOPPED,
                                 pids[0] if pids else 1)
        else:
            step = CommandStep(cmd)
        # a camera step being ADDED: the dialog follows the spin
        view = self if isinstance(step, CommandStep) \
            and step.cmd is ProcCmd.CAM_SNAP else None
        dlg = _StepDialog(step, pids, caps_map, self,
                          camera_view=view)
        if dlg.exec():
            self._steps.insert(pos, dlg.result_step())
            self._refresh_list(pos)

    def _add_loop(self) -> None:
        pos = self._sel() + 1 if self._sel() >= 0 else len(self._steps)
        self._steps.insert(pos, LoopStartStep(2))
        self._steps.insert(pos + 1, LoopEndStep())
        self._refresh_list(pos)

    def _on_edit_btn(self) -> None:
        if self._sel() >= 0:
            self._on_edit(self.steps_list.currentItem())

    def _on_edit(self, item) -> None:
        if self._runner.is_running() or self._sel() < 0:
            return
        idx = self._sel()
        step = self._steps[idx]
        if isinstance(step, LoopEndStep):
            return
        # a camera step being EDITED: the dialog follows the spin
        view = self if isinstance(step, CommandStep) \
            and step.cmd is ProcCmd.CAM_SNAP else None
        dlg = _StepDialog(step, list(self._handles),
                          {p: h.capabilities for p, h in self._handles.items()},
                          self, camera_view=view)
        if dlg.exec():
            self._steps[idx] = dlg.result_step()
            self._refresh_list(idx)

    def _on_delete(self) -> None:
        if self._runner.is_running() or self._sel() < 0:
            return
        idx = self._sel()
        del self._steps[idx]
        self._refresh_list(min(idx, len(self._steps) - 1))

    def _move(self, delta: int) -> None:
        if self._runner.is_running() or self._sel() < 0:
            return
        idx = self._sel()
        new = idx + delta
        if not 0 <= new < len(self._steps):
            return
        self._steps.insert(new, self._steps.pop(idx))
        self._refresh_list(new)

    # -------------------------------------------------------------- run

    def _on_run(self) -> None:
        self.error_label.setText("")
        from core.proc.steps import validate
        caps = {p: h.capabilities for p, h in self._handles.items()}
        errs = validate(self._steps, caps)
        if errs:
            self.error_label.setText(";\n".join(errs[:3]))
            if len(errs) > 3:
                self.error_label.setText(
                    self.error_label.text()
                    + self.tr("; …(+{})").format(len(errs) - 3))
            return
        # open the preview of EVERY camera the procedure uses (in
        # step order) — each lives in its own service, so this is
        # cheap; no reopen ping-pong
        for index in self._camera_indices():
            if (view := self._ensure_camera_view(index)) is not None:
                view.bring_up()
        self._runner.run(self._steps)
        running = self._runner.is_running()
        self.run_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)

    # ------------------------------------------------------ persistence

    def _on_save(self) -> None:
        if self._runner.is_running():
            self.error_label.setText(
                self.tr("stop the procedure before saving"))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr("Save procedure"), str(PROC_DIR),
            f"{self.tr('Procedures')} (*{PROC_SUFFIX})"
            f";;{self.tr('All files')} (*)")
        if not path:
            return
        try:
            save_procedure(self._steps, path)
            self.status_label.setText(
                self.tr("saved: {}").format(Path(path).name))
            self.error_label.setText("")
        except ProcStorageError as e:
            self.error_label.setText(str(e))

    def _on_load(self) -> None:
        if self._runner.is_running():
            self.error_label.setText(
                self.tr("stop the procedure before loading"))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("Load procedure"), str(PROC_DIR),
            f"{self.tr('Procedures')} (*{PROC_SUFFIX})"
            f";;{self.tr('All files')} (*)")
        if not path:
            return
        try:
            steps = load_procedure(path)
        except ProcStorageError as e:
            self.error_label.setText(str(e))
            return
        self._steps = steps
        self._refresh_list()
        # a loaded procedure with camera steps gets its previews up
        # right away (aim the cameras before editing/running)
        self._open_camera_previews()
        self.status_label.setText(
            self.tr("loaded: {} ({})").format(
                Path(path).name, len(steps)))
        self.error_label.setText("")

    def _on_stop(self) -> None:
        self._runner.stop()

    def _on_step(self, index: int, total: int, text: str) -> None:
        """Format: [Loop c/t] Step i/n: <description>[ — ticker].
        The [Loop c/t] prefix is a protocol token from the runner
        (untranslated) — stripped and re-attached verbatim."""
        m = re.match(r"^(\[Loop \d+/\d+\] )(.*)$", text)
        prefix, body = (m.group(1), m.group(2)) if m else ("", text)
        self.status_label.setText(
            self.tr("Step {}/{}: {}").format(
                index + 1, total, body))

    def _on_finished(self) -> None:
        self.status_label.setText(self.tr("finished"))
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _on_stopped(self) -> None:
        self.status_label.setText(self.tr("stopped"))
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _on_runner_error(self, msg: str) -> None:
        self._on_stopped()
        self.error_label.setText(msg)

    def closeEvent(self, event) -> None:
        # END OF SESSION: the preview WINDOWS close too — not only
        # the cameras. A parent close does NOT close top-level
        # children (Qt destroys them later, at GC, without running
        # closeEvents) — found on hardware: the windows stayed
        # visible after the session ended. Hence: explicit close of
        # each window (its closeEvent saves the geometry + closes
        # the camera), then drop the references.
        for view in list(self._camera_views.values()):
            if hasattr(view, "close"):
                view.close()  # real window: hide + closeEvent
            else:
                # test stubs: the two things a real closeEvent does
                if hasattr(view, "save_geometry"):
                    view.save_geometry()
                if hasattr(view, "preview"):
                    view.preview.service.close_camera()
        self._camera_views.clear()
        if self._runner.is_running():
            self._runner.stop()
        self.closed.emit()
        event.accept()