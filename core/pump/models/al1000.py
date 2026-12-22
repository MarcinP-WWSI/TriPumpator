"""WPI AL-1000 driver — Basic mode (WPI manual, pp. 30-39).

One pump per port: the network address is fixed (0), as it is the
only resident of the bus. Direction/limits caches are kept on the
driver side, because the pump reports the direction only in I/W
statuses.

Volumes: VOL on the pump is in PUMP UNITS (set by the syringe
diameter, overridable via the VOL UL/ML command). The GUI may pass
a value in mL or uL — the driver converts to the pump's units on
SET and reports the target in pump units (VOL synced at
identification and after every DIA change).

HARDWARE FINDINGS baked into this driver (this firmware deviates
from the manual — bare '?' answers):
  - PUR is unknown to the RS-232 parser -> PURGE IS EMULATED:
    save the current rate, set the Appendix-A maximum for the
    syringe, RUN; Op.STP restores the saved rate. An emulated purge
    honors a set volume target — surfaced in the GUI dialog.
  - 'RAT C' (the C/I qualifiers) is unknown too — the frozen
    point-1 mystery ('RAT not recognized while a procedure runs'):
    every rate change in a run/pause used RAT C. PLAIN 'RAT' only —
    the keypad path, must parse. Tradeoff: a plain RAT in a pause
    resets the pump program to phase 1 — harmless (the internal
    program is trivial: RATE + STOP; procedures run over RS-232).

User-facing error texts go through QCoreApplication.translate with
the "al1000" context — static and thread-safe (the driver is
called from the worker thread only). Protocol tokens ([NA], [OOR],
alarm codes) are never translated — the tests assert on them.
"""

from __future__ import annotations

import re

from PyQt6.QtCore import QCoreApplication

from core.pump.base import (
    BasePumpDriver, Op, PumpCapabilities, PumpCommandError, PumpStatus,
    norm_unit,
)
from core.transport.protocol_al1000 import build_command, parse_response
from core.transport.protocol_al1000_safe import (
    parse_safe_response, build_safe_command, safe_frame_complete,
)


def _tr(text: str) -> str:
    return QCoreApplication.translate("al1000", text)


# GUI units <-> AL-1000 codes (manual: RAT, <rate units>)
UNIT_TO_AL = {"µL/min": "UM", "mL/min": "MM", "µL/h": "UH", "mL/h": "MH"}

# Appendix A: max [mL/h] ≈ 1.778·d², min [µL/h] ≈ 0.0331·d²
MAX_RATE_COEF = 1.778     # mL/h per mm²
MIN_RATE_COEF = 0.0331    # µL/h per mm²


def _fmt(v: float) -> str:
    """A number for the AL-1000 <float>: max 4 digits, max 3 after
    the dot."""
    if v < 0:
        raise PumpCommandError(_tr(f"negative value: {v}"))
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    whole, _, frac = s.partition(".")
    if len(whole) + len(frac) > 4:
        raise PumpCommandError(
            _tr(f"value {v} does not fit the pump format (max 4 digits)"))
    return s


def _fmt_purge_rate(v: float) -> str:
    """The emulated-purge rate for <float>: 4 digits are tight
    (Ø14.43 -> 370.2), so step down the precision until it fits."""
    for r in (round(v, 1), round(v)):
        if r <= 0:
            break
        try:
            return _fmt(r)
        except PumpCommandError:
            continue
    raise PumpCommandError(
        _tr(f"purge rate {v:g} does not fit the pump format "
            f"(syringe too small?)"))


