"""MainPanel tests — ported from __main__."""

from __future__ import annotations

import pytest

from core.pump.base import PumpStatus
from ui.main_panel import MainPanel


@pytest.fixture
def m(qapp):
    return MainPanel()


def _click_events(m):
    events: list[str] = []
    m.start_all.connect(lambda: events.append("start"))
    m.stop_all.connect(lambda: events.append("stop"))
    m.end_session.connect(lambda: events.append("end"))
    return events


def test_set_pumps(m):
    m.set_pumps([(1, "WPI AL-1000"), (2, "Demo pump (simulator)"),
                 (3, "WPI AL-1000")])
    assert m.table.rowCount() == 3
    assert m.table.item(0, 1).text() == "WPI AL-1000"
    assert m.table.item(2, 0).text() == "3"
    assert m.table.item(1, 2).text() == "OFFLINE"
    assert m.online_label.text() == "Online: 0/3"


def test_global_buttons(m):
    events = _click_events(m)
    m.set_pumps([(1, "a"), (2, "b")])
    m.start_all_btn.click()
    m.stop_all_btn.click()
    assert events == ["start", "stop"]


def test_update_pump_row(m):
    m.set_pumps([(1, "a"), (2, "b"), (3, "c")])
    m.update_pump(2, PumpStatus(running=True, direction="WDR",
                                rate=120.0, rate_unit="mL/h",
                                dispensed=1.5, dispensed_unit="mL"))
    assert m.table.item(1, 3).text() == "running"
    assert m.table.item(1, 4).text() == "WDR"
    assert m.table.item(1, 5).text() == "120.000 mL/h"
    assert m.table.item(1, 6).text() == "1.500 mL"
    assert m.table.item(1, 7).text() == ""


def test_stop_and_alarm_cells(m):
    m.set_pumps([(1, "a"), (2, "b")])
    m.update_pump(2, PumpStatus(running=False, alarm="S"))
    assert m.table.item(1, 3).text() == "stopped"
    assert m.table.item(1, 7).text() == "S"


def test_dispensed_autoscale(m):
    m.set_pumps([(1, "a")])
    m.update_pump(1, PumpStatus(dispensed=50.0, dispensed_unit="µL"))
    assert m.table.item(0, 6).text() == "50.000 µL"
    m.update_pump(1, PumpStatus(dispensed=0.0004,
                                 dispensed_unit="mL"))
    assert m.table.item(0, 6).text() == "0.400 µL"


def test_command_response_keeps_cells(m):
    """A status from a command response (dispensed=None) does NOT
    wipe a known value — the flicker on the STOPs ending a
    dispense."""
    m.set_pumps([(1, "a")])
    m.update_pump(1, PumpStatus(running=True, dispensed=12.456,
                                dispensed_unit="µL"))
    m.update_pump(1, PumpStatus(running=False))     # STOP response
    assert m.table.item(0, 6).text() == "12.456 µL"
    m.update_pump(1, PumpStatus(running=False, dispensed=15.678,
                                dispensed_unit="µL"))
    assert m.table.item(0, 6).text() == "15.678 µL"


def test_set_cell_reuses_item(m):
    """_set_cell does not recreate the item: the same object, no
    repaint."""
    m.set_pumps([(1, "a")])
    m.update_pump(1, PumpStatus(running=True))
    first = m.table.item(0, 3)
    m.update_pump(1, PumpStatus(running=True))     # text unchanged
    assert m.table.item(0, 3) is first


def test_alarm_expires(m):
    """The alarm is written unconditionally — it clears when the
    pump returns to normal."""
    m.set_pumps([(1, "a")])
    m.update_pump(1, PumpStatus(running=False, alarm="S"))
    assert m.table.item(0, 7).text() == "S"
    m.update_pump(1, PumpStatus(running=False))
    assert m.table.item(0, 7).text() == ""


def test_none_statuses(m):
    m.set_pumps([(1, "a")])
    m.update_pump(1, PumpStatus())
    assert m.table.item(0, 3).text() == "—"
    assert m.table.item(0, 5).text() == "—"


def test_unknown_pump_noop(m):
    m.set_pumps([(1, "a")])
    m.update_pump(99, PumpStatus(running=True))
    assert m.table.rowCount() == 1


def test_links_and_counter(m):
    m.set_pumps([(1, "a"), (2, "b"), (3, "c")])
    m.set_link(1, True)
    assert m.table.item(0, 2).text() == "ONLINE"
    assert m.online_label.text() == "Online: 1/3"
    m.set_link(2, True)
    m.set_link(3, False)
    assert m.online_label.text() == "Online: 2/3"
    m.set_link(1, False)
    assert m.table.item(0, 2).text() == "OFFLINE"
    assert m.online_label.text() == "Online: 1/3"


def test_clear_pumps(m):
    m.set_pumps([(1, "a")])
    m.clear_pumps()
    assert m.table.rowCount() == 0
    assert m.online_label.text() == "Online: 0/0"
    m.update_pump(1, PumpStatus(running=True))    # after clear: no-op


def test_safety_alert_and_continue(m):
    """Banner + ✓ Continue appear on an alert; the button emits;
    clear_safety_banner hides both."""
    got: list = []
    m.clear_failure_requested.connect(lambda: got.append(True))
    m.show_safety_alert("Pump 1 failure: test")
    assert "Pump 1 failure" in m.safety_banner.text()
    assert m.safety_banner.isVisibleTo(m)
    assert m.clear_failure_btn.isVisibleTo(m)
    m.clear_failure_btn.click()
    assert got == [True]
    m.clear_safety_banner()
    assert not m.safety_banner.isVisibleTo(m)
    assert not m.clear_failure_btn.isVisibleTo(m)


def test_close_emits_end(m):
    events = _click_events(m)
    m.set_pumps([(1, "a")])
    m.close()
    assert events == ["end"]