"""Protokół RS-232 WPI AL-1000 — SAFE MODE.

Format ramki:
    STX <length> <data> <CRC16-hi> <CRC16-lo> ETX

`length` liczy bajty od pola length do ETX włącznie (bez STX).
CRC-16/CCITT (poly=0x1021, init=0x0000, MSB-first) jest liczone
wyłącznie z pola `data`, zgodnie z wektorem z instrukcji:
    02 08 53 41 46 30 55 43 03  ("SAF0")

Odpowiedź pompy ma postać:
    <adres><status>[<data>]

Adres w odpowiedzi jest wymagany; adres w komendzie może być pominięty
dla pompy o adresie 0.
"""

from __future__ import annotations

from dataclasses import dataclass

STX = 0x02
ETX = 0x03
ADDRESS_MAX = 99
MIN_SAFE_LENGTH = 4  # length + CRC16(2) + ETX; data może być puste


from core.transport.protocol_al1000 import ALARMS, COMMAND_ERRORS, STATUS


class AL1000SafeError(Exception):
    """Ramka lub dane protokołu Safe Mode są niepoprawne."""


@dataclass(frozen=True)
class SafeResponse:
    """Sparsowana odpowiedź pompy w Safe Mode."""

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
        return STATUS.get(self.status, self.status)


