"""Pump model registry: a STABLE model ID -> driver class.

Adding a model = a new file in core/pump/models/ + one entry here.
SelectorWindow builds its model list from REGISTRY; the combo shows
capabilities.name (display name) and carries the model ID as item
data.

Model IDs are stable identifiers — never translated, never renamed.
Legacy keys (pre-i18n tripumpator.json stored display names, incl.
the Polish demo name) are mapped by LEGACY_MODEL_KEYS during
_restore in the selector.
"""

from __future__ import annotations

from core.pump.base import BasePumpDriver
from core.pump.demo import DemoDriver
from core.pump.models.al1000 import AL1000Driver
from core.pump.models.p11elite import P11EliteDriver

REGISTRY: dict[str, type[BasePumpDriver]] = {
    "wpi-al1000": AL1000Driver,
    "p11-elite": P11EliteDriver,
    "demo": DemoDriver,
}

# Saved-config compatibility: pre-i18n tripumpator.json stored the
# (display) names as keys — map them onto the stable IDs.
LEGACY_MODEL_KEYS: dict[str, str] = {
    "WPI AL-1000": "wpi-al1000",
    "Harvard Pump 11 Elite": "p11-elite",
    "Pompa demo (symulator)": "demo",
}


def model_keys() -> list[str]:
    """Model IDs for the selection window combo."""
    return list(REGISTRY)