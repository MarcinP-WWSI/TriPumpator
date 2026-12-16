"""TriPumpator — application entry point.

Work loop: selection window -> session (pump windows + main panel)
-> back to the selection window after the session ends. The only
exit path from the app: cancelling the selection window — hence
QuitOnLastWindowClosed is OFF (closing windows must never leave
worker threads running).

Localization: English is the source language; a translation
catalog (i18n/tripumpator_<lang>.qm) is loaded when the
"language" setting asks for one and the file exists. The env var
TRIPUMPATOR_LANG overrides the setting (quick testing without
touching tripumpator.json). Language changes apply at startup —
set in the selection window.

Camera: one app-scoped CameraService (QThread) started once and
handed to every Session — CAM_SNAP procedures get it through the
Programator runner. Stopped in aboutToQuit.
"""

from __future__ import annotations

import os
import sys
import traceback

from PyQt6.QtCore import QTimer, QTranslator
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from Automation.camera_gui import CameraService
from core.paths import app_dir
from core.session import Session
from ui.selector_window import JsonSettings, SelectorWindow


def _install_translator(app: QApplication) -> None:
    """Load i18n/tripumpator_<lang>.qm when configured and present.

    English (the source language) needs no catalog. Priority:
    TRIPUMPATOR_LANG env > the "language" setting. The .ts->.qm
    tooling lives in i18n/ (pylupdate6 + lrelease).
    """
    lang = os.environ.get("TRIPUMPATOR_LANG", "") \
        or str(JsonSettings().value("language", "en"))
    if lang == "en":
        return
    qm = app_dir() / "i18n" / f"tripumpator_{lang}.qm"
    if not qm.exists():
        return
    translator = QTranslator(app)
    if translator.load(str(qm)):
        app.installTranslator(translator)


def main() -> None:
    app = QApplication(sys.argv)
    print("ENV:", {k: v for k, v in os.environ.items()
                   if k.startswith("SIM")})

    def _excepthook(tp, val, tb):
        traceback.print_exception(tp, val, tb)

    sys.excepthook = _excepthook
    app.setApplicationName("TriPumpator")
    app.setOrganizationName("WWSI")
    app.setQuitOnLastWindowClosed(False)
    _install_translator(app)

    # App-scoped camera service: idles (50 ms sleep loop) until a
    # CAM_SNAP opens a camera; one thread for the whole app life.
    camera = CameraService()
    camera.start()

    state = {"session": None, "quitting": False}

    # ---------------------------------------------------------- session

    def start_session(config) -> None:
        session = Session(camera_service=camera)
        try:
            session.start(config)
        except Exception as e:      # e.g. COM port busy/vanished
            QMessageBox.critical(
                None, "TriPumpator",
                QApplication.translate(
                    "main", "Failed to start the session:\n{}").format(e))
            open_selector()
            return
        state["session"] = session
        session.session_ended.connect(on_session_ended)

    def on_session_ended() -> None:
        state["session"] = None
        if not state["quitting"]:
            open_selector()

    # --------------------------------------------------------- selector

    def open_selector() -> None:
        cfg: dict = {}

        def grab(c):
            cfg["v"] = c

        selector = SelectorWindow()
        selector.session_requested.connect(grab)
        if selector.exec() == QDialog.DialogCode.Accepted:
            start_session(cfg["v"])
        else:
            state["quitting"] = True
            app.quit()

    # safety net: whatever ends the app -> threads down
    def on_about_to_quit() -> None:
        if (s := state["session"]) is not None:
            s.shutdown_all()
        camera.stop()               # releases the camera too

    app.aboutToQuit.connect(on_about_to_quit)

    # KEY: the main loop starts FIRST, the selector opens inside it
    # only after the start. quit() called before exec() is ignored
    # by Qt — hence the earlier bug: X on the selector before a
    # session start left a hanging process (QuitOnLastWindowClosed
    # disabled).
    QTimer.singleShot(0, open_selector)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()