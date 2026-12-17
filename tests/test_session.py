"""Session tests — ported from __main__ (A/A2/A3/B/safety).

make_* factories with local state (lessons A3/runner).
"""

from __future__ import annotations

import pytest

from core.pump.base import Op, PumpCapabilities, PumpStatus
from core.session import Session

AL = "wpi-al1000"
DEMO = "demo"


@pytest.fixture
def fake_handle_cls():
    from PyQt6.QtCore import QObject, pyqtSignal

    class FakeHandle(QObject):
        status = pyqtSignal(object)
        version = pyqtSignal(str)
        error = pyqtSignal(str)
        online = pyqtSignal()
        offline = pyqtSignal()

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

    return FakeHandle


def make_session(fake_handle_cls):
    """Factory: fresh fakes + a local counter (lesson A3)."""
    fakes = [fake_handle_cls(), fake_handle_cls()]
    made: list = []
    return Session(pump_factory=lambda p, k, **kw:
                   made.append((p, k)) or fakes[len(made) - 1]), fakes


def test_routing(fake_handle_cls):
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    t = session.main_panel.table
    assert t.rowCount() == 2 and t.item(0, 1).text() == "Fake"
    fakes[0].status.emit(PumpStatus(running=True, rate=100.0,
                                    rate_unit="mL/h"))
    assert t.item(0, 3).text() == "running"
    fakes[1].online.emit()
    assert t.item(1, 2).text() == "ONLINE"
    fakes[0].version.emit("V-TEST")
    assert session._windows[1].version_label.text() == "V-TEST"


def test_global_buttons(fake_handle_cls):
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    session.main_panel.start_all_btn.click()
    assert fakes[0].ops[-1] == (Op.START, {}) \
        and fakes[1].ops[-1] == (Op.START, {})
    session.main_panel.stop_all_btn.click()
    assert fakes[1].ops[-1] == (Op.STOP, {})


def test_pump_error_stops_all(fake_handle_cls):
    """T2: a pump error => STOP all + safety_alert."""
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    alerts: list = []
    session.safety_alert.connect(alerts.append)
    fakes[0].error.emit("test: command rejected")
    assert fakes[0].ops[-1] == (Op.STOP, {})
    assert fakes[1].ops[-1] == (Op.STOP, {})
    assert any("Pump 1 failure" in a for a in alerts)


def test_safety_fault_stops_all(fake_handle_cls):
    """T-safety: a fault in a status => stop + SAFETY in the
    alert."""
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    alerts: list = []
    session.safety_alert.connect(alerts.append)
    fakes[0].status.emit(PumpStatus(running=False, safety_fault=True))
    assert any("SAFETY" in a for a in alerts)
    assert fakes[0].ops[-1] == (Op.STOP, {})


def test_remove_pump_stops_first(fake_handle_cls):
    """T3: remove => STOP before close."""
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    n = len(fakes[0].ops)
    session._windows[1].close()
    assert fakes[0].ops[n:] == [(Op.STOP, {})]
    assert fakes[0].closed and 1 not in session._pumps


def test_shutdown_all(fake_handle_cls):
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    got_end: list = []
    session.session_ended.connect(lambda: got_end.append(True))
    session.shutdown_all()
    assert fakes[1].closed and got_end == [True]
    assert session._pumps == {}
    session.shutdown_all()          # idempotent
    assert got_end == [True]


def test_saf_no_submit_for_demo(fake_handle_cls, fake_settings_cls):
    """T4: demo has no safety_timeout -> no SET_SAFETY_TIMEOUT."""
    fakes = [fake_handle_cls(), fake_handle_cls()]
    n: list = []
    st = fake_settings_cls()
    st.d["safety_timer"] = 7
    session = Session(pump_factory=lambda p, k, **kw:
                      n.append(1) or fakes[len(n) - 2])
    session._settings = st
    session.start([(None, DEMO), (None, DEMO)])
    assert all(op != Op.SET_SAFETY_TIMEOUT
               for op, _ in fakes[0].ops)


