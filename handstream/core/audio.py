"""The phone's sound, decoded and played on this PC.

Decoding uses FFmpeg (already here for the video). Playback uses Windows' own waveOut interface
through ctypes, so no package is added. How much sound is held back is decided by ``JitterBuffer``:
as little as the network allows, so the sound stays with the picture.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import POINTER, Structure, byref, c_size_t, c_uint, c_void_p, wintypes
from dataclasses import dataclass
from typing import Callable, Optional

import av
import av.error
import numpy as np

from .perf import perf

logger = logging.getLogger(__name__)

RATE = 48000
CHANNELS = 2
FRAME_SAMPLES = 480  # 10 ms
BYTES_PER_MS = RATE * CHANNELS * 2 // 1000
SILENCE = bytes(FRAME_SAMPLES * CHANNELS * 2)

# AudioSpecificConfig for the stream: AAC-ELD, 48 kHz, stereo, 480-sample frames. The phone itself
# announces F8 E6 40 00, whose frame-length bit says 512 samples; its frames are 480 (100 a second),
# and FFmpeg trusts the config, so that bit is set here. Tested on an iPhone 17 Pro Max, iOS 27.2.1.
AAC_ELD_CONFIG = bytes([0xF8, 0xE6, 0x50, 0x00])
_SILENT_FRAME_BYTES = 4  # what the phone sends for 10 ms of silence


class AacEldDecoder:
    """One RTP payload (one AAC-ELD frame) in, 10 ms of 16-bit stereo PCM out."""

    def __init__(self) -> None:
        self._new()
        self._errors = 0

    def _new(self) -> None:
        self._codec = av.CodecContext.create("aac", "r")
        self._codec.extradata = AAC_ELD_CONFIG
        # FFmpeg's ELD decoder never sets the output layout and rate itself, and without them it
        # rejects every frame as an internal error.
        self._codec.layout = "stereo"
        self._codec.sample_rate = RATE
        self._codec.open()

    def decode(self, payload: bytes) -> bytes:
        if len(payload) <= _SILENT_FRAME_BYTES:
            perf.count("audio_silent")
            return SILENCE
        try:
            frames = self._codec.decode(av.Packet(payload))
        except av.error.FFmpegError:
            # The phone sends a few bytes for each 10 ms of silence. Keep time by playing silence.
            perf.count("audio_undecodable")
            self._errors += 1
            if self._errors > 50:
                self._new()  # a real frame failing repeatedly: start the decoder over
                self._errors = 0
            return SILENCE
        self._errors = 0
        perf.count("audio_decoded")
        out = b""
        for frame in frames:
            samples = frame.to_ndarray()  # float32: planar (channels, n) or packed (1, n * channels)
            if samples.dtype != np.int16:
                if samples.shape[0] == CHANNELS:
                    samples = samples.T
                samples = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
            out += samples.tobytes()
        return out


# ---- how much to hold back ---------------------------------------------------------------------


@dataclass
class SoundStats:
    gaps: int = 0  # times the sound ran out because it arrived late
    longest_gap_ms: int = 0  # the longest such wait for more sound
    skipped_ms: int = 0  # sound cut out to stay with the picture after a backlog
    buffer_ms: int = 0  # how much is held back now


class JitterBuffer:
    """Decides what to play next, in 10 ms chunks; the device is someone else's business.

    Sound is held back until ``start_ms`` is queued, so uneven arrival does not empty the device.
    A backlog beyond ``slack_ms`` more than that is cut out with a short crossfade, so the sound
    stays with the picture without a click. When the sound runs out, the last 10 ms are played
    backwards while fading away (seamless, unlike stopping dead), and it fades back in when it
    resumes. Each gap shorter than ``PAUSE`` (sound arriving late, not the phone going quiet)
    holds back ``STEP_MS`` more, up to ``max_ms``; a minute without one gives ``RELAX_MS`` back.
    """

    AHEAD_MS = 50  # handed to the device at a time; the rest can still be trimmed
    STEP_MS = 20
    RELAX_MS = 10
    RELAX_AFTER = 60.0
    PAUSE = 1.0
    FADE_MS = 4

    def __init__(
        self,
        rate: int,
        start_ms: int = 40,
        slack_ms: int = 80,
        max_ms: Optional[int] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._frame = CHANNELS * 2
        self._per_ms = rate * self._frame / 1000
        self.chunk = rate // 100 * self._frame  # 10 ms
        self._start_ms = start_ms
        self.target_ms = start_ms
        self._slack_ms = slack_ms
        self._max_ms = max(max_ms or start_ms, start_ms)
        self._clock = clock
        self._fade = max(1, int(self.FADE_MS * rate / 1000))  # frames
        self._pending = bytearray()
        self._playing = False
        self._fade_in = True
        self._last = b""  # the newest chunk handed out, for the fade-away
        self._dry_since = 0.0
        self._calm_since = clock()
        self._stats = SoundStats()

    def push(self, pcm: bytes, in_flight_ms: float) -> None:
        now = self._clock()
        if self._dry_since:
            waited = now - self._dry_since
            self._dry_since = 0.0
            if waited < self.PAUSE:  # it came late: hold back more from now on
                self._stats.gaps += 1
                self._stats.longest_gap_ms = max(self._stats.longest_gap_ms, round(waited * 1000))
                perf.count("audio_underruns")
                self.target_ms = min(self._max_ms, self.target_ms + self.STEP_MS)
                self._calm_since = now
        if self.target_ms > self._start_ms and now - self._calm_since > self.RELAX_AFTER:
            self.target_ms = max(self._start_ms, self.target_ms - self.RELAX_MS)
            self._calm_since = now
        self._pending += pcm[: len(pcm) - len(pcm) % self._frame]
        level = len(self._pending) / self._per_ms + in_flight_ms
        if level > self.target_ms + self._slack_ms:
            self._trim(level - self.target_ms)

    def take(self, in_flight_ms: float, in_flight_count: int) -> Optional[bytes]:
        """The next 10 ms for the device, or None to hand it nothing now."""
        if not self._playing:
            level = len(self._pending) / self._per_ms + in_flight_ms
            if len(self._pending) < self.chunk or level < self.target_ms:
                return None
            self._playing = True
        if in_flight_ms >= self.AHEAD_MS:
            return None
        if len(self._pending) >= self.chunk:
            out = bytes(self._pending[: self.chunk])
            del self._pending[: self.chunk]
            if self._fade_in:
                out = _faded_in(out, self._fade)
                self._fade_in = False
            self._last = out
            return out
        if in_flight_count > 1:
            return None  # more is still playing; the rest may yet arrive
        self._playing = False
        self._fade_in = True
        self._dry_since = self._clock()
        last, self._last = self._last, b""
        if in_flight_count == 1 and last:
            return _fading_away(last)
        return None

    def clear(self) -> None:
        self._pending.clear()
        self._playing = False
        self._fade_in = True
        self._last = b""
        self._dry_since = 0.0

    def take_stats(self) -> SoundStats:
        stats, self._stats = self._stats, SoundStats()
        stats.buffer_ms = self.target_ms
        return stats

    def _trim(self, ms: float) -> None:
        """Cut ``ms`` from the front of what is waiting, crossfading across the cut."""
        fade = self._fade * self._frame
        cut = int(ms * self._per_ms) // self._frame * self._frame
        cut = min(cut, len(self._pending) - fade)
        if cut <= 0:
            return
        before = np.frombuffer(bytes(self._pending[:fade]), "<i2").astype(np.float32)
        after = np.frombuffer(bytes(self._pending[cut : cut + fade]), "<i2").astype(np.float32)
        rise = np.repeat(np.linspace(0.0, 1.0, self._fade, dtype=np.float32), CHANNELS)
        joined = (before * (1.0 - rise) + after * rise).astype("<i2").tobytes()
        self._pending[: cut + fade] = joined
        skipped = round(cut / self._per_ms)
        self._stats.skipped_ms += skipped
        perf.count("audio_dropped_ms", skipped)


def _faded_in(pcm: bytes, frames: int) -> bytes:
    samples = np.frombuffer(pcm, "<i2").reshape(-1, CHANNELS).astype(np.float32)
    n = min(frames, len(samples))
    samples[:n] *= np.linspace(0.0, 1.0, n, endpoint=False, dtype=np.float32)[:, None]
    return samples.astype("<i2").tobytes()


def _fading_away(pcm: bytes) -> bytes:
    """The chunk backwards, fading to nothing: it starts on the very sample the sound stopped at."""
    samples = np.frombuffer(pcm, "<i2").reshape(-1, CHANNELS)[::-1].astype(np.float32)
    samples *= np.linspace(1.0, 0.0, len(samples), dtype=np.float32)[:, None]
    return samples.astype("<i2").tobytes()


# ---- Windows playback ---------------------------------------------------------------------------


class _WaveFormat(Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHeader(Structure):
    _fields_ = [
        ("lpData", c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", c_void_p),
        ("reserved", c_size_t),
    ]


_WAVE_MAPPER = 0xFFFFFFFF
_CALLBACK_EVENT = 0x00050000
_WHDR_DONE = 0x1
_BUFFERS = 16  # 10 ms each


class AudioUnavailable(Exception):
    pass


class WindowsPlayer:
    """Plays 16-bit little-endian stereo PCM, held back as ``JitterBuffer`` decides."""

    def __init__(
        self,
        volume: Optional[float] = None,
        rate: int = RATE,
        start_ms: int = 40,
        slack_ms: int = 80,
        max_ms: int = 100,
    ) -> None:
        if sys.platform != "win32":
            raise AudioUnavailable("Playing the phone's sound is only supported on Windows.")
        self._winmm = ctypes.WinDLL("winmm")
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateEventW.restype = wintypes.HANDLE
        self._kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel.SetEvent.argtypes = [wintypes.HANDLE]
        self._event = self._kernel.CreateEventW(None, False, False, None)
        self._buffer = JitterBuffer(rate, start_ms, slack_ms, max_ms)
        self._per_ms = rate * CHANNELS * 2 / 1000
        fmt = _WaveFormat(1, CHANNELS, rate, rate * CHANNELS * 2, CHANNELS * 2, 16, 0)
        self._handle = c_void_p()
        self._winmm.waveOutOpen.argtypes = [
            POINTER(c_void_p), c_uint, POINTER(_WaveFormat), c_size_t, c_size_t, wintypes.DWORD,
        ]  # fmt: skip
        result = self._winmm.waveOutOpen(
            byref(self._handle), _WAVE_MAPPER, byref(fmt), self._event or 0, 0, _CALLBACK_EVENT
        )
        if result != 0:
            raise AudioUnavailable(f"This PC has no sound output available (error {result}).")
        for name in ("waveOutPrepareHeader", "waveOutUnprepareHeader", "waveOutWrite"):
            getattr(self._winmm, name).argtypes = [c_void_p, POINTER(_WaveHeader), c_uint]
        self._winmm.waveOutReset.argtypes = [c_void_p]
        self._winmm.waveOutClose.argtypes = [c_void_p]
        self._winmm.waveOutSetVolume.argtypes = [c_void_p, wintypes.DWORD]
        self._volume = 1.0
        if volume is not None:
            self.set_volume(volume)

        size = self._buffer.chunk
        self._data = [ctypes.create_string_buffer(size) for _ in range(_BUFFERS)]
        self._headers = [_WaveHeader(ctypes.cast(d, c_void_p), size, 0, 0, 0, 0, None, 0) for d in self._data]
        for header in self._headers:
            self._winmm.waveOutPrepareHeader(self._handle, byref(header), ctypes.sizeof(header))
            header.dwFlags |= _WHDR_DONE  # free to fill
        self._lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="audio-out", daemon=True)
        self._thread.start()

    def _in_flight(self) -> tuple[float, int]:
        busy = [h for h in self._headers if not h.dwFlags & _WHDR_DONE]
        return sum(h.dwBufferLength for h in busy) / self._per_ms, len(busy)

    def push(self, pcm: bytes) -> None:
        """Queue PCM; 16-bit little-endian stereo at the player's rate, any length."""
        with self._lock:
            self._buffer.push(pcm, self._in_flight()[0])
        if self._event:
            self._kernel.SetEvent(self._event)  # start without waiting for the next tick

    def _run(self) -> None:
        while True:
            with self._lock:
                if self._closed:
                    return
                for header, data in zip(self._headers, self._data):
                    if not header.dwFlags & _WHDR_DONE:
                        continue
                    chunk = self._buffer.take(*self._in_flight())
                    if chunk is None:
                        break
                    ctypes.memmove(data, chunk, len(chunk))
                    header.dwBufferLength = len(chunk)
                    header.dwFlags &= ~_WHDR_DONE
                    self._winmm.waveOutWrite(self._handle, byref(header), ctypes.sizeof(header))
            self._kernel.WaitForSingleObject(self._event, 10)

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()

    def take_stats(self) -> SoundStats:
        """What happened to the sound since the last call."""
        with self._lock:
            return self._buffer.take_stats()

    @property
    def volume(self) -> float:
        return self._volume

    def set_volume(self, volume: float) -> None:
        """0..1, for this app's sound only; Windows' own volume still applies on top."""
        self._volume = max(0.0, min(1.0, volume))
        level = int(self._volume * 0xFFFF)
        self._winmm.waveOutSetVolume(self._handle, level | (level << 16))

    def close(self) -> None:
        with self._lock:
            self._closed = True
        if self._event:
            self._kernel.SetEvent(self._event)
        self._thread.join(timeout=2)
        self._winmm.waveOutReset(self._handle)
        for header in self._headers:
            self._winmm.waveOutUnprepareHeader(self._handle, byref(header), ctypes.sizeof(header))
        self._winmm.waveOutClose(self._handle)
        if self._event:
            self._kernel.CloseHandle(wintypes.HANDLE(self._event))
