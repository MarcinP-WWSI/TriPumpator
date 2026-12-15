"""PumpWindow tests (Designer .ui) — ported from __main__.

Modular class factories + fresh windows per test. shown() calls
showEvent (size measurement + restore) — windows without show have
_size_* = None."""

from __future__ import annotations

import pytest

from PyQt6.QtCore import Qt, pyqtSignal

from core.pump.base import Op, PumpCapabilities, PumpStatus
from core.pump.demo import DemoDriver
from ui.device_window import PumpWindow


class FakeHandle:
    """A handle without a thread: same signals, submit to a
    list."""
    from PyQt6.QtCore import QObject, pyqtSignal

    class _Sigs(QObject):
        status = pyqtSignal(object)
        version = pyqtSignal(str)
        error = pyqtSignal(str)
        online = pyqtSignal()
        offline = pyqtSignal()

    def __init__(self, caps):
        self._s = FakeHandle._Sigs()
        self.capabilities = caps
        self.ops: list = []
        self.validate_result: str | None = None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._s, name)

    def submit(self, op, **kw):
        self.ops.append((op, kw))
        return True

    def validate_rate(self, value, unit):
        return self.validate_result


@pytest.fixture
def shown(qapp):
    """show + event delivery (showEvent measures the sizes)."""
    def _shown(win):
        win.show()
        qapp.processEvents()
    return _shown


@pytest.fixture
def w(qapp, shown):
    """A pump window on demo caps (the full model)."""
    h = FakeHandle(DemoDriver.capabilities)
    win = PumpWindow(1, h, confirm_purge=lambda: True,
                     settings=_fresh_settings_cls()())
    shown(win)
    return win, h


def _fresh_settings_cls():
    class FakeSt:
        def __init__(self):
            self.d = {}
        def value(self, k, default=None):
            return self.d.get(k, default)
        def setValue(self, k, v):
            self.d[k] = v
    return FakeSt


def _mode_texts(win):
    return [win.target_mode.itemText(i)
            for i in range(win.target_mode.count())]


def _set_mode(win, mode: str) -> None:
    """Switch the target mode via item DATA (translation-proof,
    like the window itself does)."""
    win.target_mode.setCurrentIndex(win.target_mode.findData(mode))


def test_structure(w):
    """1. Structure: combos filled, sizes measured."""
    win, h = w
    assert win.dir_combo is not None and win.purge_btn is not None
    assert win.force_spin is not None and win.force_cur is not None
    assert win.target_mode is not None and win.target_spin is not None
    assert _mode_texts(win) == ["Continuous", "Volume", "Time"]
    assert not win.target_spin.isEnabled()      # default mode: Continuous
    assert win._size_expanded is not None \
        and win._size_collapsed is not None
    assert win._size_collapsed < win._size_expanded
    # Tool window (option B): no taskbar entry.
    # NOTE: deliberately WITHOUT WindowStaysOnTopHint — option B is
    # Tool only; StaysOnTop was a rejected proposal at the z-order
    # stage.
    assert bool(win.windowFlags() & Qt.WindowType.Tool)


def test_start_stop(w):
    """2."""
    win, h = w
    win.start_btn.click()
    assert h.ops[-1] == (Op.START, {})
    win.stop_btn.click()
    assert h.ops[-1] == (Op.STOP, {})


def test_rate_validation(w):
    """3. Rate + validation from the handle."""
    win, h = w
    win.rate_spin.setValue(250.0)
    win.set_rate_btn.click()
    assert h.ops[-1] == (Op.SET_RATE,
                         {"value": 250.0, "unit": "mL/h"})
    n = len(h.ops)
    h.validate_result = "too big"
    win.set_rate_btn.click()
    assert len(h.ops) == n and "too big" in win.error_label.text()
    h.validate_result = None


def test_status_full(w):
    """4 + 4b. Status: current values; mode untouched; blocks."""
    win, h = w
    h.status.emit(PumpStatus(
        running=True, direction="INF", rate=120.0, rate_unit="mL/h",
        target_volume=0.5, target_volume_unit="mL",
        diameter=14.43, dispensed=1.25, dispensed_unit="mL"))
    assert win.rate_cur.text() == "120 mL/h"
    assert win.target_cur.text() == "0.5 mL"
    assert win.target_mode.currentData() == "Continuous"  # input untouched
    assert win.dia_cur.text() == "Ø14.43 mm"
    assert win.disp_label.text() == "1.250 mL"
    assert not win.start_btn.isEnabled() and win.stop_btn.isEnabled()

    # 4b: a run blocks the contextual parameters
    assert not win.dia_spin.isEnabled()
    assert not win.set_dia_btn.isEnabled()
    assert not win.force_spin.isEnabled()
    assert not win.set_force_btn.isEnabled()
    assert not win.set_target_btn.isEnabled()
    assert not win.target_spin.isEnabled()
    _set_mode(win, "Volume")
    assert not win.target_spin.isEnabled()
    h.status.emit(PumpStatus(running=False))
    assert win.dia_spin.isEnabled() and win.set_dia_btn.isEnabled()
    assert win.force_spin.isEnabled()
    assert win.set_force_btn.isEnabled()
    assert win.target_spin.isEnabled()
    assert win.set_target_btn.isEnabled()