def test_safety_alert_banner(fake_handle_cls, fake_settings_cls):
    """T4->GUI: safety_alert -> the panel banner."""
    fakes = [fake_handle_cls(), fake_handle_cls()]
    n: list = []
    st = fake_settings_cls()
    session = Session(pump_factory=lambda p, k, **kw:
                      n.append(1) or fakes[len(n) - 2])
    session._settings = st
    session.start([(None, DEMO), (None, DEMO)])
    fakes[0].status.emit(PumpStatus(running=False, safety_fault=True))
    banner = session.main_panel.safety_banner.text()
    assert "SAFETY" in banner


def test_clear_failure_after_error(fake_handle_cls):
    """✓ Continue: the banner shows on failure; clear_failure takes
    it down and resets the guard."""
    session, fakes = make_session(fake_handle_cls)
    session.start([("COM3", AL), (None, DEMO)])
    fakes[0].error.emit("boom")
    panel = session.main_panel
    assert panel.safety_banner.isVisibleTo(panel)
    assert panel.clear_failure_btn.isVisibleTo(panel)
    session.clear_failure()
    assert session._handling_failure is False
    assert not panel.safety_banner.isVisibleTo(panel)
    assert not panel.clear_failure_btn.isVisibleTo(panel)


def test_window_positions(fake_handle_cls, fake_settings_cls, qapp):
    """Window geometries: saved in shutdown (saveGeometry, base64),
    restored in start (restoreGeometry)."""
    st = fake_settings_cls()

    def make():
        fakes = [fake_handle_cls(), fake_handle_cls()]
        n: list = []
        s = Session(pump_factory=lambda p, k, **kw:
                    n.append(1) or fakes[len(n) - 2])
        s._settings = st
        return s

    s1 = make()
    s1.start([(None, DEMO), (None, DEMO)])
    s1._windows[1].move(111, 222)
    s1.shutdown_all()
    # saved in the NEW channel: pump1_geometry (base64)
    assert "pump1_geometry" in st.d, st.d.keys()
    assert "main_geometry" in st.d
    assert isinstance(st.d["pump1_geometry"], str)

    # restore: a new session reads the same channel
    s2 = make()
    s2.start([(None, DEMO), (None, DEMO)])
    from PyQt6.QtCore import QByteArray
    geo = QByteArray.fromBase64(
        st.d["pump1_geometry"].encode("ascii"))
    assert s2._windows[1].restoreGeometry(geo) is True


def test_programator_singleton(fake_handle_cls):
    """A2: one instance per session."""
    session, _ = make_session(fake_handle_cls)
    session.start([(None, DEMO), (None, DEMO)])
    session.main_panel.open_programator.emit()
    pw1 = session._programator
    session.main_panel.open_programator.emit()
    assert session._programator is pw1


def test_integration_real_threads(wait_for):
    """B: the real make_pump (demo) — ONLINE/versions/statuses/stop."""
    from core.proc.steps import CommandStep, ProcCmd

    session2 = Session()
    session2.start([(None, DEMO), (None, DEMO)])
    t2 = session2.main_panel.table

    assert wait_for(lambda: t2.item(0, 2).text() == "ONLINE"
                    and t2.item(1, 2).text() == "ONLINE"), "no ONLINE"
    assert wait_for(lambda: session2._windows[1].version_label.text()
                    == "DEMO-1.0"), "no version"
    assert wait_for(lambda: t2.item(0, 3).text() != "—"), "no status"

    session2.main_panel.start_all_btn.click()
    assert wait_for(lambda: t2.item(0, 3).text() == "running"
                    and t2.item(1, 3).text() == "running"), \
        "not running"

    # T1 via the GUI: procedure end => pumps stopped
    session2.main_panel.open_programator.emit()
    prog = session2._programator
    prog._steps = [CommandStep(ProcCmd.START, (1,))]
    prog._on_run()
    assert wait_for(
        lambda: prog.status_label.text() == "finished")
    assert wait_for(lambda: t2.item(0, 3).text() == "stopped"
                    and t2.item(1, 3).text() == "stopped"), \
        "procedure end did not stop the pumps"

    session2.shutdown_all()
    assert session2._pumps == {} and session2.main_panel is None


