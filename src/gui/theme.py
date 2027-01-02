"""
Fluent 2 Design Token Engine for Las2Web (PyQt6).
Provides WCAG 2.1 AA verified Light & Dark palettes, QSS generation,
Windows system theme detection, and DWM title bar synchronization.
"""

from __future__ import annotations

import ctypes
import sys
from PyQt6.QtCore import QObject, pyqtSignal

FONT_FAMILY = '"Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif'
FONT_MONO = '"Cascadia Mono", "Consolas", "Courier New", monospace'

LIGHT_TOKENS: dict[str, str] = {
    "surface_canvas": "#f3f3f3",
    "surface_sunken": "#eceef1",
    "surface_panel": "#fafafa",
    "surface_header": "#f5f5f5",
    "surface_card": "#ffffff",
    "surface_subtle": "#f0f2f5",
    "surface_hover": "#e8eaed",
    "surface_pressed": "#dcdfe4",
    "surface_disabled": "#f4f4f5",
    "stroke_subtle": "#e5e7eb",
    "stroke_default": "#d1d5db",
    "stroke_strong": "#6b7280",
    "stroke_disabled": "#e5e7eb",
    "text_primary": "#1a1a1a",
    "text_secondary": "#4d4d4d",
    "text_muted": "#616161",
    "text_disabled": "#8c8c8c",
    "text_on_brand": "#ffffff",
    "brand_accent": "#0369a1",
    "brand_primary": "#0369a1",
    "brand_primary_hover": "#075985",
    "brand_primary_pressed": "#0c4a6e",
    "brand_tint_subtle": "#e0f2fe",
    "brand_tint_hover": "#bae6fd",
    "focus_ring": "#0369a1",
    "success_dot": "#16a34a",
    "success_fg": "#047857",
    "success_tint": "#ecfdf5",
    "warning_dot": "#d97706",
    "warning_fg": "#92400e",
    "danger_dot": "#dc2626",
    "danger_fg": "#b91c1c",
    "danger_primary": "#b91c1c",
    "danger_primary_hover": "#991b1b",
    "danger_primary_pressed": "#7f1d1d",
    "danger_tint": "#fef2f2",
    "console_bg": "#181a1f",
    "console_border": "#2c313c",
    "console_fg": "#7dd3fc",
    "scroll_track": "#181a1f",
    "scroll_thumb": "#4b5563",
    "scroll_thumb_hover": "#6b7280",
}

DARK_TOKENS: dict[str, str] = {
    "surface_canvas": "#141414",
    "surface_sunken": "#101012",
    "surface_panel": "#1c1c1c",
    "surface_header": "#202020",
    "surface_card": "#262626",
    "surface_subtle": "#222222",
    "surface_hover": "#2f2f2f",
    "surface_pressed": "#383838",
    "surface_disabled": "#1f1f1f",
    "stroke_subtle": "#2e2e2e",
    "stroke_default": "#3c3c3c",
    "stroke_strong": "#737373",
    "stroke_disabled": "#2a2a2a",
    "text_primary": "#f5f5f5",
    "text_secondary": "#c2c2c2",
    "text_muted": "#a3a3a3",
    "text_disabled": "#6e6e6e",
    "text_on_brand": "#ffffff",
    "brand_accent": "#38bdf8",
    "brand_primary": "#0369a1",
    "brand_primary_hover": "#075985",
    "brand_primary_pressed": "#0c4a6e",
    "brand_tint_subtle": "#172530",
    "brand_tint_hover": "#1e3445",
    "focus_ring": "#38bdf8",
    "success_dot": "#10b981",
    "success_fg": "#34d399",
    "success_tint": "#132920",
    "warning_dot": "#f59e0b",
    "warning_fg": "#fbbf24",
    "danger_dot": "#ef4444",
    "danger_fg": "#f87171",
    "danger_primary": "#b91c1c",
    "danger_primary_hover": "#991b1b",
    "danger_primary_pressed": "#7f1d1d",
    "danger_tint": "#2e1718",
    "console_bg": "#101216",
    "console_border": "#2d3139",
    "console_fg": "#7dd3fc",
    "scroll_track": "#101216",
    "scroll_thumb": "#4b5563",
    "scroll_thumb_hover": "#6b7280",
}