def test_alarm_banner_reserved(w):
    """5. Alarm: the row reserved, text/style change."""
    win, h = w
    h.status.emit(PumpStatus(running=False, alarm="S"))
    assert "ALARM" in win.alarm_banner.text()
    h.status.emit(PumpStatus(running=False))
    assert win.alarm_banner.text() == " "
    assert win.alarm_banner.isVisibleTo(win)


def test_direction(w):
    """6. Direction: a click -> submit; sync -> silence."""
    win, h = w
    win.dir_combo.setCurrentText("WDR")
    assert h.ops[-1] == (Op.SET_DIRECTION, {"direction": "WDR"})
    n = len(h.ops)
    h.status.emit(PumpStatus(running=True, direction="WDR"))
    assert len(h.ops) == n
    h.status.emit(PumpStatus(running=False))


def test_purge_confirm(w):
    """7."""
    win, h = w
    win.purge_btn.click()
    assert h.ops[-1] == (Op.PURGE, {})
    n = len(h.ops)
    win._confirm_purge = lambda: False
    win.purge_btn.click()
    assert len(h.ops) == n


def test_target_modes(w):
    """8. Target: volume/time/continuous; mutual clearing."""
    win, h = w
    _set_mode(win, "Volume")
    assert win.target_spin.isEnabled()
    assert {win.target_unit.itemText(i)
            for i in range(win.target_unit.count())} == {"mL", "µL"}
    win.target_spin.setValue(500.0)
    win.target_unit.setCurrentText("µL")
    win.set_target_btn.click()
    assert h.ops[-2:] == [
        (Op.SET_TARGET_TIME, {"seconds": 0}),
        (Op.SET_TARGET_VOLUME, {"volume": 500.0, "unit": "µL"})]

    _set_mode(win, "Time")
    assert {win.target_unit.itemText(i)
            for i in range(win.target_unit.count())} == {"s", "min", "h"}
    win.target_spin.setValue(2.0)
    win.target_unit.setCurrentText("min")
    win.set_target_btn.click()
    assert h.ops[-2:] == [
        (Op.SET_TARGET_VOLUME, {"volume": 0}),
        (Op.SET_TARGET_TIME, {"seconds": 120.0})]

    _set_mode(win, "Continuous")
    assert not win.target_spin.isEnabled()
    win.set_target_btn.click()
    assert h.ops[-2:] == [
        (Op.SET_TARGET_VOLUME, {"volume": 0}),
        (Op.SET_TARGET_TIME, {"seconds": 0})]


def test_poll_updates_label_not_mode(w):
    """8b. Poll updates the label, does NOT fight over the mode."""
    win, h = w
    _set_mode(win, "Time")
    h.status.emit(PumpStatus(running=False, target_time=90.0))
    assert win.target_cur.text() == "1.5 min"
    assert win.target_mode.currentData() == "Time"
    h.status.emit(PumpStatus(running=False, target_volume=5.0,
                             target_volume_unit="µL"))
    assert win.target_cur.text() == "5 µL"
    assert win.target_mode.currentData() == "Time"
    h.status.emit(PumpStatus(running=False))
    assert win.target_cur.text() == "continuous"


def test_force(w):
    """9."""
    win, h = w
    win.force_spin.setValue(45.0)
    win.set_force_btn.click()
    assert h.ops[-1] == (Op.SET_FORCE, {"percent": 45.0})


def test_version_link(w):
    """10."""
    win, h = w
    h.version.emit("DEMO-1.0")
    assert win.version_label.text() == "DEMO-1.0"
    h.online.emit()
    assert win.link_label.text() == "ONLINE"
    h.offline.emit()
    assert win.link_label.text() == "OFFLINE"


def test_detach(w):
    """11. After detach a status does not touch the window."""
    win, h = w
    before = win.disp_label.text()
    win.detach()
    h.status.emit(PumpStatus(running=True, direction="INF",
                             dispensed=99.0, dispensed_unit="mL"))
    assert win.disp_label.text() == before


