"""Wątek roboczy pompy: kolejka Op + polling + klasyfikacja błędów.

PumpHandle — obiekt widziany przez GUI:
    submit(Op, **kw) -> bool     bezpieczne z GUI-wątku
    sygnały (status/version/error/offline/online) — patrz PumpWorker
    close()                      czysty shutdown pompy (woła Session)

Pętla: komendy z kolejki mają priorytet; pusta kolejka -> POLL co
poll_period. Jeden worker = jedna pompa = jeden wątek.
"""

from __future__ import annotations

import queue
import time

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot

from core.pump.base import Op, PumpStatus
from core.pump.demo import DemoDriver
from core.transport.serial_port import TransportError

class PumpHandle:
    """Rękojmia GUI: wrzuca Op, odbiera sygnały. Nic więcej."""

    def __init__(self, worker: "PumpWorker", thread: QThread):
        self._worker = worker
        self._thread = thread
        self.capabilities = worker.driver.capabilities

        # sygnały przekierowane 1:1 — GUI podpina się pod handle, nie worker
        self.status = worker.status
        self.version = worker.version
        self.error = worker.error
        self.online = worker.online
        self.offline = worker.offline

    def start(self) -> None:
        """Start wątku roboczego. Wołaj PO podpięciu wszystkich slotów:
        _identify emituje version/online JEDNORAZOWO, natychmiast po
        starcie — wcześniejszy start = sygnały w próżnię."""
        self._thread.start()

    def submit(self, op: Op, **kw) -> bool:
        """Wrzuć operację. False = worker już zamknięty."""
        try:
            self._worker._queue.put((op, kw))
            return True
        except Exception:
            return False

    def validate_rate(self, value: float, unit: str) -> str | None:
        """Delegacja do drivera (GUI/UX). Czyta wyłącznie cache drivera
        (bez I/O) — bezpieczne z GUI-wątku pod GIL."""
        return self._worker.driver.validate_rate(value, unit)

    def close(self) -> None:
        """Czysty shutdown — wołać z GUI-wątku (Session).
        Zamyka kolejkę, wątek ORAZ transport (port!) — bez tego
        port zostaje zajęty przez martwy worker (nowa sesja
        dostaje PermissionError na COM)."""
        self._worker._queue.put((None, {}))
        self._thread.quit()
        self._thread.wait(2000)
        # transport: zamknij port (SerialTransport ma close() —
        # nikt go nie wołał, stąd "porty zajęte" po shutdown sesji)
        tr = getattr(self._worker.driver, "transport", None)
        if tr is not None:
            try:
                tr.close()
            except Exception:
                pass


    def status_seq(self) -> int:
        """Aktualny licznik emisji workera (odczyt z GUI-wątku, GIL-atomowy)."""
        return self._worker._seq

    def pending_status(self) -> int:
        """Ops w kolejce workera (niedebrane) — do progu bramki."""
        return self._worker._queue.qsize()

    def max_gap_s(self) -> float:
        """Najgorszy interwał między udanymi wymianami (SAF stats).
        Czytane z GUI-wątku; resetowane przez reset_safety_stats."""
        return self._worker.max_gap_s

    def reset_safety_stats(self) -> None:
        """Zeruj statystykę gapa (przed pomiarem obciążeniowym)."""
        self._worker.max_gap_s = 0.0