class AL1000Driver(BasePumpDriver):
    capabilities = PumpCapabilities(
        name="WPI AL-1000",
        rate_units=("mL/h", "mL/min", "µL/h", "µL/min"),
        rate_min=0.0,
        rate_max=float("inf"),      # dynamic limits — see validate_rate
        directions=("INF", "WDR"),
        volume_units=("mL", "µL"),
        target_volume=True,
        dispensed_query=True,
        purge=True,                 # EMULATED — see the module docstring
        diameter_setting=True,
        diameter_range=(0.1, 50.0),
        set_rate_while_running=True,
        safety_timeout=True,  # SAF — see execute(SET_SAFETY_TIMEOUT)
    )

    ADDR = 0  # one pump per port — the network address is irrelevant

    # Basic mode, factory defaults (manual: 8N1, default 19200,
    # the response closed with ETX)
    TRANSPORT_CONF = {
        "baudrate": 19200,
        "bytesize": 8,        # serial.EIGHTBITS
        "parity": "N",        # serial.PARITY_NONE
        "stopbits": 1,        # serial.STOPBITS_ONE
        "terminator": b"\x03",
    }

    DEFAULT_SAFETY_TIMEOUT = 10  # s; config: settings "safety_timer"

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
        self._target_volume: float | None = None   # value in _vol_unit
        self._vol_unit: str = "mL"                 # the pump's volume units
        self._safety_timeout: int | None = None  # sec; None = unknown
        self._safety_fault = False  # an A?T seen since the last sync
        # emulated purge state
        self._purging = False
        self._purge_saved: tuple | None = None     # (rate, unit)

    # ------------------------------------------------------------ core

    def _req(self, text: str = "", tolerate_errors: tuple = ()):
        """A frame->response exchange; picks the protocol per
        self.safe_mode (Basic | Safe — the grammar is
        golden-tested in core.transport.protocol_al1000_safe).

        tolerate_errors: pump error codes that must NOT raise
        PumpCommandError — the response returns to the caller with
        is_error=True so it can react (see Op.STOP: [NA]).
        """
        if self.safe_mode:
            frame = build_safe_command(self.ADDR, text)
            reply = self.transport.request(
                frame, until=safe_frame_complete)
            if reply is None:
                raise TimeoutError(
                    _tr(f"AL-1000[safe]: no response to {text!r}"))
            resp = parse_safe_response(reply)
        else:
            reply = self.transport.request(
                build_command(self.ADDR, text))
            if reply is None:
                raise TimeoutError(
                    _tr(f"AL-1000: no response to {text!r}"))
            resp = parse_response(reply)
        if resp.is_alarm:
            self._alarm = resp.alarm
            if resp.alarm == "T":
                self._safety_fault = True  # A?T: comms timeout
            return resp
        if resp.is_error:
            code = resp.error or "?"
            if code in tolerate_errors:
                return resp
            raise PumpCommandError(
                _tr(f"{text!r}: [{code}] ")
                + _tr(resp.error_text or "command rejected"))
        self._alarm = None
        self._last_status = resp.status
        return resp


    def query_version(self) -> str:
        resp = self._req("VER")
        if resp.is_alarm:
            # after a power reset the pump sends A?R instead of an
            # answer — we acknowledge (an empty command) and retry
            # once
            self._req("")
            resp = self._req("VER")
            if resp.is_alarm:
                raise PumpCommandError(
                    _tr(f"pump in alarm state: {resp.status_text}"))
        self._sync_direction()
        self._sync_setup()          # DIA + VOL -> cache (GUI and math)
        return resp.data

    def execute(self, op: Op, **kw) -> PumpStatus:
        match op:
            case Op.START:
                # SAF armed BEFORE the run (safe_mode only — we can
                # acknowledge alarms, so this is legal):
                if self.safe_mode:
                    self._req(f"SAF {self._current_saf()}")
                resp = self._req("RUN")
            case Op.STOP:
                if self.safe_mode:
                    self._req("SAF 0")
                    self._safety_fault = False
                # Idempotent STOP: [NA] = "STP not applicable in
                # this state" — the pump is already not running (S:
                # never started, T: target reached, or someone
                # stopped it earlier). Not a failure — we confirm
                # the state with DIS.
                resp = self._req("STP", tolerate_errors=("NA",))
                if resp.is_error:
                    chk = self._req("DIS")
                    if chk.is_alarm:
                        resp = chk      # the alarm beats [NA]
                    elif chk.status in ("I", "W"):
                        raise PumpCommandError(
                            _tr("'STP': [NA], but the pump is still "
                                f"running (status {chk.status!r})"))
                    else:
                        resp = chk      # the pump stands — goal met
                if self._purging and not resp.is_alarm:
                    self._restore_after_purge()
            case Op.PURGE:
                # EMULATED (no PUR in this firmware — bare '?').
                if self._purging:
                    resp = self._req("RUN")   # re-kick, saved rate intact
                else:
                    if self._diameter is None:
                        raise PumpCommandError(_tr(
                            "syringe diameter unknown — set the "
                            "diameter before purging"))
                    max_v = MAX_RATE_COEF * self._diameter ** 2
                    arg = _fmt_purge_rate(max_v)
                    self._purge_saved = (self._rate, self._rate_unit)
                    # PLAIN RAT (this firmware rejects the C
                    # qualifier with bare '?' — the same finding as
                    # PUR). Side effect in a pause: the program
                    # resets to phase 1 — harmless (trivial internal
                    # program; procedures run over RS-232).
                    self._req(f"RAT {arg} MH")
                    if self.safe_mode:
                        self._req(f"SAF {self._current_saf()}")
                    resp = self._req("RUN")
                    self._purging = True
                    self._rate, self._rate_unit = float(arg), "mL/h"
            case Op.SET_RATE:
                unit = norm_unit(kw.get("unit", "mL/h"))
                if unit not in UNIT_TO_AL:
                    raise PumpCommandError(_tr(f"unknown unit: {unit}"))
                v = _fmt(float(kw["value"]))
                # PLAIN RAT ALWAYS: this firmware rejects 'RAT C'
                # with bare '?' (hardware finding — the frozen
                # point-1 'RAT not recognized while a procedure
                # runs': every in-run change used RAT C). Plain RAT
                # is the keypad path. In a pause it resets the
                # program to phase 1 — accepted (see the docstring).
                resp = self._req(f"RAT {v} {UNIT_TO_AL[unit]}")
            case Op.SET_DIRECTION:
                d = kw["direction"]
                if d not in ("INF", "WDR", "REV"):
                    raise PumpCommandError(_tr(f"direction: {d}"))
                resp = self._req(f"DIR {d}")
            case Op.SET_TARGET_VOLUME:
                unit = norm_unit(kw.get("unit", self._vol_unit))
                if unit not in ("mL", "µL"):
                    raise PumpCommandError(_tr(f"volume unit: {unit}"))
                v = float(kw["volume"])
                v_ml = v / 1000.0 if unit == "µL" else v
                v_pump = v_ml * 1000.0 if self._vol_unit == "µL" else v_ml
                resp = self._req(f"VOL {_fmt(v_pump)}")
            case Op.SET_DIAMETER:
                resp = self._req(f"DIA {_fmt(kw['mm'])}")
            case Op.CLEAR_DISPENSED:
                resp = self._req("CLD INF")
                resp = self._req("CLD WDR")
            case Op.POLL:
                resp = self._req("DIS")
            case Op.SET_SAFETY_TIMEOUT:
                secs = int(kw["seconds"])
                lo, hi = self.capabilities.safety_timeout_range
                if not lo <= secs <= hi:
                    raise PumpCommandError(
                        _tr(f"SAF out of range {lo}-{hi}s: {secs}"))
                resp = self._req(f"SAF {secs}")
            case _:
                raise ValueError(op)

        if not resp.is_alarm:     # done — cache BEFORE the status
            match op:
                case Op.SET_RATE:
                    self._rate, self._rate_unit = kw["value"], unit
                case Op.SET_DIRECTION:
                    if kw["direction"] in ("INF", "WDR"):
                        self._direction = kw["direction"]
                case Op.SET_TARGET_VOLUME:
                    # 0 = continuous; cache in the pump's units
                    self._target_volume = v_pump if v_pump > 0 else None
                case Op.SET_DIAMETER:
                    # NOTE: DIA changes the volume units and zeroes
                    # the counters (manual) — refresh the VOL cache
                    # from the pump
                    self._diameter = kw["mm"]
                    self._sync_vol()
        return self._to_status(resp)

    def poll(self) -> PumpStatus | None:
        try:
            return self.execute(Op.POLL)
        except TimeoutError:
            return None

    # ------------------------------------------------------ validation

    def validate_rate(self, value: float, unit: str) -> str | None:
        unit = norm_unit(unit)
        if unit not in self.capabilities.rate_units:
            return _tr(f"unsupported unit: {unit}")
        if self._diameter is None:
            return None            # diameter unknown — the pump decides
        v = self.to_base_unit(value, unit, "mL/h")
        hi = MAX_RATE_COEF * self._diameter ** 2
        lo = MIN_RATE_COEF * self._diameter ** 2 / 1000.0   # µL/h -> mL/h
        if not lo <= v <= hi:
            return (_tr(f"rate {value:g} {unit} out of range for "
                        f"syringe Ø{self._diameter:g} mm: ")
                    + f"{lo:.3g}–{hi:.4g} mL/h")
        return None

    # ------------------------------------------------------- helpers

    def _restore_after_purge(self) -> None:
        """After a purge-STOP: bring back the pre-purge rate. PLAIN
        RAT (the C qualifier is firmware-rejected). Best effort: a
        rejected restore leaves the purge rate as the honest
        cache."""
        self._purging = False
        rate, unit = self._purge_saved or (None, None)
        self._purge_saved = None
        if rate is None:
            return
        try:
            self._req(f"RAT {_fmt(rate)} {UNIT_TO_AL[unit]}")
        except PumpCommandError:
            return            # cache keeps the purge rate — the truth
        self._rate, self._rate_unit = rate, unit

    def _sync_direction(self):
        resp = self._req("DIR")
        if not resp.is_alarm and resp.data in ("INF", "WDR", "STK"):
            self._direction = resp.data

    def _sync_setup(self) -> None:
        """DIA + VOL at identification — a cache for the GUI and
        the math."""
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
        """Best-effort VOL read; a failure must not kill the
        operation."""
        try:
            resp = self._req("VOL")
        except (TimeoutError, PumpCommandError):
            return
        if not resp.is_alarm:
            self._read_vol(resp.data)

    def _read_vol(self, data: str) -> None:
        m = re.fullmatch(r"([\d.]+)(ML|UL)?", data.strip().upper())
        if not m:
            return                  # unknown format — cache untouched
        v = float(m[1])
        self._target_volume = v if v > 0 else None   # 0 = continuous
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

        # DIS: "I<inf>W<wdr>ML|UL" — we show the current direction's
        # counter
        if m := re.fullmatch(r"I([\d.]+)W([\d.]+)(ML|UL)", resp.data):
            inf, wdr, u = float(m[1]), float(m[2]), m[3]
            st.dispensed_unit = "µL" if u == "UL" else "mL"
            st.dispensed = wdr if st.direction == "WDR" else inf
        return st