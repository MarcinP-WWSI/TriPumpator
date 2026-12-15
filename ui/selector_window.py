"""Selection window: rows (port + model + setup) -> session config.

Contract:
    session_requested(list[(port|None, model_id, setup|None)])
        setup = None (checkbox off) or a dict of the fields the model
        supports: {"diameter": mm, "force": percent}
    SelectorWindow(scan_source=..., settings=..., error_reporter=...)
        scan_source    — port scanner seam (tests pass a fake)
        settings       — an object with the QSettings API (value/setValue)
        error_reporter — callable(msg); default QMessageBox

Validation on "Start" (the window does NOT close on an error):
    a real model without a port / a port used twice / zero rows.
The demo model ignores the port (emits None).

Model identity: the combo carries the STABLE model ID as item data
(REGISTRY keys); capabilities.name is only the displayed text.
Old tripumpator.json files with legacy keys are migrated in
_restore via LEGACY_MODEL_KEYS.

Language: the combo writes the "language" setting; main.py loads
the catalog at startup. The change applies on the NEXT start (Qt
translates at widget creation — live retranslation is out of
scope).
"""


from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from core.pump.demo import DemoDriver
from core.pump.registry import REGISTRY, LEGACY_MODEL_KEYS
from core.port_scanner import PortInfo, scan_ports

import json
from pathlib import Path

from core.paths import app_dir

SETTINGS_PATH = app_dir() / "tripumpator.json"


class JsonSettings:
    """API compatible with QSettings (value/setValue), backend: a
    JSON file.

    Atomic write (tmp + replace) — an interrupted write never
    corrupts the previous file. I/O failure (e.g. a read-only disk)
    is silent: settings are a convenience, not critical app state.
    """

    def __init__(self, path: Path | str = SETTINGS_PATH):
        self._path = Path(path)
        self._d: dict = {}
        try:
            self._d = json.loads(self._path.read_text("utf-8"))
        except (OSError, ValueError):
            pass                   # no file / broken -> start from zero

    def value(self, key, default=None):
        return self._d.get(key, default)

    def setValue(self, key, value):
        self._d[key] = value
        try:
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._d, ensure_ascii=False,
                                      indent=2), "utf-8")
            tmp.replace(self._path)          # atomic commit
        except OSError:
            pass

_PLACEHOLDER = "— no port (demo) —"
SETUP_HINT = (
    "Start values sent to the pump after the session starts "
    "(diameter first, then force).\n"
    "NOTE: changing the diameter zeroes the pump's counters and rate."
)

# UI language codes: display name -> settings value
LANGUAGES = [("English", "en"), ("Polski", "pl")]


