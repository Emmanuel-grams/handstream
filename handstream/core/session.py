"""Runs a backend on its own thread and hands the window finished frames, captures and events."""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional, Sequence

import numpy as np
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from ..backends.base import (
    BackendEvents,
    BatteryLevel,
    Button,
    Capability,
    ClipboardContent,
    Contact,
    NotSupported,
    Phase,
    PhoneBackend,
    PhoneInfo,
    Status,
    StreamInfo,
)
from .decoder import HevcDecoder, VideoFrame
from . import diagnose
from . import exact as exact_pixels
from .perf import perf
from .recorder import Recorder
from .refine import WHOLE_FRAME, Rect, RefineTracker, RefineView, picture_rect

logger = logging.getLogger(__name__)


class Quality(enum.Enum):
    AUTO = "auto"  # live video, refined to exact wherever the screen is still
    SMOOTH = "smooth"  # live video only
    EXACT = "exact"  # exact captures only, as fast as the phone makes them


@dataclass(frozen=True)
class Exact:
    """An exact capture in panel orientation."""

    image: QImage  # RGBA8888, sRGB; drawn from ``pixels``
    png: bytes  # exactly as the phone sent it
    rect: Rect  # where the picture sits in the video frame
    time: float
    pixels: Optional[np.ndarray] = None  # owns the memory ``image`` shows


@dataclass(frozen=True)
class Stats:
    video_fps: float
    video_mbps: float
    exact_fps: float
    lost_packets: int
    exact_share: float  # of the screen, 0..1


def luma(image: QImage) -> np.ndarray:
    return exact_pixels.luma_of(exact_pixels.pixels(image))


def decode_capture(png: bytes, frame_y: Optional[np.ndarray], rotation: int) -> Optional[QImage]:
    """Decode a capture to an RGBA sRGB image in the panel's orientation (see ``exact.prepare``)."""
    portrait = frame_y is None or frame_y.shape[0] >= frame_y.shape[1]
    thumb = exact_pixels.thumbnail(frame_y) if frame_y is not None else None
    rgba = exact_pixels.prepare(png, thumb, portrait, rotation)
    return None if rgba is None else exact_pixels.wrap(rgba).copy()


def frame_as_exact(frame: VideoFrame) -> Exact:
    """A video frame as an 'exact' picture (it is not exact: it is what the stream showed)."""
    from PySide6.QtCore import QBuffer, QIODevice

    from ..ui.video_view import yuv_matrix

    y = frame.y.astype(np.float32) / 255 - (0.0 if frame.full_range else 16 / 255)
    u = np.repeat(np.repeat(frame.u, 2, 0), 2, 1)[: frame.height, : frame.width].astype(np.float32) / 255 - 0.50196
    v = np.repeat(np.repeat(frame.v, 2, 0), 2, 1)[: frame.height, : frame.width].astype(np.float32) / 255 - 0.50196
    m = np.array(yuv_matrix(frame.matrix, frame.full_range), np.float32).reshape(3, 3)
    rgb = np.clip(np.stack([y, u, v], -1) @ m.T * 255 + 0.5, 0, 255).astype(np.uint8)
    rgba = np.concatenate([rgb, np.full((*rgb.shape[:2], 1), 255, np.uint8)], -1)
    image = exact_pixels.wrap(rgba)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return Exact(image, bytes(buffer.data()), WHOLE_FRAME, time.monotonic(), rgba)


# While recording can be asked for, the video since its last keyframe is kept, so a recording can start
# at once. Beyond this much it is dropped, and a recording waits for the next keyframe.
_RECENT_BYTES = 48 * 1024 * 1024
_PRE_ROLL = 1.0  # seconds of what came before the record button that a recording keeps; older is skipped through
# Recordings are timed with the exact clock. time.monotonic() moves in 15.6 ms steps on Windows, which
# would show pictures 60 a second for 0, 15.6 or 31.2 ms in a recording instead of an even 16.7.
record_clock = time.perf_counter


# Where the picture sits in the video, learned from exact captures: (video w, h, exact w, h) -> rect.
_placements: dict[tuple[int, int, int, int], Rect] = {}


