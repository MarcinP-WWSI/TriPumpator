"""Testy rejestru modeli — przeniesione wprost z __main__."""

from __future__ import annotations

import pytest

from core.pump.base import BasePumpDriver
from core.pump.demo import DemoDriver
from core.pump.models.al1000 import AL1000Driver
from core.pump.models.p11elite import P11EliteDriver
from core.pump.registry import REGISTRY


def test_names_unique():
    names = [cls.capabilities.name for cls in REGISTRY.values()]
    assert len(names) == len(set(names)), "zdublowana capabilities.name"


def test_structure():
    for key, cls in REGISTRY.items():
        assert issubclass(cls, BasePumpDriver), key
        assert cls.capabilities.name, f"{key}: pusta nazwa"
        assert cls.capabilities.rate_units, f"{key}: brak rate_units"


def test_transport_conf():
    conf = AL1000Driver.TRANSPORT_CONF
    conf11 = P11EliteDriver.TRANSPORT_CONF
    assert conf11 and conf11["terminator"] == b"\r"
    assert conf and conf["baudrate"] == 19200
    assert conf["terminator"] == b"\x03"
    assert DemoDriver.TRANSPORT_CONF is None    # dziedziczy None z base


def test_make_pump_fail_fast():
    from core.pump.worker import make_pump
    with pytest.raises(RuntimeError):
        make_pump(None, "WPI AL-1000")     # realny bez portu
    with pytest.raises(RuntimeError):
        make_pump("COM3", "Pompa demo (symulator)")   # demo z portem