class _Row(QWidget):
    """One row: port + model + setup (diameter, force) + remove."""

    def __init__(self, on_remove: Callable[["_Row"], None]):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.port_cb = QComboBox()
        self.model_cb = QComboBox()

        self.dia_spin = QDoubleSpinBox()
        self.dia_spin.setDecimals(3)  # model ranges have 3 decimals
        self.dia_spin.setSuffix(" mm")
        self.dia_spin.hide()
        self.force_spin = QDoubleSpinBox()
        self.force_spin.setDecimals(0)
        self.force_spin.setSuffix(" %")
        self.force_spin.hide()

        self.setup_chk = QCheckBox("Setup")
        self.setup_chk.setChecked(True)
        self.setup_chk.setToolTip(SETUP_HINT)

        self.rm_btn = QPushButton("–")
        self.rm_btn.setFixedWidth(32)
        self.rm_btn.clicked.connect(lambda: on_remove(self))

        lay.addWidget(self.port_cb, 3)
        lay.addWidget(self.model_cb, 2)
        lay.addWidget(self.dia_spin, 1)
        lay.addWidget(self.force_spin, 1)
        lay.addWidget(self.setup_chk)
        lay.addWidget(self.rm_btn)

    # ------------------------------------------------------------ setup

    def _caps(self):
        # Identity via item DATA — the displayed name is
        # translatable and never used for lookups.
        # NOTE: .capabilities! REGISTRY holds driver CLASSES;
        # returning the class here crashed apply_caps (found by
        # test_default_row_al: 'AL1000Driver has no attribute
        # diameter_setting').
        return REGISTRY[self.model_cb.currentData()].capabilities

    def apply_caps(self) -> None:
        """Show/hide the setup fields and set the ranges per model.

        Changing the model KEEPS the entered value if it fits the
        new range (switching models must not wipe user input);
        the default only appears when out of range.
        """
        caps = self._caps()
        if caps.diameter_setting:
            dlo, dhi = caps.diameter_range
            cur = self.dia_spin.value()
            self.dia_spin.setRange(dlo, dhi)
            if not dlo <= cur <= dhi:
                self.dia_spin.setValue(dhi / 2.0)   # default: middle
            self.dia_spin.show()
        else:
            self.dia_spin.hide()
        if caps.force_setting:
            flo, fhi = caps.force_range
            cur = self.force_spin.value()
            self.force_spin.setRange(flo, fhi)
            if not flo <= cur <= fhi:
                self.force_spin.setValue(50)
            self.force_spin.show()
        else:
            self.force_spin.hide()

    def setup_out(self) -> dict | None:
        """A dict of the fields supported by the model; None = do
        not send."""
        if not self.setup_chk.isChecked():
            return None
        caps = self._caps()
        out: dict = {}
        if caps.diameter_setting:
            out["diameter"] = self.dia_spin.value()
        if caps.force_setting:
            out["force"] = self.force_spin.value()
        return out or None

    def apply_setup(self, setup: dict | None) -> None:
        """Apply a saved setup (a dict of values).

        None = no record: does NOTHING — the checkbox stays as is
        (a new row defaults to ON). Explicitly disabling the setup
        on restore is done by _restore (setChecked(False)).
        """
        if setup is None:
            return
        self.setup_chk.setChecked(True)
        caps = self._caps()
        if "diameter" in setup and caps.diameter_setting:
            self.dia_spin.setValue(float(setup["diameter"]))
        if "force" in setup and caps.force_setting:
            self.force_spin.setValue(float(setup["force"]))
    # ------------------------------------------------------------ ports

    def set_ports(self, ports: list[PortInfo]) -> None:
        """Refresh the ports, keeping the selection BY DATA (not by
        index)."""
        prev = self.port_cb.currentData()
        self.port_cb.clear()
        self.port_cb.addItem(_PLACEHOLDER, None)
        for p in ports:
            self.port_cb.addItem(p.label, p.device)
        for i in range(self.port_cb.count()):
            if self.port_cb.itemData(i) == prev:
                self.port_cb.setCurrentIndex(i)
                break
        else:
            self.port_cb.setCurrentIndex(0)


