"""Records the phone: its video stream as it arrives, put into an MP4 without being re-encoded, and its
sound, encoded as AAC. Nothing is lost to a second compression, and it takes almost no processor time.

The picture in the file is the phone's live video, so what Handstream makes exact on screen (the still
parts, from the phone's captures) is not in it, and neither is anything drawn over the picture on this
PC. When the phone turns or restarts its stream, the stream changes shape, and the recording goes on
in a new file: "name (2).mp4", and so on.

Everything is written on a thread of its own, so a slow disk never holds up the picture.
"""

from __future__ import annotations

import logging
import queue
import struct
import threading
import time
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import av
import numpy as np

logger = logging.getLogger(__name__)

VIDEO_CLOCK = 90_000  # MP4's usual time unit for video
SOUND_RATE = 48_000
_GAP = SOUND_RATE // 4  # sound that stops for longer than this is filled with silence
_MAX_LEAD = SOUND_RATE * 10


def part_path(first: Path, number: int) -> Path:
    return first if number == 1 else first.with_name(f"{first.stem} ({number}){first.suffix}")


# The top-left 2 x 2 of the track's display matrix for each clockwise turn, as MP4 writes it (ISO 14496-12).
_TURNS = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}


def _boxes(file: Any, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """The kind, content start and end of each MP4 box between start and end."""
    at = start
    while at + 8 <= end:
        file.seek(at)
        size, kind = struct.unpack(">I4s", file.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", file.read(8))[0], 16
        elif size == 0:
            size = end - at
        if size < head or at + size > end:
            return
        yield kind, at + head, at + size
        at += size


def turn_video_track(path: Path, clockwise: int) -> bool:
    """Mark the file's picture to be shown turned. PyAV 19 leaves this out for a stream it only muxes,
    so it is written into the video track's header after the file is finished."""
    a, b, c, d = _TURNS[clockwise % 360]
    matrix = struct.pack(">9i", a << 16, b << 16, 0, c << 16, d << 16, 0, 0, 0, 1 << 30)
    with open(path, "r+b") as file:
        end = file.seek(0, 2)
        for kind, start, stop in _boxes(file, 0, end):
            if kind != b"moov":
                continue
            for kind, track, track_end in _boxes(file, start, stop):
                if kind != b"trak":
                    continue
                header, video = None, False
                for kind, at, box_end in _boxes(file, track, track_end):
                    if kind == b"tkhd":
                        header = at
                    elif kind == b"mdia":
                        for kind, h, _ in _boxes(file, at, box_end):
                            if kind == b"hdlr":
                                file.seek(h + 8)  # after version, flags and pre_defined
                                video = file.read(4) == b"vide"
                if header is not None and video:
                    file.seek(header)
                    version = file.read(1)[0]
                    file.seek(header + (52 if version == 1 else 40))  # the matrix, after the times and volume
                    file.write(matrix)
                    return True
    return False


def picture_size(codec: str, keyframe: bytes) -> tuple[int, int]:
    """The width and height a keyframe decodes to (it carries the stream's parameters)."""
    context = av.CodecContext.create(codec, "r")
    frames = list(context.decode(av.Packet(keyframe))) + list(context.decode(None))
    if not frames:
        raise ValueError("the first picture could not be read")
    return frames[0].width, frames[0].height


class Recorder:
    def __init__(
        self,
        path: Path,
        codec: str = "hevc",
        rotation: int = 0,
        problem: Callable[[str], None] = lambda message: None,
        clock: Callable[[], float] = time.perf_counter,  # exact: time.monotonic() moves in 15.6 ms steps on Windows
    ) -> None:
        self.first_path = path
        self._codec, self._rotation = codec, rotation
        self._problem = problem
        self._clock = clock
        self._queue: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self._failed = False
        self.started_at: Optional[float] = None  # when the first picture was written
        self.paths: list[Path] = []  # the files written so far
        # Writer thread only:
        self._number = 0
        self._out: Any = None
        self._video: Any = None
        self._sound: Any = None
        self._resampler: Any = None
        self._resampler_rate = 0
        self._t0 = 0.0
        self._held: Optional[tuple[bytes, bool, int]] = None  # a picture waits for the next, to know how long it shows
        self._last_ts = -1
        self._last_duration = VIDEO_CLOCK // 60
        self._sound_next: Optional[int] = None
        self._thread = threading.Thread(target=self._run, name="recorder", daemon=True)
        self._thread.start()

    # ---- from any thread ----

    def video(self, data: bytes, key: bool, when: Optional[float] = None) -> None:
        self._queue.put(("video", data, key, self._clock() if when is None else when))

    def sound(self, pcm: bytes, rate: int, when: Optional[float] = None) -> None:
        self._queue.put(("sound", pcm, rate, self._clock() if when is None else when))

    def new_part(self, codec: str, rotation: int) -> None:
        """The stream changed shape: the next keyframe starts a new file."""
        self._queue.put(("part", codec, rotation))

    def close(self) -> list[Path]:
        """Finish the file and return every file written."""
        self._queue.put(("close",))
        self._thread.join(timeout=30)
        return list(self.paths)

    @property
    def seconds(self) -> float:
        return 0.0 if self.started_at is None else self._clock() - self.started_at

    # ---- the writer thread ----

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            kind = item[0]
            try:
                if self._failed:
                    if kind == "close":
                        return
                    continue
                if kind == "video":
                    self._write_video(*item[1:])
                elif kind == "sound":
                    self._write_sound(*item[1:])
                elif kind == "part":
                    self._finish()
                    self._codec, self._rotation = item[1], item[2]
                elif kind == "close":
                    self._finish()
                    return
            except Exception as exc:
                logger.exception("recording failed")
                self._failed = True
                self._problem(f"Recording stopped: {exc}")
                try:
                    self._finish()
                except Exception:
                    logger.exception("the recording could not be finished")
                if kind == "close":
                    return

    def _open(self, keyframe: bytes, when: float) -> None:
        width, height = picture_size(self._codec, keyframe)
        self._number += 1
        path = part_path(self.first_path, self._number)
        path.parent.mkdir(parents=True, exist_ok=True)
        out = av.open(str(path), "w", format="mp4")
        video = out.add_mux_stream(self._codec, width=width, height=height, time_base=Fraction(1, VIDEO_CLOCK))
        sound = out.add_stream("aac", rate=SOUND_RATE, layout="stereo")
        sound.bit_rate = 160_000
        self._out, self._video, self._sound = out, video, sound
        self._t0 = when
        self._held, self._last_ts, self._sound_next = None, -1, None
        self.paths.append(path)
        if self.started_at is None:
            self.started_at = self._clock()
        logger.info("recording to %s (%s, %d x %d)", path.name, self._codec, width, height)

    def _write_video(self, data: bytes, key: bool, when: float) -> None:
        if self._out is None:
            if not key:
                return  # a file starts with a picture that needs no other
            self._open(data, when)
        ts = round((when - self._t0) * VIDEO_CLOCK)
        if ts <= self._last_ts:
            ts = self._last_ts + 1  # pictures that came together keep their order
        self._last_ts = ts
        self._release_held(ts)
        self._held = (data, key, ts)

    def _release_held(self, next_ts: Optional[int]) -> None:
        if self._held is None:
            return
        data, key, ts = self._held
        self._held = None
        if next_ts is not None:
            self._last_duration = max(1, next_ts - ts)
        packet = av.Packet(data)
        packet.stream = self._video
        packet.time_base = self._video.time_base
        packet.pts = packet.dts = ts
        packet.duration = self._last_duration
        packet.is_keyframe = key
        self._out.mux(packet)

    def _write_sound(self, pcm: bytes, rate: int, when: float) -> None:
        if self._out is None or not pcm:
            return
        samples = np.frombuffer(pcm, "<i2").reshape(-1, 2)
        if rate != SOUND_RATE:
            samples = self._resample(samples, rate)
            if not len(samples):
                return
        # It arrived just now, so it began this long ago.
        began = round((when - self._t0) * SOUND_RATE) - len(samples)
        if self._sound_next is None:
            # The sound starts with the picture: silent until the first sound, if the picture came first.
            self._sound_next = 0
            lead = min(max(0, began), _MAX_LEAD)
            if lead:
                self._encode_sound(np.zeros((lead, 2), np.int16))
        elif began - self._sound_next > _GAP:
            self._encode_sound(np.zeros((began - self._sound_next, 2), np.int16))
        self._encode_sound(samples)

    def _resample(self, samples: np.ndarray, rate: int) -> np.ndarray:
        if self._resampler is None or self._resampler_rate != rate:
            self._resampler = av.AudioResampler(format="s16", layout="stereo", rate=SOUND_RATE)
            self._resampler_rate = rate
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples).reshape(1, -1), format="s16", layout="stereo")
        frame.sample_rate = rate
        out = [f.to_ndarray().reshape(-1, 2) for f in self._resampler.resample(frame)]
        return np.concatenate(out) if out else np.zeros((0, 2), np.int16)

    def _encode_sound(self, samples: np.ndarray) -> None:
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples, np.int16).reshape(1, -1), format="s16", layout="stereo")
        frame.sample_rate = SOUND_RATE
        frame.time_base = Fraction(1, SOUND_RATE)
        frame.pts = self._sound_next
        for packet in self._sound.encode(frame):
            self._out.mux(packet)
        self._sound_next += len(samples)

    def _finish(self) -> None:
        out = self._out
        if out is None:
            return
        try:
            self._release_held(None)  # the last picture shows as long as the one before it
            for packet in self._sound.encode(None):
                out.mux(packet)
        finally:
            self._out = None
            out.close()
        if self._rotation % 360:
            turn_video_track(self.paths[-1], self._rotation)


__all__ = ["Recorder", "SOUND_RATE", "part_path", "picture_size", "turn_video_track"]
