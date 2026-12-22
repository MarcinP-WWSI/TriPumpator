"""AL1000Driver tests — ported from __main__ (12 scenarios) + the
idempotent STOP + Safe Mode + the EMULATED purge + the PLAIN-RAT
hardware finding.

FakeTransport as a FACTORY (fixture) — a fresh instance per test;
the epics lesson: state shared between tests = a pad in the second.
The fake mirrors the REAL firmware findings: PUR answers a bare
'?' (the driver never sends it — purge is emulated) and the RAT
C/I qualifiers would too (the driver sends PLAIN RAT only).
"""

from __future__ import annotations

import pytest

from core.pump.base import Op, PumpCommandError
from core.pump.models.al1000 import AL1000Driver, _fmt
from core.transport.protocol_al1000 import STX, ETX


class FakeTransport:
    """A minimal AL-1000 for driver tests in isolation."""

    def __init__(self):
        self.sent, self.running = [], False
        self.direction = "INF"
        self.diameter = 14.43
        self.target = 10.5          # mL (the fake always reports ML)
        self.disp = {"I": 0.500, "W": 0.200}
        self.alarm_next = False
        self.saf_next = None  # A?T on demand (a SAF simulation)
        self.saf = 10  # the fake pump's default SAF (query returns it)

    def request(self, frame):
        text = frame.decode("ascii").strip()
        assert text.startswith("0"), f"bad address: {text!r}"
        cmd = text[1:]
        self.sent.append(cmd)

        def r(data="", status="S"):
            return (bytes([STX]) + f"0{status}{data}".encode()
                    + bytes([ETX]))

        st = "I" if self.running else "S"
        if self.alarm_next:
            self.alarm_next = False
            return r("?S", status="A")
        if self.saf_next is not None:
            self.saf_next = None
            return r("?T", status="A")  # A?T: SAF comms timeout
        if cmd == "":
            return r(status=st)
        if cmd == "VER":
            return r("NEAL1000V2.2")
        if cmd == "DIR":
            return r(self.direction)
        if cmd == "DIS":
            return r(f"I{self.disp['I']:.3f}"
                     f"W{self.disp['W']:.3f}ML", st)
        if cmd.startswith("DIA"):
            if len(cmd) > 3:            # set: "DIA 14.43"
                self.diameter = float(cmd.split()[1])
                return r(status=st)
            return r(f"{self.diameter:g}", st)      # query
        if cmd.startswith("VOL"):
            if len(cmd) > 3:            # set: "VOL 0.5"
                self.target = float(cmd.split()[1])
                return r(status=st)
            return r(f"{self.target:g}ML", st)     # query
        if cmd == "RUN":
            self.running = True
            return r(status="I")
        if cmd == "STP":
            if not self.running:
                # the real AL-1000: STP on a standing pump -> ?NA
                return (bytes([STX]) + b"0S?NA" + bytes([ETX]))
            self.running = False
            return r(status="S")
        if cmd.startswith("SAF"):
            parts = cmd.split()
            if len(parts) > 1:
                self.saf = int(parts[1])
                return r(status=st)
            return r(f"{self.saf}", st)  # query
        if cmd == "CLD INF":
            self.disp["I"] = 0.0
        if cmd == "CLD WDR":
            self.disp["W"] = 0.0
        return r(status=st)             # RAT etc. — accepted


@pytest.fixture
def pump():
    """A fresh driver+fake per test."""
    t = FakeTransport()
    return AL1000Driver(t), t


def test_identify(pump):
    """1. VER + sync DIR/DIA/SAF/VOL (a cache for the GUI)."""
    d, t = pump
    assert d.query_version() == "NEAL1000V2.2"
    assert t.sent == ["VER", "DIR", "DIA", "SAF", "VOL"]
    assert d._direction == "INF"
    assert d._diameter == 14.43
    assert d._target_volume == 10.5 and d._vol_unit == "mL"
    assert d._safety_timeout == 10  # SAF from the sync


def test_number_format():
    """3. Number format: max 4 digits, max 3 after the dot."""
    assert _fmt(0.033) == "0.033" and _fmt(1000) == "1000"
    for bad in (12345, 9999.9, -1):
        with pytest.raises(PumpCommandError):
            _fmt(bad)


