import random
import unittest

import numpy as np

from handstream.backends.base import ClipboardContent
from handstream.core import keymap, ocr, refine, rtp
from handstream.core.geometry import Viewport, panel_to_upright, upright_to_panel
from handstream.ui.video_view import yuv_matrix


def nal(kind: int, size: int, fill: int = 0xAB) -> bytes:
    return bytes([kind << 1, 1]) + bytes([fill]) * size


class Wire:
    """Packs NAL units into RTP the way a phone does."""

    def __init__(self, sequence: int = 0) -> None:
        self.sequence = sequence

    def packet(self, payload: bytes, marker: bool) -> bytes:
        out = bytes([0x80, (0x80 if marker else 0) | 100]) + self.sequence.to_bytes(2, "big") + bytes(8) + payload
        self.sequence = (self.sequence + 1) & 0xFFFF
        return out

    def unit(self, nals: list[bytes], mtu: int = 100) -> list[bytes]:
        payloads = []
        for n in nals:
            if len(n) <= mtu:
                payloads.append(n)
                continue
            kind, body = rtp.nal_type(n), n[2:]
            parts = [body[i : i + mtu] for i in range(0, len(body), mtu)]
            for i, part in enumerate(parts):
                flags = (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0) | kind
                payloads.append(bytes([(n[0] & 0x81) | (rtp.NAL_FU << 1), n[1], flags]) + part)
        return [self.packet(p, i == len(payloads) - 1) for i, p in enumerate(payloads)]


class RtpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.units: list[tuple[bytes, bool]] = []
        self.requests = 0
        self.receiver = rtp.HevcReceiver(lambda d, k: self.units.append((d, k)), self._request)

    def _request(self) -> None:
        self.requests += 1

    def feed(self, packets: list[bytes]) -> None:
        for p in packets:
            self.receiver.feed(p)

    def test_fragments_are_put_back_together(self) -> None:
        key, delta = nal(19, 950), nal(1, 333)
        wire = Wire()
        self.feed(wire.unit([nal(32, 10), nal(33, 20), nal(34, 5), key]) + wire.unit([delta]))
        self.assertEqual([k for _, k in self.units], [True, False])
        self.assertTrue(self.units[0][0].endswith(b"\x00\x00\x00\x01" + key))
        self.assertEqual(self.units[1][0], b"\x00\x00\x00\x01" + delta)

    def test_apple_trailer_is_removed(self) -> None:
        wire = Wire()
        self.feed(wire.unit([nal(19, 300) + rtp._APPLE_TRAILER]))
        self.assertEqual(self.units[0][0], b"\x00\x00\x00\x01" + nal(19, 300))

    def test_starts_only_at_a_keyframe(self) -> None:
        wire = Wire()
        self.feed(wire.unit([nal(1, 10)]))
        self.assertEqual(self.units, [])
        self.feed(wire.unit([nal(19, 10)]))
        self.assertEqual(len(self.units), 1)

    def test_loss_drops_the_unit_and_holds_until_a_keyframe(self) -> None:
        wire = Wire()
        self.feed(wire.unit([nal(19, 500)]))
        damaged = wire.unit([nal(1, 900)])
        del damaged[3]
        self.feed(damaged)
        for _ in range(20):
            self.feed(wire.unit([nal(1, 50)]))
        self.assertEqual(len(self.units), 1)
        self.assertGreaterEqual(self.requests, 1)
        self.feed(wire.unit([nal(19, 500)]))
        self.feed(wire.unit([nal(1, 50)]))
        self.assertEqual([k for _, k in self.units], [True, True, False])

    def test_reordering_is_repaired(self) -> None:
        wire = Wire(sequence=65530)  # across the sequence wrap, too
        packets = wire.unit([nal(19, 1500)])
        packets[2], packets[4] = packets[4], packets[2]
        self.feed(packets)
        self.assertEqual(len(self.units), 1)
        self.assertEqual(self.requests, 0)

    def test_duplicates_and_rtcp_are_ignored(self) -> None:
        wire = Wire()
        packets = wire.unit([nal(19, 400)])
        self.feed([p for p in packets for _ in range(2)])
        self.feed([rtp.receiver_report(1, 2, 3), b"", b"\x80"])
        self.assertEqual(len(self.units), 1)

    def test_highest_sequence_counts_wraps(self) -> None:
        wire = Wire(sequence=65534)
        self.feed(wire.unit([nal(19, 400)]))
        self.assertEqual(self.receiver.highest_seq >> 16, 1)

    def test_hostile_input_never_raises_or_grows(self) -> None:
        rng = random.Random(1)
        wire = Wire()
        good = wire.unit([nal(19, 3000)])
        for _ in range(30000):
            if rng.random() < 0.5:
                p = bytearray(rng.choice(good))
                for _ in range(rng.randint(1, 6)):
                    p[rng.randrange(len(p))] = rng.randrange(256)
                p = p[: rng.randint(0, len(p))]
            else:
                p = bytes([0x80 | rng.randrange(64), rng.randrange(256)]) + rng.randbytes(rng.randint(0, 60))
            self.receiver.feed(bytes(p))
            self.assertLessEqual(len(self.receiver._pending), 40)

    def test_full_intra_request_layout(self) -> None:
        fir = rtp.full_intra_request(1, 2, 3)
        self.assertEqual(len(fir), 20)
        self.assertEqual((fir[0], fir[1], int.from_bytes(fir[2:4], "big")), (0x84, 206, 4))
        self.assertEqual(int.from_bytes(fir[12:16], "big"), 2)
        self.assertEqual(fir[16], 3)

    def test_rtcp_sizes(self) -> None:
        report = rtp.receiver_report(1, 2, 70000)
        self.assertEqual(len(report), 32 + 12)
        self.assertEqual(int.from_bytes(report[2:4], "big"), 7)
        self.assertEqual(int.from_bytes(report[16:20], "big"), 70000)
        self.assertEqual(len(rtp.picture_loss(1, 2)), 12)


