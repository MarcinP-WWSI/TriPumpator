"""Protokół RS-232 WPI AL-1000 — SAFE MODE (manual, str. 31–33).

Ramka: STX <length> <data> <CRC16-hi> <CRC16-lo> ETX
  - <length>: liczba bajtów PAKIETU po STX, WLĄCZNIEJ z tym bajtem
    (manual: "including this byte") — wg wektora SAF0 z manuala.
  - <CRC16>: CCITT-16 liczone po <length> + <data> (weryfikowane
    wektorem 02 08 'SAF0' 55 43 03 z manuala — patrz testy).
  - <data>: identyczna semantyka jak Basic (<adres><komenda>).

Różnice Safe vs Basic (manual):
  - auto-alarmy: pompa spontanicznie wysyła ramkę alarmową (status A);
  - alarm wymaga potwierdzenia POPRAWNĄ ramką Safe (CRC musi zagrać!);
  - timeout komunikacji: brak poprawnej ramki przez SAF-n sekund
    => pompa sama się zatrzymuje i alarmuje.

Kontrakt:
    build_safe_command(address, command) -> bytes
    parse_safe_response(frame) -> SafeResponse (status/data/alarm)
    is_valid_frame(frame) -> bool        (CRC check)
"""

from __future__ import annotations

from dataclasses import dataclass

STX = 0x02
ETX = 0x03

ADDRESS_MAX = 99

# statusy i alarmy — te same tabele co Basic (współdzielone)
from core.transport.protocol_al1000 import (
    ALARMS, COMMAND_ERRORS, STATUS,
)


class AL1000SafeError(Exception):
    """Ramka Safe niezgodna (zły CRC / length / struktura)."""


@dataclass(frozen=True)
class SafeResponse:
    """Sparsowana odpowiedź Safe (semantyka jak AL1000Response)."""
    address: int
    status: str
    data: str
    alarm: str | None = None
    error: str | None = None

    @property
    def is_alarm(self) -> bool:
        return self.alarm is not None

    @property
    def is_error(self) -> bool:
        return self.error is not None

    @property
    def status_text(self) -> str:
        if self.is_alarm:
            return f"ALARM: {ALARMS.get(self.alarm, self.alarm)}"
        return STATUS[self.status]


# ------------------------------------------------------------ CRC16-CCITT

def crc16_ccitt(data: bytes, initial: int = 0x0000) -> int:
    """CRC16-CCITT, init=0x0000 — zweryfikowane wektorem manuala:
    crc16(b"SAF0") == 0x5543. Wielomian 0x1021, MSB-first."""
    crc = initial
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc

# ------------------------------------------------------------ budowa ramek

def build_safe_command(address: int, command: str = "",
                       with_address: bool = False) -> bytes:
    """Ramka komendy Safe: STX <len> <data> <CRC hi> <CRC lo> ETX.

    <data>: <adres><komenda> gdy with_address (adres != 0 w sieci),
    inaczej sam tekst komendy (adres 0 — domyślny; wg wektora
    manuala SAF0). <length>: bajty od length do ETX WŁĄCZNIE
    (length+data+CRC+ETX). <CRC>: po <data> tylko, hi-lo, init=0.
    """
    if not 0 <= address <= ADDRESS_MAX:
        raise AL1000SafeError(
            f"adres poza zakresem 0..{ADDRESS_MAX}: {address}")
    cmd = command.strip().upper()
    try:
        payload = (f"{address}{cmd}" if with_address
                   else cmd).encode("ascii")
    except UnicodeEncodeError as e:
        raise AL1000SafeError(
            f"komenda zawiera znaki spoza ASCII: {command!r}") from e

    crc = crc16_ccitt(payload)
    length = 1 + len(payload) + 2 + 1          # +1: ETX wchodz do length
    body = bytes([length]) + payload
    return (bytes([STX]) + body
            + bytes([(crc >> 8) & 0xFF, crc & 0xFF])
            + bytes([ETX]))