def test_saf_disabled_until_safe_protocol(fake_handle_cls,
                                          fake_settings_cls):
    """SAF WITHDRAWN (found on hardware): SAF>0 enables Safe Mode
    (CRC) — the Basic parser dies. Until protocol_al1000_safe is
    wired end-to-end: nothing SAF-related, neither at app start nor
    at start_all."""
    from core.pump.base import PumpCapabilities

    class SafFakeHandle(fake_handle_cls):
        capabilities = PumpCapabilities(name="SAF-pump",
                                        safety_timeout=True)

    fakes = [SafFakeHandle(), SafFakeHandle()]
    n: list = []
    s = Session(pump_factory=lambda p, k, **kw:
                n.append(1) or fakes[len(n) - 2])
    st = fake_settings_cls()
    st.d["safety_timer"] = 12
    s._settings = st

    s.start([(None, DEMO), (None, DEMO)])
    s.start_all()

    for fh in fakes:
        ops = [op for op, _ in fh.ops]
        assert Op.SET_SAFETY_TIMEOUT not in ops, \
            f"SAF withdrawn — must not go at start nor at " \
            f"start_all: {fh.ops}"
        assert Op.START in ops


def test_poll_period_passed_to_factory(fake_handle_cls,
                                        fake_settings_cls):
    """poll_period read from settings and passed to the factory."""
    st = fake_settings_cls()
    st.d["poll_period"] = 0.2
    kw_seen: list = []
    fakes = iter([fake_handle_cls(), fake_handle_cls()])
    session = Session(pump_factory=lambda p, k, **kw:
                      kw_seen.append(kw) or next(fakes))
    session._settings = st
    session.start([(None, DEMO), (None, DEMO)])
    assert len(kw_seen) == 2
    assert all(kw.get("poll_period") == 0.2 for kw in kw_seen)


def test_collapse_survives_shutdown(fake_handle_cls,
                                    fake_settings_cls, qapp):
    """STALE-DICT regression: the collapse toggle must NOT vanish
    when geometries are saved in shutdown (one settings instance)."""
    st = fake_settings_cls()
    made: list = []

    def make():
        fakes = [fake_handle_cls(), fake_handle_cls()]
        s = Session(pump_factory=lambda p, k, **kw:
                    made.append(1) or fakes[len(made) - 1])
        s._settings = st
        return s

    s = make()
    s.start([(None, DEMO), (None, DEMO)])
    s._windows[1].collapse_btn.setChecked(True)
    assert st.d["pump1_settings_collapsed"] is True
    s.shutdown_all()                       # geometries via THE SAME st
    assert st.d["pump1_settings_collapsed"] is True

def test_camera_service_passed_to_programator(
        fake_handle_cls, fake_settings_cls, qapp):
    """Session hands its camera_provider to the Programator runner
    (app-scoped; Session neither creates nor stops it). The runner
    CONTRACT: the provider resolves to an object with the four
    signals + the run methods."""
    from PyQt6.QtCore import QObject, pyqtSignal

    class CamStub(QObject):
        photo_saved = pyqtSignal(object)
        capture_failed = pyqtSignal(str)
        camera_opened = pyqtSignal(int, int, int)
        error_occurred = pyqtSignal(str)

    cam = CamStub()
    fakes = [fake_handle_cls(), fake_handle_cls()]
    n: list = []
    s = Session(pump_factory=lambda p, k, **kw:
                n.append(1) or fakes[len(n) - 1],
                camera_provider=lambda i: cam)
    s._settings = fake_settings_cls()
    s.start([(None, DEMO), (None, DEMO)])
    s.main_panel.open_programator.emit()
    assert s._programator._runner._camera_provider(0) is cam
    s.shutdown_all()

def test_programator_shares_session_settings(
        fake_handle_cls, fake_settings_cls, qapp):
    """The Programator writes preview geometries through Session's
    settings instance — ONE dict for the whole session. A second
    instance would atomically wipe Session's fresh geometries on
    prog close (the 'geometry sometimes doesn't stick' bug — the
    collapse-toggle stale-dict lesson)."""
    st = fake_settings_cls()
    fakes = [fake_handle_cls(), fake_handle_cls()]
    n: list = []
    s = Session(pump_factory=lambda p, k, **kw:
                n.append(1) or fakes[len(n) - 1])
    s._settings = st
    s.start([(None, DEMO), (None, DEMO)])
    s.main_panel.open_programator.emit()
    assert s._programator._cam_settings is st
    s.shutdown_all()