class DecoderTests(unittest.TestCase):
    """Real HEVC from the simulated phone's encoder."""

    def stream(self, count: int) -> list[tuple[bytes, bool]]:
        from PySide6.QtGui import QGuiApplication

        from handstream.backends.simulated import SimulatedPhone

        self.app = QGuiApplication.instance() or QGuiApplication([])
        phone = SimulatedPhone()
        phone.playing = True
        encoder = phone._make_encoder()
        units: list[tuple[bytes, bool]] = []
        receiver = rtp.HevcReceiver(lambda d, k: units.append((d, k)), lambda: None)
        for i in range(count):
            for packet in phone._encode(encoder, i, i == 0):
                receiver.feed(packet)
        return units

    def test_a_burst_is_caught_up_without_dropping_anything(self) -> None:
        import threading

        from handstream.core.decoder import HevcDecoder

        units = self.stream(40)
        frames, errors, done = [], [], threading.Event()

        def shown(frame) -> None:
            frames.append(frame)
            if len(frames) and frame is not None and sum(1 for _ in frames) and decoded[0] >= len(units):
                done.set()

        decoded = [0]
        decoder = HevcDecoder(shown, lambda: errors.append(1))
        original = decoder._new_codec

        class Counting:
            def __init__(self, codec):
                self.codec = codec

            def decode(self, packet):
                out = self.codec.decode(packet)
                decoded[0] += 1
                return out

        decoder._queue.put(("reset", b"", False))
        decoder._new_codec = lambda name="hevc": Counting(original(name))  # type: ignore[method-assign]
        decoder.reset()
        for data, key in units:  # all at once, as after a stall
            decoder.feed(data, key)
        done.wait(20)
        decoder.close()
        self.assertEqual(errors, [])
        self.assertEqual(decoded[0], len(units))
        self.assertLess(len(frames), len(units))  # frames already out of date were not shown
        self.assertGreaterEqual(len(frames), 1)