def _mk_window(qapp, shown, caps, pid=1, settings=None):
    h = FakeHandle(caps)
    win = PumpWindow(pid, h, settings=settings)
    shown(win)
    return win, h


def test_al_like_no_time_force(qapp, shown):
    """AL-1000-like: no Time mode and no force."""
    caps_al = PumpCapabilities(
        name="AL-like", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0,
        target_volume=True, volume_units=("mL", "µL"))
    win, h = _mk_window(qapp, shown, caps_al, pid=2)
    assert _mode_texts(win) == ["Continuous", "Volume"]
    _set_mode(win, "Volume")
    win.target_spin.setValue(10.0)
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_VOLUME,
                         {"volume": 10.0, "unit": "mL"})
    assert all(op != Op.SET_TARGET_TIME for op, _ in h.ops)
    _set_mode(win, "Continuous")
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_VOLUME, {"volume": 0})


def test_time_only(qapp, shown):
    """Time only."""
    caps_t = PumpCapabilities(
        name="TimeOnly", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0, target_time=True)
    win, h = _mk_window(qapp, shown, caps_t, pid=3)
    assert _mode_texts(win) == ["Continuous", "Time"]
    _set_mode(win, "Time")
    win.target_spin.setValue(30.0)
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_TIME, {"seconds": 30.0})
    _set_mode(win, "Continuous")
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_TIME, {"seconds": 0})


def test_mini_all_hidden(qapp, shown, fake_settings_cls):
    """Mini: nothing optional — everything HIDDEN (Designer: the
    widgets always exist; capabilities hide them)."""
    caps_mini = PumpCapabilities(
        name="Mini", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0)
    win, _ = _mk_window(qapp, shown, caps_mini, pid=4,
                        settings=fake_settings_cls())
    assert win.rate_spin.isVisibleTo(win)     # expanded start
    for name in ("target_mode", "target_spin", "target_unit",
                 "force_spin", "dir_combo", "purge_btn",
                 "disp_label", "est_label", "clear_btn", "dia_spin"):
        assert not getattr(win, name).isVisibleTo(win), \
            f"win: {name} visible but caps does not support it"


def test_lock_rate_in_run(qapp, shown, fake_settings_cls):
    """Lock: rate blocked while running."""
    caps_lock = PumpCapabilities(
        name="Lock", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0,
        set_rate_while_running=False)
    win, h = _mk_window(qapp, shown, caps_lock, pid=5,
                        settings=fake_settings_cls())
    assert win.rate_spin.isEnabled()
    h.status.emit(PumpStatus(running=True))
    assert not win.rate_spin.isEnabled()


def test_closed_signal(qapp, shown, fake_settings_cls):
    """closed on window close."""
    caps_lock = PumpCapabilities(
        name="Lock", rate_units=("mL/h",), rate_min=0.1, rate_max=50.0)
    win, _ = _mk_window(qapp, shown, caps_lock, pid=6,
                        settings=fake_settings_cls())
    got: list = []
    win.closed.connect(lambda: got.append(True))
    win.close()
    assert got == [True]


def test_geometry_determinism(qapp, shown, fake_settings_cls,
                              wait_for):
    """19. Size determinism (showEvent as the only measurement)."""
    FS = fake_settings_cls
    st_e, st_c = FS(), FS()
    st_c.d["pump13_settings_collapsed"] = True
    st_c.d["pump14_settings_collapsed"] = True

    def mk(pid, st):
        win = PumpWindow(pid, FakeHandle(DemoDriver.capabilities),
                         settings=st)
        shown(win)
        return win

    w_e1, w_e2 = mk(11, st_e), mk(12, st_e)
    w_k1, w_k2 = mk(13, st_c), mk(14, st_c)

    size_e = (w_e1.width(), w_e1.height())
    assert (w_e2.width(), w_e2.height()) == size_e, \
        f"two expanded: {(w_e2.width(), w_e2.height())} != {size_e}"
    size_c = (w_k1.width(), w_k1.height())
    assert (w_k2.width(), w_k2.height()) == size_c, \
        f"two collapsed: {(w_k2.width(), w_k2.height())} != {size_c}"
    assert size_c[0] <= size_e[0] and size_c[1] < size_e[1], \
        f"collapsed {size_c} vs expanded {size_e}"

    # toggle both ways — returns to the exact dimensions
    w_k1.collapse_btn.setChecked(False)
    qapp.processEvents()
    assert (w_k1.width(), w_k1.height()) == size_e, \
        f"expand after toggle: {(w_k1.width(), w_k1.height())}"
    w_k1.collapse_btn.setChecked(True)
    qapp.processEvents()
    assert (w_k1.width(), w_k1.height()) == size_c, \
        f"collapse after toggle: {(w_k1.width(), w_k1.height())}"
    w_k1.collapse_btn.setChecked(False)
    qapp.processEvents()
    assert (w_k1.width(), w_k1.height()) == size_e, "round 2"

    # statuses/long texts do not touch the geometry
    w_e1._handle.status.emit(PumpStatus(
        running=True, rate=99999.999, rate_unit="µL/min",
        direction="WDR", dispensed=1234.567, dispensed_unit="mL"))
    qapp.processEvents()
    assert (w_e1.width(), w_e1.height()) == size_e, "a status moved it"
    assert w_e1.alarm_banner.isVisibleTo(w_e1)

    # REGRESSION: restoreGeometry of a collapsed session (BEFORE
    # show) must not rescale the expanded measurement — expanded
    # always comes from the Designer.
    w_r = PumpWindow(18, FakeHandle(DemoDriver.capabilities),
                     settings=FS())
    w_r.resize(*size_c)              # simulate a saved collapsed session
    shown(w_r)
    assert (w_r.width(), w_r.height()) == size_e, \
        "a collapsed restore rescaled the expanded measurement"


