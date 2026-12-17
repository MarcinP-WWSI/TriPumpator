"""SelectorWindow tests — ported from __main__."""

from __future__ import annotations

import pytest

from core.pump.demo import DemoDriver
from core.pump.registry import REGISTRY
from ui.selector_window import JsonSettings, SelectorWindow

AL_KEY, P11_KEY, DEMO_KEY = "wpi-al1000", "p11-elite", "demo"
AL_NAME = REGISTRY[AL_KEY].capabilities.name
P11_NAME = REGISTRY[P11_KEY].capabilities.name
DEMO_NAME = REGISTRY[DEMO_KEY].capabilities.name


class FakePort:
    def __init__(self, device, desc="", vid=None, pid=None, sn=None,
                 hwid=""):
        self.device, self.description = device, desc
        self.vid, self.pid = vid, pid
        self.serial_number, self.hwid = sn, hwid


@pytest.fixture
def ports():
    return [
        FakePort("COM3", "USB Serial Port", vid=0x0403, pid=0x6001,
                 sn="A1"),
        FakePort("COM5", "CH340", vid=0x1A86, pid=0x7523, sn=None),
    ]


@pytest.fixture
def src(ports):
    return lambda: ports


@pytest.fixture
def errs():
    return []


def make(src, settings, errs):
    s = SelectorWindow(scan_source=src, settings=settings,
                       error_reporter=errs.append)
    return s


def test_default_row_al(src, fake_settings_cls):
    s = make(src, fake_settings_cls(), errs := [])
    r0 = s.rows[0]
    assert r0.model_cb.currentData() == AL_KEY
    assert r0.model_cb.currentText() == AL_NAME
    assert r0.dia_spin.isVisibleTo(r0)
    assert not r0.force_spin.isVisibleTo(r0)
    assert r0.setup_chk.isChecked()
    assert r0.port_cb.count() == 3 and r0.port_cb.isEnabled()


def test_al_setup_out(src, fake_settings_cls):
    s = make(src, fake_settings_cls(), [])
    r0 = s.rows[0]
    r0.dia_spin.setValue(14.43)
    r0.port_cb.setCurrentIndex(1)                 # COM3
    assert r0.setup_out() == {"diameter": 14.43}


def test_p11_caps_and_keep(src, fake_settings_cls):
    s = make(src, fake_settings_cls(), [])
    r0 = s.rows[0]
    i = r0.model_cb.findData(P11_KEY)
    r0.model_cb.setCurrentIndex(i)
    assert r0.force_spin.isVisibleTo(r0)
    assert r0.force_spin.minimum() == 1.0
    assert r0.force_spin.maximum() == 100.0
    assert abs(r0.dia_spin.minimum() - 0.103) < 1e-9
    assert r0.dia_spin.decimals() == 3


def test_emit_writes_v2(src, fake_settings_cls):
    st = fake_settings_cls()
    s = make(src, st, [])
    got: list = []
    s.session_requested.connect(got.append)
    r0 = s.rows[0]
    r0.dia_spin.setValue(14.43)
    r0.port_cb.setCurrentIndex(1)
    r0.model_cb.setCurrentIndex(r0.model_cb.findData(P11_KEY))
    r0.force_spin.setValue(40)
    s._emit()
    assert got == [[("COM3", P11_KEY,
                     {"diameter": 14.43, "force": 40.0})]]
    assert st.d["rows"] == [["COM3", P11_KEY,
                             {"diameter": 14.43, "force": 40.0}]]
    assert s.result() == 1


def test_restore_v2(src, fake_settings_cls):
    st = fake_settings_cls()
    st.d["rows"] = [["COM3", P11_KEY,
                     {"diameter": 14.43, "force": 40.0}]]
    s2 = make(src, st, [])
    assert len(s2.rows) == 1
    r = s2.rows[0]
    assert r.model_cb.currentData() == P11_KEY
    assert r.port_cb.currentData() == "COM3"
    assert r.setup_chk.isChecked()
    assert r.dia_spin.value() == 14.43
    assert r.force_spin.value() == 40.0


def test_setup_off(src, fake_settings_cls):
    s3 = make(src, fake_settings_cls(), [])
    got: list = []
    s3.session_requested.connect(got.append)
    s3.rows[0].port_cb.setCurrentIndex(1)
    s3.rows[0].setup_chk.setChecked(False)
    s3._emit()
    assert got == [[("COM3", AL_KEY, None)]]


def test_demo_row(src, fake_settings_cls):
    s4 = make(src, fake_settings_cls(), [])
    got: list = []
    s4.session_requested.connect(got.append)
    s4.rows[0].model_cb.setCurrentIndex(
        s4.rows[0].model_cb.findData(DEMO_KEY))
    assert not s4.rows[0].port_cb.isEnabled()
    s4._emit()
    cfg = got[0]
    assert cfg[0][0] is None and cfg[0][1] == DEMO_KEY
    assert set(cfg[0][2]) == {"diameter", "force"}