class GeometryTests(unittest.TestCase):
    def test_rotations_invert(self) -> None:
        for rotation in (0, 90, 180, 270, -90):
            for point in ((0.2, 0.7), (0.0, 0.0), (1.0, 0.3)):
                back = upright_to_panel(*panel_to_upright(*point, rotation), rotation)
                self.assertAlmostEqual(back[0], point[0])
                self.assertAlmostEqual(back[1], point[1])

    def test_clockwise_quarter_turn(self) -> None:
        # Turning the panel clockwise puts its top left corner at the top right.
        self.assertEqual(panel_to_upright(0.0, 0.0, 90), (1.0, 0.0))

    def test_fit_is_centred_and_keeps_shape(self) -> None:
        v = Viewport.fit((1000, 1000), (1179, 2556), 0)
        self.assertAlmostEqual(v.height, 1000)
        self.assertAlmostEqual(v.width / v.height, 1179 / 2556)
        self.assertAlmostEqual(v.x * 2 + v.width, 1000)
        turned = Viewport.fit((1000, 1000), (1179, 2556), 90)
        self.assertAlmostEqual(turned.width, 1000)

    def test_drag_outside_stays_on_the_edge(self) -> None:
        v = Viewport.fit((1000, 1000), (1179, 2556), 0)
        self.assertEqual(v.to_panel(-500, 5000), (0.0, 1.0))


class KeymapTests(unittest.TestCase):
    def test_known_keys(self) -> None:
        for scan, usage in ((0x1E, 0x04), (0x02, 0x1E), (0x0B, 0x27), (0x1C, 0x28), (0x39, 0x2C), (0x2C, 0x1D)):
            self.assertEqual(keymap.hid_usage(scan), usage)

    def test_extended_keys_differ_from_the_keypad(self) -> None:
        self.assertEqual(keymap.hid_usage(0x148), 0x52)  # up arrow
        self.assertEqual(keymap.hid_usage(0x48), 0x60)  # keypad 8

    def test_ctrl_is_command(self) -> None:
        self.assertEqual(keymap.hid_usage(0x1D), keymap.LEFT_GUI)

    def test_usages_fit_the_report(self) -> None:
        for scan in range(0x200):
            usage = keymap.hid_usage(scan)
            self.assertTrue(usage is None or 0 < usage < 240)

    def test_no_two_keys_share_a_usage(self) -> None:
        for table in (keymap._SCAN_TO_HID, keymap._EXTENDED_SCAN_TO_HID):
            self.assertEqual(len(set(table.values())), len(table))