def test_plain_rat_only(pump):
    """HARDWARE FINDING (the frozen point-1 mystery): this firmware
    rejects the RAT C qualifier with bare '?' — the driver must
    send PLAIN RAT everywhere, including in-run changes."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=250, unit="mL/h")
    assert t.sent[-1] == "RAT 250 MH"
    d.execute(Op.START)
    d.execute(Op.SET_RATE, value=125.5, unit="μL/min")
    assert t.sent[-1] == "RAT 125.5 UM"      # NOT "RAT C 125.5 UM"
    assert not any(c.startswith("RAT C") for c in t.sent)
    d.execute(Op.STOP)


def test_dia_set_resyncs_vol(pump):
    """4. DIA set: the diameter cache + a VOL refresh from the
    pump."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_DIAMETER, mm=14.43)
    assert t.sent[-2] == "DIA 14.43" and t.sent[-1] == "VOL"
    assert d._diameter == 14.43 and d._target_volume == 10.5


def test_target_volume_units(pump):
    """5. Target in µL; 0 = continuous."""
    d, t = pump
    d.query_version()
    st = d.execute(Op.SET_TARGET_VOLUME, volume=500, unit="µL")
    assert t.sent[-1] == "VOL 0.5"
    assert st.target_volume == 0.5 and st.target_volume_unit == "mL"
    assert d._target_volume == 0.5
    d.execute(Op.SET_TARGET_VOLUME, volume=12.5)
    assert t.sent[-1] == "VOL 12.5"
    d.execute(Op.SET_TARGET_VOLUME, volume=0)
    assert t.sent[-1] == "VOL 0" and d._target_volume is None


def test_validate_rate_appendix_a(pump):
    """6. Limits per Appendix A (Ø14.43)."""
    d, t = pump
    d.query_version()
    assert d.validate_rate(370.0, "mL/h") is None
    assert d.validate_rate(380.0, "mL/h") is not None
    assert d.validate_rate(2.0, "mL/min") is None
    assert d.validate_rate(0.001, "mL/h") is not None


def test_poll_status(pump):
    """7. Poll: run + dispensed + diameter from cache (explicit
    run)."""
    d, t = pump
    d.query_version()
    d.execute(Op.START)
    st = d.poll()
    assert st.running and st.direction == "INF"
    assert st.dispensed == 0.500 and st.dispensed_unit == "mL"
    assert st.diameter == 14.43


def test_alarm_blocks_command_not_safety(pump):
    """8. An ordinary alarm (stall): blocks the command, is NOT a
    safety fault."""
    d, t = pump
    d.query_version()
    d.execute(Op.START)
    t.alarm_next = True
    # alarm_next consumes the FIRST frame — SET_RATE/RAT (no SAF
    # pair), because STOP is the pair "SAF 0"+STP and the alarm
    # would eat the SAF-0, not the STP
    st = d.execute(Op.SET_RATE, value=300, unit="mL/h")
    assert st.alarm == "S" and st.running is False  # RAT blocked
    assert t.running  # the pump keeps pumping
    assert st.safety_fault is False  # an ordinary alarm ≠ a safety fault
    st = d.poll()  # DIS confirms the alarm is gone
    assert st.alarm is None and st.running
    assert st.safety_fault is False


def test_stop_idempotent(pump):
    """STP on a pump that is not running -> [NA] swallowed; STOP
    returns the DIS-confirmed status, no AWARIA."""
    d, t = pump
    d.query_version()
    t.running = False            # never started / target reached (T)
    st = d.execute(Op.STOP)
    assert st.running is False
    assert t.sent[-2:] == ["STP", "DIS"]
    # and on a running pump STP still stops the old way:
    t.running = True
    st = d.execute(Op.STOP)
    assert st.running is False and t.sent[-1] == "STP"


