"""The EG family's look, for Handstream's settings: the tokens, type, buttons, cards, switches and
segmented controls of Freepad and EG Player (the EG design system), in its dark, light and
high-contrast forms. The orange accent is the family's own.

Colours come from `tokens(theme)`, never from a widget; the style sheet is written with them, and the
switches and swatches read them when they paint.
"""

from __future__ import annotations

import ctypes
import re
import sys
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QIconEngine, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QFrame, QHBoxLayout, QToolButton, QWidget

from . import fonts, theme

ORANGE = "#ff7a3d"  # the EG accent
INK = "#17120f"  # words on orange

# EG's two themes (Freepad's tokens); high contrast takes Windows' own colours.
_DARK = dict(
    window="#151517", panel="#1a1a1d", raised="#242428", field="#111113", line="#26262a", border="#35353b",
    text="#e6e6ea", text2="#a0a0aa", text3="#74747e",
)
_LIGHT = dict(
    window="#eeeef1", panel="#f6f6f8", raised="#ffffff", field="#ffffff", line="#e0e0e5", border="#d0d0d7",
    text="#1d1d22", text2="#5a5a64", text3="#85858f",
)

# Sizes, in device-independent pixels.
R_CONTROL, R_CARD = 6, 10
TOGGLE = QSize(38, 22)
SWATCH = 34


@dataclass(frozen=True)
class Tokens:
    dark: bool
    contrast: bool
    window: QColor
    panel: QColor
    raised: QColor
    field: QColor
    line: QColor
    border: QColor
    text: QColor
    text2: QColor
    text3: QColor
    accent: QColor
    accent_hover: QColor
    on_accent: QColor
    accent_text: QColor  # accent-coloured words: 4.5:1 on the panel
    hover: QColor
    pressed: QColor


def blend(a: QColor, b: QColor, k: float) -> QColor:
    return QColor(
        int(a.red() + (b.red() - a.red()) * k),
        int(a.green() + (b.green() - a.green()) * k),
        int(a.blue() + (b.blue() - a.blue()) * k),
    )


def alpha(c: QColor, a: float) -> QColor:
    c = QColor(c)
    c.setAlphaF(a)
    return c


def _contrast(a: QColor, b: QColor) -> float:
    return theme.contrast_ratio(a.name(), b.name())


def visible(c: QColor, on: QColor, ratio: float = 3.0) -> QColor:
    """The colour, made lighter or darker until it stands out on `on` as a shape must (3:1)."""
    c = QColor(c)
    lighter = theme.luminance(on.name()) < 0.5
    for _ in range(24):
        if _contrast(c, on) >= ratio:
            break
        c = c.lighter(112) if lighter else c.darker(112)
    return c


def tokens(t: theme.Theme) -> Tokens:
    """EG's colours for Handstream's theme: dark, light, or Windows' high contrast."""
    if t.name == theme.CONTRAST_NAME:
        bg, fg = QColor(t.window), QColor(t.text)
        return Tokens(
            dark=theme.luminance(t.window) < 0.5,
            contrast=True,
            window=bg, panel=bg, raised=bg, field=bg,
            line=fg, border=fg,
            text=fg, text2=fg, text3=QColor(t.icon_off),
            accent=QColor(t.accent), accent_hover=QColor(t.accent), on_accent=QColor(t.accent_text),
            accent_text=QColor(t.link),
            hover=alpha(fg, 0.18), pressed=alpha(fg, 0.3),
        )
    dark = t.name != theme.LIGHT_NAME
    base = {k: QColor(v) for k, v in (_DARK if dark else _LIGHT).items()}
    orange = QColor(ORANGE)
    accent = QColor(orange) if dark else orange.darker(108)
    hover = orange.lighter(112) if dark else accent.darker(108)
    ink = QColor(INK)
    on_accent = QColor("white") if _contrast(accent, QColor("white")) > _contrast(accent, ink) else ink
    accent_text = QColor(accent)
    for _ in range(12):
        if _contrast(accent_text, base["panel"]) >= 4.5:
            break
        accent_text = accent_text.lighter(108) if dark else accent_text.darker(110)
    return Tokens(
        dark=dark,
        contrast=False,
        accent=accent,
        accent_hover=hover,
        on_accent=on_accent,
        accent_text=accent_text,
        hover=QColor(255, 255, 255, 15) if dark else QColor(0, 0, 0, 13),
        pressed=QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 24),
        **base,
    )


