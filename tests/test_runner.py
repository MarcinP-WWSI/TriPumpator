"""Testy ProcedureRunner — przeniesione wprost z __main__ (13+1 scen.).

Każdy test: świeże handlery + świeży runner. wait_for z conftestu
(qapp + processEvents). Ivium (12/12b) w SIM — env przez .env.
"""

from __future__ import annotations

import os

import pytest
from PyQt6.QtCore import pyqtSignal

from core.pump.base import Op, PumpStatus
from core.pump.demo import DemoDriver
from core.proc.runner import ProcedureRunner
from core.proc.steps import (
    CommandStep, CondCmd, ConditionStep, LoopEndStep, LoopStartStep,
    ProcCmd,
)


class FakeHandle:
    """Handle zbierający submity; sygnały jak PumpHandle."""
    from PyQt6.QtCore import QObject, pyqtSignal

    class _S(QObject):
        status = pyqtSignal(object)
        version = pyqtSignal(str)
        error = pyqtSignal(str)
        online = pyqtSignal()
        offline = pyqtSignal()

    def __init__(self, caps):
        self._s = FakeHandle._S()
        self.capabilities = caps
        self.ops: list = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._s, name)

    def submit(self, op, **kw):
        self.ops.append((op, kw))
        return True

    def validate_rate(self, v, u):
        return None


@pytest.fixture
def handles():
    demo = DemoDriver.capabilities
    return {1: FakeHandle(demo), 2: FakeHandle(demo)}


class RunnerHarness:
    """Runner + słuchacze per test (zero dzielenia stanu)."""

    def __init__(self, handles):
        self.handles = handles
        self.r = ProcedureRunner(handles)
        self.seen: list = []
        self.finished: list = []
        self.errors: list = []
        self.stopped: list = []
        self.r.step_changed.connect(
            lambda i, t, s: self.seen.append((i, s)))
        self.r.finished.connect(lambda: self.finished.append(True))
        self.r.error.connect(self.errors.append)
        self.r.stopped.connect(lambda: self.stopped.append(True))


@pytest.fixture
def hh(handles):
    return RunnerHarness(handles)


def test_start_wait_stop(hh, wait_for):
    """1/1a/1b: START -> WAIT 1 s -> STOP; kolejność kroków + odliczanie."""
    h1, h2 = hh.handles[1], hh.handles[2]
    proc = [
        CommandStep(ProcCmd.START, None),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 1.0}),
        CommandStep(ProcCmd.STOP, (1,)),
    ]
    assert hh.r.run(proc)
    assert h1.ops[-1] == (Op.START, {}) and h2.ops[-1] == (Op.START, {})
    assert hh.r.is_running() and hh.r.is_waiting()
    assert wait_for(lambda: hh.finished == [True])
    assert h1.ops[-1] == (Op.STOP, {})
    assert h2.ops[-1] == (Op.START, {})
    assert hh.seen[0][1] == "Start pomp [wszystkie]"
    first_seen = []
    for i, s in hh.seen:
        if i not in first_seen:
            first_seen.append(i)
    assert first_seen == [0, 1, 2], f"kolejność: {hh.seen}"
    waits = [s for i, s in hh.seen if "zostało" in s]
    assert waits, f"brak odliczania w {hh.seen}"


def test_loop_x2(hh, wait_for):
    """2. Pętla ×2: CLEAR, [START, STOP]×2, PURGE."""
    h1 = hh.handles[1]
    proc2 = [
        CommandStep(ProcCmd.CLEAR_DISPENSED, None),
        LoopStartStep(2),
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        CommandStep(ProcCmd.STOP, (1,)),
        LoopEndStep(),
        CommandStep(ProcCmd.PURGE, (1,)),
    ]
    assert hh.r.run(proc2)
    assert wait_for(lambda: hh.finished == [True])
    starts = [op for op, _ in h1.ops if op is Op.START]
    assert len(starts) == 2
    purges = [op for op, _ in h1.ops if op is Op.PURGE]
    assert len(purges) == 1
    seq = [op for op, _ in h1.ops if op is not Op.STOP]
    assert seq == [Op.CLEAR_DISPENSED, Op.START, Op.START, Op.PURGE]


