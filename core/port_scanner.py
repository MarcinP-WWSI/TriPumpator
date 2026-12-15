"""Serial port scanner (USB->RS-232 adapters).

API:
    scan_ports(usb_only=True) -> list[PortInfo]   full metadata
    scan_port_names() -> list[str]                 names only (a combo)

PortInfo.serial_number is the key to stable pump mapping across
restarts (the COM number can change, the adapter's S/N does not).
Note: the cheapest CH340 adapters often HAVE NO serial number —
then serial_number == "" and stable S/N-based mapping is
impossible (we surface that in the stage-12 UI).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from serial.tools.list_ports import comports as _comports


@dataclass(frozen=True)
class PortInfo:
    device: str            # "COM3" / "/dev/ttyUSB0"
    description: str
    vid: int | None
    pid: int | None
    serial_number: str     # "" when the adapter has none
    hwid: str

    @property
    def label(self) -> str:
        """Text for the combo: 'COM3 — USB Serial Port (S/N: ...)'."""
        sn = f", S/N: {self.serial_number}" if self.serial_number else ""
        return f"{self.device} — {self.description}{sn}"


def _sort_key(p: PortInfo):
    """COM2 before COM10; beyond that, alphabetical prefix order."""
    m = re.search(r"^(.*?)(\d+)$", p.device)
    if m:
        return (m.group(1), int(m.group(2)), "")
    return (p.device, -1, "")


def _to_info(p) -> PortInfo:
    return PortInfo(
        device=p.device,
        description=(p.description or "").strip(),
        vid=p.vid,
        pid=p.pid,
        serial_number=(p.serial_number or "").strip(),
        hwid=p.hwid or "",
    )


def scan_ports(usb_only: bool = True, source=None) -> list[PortInfo]:
    """Detected ports; usb_only rejects on-board ports (VID=None).

    source: an internal test seam — a function returning the ports
    (default: pyserial comports). Tests inject a fake WITHOUT
    monkeypatching the module (python -m creates separate __main__
    and core.port_scanner objects — a global patch lands in the
    wrong copy).
    """
    src = _comports if source is None else source
    infos = [_to_info(p) for p in src()]
    if usb_only:
        infos = [i for i in infos if i.vid is not None]
    return sorted(infos, key=_sort_key)


def scan_port_names(usb_only: bool = True, source=None) -> list[str]:
    return [p.device for p in scan_ports(usb_only=usb_only, source=source)]