def get_tokens(mode: str) -> dict[str, str]:
    return DARK_TOKENS if mode == "dark" else LIGHT_TOKENS


def detect_windows_theme() -> str:
    """Detect Windows light/dark app preference via registry; defaults to 'light'."""
    if sys.platform != "win32":
        return "light"
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if int(val) == 1 else "dark"
    except Exception:
        return "light"


def _hex_to_colorref(hex_color: str) -> int:
    """Convert #RRGGBB to Win32 COLORREF (0x00BBGGRR)."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b << 16) | (g << 8) | r


def apply_windows_dwm_theme(hwnd: int, mode: str) -> None:
    """Sync native Windows title bar theme, caption tint, and Win11 rounded corners via DWM."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        tokens = get_tokens(mode)

        # DWMWA_USE_IMMERSIVE_DARK_MODE (20 on Win10 2004+/Win11)
        dark_val = ctypes.c_int(1 if mode == "dark" else 0)
        res = dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
        )
        if res != 0:
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), 19, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
            )

        # DWMWA_WINDOW_CORNER_PREFERENCE (33) -> DWMWCP_ROUND (2) on Win11
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref)
        )

        # DWMWA_CAPTION_COLOR (35) & DWMWA_TEXT_COLOR (36) on Win11 22H2+
        cap_color = ctypes.c_int(_hex_to_colorref(tokens["surface_canvas"]))
        txt_color = ctypes.c_int(_hex_to_colorref(tokens["text_primary"]))
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 35, ctypes.byref(cap_color), ctypes.sizeof(cap_color)
        )
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 36, ctypes.byref(txt_color), ctypes.sizeof(txt_color)
        )
    except Exception:
        pass


