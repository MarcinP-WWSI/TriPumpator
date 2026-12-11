"""Runner procedur Programatora: wykonuje kroki bez własnego wątku
wyjąwszy start pomiaru IviumSoft (blokuje ~3 s — osobny wątek).

Projekt: runner żyje w GUI-wątku; jego praca to PumpHandle.submit
(thread-safe) i QTimer. Kroki IviumSoft:
  MEAS_START   -> ivium.start(path) w wątku jednorazowym (GUI nie marznie)
  MEAS_RUNNING -> bramka oceniana tyknieniem 0.5 s (ivium nie wypycha
  MEAS_FINISHED   statusów jak pompy — sami pytamy)

Status kroku (sygnał step_changed) DOTYKANY co 250 ms:
  WAIT          -> "... — zostało X s"      (odliczanie)
  bramka pompy   -> "... — timeout: zostało X s"
  bramka MEAS_*  -> "... — punkty: N | timeout: zostało X s"

Pętle: wskaźnik + stos liczników. Stany: idle -> running ->
finished | stopped. Ivium importowany LENIWIE (SIM czytany przy
imporcie — env musi stać przed pierwszym użyciem w procesie).
"""

from __future__ import annotations

import threading
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.pump.base import Op, PumpStatus, to_ml
from core.pump.worker import PumpHandle
from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd, describe, validate,
)

MAX_TOTAL_STEPS = 100_000    # bezpiecznik na niekończące się pętle
MEAS_TICK_MS = 500           # tyk oceny bramek MEAS
STATUS_TICK_MS = 250         # tyk odliczania/punktów w statusie kroku

MEAS_CONDS = (CondCmd.MEAS_RUNNING, CondCmd.MEAS_FINISHED)

_CMD_TO_OP = {
    ProcCmd.START: (Op.START, {}),
    ProcCmd.STOP: (Op.STOP, {}),
    ProcCmd.PURGE: (Op.PURGE, {}),
    ProcCmd.SET_RATE: (Op.SET_RATE, ("value", "unit")),
    ProcCmd.SET_DIRECTION: (Op.SET_DIRECTION, ("direction",)),
    ProcCmd.SET_TARGET_VOLUME: (Op.SET_TARGET_VOLUME, ("volume", "unit")),
    ProcCmd.SET_TARGET_TIME: (Op.SET_TARGET_TIME, ("seconds",)),
    ProcCmd.SET_DIAMETER: (Op.SET_DIAMETER, ("mm",)),
    ProcCmd.SET_FORCE: (Op.SET_FORCE, ("percent",)),
    ProcCmd.CLEAR_DISPENSED: (Op.CLEAR_DISPENSED, {}),
}


def _ivium():
    """Import ivium_measurement (leniwy — SIM czytany przy imporcie)."""
    from Automation import ivium_measurement
    return ivium_measurement


