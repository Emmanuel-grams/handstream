"""The iPhone backend against stand-ins for the phone's services."""

import asyncio
import contextlib
import logging
import unittest

import numpy as np
from types import SimpleNamespace
from unittest import mock

from pymobiledevice3.exceptions import CoreDeviceError, InvalidServiceError

from handstream.backends import iphone
from handstream.backends.base import (
    StreamInfo,
    BackendEvents,
    Button,
    Capability,
    ClipboardContent,
    Contact,
    NotSupported,
    Phase,
)
from handstream.core import rtp
from tests.test_core import Wire, nal


class FakePhone:
    def __init__(self) -> None:
        self.version = "27.0.1"
        self.developer_mode = True
        self.paired = True
        self.has_image = True
        self.image_installs = 0
        self.revealed = 0
        self.log: list[tuple] = []
        self.network_lookups = 0
        self.usb = True  # the cable is in
        self.wifi_records: list[str] = []  # phones paired for Wi-Fi
        self.wifi_reachable = True
        self.wifi_connects = 0
        self.paired_for_wifi: list[str] = []
        self.start_errors: list[Exception] = []
        self.transports: list["FakeUdp"] = []
        self.tunnel = None
        self.clipboard = None
        self.on_clipboard = None
        self.audio_error = None
        self.played: list[bytes] = []
        self.volume = 9  # of 16
        self.music = False


class FakePlayer:
    def __init__(self):
        self.volume = 1.0

    def push(self, pcm):
        PHONE.played.append(pcm)

    def clear(self):
        PHONE.log.append(("player cleared",))

    def set_volume(self, volume):
        self.volume = max(0.0, min(1.0, volume))


PHONE: FakePhone


class FakeLockdown:
    product_type = "iPhone15,4"
    all_values = {"DeviceName": "Test iPhone"}

    @property
    def product_version(self):
        return PHONE.version

    @property
    def paired(self):
        return PHONE.paired

    async def validate_pairing(self):
        return PHONE.paired

    async def pair(self, timeout=None):
        PHONE.log.append(("pair",))
        while not PHONE.paired:
            await asyncio.sleep(0.01)

    async def get_developer_mode_status(self):
        return PHONE.developer_mode

    async def close(self):
        pass


class FakeRsd:
    service = SimpleNamespace(address=("fd00::1", 1))

    def get_service_port(self, name):
        if not PHONE.has_image:
            raise InvalidServiceError("missing", "SERIAL", "27.0.1")
        return 1


class FakeTunnel:
    def __init__(self, serial=None, provider_factory=None):
        assert provider_factory is not None, "must choose the USB connection itself"
        self.rsd = None
        PHONE.tunnel = self

    async def aopen(self):
        self.rsd = FakeRsd()
        return self.rsd

    async def aclose(self):
        self.rsd = None


class FakeUdp:
    local_ip, port = "fd00::2", 5000

    def __init__(self):
        self.queue = asyncio.Queue()
        self.sent = []
        self.closed = False
        PHONE.transports.append(self)

    async def recv(self, _size):
        return await self.queue.get()

    async def sendto(self, data, ip, port):
        self.sent.append(data)

    def close(self):
        self.closed = True


class Service:
    SERVICE_NAME = "fake"

    def __init__(self, rsd):
        self.rsd = rsd

    async def connect(self):
        PHONE.log.append(("connect", type(self).__name__))

    async def close(self):
        pass

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *_):
        await self.close()


class FakeDisplay(Service):
    async def start_audio_stream(self, **kwargs):
        if PHONE.audio_error:
            raise PHONE.audio_error
        PHONE.log.append(("start audio", kwargs["client_session_id"]))
        return {"connection": {"streamConfig": {"SourcePort": 7001, "LocalSSRC": 33, "RemoteSSRC": 44}}}

    async def start_video_stream(self, **kwargs):
        if PHONE.start_errors:
            raise PHONE.start_errors.pop(0)
        PHONE.log.append(("start video", kwargs["client_session_id"]))
        PHONE.log.append(("start", kwargs["receiver_ip"]))
        PHONE.log.append(("feedback allowed", kwargs.get("allow_rtcp_fb")))
        return {"connection": {"streamConfig": {
            "SourcePort": 7000, "LocalSSRC": 11, "RemoteSSRC": 22,
            "Framerate": 60, "CustomWidth": 1328, "CustomHeight": 2880, "TXMaxBitrate": 6000000,
        }}}  # fmt: skip

    async def stop_media_stream(self, stop_all=True):
        PHONE.log.append(("stop",))


