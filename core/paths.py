"""Where the application lives — uniform for 'python -m' and
PyInstaller.

PyInstaller unpacks into a temporary _MEIPASS; __file__ points
there, NOT to the exe's directory. User data (settings,
procedures) must live next to the exe (portable) — hence
app_dir().
"""
from __future__ import annotations

import sys
from pathlib import Path


def app_dir() -> Path:
    """The application directory: next to the .exe in a build, the
    project root in dev."""
    if getattr(sys, "frozen", False):          # PyInstaller
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent