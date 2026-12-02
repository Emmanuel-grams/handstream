"""Turning an exact capture (the phone's PNG) into pixels ready to draw.

This is the heavy part of a capture: decoding 9-15 MB of PNG and converting its colours takes a few
hundred milliseconds. It runs in the capture process, so the window's process, which decodes and
draws the video, is never held up by it.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from PySide6.QtGui import QColorSpace, QImage, QTransform

THUMB_ROWS, THUMB_COLS = 160, 80


def thumbnail(y: np.ndarray, rows: int = THUMB_ROWS, cols: int = THUMB_COLS) -> np.ndarray:
    ys = np.linspace(0, y.shape[0] - 1, rows).astype(int)
    xs = np.linspace(0, y.shape[1] - 1, cols).astype(int)
    return y[np.ix_(ys, xs)].astype(np.int16)


def luma_of(rgba: np.ndarray) -> np.ndarray:
    """Approximate luma (BT.709 weights) of RGBA pixels, as uint8."""
    rgb = rgba[..., :3].astype(np.uint16)
    return ((rgb[..., 0] * 54 + rgb[..., 1] * 183 + rgb[..., 2] * 19) >> 8).astype(np.uint8)


def pixels(image: QImage) -> np.ndarray:
    """A copy of a QImage's RGBA8888 pixels as an (h, w, 4) array."""
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    data = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine())
    return data[:, : image.width() * 4].reshape(image.height(), image.width(), 4).copy()


def wrap(rgba: np.ndarray) -> QImage:
    """A QImage over the array's memory, without copying. Keep the array alive as long as the image."""
    rgba = np.ascontiguousarray(rgba)
    height, width = rgba.shape[:2]
    return QImage(rgba.data, width, height, width * 4, QImage.Format.Format_RGBA8888)


def prepare(png: bytes, video_thumb: Optional[np.ndarray], portrait: bool, rotation: int) -> Optional[np.ndarray]:
    """Decode a capture to sRGB RGBA pixels in the panel's orientation.

    Whether a phone turns its captures upright varies, but its video never is turned, so the capture
    is matched against a thumbnail of the video to find out. With no video, upright is assumed.
    """
    image = QImage.fromData(png)
    if image.isNull():
        return None
    space = image.colorSpace()
    srgb = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    if space.isValid() and space != srgb:
        image.convertToColorSpace(srgb)
    turns = [0, 180] if (image.height() >= image.width()) == portrait else [90, 270]
    expected = -rotation % 360
    turns.sort(key=lambda t: t != expected)
    best = turns[0]
    if video_thumb is not None and (rotation % 360 or turns != [0, 180]):
        small = image.scaled(240, 240)
        errors = [
            float(np.abs(thumbnail(luma_of(pixels(small.transformed(QTransform().rotate(t))))) - video_thumb).mean())
            for t in turns
        ]
        best = turns[int(np.argmin(errors))]
    if best:
        image = image.transformed(QTransform().rotate(best))
    return pixels(image)
