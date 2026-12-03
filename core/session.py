"""Session: spina pompy (handles), okna pomp i panel główny.

Cykl życia:
    Session()           — konstrukcja (pump_factory: seam testowy)
    start(config)       — pompy + okna + MainPanel; wątki robocze
                          startują PO zasubskrybowaniu wszystkich slotów
    remove_pump(pid)    — detach okna, zamknięcie wątku, rebuild panelu
    shutdown_all()      — wszystko w dół + session_ended.emit()

Routing międzywątkowy idzie WYŁĄCZNIE przez _PumpRelay (QObject w
GUI-wątku): bound methods mają afiliację wątku, więc Qt automatycznie
kolejkuje dostarczenie z wątku roboczego. Lambdy na ścieżce between-
thread są zakazane (brak receivera -> nieokreślone dostarczenie).
"""

from __future__ import annotations


from collections.abc import Callable
import time
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMessageBox

from core.pump.base import Op, PumpStatus
from core.pump.worker import PumpHandle, make_pump
from ui.device_window import PumpWindow
from ui.main_panel import MainPanel
from ui.programator_window import ProgramatorWindow
from ui.selector_window import JsonSettings


class _PumpRelay(QObject):
    """Przekaźnik jednej pompy: wątek roboczy -> GUI."""

    def __init__(self, pid: int, session: "Session"):
        super().__init__()          # bez parenta: żywotność przez _relays
        self._pid = pid
        self._session = session

    def on_status(self, st: PumpStatus) -> None:
        self._session._on_status(self._pid, st)

    def on_error(self, msg: str) -> None:
        self._session._on_pump_error(self._pid, msg)

    def on_online(self) -> None:
        self._session._set_link(self._pid, True)

    def on_offline(self) -> None:
        self._session._set_link(self._pid, False)

    def on_version(self, v: str) -> None:
        self._session._on_version(self._pid, v)


