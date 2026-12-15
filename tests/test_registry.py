"""Pump model registry tests — ported from __main__."""

from __future__ import annotations

import pytest

from core.pump.base import BasePumpDriver
from core.pump.demo import DemoDriver
from core.pump.models.al1000 import AL1000Driver
from core.pump.models.p11elite import P11EliteDriver
from core.pump.registry import REGISTRY, LEGACY_MODEL_KEYS


def test_names_unique():
    names = [cls.capabilities.name for cls in REGISTRY.values()]
    assert len(names) == len(set(names)), "duplicated capabilities.name"


def test_display_names_pinned():
    """Display names are user-facing text (source language EN).
    Pinned explicitly — an untranslated name slipping through
    (the demo pump case, found in the i18n sweep) must fail HERE,
    not pass silently because no test looked."""
    assert AL1000Driver.capabilities.name == "WPI AL-1000"
    assert P11EliteDriver.capabilities.name == "Harvard Pump 11 Elite"
    assert DemoDriver.capabilities.name == "Demo pump (simulator)"


def test_structure():
    for key, cls in REGISTRY.items():
        assert issubclass(cls, BasePumpDriver), key
        assert cls.capabilities.name, f"{key}: empty name"
        assert cls.capabilities.rate_units, f"{key}: no rate_units"


def test_stable_ids():
    """Model IDs are stable identifiers (never display names)."""
    assert set(REGISTRY) == {"wpi-al1000", "p11-elite", "demo"}
    for legacy, new in LEGACY_MODEL_KEYS.items():
        assert legacy not in REGISTRY          # legacy never a key
        assert new in REGISTRY


def test_transport_conf():
    conf = AL1000Driver.TRANSPORT_CONF
    conf11 = P11EliteDriver.TRANSPORT_CONF
    assert conf11 and conf11["terminator"] == b"\r"
    assert conf and conf["baudrate"] == 19200
    assert conf["terminator"] == b"\x03"
    assert DemoDriver.TRANSPORT_CONF is None    # inherits None from base


def test_make_pump_fail_fast():
    from core.pump.worker import make_pump
    with pytest.raises(RuntimeError):
        make_pump(None, "wpi-al1000")     # a real model without a port
    with pytest.raises(RuntimeError):
        make_pump("COM3", "demo")         # demo with a port