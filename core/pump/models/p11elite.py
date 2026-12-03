"""Driver Harvard Apparatus Pump 11 Elite (manual 5420-002 Rev 1.0).

Łącze: natywny USB Type B (wirtualny COM, sterownik Harvard USB-CDC
z dołączonej płyty) — adres pompy 0, bez prefiksów. Protokół linii
z promptami (patrz core/transport/protocol_p11.py); transport wołany
z until=response_complete zamiast terminatora.

Ograniczenia modelu odwzorowane w capabilities (GUI dostosowuje się
samo): brak purge, tvolume/ttime w mL/µL/s. GUI ma JEDNO pole rate,
pompa dwie stawki (irate/wrate) — driver ustawia obie tą samą.

Zmiana średnicy kasuje rate/tvolume w pompie (limity zależą od
strzykawki) — po SET_DIAMETER cache odświeżany z pompy. Force jest
od średnicy niezależne.
"""

from __future__ import annotations

import re

from core.pump.base import (
    BasePumpDriver, Op, PumpCapabilities, PumpCommandError, PumpStatus,
    norm_unit,
)
from core.transport.protocol_p11 import (
    GUI_RATE_TO_P11, GUI_VOL_TO_P11, VOL_LETTER_TO_GUI, parse_rate,
    parse_status_line, prompt_of, response_complete, split_lines,
    strip_addr_data,
)

FL_TO_ML = 1e-12          # 1 mL = 1e12 fL (status raportuje femtolitry)
FL_S_TO_ML_H = 3.6e-9    # fL/s -> mL/h

_HMS = re.compile(r"^(\d{1,2}):(\d{1,2}):(\d{1,2})$")
_SECONDS = re.compile(r"^([\d.]+)\s*seconds?$")


def parse_ttime(text: str) -> float | None:
    """Odpowiedź TTIME -> sekundy; oba formaty manuala.

    '# seconds' albo '##:##:##'. None gdy nie sparsowano.
    """
    t = text.strip()
    if m := _HMS.match(t):
        return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    if m := _SECONDS.match(t):
        return float(m[1])
    return None


def _fmt(v: float) -> str:
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return s if s else "0"


