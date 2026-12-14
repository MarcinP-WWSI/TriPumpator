"""Testy PumpWindow (Designer .ui) — przeniesione wprost z __main__.

Fabryki klas modułowe + świeże okna per test. shown() woła showEvent
(pomiar rozmiarów + restor) — okna bez show mają _size_* = None.
"""

from __future__ import annotations

import pytest

from PyQt6.QtCore import Qt, pyqtSignal

from core.pump.base import Op, PumpCapabilities, PumpStatus
from core.pump.demo import DemoDriver
from ui.device_window import PumpWindow


class FakeHandle:
    """Handle bez wątku: te same sygnały, submit do listy."""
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
    """show + dostarczenie zdarzeń (showEvent mierzy rozmiary)."""
    def _shown(win):
        win.show()
        qapp.processEvents()
    return _shown


@pytest.fixture
def w(qapp, shown):
    """Okno pompy na demo caps (pełny model)."""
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


def test_structure(w):
    """1. Struktura: comba wypełnione, rozmiary zmierzone."""
    win, h = w
    assert win.dir_combo is not None and win.purge_btn is not None
    assert win.force_spin is not None and win.force_cur is not None
    assert win.target_mode is not None and win.target_spin is not None
    assert [win.target_mode.itemText(i)
            for i in range(win.target_mode.count())] == \
        ["Ciągły", "Objętość", "Czas"]
    assert not win.target_spin.isEnabled()      # tryb domyślny: Ciągły
    assert win._size_expanded is not None \
        and win._size_collapsed is not None
    assert win._size_collapsed < win._size_expanded
    # Tool window (opcja B): bez wpisu w pasku zadań.
    # UWAGA: celowo BEZ WindowStaysOnTopHint — ustalenie opcji B to
    # tylko Tool; StaysOnTop był propozycją odrzuconą przy z-order.
    assert bool(win.windowFlags() & Qt.WindowType.Tool)


def test_start_stop(w):
    """2."""
    win, h = w
    win.start_btn.click()
    assert h.ops[-1] == (Op.START, {})
    win.stop_btn.click()
    assert h.ops[-1] == (Op.STOP, {})


def test_rate_validation(w):
    """3. Rate + walidacja z handle."""
    win, h = w
    win.rate_spin.setValue(250.0)
    win.set_rate_btn.click()
    assert h.ops[-1] == (Op.SET_RATE,
                        {"value": 250.0, "unit": "mL/h"})
    n = len(h.ops)
    h.validate_result = "za duże"
    win.set_rate_btn.click()
    assert len(h.ops) == n and "za duże" in win.error_label.text()
    h.validate_result = None


def test_status_full(w):
    """4 + 4b. Status: wartości aktualne; tryb nietknięty; blokady."""
    win, h = w
    h.status.emit(PumpStatus(
        running=True, direction="INF", rate=120.0, rate_unit="mL/h",
        target_volume=0.5, target_volume_unit="mL",
        diameter=14.43, dispensed=1.25, dispensed_unit="mL"))
    assert win.rate_cur.text() == "120 mL/h"
    assert win.target_cur.text() == "0.5 mL"
    assert win.target_mode.currentText() == "Ciągły"  # wejście nietknięte
    assert win.dia_cur.text() == "Ø14.43 mm"
    assert win.disp_label.text() == "1.250 mL"
    assert not win.start_btn.isEnabled() and win.stop_btn.isEnabled()

    # 4b: bieg blokuje parametry kontekstowe
    assert not win.dia_spin.isEnabled()
    assert not win.set_dia_btn.isEnabled()
    assert not win.force_spin.isEnabled()
    assert not win.set_force_btn.isEnabled()
    assert not win.set_target_btn.isEnabled()
    assert not win.target_spin.isEnabled()
    win.target_mode.setCurrentText("Objętość")
    assert not win.target_spin.isEnabled()
    h.status.emit(PumpStatus(running=False))
    assert win.dia_spin.isEnabled() and win.set_dia_btn.isEnabled()
    assert win.force_spin.isEnabled()
    assert win.set_force_btn.isEnabled()
    assert win.target_spin.isEnabled()
    assert win.set_target_btn.isEnabled()


def test_alarm_banner_reserved(w):
    """5. Alarm: wiersz zarezerwowany, tekst/styl się zmieniają."""
    win, h = w
    h.status.emit(PumpStatus(running=False, alarm="S"))
    assert "ALARM" in win.alarm_banner.text()
    h.status.emit(PumpStatus(running=False))
    assert win.alarm_banner.text() == " "
    assert win.alarm_banner.isVisibleTo(win)


