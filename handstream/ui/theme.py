"""Handstream's colours: the EG family's (Freepad, EG Player), with its orange accent. Dark is the
default; with "Follow Windows" on in the settings, it is light when Windows' apps are light, and
Windows' own high-contrast colours when high contrast is on.

Every colour the window, the settings and the rail's icons use comes from here, so a theme is one
set of values and nothing is drawn in a colour of its own.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

from . import fonts

DARK_NAME, LIGHT_NAME, CONTRAST_NAME = "dark", "light", "contrast"


@dataclass(frozen=True)
class Theme:
    name: str
    window: str  # behind the phone and the setup page
    panel: str  # the rail, the strip, the settings
    field: str  # wells, such as the quality switch's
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


# EG's dark tokens: window #151517, panel #1a1a1d, field #111113, line #26262a, border #35353b, text
# #e6e6ea / #a0a0aa / #74747e, and the orange #ff7a3d with dark ink on it. Words keep 4.5:1 on what
# they sit on, icons and edges 3:1.
DARK = Theme(
    name=DARK_NAME,
    window="#151517",
    panel="#1a1a1d",
    field="#111113",
    line="#26262a",
    divider="#35353b",
    raised="#262629",  # EG's hover: white at 6% on the panel
    pressed="#2e2e31",
    text="#e6e6ea",
    text2="#a0a0aa",
    muted="#a0a0aa",
    strong="#e6e6ea",
    icon="#c6c6cd",  # between text and text2, as EG's icons are
    icon_hover="#e6e6ea",
    icon_on="#ff7a3d",
    icon_off="#4b4b52",
    on_bg="rgba(255, 122, 61, 0.16)",  # EG's accentSoft
    on_bg_hover="rgba(255, 122, 61, 0.24)",
    focus="#ff7a3d",
    seg="#a0a0aa",
    seg_on_bg="#2c2c2e",  # the chosen one in a well: the field, 13% towards the text
    seg_on="#e6e6ea",
    note_line="#35353b",
    accent="#ff7a3d",
    accent_hover="#ff8f5c",
    accent_pressed="#e86f37",
    accent_text="#17120f",  # EG's ink on orange
    link="#ff7a3d",
    link_hover="#ff9463",
    float_bg="rgba(26, 26, 29, 210)",
    float_border="#35353b",
    float_on_bg="#4c2f24",
    tip_bg="#242428",
    tip_border="#35353b",
    scroll="#3e3e41",
    record="#ff6b5e",
    exact=("#7ee2a8", "#12301f"),
    partly=("#a9d7f5", "#132a3d"),
    live=("#e8c987", "#33291a"),
    intro_text=("#ffffff", "#c9c9d0"),
)

# EG's light tokens, with the orange a little darker, and darker still where it colours words or
# rings what has the focus.
LIGHT = Theme(
    name=LIGHT_NAME,
    window="#eeeef1",
    panel="#f6f6f8",
    field="#ffffff",
    line="#e0e0e5",
    divider="#d0d0d7",
    raised="#e6e6eb",
    pressed="#dcdce2",
    text="#1d1d22",
    text2="#5a5a64",
    muted="#5a5a64",
    strong="#1d1d22",
    icon="#38383f",
    icon_hover="#1d1d22",
    icon_on="#b1552a",
    icon_off="#b7b7be",
    on_bg="rgba(236, 113, 56, 0.14)",
    on_bg_hover="rgba(236, 113, 56, 0.22)",
    focus="#b1552a",
    seg="#5a5a64",
    seg_on_bg="#e8e8e8",
    seg_on="#1d1d22",
    note_line="#d0d0d7",
    accent="#ec7138",
    accent_hover="#db6934",
    accent_pressed="#cb6130",
    accent_text="#17120f",
    link="#9d4c25",
    link_hover="#894220",
    float_bg="rgba(246, 246, 248, 220)",
    float_border="#d0d0d7",
    float_on_bg="#f4dbd1",
    tip_bg="#ffffff",
    tip_border="#d0d0d7",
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
        field=window,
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


def luminance(colour: str) -> float:
    """WCAG's relative luminance of a colour, 0 (black) to 1 (white)."""
    c = QColor(colour)

    def channel(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c.redF()) + 0.7152 * channel(c.greenF()) + 0.0722 * channel(c.blueF())


