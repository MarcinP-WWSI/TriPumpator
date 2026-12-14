"""Driver WPI AL-1000 — Basic mode (manual WPI, str. 30–39).

Jedna pompa na własny port: adres sieciowy stały (0), bo to jedyny
mieszkaniec magistrali. Cache kierunku/limity utrzymywane po stronie
drivera, bo pompa raportuje kierunek tylko w statusach I/W.

Objętości: VOL na pompie jest w JEDNOSTKACH POMPY (ustalanych
średnicą strzykawki, nadpisywanych komendą VOL UL/ML). GUI może
podać wartość w mL lub µL — driver przelicza na jednostki pompy
przy SET i raportuje target w jednostkach pompy (sync VOL przy
identyfikacji i po każdej zmianie DIA).
"""

from __future__ import annotations

import re

from core.pump.base import (
    BasePumpDriver, Op, PumpCapabilities, PumpCommandError, PumpStatus,
    norm_unit,
)
from core.transport.protocol_al1000 import build_command, parse_response
from core.transport.protocol_al1000_safe import parse_safe_response, build_safe_command, safe_frame_complete

# jednostki GUI <-> kody AL-1000 (manual: RAT, <rate units>)
UNIT_TO_AL = {"µL/min": "UM", "mL/min": "MM", "µL/h": "UH", "mL/h": "MH"}

# Appendix A: max [mL/h] ≈ 1.778·d², min [µL/h] ≈ 0.0331·d²
MAX_RATE_COEF = 1.778     # mL/h na mm²
MIN_RATE_COEF = 0.0331    # µL/h na mm²


def _fmt(v: float) -> str:
    """Liczka pod <float> AL-1000: max 4 cyfry, max 3 po kropce."""
    if v < 0:
        raise PumpCommandError(f"wartość ujemna: {v}")
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    whole, _, frac = s.partition(".")
    if len(whole) + len(frac) > 4:
        raise PumpCommandError(
            f"wartość {v} nie mieści się w formacie pompy (max 4 cyfry)")
    return s


