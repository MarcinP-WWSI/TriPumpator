"""Harvard Apparatus Pump 11 Elite driver (manual 5420-002 Rev 1.0).

Link: the native USB Type B (a virtual COM via the Harvard USB-CDC
driver from the bundled board) — pump address 0, no prefixes. A
line protocol with prompts (see core/transport/protocol_p11.py);
the transport is called with until=response_complete instead of a
terminator.

The model's limitations are mirrored in capabilities (the GUI
adapts itself): tvolume/ttime in mL/µL/s. The GUI has ONE rate
field, the pump two rates (irate/wrate) — the driver sets both to
the same value.

PURGE IS EMULATED (the protocol has no purge): save the current
rate, set irate+wrate to the 'irate lim' maximum (synced at
identification and after DIA), run in the current direction;
Op.STOP restores the saved rate. NOTE: an emulated purge honors a
set volume target — surfaced in the GUI confirm dialog.

Changing the diameter wipes rate/tvolume on the pump (the limits
depend on the syringe) — after SET_DIAMETER the caches are
refreshed from the pump. Force is diameter-independent.

User-facing error texts go through QCoreApplication.translate with
the "p11" context — static and thread-safe. Protocol tokens
("Command error", prompts) are never translated.
"""

from __future__ import annotations

import re

from PyQt6.QtCore import QCoreApplication

from core.pump.base import (
    BasePumpDriver, Op, PumpCapabilities, PumpCommandError, PumpStatus,
    norm_unit,
)
from core.transport.protocol_p11 import (
    GUI_RATE_TO_P11, GUI_VOL_TO_P11, VOL_LETTER_TO_GUI, parse_rate,
    parse_status_line, prompt_of, response_complete, split_lines,
)

FL_TO_ML = 1e-12          # 1 mL = 1e12 fL (status reports femtoliters)
FL_S_TO_ML_H = 3.6e-9    # fL/s -> mL/h

_HMS = re.compile(r"^(\d{1,2}):(\d{1,2}):(\d{1,2})$")
_SECONDS = re.compile(r"^([\d.]+)\s*seconds?$")


def _tr(text: str) -> str:
    return QCoreApplication.translate("p11", text)