def test_direction(w):
    """6. Kierunek: klik -> submit; sync -> cisza."""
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
    """8. Target: objętość/czas/ciągły; czyszczenie wzajemne."""
    win, h = w
    win.target_mode.setCurrentText("Objętość")
    assert win.target_spin.isEnabled()
    assert {win.target_unit.itemText(i)
            for i in range(win.target_unit.count())} == {"mL", "µL"}
    win.target_spin.setValue(500.0)
    win.target_unit.setCurrentText("µL")
    win.set_target_btn.click()
    assert h.ops[-2:] == [
        (Op.SET_TARGET_TIME, {"seconds": 0}),
        (Op.SET_TARGET_VOLUME, {"volume": 500.0, "unit": "µL"})]

    win.target_mode.setCurrentText("Czas")
    assert {win.target_unit.itemText(i)
            for i in range(win.target_unit.count())} == {"s", "min", "h"}
    win.target_spin.setValue(2.0)
    win.target_unit.setCurrentText("min")
    win.set_target_btn.click()
    assert h.ops[-2:] == [
        (Op.SET_TARGET_VOLUME, {"volume": 0}),
        (Op.SET_TARGET_TIME, {"seconds": 120.0})]

    win.target_mode.setCurrentText("Ciągły")
    assert not win.target_spin.isEnabled()
    win.set_target_btn.click()
    assert h.ops[-2:] == [
        (Op.SET_TARGET_VOLUME, {"volume": 0}),
        (Op.SET_TARGET_TIME, {"seconds": 0})]


def test_poll_updates_label_not_mode(w):
    """8b. Poll aktualizuje etykietę, NIE walczy o tryb."""
    win, h = w
    win.target_mode.setCurrentText("Czas")
    h.status.emit(PumpStatus(running=False, target_time=90.0))
    assert win.target_cur.text() == "1.5 min"
    assert win.target_mode.currentText() == "Czas"
    h.status.emit(PumpStatus(running=False, target_volume=5.0,
                             target_volume_unit="µL"))
    assert win.target_cur.text() == "5 µL"
    assert win.target_mode.currentText() == "Czas"
    h.status.emit(PumpStatus(running=False))
    assert win.target_cur.text() == "ciągła"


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
    """11. Po detach status nie rusza okna."""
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
    """AL-1000-like: bez trybu Czas i siły."""
    caps_al = PumpCapabilities(
        name="AL-like", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0,
        target_volume=True, volume_units=("mL", "µL"))
    win, h = _mk_window(qapp, shown, caps_al, pid=2)
    assert [win.target_mode.itemText(i)
            for i in range(win.target_mode.count())] == \
        ["Ciągły", "Objętość"]
    win.target_mode.setCurrentText("Objętość")
    win.target_spin.setValue(10.0)
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_VOLUME,
                         {"volume": 10.0, "unit": "mL"})
    assert all(op != Op.SET_TARGET_TIME for op, _ in h.ops)
    win.target_mode.setCurrentText("Ciągły")
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_VOLUME, {"volume": 0})


def test_time_only(qapp, shown):
    """Tylko czas."""
    caps_t = PumpCapabilities(
        name="TimeOnly", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0, target_time=True)
    win, h = _mk_window(qapp, shown, caps_t, pid=3)
    assert [win.target_mode.itemText(i)
            for i in range(win.target_mode.count())] == \
        ["Ciągły", "Czas"]
    win.target_mode.setCurrentText("Czas")
    win.target_spin.setValue(30.0)
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_TIME, {"seconds": 30.0})
    win.target_mode.setCurrentText("Ciągły")
    win.set_target_btn.click()
    assert h.ops[-1] == (Op.SET_TARGET_TIME, {"seconds": 0})


def test_mini_all_hidden(qapp, shown, fake_settings_cls):
    """Mini: nic opcjonalnego — wszystko UKRYTE (Designer: widgety
    istnieją zawsze; capabilities je chowają)."""
    caps_mini = PumpCapabilities(
        name="Mini", rate_units=("mL/h",),
        rate_min=0.1, rate_max=50.0)
    win, _ = _mk_window(qapp, shown, caps_mini, pid=4,
                       settings=fake_settings_cls())
    assert win.rate_spin.isVisibleTo(win)     # rozwinięty start
    for name in ("target_mode", "target_spin", "target_unit",
                 "force_spin", "dir_combo", "purge_btn",
                 "disp_label", "est_label", "clear_btn", "dia_spin"):
        assert not getattr(win, name).isVisibleTo(win), \
            f"win: {name} widoczne, a caps go nie wspiera"


