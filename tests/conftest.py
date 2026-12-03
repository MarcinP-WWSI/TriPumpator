"""Wspólne fixture'y testów TriPumpatora.

Zasady z epopei:
    - fabryki (make_*), NIGDY instancje/zmienne na poziomie bloku —
      licznik współdzielony między testami = IndexError (lekcja A3);
    - env SIM ustawiany PRZED importem Automation (FakePyvium czyta
      env w __init__ — importer musi go zdążyć);
    - QApplication w qapp fixture — raz per test (pytest-qt nie używamy,
      offscreen wystarczy; envy ustawiamy zanim ktokolwiek zaimportuje Qt);
    - odłączenie FS: tmp_json dla JsonSettings/procedur.
"""

import os
import sys
from pathlib import Path

# pytest nie dodaje rootdir do sys.path (core/ui nie są instalowane
# jako pakiet — dodajemy jawnie, zanim cokolwiek zaimportuje 'core')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("SIM", "1")

# .env (dev): SIM timing-i — przed importem Automation
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

import pytest



@pytest.fixture(scope="session")
def qapp():
    """QApplication dla wszystkich testów Qt (offscreen).

    scope=session — jeden event loop na całą sesję pytesta; w testach
    z wątkami wołamy app.processEvents() przez wait_for (fixture).
    """
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def wait_for(qapp):
    """Pętla czekania: processEvents + sleep (dostarcza QTimery/QThread)."""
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
    """Fabryka FakeHandle — świeża klasa per test (nie instancja!).

    (lekcja z A3: instancje na poziomie bloku współdzielone między
    testami = przeleciały stany)
    """
    from PyQt6.QtCore import QObject, pyqtSignal
    from core.pump.base import PumpCapabilities

    class FakeHandle(QObject):
        status = pyqtSignal(object)
        version = pyqtSignal(str)
        error = pyqtSignal(str)
        online = pyqtSignal()
        offline = pypyqtSignal = pyqtSignal()  # <- to nie zadziała, poprawka niżej

    return FakeHandle


@pytest.fixture
def fake_handle_cls():
    """Fabryka FakeHandle — świeża klasa per test."""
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
    """Instancja per test (fabryka → instancja)."""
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
    """Instancja per test (funkcja → obiekt)."""
    return fake_settings_cls()