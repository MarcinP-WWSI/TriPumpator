"""Wspólny język pomp: operacje, status, capabilities, baza driverów.

GUI emituje WYŁĄCZNIE Op. Driver tłumaczy Op na protokół swojego modelu.
GUI buduje okno pompy WYŁĄCZNIE z PumpCapabilities. Nic poza driverem
modelu nie wie, jak wygląda ramka na przewodzie.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum, auto


# ---------------------------------------------------------------- jednostki

# micro sign U+00B5 i greckie mu U+03BC wyglądają identycznie, ale to
# różne znaki — normalizujemy WSZYSTKIE jednostki przez tę funkcję,
# zanim cokolwiek trafi do lookupu/słownika/formatowania.
_UNIT_FIX = str.maketrans({"μ": "µ"})

RATE_UNITS = ("µL/min", "mL/min", "µL/h", "mL/h")
VOLUME_UNITS = ("µL", "mL")
TIME_UNITS = ("s", "min", "h")


def norm_unit(unit: str) -> str:
    return unit.translate(_UNIT_FIX).strip()


class PumpCommandError(Exception):
    """Pompa odrzuciła komendę (błąd protokołu modelu albo wartość
    niesformatowalna)."""


def to_ml(value: float, unit: str | None) -> float:
    """Objętość w 'mL'/'µL' -> mililitry."""
    if unit is None:
        return value
    return value / 1000.0 if norm_unit(unit) == "µL" else value


def fmt_volume_ml(ml: float) -> str:
    """Auto-skalowana objętość: >= 0.1 mL -> mL, poniżej -> µL."""
    if abs(ml) >= 0.1:
        return f"{ml:.3f} mL"
    return f"{ml * 1000.0:.3f} µL"


def fmt_dispensed(value: float, unit: str | None) -> str:
    """Formatuj 'Dozowane' niezależnie od jednostek raportowanych przez
    pompę (AL-1000 raportuje mL albo µL zależnie od średnicy strzykawki)."""
    return fmt_volume_ml(to_ml(value, unit))


def time_to_seconds(value: float, unit: str) -> float:
    """Czas w 's'/'min'/'h' -> sekundy."""
    return value * {"s": 1.0, "min": 60.0, "h": 3600.0}[norm_unit(unit)]


def fmt_duration(seconds: float) -> str:
    """Sekundy -> '45 s' / '5.0 min' / '2.02 h'."""
    if seconds >= 3600:
        return f"{seconds / 3600.0:.2f} h"
    if seconds >= 60:
        return f"{seconds / 60.0:.1f} min"
    return f"{seconds:.0f} s"


class Op(Enum):
    """Wspólny zestaw operacji. GUI emituje WYŁĄCZNIE te operacje."""
    START = auto()
    STOP = auto()
    PURGE = auto()
    SET_RATE = auto()            # value: float, unit: str
    SET_DIRECTION = auto()       # direction: "INF" | "WDR"
    SET_TARGET_VOLUME = auto()   # volume: float; 0 = praca ciągła
    SET_TARGET_TIME = auto()     # seconds: float; 0 = praca ciągła
    SET_FORCE = auto()           # percent: float (1-100)
    SET_DIAMETER = auto()        # mm: float
    CLEAR_DISPENSED = auto()
    POLL = auto()                # status + objętość
    SET_SAFETY_TIMEOUT = auto()


@dataclass
class PumpStatus:
    running: bool | None = None
    direction: str | None = None      # "INF" / "WDR"
    rate: float | None = None
    rate_unit: str | None = None      # znormalizowana (norm_unit)
    target_volume: float | None = None       # wartość ustawiona na pompie
    target_volume_unit: str | None = None    # jednostki objętości pompy
    target_time: float | None = None         # sekundy; None = brak
    force: float | None = None               # procent siły (P11 Elite)
    diameter: float | None = None      # mm, ostatnio ustawiona
    dispensed: float | None = None
    dispensed_unit: str | None = None # "mL" / "µL" — co raportuje pompa
    alarm: str | None = None          # kod alarmu modelu, nie tekst
    raw: str = ""
    seq: int | None = None  # znacznik emisji workera (testy/FakeHandle: None)
    safety_fault: bool = False  # True = wyłączona przez SAF (A?T)


@dataclass(frozen=True)
class PumpCapabilities:
    """Z czego GUI buduje okno pompy. Model deklaruje, co potrafi.

    rate_min/rate_max są w rate_units[0] (jednostce bazowej modelu) i są
    tylko ZGROSZOWANIEM zakresu — ostateczną walidację robi
    BasePumpDriver.validate_rate, bo np. AL-1000 ma limity zależne od
    średnicy strzykawki (manual, Appendix A).
    """
    name: str = "pompa"
    rate_units: tuple[str, ...] = ("mL/h",)
    rate_min: float = 0.0
    rate_max: float = float("inf")
    directions: tuple[str, ...] = ("INF",)
    volume_units: tuple[str, ...] = ("mL",)
    target_volume: bool = False
    target_time: bool = False  # AL-1000: brak w protokole
    dispensed_query: bool = False  # model raportuje dozowaną objętość
    purge: bool = False
    diameter_setting: bool = False
    diameter_range: tuple[float, float] = (0.1, 50.0)  # mm
    force_setting: bool = False      # P11 Elite: komenda FORCE
    force_range: tuple[float, float] = (1.0, 100.0)    # procent
    set_rate_while_running: bool = False
    safety_timeout: bool = False  # AL-1000: SAF; P11/demo: brak
    safety_timeout_range: tuple[int, int] = (1, 255)  # SAF: sekundy, manual


class BasePumpDriver(ABC):
    """Jeden model pompy = jedna podklasa.

    Cykl życia: tworzony w wątku roboczym, wołany wyłącznie z niego
    (blokujące I/O). Metody mogą rzucać — worker łapie i raportuje.
    """
    capabilities = PumpCapabilities()

    # Parametry transportu modelu (make_pump buduje z nich SerialTransport):
    # baudrate, bytesize, parity, stopbits, terminator. None = model nie
    # używa portu (demo) albo nieskonfigurowany — make_pump rzuca fail-fast.
    TRANSPORT_CONF: dict | None = None

    def __init__(self, transport):
        self.transport = transport

    # ------------------------------------------------------------ abstrakty

    @abstractmethod
    def query_version(self) -> str:
        """Identyfikacja przy starcie; rzuca przy braku łączności."""

    @abstractmethod
    def execute(self, op: Op, **kw) -> PumpStatus:
        """Wykonaj operację, zwróć status. Rzuca przy błędzie."""

    @abstractmethod
    def poll(self) -> PumpStatus | None:
        """Odpytaj status. None = brak odpowiedzi (cisza na porcie)."""

    # ------------------------------------------------- walidacja (nadpisywalna)

    def validate_rate(self, value: float, unit: str) -> str | None:
        """Zwróć komunikat błędu, gdy rate nieakceptowalny; None = OK."""
        unit = norm_unit(unit)
        if unit not in self.capabilities.rate_units:
            return f"nieobsługiwana jednostka: {unit}"
        base = self.capabilities.rate_units[0]
        v = self.to_base_unit(value, unit, base)
        if v is None:
            return None
        if not (self.capabilities.rate_min <= v <= self.capabilities.rate_max):
            return (f"rate {value:g} {unit} poza zakresem "
                    f"{self.capabilities.rate_min:g}–"
                    f"{self.capabilities.rate_max:g} {base}")
        return None

    # ------------------------------------------------------------- pomocnicze

    @staticmethod
    def to_base_unit(value: float, unit: str, target: str) -> float | None:
        """Przelicz rate między jednostkami; None gdy nie da się."""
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