class Session(QObject):
    session_ended = pyqtSignal()
    safety_alert = pyqtSignal(str)     # komunikat SAFETY do GUI/panelu

    def __init__(self, pump_factory: Callable = make_pump, parent=None):
        super().__init__(parent)
        self._factory = pump_factory
        self._pumps: dict[int, PumpHandle] = {}
        self._relays: dict[int, _PumpRelay] = {}
        self._windows: dict[int, PumpWindow] = {}
        self._link_state: dict[int, bool] = {}
        self._last_version: dict[int, str] = {}
        self.main_panel: MainPanel | None = None
        self._programator: ProgramatorWindow | None = None
        self._shutting_down = False
        self._handling_failure = False    # re-entrancy guard (kaskada)
        self._settings = JsonSettings()

    # ------------------------------------------------------------- start

    def start(self, config: list) -> None:
        """config z selectora: [(port|None, model_key, setup|None), ...]."""
        if self._pumps:
            raise RuntimeError("sesja już wystartowana")

        for pid, item in enumerate(config, start=1):
            port, model_key = item[0], item[1]
            setup = item[2] if len(item) > 2 else None
            try:
                handle = self._factory(port, model_key)
            except Exception:
                self.shutdown_all()  # posprzątaj pompy już utworzone
                raise

            relay = _PumpRelay(pid, self)
            handle.status.connect(relay.on_status)
            handle.error.connect(relay.on_error)      # T2: błąd -> stop
            handle.online.connect(relay.on_online)
            handle.offline.connect(relay.on_offline)
            handle.version.connect(relay.on_version)
            self._relays[pid] = relay

            self._pumps[pid] = handle

            win = PumpWindow(pid, handle)
            win.closed.connect(lambda pid=pid: self.remove_pump(pid))
            self._windows[pid] = win
            if (geo := self._stored_geometry(f"pump{pid}")) is not None:
                win.restoreGeometry(geo)  # PRZED show — zna ramkę
            win.show()

            handle.start()                  # wątek w górę jako OSTATNI

            if setup:
                if "diameter" in setup:
                    handle.submit(Op.SET_DIAMETER, mm=setup["diameter"])
                if "force" in setup:
                    handle.submit(Op.SET_FORCE, percent=setup["force"])

        self.main_panel = MainPanel()
        self.main_panel.set_pumps(
            [(pid, h.capabilities.name)
             for pid, h in sorted(self._pumps.items())])
        for pid, up in self._link_state.items():
            if pid in self._pumps:
                self.main_panel.set_link(pid, up)

        self.main_panel.start_all.connect(self.start_all)
        self.main_panel.stop_all.connect(self.stop_all)
        self.main_panel.end_session.connect(self.shutdown_all)
        self.main_panel.open_programator.connect(self.open_programator)
        self.main_panel.show_safety_report.connect(self._show_safety_report)
        self.main_panel.raise_tools.connect(self._raise_tools)

        # T4->GUI: alerty safety/awarii do panelu (banner)
        self.safety_alert.connect(self.main_panel.show_safety_alert)

        # SAF: wartość z tripumpator.json -> pompy z safety_timeout
        safety = self._settings_value("safety_timer", 10)
        for h in self._pumps.values():
            if h.capabilities.safety_timeout:
                h.submit(Op.SET_SAFETY_TIMEOUT, seconds=safety)

        if (geo := self._stored_geometry("main")) is not None:
            self.main_panel.restoreGeometry(geo)  # zna ramkę, nie dryfuje
        self.main_panel.show()

    def _raise_tools(self) -> None:
        for win in self._windows.values():
            win.show()
            win.raise_()
            win.activateWindow()    # <- dopisz na próbę
        if self._programator is not None:
            self._programator.show()
            self._programator.raise_()
            self._programator.activateWindow()

    def _settings_value(self, key: str, default):
        """Odczyt z tripumpator.json (seam testowy: _settings podmieniany)."""
        return self._settings.value(key, default)

    def _save_window_positions(self) -> None:
        """Zapis geometrii okien do tripumpator.json (base64 saveGeometry).

        saveGeometry/restoreGeometry (nie ręczne x,y!): DWM przy show na
        Tool+StaysOnTop przelicza client<->frame i tyka y o wysokość
        ramki (wykryte printem: 46 -> 16 -> -14, kumulatywnie).
        saveGeometry zna ramkę i nie dryfuje.
        """
        for pid, win in self._windows.items():
            self._settings.setValue(
                f"pump{pid}_geometry",
                win.saveGeometry().toBase64().data().decode("ascii"))
        if self.main_panel is not None:
            self._settings.setValue(
                "main_geometry",
                self.main_panel.saveGeometry().toBase64()
                .data().decode("ascii"))
        if self._programator is not None:
            self._settings.setValue(
                "programator_geometry",
                self._programator.saveGeometry().toBase64()
                .data().decode("ascii"))

    def _window_geo(self, key: str) -> tuple | None:
        """Zapisana geometria okna: (x, y) albo (x, y, w, h)."""
        pos = self._settings.value("window_pos", {}) or {}
        g = pos.get(key)
        if isinstance(g, (list, tuple)) and len(g) in (2, 4):
            try:
                vals = [int(v) for v in g]
                return tuple(vals)
            except (TypeError, ValueError):
                return None
        return None

    def _stored_geometry(self, key: str) -> bytes | None:
        """Zapisana geometria (base64 QByteArray z saveGeometry)."""
        b64 = self._settings.value(f"{key}_geometry")
        if not b64 or not isinstance(b64, str):
            return None
        try:
            from PyQt6.QtCore import QByteArray
            return QByteArray.fromBase64(b64.encode("ascii"))
        except Exception:
            return None

    # --------------------------------------------------- operacje globalne

    def start_all(self) -> None:
        for h in self._pumps.values():
            h.submit(Op.START)

    def stop_all(self, drain: bool = False) -> None:
        """STOP do wszystkich pomp.

        drain=True: po submitach ZCZEKAJ chwilę, aż workerzy zdejmą
        STOP-y z kolejek — wołane przed ubiciem wątków (T3), bo martwy
        wątek nie wykona STOP-u i pompa zostałaby biegnąca.
        Worker zawsze bierze komendę z kolejki przed POLL-em, więc
        deadline krótki (1 s) wystarcza na zdrowe pompy; wiszące
        (offline) po prostu przekroczą deadline i pójdą w dół.
        """
        for h in self._pumps.values():
            h.submit(Op.STOP)
        if drain:
            self._drain(deadline_s=1.0)

    def _drain(self, deadline_s: float) -> None:
        """Oddaj czas wątkom roboczym na wyjęcie STOP-ów z kolejek.

        Czeka aż pending_status()==0 u WSZYSTKICH pomp albo deadline.
        time.sleep w GUI-wątku jest tu legalne: workerzy żyją we własnych
        wątkach, nie potrzebują naszej pętli zdarzeń, żeby pracować.
        """
        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            if all(h.pending_status() == 0
                   for h in self._pumps.values()):
                return
            time.sleep(0.02)

    # -------------------------------------------------------- programator

    def open_programator(self) -> None:
        """Pokaż Programator (jedna instancja na sesję).

        Geometria przez saveGeometry/restoreGeometry — ręczne x,y
        przelicza DWM przy każdym show na Tool+StaysOnTop (y dryfuje
        o wysokość ramki, kumulatywnie; wykryte printem 46->16->-14).
        restoreGeometry zna ramkę i nie dryfuje.
        """
        geo = self._stored_geometry("programator")
        if self._programator is None:
            prog = ProgramatorWindow(self._pumps)
            prog._runner.finished.connect(self.stop_all)
            prog._runner.stopped.connect(self.stop_all)
            self._programator = prog
        if geo is not None:
            self._programator.restoreGeometry(geo)  # zawsze PRZED show
        self._programator.show()
        self._programator.raise_()
        self._programator.activateWindow()

    def safety_report(self) -> str:
        """Raport interwałów pod SAF: per pompa + sugerowany SAF."""
        lines = ["Safety probe — najgorszy interwał udanych wymian:",
                 f"{'pompa':>6} {'model':<24} {'max gap':>10} {'sugerowany SAF':>14}"]
        worst = 0.0
        for pid, h in sorted(self._pumps.items()):
            gap = h.max_gap_s()
            worst = max(worst, gap)
            sug = max(2 * gap, 5.0) if h.capabilities.safety_timeout else 0.0
            lines.append(f"{pid:>6} {h.capabilities.name:<24} "
                         f"{gap:>9.2f}s "
                         f"{'—' if not sug else f'{sug:.0f}s':>14}")
        lines.append("")
        lines.append(f"Sugerowany safety_timer = max(2 × {worst:.2f}s, 5)"
                     f" = {max(2 * worst, 5.0):.0f} s")
        return "\n".join(lines)

    # ------------------------------------------------------- safety (T2)

    def _on_pump_error(self, pid: int, msg: str) -> None:
        """Błąd komendy pompy => stop wszystkiego + procedury.

        Komunikat leci przez safety_alert (GUI odbiera w pliku 4);
        NIE ruszamy main_panel wprost — jego widgety to nie nasza
        sprawa i patrz: status_label nie istnieje w MainPanel
        (wykryte tracebackiem 0xC0000409 przy awarii pompy).
        """
        if self._shutting_down or self._handling_failure:
            return
        self._handling_failure = True
        try:
            self.stop_all()
            if self._programator is not None:
                self._programator._runner.stop()
            self.safety_alert.emit(f"AWARIA pompy {pid}: {msg}")
        finally:
            self._handling_failure = False

    def _show_safety_report(self) -> None:
        """SAF probe: raport gapów + sugerowany SAF — pokazuje Session
        (panel tylko emituje; nie zna sesji — zasada od etapu 11)."""
        QMessageBox.information(
            self.main_panel, "Safety probe", self.safety_report())

    # --------------------------------------------------- routing do panelu

    def _on_status(self, pid: int, st: PumpStatus) -> None:
        if st.safety_fault and not self._handling_failure \
                and not self._shutting_down:
            # SAFETY fault = stan terminalny pompy: stop procedury
            # i wszystkiego; JEDEN komunikat (bez dublowania alertów)
            self._on_pump_error(
                pid, "SAFETY: wyłączona przez safety timer (SAF)")
        if self.main_panel is not None and pid in self._pumps:
            self.main_panel.update_pump(pid, st)

    def _set_link(self, pid: int, online: bool) -> None:
        self._link_state[pid] = online
        if self.main_panel is not None and pid in self._pumps:
            self.main_panel.set_link(pid, online)

    def _on_version(self, pid: int, v: str) -> None:
        self._last_version[pid] = v

    # -------------------------------------------------------- usuwanie

    def remove_pump(self, pid: int) -> None:
        if pid not in self._pumps:
            return                     # już usunięta (guard rekurencji)
        handle = self._pumps[pid]
        # T3: STOP zanim wątek umrze — pompa nie zostaje biegnąca
        handle.submit(Op.STOP)
        win = self._windows.pop(pid)
        win.detach()
        try:
            win.closed.disconnect()
        except TypeError:
            pass
        win.close()
        self._pumps.pop(pid)
        self._relays.pop(pid, None)
        handle.close()                 # sentinel + quit + wait(2000)
        self._link_state.pop(pid, None)
        self._last_version.pop(pid, None)
        self._rebuild_panel()

    def _rebuild_panel(self) -> None:
        if self.main_panel is None:
            return
        self.main_panel.set_pumps(
            [(pid, h.capabilities.name)
             for pid, h in sorted(self._pumps.items())])
        for pid, up in self._link_state.items():
            if pid in self._pumps:
                self.main_panel.set_link(pid, up)

    # -------------------------------------------------------- koniec sesji

    def shutdown_all(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        # pełny B: pozycje okien do tripumpator.json PRZED zamknięciem
        self._save_window_positions()
        self.stop_all(drain=True)
        for pid in list(self._pumps):
            self.remove_pump(pid)
        if self._programator is not None:
            prog, self._programator = self._programator, None
            prog.close()  # closeEvent stopuje runnera, jeśli biegnie
        if self.main_panel is not None:
            panel, self.main_panel = self.main_panel, None
            panel.close()              # end_session -> shutdown_all: no-op
        self.session_ended.emit()