def test_legacy_v1(src, fake_settings_cls):
    """Old saved rows (display-name keys, incl. Polish demo name)
    are migrated onto stable IDs."""
    st = fake_settings_cls()
    st.d["rows"] = [["COM5", "WPI AL-1000"],
                    [None, "Pompa demo (symulator)"]]
    s5 = make(src, st, [])
    assert len(s5.rows) == 2
    assert s5.rows[0].model_cb.currentData() == AL_KEY
    assert s5.rows[0].port_cb.currentData() == "COM5"
    assert not s5.rows[0].setup_chk.isChecked()   # legacy v1: no setup
    assert s5.rows[1].model_cb.currentData() == DEMO_KEY


def test_unknown_model_skipped(src, fake_settings_cls):
    """A row with an unknown model key is dropped, not crashed on."""
    st = fake_settings_cls()
    st.d["rows"] = [["COM3", "wpi-al1000"], ["COM5", "ghost-2000"]]
    s5b = make(src, st, [])
    assert len(s5b.rows) == 1
    assert s5b.rows[0].model_cb.currentData() == AL_KEY


def test_validations(src, ports, fake_settings_cls):
    errs: list = []
    s6 = make(src, fake_settings_cls(), errs)
    s6._emit()                       # AL + placeholder
    assert errs and s6.result() == 0
    errs.clear()
    s6.rows[0].port_cb.setCurrentIndex(1)
    s6._add_row()
    s6.rows[1].port_cb.setCurrentIndex(1)     # duplicate COM3
    s6._emit()
    assert errs and s6.result() == 0
    errs.clear()
    for row in list(s6.rows):
        s6._remove_row(row)
    s6._emit()
    assert errs and s6.result() == 0


def test_refresh_keeps_selection(src, ports, fake_settings_cls):
    s7 = make(src, fake_settings_cls(), [])
    s7.rows[0].port_cb.setCurrentIndex(2)     # COM5
    ports.append(FakePort("COM7", "FTDI", vid=0x0403, pid=0x6001,
                         sn="B2"))
    s7.refresh_ports()
    assert s7.rows[0].port_cb.count() == 4
    assert s7.rows[0].port_cb.currentData() == "COM5"


def test_safety_timer(src, fake_settings_cls):
    st = fake_settings_cls()
    st.d["safety_timer"] = 15
    s10 = make(src, st, [])
    assert s10.safety_spin.value() == 15     # restored from JSON
    s10.safety_spin.setValue(20)
    s10.rows[0].port_cb.setCurrentIndex(1)
    s10._emit()
    assert st.d["safety_timer"] == 20        # written on emit
    assert s10.safe_mode_chk.isChecked() is False  # default OFF
    s10.safe_mode_chk.setChecked(True)
    s10._emit()
    assert st.d["al1000_safe_mode"] is True


def test_poll_period_setting(src, fake_settings_cls):
    st = fake_settings_cls()
    st.d["poll_period"] = 0.25
    s = make(src, st, [])
    assert abs(s.poll_spin.value() - 0.25) < 1e-9
    s.poll_spin.setValue(0.1)
    s.rows[0].port_cb.setCurrentIndex(1)
    s._emit()
    assert st.d["poll_period"] == 0.1


def test_json_settings_roundtrip(tmp_path):
    jpath = tmp_path / "settings.json"
    js = JsonSettings(jpath)
    js.setValue("rows", [["COM3", AL_KEY]])
    assert JsonSettings(jpath).value("rows") == [["COM3", AL_KEY]]

    bad = JsonSettings(tmp_path / "no-dir" / "x.json")
    bad.setValue("k", 1)
    assert bad.value("k") == 1

    (tmp_path / "broken.json").write_text("{nie", "utf-8")
    assert (JsonSettings(tmp_path / "broken.json")
            .value("x")) is None

def test_language_setting(src, fake_settings_cls):
    """The language combo: restored from settings, written on
    emit. main.py consumes the value at startup."""
    st = fake_settings_cls()
    st.d["language"] = "pl"
    s = make(src, st, [])
    assert s.lang_combo.currentData() == "pl"
    s.lang_combo.setCurrentIndex(s.lang_combo.findData("en"))
    s.rows[0].port_cb.setCurrentIndex(1)
    s._emit()
    assert st.d["language"] == "en"
    # default without a record: English
    s2 = make(src, fake_settings_cls(), [])
    assert s2.lang_combo.currentData() == "en"

def test_json_settings_app_singleton(tmp_path):
    """JsonSettings() on the APP path is ONE instance per process —
    the stale-dict wipe class killer (found twice: the collapse
    toggle; the whole-geometry default-at-app-start). Explicit
    paths stay separate."""
    from ui.selector_window import JsonSettings
    a = JsonSettings()
    b = JsonSettings()
    assert a is b                       # ONE instance for the app file
    j = JsonSettings(tmp_path / "x.json")
    assert j is not a                  # explicit paths: separate