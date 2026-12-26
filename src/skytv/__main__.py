"""Application entry point for SKYTV HD RED Studio."""
from __future__ import annotations

import ctypes
from datetime import datetime
import os
import sys
import traceback
from typing import List, Optional

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from . import __app_id__, __app_name__, __instance_mutex__, __version__

_ERROR_ALREADY_EXISTS = 183
_INSTANCE_SERVER = __app_id__ + ".instance"
_mutex_handle = None  # kept for the lifetime of the process


def _log_path() -> str:
    from .storage import get_data_dir

    return os.path.join(get_data_dir(), "error.log")


def log_exception(exc_type, exc, tb) -> str:
    """Append an unhandled exception to error.log (a windowed build has no console to print to)."""
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat(timespec='seconds')}] v{__version__}\n{text}\n")
    except OSError:
        pass
    return text


def _acquire_instance_mutex() -> bool:
    """True when this is the first instance (always True where Win32 mutexes do not exist)."""
    global _mutex_handle
    if not hasattr(ctypes, "windll"):
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    handle = k32.CreateMutexW(None, False, __instance_mutex__)
    already = ctypes.get_last_error() == _ERROR_ALREADY_EXISTS
    _mutex_handle = handle
    return not already


def _notify_running_instance() -> bool:
    """Ask the running instance to show its window. True when it answered."""
    sock = QLocalSocket()
    sock.connectToServer(_INSTANCE_SERVER)
    if not sock.waitForConnected(500):
        return False
    sock.write(b"show\n")
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


def _start_instance_server(win) -> QLocalServer:
    QLocalServer.removeServer(_INSTANCE_SERVER)  # stale socket file of a crashed run (non-Windows)
    server = QLocalServer(win)

    def on_connection() -> None:
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            conn.disconnected.connect(conn.deleteLater)
        win._restore_from_tray()

    server.newConnection.connect(on_connection)
    server.listen(_INSTANCE_SERVER)
    return server


def _disable_faulthandler() -> None:
    """libmpv's LuaJIT raises Windows exceptions as part of normal operation. With faulthandler on
    (python -X faulthandler / PYTHONFAULTHANDLER) each one makes Python dump every thread's stack
    while those threads keep running, which can crash the process."""
    try:
        import faulthandler

        if faulthandler.is_enabled():
            faulthandler.disable()
    except Exception:
        pass


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    _disable_faulthandler()
    if "--selftest" in argv[1:]:
        from .selftest import run_selftest

        return run_selftest(argv)

    from .theme import apply_spectrum_theme, init_windows_shell_identity

    init_windows_shell_identity()
    app = QApplication(argv)
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    apply_spectrum_theme(app)

    # Two copies would fight over the single tuner and over channels.json / schedules.json,
    # and both schedulers would start the same recording.
    first = _acquire_instance_mutex()
    if _notify_running_instance():
        return 0
    if not first:
        QMessageBox.information(None, __app_name__, f"{__app_name__}이(가) 이미 실행 중입니다.")
        return 0

    def excepthook(exc_type, exc, tb) -> None:
        log_exception(exc_type, exc, tb)
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = excepthook

    try:
        from .main_window import MainWindow

        win = MainWindow()
    except Exception:
        text = log_exception(*sys.exc_info())
        box = QMessageBox(QMessageBox.Critical, __app_name__, "프로그램을 시작하지 못했습니다.")
        box.setInformativeText(f"오류 기록: {_log_path()}")
        box.setDetailedText(text)
        box.exec()
        return 1
    win._instance_server = _start_instance_server(win)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
