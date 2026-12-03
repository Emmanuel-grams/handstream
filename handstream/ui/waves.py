"""Waves: the connect page's background. Soft ribbons of light drift slowly across a deep gradient, in
the EG family's near-black and orange unless another set of colours is chosen in the settings.

Everything is drawn here, with QPainter. Each ribbon is a few fine strands that sway and twist around a
centre line, with a faint sheet of light between its outer strands. The picture is drawn pixel for pixel
at the screen's own resolution, up to 2K (2560 x 1440); a larger window on a 4K screen is drawn at 2K and
enlarged smoothly. Only the rows the ribbons reach are drawn again for each new picture.

The words stay readable: right behind them the waves fade out and their faint glow mostly does, and the
background is darkened (or, in the light theme, lightened) as far as it takes for every word to keep at
least 4.5:1 against what is left. tests/test_waves.py checks every pixel behind every word. With Windows' high contrast the page is plain; with Windows' animation effects off
the waves stand still; and they only move while the page is on screen, so a hidden, minimised or
mirroring window spends nothing on them.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from . import theme

ORANGE, BLUE, GREEN, PURPLE, GRAPHITE, CUSTOM = "orange", "blue", "green", "purple", "graphite", "custom"
# The colour sets, in the dark theme: (name, background, waves). Orange is the EG family's own.
PRESETS: dict[str, tuple[str, str, str]] = {
    ORANGE: ("Orange", "#111113", "#ff7a3d"),
    BLUE: ("Blue", "#0e1117", "#5b9dff"),
    GREEN: ("Green", "#0f1311", "#56c28a"),
    PURPLE: ("Purple", "#121019", "#a98bff"),
    GRAPHITE: ("Graphite", "#141416", "#a0a0aa"),
}
SLOW, NORMAL, FAST = "slow", "normal", "fast"
SPEEDS = {SLOW: 0.5, NORMAL: 1.0, FAST: 1.8}

FPS = 24  # on Windows, whose timers tick every 15.6 ms, about 21 a second
MOST_PIXELS = 2560 * 1440  # 2K: up to this many, drawn at the screen's own resolution
WORDS_FEATHER = 56  # the waves fade out behind the words, and come back over this many pixels around them
GLOW_FEATHER = 3.0  # the glow, over three times as many, and only partly: cut off, it would show a box
GLOW_CLEAR = 0.6
READABLE = 4.5  # WCAG's contrast for words
START_PHASE = 23.0  # the first picture: the ribbons already well under way

# Each ribbon: where its centre lies (share of the height); two waves it sways with, each (height, how
# many across the page, speed, start); its half-width and twist (width, how many across, speed, start);
# its strands; and its brightness. Speeds are radians a second at the normal speed: slow, calm movement.
_RIBBONS = (
    (0.66, (0.050, 0.55, 0.23, 0.0), (0.022, 1.30, -0.31, 1.7), (0.070, 0.45, 0.19, 0.6), 9, 1.00),
    (0.72, (0.040, 0.75, -0.17, 2.1), (0.018, 1.70, 0.27, 0.4), (0.055, 0.60, -0.23, 2.4), 7, 0.70),
    (0.60, (0.034, 0.40, 0.13, 4.0), (0.015, 1.10, 0.21, 3.1), (0.042, 0.35, 0.15, 5.0), 6, 0.50),
)
_POINTS = 36  # across each strand


@dataclass(frozen=True)
class WaveStyle:
    background: str = PRESETS[ORANGE][1]  # as in the dark theme
    waves: str = PRESETS[ORANGE][2]
    speed: float = SPEEDS[NORMAL]


@dataclass(frozen=True)
class Look:
    """A style as it is drawn in a theme."""

    top: str
    bottom: str
    waves: str
    light: bool


def _words(t: theme.Theme) -> tuple[str, ...]:
    return (t.text, t.text2, t.muted, t.strong, t.link)


def _mix(a: QColor, b: QColor, k: float) -> QColor:
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * k,
        a.greenF() + (b.greenF() - a.greenF()) * k,
        a.blueF() + (b.blueF() - a.blueF()) * k,
    )


def _shift(colour: QColor, lighter: bool, until) -> QColor:
    """The colour, lighter or darker a step at a time until `until` holds (or it can go no further)."""
    h, s, l, _ = colour.getHslF()
    h = max(h, 0.0)  # greys have no hue
    for _ in range(101):
        if until(colour):
            break
        l = min(1.0, l + 0.01) if lighter else max(0.0, l - 0.01)
        colour = QColor.fromHslF(h, s, l)
    return colour


def readable_background(colour: str, t: theme.Theme) -> str:
    """The colour, darkened (lightened in a light theme) as little as it takes for every word on the
    page to keep 4.5:1 against it, with room to spare for what is left of the waves behind them."""
    light = theme.luminance(t.window) > 0.5
    words = _words(t)
    return _shift(
        QColor(colour), light, lambda c: min(theme.contrast_ratio(w, c.name()) for w in words) >= READABLE * 1.25
    ).name()


def look(style: WaveStyle, t: theme.Theme) -> Look:
    wave = QColor(style.waves)
    light = theme.luminance(t.window) > 0.5
    if light:
        # A pale shade of the background's own hue, as light as the window.
        h, s, _, _ = QColor(style.background).getHslF()
        base = QColor.fromHslF(max(h, 0.0), min(s, 0.3), 0.95)
    else:
        base = QColor(style.background)
    top = readable_background(base.name(), t)
    bottom = readable_background(_mix(QColor(top), wave, 0.08).name(), t)
    # Waves that would hardly show on their background are taken a little further from it.
    wave = _shift(wave, not light, lambda c: theme.contrast_ratio(c.name(), top) >= 2.2)
    return Look(top, bottom, wave.name(), light)


def _strands(phase: float, w: float, h: float) -> list[tuple[np.ndarray, np.ndarray, float]]:
    """Each ribbon's strands, top to bottom: (x, y of each strand, the ribbon's brightness)."""
    u = np.linspace(-0.04, 1.04, _POINTS)
    x = u * w
    out = []
    for y, (a1, f1, s1, p1), (a2, f2, s2, p2), (width, f3, s3, p3), count, bright in _RIBBONS:
        centre = y + a1 * np.sin(math.tau * f1 * u + s1 * phase + p1) + a2 * np.sin(math.tau * f2 * u + s2 * phase + p2)
        spread = width * np.sin(math.tau * f3 * u + s3 * phase + p3)  # through nothing: the ribbon twists
        k = np.linspace(-1.0, 1.0, count)[:, None]
        # each strand drifts a little on its own, so they don't stay exactly parallel
        own = 0.004 * np.sin(math.tau * 1.9 * u[None, :] + 0.4 * phase + np.arange(count)[:, None] * 1.3)
        ys = (centre[None, :] + spread[None, :] * k + own) * h
        out.append((x, ys, bright))
    return out


def band(height: int) -> tuple[int, int]:
    """The rows the ribbons can ever reach, at this height: only these change from one picture to the next."""
    reach = [(y, a1 + a2 + width + 0.004) for y, (a1, *_), (a2, *_), (width, *_), *_ in _RIBBONS]
    top = min(y - r for y, r in reach)
    bottom = max(y + r for y, r in reach)
    return max(0, math.floor(top * height) - 2), min(height, math.ceil(bottom * height) + 2)


def detail(ratio: float, width: float, height: float) -> float:
    """The picture's pixels per point on a page of this size: the screen's own, up to 2K in all."""
    return min(ratio, math.sqrt(MOST_PIXELS / max(1.0, width * height)))


class Painter:
    """Draws the waves into pictures of one size. What doesn't move is drawn once per size; each new
    picture draws the background again over the rows the ribbons can reach (`band`), the ribbons over
    it, and the background back where the words are."""

    def __init__(self) -> None:
        self._key: Optional[tuple] = None
        self._base = self._behind_words = self._frame = QImage()
        self._words = QRect()  # where the background goes back over the ribbons
        self._band = (0, 0)
        self._inks: list[tuple[QColor, QPen, QPen, QPen]] = []

    def frame(self, size: QSize, lk: Look, phase: float, clear: Sequence[QRectF] = (), feather: float = 28.0) -> QImage:
        """The picture at `size`, `phase` seconds in. `clear` are the words' places, in its pixels."""
        key = (size.width(), size.height(), lk, tuple((r.x(), r.y(), r.width(), r.height()) for r in clear), feather)
        if key != self._key:
            self._key = key
            self._prepare(size, lk, clear, feather)
        w, h = size.width(), size.height()
        top, bottom = self._band
        p = QPainter(self._frame)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.drawImage(0, top, self._base, 0, top, w, bottom - top)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # light adds up, as light does; on a light page the ribbons lie over it
        p.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceOver if lk.light else QPainter.CompositionMode.CompositionMode_Plus
        )
        for (x, ys, _), (sheet, edge_pen, inner_pen, glow_pen) in zip(_strands(phase, w, h), self._inks):
            xs = x.tolist()
            strands = [list(map(QPointF, xs, y.tolist())) for y in ys]  # each point made once
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(sheet)
            # without smoothing (four times quicker): its edges lie under the outer strands, which have it
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.drawPolygon(QPolygonF(strands[0] + strands[-1][::-1]), Qt.FillRule.WindingFill)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            last = len(strands) - 1
            for i, points in enumerate(strands):
                line = QPolygonF(points)
                if i in (0, last):
                    p.setPen(edge_pen)
                    p.drawPolyline(line)
                    p.setPen(glow_pen)  # and a fainter one beside it: the outer strands glow a little
                    p.drawPolyline(line.translated(0, 1.0))
                else:
                    p.setPen(inner_pen)
                    p.drawPolyline(line)
        if not self._words.isEmpty():
            # the background back behind the words: it is the background with the fade as its alpha
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.drawImage(self._words.topLeft(), self._behind_words, self._words)
        p.end()
        return self._frame

    def _prepare(self, size: QSize, lk: Look, clear: Sequence[QRectF], feather: float) -> None:
        w, h = size.width(), size.height()
        fmt = QImage.Format.Format_ARGB32_Premultiplied
        top, bottom = self._band = band(h)
        # Each ribbon's inks: its sheet, its outer and inner strands, and the outer strands' glow.
        boost = 1.25 if lk.light else 1.0  # thin lines on white need a little more to show as much
        self._inks = []
        for *_, bright in _RIBBONS:
            sheet = QColor(lk.waves)
            sheet.setAlphaF(0.08 * bright)
            pens = []
            for alpha in (0.62, 0.22, 0.62 * 0.4):
                ink = QColor(lk.waves)
                ink.setAlphaF(min(1.0, alpha * bright * boost))
                pen = QPen(ink, 1.0)
                pen.setCosmetic(True)  # one pixel wide, at any scale: Qt's quick line drawing
                pens.append(pen)
            self._inks.append((sheet, *pens))
        fade = _fade(w, h, clear, feather)
        glow_mask = _clear_mask(w, h, clear, feather * GLOW_FEATHER, GLOW_CLEAR)
        # The background: a gradient down the page, and a glow where the ribbons run.
        self._base = QImage(w, h, fmt)
        p = QPainter(self._base)
        gradient = QLinearGradient(0, 0, 0, h)
        gradient.setColorAt(0.0, QColor(lk.top))
        gradient.setColorAt(1.0, QColor(lk.bottom))
        p.fillRect(0, 0, w, h, gradient)
        glow = QImage(w, h, fmt)
        glow.fill(Qt.GlobalColor.transparent)
        g = QPainter(glow)
        g.setRenderHint(QPainter.RenderHint.Antialiasing)
        centre = QPointF(w * 0.5, h * 0.67)
        radius = max(w, h) * 0.55
        radial = QRadialGradient(centre, radius)
        inner, outer = QColor(lk.waves), QColor(lk.waves)
        inner.setAlphaF(0.10 if lk.light else 0.16)
        outer.setAlphaF(0.0)
        radial.setColorAt(0.0, inner)
        radial.setColorAt(1.0, outer)
        g.setPen(Qt.PenStyle.NoPen)
        g.setBrush(radial)
        g.translate(centre)
        g.scale(1.0, 0.45)  # a wide, low glow
        g.translate(-centre)
        g.drawEllipse(centre, radius, radius)
        g.resetTransform()
        g.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        g.drawImage(0, 0, glow_mask)
        g.end()
        p.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceOver if lk.light else QPainter.CompositionMode.CompositionMode_Plus
        )
        p.drawImage(0, 0, glow)
        p.end()
        self._frame = self._base.copy()  # the rows outside the band never change
        # The background as it goes back behind the words: each pixel at the fade's strength. Only the
        # part within the band, and where there is any fade, is drawn for each picture.
        base = np.frombuffer(self._base.constBits(), np.uint8).reshape(h, self._base.bytesPerLine() // 4, 4)[:, :w]
        behind = np.ascontiguousarray((base.astype(np.float32) * fade[..., None]).round().astype(np.uint8))
        self._behind_words = QImage(behind.data, w, h, w * 4, fmt).copy()
        rows = np.flatnonzero(fade[top:bottom].max(axis=1) > 0) + top
        cols = np.flatnonzero(fade[top:bottom].max(axis=0) > 0) if len(rows) else []
        self._words = QRect() if not len(rows) else QRect(
            int(cols[0]), int(rows[0]), int(cols[-1] - cols[0] + 1), int(rows[-1] - rows[0] + 1)
        )


def _fade(w: int, h: int, clear: Sequence[QRectF], feather: float) -> np.ndarray:
    """How far the waves fade out at each pixel: entirely over the words (1), coming back over `feather`
    pixels around them (to 0)."""
    amount = np.zeros((h, w), np.float32)
    if clear:
        ys = np.arange(h, dtype=np.float32)[:, None] + 0.5
        xs = np.arange(w, dtype=np.float32)[None, :] + 0.5
        for r in clear:
            dx = np.maximum(np.maximum(r.left() - xs, xs - r.right()), 0.0)
            dy = np.maximum(np.maximum(r.top() - ys, ys - r.bottom()), 0.0)
            k = np.clip(1.0 - np.hypot(dx, dy) / max(feather, 1.0), 0.0, 1.0)
            amount = np.maximum(amount, k * k * (3 - 2 * k))
    return amount


def _clear_mask(w: int, h: int, clear: Sequence[QRectF], feather: float, strength: float = 1.0) -> QImage:
    """The fade as a picture's alpha, at `strength` (1: all of it)."""
    amount = _fade(w, h, clear, feather)
    pixels = np.zeros((h, w, 4), np.uint8)
    pixels[..., 3] = np.round(amount * strength * 255).astype(np.uint8)  # only the alpha counts
    return QImage(pixels.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()


def swatch(background: str, waves: str, size: int = 22) -> QIcon:
    """A colour set's button: its background, with a wave across it."""
    ratio = 3.0
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    disc = QPainterPath()
    disc.addEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    p.fillPath(disc, QColor(background))
    p.setClipPath(disc)
    for lift, alpha, width in ((0.0, 1.0, 2.0), (-0.2, 0.5, 1.2)):
        wave = QPainterPath()
        for i in range(25):
            u = i / 24
            point = QPointF(u * size, size * (0.6 + lift + 0.13 * math.sin(math.tau * (u * 0.9 + 0.1))))
            wave.lineTo(point) if i else wave.moveTo(point)
        colour = QColor(waves)
        colour.setAlphaF(alpha)
        p.strokePath(wave, QPen(colour, width))
    p.setClipping(False)
    p.setPen(QPen(QColor(128, 128, 128, 150), 1.0))  # an edge, so a dark set shows on a dark panel
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    p.end()
    return QIcon(pixmap)


CHIP_SIZE = QSize(18, 12)  # a 12 px dot, and room before the button's words


def chip(colour: str, size: int = 12) -> QIcon:
    """A dot of one colour, for a button that chooses it."""
    ratio = 3.0
    pixmap = QPixmap(round((size + 6) * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(128, 128, 128, 150), 1.0))
    p.setBrush(QColor(colour))
    p.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    p.end()
    return QIcon(pixmap)


class WavesBackground(QWidget):
    """Fills the connect page, under its words. Plain (the theme's window colour) when there is no style."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)  # every pixel is drawn
        self._style: Optional[WaveStyle] = None
        self._theme = theme.DARK
        self._look: Optional[Look] = None
        self._moving = True
        self._clear: list[QRect] = []
        self._phase = START_PHASE
        self._last = 0.0
        self._painter = Painter()
        self._timer = QTimer(self, interval=round(1000 / FPS))
        self._timer.timeout.connect(self._tick)
        self._watched: Optional[QObject] = None
        self._shown_key: Optional[tuple] = None
        self._shown = QImage()
        self.frames = 0  # pictures drawn so far: for the tests and for measuring

    # ---- what to draw ----

    def set_style(self, style: Optional[WaveStyle], t: theme.Theme, moving: bool) -> None:
        """`style` None: plain. `moving` False: a still picture (Windows' animation effects are off)."""
        self._style, self._theme, self._moving = style, t, moving
        self._look = look(style, t) if style is not None else None
        self._update_running()
        self.update()

    def set_clear(self, rects: Sequence[QRect]) -> None:
        """Where the words are, in this widget's coordinates."""
        rects = [QRect(r) for r in rects]
        if rects != self._clear:
            self._clear = rects
            self.update()

    @property
    def style_shown(self) -> Optional[WaveStyle]:
        return self._style

    @property
    def look_shown(self) -> Optional[Look]:
        return self._look

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def picture(self, ratio: Optional[float] = None) -> QImage:
        """The background as it is drawn now, in its own pixels (`scale` of them to a point)."""
        ratio = self.devicePixelRatioF() if ratio is None else ratio
        if self._look is None:
            image = QImage(self._size(ratio), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(QColor(self._theme.window))
            return image
        scale = self.scale(ratio)
        clear = [QRectF(r.x() * scale, r.y() * scale, r.width() * scale, r.height() * scale) for r in self._clear]
        size = self._size(ratio)
        key = (size.width(), size.height(), self._look, tuple(c.getRect() for c in clear), self._phase)
        if key != self._shown_key:  # drawn again only when something changed, not for each repaint
            self._shown_key = key
            self._shown = self._painter.frame(size, self._look, self._phase, clear, WORDS_FEATHER * scale)
            self.frames += 1
        return self._shown

    def scale(self, ratio: Optional[float] = None) -> float:
        """The picture's pixels per point on the page: the screen's own, up to 2K."""
        return detail(self.devicePixelRatioF() if ratio is None else ratio, self.width(), self.height())

    def _size(self, ratio: float) -> QSize:
        scale = self.scale(ratio)
        return QSize(max(1, round(self.width() * scale)), max(1, round(self.height() * scale)))

    # ---- moving only while it can be seen ----

    def _should_run(self) -> bool:
        window = self.window()
        return (
            self._style is not None
            and self._moving
            and self.isVisible()
            and not window.isMinimized()
            and not window.isHidden()
        )

    def _update_running(self) -> None:
        run = self._should_run()
        if run and not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()
        elif not run and self._timer.isActive():
            self._timer.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        speed = self._style.speed if self._style is not None else 0.0
        self._phase += min(now - self._last, 0.1) * speed  # a late tick doesn't make the waves jump
        self._last = now
        self.update(self._moving_rect())  # the rest of the page stays as it is

    def _moving_rect(self) -> QRect:
        """The part of the page the ribbons can reach, in its own coordinates."""
        scale = self.scale()
        top, bottom = band(self._size(self.devicePixelRatioF()).height())
        return QRect(0, math.floor(top / scale) - 2, self.width(), math.ceil((bottom - top) / scale) + 4)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        window = self.window()
        if window is not self._watched:
            if self._watched is not None:
                self._watched.removeEventFilter(self)
            window.installEventFilter(self)
            self._watched = window
        self._update_running()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self._update_running()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if event.type() in (QEvent.Type.WindowStateChange, QEvent.Type.Show, QEvent.Type.Hide):
            self._update_running()
        return False

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        if self._look is None:
            p.fillRect(self.rect(), QColor(self._theme.window))
            return
        frame = self.picture()
        if self.scale() < self.devicePixelRatioF() - 1e-6:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)  # above 2K: enlarged, smoothly
        p.drawImage(QRectF(self.rect()), frame)  # otherwise pixel for pixel


__all__ = [
    "BLUE",
    "CHIP_SIZE",
    "CUSTOM",
    "FAST",
    "GRAPHITE",
    "GREEN",
    "Look",
    "NORMAL",
    "ORANGE",
    "PRESETS",
    "PURPLE",
    "SLOW",
    "SPEEDS",
    "WaveStyle",
    "WavesBackground",
    "band",
    "chip",
    "detail",
    "look",
    "readable_background",
    "swatch",
]
