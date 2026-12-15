"""Main panel: a summary view of the station + global operations.

Contract:
    set_pumps([(pump_id, model_name), ...])   builds/refreshes the table
    update_pump(pump_id, PumpStatus)          pushes a pump status
    set_link(pump_id, online: bool)           link + the online counter
    clear_pumps()                             table reset
    show_safety_alert(msg)                    failure banner + Continue
    clear_safety_banner()                     banner down (Session)

Outgoing signals (Session subscribes):
    start_all / stop_all / end_session
    open_programator / show_safety_report / raise_tools
    clear_failure_requested   (✓ Continue next to the banner)

The panel knows neither handles nor pump windows — command
distribution belongs to the Session, so global operations are
identical for every pump model.
"""

from __future__ import annotations

from PyQt6 import QtCore
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout, QMainWindow, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QLabel,
)
from core.pump.base import PumpStatus, fmt_dispensed

_COLS = ["#", "Model", "Link", "State", "Direction", "Rate",
         "Dispensed", "Alarm"]

_PANEL_W = 824       # the tuned width
_PANEL_BASE_H = 80   # the base — headers, buttons, slack
_ROW_H = 30          # table row height


class MainPanel(QMainWindow):
    start_all = pyqtSignal()
    stop_all = pyqtSignal()
    end_session = pyqtSignal()
    open_programator = pyqtSignal()
    show_safety_report = pyqtSignal()  # SAF probe — Session shows it
    raise_tools = pyqtSignal()
    clear_failure_requested = pyqtSignal()  # ✓ Continue

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("TriPumpator — main panel"))
        self._rows: dict[int, int] = {}          # pump_id -> row
        self._links: dict[int, bool] = {}        # pump_id -> online
        self._applied_size: QtCore.QSize | None = None
        self._pending_size: tuple[int, int] | None = None
        central = QWidget()
        root = QVBoxLayout(central)
        head = QHBoxLayout()
        self.online_label = QLabel(self.tr("Online: 0/0"))
        self.start_all_btn = QPushButton(self.tr("▶ START all"))
        self.start_all_btn.setStyleSheet(
            "font-weight: bold; background-color: #2e7d32; color: white;")
        self.start_all_btn.clicked.connect(self.start_all.emit)
        self.stop_all_btn = QPushButton(self.tr("■ STOP all"))
        self.stop_all_btn.setStyleSheet(
            "font-weight: bold; background-color: #b71c1c; color: white;")
        self.stop_all_btn.clicked.connect(self.stop_all.emit)
        self.end_btn = QPushButton(self.tr("End session"))
        self.end_btn.clicked.connect(self.end_session.emit)
        for b in (self.start_all_btn, self.stop_all_btn, self.end_btn):
            head.addWidget(b)

        self.btn_prog = QPushButton(self.tr("⚙ Programator"))
        self.btn_prog.clicked.connect(self.open_programator.emit)
        head.addWidget(self.btn_prog)

        self.btn_safety = QPushButton("SAF…")
        self.btn_safety.setToolTip(self.tr(
            "Worst communication interval per pump + a suggested "
            "SAF.\nMeasure under full load (all pumps + a "
            "procedure)."))
        self.btn_safety.clicked.connect(self.show_safety_report.emit)
        head.addWidget(self.btn_safety)

        head.addStretch()
        head.addWidget(self.online_label)
        root.addLayout(head)

        # SAFETY/failure banner — comes from Session.safety_alert;
        # ✓ Continue clears it (Session.clear_failure)
        alert_row = QHBoxLayout()
        self.safety_banner = QLabel(" ")
        self.safety_banner.setStyleSheet(
            "background-color: #c62828; color: white; padding: 4px;"
            "font-weight: bold;")
        self.safety_banner.hide()
        alert_row.addWidget(self.safety_banner, 1)
        self.clear_failure_btn = QPushButton(self.tr("✓ Continue"))
        self.clear_failure_btn.setToolTip(self.tr(
            "Clear the failure banner and allow a restart."))
        self.clear_failure_btn.clicked.connect(
            self.clear_failure_requested.emit)
        self.clear_failure_btn.hide()
        alert_row.addWidget(self.clear_failure_btn)
        root.addLayout(alert_row)

        self.table = QTableWidget(0, len(_COLS))
        self.table.setHorizontalHeaderLabels(
            [self.tr(c) for c in _COLS])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        root.addWidget(self.table)

        self.setCentralWidget(central)

    # ------------------------------------------------------------- API

    def show_safety_alert(self, msg: str) -> None:
        """Slot for Session.safety_alert — the failure/safety
        banner (+ the Continue button)."""
        self.safety_banner.setText(f"⚠ {msg}")
        self.safety_banner.show()
        self.clear_failure_btn.show()

    def clear_safety_banner(self) -> None:
        """Banner down — called by Session.clear_failure()."""
        self.safety_banner.hide()
        self.clear_failure_btn.hide()

    def set_pumps(self, pumps: list[tuple[int, str]]) -> None:
        """Build the table: [(pump_id, model_name), ...]."""
        self._rows.clear()
        self._links.clear()
        self.table.setRowCount(len(pumps))
        for i, (pid, name) in enumerate(pumps):
            self._rows[pid] = i
            self._links[pid] = False
            self._set_cell(i, 0, str(pid))
            self._set_cell(i, 1, name)
            self._set_cell(i, 2, "OFFLINE")
            for col in range(3, len(_COLS)):
                self._set_cell(i, col, "—")
        self._refresh_online()
        self._retune_size()
        self._initializedSize = True

    def update_pump(self, pump_id: int, st: PumpStatus) -> None:
        """A pump status -> row. Unknown id: ignored.

        Fields left as None = a status from a response to a COMMAND
        (not a POLL): the pump then does not report e.g. the
        dispensed volume (AL-1000: only DIS; P11: only status).
        Wiping a known value caused the flicker
        '12,456 µL -> blank -> 15,678 µL' on the STOPs ending a
        dispense — None LEAVES the cell alone until the next POLL.

        The alarm is the EXCEPTION: no driver leaves it "unknown"
        (AL-1000: every response carries the alarm state; P11: the
        stall cache) — None = no alarm. We ALWAYS write it: were it
        conditional, an expired alarm would sit in the cell
        forever. No repaint worry: _set_cell does not touch the
        item when the text is unchanged.
        """
        if (row := self._rows.get(pump_id)) is None:
            return
        if st.running is not None:
            self._set_cell(row, 3,
                           "running" if st.running else "stopped")
        if st.direction is not None:
            self._set_cell(row, 4, st.direction)
        if st.rate is not None:
            self._set_cell(row, 5, f"{st.rate:.3f} {st.rate_unit}")
        if st.dispensed is not None:
            self._set_cell(row, 6,
                           fmt_dispensed(st.dispensed, st.dispensed_unit))
        self._set_cell(row, 7, st.alarm or "")

    def set_link(self, pump_id: int, online: bool) -> None:
        if pump_id not in self._rows:
            return
        self._links[pump_id] = online
        self._set_cell(self._rows[pump_id], 2,
                       "ONLINE" if online else "OFFLINE")
        self._refresh_online()

    def clear_pumps(self) -> None:
        self._rows.clear()
        self._links.clear()
        self.table.setRowCount(0)
        self._refresh_online()
        self._retune_size()

    # --------------------------------------------------------- helpers

    def _set_cell(self, row: int, col: int, text: str) -> None:
        """Update a cell WITHOUT a rebuild: an existing item only
        gets setText. A fresh QTableWidgetItem in setItem is
        delete+insert = a full repaint — visible as a flicker with
        polling every 0.5 s. Unchanged text does not touch the item
        at all (zero repaints)."""
        item = self.table.item(row, col)
        if item is None:
            self.table.setItem(row, col, QTableWidgetItem(text))
        elif item.text() != text:
            item.setText(text)

    def _refresh_online(self) -> None:
        n = sum(1 for v in self._links.values() if v)
        self.online_label.setText(
            self.tr("Online: {}/{}").format(n, len(self._links)))

    def closeEvent(self, event) -> None:
        self.end_session.emit()
        event.accept()

    def _retune_size(self) -> None:
        """Store the REQUESTED size; apply it only in showEvent —
        before the first show minimumSizeHint is stale and the WM
        stretches the window to the layout's real minimum (found by
        print: resize 'received' 170 while the window after show
        was bigger)."""
        if self._applied_size is not None \
                and self.size() != self._applied_size:
            return                          # manually changed — do not stomp
        h = _PANEL_BASE_H + _ROW_H * max(1, len(self._rows))
        self._pending_size = (_PANEL_W, h)
        if self.isVisible():                # session live (rebuild)?
            self._apply_size()

    def _apply_size(self) -> None:
        w, h = self._pending_size
        self.setMinimumSize(w, h)           # the WM has nothing to stretch
        self.resize(w, h)
        self._applied_size = self.size()    # readback AFTER resize+show

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._pending_size is not None:
            self._apply_size()
            self._pending_size = None

    def mousePressEvent(self, event) -> None:
        """A click in the panel = raise the Tool windows
        (pumps/Programator).

        changeEvent with WindowActivate does NOT arrive for Tool
        windows on Windows (found by print: only 33/99/105) — we
        fix the z-order on a certain user-interaction event.
        """
        self.raise_tools.emit()
        super().mousePressEvent(event)