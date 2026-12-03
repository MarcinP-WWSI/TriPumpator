"""Skaner portów szeregowych (przejściówki USB->RS-232).

API:
    scan_ports(usb_only=True) -> list[PortInfo]   pełne metadane
    scan_port_names() -> list[str]                same nazwy (do combo)

PortInfo.serial_number jest kluczem do stabilnego mapowania pomp
między restartami (numer COM potrafi się zmienić, S/N przejściówki
nie). Uwaga: najtańsze przejściówki CH340 często NIE MAJĄ numeru
seryjnego — wtedy serial_number == "" i stabilne mapowanie po S/N
jest niemożliwe (sygnalizujemy to w UI etapu 12).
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
    serial_number: str     # "" gdy przejściówka go nie ma
    hwid: str

    @property
    def label(self) -> str:
        """Tekst do combossa: 'COM3 — USB Serial Port (S/N: ...)'."""
        sn = f", S/N: {self.serial_number}" if self.serial_number else ""
        return f"{self.device} — {self.description}{sn}"


def _sort_key(p: PortInfo):
    """COM2 przed COM10; poza tym porządek alfabetyczny prefiksów."""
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
    """Wykryte porty; usb_only odrzuca wewnętrzne porty płyt (VID=None).

    source: wewnętrzny seam testowy — funkcja zwracająca porty
    (domyślnie pyserial comports). Testy wstrzykują fake BEZ
    monkeypatchowania modułu (python -m tworzy osobne obiekty
    __main__ i core.port_scanner — patch globala trafia w złą kopię).
    """
    src = _comports if source is None else source
    infos = [_to_info(p) for p in src()]
    if usb_only:
        infos = [i for i in infos if i.vid is not None]
    return sorted(infos, key=_sort_key)


def scan_port_names(usb_only: bool = True, source=None) -> list[str]:
    return [p.device for p in scan_ports(usb_only=usb_only, source=source)]