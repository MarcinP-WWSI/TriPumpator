"""Serial transport: COM port -> a USB-to-RS-232 adapter -> the
pump.

The layer deliberately knows no pump protocol: the terminator,
baud and frame parameters (8N1 etc.) are given by the driver when
the transport is created.

Contract with the layer above (the driver):
    request(frame) -> bytes   the full response with the terminator
    request(frame) -> None    no response within the timeout
    request(frame) -> raises TransportError  the port is dead (USB
                                             unplugged, held by
                                             another process)

Called exclusively from the pump's worker thread (blocking I/O is
OK).
"""

from __future__ import annotations

import sys
import time

import serial


class TransportError(Exception):
    """The serial port is inactive — needs reopen() or a user
    decision."""


class SerialTransport:
    """One COM port. One pump. A blocking request/response."""

    def __init__(
        self,
        port: str,
        baudrate: int = 19200,
        bytesize: int = serial.EIGHTBITS,
        parity: str = serial.PARITY_NONE,
        stopbits: float = serial.STOPBITS_ONE,
        terminator: bytes = b"\x03",   # AL-1000: ETX; model B/C: other
        timeout: float = 1.0,
        write_timeout: float = 1.0,
    ):
        self.port = port
        self.terminator = terminator
        self._timeout = timeout
        self._conf = dict(
            baudrate=baudrate, bytesize=bytesize, parity=parity,
            stopbits=stopbits, timeout=timeout, write_timeout=write_timeout,
        )
        self._ser = serial.Serial(port=port, **self._conf)

    # ---------------------------------------------------------------- API

    def request(self, frame: bytes, terminator: bytes | None = None,
                until=None) -> bytes | None:
        """Send a frame, collect the response.

        Two modes (the model driver chooses):
          terminator (the constructor default): the response is
            closed by a byte sequence — a framed protocol
            (AL-1000: ETX).
          until: callable(data: bytes) -> bool — read until the
            condition holds on the whole buffer (Pump 11: the last
            line = a prompt). until takes priority over the
            terminator.

        None = silence within the timeout (pump busy / wrong mode).
        TransportError = the port is dead (USB unplugged).
        """
        term = terminator or self.terminator
        deadline = time.monotonic() + self._timeout
        try:
            self._ser.reset_input_buffer()
            self._ser.write(frame)
            buf = bytearray()
            while True:
                if until is not None:
                    if until(bytes(buf)):
                        return bytes(buf)
                elif term in buf:
                    return bytes(buf[: buf.index(term) + len(term)])
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._ser.timeout = remaining
                chunk = self._ser.read(64)
                if not chunk:
                    return None
                buf += chunk
        except serial.SerialException as e:
            raise TransportError(f"port {self.port} inactive: {e}") from e

    def reopen(self) -> None:
        """Try to revive the port (after a USB unplug/replug)."""
        try:
            self._ser.close()
        except serial.SerialException:
            pass
        try:
            self._ser = serial.Serial(port=self.port, **self._conf)
        except serial.SerialException as e:
            raise TransportError(f"reopen {self.port}: {e}") from e

    def close(self) -> None:
        try:
            self._ser.close()
        except serial.SerialException:
            pass

    def __enter__(self) -> "SerialTransport":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ------------------------------------------------------------------ tool
if __name__ == "__main__":
    # A cable/pump test in the spirit of "Getting Started With
    # RS-232" from the manual:
    #   uv run core/transport/serial_port.py COM3      (address 0, 19200)
    #   uv run core/transport/serial_port.py /dev/ttyUSB0 9600 1
    # sends VER to the given address and prints the raw + parsed
    # response.
    from core.transport.protocol_al1000 import (
        AL1000CommError, build_command, parse_response,
    )
    import serial.tools.list_ports

    if len(sys.argv) < 2:
        print("system COM ports:")
        for p in serial.tools.list_ports.comports():
            print(f"  {p.device}  {p.description}")
        print("usage: serial_port.py <PORT> [BAUD] [ADDR] [CMD]")
        sys.exit(0)

    port = sys.argv[1]
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 19200
    addr = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    cmd = sys.argv[4] if len(sys.argv) > 4 else "VER"

    frame = build_command(addr, cmd)
    print(f"-> {port} @{baud}: {frame!r}")
    try:
        with SerialTransport(port, baudrate=baud) as t:
            reply = t.request(frame)
    except (TransportError, serial.SerialException) as e:
        sys.exit(f"PORT ERROR: {e}")

    if reply is None:
        sys.exit("no response (check: address, baud, cable, power)")
    print(f"<- {reply!r}")
    try:
        r = parse_response(reply)
        print(f"   address={r.address} status={r.status} "
              f"({r.status_text})  data={r.data!r}")
    except AL1000CommError as e:
        sys.exit(f"the response fails parsing: {e}")