# As an iPhone 17 Pro Max (iOS 27.2.1) reported its built-in display.
PRIMARY_DISPLAY = {
    "displayId": 1, "primary": True, "external": False, "type": {"integrated": {}},
    "currentOrientation": "rot90", "nativeOrientation": "rot0",
    "nativeSize": [1320.0, 2868.0], "physicalSize": [2.86956524848938, 6.234782695770264], "pointScale": 3,
    "currentMode": {"refreshRate": 120.0, "colorGamut": "displayP3", "bitDepth": 8, "size": [1320.0, 2868.0]},
    "backlightState": "activeOn",
}  # fmt: skip


class FakeInfo(Service):
    async def get_display_info(self):
        return {"displays": [PRIMARY_DISPLAY, {"displayId": 3, "external": True, "primary": False}]}

    async def display_info_updates(self):
        await asyncio.Event().wait()
        yield {}


class FakeHid(Service):
    async def touchscreen_service_id(self, _unique):
        return 257

    async def send_multitouch(self, contacts, service_id):
        PHONE.log.append(("touch", [(c.identity, c.x, c.y, c.touching) for c in contacts]))
        await asyncio.sleep(0.01)

    async def create_keyboard_service(self, **_):
        return 9

    async def send_keyboard(self, service_id, usages):
        PHONE.log.append(("keys", tuple(usages)))


class FakeIndigo(Service):
    async def send_button(self, page, code, state):
        PHONE.log.append(("button", code, state))
        if state == 1 and code == 0xEA:
            PHONE.volume = max(0, PHONE.volume - 1)
        elif state == 1 and code == 0xE9:
            PHONE.volume = min(16, PHONE.volume + 1)


class FakeCapture(Service):
    SERVICE_NAME = "com.apple.coredevice.screencaptureservice"

    async def capture_screenshot(self, display):
        PHONE.log.append(("capture", display))
        return {"image": b"png"}


class FakeMonitor:
    def __init__(self, rsd, on_change):
        PHONE.on_clipboard = on_change

    async def start(self):
        pass

    async def stop(self):
        pass

    async def set_text(self, text):
        PHONE.clipboard = text


class FakeAmfi:
    def __init__(self, _lockdown):
        pass

    async def reveal_developer_mode_option_in_ui(self):
        PHONE.revealed += 1


class FakePower(Service):
    @contextlib.asynccontextmanager
    async def create_power_assertion(self, *_):
        yield


async def fake_select_device(udid=None, connection_type=None, **_):
    if connection_type != "USB":
        PHONE.network_lookups += 1
    return SimpleNamespace(serial="SERIAL") if PHONE.usb else None


class FakeWifiRsd(FakeRsd):
    product_type = "iPhone18,2"
    peer_info = {"Properties": {"DeviceName": "Test iPhone"}}

    @property
    def product_version(self):
        return PHONE.version


async def fake_open_wireless_tunnel(record):
    if not PHONE.wifi_reachable:
        raise OSError("not found on the network")
    PHONE.wifi_connects += 1
    tunnel = FakeTunnel(provider_factory=object())
    tunnel.rsd = FakeWifiRsd()
    return tunnel


async def fake_pair_for_wireless(serial):
    if serial in PHONE.wifi_records:
        return False
    PHONE.wifi_records.append(serial)
    PHONE.paired_for_wifi.append(serial)
    return True


async def fake_lockdown(serial=None, connection_type=None, autopair=True, **_):
    if connection_type != "USB":
        PHONE.network_lookups += 1
    assert autopair is False
    return FakeLockdown()


async def fake_mount(_rsd, replace=False):
    PHONE.image_installs += 1
    PHONE.has_image = True


class IPhoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        global PHONE
        PHONE = FakePhone()
        self.phases: list[Phase] = []
        self.details: list[str] = []
        self.units: list[bool] = []
        self.rotations: list[int] = []
        self.notices: list[str] = []
        self.info = None
        self.streams: list = []
        self.copied: list[ClipboardContent] = []
        patches = {
            "usbmux.select_device": fake_select_device,
            "wireless_records": lambda: list(PHONE.wifi_records),
            "open_wireless_tunnel": fake_open_wireless_tunnel,
            "pair_for_wireless": fake_pair_for_wireless,
            "create_using_usbmux": fake_lockdown,
            "userspace_tunnel.UserspaceRsdTunnel": FakeTunnel,
            "userspace_tunnel.UserspaceUdp": FakeUdp,
            "DisplayService": FakeDisplay,
            "DeviceInfoService": FakeInfo,
            "UniversalHIDServiceService": FakeHid,
            "IndigoHIDService": FakeIndigo,
            "ScreenCaptureService": FakeCapture,
            "PasteboardMonitor": FakeMonitor,
            "PowerAssertionService": FakePower,
            "AmfiService": FakeAmfi,
            "WindowsPlayer": FakePlayer,
            "auto_mount_personalized": fake_mount,
            "uses_cryptex_image": lambda _rsd: True,
            "fetch_cryptex_ddi": lambda: PHONE.log.append(("download",)),
            "_TOUCH_SETTLE": 0.02,
            "_KEYBOARD_IDLE_CLOSE": 0.3,
            "_STREAMING_SERVICES": ("a", "b"),
        }
        for name, value in patches.items():
            p = mock.patch(f"handstream.backends.iphone.{name}", value)
            p.start()
            self.addCleanup(p.stop)

        def status(s) -> None:
            self.phases.append(s.phase)
            self.details.append(s.detail)

        self.backend = iphone.IPhoneBackend(
            events=BackendEvents(
                status=status,
                connected=lambda i: setattr(self, "info", i),
                access_unit=lambda d, k: self.units.append(k),
                rotation=self.rotations.append,
                clipboard=self.copied.append,
                notice=self.notices.append,
                stream_info=self.streams.append,
            )
        )
        self.task = None

    async def asyncTearDown(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def start(self) -> None:
        self.task = asyncio.create_task(self.backend.run())

    async def until(self, condition, timeout=4.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while not condition():
            if asyncio.get_running_loop().time() > end:
                self.fail(f"timed out; phases={self.phases} details={self.details} log={PHONE.log[-8:]}")
            await asyncio.sleep(0.01)

    async def stream(self) -> FakeUdp:
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.STREAMING])
        return PHONE.transports[-1]

    async def test_streams_video(self) -> None:
        udp = await self.stream()
        wire = Wire()
        for p in wire.unit([nal(19, 500)]) + wire.unit([nal(1, 50)]):
            udp.queue.put_nowait(p)
        await self.until(lambda: self.units == [True, False])
        self.assertEqual(self.info.os_version, "27.0.1")
        self.assertTrue(self.info.capabilities & Capability.TOUCH)
        self.assertEqual(self.rotations[-1], 90)

    async def test_reports_the_model_and_its_screen(self) -> None:
        await self.stream()
        self.assertEqual(self.info.model, "iPhone15,4")
        self.assertEqual(self.info.marketing_name, "iPhone 15")
        self.assertEqual(self.info.screen_size, (1320, 2868))
        self.assertEqual(self.info.refresh_rate, 120.0)
        self.assertEqual(self.info.color_gamut, "displayP3")
        self.assertAlmostEqual(self.info.diagonal_inches, 6.86, places=2)

    async def test_reports_what_the_stream_was_agreed_at(self) -> None:
        await self.stream()
        self.assertEqual(self.streams[-1], StreamInfo(1328, 2880, 60.0, 6_000_000))

    async def test_only_ever_uses_usb(self) -> None:
        await self.stream()
        self.assertEqual(PHONE.network_lookups, 0)

    async def test_keeps_the_stream_alive(self) -> None:
        udp = await self.stream()
        udp.queue.put_nowait(Wire().unit([nal(19, 50)])[0])
        await self.until(lambda: any(d[1] == 201 for d in udp.sent))
        report = next(d for d in udp.sent if d[1] == 201)
        self.assertEqual(int.from_bytes(report[4:8], "big"), 22)  # ours
        self.assertEqual(int.from_bytes(report[8:12], "big"), 11)  # the phone's

    async def test_loss_asks_for_a_keyframe(self) -> None:
        udp = await self.stream()
        wire = Wire()
        damaged = wire.unit([nal(19, 900)])
        del damaged[2]
        for p in damaged + wire.unit([nal(1, 2000)]) + wire.unit([nal(1, 2000)]):
            udp.queue.put_nowait(p)
        await self.until(lambda: any(d.endswith(rtp.picture_loss(22, 11)) and d[1] == 206 for d in udp.sent))

    async def test_asks_for_keyframes_the_way_the_phone_answers(self) -> None:
        udp = await self.stream()
        self.assertIn(("feedback allowed", True), PHONE.log)
        udp.queue.put_nowait(Wire().unit([nal(19, 50)])[0])
        await self.until(lambda: self.units)
        self.backend.request_keyframe()
        await self.until(lambda: any(d[:2] == bytes([0x84, 206]) for d in udp.sent))

    async def test_restarts_when_the_keyframe_never_comes(self) -> None:
        with mock.patch("handstream.backends.iphone._KEYFRAME_WAIT", 0.3):
            udp = await self.stream()
            wire = Wire()
            udp.queue.put_nowait(wire.unit([nal(19, 50)])[0])
            await self.until(lambda: self.units)

            async def deltas_only() -> None:
                while True:
                    for p in wire.unit([nal(1, 50)]):
                        udp.queue.put_nowait(p)
                    await asyncio.sleep(0.02)

            feeder = asyncio.create_task(deltas_only())
            try:
                self.backend.request_keyframe()  # as the decoder does after an error
                await self.until(lambda: len(PHONE.transports) >= 2)
            finally:
                feeder.cancel()

    async def test_sound_streams_alongside_the_picture(self) -> None:
        await self.stream()
        audio_session = next(e[1] for e in PHONE.log if e[0] == "start audio")
        video_session = next(e[1] for e in PHONE.log if e[0] == "start video")
        self.assertEqual(audio_session, video_session)  # paired, as the phone expects
        self.assertLess(PHONE.log.index(("start audio", audio_session)), PHONE.log.index(("start video", video_session)))
        sound = PHONE.transports[0]  # the sound's receiver is opened first
        await self.until(lambda: any(d[1] == 201 and d[4:8] == (44).to_bytes(4, "big") for d in sound.sent))
        silent = bytes([0x80, 101]) + (1).to_bytes(2, "big") + bytes(8) + bytes.fromhex("00683400")
        sound.queue.put_nowait(silent)
        await self.until(lambda: PHONE.played)
        self.assertEqual(len(PHONE.played[0]), 1920)  # 10 ms of silence keeps time
        await self.backend.set_audio(False)
        count = len(PHONE.played)
        sound.queue.put_nowait(silent)
        await asyncio.sleep(0.1)
        self.assertEqual(len(PHONE.played), count)

    async def test_sound_stream_is_restarted_when_it_stops(self) -> None:
        with mock.patch("handstream.backends.iphone._AUDIO_SILENCE_SECONDS", 0.3), mock.patch(
            "handstream.backends.iphone._AUDIO_RETRY_SECONDS", 0.05
        ):
            await self.stream()
            first = sum(1 for e in PHONE.log if e[0] == "start audio")
            await self.until(lambda: sum(1 for e in PHONE.log if e[0] == "start audio") > first, timeout=3)
            audio_sessions = {e[1] for e in PHONE.log if e[0] == "start audio"}
            video_sessions = {e[1] for e in PHONE.log if e[0] == "start video"}
            self.assertEqual(audio_sessions, video_sessions)  # still paired with the picture
            self.assertEqual(sum(1 for e in PHONE.log if e[0] == "start video"), 1)  # the picture went on

    async def test_never_touches_the_phones_volume_by_itself(self) -> None:
        await self.stream()
        await self.until(lambda: PHONE.transports and self.backend._stream and self.backend._stream.audio)
        await self.backend.set_audio(False)
        await self.backend.set_audio(True)
        await asyncio.sleep(1.0)
        self.assertEqual([e for e in PHONE.log if e[0] == "button"], [])
        await self.backend.button(Button.VOLUME_DOWN)  # only when asked
        await self.until(lambda: ("button", 0xEA, 1) in PHONE.log)

    # ---- Wi-Fi ----

    async def test_wifi_off_never_looks_on_the_network(self) -> None:
        PHONE.usb = False
        PHONE.wifi_records = ["SERIAL"]
        self.start()
        await asyncio.sleep(1.5)
        self.assertEqual(PHONE.wifi_connects, 0)
        self.assertEqual(self.phases[-1], Phase.SEARCHING)

    async def test_wifi_connects_when_the_cable_is_out(self) -> None:
        PHONE.usb = False
        PHONE.wifi_records = ["SERIAL"]
        self.backend.wireless = True
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.STREAMING])
        self.assertTrue(self.info.over_wifi)
        self.assertEqual(self.info.marketing_name, "iPhone 17 Pro Max")
        self.assertIn("Connected to Test iPhone over Wi-Fi.", self.notices)

    async def test_without_a_wifi_pairing_it_waits_for_the_cable(self) -> None:
        PHONE.usb = False
        self.backend.wireless = True
        self.start()
        await asyncio.sleep(1.5)
        self.assertEqual(PHONE.wifi_connects, 0)
        self.assertEqual(self.phases[-1], Phase.SEARCHING)

    async def test_unreachable_over_wifi_keeps_looking(self) -> None:
        PHONE.usb = False
        PHONE.wifi_records = ["SERIAL"]
        PHONE.wifi_reachable = False
        self.backend.wireless = True
        self.start()
        await asyncio.sleep(2.5)
        self.assertEqual(self.phases[-1], Phase.SEARCHING)
        self.assertTrue(any("Wi-Fi" in d for d in self.details))
        PHONE.wifi_reachable = True
        await self.until(lambda: self.phases[-1:] == [Phase.STREAMING], timeout=8)

    async def test_plugging_in_moves_from_wifi_to_the_cable(self) -> None:
        PHONE.usb = False
        PHONE.wifi_records = ["SERIAL"]
        self.backend.wireless = True
        self.start()
        await self.until(lambda: self.info is not None and self.info.over_wifi)
        PHONE.usb = True
        await self.until(lambda: self.info is not None and not self.info.over_wifi, timeout=10)
        self.assertEqual(self.phases[-1], Phase.STREAMING)

    async def test_switching_wifi_off_leaves_wifi(self) -> None:
        PHONE.usb = False
        PHONE.wifi_records = ["SERIAL"]
        self.backend.wireless = True
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.STREAMING])
        await self.backend.set_wireless(False)
        await self.until(lambda: self.phases[-1] is Phase.SEARCHING, timeout=6)
        connects = PHONE.wifi_connects
        await asyncio.sleep(1.5)
        self.assertEqual(PHONE.wifi_connects, connects)

    async def test_turning_wifi_on_pairs_over_the_cable_once(self) -> None:
        await self.stream()
        self.assertEqual(PHONE.paired_for_wifi, [])
        await self.backend.set_wireless(True)
        await self.until(lambda: PHONE.paired_for_wifi == ["SERIAL"])
        self.assertIn("Wi-Fi is set up. You can unplug the iPhone and keep mirroring.", self.notices)
        await self.backend.set_wireless(False)
        await self.backend.set_wireless(True)
        await asyncio.sleep(0.2)
        self.assertEqual(PHONE.paired_for_wifi, ["SERIAL"])  # already paired

    async def test_capture_connection_uses_wifi_too(self) -> None:
        PHONE.usb = False
        PHONE.wifi_records = ["SERIAL"]
        capturer = iphone.IPhoneCapture(wireless=True)
        task = asyncio.create_task(capturer.run())
        try:
            await self.until(lambda: capturer._rsd is not None, timeout=5)
            self.assertEqual(await capturer.capture(), b"png")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_picture_works_without_sound(self) -> None:
        PHONE.audio_error = OSError("no audio")
        udp = await self.stream()
        udp.queue.put_nowait(Wire().unit([nal(19, 50)])[0])
        await self.until(lambda: self.units)

    async def test_stops_the_stream_on_exit(self) -> None:
        udp = await self.stream()
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.assertIn(("stop",), PHONE.log)
        self.assertTrue(udp.closed)
        self.assertEqual(self.phases[-1], Phase.CLOSED)

    async def test_unplugging_reconnects(self) -> None:
        await self.stream()
        PHONE.tunnel.rsd = None
        await self.until(lambda: Phase.SEARCHING in self.phases)
        await self.until(lambda: self.phases[-1] is Phase.STREAMING, 6)

    async def test_stall_restarts_the_stream(self) -> None:
        with mock.patch("handstream.backends.iphone._STALL_SECONDS", 0.3):
            await self.stream()
            await self.until(lambda: len(PHONE.transports) >= 2)

    async def test_camera_in_use_waits(self) -> None:
        PHONE.start_errors = [CoreDeviceError("busy", code=9022)]
        self.start()
        await self.until(lambda: Phase.BLOCKED in self.phases)
        await self.until(lambda: self.phases[-1] is Phase.STREAMING, 5)

    async def test_input_arrives_in_order(self) -> None:
        await self.stream()
        await self.backend.touch([Contact(0, 0.5, 0.25)])
        await self.backend.touch([Contact(0, 0.5, 0.25, touching=False)])
        await self.backend.keys([0x04])
        await self.backend.keys([])
        await self.backend.button(Button.HOME)
        await self.until(lambda: ("button", 0x40, 2) in PHONE.log)
        kinds = [e[0] for e in PHONE.log if e[0] in ("touch", "keys", "button")]
        self.assertEqual(kinds, ["touch", "touch", "keys", "keys", "button", "button"])
        touches = [e[1] for e in PHONE.log if e[0] == "touch"]
        self.assertEqual(touches[0], [(0, 32768, 16384, True)])
        self.assertEqual(touches[1], [(0, 32768, 16384, False)])

    async def test_queued_moves_collapse_but_lifts_never_do(self) -> None:
        await self.stream()
        for i in range(200):
            await self.backend.touch([Contact(0, i / 200, 0.5)])
        await self.backend.touch([Contact(0, 0.995, 0.5, touching=False)])
        await self.backend.touch([Contact(0, 0.1, 0.5)])
        await self.backend.touch([Contact(0, 0.1, 0.5, touching=False)])
        await self.until(lambda: sum(not e[1][0][3] for e in PHONE.log if e[0] == "touch") == 2)
        touches = [e[1][0] for e in PHONE.log if e[0] == "touch"]
        self.assertLess(len(touches), 20)
        self.assertEqual([t[3] for t in touches[-3:]], [False, True, False])
        self.assertEqual(touches[-4][1], round(199 / 200 * 65535))  # the final position was kept

    async def test_idle_keyboard_gives_back_the_on_screen_one(self) -> None:
        await self.stream()
        await self.backend.keys([4])
        await self.backend.keys([])
        await self.until(lambda: ("keys", ()) in PHONE.log)
        connects = PHONE.log.count(("connect", "FakeHid"))
        await asyncio.sleep(0.5)
        await self.backend.keys([5])
        await self.until(lambda: ("keys", (5,)) in PHONE.log)
        self.assertEqual(PHONE.log.count(("connect", "FakeHid")), connects + 1)

    async def test_clipboard_both_ways(self) -> None:
        await self.stream()
        await self.until(lambda: PHONE.on_clipboard is not None)
        PHONE.on_clipboard(SimpleNamespace(text="hello", image=None))
        self.assertEqual(self.copied[0].text, "hello")
        await self.backend.set_clipboard(ClipboardContent(text="from pc"))
        self.assertEqual(PHONE.clipboard, "from pc")

    async def test_exact_capture(self) -> None:
        await self.stream()
        self.assertEqual(await self.backend.capture(), b"png")
        self.assertEqual(await self.backend.capture(), b"png")
        # A fresh connection for each: a reused one slowed to a sixth of the speed on a real phone.
        self.assertEqual(PHONE.log.count(("connect", "FakeCapture")), 2)

    async def test_capture_process_waits_for_setup_then_captures(self) -> None:
        PHONE.has_image = False
        capturer = iphone.IPhoneCapture()
        task = asyncio.create_task(capturer.run())
        try:
            await asyncio.sleep(0.3)
            with self.assertRaises(NotSupported):
                await capturer.capture()
            PHONE.has_image = True  # the main connection finished setting the phone up
            await self.until(lambda: capturer._rsd is not None, timeout=5)
            self.assertEqual(await capturer.capture(), b"png")
            with mock.patch("handstream.core.exact.prepare", return_value=np.zeros((4, 2, 4), np.uint8)) as prep:
                png, rgba, width, height = await capturer.capture_prepared(None, True, 0)
            self.assertEqual((png, len(rgba), width, height), (b"png", 32, 2, 4))
            prep.assert_called_once_with(b"png", None, True, 0)
            self.assertEqual(PHONE.network_lookups, 0)
            PHONE.tunnel.rsd = None  # unplugged
            await self.until(lambda: capturer._rsd is None)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_trust_is_asked_for(self) -> None:
        PHONE.paired = False
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.NEEDS_TRUST])
        PHONE.paired = True
        await self.until(lambda: self.phases[-1] is Phase.STREAMING)

    async def test_developer_mode_is_only_revealed_when_asked(self) -> None:
        PHONE.developer_mode = False
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.NEEDS_DEVELOPER_MODE])
        await asyncio.sleep(1.3)
        self.assertEqual(PHONE.revealed, 0)
        await self.backend.reveal_developer_mode()
        await self.until(lambda: PHONE.revealed == 1)

    async def test_nothing_is_downloaded_or_installed_without_consent(self) -> None:
        PHONE.has_image = False
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.NEEDS_DEVELOPER_IMAGE])
        await asyncio.sleep(1.8)
        self.assertEqual(PHONE.image_installs, 0)
        self.assertNotIn(("download",), PHONE.log)
        self.backend.allow_developer_image()
        await self.until(lambda: self.phases[-1] is Phase.STREAMING)
        self.assertEqual(PHONE.image_installs, 1)

    async def test_older_ios_shows_stills_and_refuses_touch(self) -> None:
        PHONE.version = "26.4"
        self.start()
        await self.until(lambda: self.phases[-1:] == [Phase.STREAMING])
        self.assertFalse(self.info.capabilities & Capability.VIDEO)
        self.assertTrue(self.info.capabilities & Capability.LOSSLESS)
        with self.assertRaises(NotSupported):
            await self.backend.touch([Contact(0, 0.5, 0.5)])

    async def test_too_old_is_explained(self) -> None:
        PHONE.version = "16.7"
        self.start()
        await self.until(lambda: Phase.FAILED in self.phases)
        self.assertIn("17.4", self.details[-1])

    async def test_keystrokes_and_clipboard_are_never_logged(self) -> None:
        with self.assertLogs("handstream", logging.DEBUG) as logs:
            logging.getLogger("handstream").debug("start")
            await self.stream()
            with mock.patch.object(FakeHid, "send_keyboard", side_effect=OSError("gone")):
                await self.backend.keys([0x17, 0x2A])
                await self.until(lambda: any("input failed" in r.getMessage() for r in logs.records))
            await self.until(lambda: PHONE.on_clipboard is not None)
            PHONE.on_clipboard(SimpleNamespace(text="hunter2", image=None))
            await self.backend.set_clipboard(ClipboardContent(text="hunter3"))
        text = "\n".join(logs.output)
        self.assertNotIn("hunter", text)
        self.assertNotIn("23, 42", text)


if __name__ == "__main__":
    unittest.main()
