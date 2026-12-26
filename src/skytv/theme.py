"""Spectrum-inspired Dark Theme, Windows 11 Native Dark Titlebar, and AppUserModelID setup."""
from __future__ import annotations

import ctypes
import os
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from . import __app_id__
from .storage import get_app_root

SPECTRUM_QSS = """
QWidget {
    background-color: #202226;
    color: #eceef1;
    font-family: "Segoe UI", "Malgun Gothic", sans-serif;
    font-size: 10pt;
}
QMainWindow, QDialog {
    background-color: #202226;
}
QGroupBox, QFrame#PanelCard {
    background-color: #2b2e34;
    border: 1px solid #505761;
    border-radius: 5px;
    margin-top: 8px;
    padding: 8px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #eceef1;
    font-weight: 600;
}
QTabWidget::pane {
    background-color: #2b2e34;
    border: 1px solid #505761;
    border-radius: 5px;
}
QTabBar::tab {
    background-color: #25282e;
    color: #b9c1cc;
    border: 1px solid #505761;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    padding: 6px 12px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #386cb0;
    color: #eceef1;
    border-color: #7fa9e0;
    font-weight: 600;
}
QTabBar::tab:hover:!selected {
    background-color: #363b43;
}
QSplitter::handle:horizontal {
    background-color: #3a3f47;
    border-radius: 3px;
    margin: 60px 1px;
}
QSplitter::handle:horizontal:hover, QSplitter::handle:horizontal:pressed {
    background-color: #7fa9e0;
}
QLineEdit, QSpinBox, QComboBox, QDateTimeEdit, QTextEdit, QPlainTextEdit, QListWidget, QTableWidget, QTreeWidget {
    background-color: #1d2025;
    color: #eceef1;
    border: 1px solid #505761;
    border-radius: 4px;
    padding: 4px 6px;
    selection-background-color: #345d8c;
    selection-color: #eceef1;
    alternate-background-color: #25282e;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QDateTimeEdit:focus, QTextEdit:focus, QListWidget:focus, QTableWidget:focus {
    border: 1px solid #8fc1ff;
}
QHeaderView::section {
    background-color: #353a42;
    color: #eceef1;
    border: none;
    border-right: 1px solid #505761;
    border-bottom: 1px solid #505761;
    padding: 5px 6px;
    font-weight: 600;
}
QPushButton, QToolButton {
    background-color: #363b43;
    color: #eceef1;
    border: 1px solid #626c7a;
    border-radius: 4px;
    padding: 5px 11px;
}
QPushButton:hover, QToolButton:hover {
    background-color: #454c57;
}
QPushButton:pressed, QToolButton:pressed {
    background-color: #2d3138;
}
QPushButton:disabled, QToolButton:disabled {
    color: #929ba8;
    border-color: #444a54;
    background-color: #282b30;
}
QPushButton#PrimaryButton {
    background-color: #386cb0;
    border: 1px solid #7fa9e0;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background-color: #437dc7;
}
QPushButton#PrimaryButton:pressed {
    background-color: #2d588f;
}
QPushButton#RecordButton {
    background-color: #8c2630;
    border: 1px solid #e06c75;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#RecordButton:hover {
    background-color: #ad2f3b;
}
QPushButton#RecordButton[recording="true"] {
    background-color: #d62d3a;
    border: 1px solid #ff9aa2;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #1d2025;
    border: 1px solid #505761;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #386cb0;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #8fc1ff;
    border: 1px solid #386cb0;
    width: 14px;
    margin: -5px 0;
    border-radius: 7px;
}
QProgressBar {
    background-color: #1d2025;
    border: 1px solid #505761;
    border-radius: 4px;
    text-align: center;
    color: #eceef1;
}
QProgressBar::chunk {
    background-color: #386cb0;
    border-radius: 3px;
}
QStatusBar {
    background-color: #1b1d21;
    color: #b9c1cc;
    border-top: 1px solid #353a42;
}
QMenu {
    background-color: #2b2e34;
    color: #eceef1;
    border: 1px solid #505761;
    padding: 4px;
}
QMenu::item {
    padding: 5px 22px 5px 14px;
    border-radius: 3px;
}
QMenu::item:selected {
    background-color: #345d8c;
}
QMenu::separator {
    height: 1px;
    background: #505761;
    margin: 4px 6px;
}
QCheckBox {
    spacing: 6px;
}
QLabel#SecondaryLabel {
    color: #b9c1cc;
}
"""


def init_windows_shell_identity() -> None:
    if hasattr(ctypes, "windll"):
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(__app_id__)
        except Exception:
            pass


def apply_dark_titlebar(widget: QWidget) -> None:
    if not hasattr(ctypes, "windll"):
        return
    try:
        hwnd = int(widget.winId())
        val = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_int(20),
            ctypes.byref(val),
            ctypes.sizeof(val),
        )
    except Exception:
        pass


def get_app_icon() -> QIcon:
    root = get_app_root()
    for rel in (os.path.join("assets", "app.ico"), os.path.join("_internal", "assets", "app.ico"), os.path.join("assets", "app.png")):
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            return QIcon(p)
    return QIcon()


def apply_spectrum_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#202226"))
    pal.setColor(QPalette.WindowText, QColor("#eceef1"))
    pal.setColor(QPalette.Base, QColor("#1d2025"))
    pal.setColor(QPalette.AlternateBase, QColor("#25282e"))
    pal.setColor(QPalette.ToolTipBase, QColor("#2b2e34"))
    pal.setColor(QPalette.ToolTipText, QColor("#eceef1"))
    pal.setColor(QPalette.Text, QColor("#eceef1"))
    pal.setColor(QPalette.Button, QColor("#363b43"))
    pal.setColor(QPalette.ButtonText, QColor("#eceef1"))
    pal.setColor(QPalette.Highlight, QColor("#345d8c"))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.Link, QColor("#8fc1ff"))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#929ba8"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#929ba8"))
    app.setPalette(pal)
    app.setStyleSheet(SPECTRUM_QSS)
    ico = get_app_icon()
    if not ico.isNull():
        app.setWindowIcon(ico)
