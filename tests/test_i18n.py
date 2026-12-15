"""i18n smoke tests: the PL catalog exists, compiles and
actually translates.

The rest of the suite runs WITHOUT any catalog loaded —
tr("English") returns the source string, so all assertions on
English literals stay stable. This file loads the catalog
EXPLICITLY into a dedicated QTranslator (removed on teardown) —
it must not leak into the other tests.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from PyQt6.QtCore import QTranslator

from core.paths import app_dir

_QM = app_dir() / "i18n" / "tripumpator_pl.qm"


@pytest.fixture
def pl_loaded(qapp):
    """Load the PL catalog for the duration of one test."""
    tr = QTranslator()
    assert tr.load(str(_QM)), f"cannot load {_QM}"
    qapp.installTranslator(tr)
    yield tr
    qapp.removeTranslator(tr)


def test_catalog_exists():
    assert _QM.exists(), (
        f"{_QM} missing — run: "
        "pylupdate6 i18n/tripumpator.pro && "
        "lrelease i18n/tripumpator_pl.ts")


@pytest.mark.usefixtures("pl_loaded")
def test_polish_translation_active(qapp):
    """A representative sample across contexts: with the catalog
    loaded, tr() must return Polish."""
    from PyQt6.QtCore import QCoreApplication
    t = QCoreApplication.translate
    assert t("MainPanel", "End session") == "Zakończ sesję"
    assert t("ProgramatorWindow", "finished") == "zakończono"
    assert t("ProgramatorWindow", "Step {}/{}: {}").format(
        3, 20, "x") == "Krok 3/20: x"
    assert t("al1000", "command rejected") == "komenda odrzucona"
    assert t("Session", "Pump {} failure: {}").format(2, "boom") \
        == "AWARIA pompy 2: boom"


@pytest.mark.usefixtures("pl_loaded")
def test_untranslated_falls_back(qapp):
    """An unknown source string falls back to the source (no
    crash)."""
    from PyQt6.QtCore import QCoreApplication
    t = QCoreApplication.translate
    assert t("MainPanel", "no such string anywhere") == \
        "no such string anywhere"


def test_english_is_default(qapp):
    """Without a catalog: tr returns the source — the invariant
    the whole test suite relies on."""
    from PyQt6.QtCore import QCoreApplication
    t = QCoreApplication.translate
    assert t("MainPanel", "End session") == "End session"