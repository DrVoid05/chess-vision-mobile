"""Тёмная тема и общие визуальные константы."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase

BG = "#111319"
BG_2 = "#0d0f14"
PANEL = "#181c24"
PANEL_2 = "#1f2430"
PANEL_3 = "#262c3a"
BORDER = "#2a3140"
BORDER_LIGHT = "#3a4355"
TEXT = "#eef1f6"
MUTED = "#8d97a9"
MUTED_2 = "#6c7688"
ACCENT = "#58c58a"
ACCENT_DARK = "#2f8f61"
GOLD = "#e6b85c"
BLUE = "#5b9cf6"
DANGER = "#e05a5a"
WARN = "#e2a53b"

BOARD_LIGHT = "#e9ebdd"
BOARD_DARK = "#6f9663"

FONT_FAMILY = "Segoe UI"
FONT_MONO = "Cascadia Mono"


def choose_fonts() -> None:
    """Небольшая страховка для систем без Segoe UI."""
    fams = set(QFontDatabase.families())
    global FONT_FAMILY, FONT_MONO
    for cand in ("Segoe UI", "Inter", "Arial", "DejaVu Sans"):
        if cand in fams:
            FONT_FAMILY = cand
            break
    for cand in ("Cascadia Mono", "Consolas", "Courier New"):
        if cand in fams:
            FONT_MONO = cand
            break


def qcolor(hex_or_color: str | QColor, alpha: int | None = None) -> QColor:
    c = QColor(hex_or_color) if isinstance(hex_or_color, str) else QColor(hex_or_color)
    if alpha is not None:
        c.setAlpha(alpha)
    return c


def font(size: float, weight: int = QFont.Normal, *, family: str | None = None) -> QFont:
    f = QFont(family or FONT_FAMILY, -1)
    # Используем пиксельный размер для предсказуемости на разных DPI.
    f.setPixelSize(max(1, int(round(size))))
    f.setWeight(QFont.Weight(weight))
    return f


STYLESHEET = f"""
* {{
    color: {TEXT};
    font-family: "{FONT_FAMILY}";
    outline: none;
}}
QMainWindow, QDialog {{
    background: {BG};
}}
QWidget#Root {{
    background: {BG};
}}
QFrame#Header {{
    background: {BG_2};
    border-bottom: 1px solid {BORDER};
}}
QLabel#Title {{
    font-size: 22px;
    font-weight: 700;
    color: {TEXT};
}}
QLabel#Subtitle {{
    font-size: 12px;
    color: {MUTED};
}}
QLabel#SectionTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {MUTED};
    letter-spacing: 1px;
}}
QLabel#Muted {{
    color: {MUTED};
    font-size: 12px;
}}
QLabel#StatusText {{
    color: {MUTED};
    font-size: 12px;
}}
QFrame#Panel {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 16px;
}}
QFrame#PanelFlat {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 12px;
}}
QFrame#Chip {{
    background: {PANEL_2};
    border: 1px solid {BORDER};
    border-radius: 11px;
}}
QPushButton {{
    background: {PANEL_2};
    border: 1px solid {BORDER};
    border-radius: 10px;
    padding: 9px 14px;
    font-size: 13px;
    font-weight: 600;
    color: {TEXT};
}}
QPushButton:hover {{
    background: {PANEL_3};
    border-color: {BORDER_LIGHT};
}}
QPushButton:pressed {{
    background: #1a1f29;
}}
QPushButton:disabled {{
    color: {MUTED_2};
    background: #171b22;
    border-color: #222834;
}}
QPushButton#PrimaryButton {{
    background: {ACCENT};
    color: #0c1a12;
    border: 1px solid #6dd79c;
    font-weight: 700;
}}
QPushButton#PrimaryButton:hover {{
    background: #6ad49a;
    border-color: #8be3b1;
}}
QPushButton#PrimaryButton:pressed {{
    background: {ACCENT_DARK};
}}
QPushButton#PrimaryButton:disabled {{
    background: #273a30;
    border-color: #2c4438;
    color: #6f8a7e;
}}
QPushButton#DangerButton {{
    background: transparent;
    border: 1px solid #5a2e33;
    color: #f08a8a;
}}
QPushButton#DangerButton:hover {{
    background: #2b1a1e;
    border-color: #8b3b43;
}}
QPushButton#GhostButton {{
    background: transparent;
    border: 1px solid transparent;
    color: {MUTED};
    padding: 6px 10px;
}}
QPushButton#GhostButton:hover {{
    background: {PANEL_2};
    color: {TEXT};
}}
QPushButton#BulletButton {{
    background: transparent;
    border: 1px solid {BORDER};
    border-radius: 10px;
    color: {GOLD};
    padding: 6px 12px;
}}
QPushButton#BulletButton:hover {{
    background: {PANEL_2};
    border-color: {GOLD};
    color: #ffd98a;
}}
QPushButton#BulletButton:checked {{
    background: {GOLD};
    border-color: #f3cf88;
    color: #1a1408;
    font-weight: 700;
}}
QPushButton#BulletButton:checked:hover {{
    background: #f0c97a;
    color: #1a1408;
}}
QPushButton#NavButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    padding: 9px 18px;
    color: {MUTED};
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#NavButton:hover {{
    color: {TEXT};
    background: {PANEL_2};
}}
QPushButton#NavButton:checked {{
    background: {PANEL_2};
    border: 1px solid {BORDER_LIGHT};
    color: {TEXT};
}}
QPushButton#SegButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px 12px;
    color: {MUTED};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#SegButton:checked {{
    background: {ACCENT};
    color: #0c1a12;
}}
QPushButton#SegButton:hover:!checked {{
    color: {TEXT};
    background: {PANEL_3};
}}
QFrame#Segmented {{
    background: {BG_2};
    border: 1px solid {BORDER};
    border-radius: 11px;
}}
QFrame#HeaderPill {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 13px;
}}
QComboBox, QSpinBox, QLineEdit {{
    background: {BG_2};
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 7px 10px;
    color: {TEXT};
    font-size: 13px;
    selection-background-color: {ACCENT_DARK};
}}
QComboBox:hover, QSpinBox:hover, QLineEdit:hover {{
    border-color: {BORDER_LIGHT};
}}
QComboBox:focus, QSpinBox:focus, QLineEdit:focus {{
    border-color: {ACCENT_DARK};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background: {PANEL_2};
    border: 1px solid {BORDER_LIGHT};
    border-radius: 8px;
    selection-background-color: {PANEL_3};
    selection-color: {TEXT};
    padding: 4px;
    outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    background: {PANEL_2};
    border: none;
    width: 16px;
}}
QCheckBox {{
    font-size: 13px;
    color: {TEXT};
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: 1px solid {BORDER_LIGHT};
    background: {BG_2};
}}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border-color: {ACCENT};
}}
QListWidget {{
    background: transparent;
    border: none;
    outline: none;
}}
QListWidget::item {{
    border: none;
}}
QListWidget::item:selected {{
    background: transparent;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {BORDER_LIGHT};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    height: 0;
}}
QToolTip {{
    background: {PANEL_2};
    border: 1px solid {BORDER_LIGHT};
    color: {TEXT};
    padding: 7px 9px;
    border-radius: 6px;
    font-size: 12px;
}}
QProgressBar {{
    background: {BG_2};
    border: 1px solid {BORDER};
    border-radius: 6px;
    text-align: center;
    color: {TEXT};
    font-size: 11px;
    height: 12px;
}}
QProgressBar::chunk {{
    background: {ACCENT};
    border-radius: 5px;
}}
QTabWidget::pane {{
    border: none;
}}
QTabBar::tab {{
    background: transparent;
    color: {MUTED};
    padding: 8px 14px;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}}
QTabBar::tab:selected {{
    color: {TEXT};
    border-bottom-color: {ACCENT};
}}
"""