def test_collapse_per_pump_key(qapp, fake_handle_cls,
                               fake_settings_cls):
    """The key is per pump; window 2 does not inherit pump 1's
    state."""
    st = fake_settings_cls()
    st.d["pump1_settings_collapsed"] = True
    w1 = PumpWindow(1, fake_handle_cls(), settings=st)
    w1.show()
    assert w1.collapse_btn.isChecked()          # restored from key 1
    assert not w1.settings_box.isVisibleTo(w1)  # and applied
    w2 = PumpWindow(2, fake_handle_cls(), settings=st)
    w2.show()
    assert not w2.collapse_btn.isChecked()       # pump 2: default
    w2.collapse_btn.setChecked(True)            # -> _on_collapse
    assert st.d["pump2_settings_collapsed"] is True
    assert "pump_settings_collapsed" not in st.d  # the old key is dead


def test_collapse_persistence(qapp, shown, fake_settings_cls):
    """19d. Collapse persistence (the state applied in
    showEvent)."""
    st_p = fake_settings_cls()
    w_p = PumpWindow(15, FakeHandle(DemoDriver.capabilities),
                     settings=st_p)
    assert st_p.d == {}                 # BEFORE show: nothing written
    shown(w_p)
    assert st_p.d == {}                 # restore writes nothing
    assert w_p.rate_spin.isVisibleTo(w_p)   # default: expanded

    w_p.collapse_btn.setChecked(True)
    assert st_p.d == {"pump15_settings_collapsed": True}
    assert not w_p.rate_spin.isVisibleTo(w_p)
    assert w_p.rate_cur.isVisibleTo(w_p)
    assert w_p.disp_label.isVisibleTo(w_p)

    w_p.start_btn.click()
    assert w_p._handle.ops[-1] == (Op.START, {})
    w_p._handle.status.emit(
        PumpStatus(running=True, direction="WDR"))
    assert w_p.dir_cur.text() == "WDR"

    w_p.collapse_btn.setChecked(False)
    assert st_p.d == {"pump15_settings_collapsed": False}
    assert w_p.rate_spin.isVisibleTo(w_p)

    # restore False -> expanded
    w_p2 = PumpWindow(16, FakeHandle(DemoDriver.capabilities),
                      settings=st_p)
    shown(w_p2)
    assert st_p.d["pump15_settings_collapsed"] is False
    assert w_p2.rate_spin.isVisibleTo(w_p2)

    # restore True -> collapsed
    st_q = fake_settings_cls()
    st_q.d["pump17_settings_collapsed"] = True
    w_q = PumpWindow(17, FakeHandle(DemoDriver.capabilities),
                      settings=st_q)
    shown(w_q)
    assert st_q.d["pump17_settings_collapsed"] is True
    assert not w_q.rate_spin.isVisibleTo(w_q)
    assert w_q.rate_cur.isVisibleTo(w_q)


def test_tool_flag(qapp, fake_settings_cls):
    """The pump window is a Tool window (option B — Tool only, no
    StaysOnTop)."""
    w2 = PumpWindow(7, FakeHandle(DemoDriver.capabilities),
                    settings=fake_settings_cls())
    assert bool(w2.windowFlags() & Qt.WindowType.Tool)