def test_nested_loops(hh, wait_for):
    """3. Zagnieżdżone ×2/×2: START×2, STOP×2, WAIT×4."""
    h1 = hh.handles[1]
    proc3 = [
        LoopStartStep(2),
        CommandStep(ProcCmd.START, (1,)),
        LoopStartStep(2),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        LoopEndStep(),
        CommandStep(ProcCmd.STOP, (1,)),
        LoopEndStep(),
    ]
    assert hh.r.run(proc3)
    assert wait_for(lambda: hh.finished == [True])
    starts = [op for op, _ in h1.ops if op is Op.START]
    stops = [op for op, _ in h1.ops if op is Op.STOP]
    waits = [s for i, s in hh.seen if "Czekaj" in s]
    assert len(starts) == 2 and len(stops) == 2
    assert len(waits) == 4


def test_stop_during_wait(handles, wait_for):
    """4. Stop w trakcie WAIT: przerwane, brak finish."""
    fin, stopped = [], []
    r2 = ProcedureRunner(handles)
    r2.finished.connect(lambda: fin.append(True))
    r2.stopped.connect(lambda: stopped.append(True))
    r2.error.connect(lambda e: None)
    assert r2.run([
        CommandStep(ProcCmd.START, None),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 5.0}),
        CommandStep(ProcCmd.STOP, None),
    ])
    assert r2.is_running() and r2.is_waiting()
    r2.stop()
    assert stopped == [True] and fin == []
    assert not r2.is_running() and not r2.is_waiting()


def test_run_after_stop_validation_empty(handles, wait_for):
    """5. Run po stopie; błąd walidacji; pusta -> finish."""
    fin, errors = [], []
    r2 = ProcedureRunner(handles)
    r2.finished.connect(lambda: fin.append(True))
    r2.error.connect(errors.append)
    r2.stopped.connect(lambda: None)
    assert r2.run([CommandStep(ProcCmd.START, (1,))])
    assert wait_for(lambda: fin == [True])
    handles[1].ops.clear()
    n0 = len(errors)
    assert not r2.run(
        [CommandStep(ProcCmd.SET_RATE, (1,), {"value": 1})])  # brak unit
    assert len(errors) > n0
    fin.clear()
    assert r2.run([])
    assert wait_for(lambda: fin == [True])


def test_wait_at_min_bound(handles, wait_for):
    """6. WAIT na granicy MIN_WAIT_S (krótki, bez asercji odliczania)."""
    fin = []
    r2 = ProcedureRunner(handles)
    r2.finished.connect(lambda: fin.append(True))
    r2.error.connect(lambda e: None)
    r2.stopped.connect(lambda: None)
    assert r2.run([
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        CommandStep(ProcCmd.STOP, (1,)),
    ])
    assert wait_for(lambda: fin == [True])


def test_stopped_gate_with_countdown(hh, wait_for):
    """7. Bramka STOPPED + odliczanie timeoutu w statusie."""
    h1, h2 = hh.handles[1], hh.handles[2]
    proc4 = [
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=5.0),
        CommandStep(ProcCmd.START, (2,)),
    ]
    assert hh.r.run(proc4)
    assert hh.r.is_running() and not hh.r.is_waiting()
    h1._s.status.emit(PumpStatus(running=True))
    assert wait_for(
        lambda: any("timeout: zostało" in s for _, s in hh.seen),
        timeout=2.0), "brak ticków odliczania timeoutu"
    h1._s.status.emit(PumpStatus(running=False))
    assert wait_for(lambda: hh.finished == [True])
    assert h2.ops[-1] == (Op.START, {})


def test_gate_timeout_error(handles, wait_for):
    """8. Timeout error: bramka nie spełniona -> error+stop."""
    fin, stopped, errors = [], [], []
    r4 = ProcedureRunner(handles)
    r4.finished.connect(lambda: fin.append(True))
    r4.stopped.connect(lambda: stopped.append(True))
    r4.error.connect(errors.append)
    assert r4.run([
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=0.2),
    ])
    assert wait_for(lambda: stopped == [True])
    assert any("niespełniony" in e for e in errors)
    assert fin == []


def test_gate_timeout_continue(handles, wait_for):
    """9. Timeout continue: polityka jedzie dalej."""
    fin, errors = [], []
    r5 = ProcedureRunner(handles)
    r5.finished.connect(lambda: fin.append(True))
    r5.error.connect(errors.append)
    r5.stopped.connect(lambda: None)
    assert r5.run([
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=0.2,
                     on_timeout="continue"),
        CommandStep(ProcCmd.STOP, (2,)),
    ])
    assert wait_for(lambda: fin == [True])
    assert handles[2].ops[-1] == (Op.STOP, {})