class SelectorWindow(QDialog):
    session_requested = pyqtSignal(list)
    # [(port|None, model_id, setup|None), ...]

    def __init__(self, scan_source=None, settings=None,
                 error_reporter: Callable[[str], None] | None = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("TriPumpator — station setup"))
        self._scan_source = scan_source
        if settings is not None:  # explicit seam (tests)
            self._settings = settings
        else:
            self._settings = JsonSettings()  # tripumpator.json
        self._error = error_reporter or self._default_error
        self._ports: list[PortInfo] = []
        self.rows: list[_Row] = []

        root = QVBoxLayout(self)
        root.addWidget(QLabel(self.tr(
            "One row = one pump. The demo model needs no COM port. "
            "Setup = start values (diameter/force) sent after the "
            "session starts.")))

        self._rows_box = QVBoxLayout()
        root.addLayout(self._rows_box)

        # Safety row: SAF-timer (AL-1000) + the global Safe Mode toggle
        safety_row = QHBoxLayout()
        safety_row.addWidget(QLabel(self.tr("Safety timer [s]:")))
        self.safety_spin = QDoubleSpinBox()
        self.safety_spin.setDecimals(0)
        self.safety_spin.setRange(1, 255)
        self.safety_spin.setValue(int(
            self._settings.value("safety_timer", 10)))
        self.safety_spin.setToolTip(self.tr(
            "Time without communication after which the pump stops "
            "itself (AL-1000: SAF)."))
        safety_row.addWidget(self.safety_spin)

        self.safe_mode_chk = QCheckBox(
            self.tr("AL-1000 Safe Mode (CRC16)"))
        self.safe_mode_chk.setChecked(bool(
            self._settings.value("al1000_safe_mode", False)))
        self.safe_mode_chk.setToolTip(self.tr(
            "Safe Mode: CRC16 frames, auto-alarms, SAF watchdog.\n"
            "The pump stops itself on communication loss.\n"
            "Alarm acknowledgement requires a Safe frame (we speak "
            "CRC).\nUntil hardware tests pass: OFF recommended."))
        safety_row.addWidget(self.safe_mode_chk)

        safety_row.addWidget(QLabel(self.tr("Refresh [s]:")))
        self.poll_spin = QDoubleSpinBox()
        self.poll_spin.setDecimals(2)
        self.poll_spin.setRange(0.1, 2.0)
        self.poll_spin.setSingleStep(0.05)
        self.poll_spin.setSuffix(" s")
        self.poll_spin.setValue(float(
            self._settings.value("poll_period", 0.25)))
        self.poll_spin.setToolTip(self.tr(
            "Pump POLL period: how often the panels get a fresh "
            "status/dispensed value.\nSmaller = livelier, more "
            "port traffic.\n0.25 s = recommended for 19200 baud."))
        safety_row.addWidget(self.poll_spin)

        safety_row.addStretch()
        root.addLayout(safety_row)

        # Language row: written to settings, applied by main.py at
        # the NEXT start (Qt translates at widget creation — no
        # live retranslation by design).
        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel(self.tr("Language:")))
        self.lang_combo = QComboBox()
        for label, code in LANGUAGES:
            self.lang_combo.addItem(label, code)
        current = str(self._settings.value("language", "en"))
        i = self.lang_combo.findData(current)
        self.lang_combo.setCurrentIndex(max(i, 0))
        self.lang_combo.setToolTip(self.tr(
            "Applied after the application restarts."))
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch()
        root.addLayout(lang_row)

        btns = QHBoxLayout()
        add_btn = QPushButton(self.tr("+ Add pump"))
        add_btn.clicked.connect(lambda: self._add_row())
        refresh_btn = QPushButton(self.tr("Refresh ports"))
        refresh_btn.clicked.connect(self.refresh_ports)
        btns.addWidget(add_btn)
        btns.addWidget(refresh_btn)
        btns.addStretch()
        root.addLayout(btns)

        start_btn = QPushButton(self.tr("▶ Start session"))
        start_btn.setStyleSheet("font-weight: bold;")
        start_btn.clicked.connect(self._emit)
        root.addWidget(start_btn)

        self.refresh_ports()
        self._restore()

    # ------------------------------------------------------------- API

    def refresh_ports(self) -> None:
        self._ports = scan_ports(source=self._scan_source)
        for row in self.rows:
            row.set_ports(self._ports)

    # ---------------------------------------------------------- rows

    def _add_row(self, port: str | None = None,
                 model_key: str | None = None,
                 setup: dict | None = None) -> _Row:
        row = _Row(self._remove_row)
        row.model_cb.currentTextChanged.connect(
            lambda _, r=row: self._on_model_changed(r))
        # data = stable model ID; text = display name (translatable)
        for key, cls in REGISTRY.items():
            row.model_cb.addItem(self.tr(cls.capabilities.name), key)
        self._rows_box.addWidget(row)
        self.rows.append(row)
        row.set_ports(self._ports)
        if model_key:
            i = row.model_cb.findData(model_key)
            if i >= 0:
                row.model_cb.setCurrentIndex(i)   # -> apply_caps
        if port:
            i = row.port_cb.findData(port)
            if i >= 0:
                row.port_cb.setCurrentIndex(i)
        self._on_model_changed(row)
        row.apply_setup(setup)
        return row

    def _remove_row(self, row: _Row) -> None:
        self.rows.remove(row)
        self._rows_box.removeWidget(row)
        row.deleteLater()

    def _on_model_changed(self, row: _Row) -> None:
        demo = REGISTRY[row.model_cb.currentData()] is DemoDriver
        row.port_cb.setEnabled(not demo)
        row.apply_caps()

    # ---------------------------------------------------------- start

    def _emit(self) -> None:
        if not self.rows:
            self._error(self.tr("Add at least one pump."))
            return
        cfg: list[tuple] = []
        seen: set[str] = set()
        for row in self.rows:
            key = row.model_cb.currentData()
            demo = REGISTRY[key] is DemoDriver
            """Selection window: rows (port + model + setup) -> session config.

            Contract:
                session_requested(list[(port|None, model_id, setup|None)])
                    setup = None (checkbox off) or a dict of the fields the model
                    supports: {"diameter": mm, "force": percent}
                SelectorWindow(scan_source=..., settings=..., error_reporter=...)
                    scan_source    — port scanner seam (tests pass a fake)
                    settings       — an object with the QSettings API (value/setValue)
                    error_reporter — callable(msg); default QMessageBox

            Validation on "Start" (the window does NOT close on an error):
                a real model without a port / a port used twice / zero rows.
            The demo model ignores the port (emits None).

            Model identity: the combo carries the STABLE model ID as item data
            (REGISTRY keys); capabilities.name is only the displayed text.
            Old tripumpator.json files with legacy keys are migrated in
            _restore via LEGACY_MODEL_KEYS.

            Language: an APP-scoped setting — written IMMEDIATELY on combo
            change (not on session start: closing the selector with Cancel
            must not lose the choice). main.py loads the catalog at startup;
            the change applies on the NEXT start (Qt translates at widget
            creation — live retranslation is out of scope).
            """

            from __future__ import annotations

            from collections.abc import Callable

            from PyQt6.QtCore import pyqtSignal
            from PyQt6.QtWidgets import (
                QCheckBox, QComboBox, QDoubleSpinBox, QDialog, QHBoxLayout, QLabel,
                QMessageBox, QPushButton, QVBoxLayout, QWidget,
            )

            from core.pump.demo import DemoDriver
            from core.pump.registry import REGISTRY, LEGACY_MODEL_KEYS
            from core.port_scanner import PortInfo, scan_ports

            import json
            from pathlib import Path

            from core.paths import app_dir

            SETTINGS_PATH = app_dir() / "tripumpator.json"

            class JsonSettings:
                """API compatible with QSettings (value/setValue), backend: a
                JSON file.

                Atomic write (tmp + replace) — an interrupted write never
                corrupts the previous file. I/O failure (e.g. a read-only disk)
                is silent: settings are a convenience, not critical app state.
                """

                def __init__(self, path: Path | str = SETTINGS_PATH):
                    self._path = Path(path)
                    self._d: dict = {}
                    try:
                        self._d = json.loads(self._path.read_text("utf-8"))
                    except (OSError, ValueError):
                        pass  # no file / broken -> start from zero

                def value(self, key, default=None):
                    return self._d.get(key, default)

                def setValue(self, key, value):
                    self._d[key] = value
                    try:
                        tmp = self._path.with_suffix(".json.tmp")
                        tmp.write_text(json.dumps(self._d, ensure_ascii=False,
                                                  indent=2), "utf-8")
                        tmp.replace(self._path)  # atomic commit
                    except OSError:
                        pass

            _PLACEHOLDER = "— no port (demo) —"
            SETUP_HINT = (
                "Start values sent to the pump after the session starts "
                "(diameter first, then force).\n"
                "NOTE: changing the diameter zeroes the pump's counters and rate."
            )

            # UI language codes: display name -> settings value
            LANGUAGES = [("English", "en"), ("Polski", "pl")]

            class _Row(QWidget):
                """One row: port + model + setup (diameter, force) + remove."""

                def __init__(self, on_remove: Callable[["_Row"], None]):
                    super().__init__()
                    lay = QHBoxLayout(self)
                    lay.setContentsMargins(0, 0, 0, 0)
                    self.port_cb = QComboBox()
                    self.model_cb = QComboBox()

                    self.dia_spin = QDoubleSpinBox()
                    self.dia_spin.setDecimals(3)  # model ranges have 3 decimals
                    self.dia_spin.setSuffix(" mm")
                    self.dia_spin.hide()
                    self.force_spin = QDoubleSpinBox()
                    self.force_spin.setDecimals(0)
                    self.force_spin.setSuffix(" %")
                    self.force_spin.hide()

                    self.setup_chk = QCheckBox("Setup")
                    self.setup_chk.setChecked(True)
                    self.setup_chk.setToolTip(SETUP_HINT)

                    self.rm_btn = QPushButton("–")
                    self.rm_btn.setFixedWidth(32)
                    self.rm_btn.clicked.connect(lambda: on_remove(self))

                    lay.addWidget(self.port_cb, 3)
                    lay.addWidget(self.model_cb, 2)
                    lay.addWidget(self.dia_spin, 1)
                    lay.addWidget(self.force_spin, 1)
                    lay.addWidget(self.setup_chk)
                    lay.addWidget(self.rm_btn)

                # ------------------------------------------------------------ setup

                def _caps(self):
                    # Identity via item DATA — the displayed name is
                    # translatable and never used for lookups.
                    # NOTE: .capabilities! REGISTRY holds driver CLASSES;
                    # returning the class here crashed apply_caps (found by
                    # test_default_row_al: 'AL1000Driver has no attribute
                    # diameter_setting').
                    return REGISTRY[self.model_cb.currentData()].capabilities

                def apply_caps(self) -> None:
                    """Show/hide the setup fields and set the ranges per model.

                    Changing the model KEEPS the entered value if it fits the
                    new range (switching models must not wipe user input);
                    the default only appears when out of range.
                    """
                    caps = self._caps()
                    if caps.diameter_setting:
                        dlo, dhi = caps.diameter_range
                        cur = self.dia_spin.value()
                        self.dia_spin.setRange(dlo, dhi)
                        if not dlo <= cur <= dhi:
                            self.dia_spin.setValue(dhi / 2.0)  # default: middle
                        self.dia_spin.show()
                    else:
                        self.dia_spin.hide()
                    if caps.force_setting:
                        flo, fhi = caps.force_range
                        cur = self.force_spin.value()
                        self.force_spin.setRange(flo, fhi)
                        if not flo <= cur <= fhi:
                            self.force_spin.setValue(50)
                        self.force_spin.show()
                    else:
                        self.force_spin.hide()

                def setup_out(self) -> dict | None:
                    """A dict of the fields supported by the model; None = do
                    not send."""
                    if not self.setup_chk.isChecked():
                        return None
                    caps = self._caps()
                    out: dict = {}
                    if caps.diameter_setting:
                        out["diameter"] = self.dia_spin.value()
                    if caps.force_setting:
                        out["force"] = self.force_spin.value()
                    return out or None

                def apply_setup(self, setup: dict | None) -> None:
                    """Apply a saved setup (a dict of values).

                    None = no record: does NOTHING — the checkbox stays as is
                    (a new row defaults to ON). Explicitly disabling the setup
                    on restore is done by _restore (setChecked(False)).
                    """
                    if setup is None:
                        return
                    self.setup_chk.setChecked(True)
                    caps = self._caps()
                    if "diameter" in setup and caps.diameter_setting:
                        self.dia_spin.setValue(float(setup["diameter"]))
                    if "force" in setup and caps.force_setting:
                        self.force_spin.setValue(float(setup["force"]))

                # ------------------------------------------------------------ ports

                def set_ports(self, ports: list[PortInfo]) -> None:
                    """Refresh the ports, keeping the selection BY DATA (not by
                    index)."""
                    prev = self.port_cb.currentData()
                    self.port_cb.clear()
                    self.port_cb.addItem(_PLACEHOLDER, None)
                    for p in ports:
                        self.port_cb.addItem(p.label, p.device)
                    for i in range(self.port_cb.count()):
                        if self.port_cb.itemData(i) == prev:
                            self.port_cb.setCurrentIndex(i)
                            break
                    else:
                        self.port_cb.setCurrentIndex(0)

            class SelectorWindow(QDialog):
                session_requested = pyqtSignal(list)

                # [(port|None, model_id, setup|None), ...]

                def __init__(self, scan_source=None, settings=None,
                             error_reporter: Callable[[str], None] | None = None,
                             parent=None):
                    super().__init__(parent)
                    self.setWindowTitle(self.tr("TriPumpator — station setup"))
                    self._scan_source = scan_source
                    if settings is not None:  # explicit seam (tests)
                        self._settings = settings
                    else:
                        self._settings = JsonSettings()  # tripumpator.json
                    self._error = error_reporter or self._default_error
                    self._ports: list[PortInfo] = []
                    self.rows: list[_Row] = []

                    root = QVBoxLayout(self)
                    root.addWidget(QLabel(self.tr(
                        "One row = one pump. The demo model needs no COM port. "
                        "Setup = start values (diameter/force) sent after the "
                        "session starts.")))

                    self._rows_box = QVBoxLayout()
                    root.addLayout(self._rows_box)

                    # Safety row: SAF-timer (AL-1000) + the global Safe Mode toggle
                    safety_row = QHBoxLayout()
                    safety_row.addWidget(QLabel(self.tr("Safety timer [s]:")))
                    self.safety_spin = QDoubleSpinBox()
                    self.safety_spin.setDecimals(0)
                    self.safety_spin.setRange(1, 255)
                    self.safety_spin.setValue(int(
                        self._settings.value("safety_timer", 10)))
                    self.safety_spin.setToolTip(self.tr(
                        "Time without communication after which the pump stops "
                        "itself (AL-1000: SAF)."))
                    safety_row.addWidget(self.safety_spin)

                    self.safe_mode_chk = QCheckBox(
                        self.tr("AL-1000 Safe Mode (CRC16)"))
                    self.safe_mode_chk.setChecked(bool(
                        self._settings.value("al1000_safe_mode", False)))
                    self.safe_mode_chk.setToolTip(self.tr(
                        "Safe Mode: CRC16 frames, auto-alarms, SAF watchdog.\n"
                        "The pump stops itself on communication loss.\n"
                        "Alarm acknowledgement requires a Safe frame (we speak "
                        "CRC).\nUntil hardware tests pass: OFF recommended."))
                    safety_row.addWidget(self.safe_mode_chk)

                    safety_row.addWidget(QLabel(self.tr("Refresh [s]:")))
                    self.poll_spin = QDoubleSpinBox()
                    self.poll_spin.setDecimals(2)
                    self.poll_spin.setRange(0.1, 2.0)
                    self.poll_spin.setSingleStep(0.05)
                    self.poll_spin.setSuffix(" s")
                    self.poll_spin.setValue(float(
                        self._settings.value("poll_period", 0.25)))
                    self.poll_spin.setToolTip(self.tr(
                        "Pump POLL period: how often the panels get a fresh "
                        "status/dispensed value.\nSmaller = livelier, more "
                        "port traffic.\n0.25 s = recommended for 19200 baud."))
                    safety_row.addWidget(self.poll_spin)

                    safety_row.addStretch()
                    root.addLayout(safety_row)

                    # Language row: an APP setting — persisted IMMEDIATELY on
                    # change (Cancel on the selector must not lose it); main.py
                    # applies it at the NEXT start (no live retranslation by
                    # design).
                    lang_row = QHBoxLayout()
                    lang_row.addWidget(QLabel(self.tr("Language:")))
                    self.lang_combo = QComboBox()
                    for label, code in LANGUAGES:
                        self.lang_combo.addItem(label, code)
                    # restore BEFORE the connect + blockSignals: constructing
                    # the combo must not write the settings back
                    self.lang_combo.blockSignals(True)
                    current = str(self._settings.value("language", "en"))
                    i = self.lang_combo.findData(current)
                    self.lang_combo.setCurrentIndex(max(i, 0))
                    self.lang_combo.blockSignals(False)
                    self.lang_combo.currentIndexChanged.connect(
                        self._on_language_changed)
                    self.lang_combo.setToolTip(self.tr(
                        "Applied after the application restarts."))
                    lang_row.addWidget(self.lang_combo)
                    lang_row.addStretch()
                    root.addLayout(lang_row)

                    btns = QHBoxLayout()
                    add_btn = QPushButton(self.tr("+ Add pump"))
                    add_btn.clicked.connect(lambda: self._add_row())
                    refresh_btn = QPushButton(self.tr("Refresh ports"))
                    refresh_btn.clicked.connect(self.refresh_ports)
                    btns.addWidget(add_btn)
                    btns.addWidget(refresh_btn)
                    btns.addStretch()
                    root.addLayout(btns)

                    start_btn = QPushButton(self.tr("▶ Start session"))
                    start_btn.setStyleSheet("font-weight: bold;")
                    start_btn.clicked.connect(self._emit)
                    root.addWidget(start_btn)

                    self.refresh_ports()
                    self._restore()

                # ------------------------------------------------------------- API

                def refresh_ports(self) -> None:
                    self._ports = scan_ports(source=self._scan_source)
                    for row in self.rows:
                        row.set_ports(self._ports)

                def _on_language_changed(self, index: int) -> None:
                    """Persist the language choice AT ONCE — it is app-scoped,
                    not session-scoped (found: writing only in _emit lost the
                    choice when the user closed the selector with Cancel)."""
                    self._settings.setValue("language",
                                            self.lang_combo.itemData(index))

                # ---------------------------------------------------------- rows

                def _add_row(self, port: str | None = None,
                             model_key: str | None = None,
                             setup: dict | None = None) -> _Row:
                    row = _Row(self._remove_row)
                    row.model_cb.currentTextChanged.connect(
                        lambda _, r=row: self._on_model_changed(r))
                    # data = stable model ID; text = display name (translatable)
                    for key, cls in REGISTRY.items():
                        row.model_cb.addItem(self.tr(cls.capabilities.name), key)
                    self._rows_box.addWidget(row)
                    self.rows.append(row)
                    row.set_ports(self._ports)
                    if model_key:
                        i = row.model_cb.findData(model_key)
                        if i >= 0:
                            row.model_cb.setCurrentIndex(i)  # -> apply_caps
                    if port:
                        i = row.port_cb.findData(port)
                        if i >= 0:
                            row.port_cb.setCurrentIndex(i)
                    self._on_model_changed(row)
                    row.apply_setup(setup)
                    return row

                def _remove_row(self, row: _Row) -> None:
                    self.rows.remove(row)
                    self._rows_box.removeWidget(row)
                    row.deleteLater()

                def _on_model_changed(self, row: _Row) -> None:
                    demo = REGISTRY[row.model_cb.currentData()] is DemoDriver
                    row.port_cb.setEnabled(not demo)
                    row.apply_caps()

                # ---------------------------------------------------------- start

                def _emit(self) -> None:
                    if not self.rows:
                        self._error(self.tr("Add at least one pump."))
                        return
                    cfg: list[tuple] = []
                    seen: set[str] = set()
                    for row in self.rows:
                        key = row.model_cb.currentData()
                        demo = REGISTRY[key] is DemoDriver
                        port = row.port_cb.currentData()
                        if not demo:
                            if port is None:
                                self._error(self.tr(
                                    "{}: select a COM port for this model."
                                ).format(REGISTRY[key].capabilities.name))
                                return
                            if port in seen:
                                self._error(self.tr(
                                    "Port {} is already assigned to another "
                                    "pump.").format(port))
                                return
                            seen.add(port)
                        cfg.append((None if demo else port, key, row.setup_out()))
                    self._settings.setValue("rows", [[p, k, s] for p, k, s in cfg])
                    safety = int(self.safety_spin.value())
                    self._settings.setValue("safety_timer", safety)
                    self._settings.setValue("al1000_safe_mode",
                                            self.safe_mode_chk.isChecked())
                    self._settings.setValue("poll_period",
                                            float(self.poll_spin.value()))
                    # NOTE: no "language" write here — _on_language_changed
                    # persists it at the moment of the combo change.
                    self.session_requested.emit(cfg)
                    self.accept()

                def _restore(self) -> None:
                    saved = self._settings.value("rows", None)
                    if saved:
                        try:
                            for entry in saved:
                                port, key = entry[0], entry[1]
                                # MIGRATION: pre-i18n files stored display names
                                # (incl. the Polish demo key) — map onto IDs.
                                key = LEGACY_MODEL_KEYS.get(key, key)
                                if key not in REGISTRY:
                                    continue  # unknown model: skip the row
                                if len(entry) > 2:
                                    self._add_row(port, key, entry[2])
                                else:
                                    row = self._add_row(port, key)
                                    row.setup_chk.setChecked(False)  # legacy v1
                            return
                        except Exception:
                            pass  # broken settings -> default layout
                    self._add_row()

                def _default_error(self, msg: str) -> None:
                    QMessageBox.warning(self, self.tr("Configuration"), msg)

            port = row.port_cb.currentData()
            if not demo:
                if port is None:
                    self._error(self.tr(
                        "{}: select a COM port for this model."
                    ).format(REGISTRY[key].capabilities.name))
                    return
                if port in seen:
                    self._error(self.tr(
                        "Port {} is already assigned to another "
                        "pump.").format(port))
                    return
                seen.add(port)
            cfg.append((None if demo else port, key, row.setup_out()))
        self._settings.setValue("rows", [[p, k, s] for p, k, s in cfg])
        safety = int(self.safety_spin.value())
        self._settings.setValue("safety_timer", safety)
        self._settings.setValue("al1000_safe_mode",
                                self.safe_mode_chk.isChecked())
        self._settings.setValue("poll_period",
                                float(self.poll_spin.value()))
        self._settings.setValue("language",
                                self.lang_combo.currentData())
        self.session_requested.emit(cfg)
        self.accept()

    def _restore(self) -> None:
        saved = self._settings.value("rows", None)
        if saved:
            try:
                for entry in saved:
                    port, key = entry[0], entry[1]
                    # MIGRATION: pre-i18n files stored display names
                    # (incl. the Polish demo key) — map onto IDs.
                    key = LEGACY_MODEL_KEYS.get(key, key)
                    if key not in REGISTRY:
                        continue          # unknown model: skip the row
                    if len(entry) > 2:
                        self._add_row(port, key, entry[2])
                    else:
                        row = self._add_row(port, key)
                        row.setup_chk.setChecked(False)  # legacy v1
                return
            except Exception:
                pass  # broken settings -> default layout
        self._add_row()

    def _default_error(self, msg: str) -> None:
        QMessageBox.warning(self, self.tr("Configuration"), msg)