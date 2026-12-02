"""The sound's jitter buffer, against a simulated sound device that plays 10 ms buffers in order."""

import unittest

import numpy as np

from handstream.core.audio import JitterBuffer, _fading_away, _faded_in

RATE = 48000
PER_MS = RATE * 4 / 1000
PACKET_MS = 10


def tone(start_ms: int, ms: int) -> bytes:
    """A 100 Hz tone, continuous across packets: a cut or a gap shows up as a jump."""
    n = np.arange(start_ms * RATE // 1000, (start_ms + ms) * RATE // 1000)
    wave = (np.sin(2 * np.pi * 100 * n / RATE) * 8000).astype("<i2")
    return np.repeat(wave, 2).tobytes()


class Device:
    """Like waveOut: up to 16 buffers queued, played one after another, silence when none."""

    def __init__(self, buffer: JitterBuffer) -> None:
        self.buffer = buffer
        self.queue: list[bytes] = []
        self.left_ms = 0.0
        self.played = bytearray()
        self.started = False
        self.idle_ms = 0  # silence after the sound first started

    def in_flight(self) -> tuple[float, int]:
        return sum(len(c) for c in self.queue) / PER_MS, len(self.queue)

    def tick(self) -> None:  # 1 ms
        if self.queue:
            self.started = True
            self.left_ms -= 1
            if self.left_ms <= 0:
                self.queue.pop(0)
                if self.queue:
                    self.left_ms += len(self.queue[0]) / PER_MS
        elif self.started:
            self.idle_ms += 1
        while len(self.queue) < 16:
            chunk = self.buffer.take(*self.in_flight())
            if chunk is None:
                break
            if not self.queue:
                self.left_ms = len(chunk) / PER_MS
            self.queue.append(chunk)
            self.played += chunk


class JitterBufferTests(unittest.TestCase):
    def run_sound(self, arrivals: dict[int, list[int]], until_ms: int, **sizes) -> tuple[Device, JitterBuffer]:
        """arrivals: at each ms, the tone packets (by their start ms) that arrive then."""
        self.now = 0.0
        buffer = JitterBuffer(RATE, clock=lambda: self.now, **sizes)
        device = Device(buffer)
        self.carry_on(device, arrivals, 0, until_ms)
        return device, buffer

    def carry_on(self, device: Device, arrivals: dict[int, list[int]], from_ms: int, until_ms: int) -> None:
        for ms in range(from_ms, until_ms):
            self.now = ms / 1000
            for start in arrivals.get(ms, []):
                device.buffer.push(tone(start, PACKET_MS), device.in_flight()[0])
            device.tick()

    @staticmethod
    def largest_jump(pcm: bytes) -> int:
        left = np.frombuffer(bytes(pcm), "<i2")[::2].astype(np.int32)
        return int(np.abs(np.diff(left)).max())

    def test_steady_sound_plays_without_a_break(self) -> None:
        arrivals = {t: [t] for t in range(0, 3000, PACKET_MS)}
        device, buffer = self.run_sound(arrivals, 3000)
        self.assertEqual(device.idle_ms, 0)
        stats = buffer.take_stats()
        self.assertEqual((stats.gaps, stats.skipped_ms, stats.buffer_ms), (0, 0, 40))
        self.assertLess(self.largest_jump(device.played), 120)  # nothing cut, nothing inserted

    def test_late_sound_makes_it_hold_back_more_until_the_breaks_stop(self) -> None:
        # Every half second the network stalls for 120 ms, then everything arrives at once.
        arrivals: dict[int, list[int]] = {}
        for t in range(0, 12000, PACKET_MS):
            stalled = t % 500 >= 380
            arrivals.setdefault(t - t % 500 + 500 if stalled else t, []).append(t)
        device, buffer = self.run_sound(arrivals, 8000, start_ms=60, slack_ms=120, max_ms=200)
        stats = buffer.take_stats()
        self.assertGreater(stats.gaps, 0)
        self.assertGreater(stats.buffer_ms, 60)
        self.assertLessEqual(stats.buffer_ms, 200)
        # Once it has learned, the last few seconds play straight through.
        idle_before = device.idle_ms
        self.carry_on(device, arrivals, 8000, 12000)
        self.assertEqual(device.idle_ms, idle_before)
        self.assertEqual(buffer.take_stats().gaps, 0)

    def test_a_backlog_is_cut_out_smoothly(self) -> None:
        arrivals = {0: list(range(0, 400, PACKET_MS))}  # 400 ms at once, then steady
        arrivals.update({t - 390: [t] for t in range(400, 2000, PACKET_MS)})
        device, buffer = self.run_sound(arrivals, 1600)
        stats = buffer.take_stats()
        self.assertGreater(stats.skipped_ms, 250)  # back with the picture
        self.assertEqual(device.idle_ms, 0)
        self.assertLess(self.largest_jump(device.played), 400)  # crossfaded, no click

    def test_the_phone_going_quiet_is_not_a_hiccup(self) -> None:
        arrivals = {t: [t] for t in range(0, 1000, PACKET_MS)}
        arrivals.update({t: [t] for t in range(3000, 4000, PACKET_MS)})  # two seconds of nothing
        device, buffer = self.run_sound(arrivals, 4000)
        stats = buffer.take_stats()
        self.assertEqual((stats.gaps, stats.buffer_ms), (0, 40))

    def test_running_out_fades_away_and_coming_back_fades_in(self) -> None:
        arrivals = {t: [t] for t in range(0, 300, PACKET_MS)}
        arrivals.update({t + 60: [t] for t in range(300, 600, PACKET_MS)})  # 60 ms late from here
        device, buffer = self.run_sound(arrivals, 800)
        self.assertEqual(buffer.take_stats().gaps, 1)
        self.assertGreater(device.idle_ms, 0)
        # The only jumps are into and out of silence, and those are soft.
        self.assertLess(self.largest_jump(device.played), 400)

    def test_fades(self) -> None:
        chunk = tone(3, PACKET_MS)
        away = np.frombuffer(_fading_away(chunk), "<i2").reshape(-1, 2)
        original = np.frombuffer(chunk, "<i2").reshape(-1, 2)
        self.assertTrue(np.array_equal(away[0], original[-1]))  # carries on from the last sample
        self.assertTrue(np.all(away[-1] == 0))
        rise = np.frombuffer(_faded_in(chunk, 192), "<i2").reshape(-1, 2)
        self.assertTrue(np.all(rise[0] == 0))
        self.assertTrue(np.array_equal(rise[192:], original[192:]))


if __name__ == "__main__":
    unittest.main()
