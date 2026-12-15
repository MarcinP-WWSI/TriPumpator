"""The common language of pumps: operations, status, capabilities,
the driver base.

The GUI emits EXCLUSIVELY Op. The driver translates Op into its
model's protocol. The GUI builds the pump window EXCLUSIVELY from
PumpCapabilities. Nothing outside the model driver knows what the
frame on the wire looks like.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum, auto


# ---------------------------------------------------------------- units

# The micro sign U+00B5 and the Greek mu U+03BC look identical but
# are different characters — EVERY unit is normalized through this
# function before it reaches any lookup/dictionary/formatting.
_UNIT_FIX = str.maketrans({"μ": "µ"})

RATE_UNITS = ("µL/min", "mL/min", "µL/h", "mL/h")
VOLUME_UNITS = ("µL", "mL")
TIME_UNITS = ("s", "min", "h")


def norm_unit(unit: str) -> str:
    return unit.translate(_UNIT_FIX).strip()


class PumpCommandError(Exception):
    """The pump rejected a command (a model protocol error or a
    value that cannot be formatted)."""


def to_ml(value: float, unit: str | None) -> float:
    """A volume in 'mL'/'µL' -> milliliters."""
    if unit is None:
        return value
    return value / 1000.0 if norm_unit(unit) == "µL" else value


def fmt_volume_ml(ml: float) -> str:
    """Auto-scaled volume: >= 0.1 mL -> mL, below -> µL."""
    if abs(ml) >= 0.1:
        return f"{ml:.3f} mL"
    return f"{ml * 1000.0:.3f} µL"


def fmt_dispensed(value: float, unit: str | None) -> str:
    """Format 'Dispensed' regardless of the units reported by the
    pump (AL-1000 reports mL or µL depending on the syringe
    diameter)."""
    return fmt_volume_ml(to_ml(value, unit))


def time_to_seconds(value: float, unit: str) -> float:
    """A time in 's'/'min'/'h' -> seconds."""
    return value * {"s": 1.0, "min": 60.0, "h": 3600.0}[norm_unit(unit)]


def fmt_duration(seconds: float) -> str:
    """Seconds -> '45 s' / '5.0 min' / '2.02 h'."""
    if seconds >= 3600:
        return f"{seconds / 3600.0:.2f} h"
    if seconds >= 60:
        return f"{seconds / 60.0:.1f} min"
    return f"{seconds:.0f} s"


class Op(Enum):
    """The common set of operations. The GUI emits EXCLUSIVELY
    these."""
    START = auto()
    STOP = auto()
    PURGE = auto()
    SET_RATE = auto()            # value: float, unit: str
    SET_DIRECTION = auto()       # direction: "INF" | "WDR"
    SET_TARGET_VOLUME = auto()   # volume: float; 0 = continuous
    SET_TARGET_TIME = auto()     # seconds: float; 0 = continuous
    SET_FORCE = auto()           # percent: float (1-100)
    SET_DIAMETER = auto()        # mm: float
    CLEAR_DISPENSED = auto()
    POLL = auto()                # status + volume
    SET_SAFETY_TIMEOUT = auto()


@dataclass
class PumpStatus:
    running: bool | None = None
    direction: str | None = None      # "INF" / "WDR"
    rate: float | None = None
    rate_unit: str | None = None      # normalized (norm_unit)
    target_volume: float | None = None       # value set on the pump
    target_volume_unit: str | None = None    # the pump's volume units
    target_time: float | None = None         # seconds; None = none
    force: float | None = None               # force percent (P11 Elite)
    diameter: float | None = None      # mm, last set
    dispensed: float | None = None
    dispensed_unit: str | None = None # "mL" / "µL" — co raportuje pompa
    alarm: str | None = None          # kod alarmu modelu, nie tekst
    raw: str = ""
    seq: int | None = None  # the worker's emission marker (tests/FakeHandle: None)
    safety_fault: bool = False  # True = disabled by SAF (A?T)


@dataclass(frozen=True)
class PumpCapabilities:
    """What the GUI builds the pump window from. The model declares
    what it can do.

    rate_min/rate_max are in rate_units[0] (the model's base unit)
    and are only a RANGE GUESS — the final validation is done by
    BasePumpDriver.validate_rate, because e.g. the AL-1000 has
    limits depending on the syringe diameter (manual, Appendix A).
    """
    name: str = "pump"
    rate_units: tuple[str, ...] = ("mL/h",)
    rate_min: float = 0.0
    rate_max: float = float("inf")
    directions: tuple[str, ...] = ("INF",)
    volume_units: tuple[str, ...] = ("mL",)
    target_volume: bool = False
    target_time: bool = False  # AL-1000: absent from the protocol
    dispensed_query: bool = False  # the model reports dispensed volume
    purge: bool = False
    diameter_setting: bool = False
    diameter_range: tuple[float, float] = (0.1, 50.0)  # mm
    force_setting: bool = False      # P11 Elite: the FORCE command
    force_range: tuple[float, float] = (1.0, 100.0)    # percent
    set_rate_while_running: bool = False
    safety_timeout: bool = False  # AL-1000: SAF; P11/demo: none
    safety_timeout_range: tuple[int, int] = (1, 255)  # SAF: seconds, manual


class BasePumpDriver(ABC):
    """One pump model = one subclass.

    Lifecycle: created in the worker thread, called exclusively
    from it (blocking I/O). Methods may raise — the worker catches
    and reports.
    """
    capabilities = PumpCapabilities()

    # The model's transport parameters (make_pump builds the
    # SerialTransport from them): baudrate, bytesize, parity,
    # stopbits, terminator. None = the model uses no port (demo) or
    # is unconfigured — make_pump raises fail-fast.
    TRANSPORT_CONF: dict | None = None

    def __init__(self, transport):
        self.transport = transport

    # ------------------------------------------------------------ abstracts

    @abstractmethod
    def query_version(self) -> str:
        """Identification at startup; raises when offline."""

    @abstractmethod
    def execute(self, op: Op, **kw) -> PumpStatus:
        """Execute the operation, return a status. Raises on
        error."""

    @abstractmethod
    def poll(self) -> PumpStatus | None:
        """Query the status. None = no response (silence on the
        port)."""

    # --------------------------------------------- validation (overridable)

    def validate_rate(self, value: float, unit: str) -> str | None:
        """Return an error message when the rate is unacceptable;
        None = OK."""
        unit = norm_unit(unit)
        if unit not in self.capabilities.rate_units:
            return f"unsupported unit: {unit}"
        base = self.capabilities.rate_units[0]
        v = self.to_base_unit(value, unit, base)
        if v is None:
            return None
        if not (self.capabilities.rate_min <= v <= self.capabilities.rate_max):
            return (f"rate {value:g} {unit} out of range "
                    f"{self.capabilities.rate_min:g}–"
                    f"{self.capabilities.rate_max:g} {base}")
        return None

    # ------------------------------------------------------------- helpers

    @staticmethod
    def to_base_unit(value: float, unit: str, target: str) -> float | None:
        """Convert a rate between units; None when impossible."""
        unit, target = norm_unit(unit), norm_unit(target)
        if unit == target:
            return value
        per_min = unit.endswith("/min")
        tpm = target.endswith("/min")
        if per_min != tpm:
            if tpm:
                value /= 60.0
            else:
                value *= 60.0
        u = "µL" if "µL" in unit else "mL"
        t = "µL" if "µL" in target else "mL"
        if u != t:
            if t == "µL":
                value *= 1000.0
            else:
                value /= 1000.0
        return value