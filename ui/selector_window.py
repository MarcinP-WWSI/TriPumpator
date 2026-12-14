"""Okno wyboru: wiersze (port + model + setup) -> konfiguracja sesji.

Umowa:
    session_requested(list[(port|None, model_key, setup|None)])
        setup = None (checkbox off) albo dict z polami, które model
        wspiera: {"diameter": mm, "force": procent}
    SelectorWindow(scan_source=..., settings=..., error_reporter=...)
        scan_source    — seam skanera portów (testy podają fake)
        settings       — obiekt o API QSettings (value/setValue)
        error_reporter — callable(msg); domyślnie QMessageBox

Walidacja przy "Uruchom" (okno NIE zamyka się przy błędzie):
    model realny bez portu / port użyty 2 razy / zero wierszy.
Model demo ignoruje port (emit None).
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from core.pump.demo import DemoDriver
from core.pump.registry import REGISTRY
from core.port_scanner import PortInfo, scan_ports

import json
from pathlib import Path

from core.paths import app_dir

SETTINGS_PATH = app_dir() / "tripumpator.json"


class JsonSettings:
    """API zgodne z QSettings (value/setValue), backend: plik JSON.

    Zapis atomowy (tmp + replace) — przerwanie zapisu nie niszczy
    poprzedniego pliku. Porażka I/O (np. dysk read-only) jest cicha:
    ustawienia to wygoda, nie krytyczny stan aplikacji.
    """

    def __init__(self, path: Path | str = SETTINGS_PATH):
        self._path = Path(path)
        self._d: dict = {}
        try:
            self._d = json.loads(self._path.read_text("utf-8"))
        except (OSError, ValueError):
            pass                       # brak pliku / uszkodzony -> start od zera

    def value(self, key, default=None):
        return self._d.get(key, default)

    def setValue(self, key, value):
        self._d[key] = value
        try:
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._d, ensure_ascii=False,
                                      indent=2), "utf-8")
            tmp.replace(self._path)          # atomowy commit
        except OSError:
            pass

_PLACEHOLDER = "— brak portu (demo) —"
SETUP_HINT = (
    "Wartości startowe wysyłane do pompy po starcie sesji "
    "(średnica najpierw, potem siła).\n"
    "UWAGA: zmiana średnicy kasuje liczniki i rate na pompie."
)


class _Row(QWidget):
    """Jeden wiersz: port + model + setup (średnica, siła) + usuń."""

    def __init__(self, on_remove: Callable[["_Row"], None]):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.port_cb = QComboBox()
        self.model_cb = QComboBox()

        self.dia_spin = QDoubleSpinBox()
        self.dia_spin.setDecimals(3)  # zakresy modeli mają 3 miejsca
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
        return REGISTRY[self.model_cb.currentText()].capabilities

    def apply_caps(self) -> None:
        """Pokaż/ukryj pola setupu i ustaw zakresy wg modelu.

        Zmiana modelu ZACHOWUJE wpisaną wartość, jeśli mieści się
        w nowym zakresie (przeklikany model nie wyżyma danych);
        wartość domyślna tylko przy wyjściu poza zakres.
        """
        caps = self._caps()
        if caps.diameter_setting:
            dlo, dhi = caps.diameter_range
            cur = self.dia_spin.value()
            self.dia_spin.setRange(dlo, dhi)
            if not dlo <= cur <= dhi:
                self.dia_spin.setValue(dhi / 2.0)   # default: środek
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
        """Dict pól wspieranych przez model; None = nie wysyłaj."""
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
        """Zastosuj zapisany setup (dict z wartościami).

        None = brak zapisu: NIC nie robi — checkbox zostaje w stanie
        bieżącym (nowy wiersz = domyślnie ON). Jawne wyłączenie setupu
        przy reście robi _restore (setChecked(False)).
        """
        if setup is None:
            return
        self.setup_chk.setChecked(True)
        caps = self._caps()
        if "diameter" in setup and caps.diameter_setting:
            self.dia_spin.setValue(float(setup["diameter"]))
        if "force" in setup and caps.force_setting:
            self.force_spin.setValue(float(setup["force"]))
    # ------------------------------------------------------------ porty

    def set_ports(self, ports: list[PortInfo]) -> None:
        """Odśwież porty, zachowaj wybór PO DANYCH (nie po indeksie)."""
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
    # [(port|None, model_key, setup|None), ...]

    def __init__(self, scan_source=None, settings=None,
                 error_reporter: Callable[[str], None] | None = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("TriPumpator — konfiguracja stanowiska")
        self._scan_source = scan_source
        if settings is not None:  # jawny seam (testy)
            self._settings = settings
        else:
            self._settings = JsonSettings()  # tripumpator.json
        self._error = error_reporter or self._default_error
        self._ports: list[PortInfo] = []
        self.rows: list[_Row] = []

        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            "Wiersz = jedna pompa. Model demo nie wymaga portu COM. "
            "Setup = wartości startowe (średnica/siła) wysyłane po "
            "starcie sesji."))

        self._rows_box = QVBoxLayout()
        root.addLayout(self._rows_box)

        # Safety row: SAF-timer (AL-1000) + globalny toggle Safe Mode
        safety_row = QHBoxLayout()
        safety_row.addWidget(QLabel("Safety timer [s]:"))
        self.safety_spin = QDoubleSpinBox()
        self.safety_spin.setDecimals(0)
        self.safety_spin.setRange(1, 255)
        self.safety_spin.setValue(int(
            self._settings.value("safety_timer", 10)))
        self.safety_spin.setToolTip(
            "Czas bez komunikacji, po którym pompa sama się "
            "zatrzymuje (AL-1000: SAF).")
        safety_row.addWidget(self.safety_spin)

        self.safe_mode_chk = QCheckBox(
            "AL-1000 Safe Mode (CRC16)")
        self.safe_mode_chk.setChecked(bool(
            self._settings.value("al1000_safe_mode", False)))
        self.safe_mode_chk.setToolTip(
            "Safe Mode: ramki CRC16, auto-alarmy, SAF-watchdog.\n"
            "Pompa sama się zatrzyma przy utracie komunikacji.\n"
            "Wymaga potwierdzenia alarmu ramką Safe (mówimy w CRC).\n"
            "Do czasu testów sprzętowych: zalecane OFF.")
        safety_row.addWidget(self.safe_mode_chk)

        safety_row.addWidget(QLabel("Odświeżanie [s]:"))
        self.poll_spin = QDoubleSpinBox()
        self.poll_spin.setDecimals(2)
        self.poll_spin.setRange(0.1, 2.0)
        self.poll_spin.setSingleStep(0.05)
        self.poll_spin.setSuffix(" s")
        self.poll_spin.setValue(float(
            self._settings.value("poll_period", 0.25)))
        self.poll_spin.setToolTip(
            "Okres POLL-owania pomp: jak często panele dostają\n"
            "świeży status/dozowanie. Mniejsze = żywiej, częstszy\n"
            "ruch na porcie. 0.25 s = zalecane dla 19200 baud.")
        safety_row.addWidget(self.poll_spin)

        safety_row.addStretch()
        root.addLayout(safety_row)

        btns = QHBoxLayout()
        add_btn = QPushButton("+ Dodaj pompę")
        add_btn.clicked.connect(lambda: self._add_row())
        refresh_btn = QPushButton("Odśwież porty")
        refresh_btn.clicked.connect(self.refresh_ports)
        btns.addWidget(add_btn)
        btns.addWidget(refresh_btn)
        btns.addStretch()
        root.addLayout(btns)

        start_btn = QPushButton("▶ Uruchom sesję")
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

    # ------------------------------------------------------- wiersze

    def _add_row(self, port: str | None = None,
                 model_key: str | None = None,
                 setup: dict | None = None) -> _Row:
        row = _Row(self._remove_row)
        row.model_cb.currentTextChanged.connect(
            lambda _, r=row: self._on_model_changed(r))
        row.model_cb.addItems(list(REGISTRY))     # sygnał -> apply_caps
        self._rows_box.addWidget(row)
        self.rows.append(row)
        row.set_ports(self._ports)
        if model_key:
            row.model_cb.setCurrentText(model_key)   # -> apply_caps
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
        demo = REGISTRY[row.model_cb.currentText()] is DemoDriver
        row.port_cb.setEnabled(not demo)
        row.apply_caps()

    # ---------------------------------------------------------- start

    def _emit(self) -> None:
        if not self.rows:
            self._error("Dodaj przynajmniej jedną pompę.")
            return
        cfg: list[tuple] = []
        seen: set[str] = set()
        for row in self.rows:
            key = row.model_cb.currentText()
            demo = REGISTRY[key] is DemoDriver
            port = row.port_cb.currentData()
            if not demo:
                if port is None:
                    self._error(f"{key}: wybierz port COM dla tego modelu.")
                    return
                if port in seen:
                    self._error(
                        f"Port {port} jest już przypisany innej pompie.")
                    return
                seen.add(port)
            cfg.append((None if demo else port, key, row.setup_out()))
        self._settings.setValue("rows", [[p, k, s] for p, k, s in cfg])
        safety = int(self.safety_spin.value())
        self._settings.setValue("safety_timer", safety)
        self._settings.setValue(
            "poll_period", float(self.poll_spin.value()))
        self._settings.setValue("al1000_safe_mode", self.safe_mode_chk.isChecked())
        self.session_requested.emit(cfg)
        self.accept()

    def _restore(self) -> None:
        saved = self._settings.value("rows", None)
        if saved:
            try:
                for entry in saved:
                    port, key = entry[0], entry[1]
                    if len(entry) > 2:
                        self._add_row(port, key, entry[2])
                    else:
                        row = self._add_row(port, key)
                        row.setup_chk.setChecked(False)  # legacy v1
                return
            except Exception:
                pass  # zepsute ustawienia -> układ domyślny
        self._add_row()

    def _default_error(self, msg: str) -> None:
        QMessageBox.warning(self, "Konfiguracja", msg)