def parse_ttime(text: str) -> float | None:
    """A TTIME response -> seconds; both manual formats.

    '# seconds' or '##:##:##'. None when unparseable.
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
        rate_max=float("inf"),      # limits from 'irate lim' — per syringe
        directions=("INF", "WDR"),
        volume_units=("mL", "µL"),
        target_volume=True,
        target_time=True,  # ttime / cttime
        dispensed_query=True,  # status reports the volume in fL
        purge=True,  # EMULATED — see the module docstring
        diameter_setting=True,
        diameter_range=(0.103, 50.0),
        force_setting=True,         # the FORCE command (1-100%)
        force_range=(1.0, 100.0),
        set_rate_while_running=True,
    )

    # USB-CDC: the baudrate is irrelevant; for the RJ-11 option per
    # the pump
    TRANSPORT_CONF = {
        "baudrate": 19200,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "terminator": b"\r",        # unused: the driver calls with until=
    }

    def __init__(self, transport):
        super().__init__(transport)
        self._direction = "INF"
        self._running = False
        self._stalled = False
        self._diameter: float | None = None
        self._target: float | None = None
        self._target_unit: str = "mL"
        self._target_time: float | None = None      # seconds
        self._force: float | None = None            # percent
        self._rate: float | None = None
        self._rate_unit: str = "mL/h"
        self._min_ml_h: float | None = None
        self._max_ml_h: float | None = None
        # emulated purge state
        self._purging = False
        self._purge_saved: float | None = None      # rate in mL/h

    # ------------------------------------------------------------ core

    def _req(self, cmd: str) -> tuple[list[str], str]:
        """A command -> (data lines, prompt). Errors ->
        PumpCommandError.

        The driver talks to the pump at address 0 over USB — the
        responses have NO address prefix (manual: over USB the
        prefix is unnecessary), hence no strip_addr_data here: the
        prefix regex would mistake the time line '01:30:00' for one
        (it would eat the '01:'). Pumps with address != 0 (an
        RS-485 chain) are a separate future mode.
        """
        data = self.transport.request(cmd.encode("ascii") + b"\r",
                                      until=response_complete)
        if data is None:
            raise TimeoutError(_tr(f"Pump 11: no response to {cmd!r}"))
        lines = split_lines(data)
        prompt = prompt_of(lines[-1]) if lines else None
        if prompt is None:
            raise PumpCommandError(
                _tr(f"response without a prompt: {lines!r}"))
        body = lines[:-1]
        if body and body[0].lower() == cmd.lower():    # USB echo, when on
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

    # ------------------------------------------------------ identification

    def query_version(self) -> str:
        try:
            self._req("echo off")                 # turn off USB echo
        except (TimeoutError, PumpCommandError):
            pass                                  # older firmware — so be it
        body, _ = self._req("ver")
        if not body:
            raise PumpCommandError(_tr("missing version line"))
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
        """'irate lim' -> min/max rate in mL/h (syringe-dependent)."""
        body, _ = self._req("irate lim")
        if not body or " to " not in body[0]:
            return
        lo_s, _, hi_s = body[0].partition(" to ")
        lo, hi = parse_rate(lo_s.strip()), parse_rate(hi_s.strip())
        if lo and hi:
            self._min_ml_h, self._max_ml_h = lo["ml_per_h"], hi["ml_per_h"]

    # ------------------------------------------------------------- operations

    def execute(self, op: Op, **kw) -> PumpStatus:
        match op:
            case Op.START:
                _, prompt = self._req("irun" if self._direction == "INF"
                                      else "wrun")
                self._apply_prompt(prompt)
            case Op.STOP:
                _, prompt = self._req("stop")
                self._apply_prompt(prompt)
                if self._purging:
                    self._restore_after_purge()
            case Op.PURGE:
                # EMULATED (no purge in the protocol): max rate from
                # 'irate lim' + run in the current direction.
                if self._purging:
                    _, prompt = self._req(
                        "irun" if self._direction == "INF" else "wrun")
                    self._apply_prompt(prompt)   # re-kick, saved intact
                else:
                    if self._max_ml_h is None:
                        raise PumpCommandError(_tr(
                            "rate limits unknown — set the diameter "
                            "before purging"))
                    self._purge_saved = self._rate
                    arg = f"{_fmt(self._max_ml_h)} {GUI_RATE_TO_P11['mL/h']}"
                    self._req(f"irate {arg}")
                    _, prompt = self._req(f"wrate {arg}")
                    self._apply_prompt(prompt)
                    _, prompt = self._req(
                        "irun" if self._direction == "INF" else "wrun")
                    self._apply_prompt(prompt)
                    self._purging = True
                    self._rate, self._rate_unit = self._max_ml_h, "mL/h"
            case Op.SET_RATE:
                unit = norm_unit(kw.get("unit", "mL/h"))
                if unit not in GUI_RATE_TO_P11:
                    raise PumpCommandError(_tr(f"unknown unit: {unit}"))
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
                    raise PumpCommandError(_tr(f"direction: {d}"))
                if self._running:
                    _, prompt = self._req("rrun")     # reverse direction
                    self._apply_prompt(prompt)
                else:
                    self._direction = d               # used at START
            case Op.SET_TARGET_VOLUME:
                v = float(kw["volume"])
                if v > 0:
                    unit = norm_unit(kw.get("unit", self._target_unit))
                    if unit not in GUI_VOL_TO_P11:
                        raise PumpCommandError(_tr(f"unit: {unit}"))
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
                        _tr(f"force out of range {lo:g}-{hi:g}%: {pct:g}"))
                self._req(f"force {_fmt(pct)}")
                self._force = pct
            case Op.SET_DIAMETER:
                self._req(f"diameter {_fmt(float(kw['mm']))}")
                self._diameter = float(kw["mm"])
                # a syringe change WIPES rate/tvolume on the pump
                # (limits are syringe-dependent) — refresh the caches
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

    # ------------------------------------------------------------- validation

    def validate_rate(self, value: float, unit: str) -> str | None:
        unit = norm_unit(unit)
        if unit not in self.capabilities.rate_units:
            return _tr(f"unsupported unit: {unit}")
        if self._max_ml_h is None:
            return None               # limits unknown — the pump decides
        v = self.to_base_unit(value, unit, "mL/h")
        if v is None:
            return None
        if not self._min_ml_h <= v <= self._max_ml_h:
            return (_tr(f"rate {value:g} {unit} out of the pump range: ")
                    + f"{self._min_ml_h:.3g}–{self._max_ml_h:.4g} mL/h")
        return None

    # ------------------------------------------------------- purge helpers

    def _restore_after_purge(self) -> None:
        """After a purge-STOP: bring back the pre-purge rate
        (irate+wrate). Best effort: a rejected restore leaves the
        purge rate as the honest cache."""
        self._purging = False
        rate = self._purge_saved
        self._purge_saved = None
        if rate is None:
            return
        try:
            arg = f"{_fmt(rate)} {GUI_RATE_TO_P11['mL/h']}"
            self._req(f"irate {arg}")
            self._req(f"wrate {arg}")
        except PumpCommandError:
            return                    # cache keeps the purge rate — truth
        self._rate, self._rate_unit = rate, "mL/h"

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