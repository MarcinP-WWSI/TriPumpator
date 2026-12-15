"""WPI AL-1000 RS-232 protocol — SAFE MODE.

Frame format:
    STX <length> <data> <CRC16-hi> <CRC16-lo> ETX

`length` counts the bytes from the length field to ETX inclusive
(no STX). CRC-16/CCITT (poly=0x1021, init=0x0000, MSB-first) is
computed over the `data` field ONLY, per the vector from the
instruction manual:
    02 08 53 41 46 30 55 43 03  ("SAF0")

The pump's response has the form:
    <address><status>[<data>]

The address in the response is required; the address in a command
may be omitted for a pump at address 0.
"""

from __future__ import annotations

from dataclasses import dataclass

STX = 0x02
ETX = 0x03
ADDRESS_MAX = 99
MIN_SAFE_LENGTH = 4  # length + CRC16(2) + ETX; data may be empty


from core.transport.protocol_al1000 import ALARMS, COMMAND_ERRORS, STATUS


class AL1000SafeError(Exception):
    """A Safe Mode frame or data block is invalid."""


@dataclass(frozen=True)
class SafeResponse:
    """A parsed Safe Mode response from the pump."""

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
    """CRC-16/CCITT, poly=0x1021, init defaults to 0x0000."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes-like")
    if not 0 <= initial <= 0xFFFF:
        raise ValueError("initial must be in the range 0..65535")

    crc = initial
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc

# ------------------------------------------------------------ frame building

def build_safe_command(
    address: int,
    command: str = "",
    with_address: bool | None = None,
) -> bytes:
    """Build a single Safe Mode frame.

    By default the address is added only for non-zero addresses.
    Address 0 can be forced explicitly via `with_address=True`.
    """
    if isinstance(address, bool) or not isinstance(address, int):
        raise AL1000SafeError("The address must be an integer")
    if not 0 <= address <= ADDRESS_MAX:
        raise AL1000SafeError(f"Invalid address: {address!r}")
    if not isinstance(command, str):
        raise AL1000SafeError("The command must be a string")
    if with_address is not None and not isinstance(with_address, bool):
        raise AL1000SafeError("with_address must be bool or None")

    cmd = command.strip().upper()
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in cmd):
        raise AL1000SafeError("The command contains forbidden characters")

    if with_address is None:
        with_address = address != 0
    if not with_address and address != 0:
        raise AL1000SafeError("A non-zero address cannot be omitted")

    payload_text = f"{address}{cmd}" if with_address else cmd
    try:
        payload = payload_text.encode("ascii")
    except UnicodeEncodeError as exc:
        raise AL1000SafeError(
            "The command must contain ASCII only") from exc

    length = 1 + len(payload) + 2 + 1
    if length > 0xFF:
        raise AL1000SafeError(
            "The frame is too long (the length field is 1 byte)")

    crc = crc16_ccitt(payload)
    return bytes((STX, length)) + payload + crc.to_bytes(2, "big") \
        + bytes((ETX,))


def validate_frame(frame: bytes) -> tuple[bool, str]:
    """Check the structure, length, ETX and CRC of a single
    frame."""
    if not isinstance(frame, (bytes, bytearray, memoryview)):
        return False, "the frame must be bytes-like"
    frame = bytes(frame)

    if len(frame) < 2:
        return False, "the frame is too short"
    if frame[0] != STX:
        return False, "missing the STX byte"
    if len(frame) < 1 + MIN_SAFE_LENGTH:
        return False, "the frame is too short"
    if frame[-1] != ETX:
        return False, "missing the ETX byte"

    length = frame[1]
    if length < MIN_SAFE_LENGTH:
        return False, f"invalid length field: {length}"
    if length != len(frame) - 1:
        return False, (
            f"length {length} != the number of bytes after STX "
            f"({len(frame) - 1})"
        )

    payload = frame[2:-3]
    if len(payload) != length - MIN_SAFE_LENGTH:
        return False, "the length field does not match the data size"

    crc_received = int.from_bytes(frame[-3:-1], "big")
    crc_calculated = crc16_ccitt(payload)
    if crc_received != crc_calculated:
        return False, (
            f"bad CRC: received {crc_received:04x}, "
            f"calculated {crc_calculated:04x}"
        )
    return True, ""


def is_valid_frame(frame: bytes) -> bool:
    """Backward compatibility: returns only the frame's
    validity."""
    return validate_frame(frame)[0]


def parse_safe_response(frame: bytes) -> SafeResponse:
    """Validate and parse the response: <address><status>[<data>]."""
    ok, reason = validate_frame(frame)
    if not ok:
        raise AL1000SafeError(reason)

    payload = bytes(frame)[2:-3]
    try:
        text = payload.decode("ascii")
    except UnicodeDecodeError as exc:
        raise AL1000SafeError(
            "The response contains non-ASCII bytes") from exc

    if len(text) < 2:
        raise AL1000SafeError("The response must contain address and status")

    # The address is 1–2 digits; a response without one is invalid.
    address_len = 0
    while address_len < min(2, len(text)) and text[address_len].isdigit():
        address_len += 1
    if address_len == 0:
        raise AL1000SafeError(f"Missing address in the response: {text!r}")
    if address_len >= len(text):
        raise AL1000SafeError(f"Missing status after the address: {text!r}")

    address = int(text[:address_len])
    if address > ADDRESS_MAX:
        raise AL1000SafeError(
            f"Address out of range 0..{ADDRESS_MAX}: {address}")
    status = text[address_len]
    data = text[address_len + 1:]

    alarm = None
    error = None
    if status == "A":
        # The alarm format per the protocol: A? + the alarm code.
        alarm_data = data[1:] if data.startswith("?") else data
        if not alarm_data:
            raise AL1000SafeError(
                "The alarm response carries no alarm code")
        alarm = alarm_data[0]
    elif status not in STATUS:
        raise AL1000SafeError(
            f"Unknown status {status!r} in the response {text!r}")
    elif data.startswith("?"):
        error_code = data[1:].strip()
        error = COMMAND_ERRORS.get(error_code, error_code) \
            if error_code else "?"

    return SafeResponse(address, status, data, alarm, error)


def safe_frame_complete(buffer: bytes) -> bool:
    """Does the buffer start with a complete frame (further bytes
    allowed)?

    The function checks the boundary of the FIRST frame. Once
    detected, take `buffer[:1 + buffer[1]]` and keep the remaining
    bytes for further parsing.
    """
    if not isinstance(buffer, (bytes, bytearray, memoryview)):
        return False
    buffer = bytes(buffer)
    if len(buffer) < 2 or buffer[0] != STX:
        return False

    length = buffer[1]
    if length < MIN_SAFE_LENGTH:
        return False
    expected_total = 1 + length  # STX + `length` bytes of the packet
    if len(buffer) < expected_total:
        return False
    return buffer[expected_total - 1] == ETX


def extract_safe_frame(buffer: bytes) -> tuple[bytes, bytes]:
    """Extract the first complete, valid frame and return the rest
    of the buffer."""
    if not safe_frame_complete(buffer):
        raise AL1000SafeError("No complete frame at the buffer start")
    buffer = bytes(buffer)
    frame_end = 1 + buffer[1]
    frame, remainder = buffer[:frame_end], buffer[frame_end:]
    ok, reason = validate_frame(frame)
    if not ok:
        raise AL1000SafeError(reason)
    return frame, remainder


if __name__ == "__main__":
    # An independent vector from the manufacturer's instruction.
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

    # A response with address 0 and a non-zero address.
    response = parse_safe_response(make_frame(b"0I"))
    assert (response.address, response.status) == (0, "I")
    response = parse_safe_response(make_frame(b"12I"))
    assert (response.address, response.status) == (12, "I")

    # The address in the response is required.
    try:
        parse_safe_response(make_frame(b"I"))
    except AL1000SafeError:
        pass
    else:
        raise AssertionError("A response without an address must be rejected")

    # An alarm.
    response = parse_safe_response(make_frame(b"0A?S"))
    assert response.is_alarm and response.alarm == "S"

    # CRC and length must be checked.
    invalid_crc = bytearray(make_frame(b"0I"))
    invalid_crc[-3] ^= 0x01
    assert not is_valid_frame(invalid_crc)

    invalid_length = bytearray(make_frame(b"0I"))
    invalid_length[1] += 1
    assert not is_valid_frame(invalid_length)

    # Fragmented reception and several frames in one buffer.
    first = make_frame(b"0I")
    second = make_frame(b"0P")
    assert not safe_frame_complete(first[:-1])
    extracted, rest = extract_safe_frame(first + second)
    assert extracted == first and rest == second
    extracted2, rest2 = extract_safe_frame(rest)
    assert extracted2 == second and rest2 == b""

    # The address must not be silently omitted for a pump != 0.
    try:
        build_safe_command(12, "VER", with_address=False)
    except AL1000SafeError:
        pass
    else:
        raise AssertionError("A non-zero address must not be omitted")

    print("protocol_al1000_safe: OK")