_SHEET = """
QDialog, QWidget#page, QWidget#header { background: @window; }
QWidget { color: @text; font-family: "@font"; font-size: 13px; }
QToolTip { background: @raised; color: @text; border: none; padding: 5px 8px; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { width: 12px; background: transparent; margin: 0; }
QScrollBar::handle:vertical { background: @scroll; border-radius: 3px; min-height: 28px; margin: 3px; }
QScrollBar::handle:vertical:hover { background: @scrollHover; border-radius: 4px; margin: 2px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QLabel { background: transparent; }
QLabel[type="title"] { font-size: 20px; font-weight: 600; }
QLabel[type="heading"] { color: @text2; font-weight: 600; }
QLabel[type="caption"] { color: @text2; font-size: 11px; }
QLabel:disabled, QLabel[type="caption"]:disabled { color: @text3; }
QLabel#password { font-family: "Cascadia Mono", Consolas; font-size: 22px; font-weight: 600; }
QLabel[type="subtitle"] { font-size: 15px; font-weight: 600; }
QLabel[type="secondary"] { color: @text2; }
QLineEdit { background: @field; color: @text; border: 1px solid @border; border-radius: 6px; padding: 4px 8px; min-height: 20px; selection-background-color: @selection; selection-color: @selectionText; }
QLineEdit:hover { border-color: @borderHover; }
QLineEdit:focus { border-color: @accent; }
QFrame#card { background: @panel; border: 1px solid @line; border-radius: 10px; }
QFrame#hline { background: @line; max-height: 1px; min-height: 1px; border: none; }
QPushButton { background: @raised; color: @text; border: 1px solid @border; border-radius: 6px; padding: 5px 14px; min-height: 18px; }
QPushButton:hover { background: @raisedHover; border-color: @borderHover; }
QPushButton:pressed { background: @raised; color: @text2; }
QPushButton:focus { border-color: @accent; outline: none; }
QPushButton:disabled { color: @text3; border-color: @line; }
QPushButton[accent="true"] { background: @accent; color: @onAccent; border: 1px solid @accent; font-weight: 600; padding: 5px 20px; }
QPushButton[accent="true"]:hover { background: @accentHover; border-color: @accentHover; }
QPushButton[accent="true"]:focus { border-color: @text; }
QToolButton#segment { background: transparent; color: @text2; border: none; border-radius: 5px; padding: 0 12px; }
QToolButton#segment:hover { color: @text; }
QToolButton#segment:checked { background: @segment; color: @text; }
QToolButton#segment:disabled { color: @text3; }
"""

_CONTRAST_EXTRA = """
QToolTip { border: 1px solid @border; }
QPushButton { border: 1px solid @border; }
QPushButton:hover { background: @accent; color: @onAccent; }
QToolButton#segment:checked { background: @accent; color: @onAccent; }
QScrollBar::handle:vertical { background: @border; }
"""


def _css(c: QColor) -> str:
    return c.name() if c.alpha() == 255 else f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"


def style_sheet(k: Tokens) -> str:
    """The settings window's style sheet, in these colours."""
    values = {
        "@window": k.window, "@panel": k.panel, "@raisedHover": blend(k.raised, k.text, 0.07), "@raised": k.raised,
        "@line": k.line, "@borderHover": blend(k.border, k.text, 0.18), "@border": k.border,
        "@text2": k.text2, "@text3": k.text3, "@text": k.text,
        "@accentHover": k.accent_hover, "@accent": k.accent, "@onAccent": k.on_accent,
        "@segment": k.pressed if k.contrast else blend(k.field, k.text, 0.13 if k.dark else 0.10),
        "@scrollHover": alpha(k.text, 0.34), "@scroll": alpha(k.text, 0.18), "@field": k.field,
        "@selectionText": k.on_accent if k.contrast else k.text,
        "@selection": k.accent if k.contrast else blend(k.field, k.accent, 0.42 if k.dark else 0.30),
    }
    sheet = (_SHEET + (_CONTRAST_EXTRA if k.contrast else "")).replace("@font", fonts.family())
    for name in sorted(values, key=len, reverse=True):  # @text2 before @text
        sheet = sheet.replace(name, _css(values[name]))
    return sheet