class P11EliteDriver(BasePumpDriver):
    capabilities = PumpCapabilities(
        name="Harvard Pump 11 Elite",
        rate_units=("mL/h", "mL/min", "µL/h", "µL/min"),
        rate_min=0.0,
        rate_max=float("inf"),      # limity z 'irate lim' — zależne od strzykawki
        directions=("INF", "WDR"),
        volume_units=("mL", "µL"),
        target_volume=True,
        target_time=True,  # ttime / cttime
        dispensed_query=True,  # status raportuje objętość w fL
        purge=False,  # protokół nie ma odpowiednika purge
        diameter_setting=True,
        diameter_range=(0.103, 50.0),
        force_setting=True,         # komenda FORCE (1-100%)
        force_range=(1.0, 100.0),
        set_rate_while_running=True,
    )

    # USB-CDC: baudrate bez znaczenia; dla opcji RJ-11 wg pompy
    TRANSPORT_CONF = {
        "baudrate": 19200,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "terminator": b"\r",        # nieużywane: driver woła z until=
    }

    def __init__(self, transport):
        super().__init__(transport)
        self._direction = "INF"
        self._running = False
        self._stalled = False
        self._diameter: float | None = None
        self._target: float | None = None
        self._target_unit: str = "mL"
        self._target_time: float | None = None      # sekundy
        self._force: float | None = None            # procent
        self._rate: float | None = None
        self._rate_unit: str = "mL/h"
        self._min_ml_h: float | None = None
        self._max_ml_h: float | None = None

    # ------------------------------------------------------------ rdzeń

    def _req(self, cmd: str) -> tuple[list[str], str]:
        """Komenda -> (linie danych, prompt). Błędy -> PumpCommandError.

        Kierowca mówi do pompy adresem 0 przez USB — odpowiedzi NIE
        mają prefiksu adresu (manual: przy USB prefiks zbędny), więc
        żadnego strip_addr_data tutaj: regex prefiksu.
        myliłby się z linią czasu '01:30:00' (zjadałby '01:').
        Pumpy z adresem != 0 (łańcuch RS-485) to osobny, przyszły tryb.
        """
        data = self.transport.request(cmd.encode("ascii") + b"\r",
                                      until=response_complete)
        if data is None:
            raise TimeoutError(f"Pump 11: brak odpowiedzi na {cmd!r}")
        lines = split_lines(data)
        prompt = prompt_of(lines[-1]) if lines else None
        if prompt is None:
            raise PumpCommandError(f"odpowiedź bez promptu: {lines!r}")
        body = lines[:-1]
        if body and body[0].lower() == cmd.lower():    # echo USB, gdy włączone
            body = body[1:]
        for i, line in enumerate(body):
            low = line.lower()
            if "command error" in low or "argument error" in low:
                msg = body[i + 1].strip() if i + 1 < len(body) else ""
                raise PumpCommandError(f"{cmd!r}: {line} {msg}".strip())
        return body, prompt

    def _apply_prompt(self, prompt: str) -> None:
        if prompt == ">":
            self._running, self._direction, self._stalled = True, "INF", False
        elif prompt == "<":
            self._running, self._direction, self._stalled = True, "WDR", False
        elif prompt == "*":
            self._running, self._stalled = False, True
        else:                                    # ':' idle, 'T*' target
            self._running, self._stalled = False, False

    # ------------------------------------------------------ identyfikacja

    def query_version(self) -> str:
        try:
            self._req("echo off")                 # wyłącz echo USB
        except (TimeoutError, PumpCommandError):
            pass                                  # starsze firmware — trudno
        body, _ = self._req("ver")
        if not body:
            raise PumpCommandError("brak linii wersji")
        self._sync_setup()
        return body[0]

    def _sync_setup(self) -> None:
        body, _ = self._req("diameter")
        if body and (m := re.fullmatch(r"([\d.]+)\s*mm", body[0])):
            self._diameter = float(m[1])
        self._sync_target()
        self._sync_rate()
        self._sync_force()
        self._sync_limits()

    def _sync_target(self) -> None:
        body, _ = self._req("tvolume")
        if body:
            if "not set" in body[0].lower():
                self._target = None
            elif m := re.fullmatch(r"([\d.]+)\s*([munp])", body[0]):
                self._target = float(m[1])
                self._target_unit = VOL_LETTER_TO_GUI[m[2]]
        body, _ = self._req("ttime")
        if body:
            if "not set" in body[0].lower():
                self._target_time = None
            else:
                self._target_time = parse_ttime(body[0])

    def _sync_rate(self) -> None:
        body, _ = self._req("irate")
        if body and (r := parse_rate(body[0])):
            self._rate, self._rate_unit = r["ml_per_h"], "mL/h"

    def _sync_force(self) -> None:
        body, _ = self._req("force")
        if body and (m := re.fullmatch(r"([\d.]+)\s*%", body[0])):
            self._force = float(m[1])

    def _sync_limits(self) -> None:
        """'irate lim' -> min/max rate w mL/h (zależne od strzykawki)."""
        body, _ = self._req("irate lim")
        if not body or " to " not in body[0]:
            return
        lo_s, _, hi_s = body[0].partition(" to ")
        lo, hi = parse_rate(lo_s.strip()), parse_rate(hi_s.strip())
        if lo and hi:
            self._min_ml_h, self._max_ml_h = lo["ml_per_h"], hi["ml_per_h"]

    # ------------------------------------------------------------- operacje

    def execute(self, op: Op, **kw) -> PumpStatus:
        match op:
            case Op.START:
                _, prompt = self._req("irun" if self._direction == "INF"
                                      else "wrun")
                self._apply_prompt(prompt)
            case Op.STOP:
                _, prompt = self._req("stop")
                self._apply_prompt(prompt)
            case Op.SET_RATE:
                unit = norm_unit(kw.get("unit", "mL/h"))
                if unit not in GUI_RATE_TO_P11:
                    raise PumpCommandError(f"nieznana jednostka: {unit}")
                arg = f"{_fmt(float(kw['value']))} {GUI_RATE_TO_P11[unit]}"
                self._req(f"irate {arg}")
                _, prompt = self._req(f"wrate {arg}")
                self._apply_prompt(prompt)
                self._rate = self.to_base_unit(
                    float(kw["value"]), unit, "mL/h")
                self._rate_unit = "mL/h"
            case Op.SET_DIRECTION:
                d = kw["direction"]
                if d not in ("INF", "WDR"):
                    raise PumpCommandError(f"kierunek: {d}")
                if self._running:
                    _, prompt = self._req("rrun")     # bieg w drugą stronę
                    self._apply_prompt(prompt)
                else:
                    self._direction = d               # użyty przy START
            case Op.SET_TARGET_VOLUME:
                v = float(kw["volume"])
                if v > 0:
                    unit = norm_unit(kw.get("unit", self._target_unit))
                    if unit not in GUI_VOL_TO_P11:
                        raise PumpCommandError(f"jednostka: {unit}")
                    self._req(f"tvolume {_fmt(v)} {GUI_VOL_TO_P11[unit]}")
                    self._target, self._target_unit = v, unit
                else:
                    self._req("ctvolume")
                    self._target = None
            case Op.SET_TARGET_TIME:
                secs = float(kw["seconds"])
                if secs > 0:
                    self._req(f"ttime {_fmt(secs)}")
                else:
                    self._req("cttime")
                self._target_time = secs if secs > 0 else None
            case Op.SET_FORCE:
                pct = float(kw["percent"])
                lo, hi = self.capabilities.force_range
                if not lo <= pct <= hi:
                    raise PumpCommandError(
                        f"siła poza zakresem {lo:g}-{hi:g}%: {pct:g}")
                self._req(f"force {_fmt(pct)}")
                self._force = pct
            case Op.SET_DIAMETER:
                self._req(f"diameter {_fmt(float(kw['mm']))}")
                self._diameter = float(kw["mm"])
                # zmiana strzykawki KASUJE rate/tvolume w pompie
                # (limity zależą od strzykawki) — odśwież cache z pompy
                self._sync_rate()
                self._sync_target()
                self._sync_limits()
            case Op.CLEAR_DISPENSED:
                self._req("cvolume")
            case Op.POLL:
                return self._poll()
            case _:
                raise ValueError(op)
        return self._status()

    def _poll(self) -> PumpStatus:
        body, prompt = self._req("status")
        self._apply_prompt(prompt)
        if body and (s := parse_status_line(body[0])):
            st = PumpStatus(raw=body[0])
            st.running = s["running"]
            st.direction = s["direction"]
            if s["stall"] or prompt == "*":
                st.alarm, st.running = "S", False
            if s["running"]:
                st.rate = round(s["rate_fl_s"] * FL_S_TO_ML_H, 6)
                st.rate_unit = "mL/h"
            else:
                st.rate, st.rate_unit = self._rate, self._rate_unit
            st.dispensed = s["volume_fl"] * FL_TO_ML
            st.dispensed_unit = "mL"
        else:
            st = self._status()
        st.target_volume = self._target
        st.target_volume_unit = self._target_unit
        st.target_time = self._target_time
        st.force = self._force
        st.diameter = self._diameter
        return st

    def poll(self) -> PumpStatus | None:
        try:
            return self._poll()
        except TimeoutError:
            return None

    # ------------------------------------------------------------- walidacja

    def validate_rate(self, value: float, unit: str) -> str | None:
        unit = norm_unit(unit)
        if unit not in self.capabilities.rate_units:
            return f"nieobsługiwana jednostka: {unit}"
        if self._max_ml_h is None:
            return None               # limity nieznane — pompa rozstrzygnie
        v = self.to_base_unit(value, unit, "mL/h")
        if v is None:
            return None
        if not self._min_ml_h <= v <= self._max_ml_h:
            return (f"rate {value:g} {unit} poza zakresem pompy: "
                    f"{self._min_ml_h:.3g}–{self._max_ml_h:.4g} mL/h")
        return None

    def _status(self) -> PumpStatus:
        return PumpStatus(
            running=self._running,
            direction=self._direction,
            rate=self._rate,
            rate_unit=self._rate_unit,
            target_volume=self._target,
            target_volume_unit=self._target_unit,
            target_time=self._target_time,
            force=self._force,
            diameter=self._diameter,
            alarm="S" if self._stalled else None,
        )