class PumpWorker(QObject):
    # statusy i wyniki komend (GUI rysuje z tego)
    status = pyqtSignal(object)                  # PumpStatus
    version = pyqtSignal(str)                    # z query_version()
    error = pyqtSignal(str)                      # tekst błędu komendy
    online = pyqtSignal()                        # pompa odpowiedziała
    offline = pyqtSignal()                       # pompa zamilkła (po N razach)
    closed = pyqtSignal()                        # pętla zakończona

    _OFFLINE_THRESHOLD = 3       # kolejnych cisz -> offline
    _RECONNECT_DELAY = 1.0       # s między próbami w stanie offline

    def __init__(self, driver, poll_period: float = 0.5, parent=None):
        super().__init__(parent)
        self.driver = driver
        self._poll_period = poll_period
        self._queue: queue.Queue = queue.Queue()
        self._running = True
        self._silent = 0            # licznik kolejnych braków odpowiedzi
        self._link_up = False
        self._seq = 0
        # SAFETY: najgorszy interwał między udanymi wymianami —
        # pod WantedSafetyTimer (pomiar empiryczny pod SAF n)
        self._last_ok = time.monotonic()
        self.max_gap_s = 0.0  # czytane z GUI (GIL-atomowy float)


    # ------------------------------------------------------------- pętla

    @pyqtSlot()
    def run(self):
        self._identify()
        while self._running:
            if not self._link_up:
                self._probe()
                continue
            try:
                item = self._queue.get(timeout=self._poll_period)
            except queue.Empty:
                item = (Op.POLL, {})
            if item[0] is None:                       # sygnał zamknięcia
                break
            op, kw = item
            self._dispatch(op, kw)
        self.closed.emit()

    # ------------------------------------------------------- pomocnicze

    def _identify(self):
        """Identyfikacja pompy przy starcie; porażka -> tryb offline."""
        try:
            v = self.driver.query_version()
        except Exception:
            # start bez pompy — wchodzimy w offline i żyjemy (autoreconnect)
            self._link_up = False
            self.offline.emit()
            return

        self._link_up = True
        self._last_ok = time.monotonic()  # SAF: identyfikacja = udana
        self.version.emit(v)
        self.online.emit()

    def _probe(self):
        """Próba odzyskania łączności; wołane w pętli gdy link down."""
        time.sleep(self._RECONNECT_DELAY)
        try:
            v = self.driver.query_version()
        except Exception:
            return
        # SAF-stats: probe ZAMYKA długą ciszę udaną wymianą —
        # interwał, który zamyka, liczy się do max_gap_s (to jest
        # dokładnie najgorszy przypadek pod tuning SAF: offline ->
        # reconnect). Bez tego _last_ok=now resetowałoby zegar i
        # cisza znikała z pomiaru (wykryte testem saf_gap_stats).
        now = time.monotonic()
        self.max_gap_s = max(self.max_gap_s, now - self._last_ok)
        self._link_up = True
        self._last_ok = now
        self._silent = 0
        self.version.emit(v)
        self.online.emit()

    def _dispatch(self, op: Op, kw: dict):
        self._seq += 1  # REZERWACJA przy zdejmowaniu z kolejki
        _seq = self._seq  # (licznik obejmuje op w locie)
        try:

            if op is Op.POLL:
                # cisza policzona w _do_poll — tu NIE wolno wołać
                # _mark_online (zerowałaby licznik histererezy)
                if (st := self._do_poll()) is None:
                    return
            else:
                st = self.driver.execute(op, **kw)

            st.seq = _seq
            # SAFETY: udana wymiana -> statystyka gapa (dla SAF n)
            now = time.monotonic()
            self.max_gap_s = max(self.max_gap_s, now - self._last_ok)
            self._last_ok = now
            self.status.emit(st)
            self._mark_online()

        except TransportError as e:
            self._mark_offline(str(e), try_reopen=True)
        except TimeoutError:
            self._count_silence()      # komenda też może wygasnąć
        except Exception as e:         # PumpCommandError itd. — worker żyje
            self.error.emit(f"{self.driver.capabilities.name}: {e}")

    def _do_poll(self) -> PumpStatus | None:
        st = self.driver.poll()
        if st is None:
            self._count_silence()
            return None
        return st

    def _mark_online(self):
        if not self._link_up:
            self._link_up = True
            self.online.emit()
        self._silent = 0

    def _count_silence(self):
        self._silent += 1
        if self._silent >= self._OFFLINE_THRESHOLD and self._link_up:
            self._link_up = False
            self.offline.emit()

    def _mark_offline(self, msg: str, try_reopen: bool = False):
        was_up = self._link_up
        self._link_up = False
        if was_up:
            self.offline.emit()
            self.error.emit(msg)
        if try_reopen and hasattr(self.driver.transport, "reopen"):
            try:
                self.driver.transport.reopen()
            except TransportError:
                pass                                  # kolejna próba w _probe


def make_pump(port: str | None, model_key: str,
              poll_period: float = 0.5,
              safe_mode: bool = False) -> PumpHandle:
    """Fabryka: (port|None, model) -> handle. Wołana z GUI-wątku.

    safe_mode: protokół komunikacji dla driverów, które go wspierają
    (AL-1000: ramki CRC16 + auto-alarmy + SAF-watchdog). Driver bez
    wsparcia (P11, demo) ignoruje flagę. Wołający (Session) czyta
    toggle z tripumpator.json — fabryka nie rusza plików.

    Zwraca handle z wątkiem NIEURUCHOMIONYM — wołający podpina sloty,
    potem woła handle.start() (inaczej _identify trafia w próżnię).

    Fail-fast (PRZED startem czegokolwiek):
      - realny model bez portu          -> RuntimeError
      - demo z portem                   -> RuntimeError
      - model bez TRANSPORT_CONF        -> RuntimeError
    """
    from core.pump.registry import REGISTRY
    from core.transport.serial_port import SerialTransport

    driver_cls = REGISTRY[model_key]

    if driver_cls is DemoDriver:
        if port is not None:
            raise RuntimeError("Pompa demo nie używa portu COM")
        transport = None
    else:
        if port is None:
            raise RuntimeError(f"{model_key}: model wymaga portu COM")
        conf = driver_cls.TRANSPORT_CONF
        if not conf:
            raise RuntimeError(
                f"{model_key}: brak TRANSPORT_CONF — zdefiniuj "
                f"parametry transportu w driverze modelu")
        transport = SerialTransport(port, **conf)

    driver = driver_cls(transport)
    if safe_mode and hasattr(driver, "safe_mode"):
        driver.safe_mode = True

    worker = PumpWorker(driver, poll_period=poll_period)
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    return PumpHandle(worker, thread)
