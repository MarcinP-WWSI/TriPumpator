"""Pompa demo — generyczny symulator do developmentu bez sprzętu.

Odtwarza zachowania wspólne dla realnych pomp (na wzór AL-1000 i
Pump 11 Elite): liczniki I/W osobno, auto-stop po zadanym wolumenie
(mL/µL) LUB czasie biegu (sekundy), purge maksymalną prędkością,
zerowanie liczników przy zmianie średnicy, jednorazowe alarmy do
testów GUI. Force to pasywny procent (round-trip ustawienia).

Zegar wstrzykiwalny (clock=...) — testy przesuwają czas ręcznie.
"""

from __future__ import annotations

import time

from core.pump.base import (
    BasePumpDriver, Op, PumpCapabilities, PumpStatus, norm_unit,
)


class DemoDriver(BasePumpDriver):
    capabilities = PumpCapabilities(
        name="Pompa demo",
        rate_units=("mL/h", "mL/min", "µL/h", "µL/min"),
        rate_min=0.01,
        rate_max=500.0,
        directions=("INF", "WDR"),
        volume_units=("mL", "µL"),
        target_volume=True,
        target_time=True,
        dispensed_query=True,
        purge=True,
        diameter_setting=True,
        force_setting=True,
        set_rate_while_running=True,
    )

    def __init__(self, transport=None, clock=time.monotonic):
        super().__init__(transport)
        self._clock = clock
        self.rate, self.rate_unit = 100.0, "mL/h"
        self.running, self.purging = False, False
        self.direction = "INF"
        self.target_volume: float | None = None   # wartość w target_unit
        self.target_unit = "mL"
        self.target_time: float | None = None     # sekundy
        self.force: float | None = None           # procent
        self.diameter: float | None = None
        self.disp: dict[str, float] = {"INF": 0.0, "WDR": 0.0}   # w mL
        self._run_seconds = 0.0                   # czas biegu (pauza mrozi)
        self._pending_alarm: str | None = None
        self._t = clock()

    # ------------------------------------------------------------- narzędzia

    def inject_alarm(self, code: str) -> None:
        """Podrzuć alarm — pokaże się w następnej odpowiedzi (testy GUI)."""
        self._pending_alarm = code

    # ------------------------------------------------------------ cykl czasu

    def _rate_ml_per_h(self) -> float:
        """Rate w mL/h (liczniki trzymamy w mL — wspólny mianownik)."""
        rate = self.capabilities.rate_max if self.purging else self.rate
        u = norm_unit(self.rate_unit)
        if "µL" in u:
            rate /= 1000.0
        if u.endswith("/min"):
            rate *= 60.0
        return rate

    def _target_ml(self) -> float | None:
        if self.target_volume is None:
            return None
        return self.target_volume / 1000.0 \
            if self.target_unit == "µL" else self.target_volume

    def _tick(self) -> None:
        now = self._clock()
        dt = now - self._t
        self._t = now

        if self.running and dt > 0:
            self._run_seconds += dt
            self.disp[self.direction] += \
                self._rate_ml_per_h() * dt / 3600.0
            t_ml = self._target_ml()
            hit_vol = (t_ml is not None
                       and self.disp[self.direction] >= t_ml)
            hit_time = (self.target_time is not None
                        and self._run_seconds >= self.target_time)
            if hit_vol or hit_time:
                self.running, self.purging = False, False

    def _status(self) -> PumpStatus:
        st = PumpStatus(
            running=self.running,
            direction=self.direction,
            rate=self.rate,
            rate_unit=norm_unit(self.rate_unit),
            target_volume=self.target_volume,
            target_volume_unit=self.target_unit,
            target_time=self.target_time,
            force=self.force,
            diameter=self.diameter,
            dispensed=self.disp[self.direction],
            dispensed_unit="mL",
            alarm=self._pending_alarm,
        )
        self._pending_alarm = None
        return st

    # ------------------------------------------------------------- API drivera

    def query_version(self) -> str:
        return "DEMO-1.0"

    def execute(self, op: Op, **kw) -> PumpStatus:
        self._tick()
        match op:
            case Op.START:
                self.running = True
            case Op.STOP:
                self.running, self.purging = False, False
            case Op.PURGE:
                self.running, self.purging = True, True
            case Op.SET_RATE:
                unit = norm_unit(kw.get("unit", self.rate_unit))
                if unit not in self.capabilities.rate_units:
                    raise ValueError(f"nieobsługiwana jednostka: {unit}")
                self.rate, self.rate_unit = float(kw["value"]), unit
            case Op.SET_DIRECTION:
                if kw["direction"] not in self.capabilities.directions:
                    raise ValueError(f"kierunek: {kw['direction']}")
                self.direction = kw["direction"]
            case Op.SET_TARGET_VOLUME:
                unit = norm_unit(kw.get("unit", self.target_unit))
                if unit not in self.capabilities.volume_units:
                    raise ValueError(f"jednostka objętości: {unit}")
                v = float(kw["volume"])
                self.target_volume = v if v > 0 else None  # 0 = ciągła
                self.target_unit = unit
            case Op.SET_TARGET_TIME:
                secs = float(kw["seconds"])
                if secs < 0:
                    raise ValueError(f"czas ujemny: {secs}")
                self.target_time = secs if secs > 0 else None
                self._run_seconds = 0.0
            case Op.SET_FORCE:
                pct = float(kw["percent"])
                lo, hi = self.capabilities.force_range
                if not lo <= pct <= hi:
                    raise ValueError(f"siła poza zakresem {lo}-{hi}%")
                self.force = pct
            case Op.SET_DIAMETER:
                self.diameter = float(kw["mm"])
                self.disp = {"INF": 0.0, "WDR": 0.0}   # jak realne pompy
            case Op.CLEAR_DISPENSED:
                self.disp = {"INF": 0.0, "WDR": 0.0}
                self._run_seconds = 0.0
            case Op.POLL:
                pass
            case _:
                raise ValueError(op)
        return self._status()

    def poll(self) -> PumpStatus | None:
        return self.execute(Op.POLL)

