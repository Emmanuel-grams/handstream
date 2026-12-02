"""Wheel scrolling and pinching, as the finger movements the phone expects."""

from __future__ import annotations

from typing import Callable, Optional, Sequence

from PySide6.QtCore import QObject, QTimer

from ..backends.base import Contact
from ..core.geometry import panel_to_upright, upright_to_panel

Send = Callable[[Sequence[Contact]], None]

_SCROLL_FINGER = 1
_EDGE = 0.06  # swipes that start or end here would trigger system gestures


class ScrollGesture(QObject):
    """One finger that follows the wheel, then rests before lifting so the page does not fly on."""

    TICK_MS = 8
    IDLE_TICKS = 14

    def __init__(self, send: Send, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._send = send
        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._home = (0.5, 0.5)
        self._at: Optional[tuple[float, float]] = None  # upright
        self._remaining = [0.0, 0.0]
        self._rotation = 0
        self._idle = 0

    @property
    def active(self) -> bool:
        return self._at is not None

    def move(self, panel_point: tuple[float, float], du: float, dv: float, rotation: int) -> None:
        u, v = panel_to_upright(*panel_point, rotation)
        self._home = (min(max(u, _EDGE), 1 - _EDGE), min(max(v, _EDGE), 1 - _EDGE))
        self._rotation = rotation
        self._remaining[0] += du
        self._remaining[1] += dv
        self._idle = 0
        if self._at is None:
            self._put(self._home)
        if not self._timer.isActive():
            self._timer.start()

    def _put(self, at: tuple[float, float]) -> None:
        self._at = at
        self._send([Contact(_SCROLL_FINGER, *upright_to_panel(*at, self._rotation))])

    def _lift(self) -> None:
        if self._at is not None:
            self._send([Contact(_SCROLL_FINGER, *upright_to_panel(*self._at, self._rotation), touching=False)])
            self._at = None

    def _tick(self) -> None:
        if self._at is None:
            if abs(self._remaining[0]) + abs(self._remaining[1]) > 1e-3:
                self._put(self._home)
            else:
                self._timer.stop()
            return
        step = [r * 0.28 for r in self._remaining]
        if max(abs(step[0]), abs(step[1])) < 4e-4:
            self._remaining = [0.0, 0.0]
            self._idle += 1
            if self._idle == 2:
                self._put(self._at)  # a resting sample: zero speed at the moment of lifting
            if self._idle >= self.IDLE_TICKS:
                self._lift()
                self._timer.stop()
            return
        self._idle = 0
        u, v = self._at[0] + step[0], self._at[1] + step[1]
        if not (_EDGE <= u <= 1 - _EDGE and _EDGE <= v <= 1 - _EDGE):
            # Out of room: lift, and carry on from where the cursor is.
            self._lift()
            return
        self._remaining = [r - s for r, s in zip(self._remaining, step)]
        self._put((u, v))

    def cancel(self) -> None:
        self._remaining = [0.0, 0.0]
        self._timer.stop()
        self._lift()


class PinchGesture(QObject):
    """Two fingers either side of the cursor."""

    TICK_MS = 10
    IDLE_TICKS = 22
    SPREAD = 0.11

    def __init__(self, send: Send, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._send = send
        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._center: Optional[tuple[float, float]] = None
        self._spread = self._target = self.SPREAD
        self._idle = 0

    @property
    def active(self) -> bool:
        return self._center is not None

    def zoom(self, panel_point: tuple[float, float], factor: float) -> None:
        if self._center is None:
            room = self.SPREAD * 1.6
            self._center = tuple(min(max(c, room), 1 - room) for c in panel_point)  # type: ignore[assignment]
            self._spread = self._target = self.SPREAD
            self._report()
        self._target = min(max(self._target * factor, 0.03), 0.40)
        self._idle = 0
        if not self._timer.isActive():
            self._timer.start()

    def _report(self, touching: bool = True) -> None:
        assert self._center is not None
        x, y = self._center
        half = self._spread / 2
        self._send(
            [
                Contact(0, min(max(x - half, 0.02), 0.98), min(max(y - half, 0.02), 0.98), touching),
                Contact(1, min(max(x + half, 0.02), 0.98), min(max(y + half, 0.02), 0.98), touching),
            ]
        )

    def _tick(self) -> None:
        if self._center is None:
            self._timer.stop()
            return
        if abs(self._target - self._spread) > 8e-4:
            self._spread += (self._target - self._spread) * 0.3
            self._idle = 0
            self._report()
            return
        self._idle += 1
        if self._idle >= self.IDLE_TICKS:
            self.cancel()

    def cancel(self) -> None:
        self._timer.stop()
        if self._center is not None:
            self._report(touching=False)
            self._center = None
