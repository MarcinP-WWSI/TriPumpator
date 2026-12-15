"""Port scanner tests — ported from __main__.

The source= seam instead of monkeypatching (the stage-9 lesson:
python -m creates separate __main__ and core.port_scanner objects —
a patch lands in the wrong copy; source goes as a parameter).
"""

from __future__ import annotations

import pytest

from core.port_scanner import (
    PortInfo, scan_port_names, scan_ports,
)


class FakePort:
    """An imitation of ListPortInfo (from __main__)."""

    def __init__(self, device, desc="", vid=None, pid=None, sn=None,
                 hwid=""):
        self.device, self.description = device, desc
        self.vid, self.pid = vid, pid
        self.serial_number, self.hwid = sn, hwid


@pytest.fixture
def fake():
    return [
        FakePort("COM10", "USB Serial Port", vid=0x1A86, pid=0x7523,
                 sn=None, hwid="USB VID:PID=1A86:7523"),   # CH340
        FakePort("COM2", "USB Serial Port", vid=0x0403, pid=0x6001,
                 sn="A50285BI",
                 hwid="USB VID:PID=0403:6001 SER=A50285BI"),
        FakePort("COM7", "", vid=None, hwid="ACPI\\PNP0501\\0"),  # internal
        FakePort("/dev/ttyUSB1", "FTDI", vid=0x0403, pid=0x6001,
                 sn="FTXYZ", hwid="USB VID:PID=0403:6001"),
        FakePort("COM2B", "FTDI", vid=0x0403, pid=0x6001, sn="Q1",
                 hwid="x"),                      # no numeric suffix
    ]


@pytest.fixture
def src(fake):
    return lambda: fake


def test_filter_and_sort(src):
    """The vid=None filter drops it; the order via _sort_key:
    '/dev/ttyUSB' < 'COM' (ASCII 0x2F < 0x43), 'COM' < 'COM2B',
    2 < 10."""
    ports = scan_ports(source=src)
    assert [p.device for p in ports] == \
        ["/dev/ttyUSB1", "COM2", "COM10", "COM2B"]


def test_label_with_sn(src):
    ports = scan_ports(source=src)
    assert ports[1].serial_number == "A50285BI"          # COM2, FTDI
    assert ports[1].label == "COM2 — USB Serial Port, S/N: A50285BI"


def test_label_ch340_without_sn(src):
    ports = scan_ports(source=src)
    ch340 = ports[2]                                    # COM10
    assert ch340.serial_number == ""
    assert ch340.label == "COM10 — USB Serial Port"     # no S/N


def test_label_no_digit_suffix(src):
    ports = scan_ports(source=src)
    assert ports[3].label == "COM2B — FTDI, S/N: Q1"


def test_usb_only_false(src):
    """The internal COM7 returns (vid None, hwid with content)."""
    all_ports = scan_ports(usb_only=False, source=src)
    assert len(all_ports) == 5


def test_names(src):
    names = scan_port_names(source=src)
    assert names == ["/dev/ttyUSB1", "COM2", "COM10", "COM2B"]


def test_real_scan_informational():
    """Sanity: a real scan — purely informational (no count
    assertions: the test machine has no adapters)."""
    real_ports = scan_ports()
    assert isinstance(real_ports, list)
    for p in real_ports:
        assert isinstance(p, PortInfo)