def test_purge_emulation(pump):
    """PURGE emulated (the firmware answers bare '?' to PUR):
    save rate -> PLAIN RAT max (Appendix A) -> RUN; STOP restores
    the saved rate. Ø14.43 -> max 370.2 mL/h (4-digit format!)."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=100, unit="mL/h")
    d.execute(Op.PURGE)
    assert t.sent[-2:] == ["RAT 370.2 MH", "RUN"]
    st = d.poll()
    assert st.running and st.rate == 370.2
    d.execute(Op.STOP)
    assert t.sent[-1] == "RAT 100 MH"           # restored, PLAIN
    st = d.poll()
    assert not st.running and st.rate == 100.0


def test_purge_twice_keeps_saved_rate(pump):
    """PURGE during a purge: just RUN again — the SAVED rate is not
    overwritten with the purge rate."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=50, unit="mL/h")
    d.execute(Op.PURGE)
    d.execute(Op.PURGE)
    assert t.sent[-1] == "RUN"
    d.execute(Op.STOP)
    assert t.sent[-1] == "RAT 50 MH"


def test_purge_needs_diameter(pump):
    """No diameter (never synced) -> purge refuses, nothing sent."""
    d, t = pump
    d._diameter = None
    with pytest.raises(PumpCommandError):
        d.execute(Op.PURGE)
    assert t.sent == []            # nothing on the wire


def test_command_error_raises():
    """10. A command error -> an exception with the code."""
    class _BadTransport(FakeTransport):
        def request(self, frame):
            return bytes([STX]) + b"0S?NA" + bytes([ETX])

    d2 = AL1000Driver(_BadTransport())
    with pytest.raises(PumpCommandError) as ei:
        d2.execute(Op.START)
    assert "NA" in str(ei.value)


def test_caps_declarative():
    """11. Declarative: time target and force — absent from the
    AL-1000 protocol; purge IS declared (emulated)."""
    assert AL1000Driver.capabilities.target_time is False
    assert AL1000Driver.capabilities.force_setting is False
    assert AL1000Driver.capabilities.purge is True


def test_saf_arming_removed(pump):
    """In Basic mode no SAF arming at RUN/STOP: clean RUN/STP
    without SAF (the Safe Mode path is exercised by
    test_safe_mode_roundtrip)."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=250, unit="mL/h")
    d.execute(Op.START)
    assert t.sent[-1] == "RUN"          # NOT "SAF 10" + "RUN"
    d.execute(Op.STOP)
    assert t.sent[-1] == "STP"           # NOT "SAF 0" + "STP"


def test_safe_mode_roundtrip():
    """Safe Mode in the driver: CRC frames, SAF armed at RUN,
    disarmed at STOP (the producer's golden-tested grammar)."""
    from core.transport.protocol_al1000_safe import (
        crc16_ccitt, STX as SSTX, ETX as SETX,
    )

    class SafeFake:
        """A Safe transport: records the commands (decrypted to
        text), answers in the Safe grammar (with CRC)."""
        def __init__(self):
            self.sent = []
            self.running = False

        def request(self, frame, terminator=None, until=None):
            text = frame[2:-3].decode("ascii").strip()
            self.sent.append(text)
            data = self._reply_for(text)
            crc = crc16_ccitt(data)
            length = 1 + len(data) + 2 + 1
            return (bytes([SSTX, length]) + data
                    + bytes([(crc >> 8) & 0xFF, crc & 0xFF])
                    + bytes([SETX]))

        def _reply_for(self, text: str) -> bytes:
            if text == "VER":
                return b"0SNEAL1000V2.2"
            if text == "DIR":
                return b"0SINF"
            if text == "DIA":
                return b"0S14.43"
            if text == "SAF":
                return b"0S10"
            if text == "VOL":
                return b"0S10.5ML"
            if text == "RUN":
                self.running = True
                return b"0I"
            if text == "STP":
                self.running = False
                return b"0S"
            return b"0S"

    t = SafeFake()
    d = AL1000Driver(t, safe_mode=True)
    assert d.query_version() == "NEAL1000V2.2"
    d.execute(Op.START)
    assert t.sent[-2:] == ["SAF 10", "RUN"]
    d.execute(Op.STOP)
    assert t.sent[-2:] == ["SAF 0", "STP"]