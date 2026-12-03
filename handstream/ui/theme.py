"""Handstream's colours. Dark is its own look and the default; with "Follow Windows" on in the
settings, it is light when Windows' apps are light, and Windows' own high-contrast colours when
high contrast is on.

Every colour the window, the settings and the rail's icons use comes from here, so a theme is one
set of values and nothing is drawn in a colour of its own.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

DARK_NAME, LIGHT_NAME, CONTRAST_NAME = "dark", "light", "contrast"


@dataclass(frozen=True)
class Theme:
    name: str
    window: str  # behind the phone and the setup page
    panel: str  # the rail, the strip, the settings
    line: str  # hairlines between parts
    divider: str  # between groups of buttons
    raised: str  # under the pointer
    pressed: str
    text: str
    text2: str  # the setup page's words
    muted: str  # notes and numbers
    strong: str  # titles in the settings, the password
    icon: str
    icon_hover: str
    icon_on: str
    icon_off: str
    on_bg: str  # a button that is on
    on_bg_hover: str
    focus: str
    seg: str  # the quality switch
    seg_on_bg: str
    seg_on: str
    note_line: str
    accent: str  # the one button that matters on a page
    accent_hover: str
    accent_pressed: str
    accent_text: str
    link: str
    link_hover: str
    float_bg: str  # the pin over a borderless window
    float_border: str
    float_on_bg: str
    tip_bg: str
    tip_border: str
    secondary_bg: str
    secondary_border: str
    secondary_hover: str
    secondary_hover_border: str
    scroll: str
    record: str  # recording, and the battery when low
    exact: tuple[str, str]  # the pill: text, background
    partly: tuple[str, str]
    live: tuple[str, str]
    intro_text: tuple[str, str] = ("#ffffff", "#c9cfe4")  # the name in the intro, top to bottom
    record_bg: str = ""  # the record button while recording; by default the record colour, faint

    @property
    def video_background(self) -> tuple[float, float, float]:
        colour = QColor(self.window)
        return colour.redF(), colour.greenF(), colour.blueF()


DARK = Theme(
    name=DARK_NAME,
    window="#0e0f12",
    panel="#15171c",
    line="#23262d",
    divider="#262a32",
    raised="#24272f",
    pressed="#2e323c",
    text="#e8e9ec",
    text2="#b7bbc5",
    muted="#969ba6",
    strong="#ffffff",
    icon="#c3c6cd",
    icon_hover="#ffffff",
    icon_on="#8cc8ff",
    icon_off="#5d616b",
    on_bg="rgba(59, 130, 196, 0.24)",
    on_bg_hover="rgba(59, 130, 196, 0.34)",
    focus="#3b82c4",
    seg="#a9adb7",
    seg_on_bg="#2a2e37",
    seg_on="#ffffff",
    note_line="#2d3440",
    accent="#0a6ed1",
    accent_hover="#1a7fe3",
    accent_pressed="#085bb0",
    accent_text="#ffffff",
    link="#6cb4ff",
    link_hover="#9acbff",
    float_bg="rgba(21, 23, 28, 200)",
    float_border="#343842",
    float_on_bg="#14406b",
    tip_bg="#23262d",
    tip_border="#343842",
    secondary_bg="#262a33",
    secondary_border="#3a3f4a",
    secondary_hover="#2e323c",
    secondary_hover_border="#4a505c",
    scroll="#3a3f4a",
    record="#ff6b5e",
    exact=("#7ee2a8", "#12301f"),
    partly=("#a9d7f5", "#132a3d"),
    live=("#e8c987", "#33291a"),
)

# The same parts in the EG family's light colours; text and icons keep at least 4.5:1 on what they sit on.
LIGHT = Theme(
    name=LIGHT_NAME,
    window="#eeeef1",
    panel="#f6f6f8",
    line="#e0e0e5",
    divider="#d0d0d7",
    raised="#e6e6eb",
    pressed="#dcdce2",
    text="#1d1d22",
    text2="#3f3f47",
    muted="#5a5a64",
    strong="#1d1d22",
    icon="#3f3f47",
    icon_hover="#1d1d22",
    icon_on="#0a5fb4",
    icon_off="#a3a3ad",
    on_bg="rgba(10, 110, 209, 0.14)",
    on_bg_hover="rgba(10, 110, 209, 0.22)",
    focus="#0a6ed1",
    seg="#5a5a64",
    seg_on_bg="#ffffff",
    seg_on="#1d1d22",
    note_line="#d0d0d7",
    accent="#0a6ed1",
    accent_hover="#0b62bb",
    accent_pressed="#09549f",
    accent_text="#ffffff",
    link="#0a5fb4",
    link_hover="#084b8e",
    float_bg="rgba(246, 246, 248, 220)",
    float_border="#d0d0d7",
    float_on_bg="#d6e7f8",
    tip_bg="#ffffff",
    tip_border="#d0d0d7",
    secondary_bg="#ffffff",
    secondary_border="#d0d0d7",
    secondary_hover="#f0f0f3",
    secondary_hover_border="#b9b9c2",
    scroll="#c4c4cc",
    record="#cf3527",
    exact=("#1f6b43", "#d9f2e4"),
    partly=("#155a8a", "#dcebf7"),
    live=("#7a5300", "#f7ecd5"),
    intro_text=("#1d1d22", "#3f3f47"),
)


def contrast(palette: QPalette) -> Theme:
    """Windows' high-contrast colours, as Windows hands them to Qt: text on its background, and the
    highlight for whatever is on or has the focus. No shades in between."""
    role = QPalette.ColorRole

    def c(r: QPalette.ColorRole) -> str:
        return palette.color(QPalette.ColorGroup.Active, r).name()

    window, text = c(role.Window), c(role.WindowText)
    highlight, highlighted = c(role.Highlight), c(role.HighlightedText)
    disabled = palette.color(QPalette.ColorGroup.Disabled, role.WindowText).name()
    link = c(role.Link)
    return Theme(
        name=CONTRAST_NAME,
        window=window,
        panel=window,
        line=text,
        divider=text,
        raised=highlight,
        pressed=highlight,
        text=text,
        text2=text,
        muted=text,
        strong=text,
        icon=text,
        icon_hover=highlighted,
        icon_on=highlighted,
        icon_off=disabled,
        on_bg=highlight,
        on_bg_hover=highlight,
        focus=highlight,
        seg=text,
        seg_on_bg=highlight,
        seg_on=highlighted,
        note_line=text,
        accent=highlight,
        accent_hover=highlight,
        accent_pressed=highlight,
        accent_text=highlighted,
        link=link,
        link_hover=link,
        float_bg=window,
        float_border=text,
        float_on_bg=highlight,
        tip_bg=window,
        tip_border=text,
        secondary_bg=window,
        secondary_border=text,
        secondary_hover=highlight,
        secondary_hover_border=text,
        scroll=text,
        record=highlighted,
        exact=(text, window),
        partly=(text, window),
        live=(text, window),
        intro_text=(text, text),
        record_bg=highlight,
    )


def high_contrast_on() -> bool:
    """Whether Windows' high contrast (Contrast themes) is on."""
    if sys.platform != "win32":
        return False

    class HighContrast(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint), ("lpszDefaultScheme", ctypes.c_wchar_p)]

    info = HighContrast(ctypes.sizeof(HighContrast), 0, None)
    if not ctypes.windll.user32.SystemParametersInfoW(0x0042, info.cbSize, ctypes.byref(info), 0):  # SPI_GETHIGHCONTRAST
        return False
    return bool(info.dwFlags & 0x1)  # HCF_HIGHCONTRASTON


def apps_use_light_theme() -> bool:
    """Windows' "Choose your app mode": Light or Dark (Settings > Personalization > Colors)."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except (ImportError, OSError):
        return False


def pick(follow_windows: bool, palette: QPalette) -> Theme:
    """Dark, unless "Follow Windows" is on: then whatever Windows uses for its apps."""
    if not follow_windows:
        return DARK
    if high_contrast_on():
        return contrast(palette)
    return LIGHT if apps_use_light_theme() else DARK


def choose(follow_windows: bool) -> Theme:
    """The theme to use now, with Qt's own light or dark set to match it, so menus, message boxes and
    check boxes agree. With high contrast on, Qt takes Windows' colours, and so does the theme."""
    app = QGuiApplication.instance()
    hints = app.styleHints() if app is not None else None
    if follow_windows and high_contrast_on():
        if hints is not None:
            hints.setColorScheme(Qt.ColorScheme.Unknown)
        return contrast(QGuiApplication.palette())
    chosen = LIGHT if follow_windows and apps_use_light_theme() else DARK
    if hints is not None:
        hints.setColorScheme(Qt.ColorScheme.Light if chosen is LIGHT else Qt.ColorScheme.Dark)
    return chosen


def _faint(colour: str, alpha: float) -> str:
    c = QColor(colour)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def main_style(t: Theme) -> str:
    record_bg = t.record_bg or _faint(t.record, 0.18)
    return f"""
QMainWindow, QWidget#body {{ background: {t.window}; }}
QWidget {{ color: {t.text}; font-family: "Segoe UI"; font-size: 13px; }}
QWidget#rail {{ background: {t.panel}; border-left: 1px solid {t.line}; }}
QWidget#strip {{ background: {t.panel}; border-top: 1px solid {t.line}; }}
QToolButton {{ border: none; border-radius: 8px; padding: 0; background: transparent; color: {t.icon}; }}
QToolButton:hover {{ background: {t.raised}; color: {t.icon_hover}; }}
QToolButton:pressed {{ background: {t.pressed}; }}
QToolButton:checked {{ background: {t.on_bg}; color: {t.icon_on}; }}
QToolButton:checked:hover {{ background: {t.on_bg_hover}; }}
QToolButton:disabled {{ color: {t.icon_off}; }}
QToolButton:focus {{ outline: none; border: 1px solid {t.focus}; }}
QToolButton#record:checked {{ background: {record_bg}; color: {t.record}; }}
QToolButton#seg {{ padding: 3px 10px; border-radius: 6px; color: {t.seg}; font-size: 12px; }}
QToolButton#seg:checked {{ background: {t.seg_on_bg}; color: {t.seg_on}; }}
QFrame#divider {{ background: {t.divider}; margin: 4px 0; }}
QLabel#muted {{ color: {t.muted}; font-size: 12px; }}
QLabel#pill {{ border-radius: 9px; padding: 2px 10px; font-size: 12px; font-weight: 600; }}
QLabel#recording {{ color: {t.record}; font-size: 12px; font-weight: 600; }}
QLabel#low {{ color: {t.record}; font-size: 12px; font-weight: 600; }}
QLabel#title {{ font-size: 22px; font-weight: 600; }}
QLabel#text {{ color: {t.text2}; font-size: 14px; }}
QLabel#note {{ color: {t.muted}; font-size: 12px; border-left: 2px solid {t.note_line}; padding-left: 10px; }}
QPushButton {{ background: {t.accent}; color: {t.accent_text}; border: none; border-radius: 8px; padding: 10px 20px; font-weight: 600; }}
QPushButton:hover {{ background: {t.accent_hover}; }}
QPushButton:pressed {{ background: {t.accent_pressed}; }}
QPushButton#link {{ background: transparent; color: {t.link}; padding: 4px 0; font-weight: 400; }}
QPushButton#link:hover {{ color: {t.link_hover}; text-decoration: underline; }}
QToolButton#float {{ background: {t.float_bg}; border: 1px solid {t.float_border}; border-radius: 16px; }}
QToolButton#float:hover {{ background: {t.raised}; }}
QToolButton#float:checked {{ background: {t.float_on_bg}; border-color: {t.focus}; color: {t.icon_on}; }}
QToolTip {{ background: {t.tip_bg}; color: {t.text}; border: 1px solid {t.tip_border}; padding: 4px 6px; }}
"""


