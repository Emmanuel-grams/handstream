"""Lossless refinement.

Live video from a phone is always compressed. Exact captures are not, but they are far too slow to
show motion. This combines them: the screen is split into 32-pixel tiles, and each tile shows the
exact capture for as long as the live video says that tile has not changed since it was taken, and
the live video otherwise. A still screen is therefore pixel-exact, and typing in a text field drops
only that field to video while everything around it stays exact.

The video is compared with the video frame that was current when the capture was requested, never
with the capture itself, so compression noise does not count as change.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np

TILE = 32  # video pixels
_STEP = 2  # every other pixel is enough to notice a change
_SMALL_TILE = TILE // _STEP

_PIXEL_DELTA = 14  # a pixel this different has changed...
_PIXEL_COUNT = 3  # ...and this many of them change the tile
_MEAN_DELTA = 2.5  # catches fades and dimming, where no single pixel moves far
_WHOLE_FRAME_SHARE = 0.35  # past this, showing a patchwork looks worse than showing video

QUIET_SECONDS = 0.25
MIN_CAPTURE_INTERVAL = 0.25
MINOR_CHANGE_SHARE = 0.02  # blinking cursors, clocks, spinners
MINOR_CAPTURE_INTERVAL = 2.5


def downsample(y: np.ndarray) -> np.ndarray:
    """Luma at half resolution, padded to whole tiles."""
    small = y[::_STEP, ::_STEP]
    h, w = small.shape
    pad_h, pad_w = -h % _SMALL_TILE, -w % _SMALL_TILE
    if pad_h or pad_w:
        return np.pad(small, ((0, pad_h), (0, pad_w)), mode="edge")
    return np.ascontiguousarray(small)


def changed_tiles(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Boolean grid of the tiles that differ between two downsampled frames."""
    rows, cols = a.shape[0] // _SMALL_TILE, a.shape[1] // _SMALL_TILE
    if np.array_equal(a, b):  # the usual case for a still screen
        return np.zeros((rows, cols), bool)
    delta = np.maximum(a, b)
    delta -= np.minimum(a, b)
    blocks = delta.reshape(rows, _SMALL_TILE, cols, _SMALL_TILE)
    strong = (blocks > _PIXEL_DELTA).sum(axis=3, dtype=np.uint8).sum(axis=1, dtype=np.uint16)
    total = blocks.sum(axis=3, dtype=np.uint16).sum(axis=1, dtype=np.uint32)
    return (strong >= _PIXEL_COUNT) | (total > _MEAN_DELTA * _SMALL_TILE * _SMALL_TILE)


def grow(tiles: np.ndarray) -> np.ndarray:
    """Include neighbours, so soft edges of a change are not left behind."""
    padded = np.pad(tiles, 1)
    out = tiles.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            out |= padded[1 + dy : padded.shape[0] - 1 + dy, 1 + dx : padded.shape[1] - 1 + dx]
    return out


@dataclass(frozen=True)
class RefineView:
    """What the renderer needs: the tiles that must show video (True), or None for all of them."""

    dirty: Optional[np.ndarray]
    generation: int

    @property
    def fully_exact(self) -> bool:
        return self.dirty is not None and not self.dirty.any()