def links(html: str, k: Tokens) -> str:
    """Links in rich text, in the accent's colour for words: a label's links don't follow the style
    sheet or the dialog's palette."""
    return re.sub(r"<a\s", f'<a style="color: {k.accent_text.name()}" ', html)


def palette(k: Tokens, base: QPalette) -> QPalette:
    """What the style sheet doesn't reach: links in words, and Qt's own pop-ups."""
    pal = QPalette(base)
    role = QPalette.ColorRole
    for r, c in (
        (role.Window, k.window), (role.WindowText, k.text), (role.Base, k.field), (role.Text, k.text),
        (role.Button, k.raised), (role.ButtonText, k.text), (role.Link, k.accent_text), (role.LinkVisited, k.accent_text),
        (role.Highlight, k.accent), (role.HighlightedText, k.on_accent), (role.ToolTipBase, k.raised),
        (role.ToolTipText, k.text), (role.PlaceholderText, k.text3),
    ):
        pal.setColor(r, c)
    for r in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, r, k.text3)
    return pal


def set_caption(window: QWidget, k: Tokens) -> None:
    """Windows 11 draws the title bar in the panel colour, dark in a dark theme."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(window.winId())
        dark = ctypes.c_int(1 if k.dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)  # DWMWA_USE_IMMERSIVE_DARK_MODE
        c = k.panel
        ref = ctypes.c_uint(c.red() | c.green() << 8 | c.blue() << 16)
        if k.contrast:
            ref = ctypes.c_uint(0xFFFFFFFF)  # DWMWA_COLOR_DEFAULT: Windows' contrast colours
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(ref), 4)  # DWMWA_CAPTION_COLOR
    except (AttributeError, OSError):
        pass  # older Windows: its own title bar


class Card(QFrame):
    """A group of settings: the panel colour, a hairline edge, rounded corners."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")


def hline() -> QFrame:
    line = QFrame()
    line.setObjectName("hline")
    return line


SEARCH, CLEAR = 0xE721, 0xE711  # Segoe Fluent Icons: the magnifier, and the cross


def icon_family() -> str:
    families = QFontDatabase.families()
    return "Segoe Fluent Icons" if "Segoe Fluent Icons" in families else "Segoe MDL2 Assets"


class _Glyph(QIconEngine):
    """A Segoe Fluent Icons glyph in one colour, sharp at any size and scale. Painted without
    sub-pixel smoothing, which gives glyphs colour fringes."""

    def __init__(self, glyph: int, colour: QColor) -> None:
        super().__init__()
        self._glyph, self._colour = glyph, QColor(colour)

    def clone(self) -> "_Glyph":
        return _Glyph(self._glyph, self._colour)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        font = QFont(icon_family())
        font.setPixelSize(max(1, min(rect.width(), rect.height())))
        font.setStyleStrategy(QFont.StyleStrategy(QFont.StyleStrategy.NoFontMerging | QFont.StyleStrategy.NoSubpixelAntialias))
        painter.save()
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        painter.setFont(font)
        painter.setPen(self._colour)
        painter.drawText(QRectF(rect).adjusted(-4, -4, 4, 4), Qt.AlignmentFlag.AlignCenter, chr(self._glyph))
        painter.restore()

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State, scale: float) -> QPixmap:
        pixmap = QPixmap(round(size.width() * scale), round(size.height() * scale))
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, QRect(QPoint(0, 0), size), mode, state)
        painter.end()
        return pixmap


def glyph(code: int, colour: QColor) -> QIcon:
    return QIcon(_Glyph(code, colour))


class Painted:
    """Widgets that paint themselves in the current tokens."""

    k: Tokens = tokens(theme.DARK)


