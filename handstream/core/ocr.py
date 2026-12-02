"""Text recognition with the engine built into Windows.

Called through its COM interfaces directly, so it needs no extra package. It runs entirely on this
PC: nothing is sent anywhere. Interface ids and method order are from the Windows metadata.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import POINTER, byref, c_float, c_int32, c_uint32, c_void_p, wintypes
from dataclasses import dataclass
from typing import Any, Optional
from uuid import UUID

import numpy as np

BGRA8 = 87


class OcrUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Word:
    text: str
    x: float
    y: float
    width: float
    height: float
    line: int


class _Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> "_Guid":
        return cls((ctypes.c_ubyte * 16)(*UUID(text).bytes_le))


class _Rect(ctypes.Structure):
    _fields_ = [("x", c_float), ("y", c_float), ("width", c_float), ("height", c_float)]


_OCR_STATICS = _Guid.of("5bffa85a-3384-3540-9940-699120d428a8")
_BITMAP_STATICS = _Guid.of("df0385db-672f-4a9d-806e-c2442f343e86")
_BUFFER_STATICS = _Guid.of("320b7e22-3cb0-4cdf-8663-1d28910065eb")
_ASYNC_INFO = _Guid.of("00000036-0000-0000-c000-000000000046")

_combase: Any = None


def _runtime() -> Any:
    global _combase
    if _combase is None:
        try:
            lib = ctypes.WinDLL("combase")
        except (OSError, AttributeError) as exc:
            raise OcrUnavailable("Text recognition needs Windows 10 or later.") from exc
        lib.WindowsCreateString.argtypes = [wintypes.LPCWSTR, c_uint32, POINTER(c_void_p)]
        lib.WindowsDeleteString.argtypes = [c_void_p]
        lib.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(c_uint32)]
        lib.WindowsGetStringRawBuffer.restype = c_void_p
        lib.RoGetActivationFactory.argtypes = [c_void_p, POINTER(_Guid), POINTER(c_void_p)]
        lib.RoInitialize.argtypes = [c_int32]
        _combase = lib
    _combase.RoInitialize(1)  # per thread; harmless when already done
    return _combase


class _Object:
    """An owned interface pointer. ``call(n, ...)`` invokes vtable slot ``n``."""

    def __init__(self, pointer: c_void_p) -> None:
        if not pointer.value:
            raise OcrUnavailable("Windows returned no object.")
        self.pointer = pointer

    def call(self, slot: int, *arguments: Any) -> None:
        table = ctypes.cast(self.pointer, POINTER(POINTER(c_void_p))).contents
        types = [a[0] for a in arguments]
        values = [a[1] for a in arguments]
        function = ctypes.WINFUNCTYPE(c_int32, c_void_p, *types)(table[slot])
        result = function(self.pointer, *values)
        if result < 0:
            raise OcrUnavailable(f"Windows error 0x{result & 0xFFFFFFFF:08X}")

    def get_object(self, slot: int, *arguments: Any) -> "_Object":
        out = c_void_p()
        self.call(slot, *arguments, (POINTER(c_void_p), byref(out)))
        return _Object(out)

    def get_uint(self, slot: int) -> int:
        out = c_uint32()
        self.call(slot, (POINTER(c_uint32), byref(out)))
        return out.value

    def get_string(self, slot: int) -> str:
        out = c_void_p()
        self.call(slot, (POINTER(c_void_p), byref(out)))
        length = c_uint32()
        raw = _runtime().WindowsGetStringRawBuffer(out, byref(length))
        text = ctypes.wstring_at(raw, length.value) if length.value else ""
        _runtime().WindowsDeleteString(out)
        return text

    def query(self, interface: _Guid) -> "_Object":
        return self.get_object(0, (POINTER(_Guid), byref(interface)))

    def items(self) -> list["_Object"]:
        """The elements of an IVectorView."""
        return [self.get_object(6, (c_uint32, i)) for i in range(self.get_uint(7))]

    def __del__(self) -> None:
        pointer, self.pointer = getattr(self, "pointer", None), None
        if pointer is not None and pointer.value:
            table = ctypes.cast(pointer, POINTER(POINTER(c_void_p))).contents
            ctypes.WINFUNCTYPE(c_uint32, c_void_p)(table[2])(pointer)


def _factory(name: str, interface: _Guid) -> _Object:
    lib = _runtime()
    text = c_void_p()
    lib.WindowsCreateString(name, len(name), byref(text))
    try:
        out = c_void_p()
        result = lib.RoGetActivationFactory(text, byref(interface), byref(out))
        if result < 0:
            raise OcrUnavailable(f"{name}: Windows error 0x{result & 0xFFFFFFFF:08X}")
        return _Object(out)
    finally:
        lib.WindowsDeleteString(text)


def recognize(bgra: np.ndarray, timeout: float = 15.0) -> list[Word]:
    """Words in an (h, w, 4) BGRA image, in reading order."""
    height, width = bgra.shape[:2]
    pixels = np.ascontiguousarray(bgra, dtype=np.uint8)
    buffers = _factory("Windows.Security.Cryptography.CryptographicBuffer", _BUFFER_STATICS)
    buffer = buffers.get_object(9, (c_uint32, pixels.nbytes), (c_void_p, pixels.ctypes.data))
    bitmaps = _factory("Windows.Graphics.Imaging.SoftwareBitmap", _BITMAP_STATICS)
    bitmap = bitmaps.get_object(
        9, (c_void_p, buffer.pointer), (c_int32, BGRA8), (c_int32, width), (c_int32, height)
    )
    engines = _factory("Windows.Media.Ocr.OcrEngine", _OCR_STATICS)
    if max(width, height) > engines.get_uint(6):
        raise OcrUnavailable("The picture is too large for text recognition.")
    try:
        engine = engines.get_object(10)  # for the user's languages
    except OcrUnavailable as exc:
        raise OcrUnavailable(
            "No text recognition language is installed. Add one under Settings > Time & language > Language."
        ) from exc
    operation = engine.get_object(6, (c_void_p, bitmap.pointer))
    info = operation.query(_ASYNC_INFO)
    deadline = time.monotonic() + timeout
    while (state := info.get_uint(7)) == 0:
        if time.monotonic() > deadline:
            raise OcrUnavailable("Text recognition took too long.")
        time.sleep(0.004)
    if state != 1:
        raise OcrUnavailable("Text recognition failed.")
    result = operation.get_object(8)

    words: list[Word] = []
    for number, line in enumerate(result.get_object(6).items()):
        for word in line.get_object(6).items():
            rect = _Rect()
            word.call(6, (POINTER(_Rect), byref(rect)))
            words.append(Word(word.get_string(7), rect.x, rect.y, rect.width, rect.height, number))
    return words


def select(words: list[Word], anchor: tuple[float, float], head: tuple[float, float]) -> list[Word]:
    """The words between two points in reading order, the way a text cursor would select them."""
    start, end = _nearest(words, anchor), _nearest(words, head)
    if start is None or end is None:
        return []
    if start > end:
        start, end = end, start
    return words[start : end + 1]


def _nearest(words: list[Word], point: tuple[float, float]) -> Optional[int]:
    best, best_distance = None, float("inf")
    for i, w in enumerate(words):
        dx = max(w.x - point[0], 0.0, point[0] - (w.x + w.width))
        dy = max(w.y - point[1], 0.0, point[1] - (w.y + w.height))
        distance = dx + dy * 4  # the right line matters more than the right column
        if distance < best_distance:
            best, best_distance = i, distance
    return best


def to_text(words: list[Word]) -> str:
    out = ""
    previous: Optional[Word] = None
    for w in words:
        if previous is not None:
            out += "\n" if w.line != previous.line else " "
        out += w.text
        previous = w
    return out