def contrast_ratio(a: str, b: str) -> float:
    """WCAG's contrast ratio of two colours, 1 to 21. Words need at least 4.5."""
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _faint(colour: str, alpha: float) -> str:
    c = QColor(colour)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def main_style(t: Theme) -> str:
    """The window in EG's shapes: controls with 6 px corners, a segmented well for the quality switch,
    menus on a raised panel, and one orange button per page."""
    record_bg = t.record_bg or _faint(t.record, 0.18)
    sheet = f"""
QMainWindow, QWidget#body {{ background: {t.window}; }}
QWidget {{ color: {t.text}; font-family: "{fonts.family()}"; font-size: 13px; }}
QWidget#rail {{ background: {t.panel}; border-left: 1px solid {t.line}; }}
QWidget#strip {{ background: {t.panel}; border-top: 1px solid {t.line}; }}
QToolButton {{ border: none; border-radius: 6px; padding: 0; background: transparent; color: {t.icon}; }}
QToolButton:hover {{ background: {t.raised}; color: {t.icon_hover}; }}
QToolButton:pressed {{ background: {t.pressed}; }}
QToolButton:checked {{ background: {t.on_bg}; color: {t.icon_on}; }}
QToolButton:checked:hover {{ background: {t.on_bg_hover}; }}
QToolButton:disabled {{ color: {t.icon_off}; }}
QToolButton:focus {{ outline: none; border: 1px solid {t.focus}; }}
QToolButton#record:checked {{ background: {record_bg}; color: {t.record}; }}
QFrame#well {{ background: {t.field}; border: 1px solid {t.line}; border-radius: 7px; }}
QToolButton#seg {{ padding: 2px 10px; border-radius: 5px; color: {t.seg}; font-size: 12px; }}
QToolButton#seg:hover {{ background: transparent; color: {t.text}; }}
QToolButton#seg:checked {{ background: {t.seg_on_bg}; color: {t.seg_on}; }}
QFrame#divider {{ background: {t.divider}; margin: 4px 0; }}
QLabel#muted {{ color: {t.muted}; font-size: 12px; }}
QLabel#pill {{ border-radius: 9px; padding: 2px 10px; font-size: 12px; font-weight: 600; }}
QLabel#recording {{ color: {t.record}; font-size: 12px; font-weight: 600; }}
QLabel#low {{ color: {t.record}; font-size: 12px; font-weight: 600; }}
QLabel#caption {{ color: {t.text}; font-size: 13px; }}
QLabel#caption[active="false"] {{ color: {t.text2}; }}
QLabel#title {{ font-size: 22px; font-weight: 600; }}
QLabel#text {{ color: {t.text2}; font-size: 14px; }}
QLabel#note {{ color: {t.muted}; font-size: 12px; border-left: 2px solid {t.note_line}; padding-left: 10px; }}
QPushButton {{ background: {t.accent}; color: {t.accent_text}; border: 1px solid {t.accent}; border-radius: 6px; padding: 6px 18px; font-weight: 600; }}
QPushButton:hover {{ background: {t.accent_hover}; border-color: {t.accent_hover}; }}
QPushButton:pressed {{ background: {t.accent_pressed}; border-color: {t.accent_pressed}; }}
QPushButton:focus {{ outline: none; border: 1px solid {t.text}; }}
QPushButton#link {{ background: transparent; color: {t.link}; border: none; padding: 4px 0; font-weight: 400; }}
QPushButton#link:hover {{ color: {t.link_hover}; text-decoration: underline; }}
QToolButton#float {{ background: {t.float_bg}; border: 1px solid {t.float_border}; border-radius: 16px; }}
QToolButton#float:hover {{ background: {t.raised}; }}
QToolButton#float:checked {{ background: {t.float_on_bg}; border-color: {t.focus}; color: {t.icon_on}; }}
QToolTip {{ background: {t.tip_bg}; color: {t.text}; border: 1px solid {t.tip_border}; padding: 5px 8px; }}
QMenu {{ background: {t.tip_bg}; border: 1px solid {t.tip_border}; padding: 5px; }}
QMenu::item {{ padding: 6px 28px 6px 12px; border-radius: 5px; margin: 0 1px; background: transparent; }}
QMenu::item:selected {{ background: {t.on_bg}; color: {t.text}; }}
QMenu::item:disabled {{ color: {t.muted}; background: transparent; }}
QMenu::item:default {{ font-weight: 600; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 5px 6px; }}
QMessageBox {{ background: {t.panel}; }}
"""
    if t.name == CONTRAST_NAME:  # edges instead of shades
        sheet += f"""
QToolButton:hover {{ border: 1px solid {t.text}; }}
QToolButton:checked {{ border: 1px solid {t.focus}; }}
QFrame#well {{ border-color: {t.text}; }}
QMenu::item:selected {{ background: {t.focus}; color: {t.icon_on}; }}
"""
    return sheet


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
    "contrast_ratio",
    "high_contrast_on",
    "luminance",
    "main_style",
    "pick",
]