class RefineTracker:
    """Thread-safe: frames arrive on the decoder thread, captures on the session thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reset_locked()
        self._generation = 0

    def _reset_locked(self) -> None:
        self._size: Optional[tuple[int, ...]] = None  # tiles are padded, so this can change when they do not
        self._current: Optional[np.ndarray] = None
        self._reference: Optional[np.ndarray] = None
        self._candidate: Optional[np.ndarray] = None
        self._moved_during_capture: Optional[np.ndarray] = None
        self._sticky: Optional[np.ndarray] = None
        self._dirty: Optional[np.ndarray] = None
        self._last_motion = time.monotonic()
        self._last_capture = float("-inf")
        self._capturing = False

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()
            self._generation += 1

    def on_frame(self, y: np.ndarray, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        small = downsample(y)
        with self._lock:
            previous, self._current = self._current, small
            resized, self._size = self._size != y.shape, y.shape
            if previous is None or resized:
                # First frame, or the stream changed size: nothing captured so far applies.
                self._reference = self._candidate = self._dirty = self._sticky = None
                self._moved_during_capture = None
                self._last_motion = now
                self._generation += 1
                return
            moved = changed_tiles(small, previous)
            if moved.any():
                self._last_motion = now
            if self._candidate is not None:
                against = changed_tiles(small, self._candidate)
                self._moved_during_capture = (
                    against
                    if self._moved_during_capture is None
                    else self._moved_during_capture | against
                )
            self._update_dirty_locked()

    def _update_dirty_locked(self) -> None:
        if self._reference is None or self._current is None:
            self._dirty = None
            return
        tiles = changed_tiles(self._current, self._reference)
        if self._sticky is not None:
            tiles |= self._sticky
        if tiles.mean() > _WHOLE_FRAME_SHARE:
            tiles = np.ones_like(tiles)
        elif tiles.any():
            tiles = grow(tiles)
        if self._dirty is None or not np.array_equal(tiles, self._dirty):
            self._dirty = tiles
            self._generation += 1

    def wants_capture(self, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            if self._capturing or self._current is None:
                return False
            if self._dirty is not None and not self._dirty.any():
                return False
            if now - self._last_motion < QUIET_SECONDS:
                return False
            interval = MIN_CAPTURE_INTERVAL
            if self._dirty is not None and self._dirty.mean() < MINOR_CHANGE_SHARE:
                interval = MINOR_CAPTURE_INTERVAL
            return now - self._last_capture >= interval

    def capture_started(self, now: Optional[float] = None) -> None:
        with self._lock:
            self._capturing = True
            self._last_capture = time.monotonic() if now is None else now
            self._candidate = self._current
            self._moved_during_capture = None

    def capture_finished(self) -> bool:
        """Adopt the capture. False if it is unusable (the screen changed size meanwhile)."""
        with self._lock:
            self._capturing = False
            candidate, self._candidate = self._candidate, None
            if candidate is None or self._current is None:
                return False
            self._reference = candidate
            # A tile that moved while the capture was being taken may show either state in it.
            self._sticky = self._moved_during_capture
            self._moved_during_capture = None
            self._generation += 1
            self._update_dirty_locked()
            return True

    def capture_failed(self) -> None:
        with self._lock:
            self._capturing = False
            self._candidate = None
            self._moved_during_capture = None

    def view(self) -> RefineView:
        with self._lock:
            return RefineView(self._dirty, self._generation)


Rect = tuple[float, float, float, float]  # x, y, width, height as shares of the video frame
WHOLE_FRAME: Rect = (0.0, 0.0, 1.0, 1.0)


def _axis_candidates(video: int, exact: int, other_scale: float) -> list[tuple[float, int]]:
    """(scale, offset in video pixels) placements of the picture along one axis."""
    out: list[tuple[float, int]] = []
    for scale in {1.0, video / exact, other_scale}:
        room = video - exact * scale
        if room < -0.5:
            continue
        out += [(scale, offset) for offset in range(0, int(room + 0.5) + 1)]
    return out


def picture_rect(video_y: np.ndarray, exact_luma: np.ndarray) -> Optional[Rect]:
    """Where the phone's picture sits inside its video frame, found by matching an exact capture.

    The phone pads its video to sizes its encoder likes, and may also scale. Every placement
    that pads, stretches or scales evenly is tried. None when the screen has too little detail to
    tell placements apart.
    """
    vh, vw = video_y.shape
    eh, ew = exact_luma.shape
    if (vw, vh) == (ew, eh):
        return WHOLE_FRAME
    margin = max(8, min(eh, ew) // 40)
    ys = np.linspace(margin, eh - 1 - margin, 160)
    xs = np.linspace(margin, ew - 1 - margin, 80)
    exact = exact_luma[np.ix_(ys.astype(int), xs.astype(int))].astype(np.float32)
    if exact.std() < 6:
        return None  # a nearly blank screen fits any placement
    video = video_y.astype(np.float32)

    def axis(coords: np.ndarray, scale: float, offset: int, size: int) -> np.ndarray:
        return np.clip(np.round(offset + (coords.astype(int) + 0.5) * scale - 0.5), 0, size - 1).astype(int)

    results = []
    for sx, ox in _axis_candidates(vw, ew, vh / eh):
        vx = axis(xs, sx, ox, vw)
        for sy, oy in _axis_candidates(vh, eh, vw / ew):
            if not (sx == sy or sx in (1.0, vw / ew) and sy in (1.0, vh / eh)):
                continue
            sample = video[np.ix_(axis(ys, sy, oy, vh), vx)]
            # Brightness may differ a little between the two; placement must not depend on it.
            error = float(np.abs((sample - sample.mean()) - (exact - exact.mean())).mean())
            results.append((error, sx, ox, sy, oy))
    results.sort()
    best, typical = results[0], results[len(results) // 2]
    if best[0] > 0.6 * typical[0]:
        return None  # no placement is clearly better than the rest
    _, sx, ox, sy, oy = best
    return ox / vw, oy / vh, ew * sx / vw, eh * sy / vh
