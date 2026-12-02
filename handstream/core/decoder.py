"""HEVC decoding on its own thread, one frame out per access unit in, no added latency."""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .perf import perf

import av
import av.error
import numpy as np

logger = logging.getLogger(__name__)

# FFmpeg color enumerations (AVColorSpace / AVColorRange / AVColorPrimaries).
_MATRIX_601 = (5, 6)
_MATRIX_2020 = (9, 10)
_RANGE_FULL = 2
_PRIMARIES_P3 = (11, 12)


@dataclass(frozen=True)
class VideoFrame:
    y: np.ndarray  # (h, w) uint8
    u: np.ndarray  # (h/2, w/2) uint8
    v: np.ndarray
    matrix: str  # "709" | "601" | "2020"
    full_range: bool
    p3: bool  # Display P3 primaries, as opposed to sRGB/BT.709
    time: float

    @property
    def width(self) -> int:
        return self.y.shape[1]

    @property
    def height(self) -> int:
        return self.y.shape[0]


def _plane(plane: Any, width: int, height: int) -> np.ndarray:
    raw = np.frombuffer(plane, dtype=np.uint8)
    return raw[: plane.line_size * height].reshape(height, plane.line_size)[:, :width].copy()


def to_video_frame(frame: Any) -> VideoFrame:
    full = frame.format.name == "yuvj420p" or int(frame.color_range or 0) == _RANGE_FULL
    matrix_id = int(frame.colorspace or 0)
    matrix = "601" if matrix_id in _MATRIX_601 else "2020" if matrix_id in _MATRIX_2020 else "709"
    p3 = int(getattr(frame, "color_primaries", 0) or 0) in _PRIMARIES_P3
    if frame.format.name not in ("yuv420p", "yuvj420p"):
        frame = frame.reformat(format="yuv420p")
    w, h = frame.width, frame.height
    cw, ch = (w + 1) // 2, (h + 1) // 2
    return VideoFrame(
        _plane(frame.planes[0], w, h),
        _plane(frame.planes[1], cw, ch),
        _plane(frame.planes[2], cw, ch),
        matrix,
        full,
        p3,
        time.monotonic(),
    )


class HevcDecoder:
    """``feed`` from any thread; ``on_frame`` and ``on_error`` fire on the decoder thread."""

    # Only this far behind (seconds of video) is it better to start over from a fresh keyframe.
    MAX_BACKLOG = 300
    # While behind, still show a frame this often, so the picture keeps moving as it catches up.
    CATCH_UP_FRAME_SECONDS = 0.1

    def __init__(self, on_frame: Callable[[VideoFrame], None], on_error: Callable[[], None]) -> None:
        self._on_frame = on_frame
        self._on_error = on_error
        self._queue: queue.Queue[Optional[tuple[str, bytes, bool]]] = queue.Queue()
        self._skip_to_key = False
        self._thread = threading.Thread(target=self._run, name="hevc-decoder", daemon=True)
        self._thread.start()

    def feed(self, data: bytes, is_key: bool) -> None:
        if self._queue.qsize() > self.MAX_BACKLOG and not self._skip_to_key:
            self._skip_to_key = True
            logger.warning("decoder far behind; starting over from the next keyframe")
            self._drain()
            self._on_error()
        if self._skip_to_key:
            if not is_key:
                return
            self._skip_to_key = False
        self._queue.put(("au", data, is_key))

    def reset(self, codec: str = "hevc") -> None:
        """Start over for a new stream; ``codec`` is "hevc" or "h264"."""
        self._skip_to_key = False
        self._queue.put(("reset", codec.encode(), False))

    def _drain(self) -> None:
        try:
            while True:
                item = self._queue.get_nowait()
                if item is None or item[0] == "reset":
                    self._queue.put(item)
                    return
        except queue.Empty:
            pass

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=3)

    @staticmethod
    def _new_codec(name: str = "hevc") -> Any:
        codec = av.CodecContext.create(name, "r")
        # Slice threading only: frame threading would hold frames back for latency we cannot spare.
        codec.thread_type = "SLICE"
        codec.thread_count = 4
        codec.options = {"flags": "low_delay"}
        return codec

    def _run(self) -> None:
        name = "hevc"
        codec = self._new_codec(name)
        delivered = 0.0
        while True:
            item = self._queue.get()
            if item is None:
                return
            kind, data, _is_key = item
            if kind == "reset":
                name = data.decode() or name
                codec = self._new_codec(name)
                continue
            perf.sample("decode_queue", self._queue.qsize())
            began = time.monotonic()
            try:
                frames = codec.decode(av.Packet(data))
                perf.sample("decode_ms", (time.monotonic() - began) * 1000)
            except av.error.FFmpegError as exc:
                # Keep the decoder: starting it over would discard its reference pictures and leave
                # nothing to show until the next keyframe, which an AirPlay sender may never send.
                logger.debug("decode error: %s", exc)
                self._on_error()
                continue
            if not frames:
                continue
            # A frame with newer ones already waiting would be out of date before it was drawn.
            now = time.monotonic()
            if not self._queue.empty() and now - delivered < self.CATCH_UP_FRAME_SECONDS:
                perf.count("frames_not_shown")
                continue
            delivered = now
            try:
                self._on_frame(to_video_frame(frames[-1]))
                perf.sample("after_decode_ms", (time.monotonic() - now) * 1000)
            except Exception:
                logger.exception("frame handler failed")