def crc16_ccitt(data: bytes, initial: int = 0x0000) -> int:
    """CRC-16/CCITT, poly=0x1021, init domyślnie 0x0000."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data musi być typu bytes-like")
    if not 0 <= initial <= 0xFFFF:
        raise ValueError("initial musi mieścić się w zakresie 0..65535")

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

def build_safe_command(
    address: int,
    command: str = "",
    with_address: bool | None = None,
) -> bytes:
    """Buduje pojedynczą ramkę Safe Mode.

    Domyślnie dodaje adres tylko dla adresów niezerowych. Można jawnie
    wymusić adres 0 przez `with_address=True`.
    """
    if isinstance(address, bool) or not isinstance(address, int):
        raise AL1000SafeError("Adres musi być liczbą całkowitą")
    if not 0 <= address <= ADDRESS_MAX:
        raise AL1000SafeError(f"Nieprawidłowy adres: {address!r}")
    if not isinstance(command, str):
        raise AL1000SafeError("Komenda musi być tekstem")
    if with_address is not None and not isinstance(with_address, bool):
        raise AL1000SafeError("with_address musi być bool albo None")

    cmd = command.strip().upper()
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in cmd):
        raise AL1000SafeError("Komenda zawiera niedozwolone znaki")

    if with_address is None:
        with_address = address != 0
    if not with_address and address != 0:
        raise AL1000SafeError("Nie można pominąć niezerowego adresu")

    payload_text = f"{address}{cmd}" if with_address else cmd
    try:
        payload = payload_text.encode("ascii")
    except UnicodeEncodeError as exc:
        raise AL1000SafeError("Komenda musi zawierać wyłącznie ASCII") from exc

    length = 1 + len(payload) + 2 + 1
    if length > 0xFF:
        raise AL1000SafeError("Ramka jest zbyt długa (pole length ma 1 bajt)")

    crc = crc16_ccitt(payload)
    return bytes((STX, length)) + payload + crc.to_bytes(2, "big") + bytes((ETX,))


def validate_frame(frame: bytes) -> tuple[bool, str]:
    """Sprawdza strukturę, długość, ETX i CRC pojedynczej ramki."""
    if not isinstance(frame, (bytes, bytearray, memoryview)):
        return False, "ramka musi być typu bytes-like"
    frame = bytes(frame)

    if len(frame) < 2:
        return False, "ramka jest za krótka"
    if frame[0] != STX:
        return False, "brak bajtu STX"
    if len(frame) < 1 + MIN_SAFE_LENGTH:
        return False, "ramka jest za krótka"
    if frame[-1] != ETX:
        return False, "brak bajtu ETX"

    length = frame[1]
    if length < MIN_SAFE_LENGTH:
        return False, f"nieprawidłowe pole length: {length}"
    if length != len(frame) - 1:
        return False, (
            f"length {length} != liczba bajtów po STX ({len(frame) - 1})"
        )

    payload = frame[2:-3]
    if len(payload) != length - MIN_SAFE_LENGTH:
        return False, "pole length nie zgadza się z długością data"

    crc_received = int.from_bytes(frame[-3:-1], "big")
    crc_calculated = crc16_ccitt(payload)
    if crc_received != crc_calculated:
        return False, (
            f"błędne CRC: odebrano {crc_received:04x}, "
            f"obliczono {crc_calculated:04x}"
        )
    return True, ""


def is_valid_frame(frame: bytes) -> bool:
    """Zgodność wsteczna: zwraca wyłącznie informację o poprawności ramki."""
    return validate_frame(frame)[0]


def parse_safe_response(frame: bytes) -> SafeResponse:
    """Waliduje i parsuje odpowiedź: <adres><status>[<data>]."""
    ok, reason = validate_frame(frame)
    if not ok:
        raise AL1000SafeError(reason)

    payload = bytes(frame)[2:-3]
    try:
        text = payload.decode("ascii")
    except UnicodeDecodeError as exc:
        raise AL1000SafeError("Odpowiedź zawiera bajty spoza ASCII") from exc

    if len(text) < 2:
        raise AL1000SafeError("Odpowiedź musi zawierać adres i status")

    # Adres ma 1–2 cyfry; odpowiedź bez adresu jest niepoprawna.
    address_len = 0
    while address_len < min(2, len(text)) and text[address_len].isdigit():
        address_len += 1
    if address_len == 0:
        raise AL1000SafeError(f"Brak adresu w odpowiedzi: {text!r}")
    if address_len >= len(text):
        raise AL1000SafeError(f"Brak statusu po adresie: {text!r}")

    address = int(text[:address_len])
    if address > ADDRESS_MAX:
        raise AL1000SafeError(f"Adres poza zakresem 0..{ADDRESS_MAX}: {address}")
    status = text[address_len]
    data = text[address_len + 1:]

    alarm = None
    error = None
    if status == "A":
        # Format alarmu opisany w protokole: A? + kod alarmu.
        alarm_data = data[1:] if data.startswith("?") else data
        if not alarm_data:
            raise AL1000SafeError("Odpowiedź alarmowa nie zawiera kodu alarmu")
        alarm = alarm_data[0]
    elif status not in STATUS:
        raise AL1000SafeError(f"Nieznany status {status!r} w odpowiedzi {text!r}")
    elif data.startswith("?"):
        error_code = data[1:].strip()
        error = COMMAND_ERRORS.get(error_code, error_code) if error_code else "?"

    return SafeResponse(address, status, data, alarm, error)


def safe_frame_complete(buffer: bytes) -> bool:
    """Czy bufor zaczyna się od kompletnej ramki (dopuszcza dalsze bajty).

    Funkcja sprawdza granicę pierwszej ramki. Po jej wykryciu należy
    pobrać `buffer[:1 + buffer[1]]`, a pozostałe bajty zachować do dalszego
    parsowania.
    """
    if not isinstance(buffer, (bytes, bytearray, memoryview)):
        return False
    buffer = bytes(buffer)
    if len(buffer) < 2 or buffer[0] != STX:
        return False

    length = buffer[1]
    if length < MIN_SAFE_LENGTH:
        return False
    expected_total = 1 + length  # STX + length bajtów pakietu
    if len(buffer) < expected_total:
        return False
    return buffer[expected_total - 1] == ETX


def extract_safe_frame(buffer: bytes) -> tuple[bytes, bytes]:
    """Wyodrębnia pierwszą kompletną, poprawną ramkę i zwraca resztę bufora."""
    if not safe_frame_complete(buffer):
        raise AL1000SafeError("Brak kompletnej ramki na początku bufora")
    buffer = bytes(buffer)
    frame_end = 1 + buffer[1]
    frame, remainder = buffer[:frame_end], buffer[frame_end:]
    ok, reason = validate_frame(frame)
    if not ok:
        raise AL1000SafeError(reason)
    return frame, remainder


if __name__ == "__main__":
    # Niezależny wektor z instrukcji producenta.
    manual_vector = bytes.fromhex("020853414630554303")
    assert crc16_ccitt(b"SAF0") == 0x5543
    assert build_safe_command(0, "SAF0") == manual_vector
    assert is_valid_frame(manual_vector)

    def make_frame(payload: bytes) -> bytes:
        length = 1 + len(payload) + 2 + 1
        crc = crc16_ccitt(payload)
        return (
            bytes((STX, length))
            + payload
            + crc.to_bytes(2, "big")
            + bytes((ETX,))
        )

    # Odpowiedź z adresem 0 i niezerowym adresem.
    response = parse_safe_response(make_frame(b"0I"))
    assert (response.address, response.status) == (0, "I")
    response = parse_safe_response(make_frame(b"12I"))
    assert (response.address, response.status) == (12, "I")

    # Adres w odpowiedzi jest wymagany.
    try:
        parse_safe_response(make_frame(b"I"))
    except AL1000SafeError:
        pass
    else:
        raise AssertionError("Odpowiedź bez adresu powinna być odrzucona")

    # Alarm.
    response = parse_safe_response(make_frame(b"0A?S"))
    assert response.is_alarm and response.alarm == "S"

    # CRC i length muszą być sprawdzane.
    invalid_crc = bytearray(make_frame(b"0I"))
    invalid_crc[-3] ^= 0x01
    assert not is_valid_frame(invalid_crc)

    invalid_length = bytearray(make_frame(b"0I"))
    invalid_length[1] += 1
    assert not is_valid_frame(invalid_length)

    # Odbiór fragmentowany i kilka ramek w jednym buforze.
    first = make_frame(b"0I")
    second = make_frame(b"0P")
    assert not safe_frame_complete(first[:-1])
    extracted, rest = extract_safe_frame(first + second)
    assert extracted == first and rest == second
    extracted2, rest2 = extract_safe_frame(rest)
    assert extracted2 == second and rest2 == b""

    # Adresu nie wolno po cichu pominąć dla pompy != 0.
    try:
        build_safe_command(12, "VER", with_address=False)
    except AL1000SafeError:
        pass
    else:
        raise AssertionError("Nie wolno pominąć niezerowego adresu")

    print("protocol_al1000_safe: OK")