_PADDING_LIMIT = 64  # more spare video than this, and the picture is taken to be scaled, not padded


def placement(frame: VideoFrame, screen: Optional[tuple[int, int]] = None) -> Rect:
    """Where the picture sits in a frame of this size, without waiting for a capture.

    A placement confirmed by an exact capture comes first. Before there is one, a phone that reported
    its screen size gives it: the phone pads its video out to sizes its encoder likes, with the
    screen in the top left (measured: a 1320x2868 screen in 1328x2896 frames). Otherwise the whole
    frame.
    """
    for (vw, vh, _ew, _eh), rect in _placements.items():
        if (vw, vh) == (frame.width, frame.height):
            return rect
    if screen is not None:
        sw, sh = screen
        if 0 <= frame.width - sw < _PADDING_LIMIT and 0 <= frame.height - sh < _PADDING_LIMIT:
            return 0.0, 0.0, sw / frame.width, sh / frame.height
    return WHOLE_FRAME


class Session(QObject):
    status_changed = Signal(object)  # Status
    connected = Signal(object)  # PhoneInfo
    stream_info_changed = Signal(object)  # StreamInfo
    frame_ready = Signal()  # coalesced: at most one outstanding
    rotation_changed = Signal(int)
    clipboard_received = Signal(object)  # ClipboardContent
    notice = Signal(str)
    stats_changed = Signal(object)  # Stats
    battery_changed = Signal(object)  # Optional[BatteryLevel]
    recording_finished = Signal(object)  # list[Path]: every file it wrote
    recording_failed = Signal(str)

    def __init__(
        self,
        make_backend: Callable[[BackendEvents], PhoneBackend],
        make_capturer: Optional[Callable[[BackendEvents], PhoneBackend]] = None,
    ) -> None:
        super().__init__()
        self._make_backend = make_backend
        self._make_capturer = make_capturer  # exact captures on a connection of their own
        self._capturer: Optional[PhoneBackend] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._ready = threading.Event()
        self._backend: Optional[PhoneBackend] = None
        self._thread: Optional[threading.Thread] = None
        self._decoder: Optional[HevcDecoder] = None

        self.tracker = RefineTracker()
        self._lock = threading.Lock()
        self._frame: Optional[VideoFrame] = None
        self._exact: Optional[Exact] = None
        self._frame_signalled = False
        self._rotation = 0
        self._quality = Quality.AUTO
        self._capabilities = Capability.NONE
        self._streaming = False
        self._frame_times: deque[float] = deque(maxlen=240)
        self._unit_sizes: deque[tuple[float, int]] = deque(maxlen=600)
        self._exact_times: deque[float] = deque(maxlen=120)
        self._audio = True  # play the phone's sound on this PC
        self._battery_reports = False
        self._capture_failures = 0
        self._codec = "hevc"
        self._recorder: Optional[Recorder] = None
        self._keep_recent = False  # keep the video since its last keyframe, for recording
        self._recent: list[tuple[bytes, bool, float]] = []
        self._recent_bytes = 0
        self.phone_info: Optional[PhoneInfo] = None
        self.stream_info: Optional[StreamInfo] = None

    # ---- lifecycle --------------------------------------------------------------------------

    def switch(
        self,
        make_backend: Callable[[BackendEvents], PhoneBackend],
        make_capturer: Optional[Callable[[BackendEvents], PhoneBackend]] = None,
    ) -> None:
        """Change how the phone is reached (cable/Wi-Fi or AirPlay): stop, then start the new one."""
        self.stop()
        self._make_backend, self._make_capturer = make_backend, make_capturer
        self._backend = self._capturer = None
        self._loop = self._task = None
        self._ready.clear()
        self._streaming = False
        self._capabilities = Capability.NONE
        self.phone_info = self.stream_info = None
        self._forget_picture()
        self.start()

    def restart(self) -> None:
        """Stop, then start the same way again."""
        self.switch(self._make_backend, self._make_capturer)

    def start(self) -> None:
        self._decoder = HevcDecoder(self._on_frame, self._on_decode_error)
        self._thread = threading.Thread(target=self._run, name="session", daemon=True)
        self._thread.start()
        self._ready.wait(10)

    def stop(self, wait: bool = True) -> None:
        """Stop the phone connection. Without ``wait`` it goes on stopping on its own thread: for when
        Windows ends the session and the window must answer at once."""
        self.stop_recording(wait=True)  # a recording is always finished
        loop, task = self._loop, self._task
        if loop is not None and task is not None and not loop.is_closed():
            loop.call_soon_threadsafe(task.cancel)
        if not wait:
            return
        if self._thread is not None:
            self._thread.join(timeout=10)
        if self._decoder is not None:
            self._decoder.close()

    def _run(self) -> None:
        # The tunnel's network stack needs a selector loop.
        loop = asyncio.SelectorEventLoop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            self._task = loop.create_task(self._main())
            self._ready.set()
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("session thread crashed")
            self.status_changed.emit(Status(Phase.FAILED, "The session stopped unexpectedly. See the log."))
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    async def _main(self) -> None:
        backend = self._make_backend(
            BackendEvents(
                status=self._on_status,
                connected=self._on_connected,
                access_unit=self._on_unit,
                stream_reset=self._on_stream_reset,
                rotation=self._on_rotation,
                clipboard=self.clipboard_received.emit,
                notice=self.notice.emit,
                stream_info=self._on_stream_info,
                sound=self._on_sound,
                battery=self.battery_changed.emit,
            )
        )
        self._backend = backend
        helpers = [asyncio.create_task(self._capture_loop()), asyncio.create_task(self._stats_loop())]
        if self._make_capturer is not None:
            self._capturer = self._make_capturer(BackendEvents())
            helpers.append(asyncio.create_task(self._capturer.run()))
        try:
            await backend.run()
        finally:
            for helper in helpers:
                helper.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)

    # ---- events from the backend (session thread) ---------------------------------------------

    def _on_status(self, status: Status) -> None:
        self._streaming = status.phase is Phase.STREAMING
        if status.phase in (Phase.SEARCHING, Phase.FAILED, Phase.CLOSED):
            self._forget_picture()
        self.status_changed.emit(status)

    def _on_connected(self, info: PhoneInfo) -> None:
        self._capabilities = info.capabilities
        self.phone_info = info
        self.connected.emit(info)
        if not self._audio:
            self.set_audio(False)  # a new connection starts with sound on
        if self._battery_reports:
            self.set_battery_reports(True)  # and reports nothing until asked
        if self._recorder is not None:
            self._submit(lambda b: b.set_sound_tap(True), quiet=True)

    def _on_stream_info(self, info: StreamInfo) -> None:
        self.stream_info = info
        self.stream_info_changed.emit(info)

    @property
    def screen_size(self) -> Optional[tuple[int, int]]:
        info = self.phone_info
        return info.screen_size if info is not None else None

    def placement(self, frame: VideoFrame) -> Rect:
        return placement(frame, self.screen_size)

    def _on_unit(self, data: bytes, is_key: bool) -> None:
        arrived = record_clock()
        self._unit_sizes.append((time.monotonic(), len(data)))
        if self._decoder is not None:
            self._decoder.feed(data, is_key)
        with self._lock:
            if self._recorder is not None:
                self._recorder.video(data, is_key, arrived)
            if self._keep_recent:
                self._remember(data, is_key, arrived)

    def _remember(self, data: bytes, is_key: bool, when: float) -> None:
        if is_key:
            self._recent.clear()
            self._recent_bytes = 0
        elif not self._recent:
            return  # nothing to build on until a keyframe
        self._recent.append((data, is_key, when))
        self._recent_bytes += len(data)
        if self._recent_bytes > _RECENT_BYTES:
            self._recent.clear()
            self._recent_bytes = 0

    def _on_sound(self, pcm: bytes, rate: int) -> None:
        recorder = self._recorder
        if recorder is not None:
            recorder.sound(pcm, rate, record_clock())

    def _on_stream_reset(self, codec: str = "hevc") -> None:
        if self._decoder is not None:
            self._decoder.reset(codec)
        self.tracker.reset()
        with self._lock:
            self._codec = codec
            self._recent.clear()
            self._recent_bytes = 0
            if self._recorder is not None:
                self._recorder.new_part(codec, self._rotation)

    def _on_rotation(self, degrees: int) -> None:
        degrees %= 360
        if degrees != self._rotation:
            self._rotation = degrees
            self._restart_refinement()
            with self._lock:
                recorder = self._recorder
                if recorder is not None:
                    recorder.new_part(self._codec, degrees)  # a file is shown one way up: the next one
            if recorder is not None:
                self.request_keyframe()
        self.rotation_changed.emit(degrees)

    def _restart_refinement(self) -> None:
        """Start over from the current frame: a still screen may not send another."""
        self.tracker.reset()
        with self._lock:
            frame = self._frame
        if frame is not None and self._quality is Quality.AUTO:
            self.tracker.on_frame(frame.y)

    def _forget_picture(self) -> None:
        self.tracker.reset()
        with self._lock:
            self._frame = None
            self._exact = None

    # ---- frames (decoder thread) ----------------------------------------------------------------

    def _on_frame(self, frame: VideoFrame) -> None:
        if self._quality is Quality.AUTO:
            self.tracker.on_frame(frame.y, frame.time)
        self._frame_times.append(frame.time)
        with self._lock:
            self._frame = frame
        self._signal_frame()

    def _on_decode_error(self) -> None:
        loop, backend = self._loop, self._backend
        if loop is not None and backend is not None and not loop.is_closed():
            loop.call_soon_threadsafe(backend.request_keyframe)

    def _signal_frame(self) -> None:
        with self._lock:
            if self._frame_signalled:
                return
            self._frame_signalled = True
        self.frame_ready.emit()

    def picture(self) -> tuple[Optional[VideoFrame], Optional[Exact], RefineView, Quality]:
        """What to draw now. Called by the window, which thereby acknowledges ``frame_ready``."""
        with self._lock:
            self._frame_signalled = False
            return self._frame, self._exact, self.tracker.view(), self._quality

    # ---- exact captures (session thread) ----------------------------------------------------------

    async def _capture_loop(self) -> None:
        while True:
            await asyncio.sleep(0.015)
            if not self._streaming or not self._capabilities & Capability.LOSSLESS:
                continue
            video = bool(self._capabilities & Capability.VIDEO)
            continuous = self._quality is Quality.EXACT or not video
            if not continuous and (self._quality is Quality.SMOOTH or not self.tracker.wants_capture()):
                continue
            try:
                await self._refine(continuous)
                self._capture_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._capture_failures += 1
                logger.info("exact capture failed: %s: %s", type(exc).__name__, exc)
                if self._capture_failures == 3:
                    self.notice.emit("Exact captures are not available right now; showing live video.")
                await asyncio.sleep(min(0.5 * self._capture_failures, 5.0))

    async def _refine(self, continuous: bool) -> None:
        self.tracker.capture_started()
        try:
            png, exact = await self._take()
        except BaseException:
            self.tracker.capture_failed()
            raise
        usable = self.tracker.capture_finished()
        if not usable and not continuous:
            return
        with self._lock:
            self._exact = exact
        self._exact_times.append(time.monotonic())
        self._signal_frame()

    async def _take(self) -> tuple[bytes, Exact]:
        assert self._backend is not None
        with self._lock:
            frame = self._frame
        rotation = self._rotation
        thumb = exact_pixels.thumbnail(frame.y) if frame is not None else None
        portrait = frame is None or frame.height >= frame.width
        loop = asyncio.get_running_loop()
        prepared = None
        if self._capturer is not None:
            # The capture process decodes the PNG itself, so this process never stalls on it.
            with contextlib.suppress(NotSupported):  # not connected yet: use the main connection
                prepared = await self._capturer.capture_prepared(thumb, portrait, rotation)
        if prepared is not None:
            png, raw, width, height = prepared
            rgba = np.frombuffer(raw, np.uint8).reshape(height, width, 4)
        else:
            png = await self._backend.capture()
            rgba = await loop.run_in_executor(None, exact_pixels.prepare, png, thumb, portrait, rotation)
            if rgba is None:
                raise ValueError("the phone sent a capture that could not be decoded")
        exact = await loop.run_in_executor(None, self._finish, png, rgba, frame, self.screen_size)
        return png, exact

    @staticmethod
    def _finish(
        png: bytes, rgba: np.ndarray, frame: Optional[VideoFrame], screen: Optional[tuple[int, int]] = None
    ) -> Exact:
        height, width = rgba.shape[:2]
        rect = WHOLE_FRAME
        if frame is not None:
            key = (frame.width, frame.height, width, height)
            if key not in _placements:  # confirmed against the capture once, then remembered
                expected = placement(frame, screen)
                found = picture_rect(frame.y, exact_pixels.luma_of(rgba))
                if found is not None:
                    _placements[key] = found
                    if screen is not None and max(abs(a - b) for a, b in zip(expected, found)) > 1e-6:
                        logger.info("the picture is not where the screen size puts it; the capture's placement wins")
            rect = _placements.get(key) or placement(frame, screen)
            if diagnose.logger.isEnabledFor(logging.DEBUG):
                try:
                    diagnose.compare(frame, rgba, rect)
                except Exception:
                    logger.exception("diagnosis failed")
        return Exact(exact_pixels.wrap(rgba), png, rect, time.monotonic(), rgba)

    # ---- commands from the window -------------------------------------------------------------

    @property
    def quality(self) -> Quality:
        return self._quality

    def set_quality(self, quality: Quality) -> None:
        self._quality = quality
        self._restart_refinement()
        self._signal_frame()

    @property
    def rotation(self) -> int:
        return self._rotation

    @property
    def capabilities(self) -> Capability:
        return self._capabilities

    def _submit(self, coroutine: Callable[[PhoneBackend], Coroutine[Any, Any, Any]], quiet: bool = False) -> Future[Any]:
        loop, backend = self._loop, self._backend
        if loop is None or backend is None or loop.is_closed():
            future: Future[Any] = Future()
            future.set_exception(NotSupported("Not connected."))
            return future
        future = asyncio.run_coroutine_threadsafe(coroutine(backend), loop)
        if not quiet:
            future.add_done_callback(self._report)
        return future

    def _report(self, future: Future[Any]) -> None:
        if future.cancelled():
            return
        error = future.exception()
        if isinstance(error, NotSupported):
            if str(error):
                self.notice.emit(str(error))
        elif error is not None:
            logger.warning("command failed: %s", type(error).__name__)
            self.notice.emit("The phone did not respond to that.")

    def touch(self, contacts: Sequence[Contact]) -> None:
        self._submit(lambda b: b.touch(list(contacts)))

    def keys(self, usages: Sequence[int]) -> None:
        self._submit(lambda b: b.keys(list(usages)))

    def button(self, button: Button) -> None:
        self._submit(lambda b: b.button(button))

    def set_audio(self, enabled: bool) -> None:
        self._audio = enabled
        self._submit(lambda b: b.set_audio(enabled), quiet=True)

    def set_battery_reports(self, enabled: bool) -> None:
        self._battery_reports = enabled
        self._submit(lambda b: b.set_battery_reports(enabled), quiet=True)

    def request_keyframe(self) -> None:
        loop, backend = self._loop, self._backend
        if loop is not None and backend is not None and not loop.is_closed():
            loop.call_soon_threadsafe(backend.request_keyframe)

    # ---- recording ----

    def keep_recent_video(self, on: bool) -> None:
        """Keep the video since its last keyframe, so a recording can start at once (the record button shows)."""
        with self._lock:
            self._keep_recent = on
            if not on:
                self._recent.clear()
                self._recent_bytes = 0

    @property
    def recording(self) -> bool:
        return self._recorder is not None

    @property
    def recording_seconds(self) -> float:
        recorder = self._recorder
        return recorder.seconds if recorder is not None else 0.0

    def start_recording(self, path: Path) -> None:
        """Record the stream and the sound to ``path``, and to "name (2)" and on when the phone turns."""
        if self._recorder is not None:
            return
        now = record_clock()
        recorder = Recorder(path, self._codec, self._rotation, self.recording_failed.emit, record_clock)
        with self._lock:
            # What came since the last keyframe goes first, so the file starts with the picture as it is.
            # Anything older than a moment is skipped through in a few milliseconds.
            recent = self._recent
            for i, (data, key, when) in enumerate(recent):
                recorder.video(data, key, max(when, now - _PRE_ROLL - (len(recent) - i) / 1000))
            self._recorder = recorder
        self._submit(lambda b: b.set_sound_tap(True), quiet=True)
        self.request_keyframe()  # a fresh start, where the phone can give one

    def stop_recording(self, wait: bool = False) -> None:
        """Finish the file; ``recording_finished`` says where it is, once it is written."""
        with self._lock:
            recorder, self._recorder = self._recorder, None
        if recorder is None:
            return
        self._submit(lambda b: b.set_sound_tap(False), quiet=True)

        def finish() -> None:
            self.recording_finished.emit(recorder.close())

        if wait:
            finish()
        else:
            threading.Thread(target=finish, name="recording-finish", daemon=True).start()

    def set_wireless(self, enabled: bool) -> None:
        """Also connect over Wi-Fi when the cable is out; for the capture connection too."""

        async def both(backend: PhoneBackend) -> None:
            await backend.set_wireless(enabled)
            if self._capturer is not None:
                with contextlib.suppress(NotSupported):
                    await self._capturer.set_wireless(enabled)

        self._submit(both, quiet=True)

    def rotate(self, clockwise: bool) -> None:
        self._submit(lambda b: b.rotate(clockwise))

    def set_clipboard(self, content: ClipboardContent) -> Future[Any]:
        return self._submit(lambda b: b.set_clipboard(content))

    def reveal_developer_mode(self) -> None:
        self._submit(lambda b: b.reveal_developer_mode())

    def allow_developer_image(self) -> None:
        loop, backend = self._loop, self._backend
        if loop is not None and backend is not None and not loop.is_closed():
            loop.call_soon_threadsafe(backend.allow_developer_image)

    def take_exact(self) -> Future[Exact]:
        """An exact capture; where the phone cannot give one (AirPlay), the current video frame."""

        async def take(_backend: PhoneBackend) -> Exact:
            if not self._capabilities & Capability.LOSSLESS:
                with self._lock:
                    frame = self._frame
                if frame is None:
                    raise NotSupported("There is no picture yet.")
                return await asyncio.get_running_loop().run_in_executor(None, frame_as_exact, frame)
            return (await self._take())[1]

        return self._submit(take, quiet=True)

    # ---- statistics -----------------------------------------------------------------------------

    async def _stats_loop(self) -> None:
        while True:
            planned = time.monotonic() + 0.5
            await asyncio.sleep(0.5)
            now = time.monotonic()
            perf.sample("loop_late_ms", (now - planned) * 1000)
            perf.flush()

            def rate(times: Sequence[float]) -> float:
                return sum(1 for t in list(times) if now - t <= 2.0) / 2.0

            bits = sum(size for t, size in list(self._unit_sizes) if now - t <= 2.0) * 8 / 2.0
            view = self.tracker.view()
            if self._quality is Quality.EXACT or not self._capabilities & Capability.VIDEO:
                share = 1.0 if self._exact is not None else 0.0
            elif self._quality is Quality.SMOOTH or view.dirty is None or self._exact is None:
                share = 0.0
            else:
                share = 1.0 - float(view.dirty.mean())
            stats = getattr(self._backend, "stats", None)
            self.stats_changed.emit(
                Stats(
                    rate(self._frame_times),
                    bits / 1e6,
                    rate(self._exact_times),
                    stats.lost if stats is not None else 0,
                    share,
                )
            )
