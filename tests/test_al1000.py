"""Testy AL1000Driver — przeniesione wprost z __main__ (12 scenariuszy).

FakeTransport jako FABRYKA (fixture) — świeża instancja per test;
lekcje z epopei: stan współdzielony między testami = pad w drugim.
"""

from __future__ import annotations

import pytest

from core.pump.base import Op, PumpCommandError
from core.pump.models.al1000 import AL1000Driver, _fmt
from core.transport.protocol_al1000 import STX, ETX


class FakeTransport:
    """Minimalny AL-1000 do testów drivera w izolacji (identyczny z
    poprzednim blokiem __main__ — bez zmian zachowania)."""

    def __init__(self):
        self.sent, self.running = [], False
        self.direction = "INF"
        self.diameter = 14.43
        self.target = 10.5          # mL (fake raportuje zawsze ML)
        self.disp = {"I": 0.500, "W": 0.200}
        self.alarm_next = False
        self.saf_next = None  # A?T na żądanie (symulacja SAF)
        self.saf = 10  # domyślny SAF pompy (query zwraca)

    def request(self, frame):
        text = frame.decode("ascii").strip()
        assert text.startswith("0"), f"zły adres: {text!r}"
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
            return r("?T", status="A")  # A?T: timeout komunikacji SAF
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
        if cmd in ("RUN", "PUR"):
            self.running = True
            return r(status="I")
        if cmd == "STP":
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
        return r(status=st)             # RAT itd. — akceptacja


@pytest.fixture
def pump():
    """Świeży driver+fake per test."""
    t = FakeTransport()
    return AL1000Driver(t), t


def test_identify(pump):
    """1. VER + sync DIR/DIA/SAF/VOL (cache dla GUI)."""
    d, t = pump
    assert d.query_version() == "NEAL1000V2.2"
    assert t.sent == ["VER", "DIR", "DIA", "SAF", "VOL"]
    assert d._direction == "INF"
    assert d._diameter == 14.43
    assert d._target_volume == 10.5 and d._vol_unit == "mL"
    assert d._safety_timeout == 10  # SAF z syncu


def test_saf_arming_and_rat_c(pump):
    """2. STOP -> SAF 0 przed STP; START -> SAF przed RUN; RAT C w biegu."""
    d, t = pump
    d.execute(Op.SET_RATE, value=250, unit="mL/h")
    assert t.sent[-1] == "RAT 250 MH"
    d.execute(Op.START)
    assert t.sent[-2:] == ["SAF 10", "RUN"]
    d.execute(Op.SET_RATE, value=125.5, unit="μL/min")  # μ -> norm
    assert t.sent[-1] == "RAT C 125.5 UM"
    d.execute(Op.STOP)
    assert t.sent[-2:] == ["SAF 0", "STP"]


def test_number_format():
    """3. Format liczb: max 4 cyfry, max 3 po kropce."""
    assert _fmt(0.033) == "0.033" and _fmt(1000) == "1000"
    for bad in (12345, 9999.9, -1):
        with pytest.raises(PumpCommandError):
            _fmt(bad)


def test_dia_set_resyncs_vol(pump):
    """4. DIA set: cache średnicy + odświeżenie VOL z pompy."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_DIAMETER, mm=14.43)
    assert t.sent[-2] == "DIA 14.43" and t.sent[-1] == "VOL"
    assert d._diameter == 14.43 and d._target_volume == 10.5


def test_target_volume_units(pump):
    """5. Target w µL; 0 = praca ciągła."""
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
    """6. Limity wg Appendix A (Ø14.43)."""
    d, t = pump
    d.query_version()
    assert d.validate_rate(370.0, "mL/h") is None
    assert d.validate_rate(380.0, "mL/h") is not None
    assert d.validate_rate(2.0, "mL/min") is None
    assert d.validate_rate(0.001, "mL/h") is not None


def test_poll_status(pump):
    """7. Poll: bieg + dispensed + średnica z cache (bieg jawnie)."""
    d, t = pump
    d.query_version()
    d.execute(Op.START)
    assert t.sent[-2:] == ["SAF 10", "RUN"]  # bieg wraca (z SAF)
    st = d.poll()
    assert st.running and st.direction == "INF"
    assert st.dispensed == 0.500 and st.dispensed_unit == "mL"
    assert st.diameter == 14.43


def test_alarm_blocks_command_not_safety(pump):
    """8. Zwykły alarm (stall): blokuje komendę, NIE jest safety fault."""
    d, t = pump
    d.query_version()
    d.execute(Op.START)
    t.alarm_next = True
    # alarm_next konsumuje PIERWSZĄ ramkę — SET_RATE/RAT (bez pary
    # SAF), bo STOP to para "SAF 0"+STP i alarm zjadałby SAF-0, nie STP
    st = d.execute(Op.SET_RATE, value=300, unit="mL/h")
    assert st.alarm == "S" and st.running is False  # RAT zablokowany
    assert t.running  # pompa dalej pompuje
    assert st.safety_fault is False  # zwykły alarm ≠ safety fault
    st = d.poll()  # DIS potwierdza alarm
    assert st.alarm is None and st.running
    assert st.safety_fault is False


def test_stop_clears_dispensed(pump):
    """9. Prawdziwy stop (SAF 0 + STP) + czyszczenie liczników."""
    d, t = pump
    d.query_version()
    d.execute(Op.STOP)
    assert t.sent[-2:] == ["SAF 0", "STP"] and not t.running
    d.execute(Op.CLEAR_DISPENSED)
    assert t.sent[-2:] == ["CLD INF", "CLD WDR"]
    st = d.poll()
    assert not st.running and st.dispensed == 0.0


def test_command_error_raises():
    """10. Błąd komendy -> wyjątek z kodem."""
    class _BadTransport(FakeTransport):
        def request(self, frame):
            return bytes([STX]) + b"0S?NA" + bytes([ETX])

    d2 = AL1000Driver(_BadTransport())
    with pytest.raises(PumpCommandError) as ei:
        d2.execute(Op.START)
    assert "NA" in str(ei.value)


def test_caps_declarative():
    """11. Deklaratywne: target czasu i siły — brak w protokole AL-1000."""
    assert AL1000Driver.capabilities.target_time is False
    assert AL1000Driver.capabilities.force_setting is False


def test_saf_full_cycle(pump):
    """12. SAF: uzbrojenie/rozbrojenie, A?T => safety_fault (sticky),
    SET_SAFETY_TIMEOUT z konfigu, czyszczenie fault przez SAF 0."""
    d, t = pump
    d.query_version()
    assert d._safety_timeout == 10  # sync SAF przy identify
    d.execute(Op.START)
    assert t.sent[-2:] == ["SAF 10", "RUN"]
    d.execute(Op.STOP)
    assert t.sent[-2:] == ["SAF 0", "STP"]

    d.execute(Op.SET_SAFETY_TIMEOUT, seconds=5)
    assert t.sent[-1] == "SAF 5" and d._safety_timeout == 5
    d.execute(Op.START)
    assert t.sent[-2:] == ["SAF 5", "RUN"]  # nadpisany z konfigu

    # A?T: pompa wyłączona przez SAF — rozpoznanie + sticky
    t.saf_next = "A?T"
    st = d.poll()
    assert st.safety_fault is True  # rozpoznanie safety!
    assert st.running is False  # pompa stoi (A = nie biegnie)
    st = d.poll()  # komunikacja wróciła
    assert st.safety_fault is True  # sticky do rozbrojenia

    # rozbrojenie (STOP = SAF 0) czyści fault
    d.execute(Op.STOP)
    assert d.poll().safety_fault is False