def parse_safe_response(frame: bytes) -> SafeResponse:
    ok, reason = validate_frame(frame)
    if not ok:
        raise AL1000SafeError(reason)

    text = frame[2:-3].decode("ascii", errors="replace")

    # <data> => [<adres>]<status>[<data>] — adres OPCJONALNY
    i = 0
    while i < 2 and i < len(text) and text[i].isdigit():
        i += 1
    if i == 0:
        address, status, data = 0, text[0], text[1:]     # bez prefiksu
    elif i >= len(text):
        raise AL1000SafeError(f"sam adres, brak statusu: {text!r}")
    else:
        address, status, data = int(text[:i]), text[i], text[i + 1:]

    alarm = None
    error = None
    if status == "A":
        raw = data[1:] if data.startswith("?") else data
        alarm = raw[:1] or "?"
    elif status not in STATUS:
        raise AL1000SafeError(f"nieznany status: {text!r}")
    elif data.startswith("?"):
        error = data[1:].strip()

    return SafeResponse(address, status, data, alarm, error)


def validate_frame(frame: bytes) -> tuple[bool, str]:
    """Walidacja: STX/length/CRC/ETX (length do ETX włącznie)."""
    if len(frame) < 6 or frame[0] != STX or frame[-1] != ETX:
        return False, f"zła ramka: {frame!r}"
    length = frame[1]
    if length != len(frame) - 1:             # STX wyjęty, ETX wliczony
        return False, (f"length {length} != bajtów pakietu "
                       f"{len(frame) - 1}")
    payload = frame[2:-3]                     # samo <data> (bez CRC/ETX)
    if len(payload) != length - 4:            # length-data-CRC-ETX=4
        return False, "length niezgodny z data"
    crc_rx = (frame[-3] << 8) | frame[-2]
    crc_calc = crc16_ccitt(payload)
    if crc_rx != crc_calc:
        return False, f"CRC: rx {crc_rx:04x} != calc {crc_calc:04x}"
    return True, ""

def safe_frame_complete(data: bytes) -> bool:
    """Warunek until transportu: ramka ma ETX i zgadną długość."""
    return (len(data) >= 2 and data[-1] == ETX
            and len(data) - 1 == data[1])

# ------------------------------------------------------------ testy
if __name__ == "__main__":
    # WEKTOR Z MANUALA — golden test gramatyki Safe:
    # "(0x2)(0x8) SAF0 (0x55)(0x43)(0x3)"
    expected = bytes.fromhex("020853414630554303")
    got = build_safe_command(0, "SAF0")
    assert got == expected, \
        f"CRC mismatch: {got.hex()} != {expected.hex()}"
    print(f"wektor manuala: {expected.hex()}")
    print(f"nasza ramka  : {got.hex()}  == OK")

    # round-trip: struktura odpowiedzi (pompa odpowiada tą samą
    # gramatyką — symulacja "0I" jako data)
    def frame_for(payload: bytes) -> bytes:
        crc = crc16_ccitt(payload)
        length = 1 + len(payload) + 2 + 1          # length..ETX włącznie
        return (bytes([STX]) + bytes([length]) + payload
                + bytes([(crc >> 8) & 0xFF, crc & 0xFF])
                + bytes([ETX]))

    ok, why = validate_frame(frame_for(b"0I"))
    assert ok, why
    r = parse_safe_response(frame_for(b"0I"))
    assert (r.address, r.status) == (0, "I")
    assert not r.is_alarm and not r.is_error

    # z prefiksem adresu w data (sieć != 0): "12I"
    ok, why = validate_frame(frame_for(b"12I"))
    assert ok, why
    r = parse_safe_response(frame_for(b"12I"))
    assert (r.address, r.status) == (12, "I")

    # bez prefiksu adresu: data "I" -> adres 0 (domyślny)
    r = parse_safe_response(frame_for(b"I"))
    assert (r.address, r.status) == (0, "I")

    # alarm A?S round-trip
    r = parse_safe_response(frame_for(b"0A?S"))
    assert r.is_alarm and r.alarm == "S"
    ok, why = validate_frame(frame_for(b"0A?S"))
    assert ok, why

    # zły CRC -> odrzucone (walidacja)
    bad = frame_for(b"0I")
    bad = bad[:-3] + bytes([0x00, 0x00]) + bytes([ETX])
    ok, why = validate_frame(bad)
    assert not ok and "CRC" in why

    # zły length -> odrzucone
    bad_len = bytes([STX, 99]) + b"0I" \
        + bytes([crc16_ccitt(b"0I") >> 8 & 0xFF,
                  crc16_ccitt(b"0I") & 0xFF]) + bytes([ETX])
    ok, why = validate_frame(bad_len)
    assert not ok and "length" in why

    print("protocol_al1000_safe: OK")