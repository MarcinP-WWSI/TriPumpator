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
            # w pętli per pompa, przed show:
            if (g := self._window_geo(f"pump{pid}")) is not None:
                win.move(*g)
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

        # SAF: wartość z tripumpator.json (selector) -> wszystkie pompy
        # z capability safety_timeout (AL-1000); START sam uzbraja z cache
        safety = self._settings_value("safety_timer", 10)
        for h in self._pumps.values():
            if h.capabilities.safety_timeout:
                h.submit(Op.SET_SAFETY_TIMEOUT, seconds=safety)

        if (g := self._window_geo("main")) is not None:
            self.main_panel.move(*g)

        if (geo := self._stored_geometry(f"pump{pid}")) is not None:
            win.restoreGeometry(geo)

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
        """Zapis pozycji okien do tripumpator.json.

        Pompy/MainPanel: x,y (rozmiar OWN — setFixedSize/arytmetyka).
        Programator: x,y,w,h — JEDYNE okno resize'owalne przez usera.
        """
        pos = self._settings.value("window_pos", {}) or {}
        # _save_window_positions, per pompa:
        for pid, win in self._windows.items():
            self._settings.setValue(
                f"pump{pid}_geometry",
                win.saveGeometry().toBase64().data().decode("ascii"))
        # main panel:
        self._settings.setValue(
            "main_geometry",
            self.main_panel.saveGeometry().toBase64().data()
            .decode("ascii"))
        if self.main_panel is not None:
            pos["main"] = [self.main_panel.x(), self.main_panel.y()]
        self._settings.setValue("window_pos", pos)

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
        else:
            if geo is not None:
                self._programator.restoreGeometry(geo)
        if geo is not None:
            self._programator.restoreGeometry(geo)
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


