"""Shared fixtures of the TriPumpator test suite.

Rules from the epics:
    - factories (make_*), NEVER instances/variables at module
      level — a counter shared between tests = IndexError (A3);
    - the SIM env set BEFORE importing Automation (FakePyvium reads
      the env in __init__ — the importer must beat it);
    - QApplication in the qapp fixture — once per session (we do
      not use pytest-qt; offscreen is enough);
    - qapp is AUTOUSE: any single file/test can be run standalone
      (a QWidget without a QApplication = a hard Qt abort; found:
      test_session/test_selector_window run alone);
    - FS detached: tmp_path for JsonSettings/procedures.
"""

import os
import sys
from pathlib import Path

# pytest does not add rootdir to sys.path (core/ui are not an
# installed package — add it explicitly, before anything imports
# 'core')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("SIM", "1")

# .env (dev): SIM timings — before the Automation import
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

import pytest


@pytest.fixture(scope="session")
def qapp():
    """QApplication for all Qt tests (offscreen).

    scope=session — one event loop per the whole pytest session; in
    tests with threads we call app.processEvents() via wait_for.
    """
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _qapp_always(qapp):
    """AUTOUSE: the QApplication must exist before EVERY test — also
    the ones that do not declare qapp.

    Reason: in a full alphabetical run, earlier files (device_window)
    happened to create QApplication first; a single file run crashed
    with a hard Qt abort ('QWidget: Must construct a QApplication
    before a QWidget') — found on test_session and
    test_selector_window run standalone.
    """
    yield


@pytest.fixture
def wait_for(qapp):
    """Wait loop: processEvents + sleep (delivers QTimers/QThread)."""
    import time

    def _wait(cond, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            qapp.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False

    return _wait


@pytest.fixture
def fake_handle_cls():
    """FakeHandle factory — a fresh CLASS per test (not an
    instance!).

    (the A3 lesson: module-level instances shared between tests
    leaked state)
    """
    from PyQt6.QtCore import QObject, pyqtSignal
    from core.pump.base import PumpCapabilities

    class FakeHandle(QObject):
        status = pyqtSignal(object)
        version = pyqtSignal(str)
        error = pyqtSignal(str)
        online = pyqtSignal()
        offline = pyqtSignal()

        capabilities = PumpCapabilities(name="Fake")

        def __init__(self):
            super().__init__()
            self.ops: list = []
            self.closed = False

        def submit(self, op, **kw):
            self.ops.append((op, kw))
            return True

        def start(self):
            pass

        def validate_rate(self, value, unit):
            return None

        def pending_status(self):
            return 0

        def close(self):
            self.closed = True

    return FakeHandle


@pytest.fixture
def fake_handle(fake_handle_cls):
    """An instance per test (factory -> instance)."""
    return fake_handle_cls()


@pytest.fixture
def fake_settings_cls():
    class FakeSettings:
        def __init__(self):
            self.d: dict = {}
        def value(self, k, default=None):
            return self.d.get(k, default)
        def setValue(self, k, v):
            self.d[k] = v
    return FakeSettings


@pytest.fixture
def fake_settings(fake_settings_cls):
    """An instance per test (function -> object)."""
    return fake_settings_cls()