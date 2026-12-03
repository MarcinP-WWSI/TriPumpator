"""Testy P11EliteDriver — przeniesione wprost z __main__.

FakeP11 jako klasa modułowa (instancja w fixture — świeża per test).
"""

from __future__ import annotations

import pytest

from core.pump.base import Op, PumpCommandError
from core.pump.models.p11elite import P11EliteDriver, parse_ttime


class FakeP11:
    """Pump 11 do testów drivera w izolacji (identyczny z __main__)."""

    def __init__(self):
        self.sent: list[str] = []
        self.running = False
        self.direction = "INF"
        self.diameter = 14.43
        self.rate = (90.0, "m/h")
        self.target: tuple[float, str] | None = None
        self.ttime_s: float | None = None
        self.force = 30.0
        self.disp_fl = 5e11
        self.stall = False
        self.echo = True

    def request(self, frame, terminator=None, until=None):
        cmd = frame.decode("ascii").strip()
        self.sent.append(cmd)
        lines: list[str] = []

        # 1. najpierw EFEKT komendy — jak w realnej pompie
        if cmd == "echo off":
            self.echo = False
        elif cmd == "ver":
            lines = ["11 Elite 2.0.0.0"]
        elif cmd == "diameter":
            lines = [f"{self.diameter:.4f} mm"]
        elif cmd.startswith("diameter "):
            self.diameter = float(cmd.split()[1])
        elif cmd == "irate":
            lines = [f"{self.rate[0]:g} {self.rate[1]}"]
        elif cmd == "irate lim":
            lines = ["25.05 n/min to 26.02 m/min"]
        elif cmd.startswith("irate ") and len(cmd.split()) == 3:
            parts = cmd.split()
            self.rate = (float(parts[1]), parts[2])
        elif cmd == "force":
            lines = [f"{self.force:g}%"]
        elif cmd.startswith("force "):
            self.force = float(cmd.split()[1])
        elif cmd == "tvolume":
            lines = [f"{self.target[0]:g} {self.target[1]}"
                     if self.target else "Target volume not set"]
        elif cmd.startswith("tvolume "):
            _, v, u = cmd.split()
            self.target = (float(v), u)
        elif cmd == "ctvolume":
            self.target = None
        elif cmd == "ttime":
            if self.ttime_s is None:
                lines = ["Target time not set"]
            elif self.ttime_s >= 3600:
                h = int(self.ttime_s // 3600)
                m = int(self.ttime_s % 3600 // 60)
                s = int(self.ttime_s % 60)
                lines = [f"{h:02d}:{m:02d}:{s:02d}"]
            else:
                lines = [f"{self.ttime_s:g} seconds"]
        elif cmd.startswith("ttime "):
            self.ttime_s = float(cmd.split()[1])
        elif cmd == "cttime":
            self.ttime_s = None
        elif cmd in ("irun", "wrun"):
            self.running = True
            self.direction = "INF" if cmd == "irun" else "WDR"
        elif cmd == "rrun":
            self.direction = ("WDR" if self.direction == "INF"
                              else "INF")
            self.running = True
        elif cmd == "stop":
            self.running = False
        elif cmd == "cvolume":
            self.disp_fl = 0
        elif cmd == "status":
            vol = 1.0 if self.rate[1].startswith("m") else 1e-3
            per_h = 3600.0 if self.rate[1].endswith("h") else 60.0
            rate_fl = int(self.rate[0] * vol * 1e12 / per_h)
            f1 = ("I" if self.running and self.direction == "INF"
                  else "W" if self.running
                  else "i" if self.direction == "INF" else "w")
            flags = " ".join([f1, ".", "S" if self.stall else ".",
                              ".", f1, "."])
            lines = [f"{rate_fl} 1000 {int(self.disp_fl)} {flags}"]

        # 2. dopiero TERAZ prompt — stan PO komendzie
        if self.stall:
            prompt = "*"
        elif self.running:
            prompt = ">" if self.direction == "INF" else "<"
        else:
            prompt = ":"

        data = b"".join(b"\n" + l.encode() + b"\r" for l in lines) \
            + b"\n" + prompt.encode() + b"\r"
        if self.echo:
            data = b"\n" + cmd.encode() + b"\r" + data
        return data


@pytest.fixture
def pump():
    t = FakeP11()
    return P11EliteDriver(t), t


def test_parse_ttime():
    """Oba formaty manuala + garbage."""
    assert parse_ttime("3600 seconds") == 3600.0
    assert parse_ttime("45.5 seconds") == 45.5
    assert parse_ttime("1 second") == 1.0
    assert parse_ttime("01:30:00") == 5400.0
    assert parse_ttime("00:00:59") == 59.0
    assert parse_ttime("garbage") is None
    assert parse_ttime("Target time not set") is None


def test_identify(pump):
    """1. echo off + ver + sync DIA/TVOL/TTIME/IRATE/FORCE/LIM."""
    d, t = pump
    assert d.query_version() == "11 Elite 2.0.0.0"
    assert t.sent == ["echo off", "ver", "diameter", "tvolume", "ttime",
                      "irate", "force", "irate lim"]
    assert not t.echo
    assert d._diameter == 14.43 and d._target is None
    assert d._target_time is None
    assert d._force == 30.0                    # z pompy, nie domyślny
    assert d._rate == 90.0 and d._rate_unit == "mL/h"
    assert abs(d._min_ml_h - 1.503e-3) < 1e-6
    assert abs(d._max_ml_h - 1561.2) < 1e-6


def test_set_rate_dual(pump):
    """2. Jedna wartość GUI -> irate + wrate; µL/μ normalizacja."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=250, unit="mL/h")
    assert t.sent[-2:] == ["irate 250 m/h", "wrate 250 m/h"]
    d.execute(Op.SET_RATE, value=120000, unit="μL/h")
    assert t.sent[-2:] == ["irate 120000 u/h", "wrate 120000 u/h"]


def test_validate_rate_from_lim(pump):
    """3. Walidacja z 'irate lim'."""
    d, t = pump
    d.query_version()
    assert d.validate_rate(26.0, "mL/min") is None
    assert d.validate_rate(27.0, "mL/min") is not None
    assert d.validate_rate(0.0001, "mL/h") is not None
    assert d.validate_rate(1.0, "L/h") is not None


def test_start_and_direction_in_run(pump):
    """4. START w INF; zmiana kierunku w biegu przez rrun."""
    d, t = pump
    d.query_version()
    d.execute(Op.START)
    assert t.sent[-1] == "irun" and d._running
    d.execute(Op.SET_DIRECTION, direction="WDR")
    assert t.sent[-1] == "rrun" and d._direction == "WDR"


def test_poll_status(pump):
    """5. POLL: status + dispensed z fL + cache (rate jawnie ustawiony)."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=120, unit="mL/h")   # kontekst jawnie
    d.execute(Op.START)
    d.execute(Op.SET_DIRECTION, direction="WDR")
    st = d.poll()
    assert st.running and st.direction == "WDR"
    assert st.rate == 120.0 and st.rate_unit == "mL/h"
    assert abs(st.dispensed - 0.5) < 1e-9
    assert st.force == 30.0 and st.target_time is None


def test_stop_and_idle_direction(pump):
    """6. STOP; kierunek na postoju = tylko cache (bez komendy)."""
    d, t = pump
    d.query_version()
    d.execute(Op.START)
    d.execute(Op.STOP)
    assert t.sent[-1] == "stop" and not d._running
    d.execute(Op.SET_DIRECTION, direction="INF")
    assert t.sent[-1] == "stop"          # NIC nie poszło
    d.execute(Op.START)
    assert t.sent[-1] == "irun"
    d.execute(Op.STOP)


def test_target_volume(pump):
    """7. Target volume: mL, µL, 0 = praca ciągła."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_TARGET_VOLUME, volume=12.5, unit="mL")
    assert t.sent[-1] == "tvolume 12.5 m"
    d.execute(Op.SET_TARGET_VOLUME, volume=500, unit="µL")
    assert t.sent[-1] == "tvolume 500 u"
    d.execute(Op.SET_TARGET_VOLUME, volume=0)
    assert t.sent[-1] == "ctvolume" and d._target is None


def test_target_time(pump):
    """7b. Target time: set/odczyt w obu formatach; bez zjadania '01:'."""
    d, t = pump
    d._req("echo off")
    d.execute(Op.SET_TARGET_TIME, seconds=90)
    assert t.sent[-1] == "ttime 90" and d._target_time == 90.0
    d._sync_target()
    assert d._target_time == 90.0        # odczyt: '90 seconds'
    t.ttime_s = 5400.0
    d._sync_target()
    assert d._target_time == 5400.0     # odczyt: '01:30:00'
    body, _ = d._req("ttime")
    assert body == ["01:30:00"]          # regresja: nie prefiks adresu


def test_diameter_resync(pump):
    """8. Średnica + re-sync (rate/target/limits); force NIE zależne."""
    d, t = pump
    d.query_version()
    t.ttime_s = 90.0
    d.execute(Op.SET_DIAMETER, mm=20.0)
    assert t.sent[-5:] == ["diameter 20", "irate", "tvolume", "ttime",
                           "irate lim"]
    assert d._diameter == 20.0
    assert d._force == 30.0             # force nietknięte przez DIA


def test_diameter_resyncs_rate_cache(pump):
    """8b. Cache rate odświeżany z pompy po DIA."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_RATE, value=120000, unit="µL/h")   # fake trzyma to
    d._rate = 250.0                                    # "zmyślony" cache
    d.execute(Op.SET_DIAMETER, mm=26.59)
    assert d._rate == 120.0            # 120000 µL/h -> sync z pompy


def test_force(pump):
    """9. Force: set z walidacją, odczyt z pompy."""
    d, t = pump
    d.query_version()
    d.execute(Op.SET_FORCE, percent=45)
    assert t.sent[-1] == "force 45" and d._force == 45.0
    for bad in (0, 101, -5):
        with pytest.raises(PumpCommandError):
            d.execute(Op.SET_FORCE, percent=bad)
    assert d.poll().force == 45.0


def test_clear_dispensed(pump):
    """10. Zerowanie liczników."""
    d, t = pump
    d.query_version()
    d.execute(Op.CLEAR_DISPENSED)
    assert t.sent[-1] == "cvolume" and t.disp_fl == 0


def test_stall(pump):
    """11. Stall: prompt '*' + flaga S -> alarm, bieg stop."""
    d, t = pump
    d.query_version()
    t.stall = True
    st = d.execute(Op.START)
    assert st.alarm == "S" and not st.running
    t.stall = False
    d.execute(Op.STOP)
    assert d.poll().alarm is None


def test_command_error():
    """12. Błąd komendy -> PumpCommandError z treścią."""
    class BadP11(FakeP11):
        def request(self, frame, **kw):
            return b"\nCommand error:\nUnknown command\n:\r"

    d2 = P11EliteDriver(BadP11())
    with pytest.raises(PumpCommandError) as ei:
        d2.execute(Op.START)
    assert "Command error" in str(ei.value)