def test_dispensed_gate(handles, wait_for):
    """10. DISPENSED_GE: fizyczna wartość zwalnia bramkę."""
    h2 = handles[2]
    fin = []
    r6 = ProcedureRunner(handles)
    r6.finished.connect(lambda: fin.append(True))
    r6.error.connect(lambda e: None)
    r6.stopped.connect(lambda: None)
    assert r6.run([
        CommandStep(ProcCmd.START, (2,)),
        ConditionStep(CondCmd.DISPENSED_GE, 2,
                      {"value": 1.0, "unit": "mL"}, timeout_s=5.0),
    ])
    h2._s.status.emit(PumpStatus(running=True, dispensed=0.5,
                                 dispensed_unit="mL"))
    assert r6.is_running()
    h2._s.status.emit(PumpStatus(running=True, dispensed=1500.0,
                                 dispensed_unit="µL"))
    assert wait_for(lambda: fin == [True])


def test_foreign_pump_does_not_release(handles):
    """11. Bramka obcej pompy nie zwalnia (pid mismatch)."""
    fin = []
    r7 = ProcedureRunner(handles)
    r7.finished.connect(lambda: fin.append(True))
    r7.error.connect(lambda e: None)
    r7.stopped.connect(lambda: None)
    assert r7.run([
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=30.0),
    ])
    handles[2]._s.status.emit(PumpStatus(running=False))  # pompa 2 — nie ta
    assert r7.is_running()
    r7.stop()
    assert not r7.is_running()

@pytest.fixture
def imf_file(tmp_path):
    """Plik .imf dla MEAS_START (fake nie czyta treści)."""
    f = tmp_path / "runner_test.imf"
    f.write_text("fake imf", "utf-8")
    return f


def test_meas_start_and_gates(hh, wait_for, imf_file):
    """12. MEAS_START (wątek) + bramki MEAS_* + punkty w statusie."""
    from Automation import ivium_measurement as iv
    h1 = hh.handles[1]

    # timing-i TESTOWE na instancji — nie env (fake czyta env raz, przy
    # imporcie; test ma być deterministyczny niezależnie od .env):
    # STARTUP 0.6 => bramka RUNNING wisi > 1 tyk (punkty widoczne);
    # PREPHASE 0.4 + DURATION 1.2 => pomiar konczy sie ~2.2 s < timeout
    # bramki FINISHED (10 s) => procedura DOJEDZIE do finished.
    iv.sim.startup_delay = 0.6
    iv.sim.prephase_s = 0.4
    iv.sim.duration_s = 1.2
    iv.sim.total_points = 40
    iv.sim.fail_mode = ""
    iv.sim.reset()
    iv.shutdown(abort=False)

    proc_m = [
        CommandStep(ProcCmd.MEAS_START, None,
                    {"file_path": str(imf_file)}),
        ConditionStep(CondCmd.MEAS_RUNNING, None, timeout_s=5.0),
        ConditionStep(CondCmd.MEAS_FINISHED, None, timeout_s=10.0),
        CommandStep(ProcCmd.START, (1,)),
    ]
    assert hh.r.run(proc_m)
    assert wait_for(lambda: hh.finished == [True], timeout=15.0)
    assert ("start_method",
            str(imf_file).replace("\\", "/")) in iv.sim.calls
    assert h1.ops[-1] == (Op.START, {})
    pts_states = [s for i, s in hh.seen if "punkty:" in s]
    assert pts_states, f"brak 'punkty:' w statusach: {hh.seen}"
    assert any("wystartował" in s for i, s in hh.seen)
    assert not hh.r.is_running()
    iv.shutdown(abort=False)


def test_meas_start_fail_stops_procedure(hh, wait_for, imf_file):
    """12b. Start pomiaru pada -> _fail z wątku; bramka powstrzymuje finish."""
    from Automation import ivium_measurement as iv
    iv.sim.fail_mode = "start"
    iv.sim.reset()
    h1 = hh.handles[1]
    assert hh.r.run([
        CommandStep(ProcCmd.MEAS_START, None,
                    {"file_path": str(imf_file)}),
        ConditionStep(CondCmd.MEAS_RUNNING, None, timeout_s=5.0),
        CommandStep(ProcCmd.START, (1,)),
    ])
    assert wait_for(lambda: hh.stopped == [True], timeout=5.0)
    assert any("pomiar nie wystartował" in e for e in hh.errors)
    assert hh.finished == []          # bramka powstrzymała finish
    assert not hh.r.is_running()
    iv.sim.fail_mode = ""
    iv.shutdown(abort=False)