class ProcedureRunner(QObject):
    step_changed = pyqtSignal(int, int, str)   # (index, total, opis kroku)
    finished = pyqtSignal()
    stopped = pyqtSignal()
    error = pyqtSignal(str)
    meas_started = pyqtSignal(int, int, str)  # z wątku startu pomiaru
    meas_failed = pyqtSignal(str)  # z wątku startu pomiaru
    flow_progress = pyqtSignal(dict)

    def __init__(self, handles: dict[int, PumpHandle], parent=None):
        super().__init__(parent)
        self._handles = dict(handles)       # pid -> handle (snapshot)
        self._steps: list = []
        self._pos = -1                       # indeks bieżącego kroku
        self._loop_stack: list[list] = []    # [start_idx, pozostalo]
        self._running = False
        # WAIT
        self._timer: QTimer | None = None          # single-shot: koniec WAIT
        self._wait_deadline: float | None = None    # monotonic

        self._flow: dict[int, float] = {}  # pid -> mL w procedurze
        self._flow_offset: dict[int, float] = {}  # pid -> mL przed startem

        # bramki
        self._cond: tuple[ConditionStep, float] | None = None
        self._cond_seq0 = 0
        self._cond_timer: QTimer | None = None     # single-shot: timeout bramki
        self._tick_timer: QTimer | None = None     # tyk oceny bramek MEAS
        self.meas_started.connect(self._on_meas_started)
        self.meas_failed.connect(self._on_meas_failed)
        # status kroku (odliczanie / punkty)
        self._status_timer: QTimer | None = None
        # słuchamy statusów WSZYSTKICH pomp (ocena bramek na żywo)
        self._relays: list = []
        for pid, h in self._handles.items():
            relay = _CondRelay(pid, self)
            h.status.connect(relay.on_status)
            self._relays.append(relay)

    # ------------------------------------------------------------- API

    def is_running(self) -> bool:
        return self._running

    def is_waiting(self) -> bool:
        """True gdy procedura wstrzymana na WAIT (timer aktywny)."""
        return self._timer is not None

    def run(self, steps: list) -> bool:
        """Zwaliduj i wykonaj procedurę. False = odrzucono."""
        if self._running:
            self.error.emit("runner już działa")
            return False
        caps = {pid: h.capabilities for pid, h in self._handles.items()}
        errs = validate(steps, caps)
        if errs:
            self.error.emit(";\n".join(errs))
            return False
        self._steps = list(steps)
        self._pos = -1
        self._loop_stack = []
        self._running = True
        self._flow = {pid: 0.0 for pid in self._handles}
        self._flow_offset = {pid: None for pid in self._handles}
        self._advance()
        return True

    def stop(self) -> None:
        """Przerwij bieg: ucieka WAIT/bramkę/status-ticker, nic nie
        wysyła do pomp ani do IviumSoft."""
        if not self._running:
            return
        self._running = False
        self._leave_condition()
        self._stop_wait()
        self._stop_status_ticker()
        self.stopped.emit()

    # ------------------------------------------------------------ silnik

    def _advance(self) -> None:
        """Wykonuj kroki aż do WAIT/bramki/konca."""
        if not self._running:
            return
        guard = 0
        while self._running:
            guard += 1
            if guard > MAX_TOTAL_STEPS:
                self._fail(f"przekroczono limit wykonanych kroków "
                           f"({MAX_TOTAL_STEPS}) — przerywam")
                return
            self._pos += 1
            if self._pos >= len(self._steps):
                self._running = False
                self._stop_status_ticker()
                self.finished.emit()
                return
            step = self._steps[self._pos]
            if isinstance(step, LoopStartStep):
                # [start_idx, remaining, total, current]; current=1:
                # pierwsza iteracja wchodzi ZARAZ po LoopStart
                self._loop_stack.append(
                    [self._pos, step.count, step.count, 1])
                self._emit_progress(step)
                continue
            if isinstance(step, LoopEndStep):
                self._emit_progress(step)
                if not self._loop_stack:
                    self._fail("pętla bez początku")  # fail-safe
                    return
                top = self._loop_stack[-1]
                top[1] -= 1
                if top[1] > 0:
                    top[3] += 1  # wchodzimy w kolejną iterację
                    self._pos = top[0]  # skok za LoopStart
                else:
                    self._loop_stack.pop()
                continue
            if isinstance(step, ConditionStep):
                self._emit_progress(step)
                self._enter_condition(step)
                return                          # _advance z timera/statusu
            # CommandStep
            self._emit_progress(step)
            if step.cmd is ProcCmd.WAIT:
                self._start_wait(float(step.args["seconds"]))
                return                          # _advance z timera
            self._dispatch(step)

    def _dispatch(self, step: CommandStep) -> None:
        if step.cmd is ProcCmd.MEAS_START:
            self._start_measurement(step)
            return
        op, arg_names = _CMD_TO_OP[step.cmd]
        kw = {name: step.args[name] for name in arg_names}
        pids = list(self._handles) if step.pumps is None \
            else [p for p in step.pumps if p in self._handles]
        for pid in pids:
            self._handles[pid].submit(op, **kw)

    def _fail(self, msg: str) -> None:
        """Koniec z błędem (z dowolnego miejsca, także z wątku)."""
        self._running = False
        self._leave_condition()
        self._stop_wait()
        self._stop_status_ticker()
        self.error.emit(msg)
        self.stopped.emit()

    # ----------------------------------------------------------- WAIT

    def _start_wait(self, seconds: float) -> None:
        self._wait_deadline = time.monotonic() + seconds
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_wait_done)
        self._timer.start(int(seconds * 1000))
        self._start_status_ticker()

    def _stop_wait(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        self._wait_deadline = None

    def _on_wait_done(self) -> None:
        self._stop_wait()
        self._stop_status_ticker()
        self._advance()

    # -------------------------------------------------- pomiar IviumSoft

    def _start_measurement(self, step: CommandStep) -> None:
        """MEAS_START: ivium.start() blokuje do ~3 s — wątek jednorazowy.

        Wątek NIE woła metod runnera wprost (race na polach — patrz
        meas_started/meas_failed): emituje sygnały, sloty w GUI-wątku
        robią _fail/step_changed sekwencyjnie z _advance.
        """
        path = step.args.get("file_path", "")

        def worker():
            try:
                iv = _ivium()
            except Exception as e:
                self.meas_failed.emit(
                    f"brak modułu pomiaru (pyvium/IviumSoft): {e}")
                return
            try:
                iv.start(path)
                self.meas_started.emit(
                    self._pos, len(self._steps),
                    f"{describe(step)} — wystartował")
            except Exception as e:
                self.meas_failed.emit(f"pomiar nie wystartował: {e}")

        threading.Thread(target=worker, daemon=True,
                         name="ivium-start").start()

    def _on_meas_started(self, index: int, total: int, text: str) -> None:
        """Slot w GUI-wątku (sygnał queued z wątku startu)."""
        self.step_changed.emit(index, total, text)

    def _on_meas_failed(self, msg: str) -> None:
        """Slot w GUI-wątku — _fail sekwencyjnie z _advance, zero race."""
        self._fail(msg)

    # ------------------------------------------------------- bramki

    def _enter_condition(self, step: ConditionStep) -> None:
        """Otwórz bramkę: timeout zawsze; MEAS_* dodatkowo tyk oceny."""

        self._cond = (step, time.monotonic() + step.timeout_s)
        # PRÓG: odpowiedzi na komendy dispatchowane w TEJ SAMEJ serii
        # _advance (CLEAR/SET_TARGET/START przed bramką) są emitowane
        # przez worker PO zbrojeniu — stary próg (sam licznik) ich nie
        # łapał (wykryte na procedures3). seq jest rezerwowany przy
        # zdejmowaniu z kolejki, więc licznik obejmuje op w locie i
        # próg = licznik + qsize jest DOKŁADNIE "za serią".
        self._cond_seq0 = 0
        if step.pump is not None:
            h = self._handles.get(step.pump)
            if h is not None and hasattr(h, "status_seq") \
                    and hasattr(h, "pending_status"):
                self._cond_seq0 = h.status_seq() + h.pending_status()
        # timeout bramki (ZAWSZE — dla pomp i dla MEAS)
        self._cond_timer = QTimer(self)
        self._cond_timer.setSingleShot(True)
        self._cond_timer.timeout.connect(self._on_cond_timeout)
        self._cond_timer.start(int(step.timeout_s * 1000))

        # tyk oceny — tylko MEAS (pompy oceniają się na statusach)
        if self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer.deleteLater()
            self._tick_timer = None
        if step.cond in MEAS_CONDS:
            self._tick_timer = QTimer(self)
            self._tick_timer.timeout.connect(self._tick)
            self._tick_timer.start(MEAS_TICK_MS)

        self._start_status_ticker()

    def _leave_condition(self) -> None:
        """Zamknij bramkę — sprzątnij wszystkie trzy timery."""
        self._cond = None
        for t in (self._cond_timer, self._tick_timer):
            if t is not None:
                t.stop()
                t.deleteLater()
        self._cond_timer = None
        self._tick_timer = None
        self._stop_status_ticker()

    def _tick(self) -> None:
        """Tyk oceny bramki MEAS (co 0.5 s)."""
        if self._cond is None or not self._running:
            return
        step, _ = self._cond
        try:
            iv = _ivium()
            if step.cond is CondCmd.MEAS_RUNNING:
                met = iv.is_running()
            elif step.cond is CondCmd.MEAS_FINISHED:
                met = iv.is_finished()
            else:
                return
        except Exception:
            return          # chwilowy brak łączności — tyknie za 0.5 s
        if met:
            self._leave_condition()
            self._advance()

    def _on_pump_status(self, pid: int, st: PumpStatus) -> None:
        # "Cykl": akumuluj na KAŻDYM statusie (nie tylko dla bramki)
        if self._running:
            self._accumulate_flow(pid, st)
            self.flow_progress.emit(dict(self._flow))
        if self._cond is None or not self._running:
            return
        step, _ = self._cond
        if step.pump != pid:
            return
        if st.seq is not None and st.seq <= self._cond_seq0:
            return

        if self._cond_met(step, st):
            self._leave_condition()
            self._advance()

    @staticmethod
    def _cond_met(step: ConditionStep, st: PumpStatus) -> bool:
        match step.cond:
            case CondCmd.STOPPED:
                return st.running is False
            case CondCmd.RUNNING:
                return st.running is True
            case CondCmd.ALARM:
                return st.alarm is not None
            case CondCmd.DISPENSED_GE:
                if st.dispensed is None:
                    return False
                target = to_ml(float(step.args["value"]),
                               step.args.get("unit"))
                have = to_ml(st.dispensed, st.dispensed_unit)
                return have >= target
        return False

    def _on_cond_timeout(self) -> None:
        step, _ = self._cond if self._cond else (None, 0.0)
        self._leave_condition()
        if not self._running or step is None:
            return
        if step.on_timeout == "continue":
            self._advance()  # polityka: jedź dalej
        else:
            self._fail(f"warunek '{describe(step)}' niespełniony po "
                       f"{step.timeout_s:g} s")

    # --------------------------------------------- status kroku (ticker)

    def _start_status_ticker(self) -> None:
        self._stop_status_ticker()
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._on_status_tick)
        self._status_timer.start(STATUS_TICK_MS)

    def _stop_status_ticker(self) -> None:
        if self._status_timer is not None:
            self._status_timer.stop()
            self._status_timer.deleteLater()
            self._status_timer = None

    def _on_status_tick(self) -> None:
        """Odśwież status BIEŻĄCEGO kroku (odliczanie / punkty)."""
        if not self._running or self._status_timer is None:
            return
        if not 0 <= self._pos < len(self._steps):
            return
        step = self._steps[self._pos]
        text = self._status_text(step)
        if text is not None:
            self.step_changed.emit(self._pos, len(self._steps), text)

    def _status_text(self, step) -> str | None:
        base = f"{self._loop_prefix()}{describe(step)}"
        if isinstance(step, CommandStep) and step.cmd is ProcCmd.WAIT:
            left = self._left_of(self._wait_deadline)
            return f"{base} — zostało {left:.0f} s"
        if isinstance(step, ConditionStep):
            _, deadline = self._cond if self._cond else (None, None)
            left = self._left_of(deadline)
            if step.cond in MEAS_CONDS:
                pts = None
                try:
                    pts = _ivium().get_point_count()
                except Exception:
                    pass
                pts_s = f"punkty: {pts}" if pts is not None else "punkty: ?"
                return f"{base} — {pts_s} | timeout: zostało {left:.0f} s"
            return f"{base} — timeout: zostało {left:.0f} s"
        return None

    @staticmethod
    def _left_of(deadline: float | None) -> float:
        if deadline is None:
            return 0.0
        return max(0.0, deadline - time.monotonic())

    def _accumulate_flow(self, pid: int, st: PumpStatus) -> None:
        """Cykl [mL]: suma przepływu w procedurze, odporna na CLD.

        Baseline z pierwszego statusu (offset); delta dokłada się do
        _flow. Gdy pompa zeruje licznik (CLD/DIA w procedurze),
        dispensed spada poniżej offsetu — przenosimy baseline (zera
        NIE odejmujemy: 'przelała' liczy tylko w górę).
        """
        if st.dispensed is None or pid not in self._flow:
            return
        ml = to_ml(st.dispensed, st.dispensed_unit)
        off = self._flow_offset.get(pid)
        if off is None:
            self._flow_offset[pid] = ml  # baseline z 1. statusu
            return
        if ml < off:  # zerowanie na pompie
            self._flow_offset[pid] = ml  # nowy baseline
            return
        self._flow[pid] += ml - off
        self._flow_offset[pid] = ml

    def _emit_progress(self, step) -> None:
        """Emit: '[Pętla c/t] <opis>' (prefiks tylko gdy w pętli).

        Numerację 'Krok i/n' skleja Programator z (index, total)
        sygnału — runner jej nie wpycha (wzór UX: [Pętla 3/10]
        Krok 11/20: opis).
        """
        text = f"{self._loop_prefix()}{describe(step)}"
        self.step_changed.emit(self._pos, len(self._steps), text)

    def _loop_prefix(self) -> str:
        """Prefiks bieżącej (wewnętrznej) pętli: '[Pętla c/t] ' albo ''."""
        if not self._loop_stack:
            return ""
        _, _, total, current = self._loop_stack[-1]
        return f"[Pętla {current}/{total}] "


class _CondRelay(QObject):
    """Przekaźnik statusu jednej pompy do runnera (GUI-wątek)."""

    def __init__(self, pid: int, runner: "ProcedureRunner"):
        super().__init__()
        self._pid = pid
        self._runner = runner

    def on_status(self, st: PumpStatus) -> None:
        self._runner._on_pump_status(self._pid, st)