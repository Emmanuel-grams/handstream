"""The intro when Handstream starts: the icon comes together and the name appears, then both give way to the
window. About two seconds; a click or a key ends it at once, and the app works underneath all along.

The pictures are the icon's own parts (tools/draw_intro.py), drawn 512 px and lying exactly over each other.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPixmap, QRadialGradient
from PySide6.QtWidgets import QWidget

NAME = "Handstream"
PICTURES = Path(__file__).resolve().parent.parent / "assets" / "intro"
BACKGROUND = QColor("#0e0f12")  # the window's own, in the dark theme
# Where the waves start, in the 512 px pictures: the phone's top right corner.
WAVE_ORIGIN = QPointF(241, 228)

# The timeline, in seconds.
TOTAL = 2.15
OUT_AT = 1.75  # from here the intro gives way to the window
QUICK_OUT = 0.16  # when a click or a key ends it


def animations_on() -> bool:
    """Windows' own switch (Settings > Accessibility > Visual effects > Animation effects)."""
    try:
        import ctypes

        on = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0):  # SPI_GETCLIENTAREAANIMATION
            return bool(on.value)
    except (AttributeError, OSError):
        pass
    return True


def _clamp(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def _ramp(t: float, start: float, length: float) -> float:
    return _clamp((t - start) / length)


def _out_expo(k: float) -> float:
    return 1.0 if k >= 1 else 1 - math.pow(2, -10 * k)


def _out_back(k: float) -> float:
    c = 1.4
    k -= 1
    return 1 + (c + 1) * k * k * k + c * k * k


def _smooth(k: float) -> float:
    return k * k * (3 - 2 * k)


class Intro(QWidget):
    done = Signal()

    def __init__(self, parent: QWidget, background: str = BACKGROUND.name(), text: tuple[str, str] = ("#ffffff", "#c9cfe4")) -> None:
        super().__init__(parent)
        self._background = QColor(background)
        self._text = (QColor(text[0]), QColor(text[1]))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"{NAME} is starting")
        self._pictures = {name: QPixmap(str(PICTURES / f"{name}.png")) for name in ("tile", "phone", "near", "far")}
        self._t = 0.0
        self._out_from: Optional[float] = None  # when a quick end began
        self._ended = False
        self._focus: Optional[QWidget] = None
        font = QFont("Segoe UI")
        font.setWeight(QFont.Weight.Light)
        self._font = font
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(TOTAL)
        self._animation.setDuration(round(TOTAL * 1000))
        self._animation.setEasingCurve(QEasingCurve.Type.Linear)
        self._animation.valueChanged.connect(self._step)
        self._animation.finished.connect(self.finish)
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())

    def play(self) -> None:
        if any(p.isNull() for p in self._pictures.values()):
            self.finish()  # the pictures are missing: no intro rather than half of one
            return
        from PySide6.QtWidgets import QApplication

        self._focus = QApplication.focusWidget()
        self.raise_()
        self.show()
        self.setFocus()
        self._animation.start()

    def finish(self) -> None:
        """Gone at once."""
        if self._ended:
            return
        self._ended = True
        self._animation.stop()
        if self.parent() is not None:
            self.parent().removeEventFilter(self)
        if self._focus is not None:
            try:
                self._focus.setFocus()
            except RuntimeError:  # deleted meanwhile
                pass
        self.close()
        self.done.emit()

    def skip(self) -> None:
        """A click or a key: the window, quickly."""
        if self._out_from is None and self._t < OUT_AT:
            self._out_from = self._t

    # ---- events

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.parent().rect())
        return False

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.skip()
        event.accept()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        self.skip()
        event.accept()

    def _step(self, value: float) -> None:
        self._t = float(value)
        if self._out_from is not None and self._t - self._out_from >= QUICK_OUT:
            self.finish()
            return
        self.update()

    # ---- drawing

    def _away(self) -> float:
        """How far it has given way to the window: 0 to 1."""
        if self._out_from is not None:
            return _smooth(_clamp((self._t - self._out_from) / QUICK_OUT))
        return _smooth(_ramp(self._t, OUT_AT, TOTAL - OUT_AT))

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        t, away = self._t, self._away()
        p = QPainter(self)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        p.setOpacity(1 - away)
        p.fillRect(self.rect(), self._background)
        w, h = self.width(), self.height()
        size = max(110.0, min(230.0, min(w, h) * 0.36))
        name_px = size * 0.23
        gap = size * 0.14
        group = size + gap + name_px * 1.3
        top = (h - group) / 2 - h * 0.03
        centre = QPointF(w / 2, top + size / 2)
        grow = 1 + 0.06 * away  # it leaves towards you
        self._glow(p, centre, size, t, away)
        k = size / 512 * grow

        def picture(name: str, alpha: float, scale: float = 1.0, dy: float = 0.0, origin: QPointF = QPointF(256, 256)) -> None:
            if alpha <= 0:
                return
            p.save()
            p.setOpacity((1 - away) * _clamp(alpha))
            p.translate(centre.x(), centre.y() + dy)
            p.scale(k, k)
            p.translate(-256, -256)
            if scale != 1.0:
                p.translate(origin)
                p.scale(scale, scale)
                p.translate(-origin)
            p.drawPixmap(0, 0, self._pictures[name])
            p.restore()

        settle = _out_expo(_ramp(t, 0.0, 0.55))
        picture("tile", _ramp(t, 0.0, 0.30), 0.86 + 0.14 * settle)
        rise = _out_back(_ramp(t, 0.16, 0.48))
        picture("phone", _ramp(t, 0.16, 0.22), 1.0, size * 0.16 * (1 - rise))
        for name, start in (("near", 0.48), ("far", 0.62)):
            spread = _out_back(_ramp(t, start, 0.40))
            picture(name, _ramp(t, start, 0.16), 0.35 + 0.65 * spread, 0.0, WAVE_ORIGIN)
        self._name(p, QPointF(w / 2, top + size + gap), name_px, t, away)
        p.end()

    def _glow(self, p: QPainter, centre: QPointF, size: float, t: float, away: float) -> None:
        """Warm light behind the icon, brighter for a moment as the waves go out."""
        burst = _ramp(t, 0.55, 0.12) * math.exp(-max(0.0, t - 0.67) * 2.4)
        strength = (0.18 * _ramp(t, 0.05, 0.6) + 0.22 * burst) * (1 - away)
        if strength <= 0:
            return
        radius = size * (1.25 + 0.25 * burst)
        gradient = QRadialGradient(centre, radius)
        colour = QColor(255, 122, 61)
        for at, alpha in ((0.0, strength), (0.45, strength * 0.45), (1.0, 0.0)):
            colour.setAlphaF(alpha)
            gradient.setColorAt(at, colour)
        p.save()
        p.setOpacity(1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(gradient)
        p.drawEllipse(centre, radius, radius)
        p.restore()

    def _name(self, p: QPainter, at: QPointF, px: float, t: float, away: float) -> None:
        """The letters come in one after another, from slightly apart and below."""
        font = QFont(self._font)
        font.setPixelSize(max(12, round(px)))
        metrics = QFontMetricsF(font)
        advances = [metrics.horizontalAdvance(ch) for ch in NAME]
        width = sum(advances)
        spread = 1 + 0.22 * (1 - _out_expo(_ramp(t, 0.80, 1.1))) + 0.05 * away
        x = at.x() - width * spread / 2
        baseline = at.y() + metrics.ascent()
        gradient = QLinearGradient(0, at.y(), 0, at.y() + metrics.height())
        gradient.setColorAt(0, self._text[0])
        gradient.setColorAt(1, self._text[1])
        for i, (ch, advance) in enumerate(zip(NAME, advances)):
            k = _out_expo(_ramp(t, 0.80 + 0.035 * i, 0.5))
            if k > 0:
                path = QPainterPath()
                path.addText(QPointF(x + advance * (spread - 1) / 2, baseline + px * 0.28 * (1 - k)), font, ch)
                p.save()
                p.setOpacity((1 - away) * k)
                p.fillPath(path, gradient)
                p.restore()
            x += advance * spread


__all__ = ["Intro", "animations_on"]
