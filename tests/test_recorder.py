"""Recording: the phone's stream put into an MP4 as it is, with the sound."""

import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

import av
import numpy as np

from handstream.core import session as session_module
from handstream.core.recorder import SOUND_RATE, Recorder, part_path
from handstream.core.session import Session

W, H, FPS = 320, 704, 30


def stream(codec: str = "libx265", seconds: float = 2.0, keyint: int = 30) -> list[tuple[bytes, bool]]:
    """Access units like the phone's: Annex-B, no B-frames, parameter sets with every keyframe."""
    encoder = av.CodecContext.create(codec, "w")
    encoder.width, encoder.height, encoder.pix_fmt = W, H, "yuv420p"
    encoder.time_base, encoder.framerate = Fraction(1, FPS), Fraction(FPS, 1)
    encoder.max_b_frames = 0
    if codec == "libx265":
        encoder.options = {"x265-params": f"log-level=none:repeat-headers=1:keyint={keyint}:bframes=0"}
    else:
        encoder.options = {"x264-params": f"keyint={keyint}:bframes=0", "repeat-headers": "1"}
    units = []
    for i in range(round(FPS * seconds)):
        picture = np.zeros((H, W, 3), np.uint8)
        picture[:, : (i * 5) % W] = (220, 90, 40)
        frame = av.VideoFrame.from_ndarray(picture, format="rgb24").reformat(format="yuv420p")
        frame.pts = i
        units += [(bytes(p), bool(p.is_keyframe)) for p in encoder.encode(frame)]
    units += [(bytes(p), bool(p.is_keyframe)) for p in encoder.encode(None)]
    return units


def tone(seconds: float, rate: int) -> bytes:
    t = np.arange(round(seconds * rate)) / rate
    mono = (np.sin(2 * np.pi * 440 * t) * 6000).astype("<i2")
    return np.stack([mono, mono], 1).tobytes()


def read(path: Path) -> dict:
    with av.open(str(path)) as file:
        video = file.streams.video[0]
        info = {"codec": video.codec_context.name, "size": (video.codec_context.width, video.codec_context.height)}
        info["frames"] = sum(1 for _ in file.decode(video=0))
    with av.open(str(path)) as file:
        info["sound"] = sum(f.samples for f in file.decode(audio=0)) / SOUND_RATE if file.streams.audio else 0.0
        info["duration"] = file.duration / 1e6 if file.duration else 0.0
    return info


class RecorderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "Videos" / "iPhone.mp4"
        self.problems: list[str] = []

    def record(self, units, codec="hevc", rotation=0, sound_rate=SOUND_RATE, sound=True, skip_sound=()) -> Recorder:
        recorder = Recorder(self.path, codec, rotation, self.problems.append)
        chunk = tone(1 / FPS, sound_rate)  # the sound that plays while one picture shows
        for i, (data, key) in enumerate(units):
            when = 100.0 + i / FPS
            recorder.video(data, key, when)
            if sound and not any(a <= when < b for a, b in skip_sound):
                recorder.sound(chunk, sound_rate, when + 1 / FPS)  # it arrives once it has played
        return recorder

    def test_the_stream_goes_in_whole_with_its_sound(self) -> None:
        units = stream()
        paths = self.record(units).close()
        self.assertEqual(paths, [self.path])
        info = read(self.path)
        self.assertEqual(info["codec"], "hevc")
        self.assertEqual(info["size"], (W, H))
        self.assertEqual(info["frames"], len(units))  # the last picture too
        self.assertAlmostEqual(info["sound"], len(units) / FPS, delta=0.1)
        self.assertAlmostEqual(info["duration"], len(units) / FPS, delta=0.1)
        self.assertEqual(self.problems, [])

    def test_h264_from_airplay_and_its_slower_sound(self) -> None:
        units = stream("libx264")
        self.record(units, codec="h264", sound_rate=44_100).close()
        info = read(self.path)
        self.assertEqual(info["codec"], "h264")
        self.assertEqual(info["frames"], len(units))
        self.assertAlmostEqual(info["sound"], len(units) / FPS, delta=0.12)  # made 48 kHz, same length

    def test_it_waits_for_a_picture_that_starts_a_stream(self) -> None:
        units = stream(keyint=20)
        late = units[5:]  # starts in the middle: nothing until the next keyframe
        first_key = next(i for i, (_, key) in enumerate(late) if key)
        self.record(late).close()
        self.assertEqual(read(self.path)["frames"], len(late) - first_key)

    def test_silence_where_the_sound_stopped(self) -> None:
        units = stream(seconds=3.0)
        self.record(units, skip_sound=[(101.0, 102.0)]).close()
        info = read(self.path)
        self.assertAlmostEqual(info["sound"], len(units) / FPS, delta=0.12)  # the gap is filled, not closed up

    def test_a_turned_phone_goes_on_in_a_new_file_shown_upright(self) -> None:
        units = stream(keyint=30)
        split = next(i for i, (_, key) in enumerate(units) if key and i)  # a new stream starts with a keyframe
        recorder = Recorder(self.path, "hevc", 0)
        for i, (data, key) in enumerate(units[:split]):
            recorder.video(data, key, 100 + i / FPS)
        recorder.new_part("hevc", 90)
        for i, (data, key) in enumerate(units[split:]):
            recorder.video(data, key, 101 + i / FPS)
        paths = recorder.close()
        self.assertEqual(paths, [self.path, part_path(self.path, 2)])
        self.assertEqual(part_path(self.path, 2).name, "iPhone (2).mp4")
        self.assertEqual(read(paths[0])["frames"], split)
        self.assertEqual(read(paths[1])["frames"], len(units) - split)
        with av.open(str(paths[1])) as file:
            frame = next(file.decode(video=0))
            self.assertEqual(frame.rotation, -90)  # FFmpeg counts counterclockwise: shown a quarter turn clockwise

    def test_nothing_arrived_means_no_file(self) -> None:
        recorder = Recorder(self.path, "hevc", 0)
        recorder.sound(tone(0.5, SOUND_RATE), SOUND_RATE, 100.0)
        self.assertEqual(recorder.close(), [])
        self.assertFalse(self.path.exists())

    def test_a_problem_is_reported_and_it_stops(self) -> None:
        recorder = Recorder(self.path, "hevc", 0, self.problems.append)
        with self.assertLogs("handstream.core.recorder", "ERROR"):
            recorder.video(b"\x00\x00\x00\x01garbage", True, 100.0)  # not a picture at all
            recorder.video(b"\x00\x00\x00\x01more", False, 100.1)
            recorder.close()
        self.assertEqual(len(self.problems), 1)
        self.assertTrue(self.problems[0].startswith("Recording stopped"))


class RecordingClockTests(unittest.TestCase):
    """What is recorded is timed with the exact clock, so the pictures keep their spacing in the file
    (time.monotonic() moves in 15.6 ms steps on Windows)."""

    def setUp(self) -> None:
        self.session = Session(lambda events: None)  # never started: only what it records is looked at
        self.seen: list[tuple[str, float]] = []
        self.recorder = mock.Mock()
        self.recorder.video.side_effect = lambda data, key, when: self.seen.append(("video", when))
        self.recorder.sound.side_effect = lambda pcm, rate, when: self.seen.append(("sound", when))
        self.addCleanup(setattr, self.session, "_recorder", None)

    @staticmethod
    def wait(seconds: float) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            pass

    def test_pictures_and_sound_are_timed_to_the_millisecond(self) -> None:
        self.session._recorder = self.recorder
        for i in range(12):
            self.session._on_unit(b"unit", i == 0)
            self.wait(0.005)
        gaps = np.diff([when for _, when in self.seen]) * 1000
        self.assertTrue(all(4.5 <= gap < 15 for gap in gaps), f"{gaps.round(2)} ms")  # not 0 or 15.6
        self.session._on_sound(bytes(4 * 480), SOUND_RATE)
        kind, when = self.seen[-1]
        self.assertEqual(kind, "sound")
        self.assertAlmostEqual(when, time.perf_counter(), delta=0.05)  # the same clock as the pictures

    def test_the_video_from_just_before_keeps_its_times(self) -> None:
        self.session.keep_recent_video(True)
        for i in range(3):
            self.session._on_unit(b"unit", i == 0)
            self.wait(0.005)
        kept = [when for _, _, when in self.session._recent]
        with mock.patch.object(session_module, "Recorder", return_value=self.recorder):
            self.session.start_recording(Path(tempfile.gettempdir(), "never written.mp4"))
        self.assertEqual([when for _, when in self.seen], kept)  # measured on the same clock: as they came


if __name__ == "__main__":
    unittest.main()