def test_gate_seq_threshold(wait_for):
    """13. Odpowiedzi na komendy serii zbrojenia (seq == próg) są
    odfiltrowane; dopiero poll za serią (seq > próg) ma głos."""
    import queue as _queue

    demo = DemoDriver.capabilities

    class SeqFake(FakeHandle):
        def __init__(self, caps):
            super().__init__(caps)
            self._seq = 0
            self._q = _queue.Queue()

        def status_seq(self):
            return self._seq

        def pending_status(self):
            return self._q.qsize()

        def submit(self, op, **kw):
            self.ops.append((op, kw))
            self._q.put((op, kw))
            return True

    hs = SeqFake(demo)
    hs._seq = 3                    # historia: 3 polle sprzed procedury
    fin = []
    r10 = ProcedureRunner({1: hs})
    r10.finished.connect(lambda: fin.append(True))
    r10.error.connect(lambda e: None)
    r10.stopped.connect(lambda: None)
    assert r10.run([
        CommandStep(ProcCmd.START, (1,)),       # seria = 1 komenda
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=10.0),
    ])
    # zbrojenie: próg = 3 (licznik) + 1 (kolejka) = 4
    stale = PumpStatus(running=False)
    stale.seq = 4                  # odpowiedź serii == próg
    hs._s.status.emit(stale)
    assert r10.is_running(), "odpowiedź serii spełniła bramkę!"
    for run_, seq in ((True, 5), (False, 6)):
        st13 = PumpStatus(running=run_)
        st13.seq = seq
        hs._s.status.emit(st13)
    assert wait_for(lambda: fin == [True])

def test_loop_counter_in_status(handles, wait_for):
    """Licznik pętli w statusie kroku: [pętla c/t] wg ustalenia UX #2."""
    seen, fin = [], []
    r = ProcedureRunner(handles)
    r.step_changed.connect(lambda i, t, s: seen.append((i, s)))
    r.finished.connect(lambda: fin.append(True))
    r.error.connect(lambda e: None)
    r.stopped.connect(lambda: None)
    proc = [
        LoopStartStep(3),
        CommandStep(ProcCmd.START, (1,)),
        CommandStep(ProcCmd.WAIT, None, {"seconds": 0.1}),
        LoopEndStep(),
    ]
    assert r.run(proc)
    assert wait_for(lambda: fin == [True])
    starts = [s for _, s in seen
              if "Start pomp" in s and "[Pętla" in s]
    assert len(starts) == 3
    assert any("[Pętla 1/3]" in s for s in starts)
    assert any("[Pętla 2/3]" in s for s in starts)
    assert any("[Pętla 3/3]" in s for s in starts)

    ends = [s for _, s in seen if "KONIEC PĘTLI" in s]
    assert len(ends) == 3
    assert "[Pętla 1/3]" in ends[0]
    assert "[Pętla 2/3]" in ends[1]
    assert "[Pętla 3/3]" in ends[2]

    loop_starts = [s for _, s in seen if "PĘTLA ×3" in s]
    assert loop_starts and "[Pętla 1/3]" in loop_starts[0]


def test_flow_accumulates_despite_clear(handles, wait_for):
    """Cykl [mL]: akumulacja odporna na CLD (baseline przenoszony)."""
    flow_snap: list = []
    fin: list = []
    r = ProcedureRunner(handles)
    r.flow_progress.connect(lambda f: flow_snap.append(dict(f)))
    r.finished.connect(lambda: fin.append(True))
    r.error.connect(lambda e: None)
    r.stopped.connect(lambda: None)
    h1 = handles[1]
    proc = [
        CommandStep(ProcCmd.START, (1,)),
        ConditionStep(CondCmd.STOPPED, 1, timeout_s=5.0),
    ]
    assert r.run(proc)
    # symulacja: pompa przelewała 2.5 mL, potem CLD (spadek do 0)
    h1._s.status.emit(PumpStatus(running=True, dispensed=1.0,
                                 dispensed_unit="mL"))
    h1._s.status.emit(PumpStatus(running=True, dispensed=2.5,
                                 dispensed_unit="mL"))
    h1._s.status.emit(PumpStatus(running=False, dispensed=0.0,
                                 dispensed_unit="mL"))  # CLD na pompie
    # CLD nie odejmuje: flow trzyma 1.5 (1.0->2.5 = +1.5)
    assert wait_for(lambda: flow_snap
                    and abs(flow_snap[-1][1] - 1.5) < 1e-6), \
        flow_snap[-3:] if len(flow_snap) >= 3 else flow_snap
    # stop przez bramkę (nie error)
    assert wait_for(lambda: fin == [True])