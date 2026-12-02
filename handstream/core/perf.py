"""Timing measurements, written to the log every two seconds with ``--verbose``.

Only durations and counts: never pixels, keystrokes or clipboard contents.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict

logger = logging.getLogger("handstream.perf")
INTERVAL = 2.0


class _Perf:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, float] = defaultdict(float)
        self._samples: dict[str, list[float]] = defaultdict(list)
        self._last = time.monotonic()
        self._rtp_base: float | None = None  # lowest (arrival - media time) seen: the fastest path
        self._rtp_last: tuple[int, float] | None = None
        self._rtp_cycles = 0

    @property
    def enabled(self) -> bool:
        return logger.isEnabledFor(logging.DEBUG)

    def count(self, name: str, amount: float = 1) -> None:
        if self.enabled:
            with self._lock:
                self._counts[name] += amount

    def sample(self, name: str, value: float) -> None:
        if self.enabled:
            with self._lock:
                self._samples[name].append(value)

    def media_time(self, timestamp: int, clock: int = 24000) -> None:
        """How much later than the fastest frame so far this one arrived: delay built up on the way."""
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            if self._rtp_last is not None and timestamp < self._rtp_last[0] and self._rtp_last[0] - timestamp > 1 << 31:
                self._rtp_cycles += 1
            self._rtp_last = (timestamp, now)
            media = (self._rtp_cycles * (1 << 32) + timestamp) / clock
            offset = now - media
            if self._rtp_base is None or offset < self._rtp_base:
                self._rtp_base = offset
            self._samples["video_behind_ms"].append((offset - self._rtp_base) * 1000)

    def reset_media(self) -> None:
        with self._lock:
            self._rtp_base = self._rtp_last = None
            self._rtp_cycles = 0

    def flush(self) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            if now - self._last < INTERVAL:
                return
            span, self._last = now - self._last, now
            counts, self._counts = self._counts, defaultdict(float)
            samples, self._samples = self._samples, defaultdict(list)
        parts = [f"{name}={value / span:.0f}/s" for name, value in sorted(counts.items())]
        for name, values in sorted(samples.items()):
            if values:
                values.sort()
                parts.append(
                    f"{name}: n={len(values)} median={values[len(values) // 2]:.0f} max={values[-1]:.0f}"
                )
        logger.debug(" | ".join(parts) or "idle")


perf = _Perf()
