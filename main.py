"""Entry point for EF-soundboard desktop application."""

from __future__ import annotations

import ctypes
import os
import sys

# Ensure zero OpenGL/GPU acceleration overhead (pure lightweight software Widgets)
os.environ.setdefault("QT_OPENGL", "software")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from src import APP_NAME, APP_VERSION
from src.ui.main_window import MainWindow
from src.ui.theme import DARK_STYLESHEET


SINGLE_INSTANCE_MUTEX = "Local\\EF-soundboard_SingleInstance_v1"
SHOW_WINDOW_MSG_NAME = "EF-soundboard_ShowWindow_v1"
ERROR_ALREADY_EXISTS = 183
HWND_BROADCAST = 0xFFFF


def _acquire_single_instance() -> tuple[int, int, bool]:
    """Acquire Windows single-instance mutex and return (mutex_handle, show_msg_id, is_primary).

    If another instance is already running (even hidden in the System Tray), signals it to
    restore its window and returns is_primary=False so no duplicate instance is created.
    """
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    show_msg_id = int(user32.RegisterWindowMessageW(SHOW_WINDOW_MSG_NAME))
    mutex_handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
    last_err = kernel32.GetLastError()
    if last_err == ERROR_ALREADY_EXISTS:
        if show_msg_id:
            user32.PostMessageW(HWND_BROADCAST, show_msg_id, 0, 0)
        if mutex_handle:
            kernel32.CloseHandle(mutex_handle)
        return 0, show_msg_id, False

    return int(mutex_handle), show_msg_id, True


def _apply_dark_palette(app: QApplication) -> None:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#111318"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#eef1f6"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#181c26"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#1e2330"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#eef1f6"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#222736"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#eef1f6"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#4f6ef7"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    app.setPalette(pal)


def main() -> int:
    mutex_handle, show_msg_id, is_primary = _acquire_single_instance()
    if not is_primary:
        return 0

    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(sys.argv)
        app.setApplicationName(APP_NAME)
        app.setApplicationVersion(APP_VERSION)
        app.setQuitOnLastWindowClosed(False)
        app.setStyle("Fusion")
        _apply_dark_palette(app)
        app.setStyleSheet(DARK_STYLESHEET)

        window = MainWindow(show_window_msg_id=show_msg_id)

        start_minimized = "--minimized" in sys.argv
        if (
            start_minimized
            and window._cfg_mgr.config.minimize_to_tray
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            window.hide()
        else:
            window.show()

        return app.exec()
    finally:
        if mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
