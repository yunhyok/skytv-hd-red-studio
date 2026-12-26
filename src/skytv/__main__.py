"""Application entry point for SKYTV HD RED Studio."""
from __future__ import annotations

import sys
from PySide6.QtWidgets import QApplication

from . import __app_name__, __version__
from .main_window import MainWindow
from .theme import apply_spectrum_theme, init_windows_shell_identity


def main() -> int:
    init_windows_shell_identity()
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    apply_spectrum_theme(app)

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
