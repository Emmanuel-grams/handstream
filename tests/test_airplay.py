"""AirPlay mode: H.264 handling and the AirPlay backend, driven by a stand-in for UxPlay."""

import asyncio
import logging
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from handstream.backends import airplay
from handstream.backends.base import BackendEvents, Button, Capability, Contact, NotSupported, Phase
from handstream.core import audio, rtp
from handstream.core.decoder import HevcDecoder

FAKE = str(Path(__file__).with_name("fake_uxplay.py"))


class H264Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.units: list[tuple[bytes, bool]] = []
        self.receiver = rtp.H264Receiver(lambda d, k: self.units.append((d, k)), lambda: None)
        self.seq = 0

    def send(self, payload: bytes, marker: bool) -> None:
        self.receiver.feed(bytes([0x80, (0x80 if marker else 0) | 96]) + self.seq.to_bytes(2, "big") + bytes(8) + payload)
        self.seq += 1

    def test_single_nals_and_keyframes(self) -> None:
        sps, pps, idr, p = b"\x67" + bytes(10), b"\x68" + bytes(4), b"\x65" + bytes(50), b"\x41" + bytes(30)
        self.send(p, True)  # before any keyframe: held back
        for nal, last in ((sps, False), (pps, False), (idr, True)):
            self.send(nal, last)
        self.send(p, True)
        self.assertEqual([k for _, k in self.units], [True, False])
        self.assertEqual(self.units[0][0], b"".join(b"\x00\x00\x00\x01" + n for n in (sps, pps, idr)))

    def test_fragments_and_aggregates(self) -> None:
        sps, pps = b"\x67" + bytes(10), b"\x68" + bytes(4)
        stap = bytes([0x78]) + len(sps).to_bytes(2, "big") + sps + len(pps).to_bytes(2, "big") + pps
        self.send(stap, False)
        idr = b"\x65" + bytes(range(256)) * 4
        body = idr[1:]
        self.send(bytes([0x7C, 0x80 | 5]) + body[:500], False)
        self.send(bytes([0x7C, 5]) + body[500:900], False)
        self.send(bytes([0x7C, 0x40 | 5]) + body[900:], True)
        self.assertEqual(len(self.units), 1)
        self.assertTrue(self.units[0][1])
        self.assertTrue(self.units[0][0].endswith(b"\x00\x00\x00\x01" + idr))

    def test_codec_is_told_apart(self) -> None:
        self.assertEqual(rtp.detect_codec(b"\x67\x64\x00\x1f"), "h264")
        self.assertEqual(rtp.detect_codec(b"\x78\x00\x0a\x67\x64"), "h264")  # STAP-A starting with SPS
        self.assertEqual(rtp.detect_codec(b"\x7c\x87\x00"), "h264")  # FU-A start of an SPS
        self.assertEqual(rtp.detect_codec(b"\x40\x01\x0c\x01"), "hevc")  # VPS
        self.assertEqual(rtp.detect_codec(b"\x42\x01\x01\x01"), "hevc")  # SPS
        self.assertEqual(rtp.detect_codec(b"\x60\x01\x00\x18\x40\x01"), "hevc")  # AP starting with VPS
        for slice_only in (b"\x41\x9a\x00", b"\x65\x88\x80", b"\x02\x01\xd0", b"\x26\x01\xaf"):
            self.assertIsNone(rtp.detect_codec(slice_only))


class FakePlayer:
    pushed: list[bytes] = []

    def __init__(self, volume=None, rate=48000, **sizes):
        FakePlayer.rate = rate
        FakePlayer.sizes = sizes

    def push(self, pcm):
        FakePlayer.pushed.append(pcm)

    def clear(self):
        pass

    def close(self):
        pass

    def take_stats(self):
        return audio.SoundStats(gaps=1, longest_gap_ms=70, buffer_ms=80)


class AirPlayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        FakePlayer.pushed = []
        self.units: list[tuple[bytes, bool]] = []
        self.resets: list[str] = []
        self.phases: list[Phase] = []
        self.details: list[str] = []
        self.info = None
        self.seconds = "1.5"
        self.exit_code = "0"
        self.extra: list[str] = []

        def command(exe, name, password, video_port, audio_port, delay_ms=0):
            self.command_seen = (name, password)
            return [sys.executable, FAKE, str(video_port), str(audio_port), self.seconds, self.exit_code, *self.extra]

        for target, value in (
            ("uxplay_command", command),
            ("WindowsPlayer", FakePlayer),
            ("_ENDED_SECONDS", 0.6),
        ):
            p = mock.patch.object(airplay, target, value)
            p.start()
            self.addCleanup(p.stop)

        def status(s):
            self.phases.append(s.phase)
            self.details.append(s.detail)

        self.backend = airplay.AirPlayBackend(
            events=BackendEvents(
                status=status,
                connected=lambda i: setattr(self, "info", i),
                access_unit=lambda d, k: self.units.append((d, k)),
                stream_reset=self.resets.append,
            ),
            password="123456",
            uxplay=sys.executable,
        )
        self.task = None

    async def asyncTearDown(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def until(self, condition, timeout=15.0):
        end = asyncio.get_running_loop().time() + timeout
        while not condition():
            if asyncio.get_running_loop().time() > end:
                self.fail(f"timed out; phases={self.phases}")
            await asyncio.sleep(0.02)

    async def test_mirrors_video_and_sound_then_waits_again(self) -> None:
        self.task = asyncio.create_task(self.backend.run())
        await self.until(lambda: Phase.WAITING_FOR_AIRPLAY in self.phases)
        self.assertEqual(self.details[0], "Password: 123456")
        await self.until(lambda: self.phases[-1] is Phase.STREAMING)
        self.assertEqual(self.resets, ["h264"])
        self.assertEqual(self.info.capabilities, Capability.VIDEO)
        await self.until(lambda: len(self.units) >= 10 and FakePlayer.pushed)
        self.assertEqual(FakePlayer.rate, 44100)
        # Sound arrives big-endian and is played little-endian.
        samples = np.frombuffer(b"".join(FakePlayer.pushed), "<i2")
        self.assertGreater(np.abs(samples).max(), 7000)
        self.assertLessEqual(np.abs(samples).max(), 8000)
        # When the phone stops mirroring, back to waiting.
        await self.until(lambda: self.phases[-1] is Phase.WAITING_FOR_AIRPLAY, timeout=10)

    async def test_a_still_screen_and_a_lost_packet_do_not_freeze_it(self) -> None:
        self.seconds = "5"
        self.extra = ["20", "2.0", "45"]  # still for 2 s after frame 20; a packet lost at frame 45
        self.task = asyncio.create_task(self.backend.run())
        await self.until(lambda: len(self.units) >= 15)
        streaming_from = len(self.phases)
        await self.until(lambda: len(self.units) >= 70, timeout=20)
        self.assertEqual(self.resets, ["h264"])  # never started over
        self.assertNotIn(Phase.WAITING_FOR_AIRPLAY, self.phases[streaming_from:])
        frames, errors = [], []
        decoder = HevcDecoder(frames.append, lambda: errors.append(1))
        decoder.CATCH_UP_FRAME_SECONDS = 0
        decoder.reset("h264")
        for data, key in self.units:
            decoder.feed(data, key)
        await asyncio.sleep(2)
        decoder.close()
        self.assertGreater(len(frames), 60)  # pictures kept coming after the pause and the loss
        await self.until(lambda: self.phases[-1] is Phase.WAITING_FOR_AIRPLAY, timeout=15)  # then it ended

    async def test_the_video_decodes(self) -> None:
        self.task = asyncio.create_task(self.backend.run())
        await self.until(lambda: len(self.units) >= 15)
        frames, errors, done = [], [], threading.Event()
        decoder = HevcDecoder(lambda f: (frames.append(f), done.set()), lambda: errors.append(1))
        decoder.reset("h264")
        for data, key in self.units:
            decoder.feed(data, key)
        done.wait(10)
        decoder.close()
        self.assertEqual(errors, [])
        self.assertEqual((frames[-1].width, frames[-1].height), (320, 240))

    async def test_restarts_the_receiver_if_it_stops(self) -> None:
        self.seconds, self.exit_code = "0.3", "3"
        with self.assertLogs("handstream", logging.WARNING) as logs:
            self.task = asyncio.create_task(self.backend.run())
            await self.until(lambda: sum(p is Phase.WAITING_FOR_AIRPLAY for p in self.phases) >= 2, timeout=20)
        self.assertTrue(any("exit code 3" in line for line in logs.output))

    async def test_a_phone_that_goes_away_gets_a_fresh_receiver(self) -> None:
        # The phone fell asleep: its connection closed, no goodbye, and the receiver runs on.
        self.extra = ["-1", "0", "-1", "30"]
        runs = []
        command = airplay.uxplay_command

        def counted(*args, **kwargs):
            runs.append(1)
            return command(*args, **kwargs)

        notices = []
        self.backend.events.notice = notices.append
        with mock.patch.object(airplay, "uxplay_command", counted):
            self.task = asyncio.create_task(self.backend.run())
            await self.until(lambda: Phase.STREAMING in self.phases)
            await self.until(lambda: len(runs) >= 2, timeout=10)
        self.assertIs(self.phases[-1], Phase.WAITING_FOR_AIRPLAY)
        self.assertEqual(notices, [])  # not a failure: nothing to tell
        self.assertFalse(self.backend._streaming)

    async def test_password_stays_out_of_the_log(self) -> None:
        with self.assertLogs("handstream", logging.DEBUG) as logs:
            logging.getLogger("handstream").debug("start")
            self.backend._on_line("Server password is 123456")
        self.assertNotIn("123456", "\n".join(logs.output))

    async def test_uneven_sound_is_noted_in_the_log(self) -> None:
        self.backend._player = FakePlayer(rate=44100)
        self.backend._audio_late_ms = 90
        with self.assertLogs("handstream", logging.INFO) as logs:
            self.backend._report_sound()
        self.assertIn("1 gap(s), longest wait 70 ms", logs.output[0])
        self.assertIn("packets up to 90 ms apart; now holding back 80 ms", logs.output[0])
        self.assertEqual(self.backend._audio_late_ms, 0)

    async def test_control_is_refused_politely(self) -> None:
        for call in (
            self.backend.touch([Contact(0, 0.5, 0.5)]),
            self.backend.keys([4]),
            self.backend.button(Button.HOME),
            self.backend.capture(),
        ):
            with self.assertRaises(NotSupported) as caught:
                await call
            self.assertIn("cable mode", str(caught.exception))

    async def test_missing_bonjour_is_explained_once(self) -> None:
        said = "*** ERROR Could not initialize dnssd library!: error 3"
        runs = []

        def command(*args, **kwargs):
            runs.append(1)
            return [sys.executable, "-c", f"print({said!r}); raise SystemExit(1)"]

        notices = []
        self.backend.events.notice = notices.append
        with mock.patch.object(airplay, "uxplay_command", command), mock.patch.object(
            airplay, "_BONJOUR_RETRY_SECONDS", 0.2
        ):
            self.task = asyncio.create_task(self.backend.run())
            await self.until(lambda: len(runs) >= 3)
        self.assertEqual(self.phases.count(Phase.FAILED), 1)  # said once, not every time it is tried
        self.assertIs(self.phases[-1], Phase.FAILED)
        self.assertIn("Bonjour", self.details[-1])
        self.assertEqual(notices, [])

    async def test_missing_uxplay_is_explained(self) -> None:
        self.backend.uxplay = r"D:\nowhere\uxplay.exe"
        self.task = asyncio.create_task(self.backend.run())
        await self.until(lambda: Phase.FAILED in self.phases)
        self.assertIn("UxPlay", self.details[-1])


class CommandTests(unittest.TestCase):
    def test_the_receiver_is_locked_and_only_forwards_locally(self) -> None:
        command = airplay.uxplay_command("uxplay.exe", "Handstream", "654321", 5000, 5002)
        self.assertEqual(command[command.index("-pw") + 1], "654321")
        self.assertIn("udpsink host=127.0.0.1 port=5000", command[command.index("-vrtp") + 1])
        self.assertIn("udpsink host=127.0.0.1 port=5002", command[command.index("-artp") + 1])
        self.assertIn("-p", command)  # fixed ports, for a firewall rule
        # No delay unless asked for: each packet goes on the moment it arrives.
        for option in ("-vrtp", "-artp"):
            self.assertTrue(command[command.index(option) + 1].endswith("sync=false"))
        # With a delay, both are paced on one clock. The picture leaves after the delay; the sound
        # early, by what the sound player holds less the picture's way to the screen.
        paced = airplay.uxplay_command("uxplay.exe", "Handstream", "654321", 5000, 5002, delay_ms=100)
        self.assertTrue(paced[paced.index("-vrtp") + 1].endswith("sync=true ts-offset=100000000"))
        self.assertTrue(paced[paced.index("-artp") + 1].endswith("sync=true ts-offset=60000000"))
        later = airplay.uxplay_command("uxplay.exe", "Handstream", "654321", 5000, 5002, delay_ms=350)
        self.assertTrue(later[later.index("-vrtp") + 1].endswith("ts-offset=350000000"))
        self.assertTrue(later[later.index("-artp") + 1].endswith("ts-offset=310000000"))
        self.assertEqual(airplay.sound_offset_ms(10), 0)  # never asked to send sound before it exists


if __name__ == "__main__":
    unittest.main()
