"""The phone connection running in a process of its own."""

import asyncio
import logging
import unittest
from unittest import mock

import psutil

from handstream.backends import remote
from handstream.backends.base import BackendEvents, Button, ClipboardContent, Contact, NotSupported, Phase, Status
from tests import fake_remote

TARGET = "tests.fake_remote:FakeRemotePhone"


class RemoteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.units: list[tuple[bytes, bool]] = []
        self.notices: list[str] = []
        self.phases: list[Phase] = []
        self.resets = 0
        self.info = None
        self.streams: list = []

        def reset(codec: str = "hevc") -> None:
            self.resets += 1
            self.codec = codec

        self.backend = remote.RemoteBackend(
            events=BackendEvents(
                status=lambda s: self.phases.append(s.phase),
                connected=lambda i: setattr(self, "info", i),
                access_unit=lambda d, k: self.units.append((d, k)),
                stream_reset=reset,
                notice=self.notices.append,
                stream_info=self.streams.append,
            ),
            target=TARGET,
        )
        self.task = asyncio.create_task(self.backend.run())
        await self.until(lambda: len(self.units) == fake_remote.UNITS, timeout=20)

    async def asyncTearDown(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def until(self, condition, timeout: float = 10.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while not condition():
            if asyncio.get_running_loop().time() > end:
                self.fail(f"timed out; notices={self.notices[-5:]} phases={self.phases}")
            await asyncio.sleep(0.01)

    def child(self) -> psutil.Process:
        return psutil.Process(self.backend._process.pid)

    async def test_video_arrives_whole_and_in_order(self) -> None:
        self.assertEqual(self.info.name, "Fake")
        self.assertEqual(self.phases, [Phase.STREAMING])
        self.assertEqual(self.resets, 1)
        for i, (data, key) in enumerate(self.units):
            self.assertEqual(data, i.to_bytes(4, "big") * 250)
            self.assertEqual(key, i % 30 == 0)

    async def test_stream_details_come_across(self) -> None:
        from handstream.backends.base import StreamInfo

        await self.until(lambda: self.streams)
        self.assertEqual(self.streams[-1], StreamInfo(1328, 2880, 60.0, 6_000_000))

    async def test_battery_and_sound_come_across_when_asked_for(self) -> None:
        from handstream.backends.base import BatteryLevel

        levels: list = []
        sounds: list = []
        self.backend.events.battery = levels.append
        self.backend.events.sound = lambda pcm, rate: sounds.append((pcm, rate))
        await self.backend.set_battery_reports(True)
        await self.until(lambda: levels)
        self.assertEqual(levels, [BatteryLevel(42, charging=True)])
        await self.backend.set_sound_tap(True)
        await self.until(lambda: len(sounds) == 3)
        self.assertEqual([pcm[0] for pcm, _ in sounds], [0, 1, 2])  # in order
        self.assertEqual({(len(pcm), rate) for pcm, rate in sounds}, {(1920, 48000)})

    async def test_calls_return_results_and_errors(self) -> None:
        image = await self.backend.capture()
        self.assertEqual(len(image), 10_240_000)
        with self.assertRaises(NotSupported) as caught:
            await self.backend.rotate(True)
        self.assertEqual(str(caught.exception), "Rotating needs iOS 27.")
        with self.assertRaises(ValueError):
            await self.backend.keys([4])
        await self.backend.set_clipboard(ClipboardContent(text="abc"))
        await self.backend.button(Button.HOME)
        self.assertEqual(self.notices[-2:], ["clipboard 3", "button home"])

    async def test_input_keeps_its_order(self) -> None:
        sent = [asyncio.ensure_future(self.backend.touch([Contact(0, i / 100, 0.5)])) for i in range(100)]
        await asyncio.gather(*sent)
        touches = [n for n in self.notices if n.startswith("touch")]
        self.assertEqual(touches, [f"touch {i + 1} {i / 100}" for i in range(100)])

    async def test_one_way_messages(self) -> None:
        self.backend.request_keyframe()
        self.backend.allow_developer_image()
        await self.until(lambda: self.notices[-2:] == ["keyframe", "allowed"])

    async def test_logs_and_statistics_come_across(self) -> None:
        with self.assertLogs("handstream.tests.fake_remote", logging.INFO) as logs:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.units.clear()
            self.task = asyncio.create_task(self.backend.run())
            await self.until(lambda: len(self.units) == fake_remote.UNITS, timeout=20)
        self.assertIn("all units sent", logs.output[0])
        await self.until(lambda: self.backend.stats.packets == 1234, timeout=5)

    async def test_stopping_lets_the_phone_be_released_first(self) -> None:
        child = self.child()
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.assertIn("released", self.notices)
        self.assertFalse(child.is_running() and child.status() != psutil.STATUS_ZOMBIE)

    async def test_a_crash_is_recovered(self) -> None:
        first = self.backend._process.pid
        with mock.patch.object(remote, "_RESTART_SECONDS", 0.1), self.assertLogs("handstream", logging.WARNING):
            with self.assertRaises(remote.ConnectionLost):
                await self.backend.touch([Contact(0, -1.0, 0.5)])
            self.units.clear()
            await self.until(lambda: len(self.units) == fake_remote.UNITS, timeout=20)
        self.assertNotEqual(self.backend._process.pid, first)
        self.assertIn(Phase.SEARCHING, self.phases)
        self.assertEqual(self.phases[-1], Phase.STREAMING)
        await self.backend.button(Button.HOME)  # and works again

    async def test_connection_process_exits_when_the_window_goes(self) -> None:
        child = self.child()
        self.backend._connection.close()  # as when the window's process dies
        await asyncio.get_running_loop().run_in_executor(None, child.wait, 10)
        self.assertFalse(child.is_running())

    async def test_options_reach_the_backend_and_survive_a_restart(self) -> None:
        self.assertIn("started with wireless False", self.notices)
        await self.backend.set_wireless(True)
        self.assertIn("wireless True", self.notices)
        with mock.patch.object(remote, "_RESTART_SECONDS", 0.1), self.assertLogs("handstream", logging.WARNING):
            with self.assertRaises(remote.ConnectionLost):
                await self.backend.touch([Contact(0, -1.0, 0.5)])  # crash the connection process
            await self.until(lambda: self.notices.count("started with wireless True") == 1, timeout=20)

    async def test_a_message_that_fails_here_does_not_end_the_connection(self) -> None:
        self.backend.events.notice = lambda text: 1 / 0  # a broken handler on this side
        with self.assertLogs("handstream", logging.ERROR):
            await self.backend.button(Button.HOME)  # makes the phone send a notice
            await asyncio.sleep(0.3)
        self.backend.events.notice = self.notices.append
        await self.backend.button(Button.HOME)
        await self.until(lambda: "button home" in self.notices)
        self.assertEqual(self.resets, 1)  # never restarted

    async def test_calls_fail_cleanly_when_not_connected(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        with self.assertRaises(NotSupported):
            await self.backend.touch([Contact(0, 0.5, 0.5)])


class LoadFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_code_that_cannot_load_is_logged_and_shown_not_restarted_at_once(self) -> None:
        statuses = []
        backend = remote.RemoteBackend(
            events=BackendEvents(status=statuses.append), target="tests.fake_unloadable:Phone"
        )
        # The quick restart after a crash would come within this test; the slow one after a load failure not.
        with mock.patch.object(remote, "_RESTART_SECONDS", 0.05), self.assertLogs("handstream", logging.WARNING) as logs:
            task = asyncio.create_task(backend.run())
            try:
                end = asyncio.get_running_loop().time() + 30
                while not statuses:
                    self.assertLess(asyncio.get_running_loop().time(), end, "no status came")
                    await asyncio.sleep(0.02)
                first = backend._process
                await asyncio.sleep(1.0)
                self.assertIs(backend._process, first)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(statuses, [Status(Phase.FAILED, remote.CANNOT_LOAD_TEXT)])
        self.assertEqual(first.exitcode, remote.CANNOT_LOAD)
        text = "\n".join(logs.output)
        self.assertIn("could not load tests.fake_unloadable:Phone", text)
        self.assertIn("no-such-package-handstream-tests", text)  # the reason itself reaches the log


if __name__ == "__main__":
    unittest.main()


class DrawingTests(unittest.TestCase):
    def test_the_demo_phone_has_fonts_in_its_own_process(self) -> None:
        import multiprocessing

        # In a fresh process, as the connection runs: with no window system, Qt has no fonts unless
        # it is told where they are, and the simulated phone's text came out as empty boxes.
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            self.assertTrue(pool.apply(remote._can_draw_text))
