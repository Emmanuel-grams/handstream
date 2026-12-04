"""The waves behind the connect page: on, in the EG family's orange, as it comes; changed at once in the
settings; the words readable over them in every colour set and theme; and moving only while they can be
seen."""

import os
import tempfile
import time
import unittest
from unittest import mock

import numpy as np
from PySide6.QtCore import QPoint, QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QSystemTrayIcon

from handstream.backends import simulated
from handstream.backends.base import Phase, Status
from handstream.core.session import Session
from handstream.ui import intro, main_window, preferences, theme, waves
from handstream.ui.preferences import FOLLOW_WINDOWS, WAVES, WAVES_COLOURS
from tests.test_app import APP, PrivateClipboard


def worst_contrast(image: QImage, colour: str) -> float:
    """The lowest contrast of `colour` against any pixel of the picture."""
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine() // 4, 4)
    rgb = pixels[:, : image.width(), 2::-1].astype(np.float64) / 255  # B, G, R in memory
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    behind = linear @ np.array([0.2126, 0.7152, 0.0722])
    words = theme.luminance(colour)
    ratio = (np.maximum(behind, words) + 0.05) / (np.minimum(behind, words) + 0.05)
    return float(ratio.min())


class WavesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.settings = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.Format.IniFormat)
        self.light = False
        self.contrast = False
        self.animations = True
        for target, name, value in (
            (QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True)),
            (QSystemTrayIcon, "showMessage", lambda tray, *a, **k: None),
            (QSystemTrayIcon, "show", lambda tray: None),  # nothing in the real notification area
            (theme, "apps_use_light_theme", lambda: self.light),
            (theme, "high_contrast_on", lambda: self.contrast),
            (intro, "animations_on", lambda: self.animations),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = None

    def tearDown(self) -> None:
        if self.window is not None:
            self.window.quit()
            self.pump(0.05)
        theme.choose(False)  # Qt's own colours back to dark for the next test

    def open(self) -> main_window.MainWindow:
        self.session = Session(lambda events: simulated.SimulatedPhone(events=events))
        self.window = main_window.MainWindow(self.session, self.settings, PrivateClipboard(), tray=True)
        self.window.show()
        self.page = self.window._setup
        self.waves = self.page.waves
        self.pump(0.1)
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

    def moves(self) -> bool:
        """Whether new pictures are being drawn."""
        before = self.waves.frames
        self.pump(0.25)
        return self.waves.frames > before

    # ---- as it comes, and in the settings ----

    def test_on_in_orange_as_it_comes(self) -> None:
        self.open()
        self.assertEqual(self.waves.style_shown, waves.WaveStyle())
        _, background, colour = waves.PRESETS[waves.ORANGE]
        self.assertEqual((background, colour), ("#111113", "#ff7a3d"))  # the EG family's near-black and orange
        self.assertTrue(self.waves.running)
        self.assertTrue(self.moves())
        self.assertGreater(self.page.waves.width(), 0)
        self.assertEqual(self.waves.size(), self.page.size())  # the whole page

    def test_the_settings_change_them_at_once(self) -> None:
        self.open()
        self.window.show_settings()
        dialog = self.window._settings_dialog
        self.assertTrue(dialog.swatches[waves.ORANGE].isChecked())
        self.assertTrue(dialog.speed_buttons[waves.NORMAL].isChecked())

        dialog.swatches[waves.BLUE].click()
        self.assertEqual(self.waves.style_shown.waves, waves.PRESETS[waves.BLUE][2])
        self.assertEqual(self.settings.value(WAVES_COLOURS), waves.BLUE)
        dialog.speed_buttons[waves.SLOW].click()
        self.assertEqual(self.waves.style_shown.speed, waves.SPEEDS[waves.SLOW])

        dialog.waves_box.click()  # off: the page is plain and nothing moves
        self.assertIsNone(self.waves.style_shown)
        self.assertFalse(self.waves.running)
        self.assertFalse(dialog.waves_options.isEnabled())
        self.assertFalse(self.moves())
        picture = self.waves.picture()
        self.assertEqual(picture.pixelColor(picture.width() // 2, picture.height() - 2).name(), theme.DARK.window)

        dialog.waves_box.click()  # and on again, as they were
        self.assertEqual(self.waves.style_shown, waves.WaveStyle(*waves.PRESETS[waves.BLUE][1:], waves.SPEEDS[waves.SLOW]))
        self.assertTrue(self.waves.running)
        dialog.close()
        self.settings.setValue(WAVES_COLOURS, waves.GREEN)
        self.window.show_settings()  # opened again, it shows the settings as they are now
        self.assertTrue(dialog.swatches[waves.GREEN].isChecked())

    def test_your_own_colours(self) -> None:
        self.open()
        self.window.show_settings()
        dialog = self.window._settings_dialog
        asked: list[tuple[str, str]] = []
        answers = [QColor("#223344"), QColor("#40e0d0"), QColor()]  # the last one: cancelled

        def pick(initial: QColor, title: str) -> QColor:
            asked.append((initial.name(), title))
            return answers.pop(0)

        dialog.pick_colour = pick
        dialog.background_button.click()
        self.assertEqual(asked[-1], ("#111113", "Background colour"))  # starting from what is shown
        self.assertTrue(dialog.swatches[waves.CUSTOM].isChecked())
        self.assertEqual(self.waves.style_shown, waves.WaveStyle("#223344", "#ff7a3d"))  # the waves kept
        dialog.waves_colour_button.click()
        self.assertEqual(asked[-1], ("#ff7a3d", "Waves colour"))
        self.assertEqual(self.waves.style_shown, waves.WaveStyle("#223344", "#40e0d0"))
        dialog.waves_colour_button.click()  # cancelled: nothing changes
        self.assertEqual(self.waves.style_shown, waves.WaveStyle("#223344", "#40e0d0"))

        dialog.swatches[waves.PURPLE].click()  # a set, then back to your own: they were kept
        dialog.swatches[waves.CUSTOM].click()
        self.assertEqual(self.waves.style_shown, waves.WaveStyle("#223344", "#40e0d0"))

    # ---- readable ----

    def test_the_words_stay_readable_over_them(self) -> None:
        """Every word on the page keeps 4.5:1 against every pixel behind it: in each colour set, light
        and dark, on a short page and a long one, as the waves move."""
        own = (("#ffffff", "#ffffff"), ("#ff00ff", "#00ff00"), ("#000000", "#000000"), ("#7f7f7f", "#ffd400"))
        sets = [waves.PRESETS[name][1:] for name in waves.PRESETS] + list(own)
        self.open()
        page = self.page
        for light in (False, True):
            self.light = light
            self.settings.setValue(FOLLOW_WINDOWS, light)
            self.window.apply_theme()
            t = self.window._theme
            self.assertEqual(t.name, theme.LIGHT_NAME if light else theme.DARK_NAME)
            row = self.window._title_row  # the window's title, bright in front and dimmer behind, and its buttons
            words = ((page._title, t.text), (page._text, t.text2), (page._note, t.muted), (page._switch, t.link),
                     (row.title, t.text), (row.title, t.text2), (row.minimize, t.text), (row.close_button, t.text2))
            for phase in (Phase.SEARCHING, Phase.NEEDS_DEVELOPER_MODE):
                self.window._on_status(Status(phase))
                self.pump(0.05)
                for background, colour in sets:
                    style = waves.WaveStyle(background, colour)
                    self.waves.set_style(style, t, False)
                    for moment in (0.0, 7.0, 19.0, 41.0):
                        self.waves._phase = waves.START_PHASE + moment
                        picture = self.waves.picture()
                        scale = self.waves.scale()
                        for label, ink in words:
                            if not label.isVisible() or not (label.text() or hasattr(label, "glyph")):  # glyph: a window button
                                continue
                            at = page.mapFrom(self.window, label.mapTo(self.window, QPoint(0, 0)))
                            under = picture.copy(
                                int(at.x() * scale), int(at.y() * scale),
                                max(1, int(label.width() * scale)), max(1, int(label.height() * scale)),
                            )
                            worst = worst_contrast(under, ink)
                            self.assertGreaterEqual(
                                worst, 4.5, f"{label.objectName()} {ink} over {style} ({t.name}, {phase.name}, {moment})"
                            )

    def test_a_chosen_background_is_kept_dark_enough(self) -> None:
        for background in ("#ffffff", "#ffd400", "#3a6ea5"):
            fitted = waves.readable_background(background, theme.DARK)
            for ink in (theme.DARK.text, theme.DARK.text2, theme.DARK.muted, theme.DARK.link):
                self.assertGreaterEqual(theme.contrast_ratio(ink, fitted), 4.5, f"{ink} on {fitted} (from {background})")
        self.assertEqual(waves.readable_background("#111113", theme.DARK), "#111113")  # the sets stay as they are
        look = waves.look(waves.WaveStyle("#111113", "#ff7a3d"), theme.LIGHT)
        self.assertTrue(look.light)
        self.assertGreater(theme.luminance(look.top), 0.75)  # a light page in the light theme

    # ---- moving only while it can be seen ----

    def test_they_move_only_while_the_page_can_be_seen(self) -> None:
        self.open()
        self.assertTrue(self.moves())

        self.session.start()  # mirroring: the page is out of sight
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.pump(0.1)
        self.assertFalse(self.waves.running)
        self.assertFalse(self.moves())
        self.session.stop()
        self.window._on_status(Status(Phase.SEARCHING))  # back on the connect page
        self.pump(0.1)
        self.assertTrue(self.waves.running)

        self.window.showMinimized()
        self.until(lambda: self.window.isMinimized(), what="minimised")
        self.pump(0.1)
        self.assertFalse(self.waves.running)
        self.assertFalse(self.moves())
        self.window.showNormal()
        self.until(lambda: self.waves.running, what="moving again")

        self.window.close()  # to the notification area
        self.pump(0.1)
        self.assertFalse(self.window.isVisible())
        self.assertFalse(self.waves.running)
        self.assertFalse(self.moves())
        self.window.show_from_tray()
        self.until(lambda: self.waves.running, what="moving again")

    def test_still_when_windows_animations_are_off(self) -> None:
        self.animations = False
        self.open()
        self.assertEqual(self.waves.style_shown, waves.WaveStyle())  # there, but standing still
        self.assertFalse(self.waves.running)
        self.assertGreaterEqual(self.waves.frames, 1)  # one picture was drawn
        self.assertFalse(self.moves())
        self.animations = True  # turned on in Windows: Windows says so, and they move
        self.window._follow_windows()
        self.assertTrue(self.waves.running)

    def test_plain_with_high_contrast(self) -> None:
        self.contrast = True
        self.open()  # even with "Follow Windows" off
        self.assertIsNone(self.waves.style_shown)
        self.assertFalse(self.waves.running)
        self.assertFalse(self.moves())
        self.contrast = False  # high contrast turned off: the waves come back
        self.window._follow_windows()
        self.assertEqual(self.waves.style_shown, waves.WaveStyle())

    def test_the_colour_sets_have_names_and_pictures(self) -> None:
        self.open()
        self.window.show_settings()
        dialog = self.window._settings_dialog
        for name, button in dialog.swatches.items():
            self.assertTrue(button.accessibleName())
            self.assertFalse(button.icon().isNull())
        self.assertEqual(
            [dialog.swatches[n].accessibleName() for n in waves.PRESETS],
            ["Orange", "Blue", "Green", "Purple", "Graphite"],
        )


if __name__ == "__main__":
    unittest.main()