def build_stylesheet(mode: str = "light") -> str:
    """Build complete Fluent 2 QSS stylesheet from the active token palette."""
    t = get_tokens(mode)
    return f"""
QMainWindow, QWidget#centralWidget {{
    background-color: {t["surface_canvas"]};
    color: {t["text_primary"]};
    font-family: {FONT_FAMILY};
    font-size: 13px;
}}

QWidget {{
    font-family: {FONT_FAMILY};
    color: {t["text_primary"]};
    font-size: 13px;
}}

QLabel {{
    background-color: transparent;
}}

/* Header */
QFrame#headerCard {{
    background-color: {t["surface_header"]};
    border: 1px solid {t["stroke_subtle"]};
    border-radius: 8px;
}}

QLabel#appTitle {{
    font-size: 16px;
    font-weight: 700;
    color: {t["text_primary"]};
}}

QLabel#appSubtitle {{
    font-size: 12px;
    color: {t["text_muted"]};
}}

/* Subtle Ghost / Utility Buttons (Header) */
QPushButton#btnTheme, QPushButton#btnLang {{
    background-color: {t["surface_card"]};
    color: {t["text_primary"]};
    border: 1px solid {t["stroke_default"]};
    border-radius: 6px;
    padding: 5px 12px;
    font-weight: 600;
    font-size: 12px;
    min-height: 20px;
}}

QPushButton#btnTheme:hover, QPushButton#btnLang:hover {{
    background-color: {t["surface_hover"]};
    border-color: {t["stroke_strong"]};
}}

QPushButton#btnTheme:pressed, QPushButton#btnLang:pressed {{
    background-color: {t["surface_pressed"]};
}}

QPushButton#btnTheme:focus, QPushButton#btnLang:focus {{
    border: 2px solid {t["focus_ring"]};
    padding: 4px 11px;
}}

QPushButton#btnTheme:disabled, QPushButton#btnLang:disabled {{
    background-color: {t["surface_disabled"]};
    color: {t["text_disabled"]};
    border-color: {t["stroke_disabled"]};
}}

/* Drag & Drop Zone */
QFrame#dropZone {{
    background-color: {t["surface_card"]};
    border: 2px dashed {t["stroke_strong"]};
    border-radius: 12px;
}}

QFrame#dropZone[hover="true"] {{
    background-color: {t["brand_tint_subtle"]};
    border: 2px dashed {t["brand_accent"]};
}}

QFrame#dropZone[error="true"] {{
    background-color: {t["danger_tint"]};
    border: 2px dashed {t["danger_dot"]};
}}

QLabel#dropTitle {{
    font-size: 15px;
    font-weight: 600;
    color: {t["text_primary"]};
}}

QLabel#dropSubtitle {{
    font-size: 12px;
    color: {t["text_muted"]};
}}

QLabel#dropFeedback {{
    font-size: 12px;
    font-weight: 500;
    color: {t["danger_fg"]};
}}

/* Primary Solid Buttons */
QPushButton#btnSelectFile, QPushButton#btnBIMScope {{
    background-color: {t["brand_primary"]};
    color: {t["text_on_brand"]};
    border: 1px solid {t["brand_primary"]};
    border-radius: 6px;
    padding: 7px 16px;
    font-weight: 600;
    font-size: 13px;
}}

QPushButton#btnSelectFile:hover, QPushButton#btnBIMScope:hover {{
    background-color: {t["brand_primary_hover"]};
    border-color: {t["brand_primary_hover"]};
}}

QPushButton#btnSelectFile:pressed, QPushButton#btnBIMScope:pressed {{
    background-color: {t["brand_primary_pressed"]};
    border-color: {t["brand_primary_pressed"]};
}}

QPushButton#btnSelectFile:focus, QPushButton#btnBIMScope:focus {{
    border: 2px solid {t["focus_ring"]};
    padding: 6px 15px;
}}

QPushButton#btnSelectFile:disabled, QPushButton#btnBIMScope:disabled {{
    background-color: {t["surface_disabled"]};
    color: {t["text_disabled"]};
    border-color: {t["stroke_disabled"]};
}}

/* Secondary Action Button */
QPushButton#btnOpenFolder {{
    background-color: {t["surface_subtle"]};
    color: {t["text_primary"]};
    border: 1px solid {t["stroke_default"]};
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
    font-size: 13px;
}}

QPushButton#btnOpenFolder:hover {{
    background-color: {t["surface_hover"]};
    border-color: {t["stroke_strong"]};
}}

QPushButton#btnOpenFolder:pressed {{
    background-color: {t["surface_pressed"]};
}}

QPushButton#btnOpenFolder:focus {{
    border: 2px solid {t["focus_ring"]};
    padding: 6px 13px;
}}

QPushButton#btnOpenFolder:disabled {{
    background-color: {t["surface_disabled"]};
    color: {t["text_disabled"]};
    border-color: {t["stroke_disabled"]};
}}

/* Destructive Cancel Button */
QPushButton#btnCancel {{
    background-color: {t["danger_primary"]};
    color: {t["text_on_brand"]};
    border: 1px solid {t["danger_primary"]};
    border-radius: 6px;
    padding: 5px 14px;
    font-weight: 600;
    font-size: 12px;
}}

QPushButton#btnCancel:hover {{
    background-color: {t["danger_primary_hover"]};
    border-color: {t["danger_primary_hover"]};
}}

QPushButton#btnCancel:pressed {{
    background-color: {t["danger_primary_pressed"]};
    border-color: {t["danger_primary_pressed"]};
}}

QPushButton#btnCancel:focus {{
    border: 2px solid {t["focus_ring"]};
    padding: 4px 13px;
}}

QPushButton#btnCancel:disabled {{
    background-color: {t["surface_disabled"]};
    color: {t["text_disabled"]};
    border-color: {t["stroke_disabled"]};
}}

/* Subtle Text Link Button (Clear Logs) */
QPushButton#btnClearLog {{
    background-color: transparent;
    color: {t["text_muted"]};
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
}}

QPushButton#btnClearLog:hover {{
    background-color: {t["surface_hover"]};
    color: {t["text_primary"]};
}}

QPushButton#btnClearLog:pressed {{
    background-color: {t["surface_pressed"]};
}}

QPushButton#btnClearLog:focus {{
    border: 1px solid {t["focus_ring"]};
}}

QPushButton#btnClearLog:disabled {{
    color: {t["text_disabled"]};
}}

/* Cards (Options, Status, Console) */
QFrame#optionsCard, QFrame#statusCard, QFrame#consoleCard {{
    background-color: {t["surface_card"]};
    border: 1px solid {t["stroke_subtle"]};
    border-radius: 8px;
}}

QLabel#sectionTitle {{
    font-size: 12px;
    font-weight: 600;
    color: {t["text_secondary"]};
}}

QLabel#fieldLabel {{
    font-size: 12px;
    font-weight: 500;
    color: {t["text_secondary"]};
}}

/* Fluent 2 Segmented Control (Output Format) */
QFrame#formatSegment {{
    background-color: {t["surface_sunken"]};
    border: 1px solid {t["stroke_subtle"]};
    border-radius: 7px;
}}

QPushButton[segment="true"] {{
    background-color: transparent;
    color: {t["text_secondary"]};
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
    min-height: 20px;
}}

QPushButton[segment="true"]:hover {{
    background-color: {t["surface_hover"]};
    color: {t["text_primary"]};
}}

QPushButton[segment="true"]:pressed {{
    background-color: {t["surface_pressed"]};
}}

QPushButton[segment="true"]:checked {{
    background-color: {t["brand_primary"]};
    color: {t["text_on_brand"]};
    border-color: {t["brand_primary"]};
}}

QPushButton[segment="true"]:checked:hover {{
    background-color: {t["brand_primary_hover"]};
    border-color: {t["brand_primary_hover"]};
}}

QPushButton[segment="true"]:focus {{
    border: 2px solid {t["focus_ring"]};
    padding: 4px 11px;
}}

QPushButton[segment="true"]:disabled {{
    background-color: transparent;
    color: {t["text_disabled"]};
    border-color: transparent;
}}

QPushButton[segment="true"]:checked:disabled {{
    background-color: {t["surface_disabled"]};
    color: {t["text_disabled"]};
    border-color: {t["stroke_disabled"]};
}}

/* Fluent ComboBox */
QComboBox {{
    background-color: {t["surface_subtle"]};
    color: {t["text_primary"]};
    border: 1px solid {t["stroke_default"]};
    border-radius: 6px;
    padding: 5px 28px 5px 10px;
    min-height: 22px;
    font-size: 12px;
}}

QComboBox:hover {{
    background-color: {t["surface_hover"]};
    border-color: {t["stroke_strong"]};
}}

QComboBox:focus {{
    border: 2px solid {t["focus_ring"]};
    padding: 4px 27px 4px 9px;
}}

QComboBox:disabled {{
    background-color: {t["surface_disabled"]};
    color: {t["text_disabled"]};
    border-color: {t["stroke_disabled"]};
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QComboBox QAbstractItemView {{
    background-color: {t["surface_card"]};
    color: {t["text_primary"]};
    border: 1px solid {t["stroke_default"]};
    border-radius: 6px;
    padding: 4px;
    selection-background-color: {t["brand_tint_subtle"]};
    selection-color: {t["text_primary"]};
    outline: 0;
}}

/* Status Indicator & Progress */
QLabel#statusDot {{
    min-width: 8px;
    max-width: 8px;
    min-height: 8px;
    max-height: 8px;
    border-radius: 4px;
    background-color: {t["stroke_strong"]};
}}

QLabel#statusDot[state="converting"] {{
    background-color: {t["brand_accent"]};
}}

QLabel#statusDot[state="completed"] {{
    background-color: {t["success_dot"]};
}}

QLabel#statusDot[state="failed"] {{
    background-color: {t["danger_dot"]};
}}

QLabel#statusDot[state="cancelled"] {{
    background-color: {t["warning_dot"]};
}}

QLabel#statusLabel {{
    font-size: 13px;
    font-weight: 600;
    color: {t["text_primary"]};
}}

QLabel#statusLabel[state="converting"] {{
    color: {t["brand_accent"]};
}}

QLabel#statusLabel[state="completed"] {{
    color: {t["success_fg"]};
}}

QLabel#statusLabel[state="failed"] {{
    color: {t["danger_fg"]};
}}

QLabel#statusLabel[state="cancelled"] {{
    color: {t["warning_fg"]};
}}

QLabel#progressPercent {{
    font-family: {FONT_MONO};
    font-size: 12px;
    font-weight: 600;
    color: {t["text_secondary"]};
    min-width: 38px;
}}

QLabel#outputDirLabel {{
    font-size: 11px;
    color: {t["text_muted"]};
}}

QLabel#engineHint {{
    font-size: 11px;
    color: {t["text_muted"]};
}}

QProgressBar {{
    border: none;
    border-radius: 3px;
    background-color: {t["surface_sunken"]};
    height: 6px;
    min-height: 6px;
    max-height: 6px;
}}

QProgressBar::chunk {{
    background-color: {t["brand_primary"]};
    border-radius: 3px;
}}

QProgressBar[state="completed"]::chunk {{
    background-color: {t["success_dot"]};
}}

QProgressBar[state="failed"]::chunk {{
    background-color: {t["danger_dot"]};
}}

QProgressBar[state="cancelled"]::chunk {{
    background-color: {t["warning_dot"]};
}}

/* Console Log */
QPlainTextEdit#logConsole {{
    background-color: {t["console_bg"]};
    color: {t["console_fg"]};
    font-family: {FONT_MONO};
    font-size: 11px;
    border: 1px solid {t["console_border"]};
    border-radius: 6px;
    padding: 6px;
    selection-background-color: {t["brand_primary"]};
    selection-color: {t["text_on_brand"]};
}}

QPlainTextEdit#logConsole:focus {{
    border: 1px solid {t["focus_ring"]};
}}

QPlainTextEdit#logConsole QScrollBar:vertical {{
    background: {t["scroll_track"]};
    width: 8px;
    margin: 2px 0 2px 0;
}}

QPlainTextEdit#logConsole QScrollBar::handle:vertical {{
    background: {t["scroll_thumb"]};
    min-height: 24px;
    border-radius: 4px;
}}

QPlainTextEdit#logConsole QScrollBar::handle:vertical:hover {{
    background: {t["scroll_thumb_hover"]};
}}

QPlainTextEdit#logConsole QScrollBar::add-line:vertical,
QPlainTextEdit#logConsole QScrollBar::sub-line:vertical,
QPlainTextEdit#logConsole QScrollBar::add-page:vertical,
QPlainTextEdit#logConsole QScrollBar::sub-page:vertical {{
    background: none;
    height: 0;
}}

QPlainTextEdit#logConsole QScrollBar:horizontal {{
    background: {t["scroll_track"]};
    height: 8px;
    margin: 0 2px 0 2px;
}}

QPlainTextEdit#logConsole QScrollBar::handle:horizontal {{
    background: {t["scroll_thumb"]};
    min-width: 24px;
    border-radius: 4px;
}}

QPlainTextEdit#logConsole QScrollBar::handle:horizontal:hover {{
    background: {t["scroll_thumb_hover"]};
}}

QPlainTextEdit#logConsole QScrollBar::add-line:horizontal,
QPlainTextEdit#logConsole QScrollBar::sub-line:horizontal,
QPlainTextEdit#logConsole QScrollBar::add-page:horizontal,
QPlainTextEdit#logConsole QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0;
}}

/* ToolTip */
QToolTip {{
    background-color: {t["surface_card"]};
    color: {t["text_primary"]};
    border: 1px solid {t["stroke_default"]};
    border-radius: 4px;
    padding: 4px 8px;
    font-size: 11px;
}}

/* Message Box */
QMessageBox {{
    background-color: {t["surface_card"]};
    color: {t["text_primary"]};
}}
"""


class ThemeManager(QObject):
    """Singleton Light/Dark theme controller emitting live stylesheet updates."""

    theme_changed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._current_theme = detect_windows_theme()

    @property
    def current_theme(self) -> str:
        return self._current_theme

    @property
    def tokens(self) -> dict[str, str]:
        return get_tokens(self._current_theme)

    def set_theme(self, mode: str) -> None:
        if mode in ("light", "dark") and mode != self._current_theme:
            self._current_theme = mode
            self.theme_changed.emit(self._current_theme)

    def toggle_theme(self) -> None:
        self.set_theme("dark" if self._current_theme == "light" else "light")


theme = ThemeManager()