class ToggleSwitch(QAbstractButton):
    """EG's switch, for a setting that takes effect at once: the track is the accent when on, the knob
    slides across, grows a little under the pointer and stretches while pressed."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedSize(TOGGLE)
        self._pos = 0.0
        self._hover = False
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(167)  # EG's "fast"
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(self._moved)
        self.toggled.connect(self._on_toggled)

    def _moved(self, value) -> None:
        self._pos = float(value)
        self.update()

    def _on_toggled(self, on: bool) -> None:
        from .intro import animations_on

        self._slide.stop()
        if not self.isVisible() or not animations_on():
            self._pos = 1.0 if on else 0.0
            self.update()
            return
        self._slide.setStartValue(self._pos)
        self._slide.setEndValue(1.0 if on else 0.0)
        self._slide.start()

    def setChecked(self, on: bool) -> None:  # type: ignore[override]
        super().setChecked(on)
        if not self._slide.state() == QVariantAnimation.State.Running:
            self._pos = 1.0 if self.isChecked() else 0.0
            self.update()

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return TOGGLE

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hover = False
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        k = Painted.k
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(1, 2, 36, 18)
        on = k.accent_hover if self._hover else k.accent
        # Off: a grey track the white knob stands out on. In the light theme it is darker, so the switch
        # stands out on the card as well (3:1).
        off = k.border if k.dark else k.text3
        p.setPen(Qt.PenStyle.NoPen)
        if k.contrast:  # Windows' colours only: an edge when off, the highlight when on
            if self._pos >= 0.5:
                p.setBrush(k.accent if self.isEnabled() else k.text3)
            else:
                p.setPen(QPen(k.text if self.isEnabled() else k.text3, 1))
                p.setBrush(k.window)
            p.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), 8.5, 8.5)
            p.setPen(Qt.PenStyle.NoPen)
        else:
            p.setBrush(k.line if not self.isEnabled() else blend(off, on, self._pos))
            p.drawRoundedRect(track, 9, 9)
        knob = QColor("white") if self.isEnabled() else k.text3
        if k.contrast:
            knob = k.on_accent if self._pos >= 0.5 else (k.text if self.isEnabled() else k.text3)
        p.setBrush(knob)
        radius = 7.0 if self._hover else 6.3
        longer = 4.0 if self.isDown() else 0.0
        centre = track.left() + 9 + self._pos * 18
        p.drawRoundedRect(
            QRectF(centre - radius - longer * self._pos, track.center().y() - radius, 2 * radius + longer, 2 * radius),
            radius,
            radius,
        )
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(k.accent if not k.contrast else k.text, 1.4))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.7, 0.7, -0.7, -0.7), 11, 11)


class Segmented(QWidget):
    """A few choices side by side, in a well; the chosen one is a lighter pill."""

    picked = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(3, 3, 3, 3)
        self._row.setSpacing(2)
        self.setFixedHeight(32)
        self.buttons: dict[str, QToolButton] = {}
        self.current = ""

    def add(self, key: str, text: str) -> QToolButton:
        button = QToolButton(objectName="segment")
        button.setText(text)
        button.setCheckable(True)
        button.setFixedHeight(26)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAccessibleName(text)
        button.clicked.connect(lambda _=False, k=key: self._choose(k))
        self._row.addWidget(button)
        self.buttons[key] = button
        return button

    def set_current(self, key: str) -> None:
        self.current = key
        for k, button in self.buttons.items():
            button.setChecked(k == key)

    def _choose(self, key: str) -> None:
        self.set_current(key)
        self.picked.emit(key)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        k = Painted.k
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(k.border if k.contrast else k.line, 1))
        p.setBrush(k.field)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)


class Swatch(QAbstractButton):
    """A colour set to choose: its picture in a circle, ringed in its own colour when chosen (as EG's
    accent dots are)."""

    def __init__(self, name: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(SWATCH, SWATCH)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip(name)
        self.setAccessibleName(name)
        self._ring = QColor(ORANGE)
        self._hover = False

    def set_picture(self, icon: QIcon, ring: str) -> None:
        self.setIcon(icon)
        self._ring = QColor(ring)
        self.update()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hover = False
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        k = Painted.k
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        self.icon().paint(p, 6, 6, 22, 22, Qt.AlignmentFlag.AlignCenter, mode)
        if self.isChecked():
            ring = k.text if k.contrast else visible(self._ring, k.panel)
            if not self.isEnabled():
                ring = k.text3
            p.setPen(QPen(ring, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(2, 2, 30, 30))
        elif self._hover and self.isEnabled():
            p.setPen(QPen(k.text3, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(2.5, 2.5, 29, 29))
        if self.hasFocus():
            p.setPen(QPen(k.accent if not k.contrast else k.text, 1.4, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(0.7, 0.7, SWATCH - 1.4, SWATCH - 1.4))


__all__ = [
    "Card",
    "INK",
    "ORANGE",
    "Painted",
    "Segmented",
    "Swatch",
    "ToggleSwitch",
    "Tokens",
    "hline",
    "links",
    "palette",
    "set_caption",
    "style_sheet",
    "tokens",
    "visible",
]