def test_lock_rate_in_run(qapp, shown, fake_settings_cls):
    """Lock: blokada rate w biegu."""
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
    """closed przy zamknięciu."""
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
    """19. Determinizm rozmiarów (showEvent jako jedyny pomiar)."""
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
        f"dwa rozwinięte: {(w_e2.width(), w_e2.height())} != {size_e}"
    size_c = (w_k1.width(), w_k1.height())
    assert (w_k2.width(), w_k2.height()) == size_c, \
        f"dwa zwinięte: {(w_k2.width(), w_k2.height())} != {size_c}"
    assert size_c[0] <= size_e[0] and size_c[1] < size_e[1], \
        f"zwinięte {size_c} vs rozwinięte {size_e}"

    # toggle w obie strony — wraca co do wymiaru
    w_k1.collapse_btn.setChecked(False)
    qapp.processEvents()
    assert (w_k1.width(), w_k1.height()) == size_e, \
        f"rozwinięcie po togglu: {(w_k1.width(), w_k1.height())}"
    w_k1.collapse_btn.setChecked(True)
    qapp.processEvents()
    assert (w_k1.width(), w_k1.height()) == size_c, \
        f"zwinięcie po togglu: {(w_k1.width(), w_k1.height())}"
    w_k1.collapse_btn.setChecked(False)
    qapp.processEvents()
    assert (w_k1.width(), w_k1.height()) == size_e, "runda 2"

    # statusy/długie teksty nie ruszają geometrii
    w_e1._handle.status.emit(PumpStatus(
        running=True, rate=99999.999, rate_unit="µL/min",
        direction="WDR", dispensed=1234.567, dispensed_unit="mL"))
    qapp.processEvents()
    assert (w_e1.width(), w_e1.height()) == size_e, "status ruszył"
    assert w_e1.alarm_banner.isVisibleTo(w_e1)

    # REGRESJA: restoreGeometry zwiniętej sesji (PRZED show) nie może
    # przeskalować pomiaru rozwinięcia — expanded zawsze z Designera.
    w_r = PumpWindow(18, FakeHandle(DemoDriver.capabilities),
                     settings=FS())
    w_r.resize(*size_c)  # symulacja zapisu zwiniętej sesji
    shown(w_r)
    assert (w_r.width(), w_r.height()) == size_e, \
        "zwinięty restore przeskalował pomiar expanded"


def test_collapse_persistence(qapp, shown, fake_settings_cls):
    """19d. Persystencja zwinięcia (stan aplikowany w showEvent)."""
    st_p = fake_settings_cls()
    w_p = PumpWindow(15, FakeHandle(DemoDriver.capabilities),
                     settings=st_p)
    assert st_p.d == {}                 # PRZED show: nic nie zapisane
    shown(w_p)
    assert st_p.d == {}                 # restor nie pisze
    assert w_p.rate_spin.isVisibleTo(w_p)   # default: rozwinięta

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

    # restor False -> rozwinięta
    w_p2 = PumpWindow(16, FakeHandle(DemoDriver.capabilities),
                      settings=st_p)
    shown(w_p2)
    assert st_p.d["pump15_settings_collapsed"] is False
    assert w_p2.rate_spin.isVisibleTo(w_p2)

    # restor True -> zwinięta
    st_q = fake_settings_cls()
    st_q.d["pump17_settings_collapsed"] = True
    w_q = PumpWindow(17, FakeHandle(DemoDriver.capabilities),
                      settings=st_q)
    shown(w_q)
    assert st_q.d == {"pump17_settings_collapsed": True}
    assert not w_q.rate_spin.isVisibleTo(w_q)
    assert w_q.rate_cur.isVisibleTo(w_q)

def test_collapse_per_pump_key(qapp, fake_handle_cls,
                               fake_settings_cls):
    """Klucz per pompa; okno 2 nie dziedziczy stanu pompy 1."""
    st = fake_settings_cls()
    st.d["pump1_settings_collapsed"] = True
    w1 = PumpWindow(1, fake_handle_cls(), settings=st)
    w1.show()
    assert w1.collapse_btn.isChecked()          # restor z klucza 1
    assert not w1.settings_box.isVisibleTo(w1)  # i zastosowany
    w2 = PumpWindow(2, fake_handle_cls(), settings=st)
    w2.show()
    assert not w2.collapse_btn.isChecked()       #pompa 2: default
    w2.collapse_btn.setChecked(True)            # -> _on_collapse
    assert st.d["pump2_settings_collapsed"] is True
    assert "pump_settings_collapsed" not in st.d  # stary klucz umarł

