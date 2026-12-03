"""Rejestr modeli pomp: nazwa w GUI -> klasa drivera.

Dodanie modelu B/C = nowy plik w core/pump/models/ + jeden wpis tutaj.
SelectorWindow buduje listę modeli z kluczy REGISTRY (kolejność
wstawienia = kolejność na liście w GUI).
"""

from __future__ import annotations

from core.pump.base import BasePumpDriver
from core.pump.demo import DemoDriver
from core.pump.models.al1000 import AL1000Driver
from core.pump.models.p11elite import P11EliteDriver

REGISTRY: dict[str, type[BasePumpDriver]] = {
    "WPI AL-1000": AL1000Driver,
    "Harvard Pump 11 Elite": P11EliteDriver,
    "Pompa demo (symulator)": DemoDriver,
}


def model_keys() -> list[str]:
    """Klucze modeli do combo w oknie wyboru."""
    return list(REGISTRY)