class RefineTests(unittest.TestCase):
    def setUp(self) -> None:
        rng = np.random.default_rng(0)
        self.still = rng.integers(0, 255, (640, 320), np.uint8)
        self.tracker = refine.RefineTracker()
        self.now = 100.0

    def show(self, y: np.ndarray, dt: float = 0.016) -> None:
        self.now += dt
        self.tracker.on_frame(y, self.now)

    def capture(self, during: tuple[np.ndarray, ...] = ()) -> bool:
        self.tracker.capture_started(self.now)
        for y in during:
            self.show(y)
        return self.tracker.capture_finished()

    def test_still_screen_becomes_exact_and_stays(self) -> None:
        self.show(self.still)
        self.assertFalse(self.tracker.wants_capture(self.now))  # not quiet for long enough yet
        self.now += 0.3
        self.assertTrue(self.tracker.wants_capture(self.now))
        self.assertTrue(self.capture())
        self.assertTrue(self.tracker.view().fully_exact)
        self.now += 60
        self.assertFalse(self.tracker.wants_capture(self.now))

    def test_compression_noise_is_not_change(self) -> None:
        self.show(self.still)
        self.capture()
        noise = np.random.default_rng(1).integers(-2, 3, self.still.shape)
        self.show(np.clip(self.still.astype(int) + noise, 0, 255).astype(np.uint8))
        self.assertTrue(self.tracker.view().fully_exact)

    def test_small_change_only_affects_its_neighbourhood(self) -> None:
        self.show(self.still)
        self.capture()
        changed = self.still.copy()
        changed[200:230, 100:130] ^= 0x80
        self.show(changed)
        dirty = self.tracker.view().dirty
        self.assertTrue(dirty[200 // 32, 100 // 32])
        self.assertLess(dirty.mean(), 0.25)
        self.show(self.still)  # and back, like a blinking cursor
        self.assertTrue(self.tracker.view().fully_exact)

    def test_large_change_is_all_video(self) -> None:
        self.show(self.still)
        self.capture()
        self.show(np.roll(self.still, 40, axis=0))
        self.assertTrue(self.tracker.view().dirty.all())

    def test_dimming_counts_as_change(self) -> None:
        flat = np.full((640, 320), 120, np.uint8)
        self.show(flat)
        self.capture()
        self.show(flat - 6)
        self.assertTrue(self.tracker.view().dirty.all())

    def test_movement_during_a_capture_is_not_trusted(self) -> None:
        self.show(self.still)
        moved = self.still.copy()
        moved[0:40, 0:40] ^= 0x80
        self.capture(during=(moved, self.still))  # moved and moved back while the capture was taken
        dirty = self.tracker.view().dirty
        self.assertTrue(dirty[0, 0])
        self.assertFalse(dirty[-1, -1])
        self.now += 2
        self.assertTrue(self.tracker.wants_capture(self.now))
        self.capture()
        self.assertTrue(self.tracker.view().fully_exact)

    def test_size_change_discards_everything(self) -> None:
        self.show(self.still)
        self.capture()
        self.show(self.still[:, :300])
        self.assertIsNone(self.tracker.view().dirty)

    def test_size_change_during_a_capture_makes_it_unusable(self) -> None:
        self.show(self.still)
        self.assertFalse(self.capture(during=(self.still[:, :300],)))

    def test_motion_holds_captures_back(self) -> None:
        for i in range(60):
            self.show(np.roll(self.still, i * 3, axis=0))
            self.assertFalse(self.tracker.wants_capture(self.now))

    def test_blinking_is_captured_seldom(self) -> None:
        self.show(self.still)
        self.capture()
        big = np.zeros((2560, 1184), np.uint8)
        tracker = self.tracker = refine.RefineTracker()
        self.show(big)
        self.capture()
        blink = big.copy()
        blink[100:140, 100:106] = 255
        self.show(blink)
        self.now += 1.0
        self.assertFalse(tracker.wants_capture(self.now))
        self.now += 1.6
        self.assertTrue(tracker.wants_capture(self.now))

    @staticmethod
    def screen(h: int, w: int) -> np.ndarray:
        rng = np.random.default_rng(3)
        base = rng.integers(0, 255, (h // 24 + 1, w // 24 + 1)).astype(np.uint8)
        return np.kron(base, np.ones((24, 24), np.uint8))[:h, :w]  # blocky, like text and icons

    def test_finds_padding_anywhere(self) -> None:
        exact = self.screen(2868, 1320)
        for oy, ox in ((0, 0), (14, 4), (28, 8), (0, 8)):
            video = np.full((2896, 1328), 17, np.uint8)
            video[oy : oy + 2868, ox : ox + 1320] = exact
            rect = refine.picture_rect(video, exact)
            self.assertIsNotNone(rect)
            np.testing.assert_allclose(rect, (ox / 1328, oy / 2896, 1320 / 1328, 2868 / 2896), atol=1e-9)

    def test_finds_stretching(self) -> None:
        exact = self.screen(2556, 1179)
        ys = np.minimum(((np.arange(2560) + 0.5) * 2556 / 2560).astype(int), 2555)
        xs = np.minimum(((np.arange(1184) + 0.5) * 1179 / 1184).astype(int), 1178)
        rect = refine.picture_rect(exact[np.ix_(ys, xs)], exact)
        np.testing.assert_allclose(rect, refine.WHOLE_FRAME, atol=1e-9)

    def test_tolerates_compression_and_brightness(self) -> None:
        exact = self.screen(2868, 1320)
        video = np.full((2896, 1328), 0, np.int16)
        noise = np.random.default_rng(4).integers(-6, 7, (2868, 1320))
        video[14:2882, 4:1324] = exact.astype(np.int16) + noise + 5
        rect = refine.picture_rect(np.clip(video, 0, 255).astype(np.uint8), exact)
        np.testing.assert_allclose(rect, (4 / 1328, 14 / 2896, 1320 / 1328, 2868 / 2896), atol=1e-9)

    def test_blank_screen_is_undecided(self) -> None:
        exact = np.full((2868, 1320), 240, np.uint8)
        self.assertIsNone(refine.picture_rect(np.full((2896, 1328), 240, np.uint8), exact))

    def test_same_size_is_the_whole_frame(self) -> None:
        exact = self.screen(100, 50)
        self.assertEqual(refine.picture_rect(exact, exact), refine.WHOLE_FRAME)


class ColorTests(unittest.TestCase):
    def test_grey_stays_grey_and_white_is_white(self) -> None:
        for matrix in ("601", "709", "2020"):
            m = np.array(yuv_matrix(matrix, full_range=False)).reshape(3, 3)
            white = m @ np.array([(235 - 16) / 255, 0, 0])
            np.testing.assert_allclose(white, 1.0, atol=1e-6)
        m = np.array(yuv_matrix("709", full_range=True)).reshape(3, 3)
        np.testing.assert_allclose(m @ np.array([0.5, 0, 0]), 0.5)

    def test_matches_the_definition(self) -> None:
        rgb = np.array([0.9, 0.3, 0.1])
        y = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        yuv = np.array([y, (rgb[2] - y) / 1.8556, (rgb[0] - y) / 1.5748])
        m = np.array(yuv_matrix("709", full_range=True)).reshape(3, 3)
        np.testing.assert_allclose(m @ yuv, rgb, atol=1e-6)


class SelectionTests(unittest.TestCase):
    WORDS = [
        ocr.Word("one", 0, 0, 30, 10, 0), ocr.Word("two", 40, 0, 30, 10, 0),
        ocr.Word("three", 0, 20, 40, 10, 1), ocr.Word("four", 50, 20, 30, 10, 1),
    ]  # fmt: skip

    def test_reads_like_a_text_cursor(self) -> None:
        self.assertEqual(ocr.to_text(ocr.select(self.WORDS, (45, 5), (10, 25))), "two\nthree")

    def test_direction_does_not_matter(self) -> None:
        self.assertEqual(
            ocr.select(self.WORDS, (45, 5), (60, 25)), ocr.select(self.WORDS, (60, 25), (45, 5))
        )

    def test_nothing_to_select(self) -> None:
        self.assertEqual(ocr.select([], (0, 0), (5, 5)), [])


class ModelTests(unittest.TestCase):
    def test_known_models(self) -> None:
        from handstream.backends.models import marketing_name

        self.assertEqual(marketing_name("iPhone18,2"), "iPhone 17 Pro Max")
        self.assertEqual(marketing_name("iPhone18,4"), "iPhone Air")
        self.assertEqual(marketing_name("iPhone11,2"), "iPhone XS")

    def test_unknown_models_keep_their_code(self) -> None:
        from handstream.backends.models import marketing_name

        self.assertEqual(marketing_name("iPhone99,9"), "iPhone99,9")

    def test_display_entry_fills_in_the_screen(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo
        from handstream.backends.iphone import with_display

        base = PhoneInfo("Phone", "iPhone18,2", "27.2.1", Capability.VIDEO, marketing_name="iPhone 17 Pro Max")
        info = with_display(base, {
            "nativeSize": [1320.0, 2868.0], "physicalSize": [2.87, 6.23],
            "currentMode": {"refreshRate": 120.0, "colorGamut": "displayP3", "size": [1320.0, 2868.0]},
        })  # fmt: skip
        self.assertEqual((info.screen_size, info.refresh_rate, info.color_gamut), ((1320, 2868), 120.0, "displayP3"))
        self.assertEqual(info.physical_size, (2.87, 6.23))
        self.assertEqual(info.marketing_name, "iPhone 17 Pro Max")

    def test_missing_display_details_stay_unknown(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo
        from handstream.backends.iphone import with_display

        info = with_display(PhoneInfo("Phone", "iPhone18,2", "27.2.1", Capability.VIDEO), {"displayId": 1})
        self.assertEqual((info.screen_size, info.refresh_rate, info.color_gamut, info.physical_size), (None, None, "", None))
        zero = with_display(info, {"nativeSize": [0, 0], "currentMode": {"refreshRate": 0.0}})
        self.assertEqual((zero.screen_size, zero.refresh_rate), (None, None))


class PlacementTests(unittest.TestCase):
    def setUp(self) -> None:
        from handstream.core import session

        self.session = session
        self.saved = dict(session._placements)
        session._placements.clear()

    def tearDown(self) -> None:
        self.session._placements.clear()
        self.session._placements.update(self.saved)

    @staticmethod
    def frame(width: int, height: int):
        from handstream.core.decoder import VideoFrame

        y = np.zeros((height, width), np.uint8)
        uv = np.zeros((height // 2, width // 2), np.uint8)
        return VideoFrame(y, uv, uv, "709", True, False, 0.0)

    def test_padding_is_cropped_from_the_screen_size_before_any_capture(self) -> None:
        rect = self.session.placement(self.frame(1328, 2896), (1320, 2868))
        np.testing.assert_allclose(rect, (0, 0, 1320 / 1328, 2868 / 2896))

    def test_without_a_screen_size_the_whole_frame_is_shown(self) -> None:
        self.assertEqual(self.session.placement(self.frame(1328, 2896)), refine.WHOLE_FRAME)

    def test_a_scaled_picture_is_not_cropped(self) -> None:
        # Far larger, or smaller, than the screen: scaled, not padded.
        self.assertEqual(self.session.placement(self.frame(1920, 4160), (1320, 2868)), refine.WHOLE_FRAME)
        self.assertEqual(self.session.placement(self.frame(888, 1920), (1320, 2868)), refine.WHOLE_FRAME)

    def test_a_capture_confirmed_placement_wins(self) -> None:
        self.session._placements[(1328, 2896, 1320, 2868)] = (0.003, 0.005, 0.99, 0.98)
        self.assertEqual(self.session.placement(self.frame(1328, 2896), (1320, 2868)), (0.003, 0.005, 0.99, 0.98))


class DetailsTests(unittest.TestCase):
    def test_everything_the_phone_reported(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo, StreamInfo
        from handstream.ui.main_window import phone_details

        info = PhoneInfo(
            "Phone", "iPhone18,2", "27.2.1", Capability.VIDEO, marketing_name="iPhone 17 Pro Max",
            screen_size=(1320, 2868), refresh_rate=120.0, color_gamut="displayP3", physical_size=(2.87, 6.23),
        )  # fmt: skip
        text = phone_details(info, StreamInfo(1328, 2880, 60.0, 6_000_000), 240.0)
        for part in ("iPhone 17 Pro Max (iPhone18,2)", "iOS 27.2.1", "1320 \u00d7 2868 at 120 Hz", "Display P3",
                     "6.9-inch", "1328 \u00d7 2880 at 60 fps, up to 6.0 Mbps", "240 Hz", "at most 60 fps"):  # fmt: skip
            self.assertIn(part, text)

    def test_little_is_known(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo
        from handstream.ui.main_window import phone_details

        text = phone_details(PhoneInfo("Phone", "iPhone99,9", "28.0", Capability.VIDEO), None, None)
        self.assertEqual(text.splitlines()[:2], ["iPhone99,9", "iOS 28.0"])
        self.assertIn("not started", text)
        self.assertEqual(phone_details(None, None, None), "No phone is connected.")


class ModeTests(unittest.TestCase):
    def test_airplay_password_is_made_once_and_kept(self) -> None:
        import os
        import tempfile

        from PySide6.QtCore import QSettings

        from handstream.backends.remote import AIRPLAY
        from handstream.ui.modes import AIRPLAY_MODE, airplay_password, factories

        with tempfile.TemporaryDirectory() as folder:
            settings = QSettings(os.path.join(folder, "t.ini"), QSettings.Format.IniFormat)
            first = airplay_password(settings)
            self.assertRegex(first, r"^\d{6}$")
            self.assertEqual(airplay_password(settings), first)
            make_backend, make_capturer = factories(AIRPLAY_MODE, settings, False, 20)
            backend = make_backend(None)
            self.assertEqual((backend.target, backend.options), (AIRPLAY, {"password": first, "delay_ms": 0}))
            self.assertIsNone(make_capturer)

    def test_airplay_delay_is_one_of_the_choices(self) -> None:
        import os
        import tempfile

        from PySide6.QtCore import QSettings

        from handstream.ui.modes import AIRPLAY_MODE, airplay_delay, factories

        with tempfile.TemporaryDirectory() as folder:
            settings = QSettings(os.path.join(folder, "t.ini"), QSettings.Format.IniFormat)
            self.assertEqual(airplay_delay(settings), 0)  # no delay unless asked for
            settings.setValue("airplay_delay_ms", 350)
            self.assertEqual(factories(AIRPLAY_MODE, settings, False, 20)[0](None).options["delay_ms"], 350)
            for odd in (123, "soon"):
                settings.setValue("airplay_delay_ms", odd)
                self.assertEqual(airplay_delay(settings), 0)


class AspectTests(unittest.TestCase):
    """Dragging a window edge keeps the picture the phone's shape (a 1:2 phone, 52 x 70 of extras)."""

    def test_sides_set_the_height_and_the_top_and_bottom_set_the_width(self) -> None:
        from handstream.ui.main_window import keep_aspect

        extra, aspect = (52, 70), 0.5
        # right edge dragged to 552: picture 500 wide, so 1000 tall
        self.assertEqual(keep_aspect((0, 0, 552, 600), 2, extra, aspect), (0, 0, 552, 1070))
        # left edge: the right edge stays
        self.assertEqual(keep_aspect((100, 0, 652, 600), 1, extra, aspect), (100, 0, 652, 1070))
        # bottom edge dragged to 870: picture 800 tall, so 400 wide
        self.assertEqual(keep_aspect((0, 0, 999, 870), 6, extra, aspect), (0, 0, 452, 870))
        # top edge: the bottom stays
        self.assertEqual(keep_aspect((0, 70, 999, 940), 3, extra, aspect), (0, 70, 452, 940))

    def test_corners_follow_the_bigger_pull_and_keep_the_opposite_corner(self) -> None:
        from handstream.ui.main_window import keep_aspect

        extra, aspect = (52, 70), 0.5
        # bottom-right pulled mostly sideways: width rules
        self.assertEqual(keep_aspect((0, 0, 552, 500), 8, extra, aspect), (0, 0, 552, 1070))
        # bottom-right pulled mostly down: height rules
        self.assertEqual(keep_aspect((0, 0, 152, 1070), 8, extra, aspect), (0, 0, 552, 1070))
        # top-left: the bottom-right corner stays
        self.assertEqual(keep_aspect((0, 900, 552, 1300), 4, extra, aspect), (0, 230, 552, 1300))


class PrivacyTests(unittest.TestCase):
    def test_clipboard_contents_stay_out_of_messages(self) -> None:
        text = repr(ClipboardContent(text="hunter2", image=b"secret"))
        self.assertNotIn("hunter2", text)
        self.assertNotIn("secret", text)


if __name__ == "__main__":
    unittest.main()