class AL1000Driver(BasePumpDriver):
    capabilities = PumpCapabilities(
        name="WPI AL-1000",
        rate_units=("mL/h", "mL/min", "µL/h", "µL/min"),
        rate_min=0.0,
        rate_max=float("inf"),      # limity dynamiczne — patrz validate_rate
        directions=("INF", "WDR"),
        volume_units=("mL", "µL"),
        target_volume=True,
        dispensed_query=True,
        purge=True,
        diameter_setting=True,
        diameter_range=(0.1, 50.0),
        set_rate_while_running=True,
        safety_timeout=True,  # SAF — patrz execute(SET_SAFETY_TIMEOUT)
    )

    ADDR = 0  # jedna pompa na port — adres sieciowy bez znaczenia

    # Basic mode, ustawienia fabryczne (manual: 8N1, domyślnie 19200,
    # odpowiedź domknięta ETX)
    TRANSPORT_CONF = {
        "baudrate": 19200,
        "bytesize": 8,        # serial.EIGHTBITS
        "parity": "N",        # serial.PARITY_NONE
        "stopbits": 1,        # serial.STOPBITS_ONE
        "terminator": b"\x03",
    }

    DEFAULT_SAFETY_TIMEOUT = 10  # s; konfig: settings "safety_timer"

    def _current_saf(self) -> int:
        return self._safety_timeout if self._safety_timeout \
            else self.DEFAULT_SAFETY_TIMEOUT

    def __init__(self, transport, safe_mode: bool = False):
        super().__init__(transport)
        self.safe_mode = safe_mode
        self._direction: str | None = None
        self._diameter: float | None = None
        self._rate: float | None = None
        self._rate_unit: str | None = None
        self._last_status: str = "S"
        self._alarm: str | None = None
        self._target_volume: float | None = None   # wartość w _vol_unit
        self._vol_unit: str = "mL"                 # jednostki obj. pompy
        self._safety_timeout: int | None = None  # sek; None = nieznane
        self._safety_fault = False  # widziany A?T od syncu

    # ------------------------------------------------------------ rdzeń

    def _req(self, text: str = "", tolerate_errors: tuple = ()):
        """Wymiana ramka→odpowiedź; wg self.safe_mode wybiera
        protokół (Basic | Safe — golden-test gramatyki w
        core.transport.protocol_al1000_safe).

        tolerate_errors: kody błędów pompy, które NIE mają rzucać
        PumpCommandError — odpowiedź wraca do wołającego z
        is_error=True, żeby mógł zareagować (patrz Op.STOP: [NA]).
        """
        if self.safe_mode:
            frame = build_safe_command(self.ADDR, text)
            reply = self.transport.request(
                frame, until=safe_frame_complete)
            if reply is None:
                raise TimeoutError(
                    f"AL-1000[safe]: brak odpowiedzi na {text!r}")
            resp = parse_safe_response(reply)
        else:
            reply = self.transport.request(
                build_command(self.ADDR, text))
            if reply is None:
                raise TimeoutError(
                    f"AL-1000: brak odpowiedzi na {text!r}")
            resp = parse_response(reply)
        if resp.is_alarm:
            self._alarm = resp.alarm
            if resp.alarm == "T":
                self._safety_fault = True  # A?T: timeout komunikacji
            return resp
        if resp.is_error:
            code = resp.error or "?"
            if code in tolerate_errors:
                return resp
            raise PumpCommandError(
                f"{text!r}: [{code}] "
                f"{resp.error_text or 'komenda odrzucona'}")
        self._alarm = None
        self._last_status = resp.status
        return resp



    def query_version(self) -> str:
        resp = self._req("VER")
        if resp.is_alarm:
            # po resecie zasilania pompa wysyła A?R zamiast odpowiedzi —
            # potwierdzamy (pusta komenda) i ponawiamy raz
            self._req("")
            resp = self._req("VER")
            if resp.is_alarm:
                raise PumpCommandError(
                    f"pompa w stanie alarmu: {resp.status_text}")
        self._sync_direction()
        self._sync_setup()          # DIA + VOL -> cache (GUI i przeliczenia)
        return resp.data

    def execute(self, op: Op, **kw) -> PumpStatus:
        match op:
            case Op.START:
                # SAF uzbrojony PRZED biegiem (tylko safe_mode —
                # potwierdzenie alarmów zagramy, więc to legalne):
                if self.safe_mode:
                    self._req(f"SAF {self._current_saf()}")
                resp = self._req("RUN")
            case Op.STOP:
                if self.safe_mode:
                    self._req("SAF 0")
                    self._safety_fault = False
                # STOP idempotentny: [NA] = "STP niedostępny w tym
                # stanie" — pompa już nie biegnie (S: nigdy nie ruszyła,
                # T: target osiągnięty, albo ktoś wcześniejszy zatrzymał).
                # To nie jest awaria — potwierdzamy stan DIS-em.
                resp = self._req("STP", tolerate_errors=("NA",))
                if resp.is_error:
                    chk = self._req("DIS")
                    if chk.is_alarm:
                        resp = chk  # alarm ważniejszy niż [NA]
                    elif chk.status in ("I", "W"):
                        raise PumpCommandError(
                            "'STP': [NA], ale pompa nadal biegnie "
                            f"(status {chk.status!r})")
                    else:
                        resp = chk  # pompa stoi — cel osiągnięty
            case Op.PURGE:
                if self.safe_mode:
                    self._req(f"SAF {self._current_saf()}")
                resp = self._req("PUR")
            case Op.SET_RATE:
                unit = norm_unit(kw.get("unit", "mL/h"))
                if unit not in UNIT_TO_AL:
                    raise PumpCommandError(f"nieznana jednostka: {unit}")
                v = _fmt(float(kw["value"]))
                # w pauzie zwykły RAT zresetowałby program do fazy 1
                # (manual: RAT C nie czyści pauzy)
                rat = "RAT C" if self._last_status in "IWPT" else "RAT"
                resp = self._req(f"{rat} {v} {UNIT_TO_AL[unit]}")
            case Op.SET_DIRECTION:
                d = kw["direction"]
                if d not in ("INF", "WDR", "REV"):
                    raise PumpCommandError(f"kierunek: {d}")
                resp = self._req(f"DIR {d}")
            case Op.SET_TARGET_VOLUME:
                unit = norm_unit(kw.get("unit", self._vol_unit))
                if unit not in ("mL", "µL"):
                    raise PumpCommandError(f"jednostka objętości: {unit}")
                v = float(kw["volume"])
                v_ml = v / 1000.0 if unit == "µL" else v
                v_pump = v_ml * 1000.0 if self._vol_unit == "µL" else v_ml
                resp = self._req(f"VOL {_fmt(v_pump)}")
            case Op.SET_DIAMETER:      resp = self._req(f"DIA {_fmt(kw['mm'])}")
            case Op.CLEAR_DISPENSED:
                resp = self._req("CLD INF")
                resp = self._req("CLD WDR")
            case Op.POLL:              resp = self._req("DIS")
            case Op.SET_SAFETY_TIMEOUT:
                secs = int(kw["seconds"])
                lo, hi = self.capabilities.safety_timeout_range
                if not lo <= secs <= hi:
                    raise PumpCommandError(
                        f"SAF poza zakresem {lo}-{hi}s: {secs}")
                resp = self._req(f"SAF {secs}")
            case _:                   raise ValueError(op)

        if not resp.is_alarm:     # wykonane — cache PRZED statusem
            match op:
                case Op.SET_RATE:
                    self._rate, self._rate_unit = kw["value"], unit
                case Op.SET_DIRECTION:
                    if kw["direction"] in ("INF", "WDR"):
                        self._direction = kw["direction"]
                case Op.SET_TARGET_VOLUME:
                    # 0 = praca ciągła; cache w jednostkach pompy
                    self._target_volume = v_pump if v_pump > 0 else None
                case Op.SET_DIAMETER:
                    # uwaga: DIA zmienia jednostki objętości i kasuje
                    # liczniki (manual) — odśwież cache VOL z pompy
                    self._diameter = kw["mm"]
                    self._sync_vol()
        return self._to_status(resp)

    def poll(self) -> PumpStatus | None:
        try:
            return self.execute(Op.POLL)
        except TimeoutError:
            return None

    # ------------------------------------------------------ walidacja

    def validate_rate(self, value: float, unit: str) -> str | None:
        unit = norm_unit(unit)
        if unit not in self.capabilities.rate_units:
            return f"nieobsługiwana jednostka: {unit}"
        if self._diameter is None:
            return None            # średnica nieznana — pompa rozstrzygnie
        v = self.to_base_unit(value, unit, "mL/h")
        hi = MAX_RATE_COEF * self._diameter ** 2
        lo = MIN_RATE_COEF * self._diameter ** 2 / 1000.0   # µL/h -> mL/h
        if not lo <= v <= hi:
            return (f"rate {value:g} {unit} poza zakresem "
                    f"dla strzykawki Ø{self._diameter:g} mm: "
                    f"{lo:.3g}–{hi:.4g} mL/h")
        return None

    # ------------------------------------------------------- pomocnicze

    def _sync_direction(self):
        resp = self._req("DIR")
        if not resp.is_alarm and resp.data in ("INF", "WDR", "STK"):
            self._direction = resp.data

    def _sync_setup(self) -> None:
        """DIA + VOL przy identyfikacji — cache dla GUI i przeliczeń."""
        resp = self._req("DIA")
        if not resp.is_alarm:
            try:
                self._diameter = float(resp.data.strip())
            except ValueError:
                pass
        resp = self._req("SAF")
        if not resp.is_alarm:
            try:
                self._safety_timeout = int(resp.data.strip())
            except ValueError:
                pass
        self._sync_vol()

    def _sync_vol(self) -> None:
        """Best-effort odczyt VOL; porażka nie może ubić operacji."""
        try:
            resp = self._req("VOL")
        except (TimeoutError, PumpCommandError):
            return
        if not resp.is_alarm:
            self._read_vol(resp.data)

    def _read_vol(self, data: str) -> None:
        m = re.fullmatch(r"([\d.]+)(ML|UL)?", data.strip().upper())
        if not m:
            return                  # format nieznany — cache nietknięty
        v = float(m[1])
        self._target_volume = v if v > 0 else None   # 0 = praca ciągła
        if m[2]:
            self._vol_unit = "µL" if m[2] == "UL" else "mL"

    def _to_status(self, resp) -> PumpStatus:
        st = PumpStatus(raw=resp.data)
        st.safety_fault = self._safety_fault

        if resp.is_alarm:
            st.alarm = resp.alarm
            st.running = False
            return st

        st.running = resp.status in ("I", "W")
        if resp.status == "W":
            st.direction = self._direction = "WDR"
        elif resp.status == "I":
            st.direction = self._direction = "INF"
        else:
            st.direction = self._direction

        st.rate, st.rate_unit = self._rate, self._rate_unit
        st.target_volume = self._target_volume
        st.target_volume_unit = self._vol_unit
        st.diameter = self._diameter

        # DIS: "I<inf>W<wdr>ML|UL" — pokazujemy licznik bieżącego kierunku
        if m := re.fullmatch(r"I([\d.]+)W([\d.]+)(ML|UL)", resp.data):
            inf, wdr, u = float(m[1]), float(m[2]), m[3]
            st.dispensed_unit = "µL" if u == "UL" else "mL"
            st.dispensed = wdr if st.direction == "WDR" else inf
        return st
