"""Where the phone's picture sits in the window, and which phone point a window point is.

Phone coordinates are 0..1 in the panel's native portrait frame, whatever way the picture is turned.
``rotation`` is the clockwise turn, in degrees, that makes the panel image upright.
"""

from __future__ import annotations

from dataclasses import dataclass


def normalize_rotation(degrees: int) -> int:
    return degrees % 360


def upright_to_panel(u: float, v: float, rotation: int) -> tuple[float, float]:
    """A point of the upright picture (0..1) as a point of the panel (0..1)."""
    rotation = normalize_rotation(rotation)
    if rotation == 90:  # panel turned clockwise: its left edge is now on top
        return v, 1.0 - u
    if rotation == 180:
        return 1.0 - u, 1.0 - v
    if rotation == 270:
        return 1.0 - v, u
    return u, v


def panel_to_upright(x: float, y: float, rotation: int) -> tuple[float, float]:
    return upright_to_panel(x, y, -rotation)


@dataclass(frozen=True)
class Viewport:
    """The upright picture's rectangle inside the window, in window (device) pixels."""

    x: float
    y: float
    width: float
    height: float
    rotation: int

    @classmethod
    def fit(
        cls, window: tuple[float, float], panel: tuple[float, float], rotation: int, exact_size: bool = False
    ) -> "Viewport":
        """Centre the picture: as large as fits, or at one picture pixel per screen pixel."""
        pw, ph = panel
        if normalize_rotation(rotation) in (90, 270):
            pw, ph = ph, pw
        ww, wh = window
        scale = 1.0 if exact_size else min(ww / pw, wh / ph)
        w, h = pw * scale, ph * scale
        x, y = (ww - w) / 2, (wh - h) / 2
        if exact_size:  # whole pixels, or every pixel gets smeared across two
            x, y = round(x), round(y)
        return cls(x, y, w, h, normalize_rotation(rotation))

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.width and self.y <= py < self.y + self.height

    def to_upright(self, px: float, py: float) -> tuple[float, float]:
        """Clamped, so a drag that leaves the picture keeps its last edge position."""
        u = (px - self.x) / self.width if self.width else 0.0
        v = (py - self.y) / self.height if self.height else 0.0
        return min(max(u, 0.0), 1.0), min(max(v, 0.0), 1.0)

    def to_panel(self, px: float, py: float) -> tuple[float, float]:
        return upright_to_panel(*self.to_upright(px, py), self.rotation)

    def from_panel(self, x: float, y: float) -> tuple[float, float]:
        """Where a point of the panel (0..1) is in the window."""
        u, v = panel_to_upright(x, y, self.rotation)
        return self.x + u * self.width, self.y + v * self.height
