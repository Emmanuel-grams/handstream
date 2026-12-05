"""The extras: each off until turned on (except telling about a new version), and each doing its job in
the real window, against the simulated iPhone."""

import ctypes
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock

import av
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest

from handstream.backends.base import BatteryLevel, Capability, Phase
from handstream.backends import simulated
from handstream.core import hotkey
from handstream.core.session import Session
from handstream import __version__
from handstream.core import updates
from handstream.core.updates import UpdateChecker, UpdateDownloader
from handstream.ui import main_window, preferences, theme
from handstream.ui.preferences import (
    BATTERY,
    EXTRAS,
    FOLLOW_WINDOWS,
    HOTKEY,
    RECORDING,
    SCREENSHOT_TO_CLIPBOARD,
    SHOW_TAPS,
    UPDATES,
    extra,
)
from tests.test_app import APP, PrivateClipboard

MainWindow = main_window.MainWindow


def luminance(colour: str) -> float:
    from PySide6.QtGui import QColor

    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    q = QColor(colour)
    return 0.2126 * channel(q.redF()) + 0.7152 * channel(q.greenF()) + 0.0722 * channel(q.blueF())


def contrast_ratio(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class ExtrasTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.settings = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.Format.IniFormat)
        self.clipboard = PrivateClipboard()
        self.asked: list[str] = []
        self.answers: list[Optional[str]] = []
        self.window: Optional[MainWindow] = None
        self.downloads: list[str] = []
        self.download_problem: Optional[Exception] = None
        self.go_on = threading.Event()  # the download waits halfway for this
        self.installers: list[tuple[str, bool]] = []

    def tearDown(self) -> None:
        if self.window is not None:
            self.window.close()
            self.pump(0.05)
        theme.choose(False)  # Qt's own colours back to dark for the next test

    # ---- helpers ----

    def ask_github(self) -> str:
        self.asked.append("asked")
        answer = self.answers.pop(0) if self.answers else "0.0.1"
        if answer is None:
            raise OSError("no network")
        return answer

    def find_installer(self, version: str) -> updates.Installer:
        return updates.Installer(version, updates.installer_url(version), 1000, "0" * 64)

    def download(self, installer, folder, progress, cancelled) -> Path:  # type: ignore[no-untyped-def]
        """GitHub's installer, as far as the window can tell."""
        self.downloads.append(installer.version)
        progress(500, 1000)
        self.go_on.wait(5)
        if self.download_problem is not None:
            raise self.download_problem
        progress(1000, 1000)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / updates.installer_name(installer.version)
        path.write_bytes(b"MZ")
        return path

    def make_window(self) -> MainWindow:
        self.session = Session(lambda events: simulated.SimulatedPhone(events=events))
        downloader = UpdateDownloader(self.find_installer, self.download, Path(self.folder.name) / "updates")
        self.window = MainWindow(
            self.session, self.settings, self.clipboard, update_checker=UpdateChecker(self.ask_github), update_downloader=downloader
        )
        self.window._run_installer = lambda path, in_tray: self.installers.append((path.name, in_tray))
        self.view = self.window.view
        return self.window

    def open(self, **extras: bool) -> MainWindow:
        for key, on in extras.items():
            self.settings.setValue(key, on)
        self.make_window()
        self.window.show()
        self.session.start()
        self.view = self.window.view
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.until(lambda: self.view.viewport() is not None, what="the first picture")
        self.phone = self.session._backend
        return self.window

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.003)

    def until(self, condition, timeout: float = 8.0, what: str = "") -> None:
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > end:
                self.fail(f"timed out waiting for {what or condition}")
            APP.processEvents()
            time.sleep(0.003)

    def folders(self) -> mock.Mock:
        """Pictures and Videos in the test's own folder."""
        paths = mock.Mock()
        paths.writableLocation.return_value = self.folder.name
        return paths

    def centre(self) -> QPoint:
        view = self.view.viewport()
        ratio = self.view.devicePixelRatio()
        return QPoint(round((view.x + view.width / 2) / ratio), round((view.y + view.height / 2) / ratio))

    # ---- off until turned on ----

    def test_all_off_until_turned_on_except_new_versions(self) -> None:
        for key, default in EXTRAS.items():
            self.assertEqual(extra(self.settings, key), key == UPDATES, key)
            self.assertEqual(default, key == UPDATES, key)
        window = self.open()
        self.assertTrue(window._record_button.isHidden())
        self.assertFalse(self.view.show_taps)
        self.assertTrue(window._battery_text.isHidden())
        self.assertIsNone(window._hotkey)
        self.assertEqual(window._theme, theme.DARK)
        self.assertFalse(self.phone.battery_reports)
        self.assertFalse(self.session._keep_recent)
        # Run from its source code, it doesn't ask GitHub by itself: only an installed copy does.
        self.pump(0.3)
        self.assertEqual(self.asked, [])
        window.show_settings()
        dialog = window._settings_dialog
        for key, box in dialog.extra_boxes.items():
            self.assertEqual(box.isChecked(), key == UPDATES, key)
        dialog.close()

    def test_the_settings_turn_them_on_and_off_at_once(self) -> None:
        window = self.open()
        window.show_settings()
        boxes = window._settings_dialog.extra_boxes
        boxes[SHOW_TAPS].setChecked(True)
        boxes[RECORDING].setChecked(True)
        boxes[BATTERY].setChecked(True)
        self.assertTrue(self.view.show_taps)
        self.assertFalse(window._record_button.isHidden())
        self.until(lambda: window._battery_text.text() == "76%", what="the battery")
        self.assertTrue(self.settings.value(SHOW_TAPS, False, bool))  # kept for next time
        for key in (SHOW_TAPS, RECORDING, BATTERY):
            boxes[key].setChecked(False)
        self.assertFalse(self.view.show_taps)
        self.assertTrue(window._record_button.isHidden())
        self.assertTrue(window._battery_text.isHidden())
        self.until(lambda: not self.phone.battery_reports, what="the phone told to stop")
        window._settings_dialog.close()

    # ---- screenshots ----

    def test_screenshots_go_to_the_clipboard_and_the_message_opens_the_folder(self) -> None:
        window = self.open()
        with mock.patch.object(main_window, "QStandardPaths", self.folders()), mock.patch.object(
            main_window, "show_in_folder"
        ) as opened:
            window._save_screenshot()  # off: saved only, and the message is only a message
            self.until(lambda: self.view._toast.startswith("Saved"), what="saved")
            self.assertIsNone(self.view._toast_action)
            self.assertFalse(self.clipboard.mimeData().hasImage())

            self.settings.setValue(SCREENSHOT_TO_CLIPBOARD, True)
            window._save_screenshot()
            self.until(lambda: "copied" in self.view._toast, what="copied")
            self.assertFalse(self.clipboard.image().isNull())
            shots = sorted(Path(self.folder.name, "Handstream").glob("*.png"))
            self.assertTrue(shots)
            self.assertEqual(self.clipboard.image().size(), self.phone._draw().size())
            self.view.repaint()
            box = self.view._toast_box
            QTest.mouseClick(self.view, Qt.MouseButton.LeftButton, pos=box.center().toPoint())
            opened.assert_called_once()
            self.assertIn(opened.call_args.args[0], shots)
            self.assertEqual(self.view._toast, "")  # a click takes the message away
        self.assertEqual(self.phone.touches, [])  # and is not a tap on the phone

    # ---- show taps ----

    def test_taps_show_where_the_phone_is_touched_and_fade(self) -> None:
        self.open(**{SHOW_TAPS: True})
        self.view._toast = ""
        point = self.centre()
        QTest.mousePress(self.view, Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(len(self.view._taps), 1)
        x, y, lifted = next(iter(self.view._taps.values()))
        self.assertIsNone(lifted)
        shown = self.view.viewport().from_panel(x, y)
        ratio = self.view.devicePixelRatio()
        self.assertAlmostEqual(shown[0] / ratio, point.x(), delta=1.5)
        self.assertAlmostEqual(shown[1] / ratio, point.y(), delta=1.5)
        self.view.repaint()  # drawn without trouble
        QTest.mouseRelease(self.view, Qt.MouseButton.LeftButton, pos=point)
        self.assertIsNotNone(next(iter(self.view._taps.values()))[2])
        self.until(lambda: not self.view._taps, timeout=2, what="the tap to fade")
        self.until(lambda: self.phone.touches and not self.phone.touches[-1].touching)  # the phone got it all

    # ---- battery ----

    def test_battery_shows_and_warns_once_when_low(self) -> None:
        window = self.open(**{BATTERY: True})
        self.until(lambda: window._battery_text.text() == "76%", what="the battery")
        self.assertFalse(window._battery_text.isHidden())
        self.assertIn("76%", window._battery_text.toolTip())
        self.view._toast = ""
        self.phone.set_battery(BatteryLevel(18))
        self.until(lambda: window._battery_text.text() == "18%")
        self.assertEqual(window._battery_text.objectName(), "low")
        self.assertIn("18%", self.view._toast)
        self.view._toast = ""
        self.phone.set_battery(BatteryLevel(17))
        self.pump(0.1)
        self.assertEqual(self.view._toast, "")  # once, not at every percent
        self.phone.set_battery(BatteryLevel(17, charging=True))
        self.pump(0.1)
        self.assertEqual(window._battery_text.objectName(), "muted")  # charging is not low
        self.assertIn("charging", window._battery_text.toolTip())
        self.phone.set_battery(BatteryLevel(16))
        self.pump(0.1)
        self.assertIn("16%", self.view._toast)  # unplugged too soon: it says so again

    def test_battery_glyphs_exist_in_the_icon_font(self) -> None:
        from PySide6.QtGui import QFont, QFontMetrics

        metrics = QFontMetrics(QFont(main_window.icon_font()))
        for percent in range(0, 101, 5):
            for charging in (False, True):
                glyph = main_window.battery_glyph(BatteryLevel(percent, charging))
                self.assertTrue(metrics.inFontUcs4(glyph), f"{percent}% charging={charging}: {glyph:#x}")

    # ---- the shortcut from any app ----

    def test_shortcut_brings_the_window_and_says_when_it_is_taken(self) -> None:
        window = self.open()
        thread = ctypes.windll.kernel32.GetCurrentThreadId()
        blocker = hotkey.GlobalHotkey()  # another app holding the same keys
        if not blocker.register():
            self.skipTest("another app on this PC holds Ctrl+Alt+H")
        try:
            window.show_settings()
            dialog = window._settings_dialog
            dialog.extra_boxes[HOTKEY].setChecked(True)
            self.assertIn("Another app", dialog.extra_notes[HOTKEY].text())
            self.assertFalse(window._hotkey.registered)
        finally:
            blocker.unregister()
        dialog.extra_boxes[HOTKEY].setChecked(False)
        dialog.extra_boxes[HOTKEY].setChecked(True)  # let go of by the other app: it works now
        self.assertTrue(window._hotkey.registered)
        self.assertEqual(dialog.extra_notes[HOTKEY].text(), next(about for key, _, about in preferences._EXTRAS_SHOWN if key == HOTKEY))
        dialog.close()
        window.showMinimized()
        self.until(window.isMinimized)
        ctypes.windll.user32.PostThreadMessageW(thread, hotkey.WM_HOTKEY, hotkey._ID, 0)
        self.until(lambda: not window.isMinimized() and window.isVisible(), what="the window back")
        window._apply_extra(HOTKEY, False)
        self.assertFalse(window._hotkey.registered)

    # ---- recording ----

    def test_recording_saves_the_stream_and_sound_and_goes_on_when_turned(self) -> None:
        window = self.open(**{RECORDING: True})
        self.assertFalse(window._record_button.isHidden())
        self.phone.playing = True  # the demo moves, and plays a tone
        with mock.patch.object(main_window, "QStandardPaths", self.folders()), mock.patch.object(
            main_window, "show_in_folder"
        ) as opened:
            window._on_shortcut(Qt.Key.Key_V)
            self.assertTrue(self.session.recording)
            self.assertTrue(window._record_button.isChecked())
            self.until(lambda: self.view._recording.startswith("0:0"), what="the time shown")
            self.pump(1.2)
            self.session.rotate(True)
            self.until(lambda: self.session.rotation == 90)
            self.pump(1.2)
            window._on_shortcut(Qt.Key.Key_V)
            self.until(lambda: "Saved to Videos" in self.view._toast, timeout=15, what="saved")
            self.assertFalse(window._record_button.isChecked())
            self.assertEqual(self.view._recording, "")
            self.assertIn("and 1 more", self.view._toast)
            self.view.repaint()
            QTest.mouseClick(self.view, Qt.MouseButton.LeftButton, pos=self.view._toast_box.center().toPoint())
            opened.assert_called_once()
        files = sorted(Path(self.folder.name, "Handstream").glob("*.mp4"))
        self.assertEqual(len(files), 2)
        self.assertTrue(any(f.stem.endswith("(2)") for f in files))
        for path in files:
            with av.open(str(path)) as file:
                video = file.streams.video[0]
                self.assertEqual((video.codec_context.width, video.codec_context.height), (simulated.CODED_WIDTH, simulated.CODED_HEIGHT))
                self.assertGreater(sum(1 for _ in file.decode(video=0)), 5)
            with av.open(str(path)) as file:
                self.assertTrue(file.streams.audio, "no sound track")
                self.assertGreater(sum(f.samples for f in file.decode(audio=0)), 48000 * 0.5)

    def test_recording_stops_with_the_stream(self) -> None:
        window = self.open(**{RECORDING: True})
        with mock.patch.object(main_window, "QStandardPaths", self.folders()):
            window._toggle_recording()
            self.pump(0.6)
            self.session.stop()
            self.until(lambda: not self.session.recording)
            self.until(lambda: list(Path(self.folder.name, "Handstream").glob("*.mp4")), what="the file")

    def test_no_record_button_without_live_video(self) -> None:
        window = self.open(**{RECORDING: True})
        with mock.patch.object(type(self.session), "capabilities", Capability.LOSSLESS):
            window._update_record_button()
            self.assertTrue(window._record_button.isHidden())
            window._toggle_recording()
            self.assertFalse(self.session.recording)

    # ---- light, dark and high contrast ----

    def test_follows_windows_light_dark_and_high_contrast(self) -> None:
        window = self.open()
        with mock.patch.object(theme, "high_contrast_on", return_value=False), mock.patch.object(
            theme, "apps_use_light_theme", return_value=True
        ):
            self.assertEqual(window._theme, theme.DARK)  # off: dark, whatever Windows does
            self.settings.setValue(FOLLOW_WINDOWS, True)
            window._apply_extra(FOLLOW_WINDOWS, True)
            self.assertEqual(window._theme, theme.LIGHT)
            self.assertIn(theme.LIGHT.window, window.styleSheet())
            self.assertEqual(main_window.Glyph.REST, theme.LIGHT.icon)
            self.assertEqual(self.view.background(), theme.LIGHT.video_background)
            self.assertEqual(APP.styleHints().colorScheme(), Qt.ColorScheme.Light)
        with mock.patch.object(theme, "high_contrast_on", return_value=True):
            window._follow_windows()  # Windows said its colours changed
            self.assertEqual(window._theme.name, theme.CONTRAST_NAME)
        self.settings.setValue(FOLLOW_WINDOWS, False)
        window._apply_extra(FOLLOW_WINDOWS, False)
        self.assertEqual(window._theme, theme.DARK)
        self.assertEqual(APP.styleHints().colorScheme(), Qt.ColorScheme.Dark)

    def test_the_light_colours_can_be_read(self) -> None:
        t = theme.LIGHT
        for fore, back in ((t.text, t.window), (t.text2, t.window), (t.muted, t.panel), (t.icon, t.panel),
                           (t.icon_on, t.panel), (t.link, t.panel), (t.accent_text, t.accent), (t.record, t.panel),
                           (t.exact[0], t.exact[1]), (t.partly[0], t.partly[1]), (t.live[0], t.live[1])):
            self.assertGreaterEqual(contrast_ratio(fore, back), 4.5, f"{fore} on {back}")

    # ---- a new version ----

    def test_check_now_says_what_it_found(self) -> None:
        window = self.open()
        window.show_settings()
        dialog = window._settings_dialog
        self.answers = ["0.0.1", None, "99.0.0"]
        dialog.check_button.click()
        self.until(lambda: "newest version" in dialog.update_status.text(), what="the newest")
        dialog.check_button.click()
        self.until(lambda: "could not be reached" in dialog.update_status.text(), what="no answer")
        dialog.check_button.click()
        self.until(lambda: "99.0.0" in dialog.update_status.text(), what="a new one")
        self.assertIn('href="https://github.com/Emmanuel-grams/handstream/releases/tag/v99.0.0"', dialog.update_status.text())
        self.assertNotIn("is out", self.view._toast)  # asked in the settings: the answer is there, not also here
        dialog.close()

    def test_an_installed_copy_asks_once_a_day_and_tells_once(self) -> None:
        window = self.open()
        window.auto_update_checks = True  # as when installed
        self.answers = ["99.0.0", "99.0.0"]
        window._apply_extra(UPDATES, True)
        self.until(lambda: self.asked, what="a question to GitHub")
        self.until(lambda: "99.0.0 is out" in self.view._toast, what="being told")
        window._check_for_updates_if_due()  # an hour later: not a day yet
        self.pump(0.2)
        self.assertEqual(len(self.asked), 1)
        self.settings.setValue(main_window.UPDATE_CHECKED_AT, time.time() - 25 * 3600)
        self.view._toast = ""
        window._check_for_updates_if_due()  # a day later: asks, but has told about this one already
        self.until(lambda: len(self.asked) == 2)
        self.pump(0.2)
        self.assertEqual(self.view._toast, "")
        self.settings.setValue(UPDATES, False)
        window._apply_extra(UPDATES, False)
        self.settings.setValue(main_window.UPDATE_CHECKED_AT, 0)
        window._check_for_updates_if_due()
        self.pump(0.2)
        self.assertEqual(len(self.asked), 2)  # off: never asks


    # ---- updating ----

    def find_new_version(self, window: MainWindow) -> preferences.SettingsDialog:
        window.installs_updates = True  # as when installed
        window.show_settings()
        dialog = window._settings_dialog
        self.answers = ["99.0.0"]
        dialog.check_button.click()
        self.until(lambda: dialog.check_button.text() == "Update now", what="a new version")
        return dialog

    def test_update_now_downloads_checks_and_installs(self) -> None:
        window = self.make_window()
        window.show()  # on the connect page: nothing is mirroring
        dialog = self.find_new_version(window)
        self.assertIn("Version 99.0.0 is out", dialog.update_status.text())
        self.assertIn('href="https://github.com/Emmanuel-grams/handstream/releases/tag/v99.0.0"', dialog.update_status.text())
        page = window._setup
        self.assertEqual((page.update_text.text(), page.update_button.text()), ("Version 99.0.0 is out.", "Update now"))
        self.assertTrue(page.update_line.isVisible() and page.update_button.isVisible())

        dialog.check_button.click()
        self.until(lambda: "Downloading version 99.0.0: 50%" in dialog.update_status.text(), what="the download")
        self.assertFalse(dialog.check_button.isEnabled())
        self.assertEqual(page.update_text.text(), "Downloading version 99.0.0: 50%")
        self.assertFalse(page.update_button.isVisible())
        self.assertEqual(self.installers, [])
        self.go_on.set()
        self.until(lambda: self.installers, what="the installer")
        self.assertEqual(self.downloads, ["99.0.0"])
        self.assertEqual(self.installers, [("Handstream-Setup-99.0.0.exe", False)])  # opens again with its window
        self.assertEqual(self.settings.value(main_window.UPDATE_INSTALLING), "99.0.0")
        self.until(lambda: not window.isVisible(), what="the app closing")

    def test_mirroring_waits_for_the_users_go(self) -> None:
        window = self.open()  # mirroring
        self.find_new_version(window)._settings_dialog = None
        self.go_on.set()
        window.update_now()
        self.until(lambda: "is ready to install" in self.view._toast, what="being asked")
        self.pump(0.2)
        self.assertEqual(self.installers, [])
        self.assertEqual(window._settings_dialog.check_button.text(), "Install now")
        self.view._toast_action()  # Install
        self.assertEqual(self.installers, [("Handstream-Setup-99.0.0.exe", False)])

    def test_a_failed_download_says_why_and_can_be_tried_again(self) -> None:
        window = self.make_window()
        window.show()
        dialog = self.find_new_version(window)
        problem = "The download didn't match GitHub's fingerprint for it, so it was thrown away."
        self.download_problem = updates.UpdateError(problem)
        self.go_on.set()
        dialog.check_button.click()
        self.until(lambda: dialog.check_button.text() == "Try again", what="the failure")
        self.assertIn(f"The update didn't download. {problem}", dialog.update_status.text())
        self.assertIn("releases/tag/v99.0.0", dialog.update_status.text())  # GitHub's page, as a way round
        self.assertEqual(window._setup.update_text.text(), f"The update to version 99.0.0 didn't download. {problem}")
        self.assertEqual(self.installers, [])
        self.download_problem = None
        window._setup.update_button.click()  # Try again, on the connect page
        self.until(lambda: self.installers, what="the installer")
        self.assertEqual(self.downloads, ["99.0.0", "99.0.0"])

    def test_a_release_without_handstreams_signature_is_not_offered(self) -> None:
        window = self.make_window()
        window.show()
        dialog = self.find_new_version(window)
        problem = "Version 99.0.0 isn't signed with Handstream's key, so it can't be trusted. Don't install it by hand."
        self.download_problem = updates.SignatureError(problem)
        self.go_on.set()
        dialog.check_button.click()
        self.until(lambda: dialog.check_button.text() == "Try again", what="the failure")
        self.assertEqual(dialog.update_status.text(), f"The update didn't download. {problem}")  # no link to it
        self.assertEqual(window._setup.update_text.text(), f"The update to version 99.0.0 didn't download. {problem}")
        self.assertEqual(self.installers, [])

    def test_turning_it_off_stops_the_download(self) -> None:
        window = self.make_window()
        window.show()
        dialog = self.find_new_version(window)
        dialog.check_button.click()
        self.until(lambda: self.downloads)
        dialog.extra_boxes[UPDATES].setChecked(False)
        self.go_on.set()
        self.pump(0.3)
        self.assertEqual(self.installers, [])
        self.assertFalse(window._setup.update_line.isVisible())
        self.assertEqual(dialog.check_button.text(), "Check now")

    def test_a_copy_from_source_only_opens_the_page(self) -> None:
        window = self.make_window()
        window.show()
        window._on_update_result("99.0.0")
        self.assertEqual(window._setup.update_button.text(), "Get it from GitHub")
        with mock.patch.object(main_window.QDesktopServices, "openUrl") as open_url:
            window._setup.update_button.click()
        self.assertEqual(open_url.call_args.args[0].toString(), "https://github.com/Emmanuel-grams/handstream/releases/tag/v99.0.0")
        self.assertEqual(self.downloads, [])

    def test_after_an_update(self) -> None:
        self.settings.setValue(main_window.UPDATE_INSTALLING, __version__)
        window = self.make_window()
        window.show()
        self.until(lambda: window._setup.update_text.text() == f"Handstream is updated to version {__version__}.")
        self.assertIsNone(self.settings.value(main_window.UPDATE_INSTALLING))
        window.close()
        self.pump(0.05)

        self.settings.setValue(main_window.UPDATE_INSTALLING, "99.0.0")  # the installer stopped
        window = self.make_window()
        window.show()
        self.until(lambda: "Handstream 99.0.0 wasn't installed" in window._setup.update_text.text())
        self.assertIsNone(self.settings.value(main_window.UPDATE_INSTALLING))


if __name__ == "__main__":
    unittest.main()
