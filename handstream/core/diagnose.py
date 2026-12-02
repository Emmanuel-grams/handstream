"""How well the live video lines up with an exact capture of the same screen.

Logged with ``--verbose``. Only measurements are logged, never pixels.
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger("handstream.diagnose")
_seen: set[tuple] = set()


def _video_rgb(y: np.ndarray, u: np.ndarray, v: np.ndarray, matrix: list[float], full: bool) -> np.ndarray:
    yf = y.astype(np.float32) / 255 - (0 if full else 16 / 255)
    uf = u.astype(np.float32) / 255 - 0.50196
    vf = v.astype(np.float32) / 255 - 0.50196
    m = np.array(matrix, np.float32).reshape(3, 3)
    rgb = np.stack([yf, uf, vf], -1) @ m.T
    return np.clip(rgb * 255, 0, 255)


def compare(frame, exact_rgba: np.ndarray, rect: tuple[float, float, float, float]) -> None:
    if not logger.isEnabledFor(logging.DEBUG):
        return
    from ..ui.video_view import yuv_matrix  # the same conversion the screen uses

    eh, ew = exact_rgba.shape[:2]
    vh, vw = frame.y.shape
    key = (vw, vh, ew, eh, rect, frame.matrix, frame.full_range, frame.p3)
    first = key not in _seen
    if not first:
        return  # measured once per combination; it costs too much to repeat for every capture
    _seen.add(key)

    # Sample points away from the edges, in exact-capture pixels.
    ys = np.linspace(40, eh - 41, 140).astype(int)
    xs = np.linspace(40, ew - 41, 70).astype(int)
    exact = exact_rgba[np.ix_(ys, xs)][..., :3].astype(np.float32)
    matrix = yuv_matrix(frame.matrix, frame.full_range)
    best = None
    for dy in range(-3, 4):
        for dx in range(-3, 4):
            vy = np.clip((rect[1] * vh + (ys + 0.5) * rect[3] * vh / eh - 0.5 + dy).round().astype(int), 0, vh - 1)
            vx = np.clip((rect[0] * vw + (xs + 0.5) * rect[2] * vw / ew - 0.5 + dx).round().astype(int), 0, vw - 1)
            yy = frame.y[np.ix_(vy, vx)]
            uu = frame.u[np.ix_(vy // 2, vx // 2)]
            vv = frame.v[np.ix_(vy // 2, vx // 2)]
            video = _video_rgb(yy, uu, vv, matrix, frame.full_range)
            error = float(np.abs(video - exact).mean())
            if best is None or error < best[0]:
                best = (error, dx, dy, (video - exact).reshape(-1, 3).mean(axis=0))
    error, dx, dy, bias = best
    level = logging.INFO if first else logging.DEBUG
    logger.log(
        level,
        "video %dx%d (BT.%s, %s range, %s) vs exact %dx%d, picture at (%.4f, %.4f) size %.4f x %.4f: "
        "remaining misalignment "
        "(%d, %d) video px, mean difference %.1f/255, color bias R%+.1f G%+.1f B%+.1f",
        vw, vh, frame.matrix, "full" if frame.full_range else "limited", "P3" if frame.p3 else "sRGB/709",
        ew, eh, *rect, dx, dy, error, *bias,
    )
