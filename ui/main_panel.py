"""Panel główny: zbiorczy widok stanowiska + operacje globalne.

Umowa:
    set_pumps([(pump_id, model_name), ...])   buduje/odświeża tabelę
    update_pump(pump_id, PumpStatus)          wpycha status pompy
    set_link(pump_id, online: bool)           link + licznik online
    clear_pumps()                             reset tabeli

Sygnały wychodzące (subskrybuje Session):
    start_all / stop_all / end_session

Panel nie zna handles ani okien pomp — dystrybucją komend zajmuje
się Session, dzięki czemu operacje globalne są identyczne dla
każdego modelu pompy.
"""

from __future__ import annotations

from PyQt6 import QtCore
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout, QMainWindow, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QLabel, QMessageBox,
)
from core.pump.base import PumpStatus, fmt_dispensed

_COLS = ["#", "Model", "Link", "Stan", "Kierunek", "Rate",
         "Dozowane", "Alarm"]

_PANEL_W = 824       # Twoja wypracowana szerokość
_PANEL_BASE_H = 80   # Twoja baza — nagłówki, przyciski, luka
_ROW_H = 30          # wysokość wiersza tabeli

class MainPanel(QMainWindow):
    start_all = pyqtSignal()
    stop_all = pyqtSignal()
    end_session = pyqtSignal()
    open_programator = pyqtSignal()
    show_safety_report = pyqtSignal()  # SAF probe — raport pokazuje
    raise_tools = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("TriPumpator — panel główny")
        self._rows: dict[int, int] = {}          # pump_id -> wiersz
        self._links: dict[int, bool] = {}        # pump_id -> online
        self._applied_size: QtCore.QSize | None = None
        self._pending_size: tuple[int, int] | None = None
        central = QWidget()
        root = QVBoxLayout(central)
        head = QHBoxLayout()
        self.online_label = QLabel("Online: 0/0")
        self.start_all_btn = QPushButton("▶ START wszystkie")
        self.start_all_btn.setStyleSheet(
            "font-weight: bold; background-color: #2e7d32; color: white;")
        self.start_all_btn.clicked.connect(self.start_all.emit)
        self.stop_all_btn = QPushButton("■ STOP wszystkie")
        self.stop_all_btn.setStyleSheet(
            "font-weight: bold; background-color: #b71c1c; color: white;")
        self.stop_all_btn.clicked.connect(self.stop_all.emit)
        self.end_btn = QPushButton("Zakończ sesję")
        self.end_btn.clicked.connect(self.end_session.emit)
        for b in (self.start_all_btn, self.stop_all_btn, self.end_btn):
            head.addWidget(b)

        self.btn_prog = QPushButton("⚙ Programator")
        self.btn_prog.clicked.connect(self.open_programator.emit)
        head.addWidget(self.btn_prog)

        self.btn_safety = QPushButton("SAF…")
        self.btn_safety.setToolTip(
            "Najgorszy interwał komunikacji per pompa + sugerowany SAF.\n"
            "Badaj przy pełnym obciążeniu (wszystkie pompy + procedura).")
        self.btn_safety.clicked.connect(self.show_safety_report.emit)
        head.addWidget(self.btn_safety)

        head.addStretch()
        head.addWidget(self.online_label)
        root.addLayout(head)

        # banner SAFETY/awarii — leci z Session.safety_alert
        self.safety_banner = QLabel(" ")
        self.safety_banner.setStyleSheet(
            "background-color: #c62828; color: white; padding: 4px;"
            "font-weight: bold;")
        self.safety_banner.hide()  # pusty start (wiersz rezerwowany)
        root.addWidget(self.safety_banner)

        self.clear_failure_btn = QPushButton("✓ Kontynuuj")
        self.clear_failure_btn.clicked.connect(self.clear_failure)
        self.clear_failure_btn.hide()  # pokazuje się przy awarii

        self.table = QTableWidget(0, len(_COLS))
        self.table.setHorizontalHeaderLabels(_COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        root.addWidget(self.table)

        self.setCentralWidget(central)

    # ------------------------------------------------------------- API

    def show_safety_alert(self, msg: str) -> None:
        """Slot pod Session.safety_alert — banner awarii/safety."""
        self.safety_banner.setText(f"⚠ {msg}")
        self.safety_banner.show()

    def set_pumps(self, pumps: list[tuple[int, str]]) -> None:
        """Zbuduj tabelę: [(pump_id, model_name), ...]."""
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
        """Status pompy -> wiersz. Nieznane id: ignorowane.

        Pola z None = status z odpowiedzi na KOMENDĘ (nie POLL): pompa
        nie raportuje wtedy m.in. dozowania (AL-1000: tylko DIS;
        P11: tylko status). Kasowanie znanej wartości dawało miganie
        '12,456 µL -> puste -> 15,678 µL' przy STOP-ach kończących
        dozowanie — None ZOSTAWIA komórkę w spokoju do POLL-a.

        Alarm to WYJĄTEK: żaden driver nie zostawia go "nieznanego"
        (AL-1000: każda odpowiedź niesie stan alarmu; P11: cache
        stall-a) — None = brak alarmu. Piszemy ALWAYS: gdyby był
        warunkowy, wygasły alarm wisiałby w komórce po staremu.
        Bez obawy o repaint: _set_cell nie rusza itemu przy
        niezmienionym tekście.
        """
        if (row := self._rows.get(pump_id)) is None:
            return
        if st.running is not None:
            self._set_cell(row, 3,
                           "pracuje" if st.running else "stop")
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

    # --------------------------------------------------------- pomocnicze

    def _set_cell(self, row: int, col: int, text: str) -> None:
        """Aktualizuj komórkę BEZ przebudowy: istniejący item dostaje
        tylko setText. Nowy QTableWidgetItem w setItem to usuń+wstaw
        = pełny repaint — widoczne jako mignięcie przy polling co 0,5s.
        Niezmieniony tekst nie dotyka itemu wcale (zero repaintu).
        """
        item = self.table.item(row, col)
        if item is None:
            self.table.setItem(row, col, QTableWidgetItem(text))
        elif item.text() != text:
            item.setText(text)

    def _refresh_online(self) -> None:
        n = sum(1 for v in self._links.values() if v)
        self.online_label.setText(f"Online: {n}/{len(self._links)}")

    def closeEvent(self, event) -> None:
        self.end_session.emit()
        event.accept()

    def _retune_size(self) -> None:
        """Zapisz ŻĄDANY rozmiar; aplikacja dopiero w showEvent —
        przed pierwszym show minimumSizeHint jest nieświeże i WM
        rozciąga okno do realnego minimum layoutu (wykryte printem:
        resize 'dostaje' 170, a okno po show było większe)."""
        if self._applied_size is not None \
                and self.size() != self._applied_size:
            return                          # ręcznie zmienione — nie deptamy
        h = _PANEL_BASE_H + _ROW_H * max(1, len(self._rows))
        self._pending_size = (_PANEL_W, h)
        if self.isVisible():                # sesja już live (rebuild)?
            self._apply_size()

    def _apply_size(self) -> None:
        w, h = self._pending_size
        self.setMinimumSize(w, h)           # WM nie ma czego przekładać
        self.resize(w, h)
        self._applied_size = self.size()    # readback PO resize+show

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._pending_size is not None:
            self._apply_size()
            self._pending_size = None

    def mousePressEvent(self, event) -> None:
        """Klik w panelu = podnieś Tool-okna (pompy/Programator).

        changeEvent z WindowActivate NIE przychodzi dla Tool-okien na
        Windows (wykryte printem: tylko 33/99/105) — z-order podnosimy
        na pewnym evencie user-interakcji.
        """
        self.raise_tools.emit()
        super().mousePressEvent(event)

    def clear_failure(self) -> None:
        """Kasuj stan awarii (T2) — pozwól na restart procedury."""
        self._handling_failure = False
        # (opcjonalnie: emit sygnału do GUI — banner znika)
        self.safety_cleared.emit()