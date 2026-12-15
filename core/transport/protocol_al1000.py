"""WPI AL-1000 RS-232 protocol — Basic mode (manual, p. 31).

Master-slave: the pump responds only to a command. We play Basic
mode only (SAF 0); Safe mode (CRC16 + timeout + auto-alarms) is
deliberately not handled here — see "RS-232 Protocol: Safe Mode"
(protocol_al1000_safe).

Module contract:
    build_command(address, command) -> bytes      a command to the pump
    parse_response(frame) -> AL1000Response      the pump's response
"""

from __future__ import annotations

from dataclasses import dataclass

# Control bytes of the frame (manual: "RS-232 Protocol: Basic Mode")
STX, ETX, CR = 0x02, 0x03, 0x0D

ADDRESS_MAX = 99  # <address> => 0..99

# <prompt> => I | W | S | P | T | U (manual: common Basic/Safe syntax)
STATUS = {
    "I": "infusing",
    "W": "withdrawing",
    "S": "program stopped",
    "P": "program paused",
    "T": "timed pause",
    "U": "waiting for trigger",
}

# <alarm type> => R | S | T | E | O (manual: "Command Errors and Alarms")
ALARMS = {
    "R": "power reset",
    "S": "motor STALL",
    "T": "communication timeout (Safe mode)",
    "E": "pumping program error",
    "O": "phase number out of range",
}

# <error> => empty | NA | OOR | COM | IGN (manual: "Command Errors")
COMMAND_ERRORS = {
    "": "command not recognized",
    "NA": "command not applicable in this pump state",
    "OOR": "value out of range",
    "COM": "corrupted packet",
    "IGN": "ignored (a new program phase started)",
}


class AL1000CommError(Exception):
    """A frame or response non-compliant with the AL-1000
    protocol."""


@dataclass(frozen=True)
class AL1000Response:
    """A parsed response: STX <address><status>[<data>] ETX."""

    address: int
    status: str              # a STATUS key or "A" (an alarm frame)
    data: str                # the raw <data> (after address and status)
    alarm: str | None = None # the alarm code ("S", "R", ...) when status == "A"
    error: str | None = None # the error code ("OOR", "NA", "", ...) when data is "?..."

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

    @property
    def error_text(self) -> str | None:
        if not self.is_error:
            return None
        return COMMAND_ERRORS.get(self.error, self.error)


def build_command(address: int, command: str = "") -> bytes:
    """A Basic mode command frame: <address><COMMAND><CR>.

    An empty command = a status query ("A packet without a command
    is interpreted as a status query"). The pump itself strips
    spaces and uppercases — we do it anyway, to be predictable.
    """
    if not 0 <= address <= ADDRESS_MAX:
        raise AL1000CommError(
            f"address out of range 0..{ADDRESS_MAX}: {address}")
    cmd = command.strip().upper()
    try:
        return f"{address}{cmd}".encode("ascii") + bytes([CR])
    except UnicodeEncodeError as e:
        raise AL1000CommError(
            f"command contains non-ASCII characters: {command!r}") from e


def parse_response(frame: bytes) -> AL1000Response:
    """Parse the pump's response; raises AL1000CommError on a bad
    structure.

    The rule: strict structure (STX/ETX, address, a known status
    char), a lenient payload (an unknown error/alarm code passes
    as the raw code with a placeholder text).
    """
    if len(frame) < 4 or frame[0] != STX or frame[-1] != ETX:
        raise AL1000CommError(f"bad frame: {frame!r}")

    payload = frame[1:-1].decode("ascii", errors="replace")

    # <address> => <n> [<n>] — one or two digits
    i = 0
    while i < 2 and i < len(payload) and payload[i].isdigit():
        i += 1
    if i == 0 or i >= len(payload):
        raise AL1000CommError(f"missing address or status: {payload!r}")

    address, status, data = int(payload[:i]), payload[i], payload[i + 1:]

    alarm = None
    error = None
    if status == "A":
        # <alarm> => A ? <alarm type>
        raw = data[1:] if data.startswith("?") else data
        alarm = raw[:1] or "?"
    elif status not in STATUS:
        raise AL1000CommError(f"unknown status char: {payload!r}")
    elif data.startswith("?"):
        # <command error> => ? <error>
        error = data[1:].strip()

    return AL1000Response(address, status, data, alarm=alarm, error=error)