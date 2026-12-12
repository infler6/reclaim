"""Start Reclaim:  python main.py"""
from __future__ import annotations

import logging
import sys
import traceback


def main() -> int:
    from reclaim.core.appdirs import setup_logging

    log = setup_logging()

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from reclaim import APP_ID, APP_NAME, VERSION
    from reclaim.ui import icons
    from reclaim.ui.main_window import MainWindow
    from reclaim.ui.state import AppState
    from reclaim.ui.theme import make_font, theme

    if sys.platform == "win32":
        try:  # lets Windows group the taskbar button under this app instead of python.exe
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_ID}.app")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setOrganizationName(APP_NAME)
    app.setStyle("Fusion")  # one consistent base on every platform, so the stylesheet looks the same everywhere
    app.setFont(make_font(10))
    app.setWindowIcon(QIcon(icons.logo_pixmap(256)))

    def hook(exc_type, exc, tb) -> None:
        log.error("uncaught exception\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        try:
            QMessageBox.critical(None, f"{APP_NAME} hit a problem",
                                 f"Something unexpected happened: {exc}\n\nDetails were saved to the log "
                                 "(Settings → Your data → Logs). If a delete or merge was running, open History: "
                                 "it records exactly what was done, and you can resume the rest.")
        except Exception:
            pass

    sys.excepthook = hook

    state = AppState()
    theme.set_mode(state.settings.get("theme"))
    window = MainWindow(state)
    window.show()
    state.start_device_watch()
    code = app.exec()
    logging.shutdown()
    return code


if __name__ == "__main__":
    sys.exit(main())