# ---------------------------------------------------------------- testy
if __name__ == "__main__":
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import time

    from PyQt6.QtCore import QObject as _QObj, pyqtSignal as _sig
    from PyQt6.QtWidgets import QApplication, QMessageBox

    app = QApplication([])

    from core.pump.base import PumpCapabilities

    # ================= A: routing na fake handles (bez wątków) ==========
    class FakeHandle(_QObj):
        status = _sig(object)
        version = _sig(str)
        error = _sig(str)
        online = _sig()
        offline = _sig()

        capabilities = PumpCapabilities(name="Fake")

        def __init__(self):
            super().__init__()
            self.ops: list = []
            self.closed = False

        def submit(self, op, **kw):
            self.ops.append((op, kw))
            return True

        def start(self):
            pass

        def validate_rate(self, value, unit):
            return None

        def pending_status(self):
            return 0

        def close(self):
            self.closed = True

    fakes = [FakeHandle(), FakeHandle()]
    made: list = []
    session = Session(pump_factory=lambda port, key: made.append(
        (port, key)) or fakes[len(made) - 1])

    AL, DEMO = "WPI AL-1000", "Pompa demo (symulator)"
    session.start([("COM3", AL), (None, DEMO)])
    assert made == [("COM3", AL), (None, DEMO)]

    t = session.main_panel.table
    assert t.rowCount() == 2 and t.item(0, 1).text() == "Fake"

    fakes[0].status.emit(PumpStatus(running=True, rate=100.0,
                                    rate_unit="mL/h"))
    assert t.item(0, 3).text() == "pracuje"
    fakes[1].online.emit()
    assert t.item(1, 2).text() == "ONLINE"

    fakes[0].version.emit("V-TEST")
    assert session._windows[1].version_label.text() == "V-TEST"

    session.main_panel.start_all_btn.click()
    assert fakes[0].ops[-1] == (Op.START, {}) \
        and fakes[1].ops[-1] == (Op.START, {})
    session.main_panel.stop_all_btn.click()
    assert fakes[1].ops[-1] == (Op.STOP, {})

    # T2: error pompy => STOP wszystkich + safety_alert (NIE panel!)
    alerts: list = []
    session.safety_alert.connect(alerts.append)
    fakes[0].error.emit("test: komenda odrzucona")
    assert fakes[0].ops[-1] == (Op.STOP, {})
    assert fakes[1].ops[-1] == (Op.STOP, {})
    assert any("AWARIA pompy 1" in a for a in alerts), \
        f"brak alertu: {alerts}"

    # T-safety: safety fault w statusie => stop + komunikat SAFETY
    got_alerts: list = []
    session.safety_alert.connect(got_alerts.append)
    fakes[0].status.emit(PumpStatus(running=False, safety_fault=True))
    assert any("SAFETY" in a for a in got_alerts)
    assert fakes[0].ops[-1] == (Op.STOP, {})   # stop po fault

    class FakeSettings:
        def __init__(self):        self.d = {}
        def value(self, k, default=None): return self.d.get(k, default)
        def setValue(self, k, v):   self.d[k] = v

    # T4->GUI: safety_alert -> banner panelu; SAF z settings na start
    st_safety = FakeSettings()
    st_safety.d["safety_timer"] = 7
    fakes_s = [FakeHandle(), FakeHandle()]
    n = [0]
    session_s = Session(pump_factory=lambda p, k:
    n.append(1) or fakes_s[len(n) - 2])
    session_s._settings = st_safety  # seam (jak w GUI z JSON)
    session_s.start([(None, DEMO), (None, DEMO)])
    # demo nie ma safety_timeout -> brak SAF w ops:
    assert all(op != Op.SET_SAFETY_TIMEOUT for op, _ in fakes_s[0].ops)
    fakes_s[0].status.emit(PumpStatus(running=False, safety_fault=True))
    t = session_s.main_panel.table
    alerts = session_s.main_panel.safety_banner.text()
    assert "SAFETY" in alerts and "AWARIA" in alerts, \
        f"banner={alerts!r}"

    # remove_pump => STOP przed zamknięciem (T3)
    f1_ops = len(fakes[0].ops)
    session._windows[1].close()
    assert fakes[0].ops[f1_ops:] == [(Op.STOP, {})]  # STOP, potem close
    assert fakes[0].closed and 1 not in session._pumps

    got_end: list = []
    session.session_ended.connect(lambda: got_end.append(True))
    session.shutdown_all()
    assert fakes[1].closed and got_end == [True] and session._pumps == {}
    session.shutdown_all()
    assert got_end == [True]

    # ================= B: integracja z prawdziwymi wątkami (demo) =======
    def wait(cond, timeout: float = 6.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()       # dostarcza queued signals z QThread
            if cond():
                return True
            time.sleep(0.02)
        return False

    session2 = Session()              # prawdziwy make_pump
    session2.start([(None, DEMO), (None, DEMO)])
    t2 = session2.main_panel.table

    assert wait(lambda: t2.item(0, 2).text() == "ONLINE"
                and t2.item(1, 2).text() == "ONLINE"), "brak ONLINE"
    assert wait(lambda: session2._windows[1].version_label.text()
                == "DEMO-1.0"), "brak wersji"
    assert wait(lambda: t2.item(0, 3).text() != "—"), "brak statusu"

    session2.main_panel.start_all_btn.click()
    assert wait(lambda: t2.item(0, 3).text() == "pracuje"
                and t2.item(1, 3).text() == "pracuje"), "brak pracuje"

    # T1 przez GUI: koniec procedury => pompy stoją
    session2.main_panel.open_programator.emit()
    prog = session2._programator
    assert prog is not None
    from core.proc.steps import CommandStep, ProcCmd
    prog._steps = [CommandStep(ProcCmd.START, (1,))]
    prog._on_run()
    assert wait(lambda: prog.status_label.text() == "zakończono")
    # procedura skończona => finished => stop_all => pompy stoją:
    assert wait(lambda: t2.item(0, 3).text() == "stop"
                and t2.item(1, 3).text() == "stop"), \
        "koniec procedury nie zatrzymał pomp"

    session2.shutdown_all()
    assert session2._pumps == {} and session2.main_panel is None

    # A3. pełny B: pozycje okien — zapis w shutdown, odtworzenie w start
    st_pos = FakeSettings()


    def make_session_pos() -> Session:
        """Fabryka sesji A3: własne fake'y, licznik lokalny per sesja
        (lekcja z A2/runnera: liczniki współdzielone między sesjami
        = IndexError przy drugiej — patrz linia 514)."""
        fakes = [FakeHandle(), FakeHandle()]
        n: list[int] = []
        return Session(pump_factory=lambda p, k:
        n.append(1) or fakes[len(n) - 2])

    session_pos = make_session_pos()
    session_pos._settings = st_pos
    session_pos.start([(None, DEMO), (None, DEMO)])
    session_pos._windows[1].move(111, 222)  # "ręczne" przesunięcie
    session_pos.shutdown_all()
    assert st_pos.d["window_pos"]["pump1"] == [111, 222], st_pos.d

    # odtworzenie: nowa sesja z tym samym settings (świeży licznik!)
    session_pos2 = make_session_pos()
    session_pos2._settings = st_pos
    session_pos2.start([(None, DEMO), (None, DEMO)])
    assert (session_pos2._windows[1].x(),
            session_pos2._windows[1].y()) == (111, 222)

    print("session: OK")