def settings_style(t: Theme) -> str:
    return f"""
QDialog, QWidget#page {{ background: {t.panel}; }}
QWidget {{ color: {t.text}; font-family: "Segoe UI"; font-size: 13px; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {t.scroll}; border-radius: 4px; min-height: 30px; margin: 0 2px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QLabel#section {{ font-size: 15px; font-weight: 600; color: {t.strong}; }}
QLabel#muted {{ color: {t.muted}; font-size: 12px; }}
QLabel#password {{ font-family: "Cascadia Mono", Consolas; font-size: 24px; font-weight: 600; color: {t.strong}; }}
QRadioButton, QCheckBox {{ spacing: 10px; padding: 3px 0; }}
QPushButton {{ background: {t.accent}; color: {t.accent_text}; border: none; border-radius: 8px; padding: 10px 20px; font-weight: 600; }}
QPushButton:hover {{ background: {t.accent_hover}; }}
QPushButton:pressed {{ background: {t.accent_pressed}; }}
QPushButton#secondary {{ background: {t.secondary_bg}; color: {t.text}; border: 1px solid {t.secondary_border}; padding: 7px 16px; font-weight: 400; }}
QPushButton#secondary:hover {{ background: {t.secondary_hover}; border-color: {t.secondary_hover_border}; }}
QPushButton#secondary:pressed {{ background: {t.pressed}; }}
QPushButton:focus {{ outline: none; border: 1px solid {t.focus}; }}
QPushButton#link {{ background: transparent; color: {t.link}; padding: 2px 0; font-weight: 400; border: none; }}
QPushButton#link:hover {{ color: {t.link_hover}; text-decoration: underline; }}
"""


__all__ = [
    "CONTRAST_NAME",
    "DARK",
    "DARK_NAME",
    "LIGHT",
    "LIGHT_NAME",
    "Theme",
    "apps_use_light_theme",
    "choose",
    "contrast",
    "high_contrast_on",
    "main_style",
    "pick",
    "settings_style",
]
