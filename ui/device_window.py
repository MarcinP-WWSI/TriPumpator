"""One pump window: UI from Designer (pyuic6), speaks in Op only.

Contract:
    PumpWindow(pump_id, handle) — subscribes to the handle signals;
    detach() — disconnects the signals (used by Session when
              removing a pump);
    closed  — a signal for Session when the user closes the window.

GEOMETRY (the contract after the pixel epic):
    - sizes and widths are set by the Designer (.ui) — code never
      touches them;
    - TWO fixed window sizes: expanded (= .ui, sacred) and
      collapsed;
    - the EXPANDED size is captured right after setupUi (the
      Designer geometry, before restoreGeometry/adjustSize can
      overwrite it — a session ended collapsed saves a collapsed
      geometry and restore happens BEFORE show);
    - the COLLAPSED size is measured in showEvent via adjustSize
      (before the first show the layout is stale — minimum/WM
      stretch the window; proven by the [RETUNE] print on
      MainPanel);
    - after measuring, the toggle = setFixedSize(saved) — no
      measurements along the way, no ghost growth.

Target: Continuous/Volume/Time modes per capabilities; the mode
combo is EXCLUSIVELY user input (poll never touches it); the pump
state is shown by the "Current" labels. Setting one target clears
the other (Quick Start: volume OR time). Mode identity rides in
item DATA — the displayed text is translatable.

A run blocks the contextual parameters: diameter, force and
target — the real pumps reject those commands while running
anyway.

Dispensing: the pump's counter (authoritative) + a local estimate
beside it. Programmatic control changes under the _syncing flag.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtWidgets import (
    QMessageBox, QWidget,
)

from core.pump.base import (
    BasePumpDriver, Op, PumpStatus, fmt_dispensed,
    fmt_duration, fmt_volume_ml, norm_unit, time_to_seconds,
)
from ui.selector_window import JsonSettings
from ui.ui_pump_window import Ui_PumpWindow

MODE_CONT = "Continuous"
MODE_VOL = "Volume"
MODE_TIME = "Time"
TIME_UNITS = ("s", "min", "h")

FORCE_HINT = (
    "<b>Manufacturer recommendations</b> (Harvard):\n <br>"
    "<b>plastic</b> ≤20 ml ~50%, >20 ml ~100%\n <br>"
    "<b>glass/glass</b> ≤20 ml 20–30%, >20 ml 30–50%\n <br>"
    "<b>glass/plastic</b> ≤250 µl 30%, ≤5 ml 50%\n <br>"
    "<b>steel</b> 100%.\n <br>"
    "<b>Minimum ~20% (mechanism friction).</b>\n <br>"
    "<b>Glass syringes = LOW value!</b> <br>"
)

ALARM_STYLE = (
    "background-color: #c62828; color: white; padding: 4px;"
    "font-weight: bold;")
BANNER_IDLE_STYLE = (
    "background-color: transparent; color: transparent; padding: 4px;"
    "font-weight: bold;")


class PumpWindow(QWidget):
    closed = pyqtSignal()

    def __init__(self, pump_id, handle, confirm_purge=None,
                 settings=None, parent=None):
        super().__init__(parent)
        # Tool window: no taskbar entry (a terser Alt-Tab); position
        # saving to tripumpator.json is done by Session (see below)
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self._handle = handle
        self._syncing = False
        self._running = False
        self._confirm_purge = confirm_purge or self._default_confirm_purge
        self._settings = settings if settings is not None else JsonSettings()
        caps = handle.capabilities
        self._est = {"INF": 0.0, "WDR": 0.0}
        self._last_ts = None
        self._pump_id = pump_id

        # 1. the UI entirely from Designer — code does NOT touch
        #    geometry
        self.ui = Ui_PumpWindow()
        self.ui.setupUi(self)
        self.setWindowTitle(self.tr("Pump {} — {}").format(
            pump_id, caps.name))

        # The SACRED Designer size: the geometry right after
        # setupUi, before anyone (Session's restoreGeometry /
        # adjustSize) can overwrite it. This solves sessions ended
        # collapsed: restoreGeometry (BEFORE show) gives the window
        # its saved, collapsed size — showEvent must know the
        # expanded size from the Designer, not from the window.
        self._size_expanded = (self.width(), self.height())
        self._size_collapsed: tuple[int, int] | None = None
        self._pending_collapse: bool = False  # state restored pre-show

        # 2. aliases: the rest of the code and the tests read as
        #    before
        for name in ("link_label", "model_label", "version_label",
                     "collapse_btn", "alarm_banner", "settings_box",
                     "dir_combo", "dir_cur", "rate_spin", "rate_unit",
                     "set_rate_btn", "rate_cur", "target_mode",
                     "target_spin", "target_unit", "set_target_btn",
                     "target_cur", "dia_spin", "set_dia_btn", "dia_cur",
                     "force_spin", "set_force_btn", "force_cur",
                     "disp_row_hdr", "disp_hdr", "est_hdr",
                     "disp_label", "est_label",
                     "clear_btn", "start_btn", "stop_btn", "purge_btn",
                     "error_label"):
            setattr(self, name, getattr(self.ui, name))

        # 3. visibility per capabilities (BEFORE the measurements in
        #    showEvent!)
        self._apply_caps_visibility(caps)

        # 3b. dynamic data per capabilities (Designer gives empty
        #     controls — the layer the old _build_ui used to build;
        #     the new one must do it right after the visibilities)
        self._populate(caps)

        # 4. connects — always in code
        self.collapse_btn.toggled.connect(self._on_collapse)
        self.dir_combo.currentTextChanged.connect(self._on_direction)
        self.set_rate_btn.clicked.connect(self._on_set_rate)
        self.target_mode.currentIndexChanged.connect(self._on_target_mode)
        self.set_target_btn.clicked.connect(self._on_set_target)
        self.set_dia_btn.clicked.connect(self._on_set_diameter)
        self.set_force_btn.clicked.connect(self._on_set_force)
        self.clear_btn.clicked.connect(self._on_clear)
        self.purge_btn.clicked.connect(self._on_purge)
        self.start_btn.clicked.connect(lambda: self._submit(Op.START))
        self.stop_btn.clicked.connect(lambda: self._submit(Op.STOP))

        # 5. collapse restore PER WINDOW: each pump has its own key
        #    (a global key would yoke three windows with one
        #    toggle). APPLIED in showEvent — setFixedSize before
        #    show is unreliable.
        self._pending_collapse = bool(self._settings.value(
            f"pump{pump_id}_settings_collapsed", False))

        self._attach()

    # ---------------------------------------------------- geometry/show

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._size_collapsed is not None:
            return  # already measured (repeated show)
        # The COLLAPSED size — as before: adjustSize asks the layout
        # (the only reliable source; the old lesson about measuring
        # before show).
        self.settings_box.setVisible(False)
        self.adjustSize()
        self._size_collapsed = (self.width(), self.height())
        # Step back to expanded: restoreGeometry may have left the
        # collapsed size from the previous session, and adjustSize
        # just overwrote it. _apply_collapse below sets the right
        # one.
        self.settings_box.setVisible(True)
        self.resize(*self._size_expanded)

        # Sync the BUTTON with the restored window state: Designer
        # starts unchecked; without this a restored collapsed=True
        # leaves the button unchecked and the FIRST click toggles
        # False->True (= collapses an already-collapsed window)
        # instead of expanding. blockSignals: the restore does not
        # fire _on_collapse.
        self.collapse_btn.blockSignals(True)
        self.collapse_btn.setChecked(self._pending_collapse)
        self.collapse_btn.blockSignals(False)

        self._apply_collapse(self._pending_collapse)

    def _apply_collapse(self, collapsed: bool) -> None:
        """Collapse/expand: if the sizes are not measured yet (the
        window invisible — just remember the state), otherwise
        setFixedSize to the remembered size of the given state."""
        if self._size_expanded is None:
            self._pending_collapse = collapsed
            return
        self.settings_box.setVisible(not collapsed)
        self.collapse_btn.setText("▶" if collapsed else "◀")
        self.setFixedSize(*(self._size_collapsed if collapsed
                            else self._size_expanded))

    def _on_collapse(self, checked: bool) -> None:
        self._apply_collapse(checked)
        self._settings.setValue(
            f"pump{self._pump_id}_settings_collapsed", checked)

    def _apply_caps_visibility(self, caps) -> None:
        u = self.ui
        multi = len(caps.directions) > 1
        for w in (u.direction_label, u.dir_combo, u.dir_cur):
            w.setVisible(multi)
        has_target = caps.target_volume or caps.target_time
        for w in (u.target_label, u.target_mode, u.target_spin,
                  u.target_unit, u.set_target_btn, u.target_cur):
            w.setVisible(has_target)
        u.diameter_label.setVisible(caps.diameter_setting)
        u.dia_spin.setVisible(caps.diameter_setting)
        u.set_dia_btn.setVisible(caps.diameter_setting)
        u.dia_cur.setVisible(caps.diameter_setting)
        u.force_label.setVisible(caps.force_setting)
        u.force_spin.setVisible(caps.force_setting)
        u.set_force_btn.setVisible(caps.force_setting)
        u.force_cur.setVisible(caps.force_setting)
        u.purge_btn.setVisible(caps.purge)
        # dispensing — MIGRATION GAP (found by the w_mini test): the
        # old _build_ui created these widgets only with
        # dispensed_query; Designer always provides them ->
        # capabilities hide them
        has_disp = caps.dispensed_query
        for w in (u.disp_row_hdr, u.disp_hdr, u.est_hdr,
                  u.disp_label, u.est_label, u.clear_btn):
            w.setVisible(has_disp)

    # ------------------------------------------------------------ signals

    def _attach(self) -> None:
        h = self._handle
        h.status.connect(self.on_status)
        h.version.connect(self.on_version)
        h.error.connect(self.on_error)
        h.online.connect(self.on_online)
        h.offline.connect(self.on_offline)

    def detach(self) -> None:
        h = self._handle
        for sig, slot in ((h.status, self.on_status),
                          (h.version, self.on_version),
                          (h.error, self.on_error),
                          (h.online, self.on_online),
                          (h.offline, self.on_offline)):
            try:
                sig.disconnect(slot)
            except TypeError:
                pass

    # --------------------------------------------------------- GUI handlers

    def _on_direction(self, text: str) -> None:
        if self._syncing:
            return
        self._submit(Op.SET_DIRECTION, direction=text)

    def _on_set_rate(self) -> None:
        value = self.rate_spin.value()
        unit = norm_unit(self.rate_unit.currentText())
        if (msg := self._handle.validate_rate(value, unit)) is not None:
            self._show_error(msg)
            return
        self._show_error("")
        self._submit(Op.SET_RATE, value=value, unit=unit)

    def _on_target_mode(self, index: int) -> None:
        """Reconfigure units/spin availability per mode.

        Decides on the item DATA (the displayed text is
        translatable). Disabled input: Continuous mode OR a running
        pump (contextual parameters blocked — the real pumps reject
        them while running anyway).
        """
        mode = self.target_mode.itemData(index)
        caps = self._handle.capabilities
        self.target_unit.clear()
        if mode == MODE_VOL:
            self.target_unit.addItems(list(caps.volume_units))
        elif mode == MODE_TIME:
            self.target_unit.addItems(list(TIME_UNITS))
        active = mode != MODE_CONT and not self._running
        self.target_spin.setEnabled(active)
        self.target_unit.setEnabled(active)

    def _on_set_target(self) -> None:
        caps = self._handle.capabilities
        mode = self.target_mode.currentData()
        if mode == MODE_CONT:
            if caps.target_volume:
                self._submit(Op.SET_TARGET_VOLUME, volume=0)
            if caps.target_time:
                self._submit(Op.SET_TARGET_TIME, seconds=0)
        elif mode == MODE_VOL:
            if caps.target_time:      # Quick Start: volume OR time
                self._submit(Op.SET_TARGET_TIME, seconds=0)
            kw = {"volume": self.target_spin.value()}
            if self.target_unit.count():
                kw["unit"] = norm_unit(self.target_unit.currentText())
            self._submit(Op.SET_TARGET_VOLUME, **kw)
        else:                          # MODE_TIME
            if caps.target_volume:
                self._submit(Op.SET_TARGET_VOLUME, volume=0)
            secs = time_to_seconds(
                self.target_spin.value(),
                self.target_unit.currentText() or "s")
            self._submit(Op.SET_TARGET_TIME, seconds=secs)

    def _on_set_diameter(self) -> None:
        self._reset_est()
        self._submit(Op.SET_DIAMETER, mm=self.dia_spin.value())

    def _on_set_force(self) -> None:
        self._submit(Op.SET_FORCE, percent=self.force_spin.value())

    def _on_clear(self) -> None:
        self._reset_est()
        self._submit(Op.CLEAR_DISPENSED)

    def _on_purge(self) -> None:
        if self._confirm_purge():
            self._submit(Op.PURGE)

    def _default_confirm_purge(self) -> bool:
        return QMessageBox.question(
            self, self.tr("Purge"),
            self.tr("Purge = full speed in the current direction.\n"
                    "NOTE (emulated purge): a set volume target "
                    "still stops it.\nContinue?")
        ) == QMessageBox.StandardButton.Yes

    # --------------------------------------------------------- status slots

    def on_status(self, st: PumpStatus) -> None:
        caps = self._handle.capabilities
        self._syncing = True
        try:
            self._running = bool(st.running)

            if st.alarm:
                self.alarm_banner.setText(
                    self.tr("⚠ ALARM: {}").format(st.alarm))
                self.alarm_banner.setStyleSheet(ALARM_STYLE)
            else:
                self.alarm_banner.setText(" ")
                self.alarm_banner.setStyleSheet(BANNER_IDLE_STYLE)

            self.start_btn.setEnabled(not st.running)
            self.stop_btn.setEnabled(bool(st.running))

            if st.direction and self.dir_combo is not None:
                self.dir_combo.setCurrentText(st.direction)
            if st.direction and self.dir_cur is not None:
                self.dir_cur.setText(st.direction)

            # contextual parameters: blocked while running
            # (AL-1000/P11 reject them anyway — the block replaces
            # an error in the strip)
            if self.dia_spin is not None:
                self.dia_spin.setEnabled(not st.running)
                self.set_dia_btn.setEnabled(not st.running)
            if self.force_spin is not None:
                self.force_spin.setEnabled(not st.running)
                self.set_force_btn.setEnabled(not st.running)
            if self.target_spin is not None:
                active = self.target_mode.currentData() != MODE_CONT
                ok = active and not st.running
                self.target_spin.setEnabled(ok)
                self.target_unit.setEnabled(ok)
                self.set_target_btn.setEnabled(not st.running)
            # NOTE: target_mode is NOT touched — it is user input;
            # the pump state is shown by target_cur below

            # estimate: rate × dt since the last status (running
            # only)
            now = time.monotonic()
            if self._last_ts is not None:
                dt = now - self._last_ts
                if st.running and st.rate is not None:
                    ml_h = BasePumpDriver.to_base_unit(
                        st.rate, st.rate_unit or "mL/h", "mL/h")
                    if ml_h is not None:
                        key = st.direction or "INF"
                        self._est[key] += ml_h * dt / 3600.0
            self._last_ts = now

            if st.dispensed is not None and self.disp_label is not None:
                self.disp_label.setText(
                    fmt_dispensed(st.dispensed, st.dispensed_unit))
                self.est_label.setText(
                    fmt_volume_ml(self._est[st.direction or "INF"]))

            if st.rate is not None:
                self.rate_cur.setText(
                    f"{st.rate:g} {st.rate_unit or ''}".strip())
            if st.diameter is not None and self.dia_cur is not None:
                self.dia_cur.setText(f"Ø{st.diameter:g} mm")
            if st.force is not None and self.force_cur is not None:
                self.force_cur.setText(f"{st.force:g} %")

            # target: ONLY the pump-state label (both values if set)
            if self.target_cur is not None:
                parts = []
                if st.target_volume is not None:
                    parts.append(f"{st.target_volume:g} "
                                 f"{st.target_volume_unit or ''}".strip())
                if st.target_time is not None:
                    parts.append(fmt_duration(st.target_time))
                self.target_cur.setText(
                    " | ".join(parts) if parts
                    else self.tr("continuous"))

            if not caps.set_rate_while_running:
                for w in (self.rate_spin, self.rate_unit,
                          self.set_rate_btn):
                    w.setEnabled(not st.running)
        finally:
            self._syncing = False

    def on_version(self, v: str) -> None:
        self.version_label.setText(v)

    def on_error(self, msg: str) -> None:
        self._show_error(msg)

    def on_online(self) -> None:
        self.link_label.setText("ONLINE")
        self.link_label.setStyleSheet(
            "font-weight: bold; color: #2e7d32;")

    def on_offline(self) -> None:
        self.link_label.setText("OFFLINE")
        self.link_label.setStyleSheet(
            "font-weight: bold; color: #b71c1c;")

    # ------------------------------------------------------------ helpers

    def _reset_est(self) -> None:
        self._est = {"INF": 0.0, "WDR": 0.0}
        self._last_ts = None

    def _submit(self, op: Op, **kw) -> None:
        if not self._handle.submit(op, **kw):
            self._show_error(
                self.tr("pump unavailable (queue dead)"))

    def _show_error(self, msg: str) -> None:
        self.error_label.setText(msg)
        self.error_label.setToolTip(msg)   # full text; label has 2 lines

    def closeEvent(self, event) -> None:
        self.closed.emit()
        event.accept()


    def _populate(self, caps) -> None:
        """Fill the controls with capabilities data + start values.

        Migration gap from _build_ui: Designer gives EMPTY combos
        and spins without ranges — without this method the GUI is
        dead (an itemText assertion pad). Code does NOT touch
        geometry (the Designer contract) — only data and ranges.
        """
        # direction
        self.dir_combo.addItems(list(caps.directions))
        # rate
        self.rate_unit.addItems(list(caps.rate_units))
        lo = caps.rate_min
        hi = caps.rate_max if caps.rate_max != float("inf") else 99999.0
        self.rate_spin.setRange(lo, hi)
        self.rate_spin.setDecimals(3)
        # target: modes (DATA = mode id, text translatable) + units
        modes = [MODE_CONT]
        if caps.target_volume:
            modes.append(MODE_VOL)
        if caps.target_time:
            modes.append(MODE_TIME)
        for m in modes:
            self.target_mode.addItem(self.tr(m), m)
        self.target_spin.setRange(0.0, 99999.0)
        self.target_spin.setDecimals(3)
        self._on_target_mode(self.target_mode.currentIndex())  # units
        # diameter
        if caps.diameter_setting:
            dlo, dhi = caps.diameter_range
            self.dia_spin.setRange(dlo, dhi)
            self.dia_spin.setDecimals(2)
            self.dia_spin.setValue(dhi / 2.0)
        # force
        if caps.force_setting:
            self.force_spin.setValue(50)
        # start texts (Designer placeholders muted)
        self.alarm_banner.setText(" ")
        self.alarm_banner.setStyleSheet(BANNER_IDLE_STYLE)
        self.error_label.setText("")
        self.error_label.setToolTip("")
        # "Current" texts — instead of the Designer "TextLabel"
        for lbl in (self.dir_cur, self.rate_cur, self.target_cur,
                    self.dia_cur, self.force_cur,
                    self.disp_label, self.est_label):
            lbl.setText("—")
        self.version_label.setText("")
        # the model label never got the real name — a Designer
        # placeholder ("Pompa Demo") sat there forever (found
        # during the i18n sweep)
        self.model_label.setText(caps.name)
        self.disp_hdr.setText(self.tr("from pump"))
        self.est_hdr.setText(self.tr("estimate"))
        self.disp_row_hdr.setText(self.tr("Dispensed:"))
        # tooltips
        self.force_cur.setToolTip(self.tr(FORCE_HINT))
        self.disp_label.setToolTip(self.tr(
            "The pump's counter (authoritative; units auto-scaled)"))
        self.est_label.setToolTip(self.tr(
            "Local estimate: set rate × time.\n"
            "Knows no purge speed (underestimates); divergence from\n"
            "the pump counter = stall / purge / a lost command."))
        self.collapse_btn.setToolTip(self.tr(
            "Collapse/expand the setting fields.\n"
            "Current values, dispensing and controls stay visible."))