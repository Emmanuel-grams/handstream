"""The whole app against the simulated iPhone: real window, real GPU drawing, real mouse and keys."""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np
import psutil
from PySide6.QtCore import QMimeData, QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QGuiApplication, QImage, QKeyEvent, QSurfaceFormat, QTransform, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from handstream.backends import simulated
from handstream.backends.base import Button, ClipboardContent, Phase, Status
from handstream.core.geometry import panel_to_upright
from handstream.core.session import Quality, Session
from handstream.ui.video_view import default_surface_format

QSurfaceFormat.setDefaultFormat(default_surface_format())
APP = QApplication.instance() or QApplication(sys.argv[:1])

from handstream.ui.main_window import PAGES, MainWindow  # noqa: E402


def pixels(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    data = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine())
    return data[:, : image.width() * 4].reshape(image.height(), image.width(), 4)[:, :, :3].copy()


class PrivateClipboard:
    """Stands in for the Windows clipboard, so tests never touch the user's."""

    def __init__(self) -> None:
        self._mime = QMimeData()

    def setText(self, text: str) -> None:
        self._mime = QMimeData()
        self._mime.setText(text)

    def text(self) -> str:
        return self._mime.text()

    def setMimeData(self, mime: QMimeData) -> None:
        self._mime = mime

    def mimeData(self) -> QMimeData:
        return self._mime

    def image(self) -> QImage:
        data = self._mime.imageData()
        return data if isinstance(data, QImage) else QImage()


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clipboard = PrivateClipboard()
        self.notices: list[str] = []
        self.folder = tempfile.TemporaryDirectory()
        settings = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.Format.IniFormat)
        self.session = Session(lambda events: simulated.SimulatedPhone(events=events))
        self.session.notice.connect(self.notices.append)
        self.window = MainWindow(self.session, settings, self.clipboard)
        self.window.show()
        self.session.start()
        self.view = self.window.view
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.until(lambda: self.exact(), what="an exact picture")
        self.phone = self.session._backend

    def tearDown(self) -> None:
        self.window.close()
        self.pump(0.05)
        self.folder.cleanup()

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.003)

    def until(self, condition, timeout: float = 8.0, what: str = "") -> None:
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > end:
                self.fail(f"timed out waiting for {what or condition}; notices={self.notices}")
            APP.processEvents()
            time.sleep(0.003)

    def exact(self) -> bool:
        return self.session.tracker.view().fully_exact and self.session.picture()[1] is not None

    def at(self, panel_x: float, panel_y: float) -> QPoint:
        """Where a phone pixel is in the window."""
        u, v = panel_to_upright(panel_x / simulated.WIDTH, panel_y / simulated.HEIGHT, self.session.rotation)
        view, ratio = self.view.viewport(), self.view.devicePixelRatio()
        return QPointF((view.x + u * view.width) / ratio, (view.y + v * view.height) / ratio).toPoint()

    def click(self, rect) -> None:
        QTest.mouseClick(self.view, Qt.MouseButton.LeftButton, pos=self.at(rect.center().x(), rect.center().y()))

    def key(self, scan: int, key: Qt.Key, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
        for kind in (QKeyEvent.Type.KeyPress, QKeyEvent.Type.KeyRelease):
            APP.sendEvent(self.view, QKeyEvent(kind, key, modifiers, scan, 0, 0, ""))

    # ---- picture ----

    def test_shows_the_phones_exact_pixels(self) -> None:
        self.view.actual_pixels = True
        self.view._toast = ""
        self.view._cursor = QPointF(0, 0)
        self.view.update()
        self.pump(0.3)
        shown = pixels(self.view.grabFramebuffer())
        truth = pixels(self.phone._draw())
        view = self.view.viewport()
        x, y = round(-view.x), round(-view.y)
        self.assertEqual((x, y), (0, 0))
        h, w = min(shown.shape[0], truth.shape[0]), min(shown.shape[1], truth.shape[1])
        self.assertGreater(h * w, 100_000)
        self.assertEqual(int((shown[:h, :w] != truth[:h, :w]).sum()), 0)

    def test_every_rotation_with_upright_captures(self) -> None:
        self.check_rotations()

    def test_every_rotation_with_panel_captures(self) -> None:
        self.phone.upright_captures = False
        self.check_rotations()

    def check_rotations(self) -> None:
        for _ in range(4):
            self.until(self.exact, what="exact after rotating")
            self.pump(0.4)
            self.view._toast = ""
            self.view.update()
            self.pump(0.15)
            shown = self.view.grabFramebuffer()
            v = self.view.viewport()
            picture = shown.copy(round(v.x), round(v.y), int(v.width), int(v.height))
            truth = self.phone._draw().transformed(QTransform().rotate(self.session.rotation))
            size = (120, 120)
            a = pixels(picture.scaled(*size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
            b = pixels(truth.scaled(*size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
            error = np.abs(a.astype(int) - b.astype(int)).mean()
            self.assertLess(error, 3.0, f"rotation {self.session.rotation}")
            before = self.phone.playing
            self.click(simulated.PLAY_BUTTON)
            self.until(lambda: self.phone.playing != before, what=f"click at {self.session.rotation}")
            self.click(simulated.PLAY_BUTTON)
            self.until(lambda: self.phone.playing == before)
            rotation = self.session.rotation
            self.session.rotate(True)
            self.until(lambda: self.session.rotation != rotation)

    def test_live_while_moving_then_exact_again(self) -> None:
        self.phone.playing = True
        self.until(lambda: not self.exact())
        self.pump(0.8)
        self.assertGreater(sum(1 for t in self.session._frame_times if time.monotonic() - t < 1), 10)
        self.phone.playing = False
        self.phone._dirty = True
        self.until(self.exact, timeout=4)
        np.testing.assert_array_equal(
            pixels(self.session.picture()[1].image), pixels(self.phone._draw())
        )

    def test_survives_loss_and_reordering(self) -> None:
        self.phone.loss, self.phone.reorder = 0.02, 0.05
        self.phone.playing = True
        self.pump(2.0)
        self.phone.loss = self.phone.reorder = 0.0
        self.phone.playing = False
        self.phone._dirty = True
        self.until(self.exact, timeout=6)
        self.assertGreater(self.phone.stats.lost, 0)

    def test_quality_modes(self) -> None:
        self.window._set_quality(Quality.SMOOTH)
        self.pump(0.6)
        self.assertEqual(self.window._pill.text(), "Live")
        self.window._set_quality(Quality.EXACT)
        self.phone.playing = True
        self.until(lambda: len(self.session._exact_times) > 6)
        self.phone.playing = False
        self.phone._dirty = True
        self.pump(0.8)
        self.window._set_quality(Quality.AUTO)  # nothing moves any more, so no new frame will come
        self.until(self.exact, timeout=4, what="exact after switching back")

    def test_captures_use_the_capture_process_and_fall_back(self) -> None:
        from handstream.backends.base import NotSupported
        from handstream.core import exact as exact_pixels

        png = self.session.take_exact().result(5).png
        ready_made = exact_pixels.prepare(png, None, True, 0)  # what the capture process would send
        calls = []

        class Capturer:
            ready = False

            async def capture_prepared(self, thumb, portrait, rotation):
                calls.append((thumb.shape, portrait, rotation))
                if not Capturer.ready:
                    raise NotSupported("")
                return png, ready_made.tobytes(), ready_made.shape[1], ready_made.shape[0]

        self.session._capturer = Capturer()
        self.session.take_exact().result(5)  # not ready: the main connection serves it
        Capturer.ready = True
        with mock.patch.object(exact_pixels, "prepare", side_effect=AssertionError("decoded in the window process")):
            exact = self.session.take_exact().result(5)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], (exact_pixels.THUMB_ROWS, exact_pixels.THUMB_COLS))
        self.assertEqual(exact.png, png)
        np.testing.assert_array_equal(pixels(exact.image), pixels(self.phone._draw()))

    def test_screenshot_file_is_the_phones_own(self) -> None:
        exact = self.session.take_exact().result(5)
        np.testing.assert_array_equal(pixels(QImage.fromData(exact.png)), pixels(self.phone._draw()))

    def test_highlighting_works_in_landscape(self) -> None:
        self.session.rotate(True)
        self.until(lambda: self.session.rotation == 90)
        self.until(self.exact)
        self.window._start_selection()
        self.until(lambda: self.view._selection is not None)
        self.assertGreater(len(self.view._selection.words), 0)

    # ---- control ----

    def test_drag_scrolls(self) -> None:
        a, b = self.at(600, 1500), self.at(600, 700)
        QTest.mousePress(self.view, Qt.MouseButton.LeftButton, pos=a)
        for i in range(1, 11):
            QTest.mouseMove(self.view, a + (b - a) * i / 10)
            self.pump(0.01)
        QTest.mouseRelease(self.view, Qt.MouseButton.LeftButton, pos=b)
        self.until(lambda: self.phone.touches and not self.phone.touches[-1].touching)
        self.assertAlmostEqual(self.phone.scroll, 800, delta=20)

    def test_wheel_scrolls_and_lifts(self) -> None:
        pos = QPointF(self.at(600, 1000))
        for _ in range(3):
            APP.sendEvent(
                self.view,
                QWheelEvent(
                    pos, self.view.mapToGlobal(pos), QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
                ),
            )  # fmt: skip
        self.until(lambda: self.phone.touches and not self.phone.touches[-1].touching, timeout=5)
        self.assertGreater(self.phone.scroll, 400)
        self.assertEqual(self.phone._down, {})

    def test_ctrl_wheel_pinches_with_two_fingers(self) -> None:
        pos = QPointF(self.at(600, 1000))
        APP.sendEvent(
            self.view,
            QWheelEvent(
                pos, self.view.mapToGlobal(pos), QPoint(), QPoint(0, 240), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False,
            ),
        )  # fmt: skip
        self.until(lambda: len(self.phone._down) == 2)
        self.until(lambda: not self.phone._down, timeout=5)

    def test_losing_focus_releases_everything(self) -> None:
        self.view.setFocus()
        QTest.mousePress(self.view, Qt.MouseButton.LeftButton, pos=self.at(600, 1000))
        APP.sendEvent(self.view, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, 0x1E, 0, 0, "a"))
        self.until(lambda: self.phone._down and self.phone._held)
        self.view._release_everything()
        self.until(lambda: not self.phone._down and not self.phone._held)

    def test_typing(self) -> None:
        for scan, key in ((0x23, Qt.Key.Key_H), (0x17, Qt.Key.Key_I)):
            self.key(scan, key)
        self.until(lambda: self.phone.typed == "hi")

    def test_tab_reaches_the_phone(self) -> None:
        APP.sendEvent(self.view, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, 0x0F, 0, 0, "\t"))
        self.until(lambda: 0x2B in self.phone._held)
        self.view._release_everything()

    def test_full_screen_has_black_bars_and_esc_leaves_it(self) -> None:
        self.window._toggle_full_screen()
        self.until(lambda: self.window.isFullScreen())
        self.pump(0.4)
        frame = pixels(self.view.grabFramebuffer())
        view = self.view.viewport()
        self.assertGreater(view.x, 50)  # a portrait phone on a wide screen leaves bars at the sides
        np.testing.assert_array_equal(frame[frame.shape[0] // 2, 5], [0, 0, 0])
        held = len(self.phone._held)
        self.key(0x01, Qt.Key.Key_Escape)
        self.until(lambda: not self.window.isFullScreen())
        self.assertEqual(len(self.phone._held), held)  # the phone did not get that Esc
        self.pump(0.3)
        frame = pixels(self.view.grabFramebuffer())
        self.assertFalse((frame[frame.shape[0] // 2, 2] == 0).all())  # the normal dark grey again

    def test_esc_hides_and_shows_the_controls_and_h_still_types(self) -> None:
        self.pump(0.3)
        picture = self.view.size()
        held = len(self.phone._held)
        self.key(0x01, Qt.Key.Key_Escape)
        self.until(lambda: not self.window._rail.isVisible() and not self.window._strip.isVisible())
        self.assertEqual(len(self.phone._held), held)  # the phone did not get that Esc
        self.assertIn("Esc shows them; Ctrl+drag moves the window", self.view._toast)
        self.until(lambda: self.view.size() == picture, what="the picture to keep its size")
        self.assertTrue(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)  # no title bar
        self.assertTrue(self.view.frameless)
        self.assertTrue(self.window._settings.value("controls_hidden", False, bool))  # remembered
        self.key(0x23, Qt.Key.Key_H)  # the keyboard types on the phone here, so H is a letter
        self.until(lambda: self.phone.typed == "h")
        self.assertFalse(self.window._rail.isVisible())
        self.key(0x01, Qt.Key.Key_Escape)
        self.until(lambda: self.window._rail.isVisible() and self.window._strip.isVisible())
        self.until(lambda: self.view.size() == picture, what="the picture to keep its size")
        self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertFalse(self.view.frameless)
        self.assertFalse(self.window._settings.value("controls_hidden", True, bool))
        self.pump(0.3)
        frame = pixels(self.view.grabFramebuffer())
        self.assertGreater(frame.std(), 5)  # still drawing the phone after the window changed

    def test_h_hides_the_controls_when_the_keyboard_is_not_typing_on_the_phone(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo

        self.session._on_connected(PhoneInfo("iPhone", "AirPlay", "", Capability.VIDEO, marketing_name="AirPlay"))
        self.pump(0.2)
        self.key(0x23, Qt.Key.Key_H)
        self.until(lambda: not self.window._rail.isVisible())
        self.assertIn("H or Esc shows them; drag to move the window", self.view._toast)
        self.assertEqual(self.phone.typed, "")
        # Full screen hides them too; H brings them up there, and Esc still leaves full screen.
        self.window._toggle_full_screen()
        self.until(lambda: self.window.isFullScreen())
        self.assertFalse(self.window._rail.isVisible())
        self.key(0x23, Qt.Key.Key_H)
        self.until(lambda: self.window._rail.isVisible())
        self.key(0x01, Qt.Key.Key_Escape)
        self.until(lambda: not self.window.isFullScreen())
        self.assertFalse(self.window._rail.isVisible())  # the window as it was: controls hidden
        self.key(0x23, Qt.Key.Key_H)
        self.until(lambda: self.window._rail.isVisible())

    def test_hidden_controls_stay_hidden_next_time_and_say_how_to_show_them(self) -> None:
        settings = QSettings(os.path.join(self.folder.name, "hidden.ini"), QSettings.Format.IniFormat)
        settings.setValue("controls_hidden", True)
        session = Session(lambda events: simulated.SimulatedPhone(events=events))
        window = MainWindow(session, settings, PrivateClipboard())
        window.show()
        session.start()
        try:
            self.until(lambda: window._phase is Phase.STREAMING)
            self.assertFalse(window._rail.isVisible())
            self.assertIn("Esc shows them", window.view._toast)
            self.assertTrue(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        finally:
            window.close()
            self.pump(0.05)

    def test_borderless_window_moves_by_dragging_the_picture(self) -> None:
        from unittest import mock

        from handstream.backends.base import Capability, PhoneInfo

        calls = []

        class Handle:
            def startSystemMove(self):
                calls.append("move")

            def startSystemResize(self, edges):
                calls.append(edges)

        window = mock.Mock(windowHandle=lambda: Handle())
        self.key(0x01, Qt.Key.Key_Escape)  # hide the controls: borderless
        self.until(lambda: self.view.frameless)
        touches = len(self.phone.touches) if hasattr(self.phone, "touches") else None
        with mock.patch.object(self.view, "window", lambda: window):
            press = lambda x, y, mods=Qt.KeyboardModifier.NoModifier: QTest.mousePress(  # noqa: E731
                self.view, Qt.MouseButton.LeftButton, mods, QPoint(x, y)
            )
            middle = QPoint(self.view.width() // 2, self.view.height() // 2)
            press(middle.x(), middle.y())  # cable mode: a plain drag is a swipe on the phone
            QTest.mouseRelease(self.view, Qt.MouseButton.LeftButton, pos=middle)
            self.assertEqual(calls, [])
            press(middle.x(), middle.y(), Qt.KeyboardModifier.ControlModifier)  # Ctrl+drag moves
            self.assertEqual(calls, ["move"])
            # Over AirPlay clicks reach nothing, so a plain drag moves, and the edges resize.
            self.session._on_connected(PhoneInfo("iPhone", "AirPlay", "", Capability.VIDEO, marketing_name="AirPlay"))
            self.pump(0.1)
            press(middle.x(), middle.y())
            press(self.view.width() - 2, self.view.height() - 2)
            self.assertEqual(calls[1:], ["move", Qt.Edge.RightEdge | Qt.Edge.BottomEdge])
        if touches is not None:  # only the plain cable-mode tap reached the phone
            self.until(lambda: len(self.phone.touches) >= touches + 2)
            self.pump(0.2)
            self.assertEqual(len(self.phone.touches), touches + 2)

    def test_pin_floats_over_the_borderless_window_and_keeps_it_on_top(self) -> None:
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QEnterEvent

        pin = self.window._float_pin
        APP.sendEvent(self.view, QEnterEvent(QPointF(50, 50), QPointF(50, 50), QPointF(50, 50)))
        self.assertTrue(pin.isHidden())  # with the controls shown, the rail has the pin
        self.key(0x01, Qt.Key.Key_Escape)  # hide them: borderless
        self.until(lambda: self.view.frameless)
        self.pump(0.2)
        picture = self.window.geometry()
        APP.sendEvent(self.view, QEnterEvent(QPointF(50, 50), QPointF(50, 50), QPointF(50, 50)))
        self.assertTrue(pin.isVisible())
        self.assertGreater(pin.x(), self.view.width() // 2)  # top right
        self.assertLess(pin.y(), 20)
        QTest.mouseClick(pin, Qt.MouseButton.LeftButton)
        self.until(lambda: bool(self.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.assertTrue(self.window._pin_button.isChecked())  # the rail's pin agrees
        self.assertTrue(self.window._settings.value("always_on_top", False, bool))
        self.assertTrue(self.window.isVisible())
        self.pump(0.2)
        self.assertEqual(self.window.geometry(), picture)  # it stayed exactly where it was
        self.assertTrue(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        QTest.mouseClick(pin, Qt.MouseButton.LeftButton)
        self.until(lambda: not self.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.pump(0.3)  # the window shows again; Windows tells it where the real mouse is
        from unittest import mock

        away = mock.Mock(pos=lambda: QPoint(-10000, -10000))  # not this PC's real mouse: leave it be
        with mock.patch("handstream.ui.main_window.QCursor", away):
            APP.sendEvent(self.view, QEvent(QEvent.Type.Leave))
            self.pump(0.1)
        self.assertTrue(pin.isHidden())  # gone when the mouse leaves
        self.key(0x01, Qt.Key.Key_Escape)  # controls back: the frame returns, the pin stays away
        self.until(lambda: not self.view.frameless)
        APP.sendEvent(self.view, QEnterEvent(QPointF(50, 50), QPointF(50, 50), QPointF(50, 50)))
        self.assertTrue(pin.isHidden())

    def test_double_click_over_airplay_is_full_screen(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo

        self.session._on_connected(PhoneInfo("iPhone", "AirPlay", "", Capability.VIDEO, marketing_name="AirPlay"))
        self.pump(0.1)
        QTest.mouseDClick(self.view, Qt.MouseButton.LeftButton, pos=self.at(600, 1000))
        self.until(lambda: self.window.isFullScreen())
        self.window._leave_full_screen()
        self.until(lambda: not self.window.isFullScreen())

    def test_dragging_an_edge_keeps_the_phones_shape(self) -> None:
        import ctypes
        import ctypes.wintypes

        from PySide6.QtCore import QByteArray

        self.pump(0.3)
        width, height = self.view.upright_size()
        rect = ctypes.wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(int(self.window.winId())), ctypes.byref(rect))
        extra_w = rect.right - rect.left - self.view.width()
        extra_h = rect.bottom - rect.top - self.view.height()
        rect.right += 120  # drag the right edge outwards
        msg = ctypes.wintypes.MSG()
        msg.hWnd = int(self.window.winId())
        msg.message = 0x0214  # WM_SIZING
        msg.wParam = 2  # the right edge
        msg.lParam = ctypes.addressof(rect)
        handled = self.window.nativeEvent(QByteArray(b"windows_generic_MSG"), ctypes.addressof(msg))
        self.assertEqual(handled, (True, 1))
        picture_w, picture_h = rect.right - rect.left - extra_w, rect.bottom - rect.top - extra_h
        self.assertAlmostEqual(picture_w / picture_h, width / height, delta=0.003)

    def test_airplay_delay_choice_restarts_airplay(self) -> None:
        from handstream.ui.modes import AIRPLAY_MODE, CABLE

        made = []

        def modes(mode):
            made.append(mode)
            return (lambda events: simulated.SimulatedPhone(events=events)), None

        self.window._modes = modes
        self.window._update_switch_text()
        self.assertTrue(self.window._delay_button.isHidden())  # only for AirPlay
        self.window._settings.setValue("mode", AIRPLAY_MODE)
        self.window._update_switch_text()
        self.assertFalse(self.window._delay_button.isHidden())
        self.window._set_delay(0)  # already so: nothing restarts
        self.assertEqual(made, [])
        self.window._set_delay(350)
        self.assertEqual((made, self.window._settings.value("airplay_delay_ms", 0, int)), ([AIRPLAY_MODE], 350))
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.window._settings.setValue("mode", CABLE)
        self.phone = self.session._backend

    def test_airplay_shows_only_what_it_can_do(self) -> None:
        from handstream.backends.base import Capability, PhoneInfo

        def hairlines_only_between_groups() -> None:
            for section in self.window._rail_sections:
                showing = [any(not b.isHidden() for b in group) for _, group in section]
                for i, (line, _) in enumerate(section):
                    if line is not None:  # shown only with something showing both above and below
                        self.assertEqual(not line.isHidden(), any(showing[:i]) and showing[i])

        hairlines_only_between_groups()
        self.session._on_connected(PhoneInfo("iPhone", "AirPlay", "", Capability.VIDEO, marketing_name="AirPlay"))
        self.pump(0.2)
        for button in self.window._needs[Capability.TOUCH]:
            self.assertTrue(button.isHidden())
            self.assertFalse(button.isEnabled())
        for button in self.window._quality_buttons.values():  # live video only: nothing to choose
            self.assertTrue(button.isHidden())
        self.assertTrue(self.window._pill.isHidden())
        hairlines_only_between_groups()
        self.assertFalse(self.window._select_button.isHidden())
        self.assertTrue(self.window._select_button.isEnabled())  # highlight-to-copy still works...
        exact = self.session.take_exact().result(10)  # ...from the live picture
        self.assertEqual((exact.image.width(), exact.image.height()), (1184, 2560))
        self.assertFalse(QImage.fromData(exact.png).isNull())
        everything = Capability.VIDEO | Capability.LOSSLESS | Capability.TOUCH | Capability.KEYBOARD
        self.window._apply_capabilities(everything)  # the cable again: all of it comes back
        for button in self.window._needs[Capability.TOUCH]:
            self.assertFalse(button.isHidden())
        self.assertFalse(self.window._pill.isHidden())
        hairlines_only_between_groups()

    def test_switching_between_cable_and_airplay(self) -> None:
        from handstream.ui.modes import AIRPLAY_MODE, CABLE

        made = []

        def modes(mode):
            made.append(mode)
            return (lambda events: simulated.SimulatedPhone(events=events)), None

        self.window._modes = modes
        self.window._update_switch_text()
        self.assertIn("AirPlay", self.window._setup._switch.text())
        self.window._switch_mode()
        self.assertEqual((made, self.window.mode), ([AIRPLAY_MODE], AIRPLAY_MODE))
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.assertIn("cable", self.window._setup._switch.text())
        self.window._switch_mode()
        self.assertEqual(self.window.mode, CABLE)
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.phone = self.session._backend

    def test_buttons_and_shortcuts(self) -> None:
        self.key(0x23, Qt.Key.Key_H, Qt.KeyboardModifier.AltModifier)
        self.until(lambda: self.phone.pressed == [Button.HOME])
        self.window._app_switcher()
        self.until(lambda: len(self.phone.pressed) == 3)
        QTest.mouseClick(self.view, Qt.MouseButton.MiddleButton, pos=self.at(600, 1000))
        self.until(lambda: len(self.phone.pressed) == 4)

    # ---- clipboard ----

    def test_copy_on_the_phone_reaches_this_pc(self) -> None:
        self.click(simulated.COPY_BUTTON)
        self.until(lambda: "48213-KX" in self.clipboard.text())

    def test_copy_is_ignored_when_switched_off(self) -> None:
        self.clipboard.setText("mine")
        self.window._sync_button.setChecked(False)
        self.click(simulated.COPY_BUTTON)
        self.pump(0.6)
        self.assertEqual(self.clipboard.text(), "mine")

    def test_pc_clipboard_never_leaves_unless_pasted(self) -> None:
        self.clipboard.setText("a password")
        self.click(simulated.TEXT_FIELD)
        self.key(0x23, Qt.Key.Key_H)
        self.pump(0.6)
        self.assertFalse(self.phone.clipboard)
        self.phone.typed = ""
        self.key(0x2F, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.until(lambda: self.phone.typed == "a password")

    def test_picture_from_the_phone(self) -> None:
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        from PySide6.QtCore import QBuffer

        buffer = QBuffer()
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        self.phone.events.clipboard(ClipboardContent(image=bytes(buffer.data())))
        self.until(lambda: not self.clipboard.image().isNull())

    def test_highlight_to_copy(self) -> None:
        self.window._start_selection()
        self.until(lambda: self.view._selection is not None, what="text recognition")
        words = self.view._selection.words
        order = next(w for w in words if "48213" in w.text)
        street = next(w for w in words if "Street" in w.text)
        sx, sy = simulated.WIDTH / self.view._selection.size[0], simulated.HEIGHT / self.view._selection.size[1]
        a = self.at((order.x + order.width / 2) * sx, (order.y + order.height / 2) * sy)
        b = self.at((street.x + street.width / 2) * sx, (street.y + street.height / 2) * sy)
        touches = len(self.phone.touches)
        QTest.mousePress(self.view, Qt.MouseButton.LeftButton, pos=a)
        QTest.mouseMove(self.view, b)
        self.pump(0.05)
        QTest.mouseRelease(self.view, Qt.MouseButton.LeftButton, pos=b)
        self.until(lambda: "Harbour" in self.clipboard.text())
        self.assertTrue(self.clipboard.text().startswith("48213-KX\n"), self.clipboard.text())
        self.assertEqual(len(self.phone.touches), touches, "highlighting must not touch the phone")
        self.assertFalse(self.window._select_button.isChecked())

    def test_alt_drag_highlights_in_one_motion(self) -> None:
        a, b = self.at(90, 420), self.at(1000, 590)
        QTest.mousePress(self.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, a)
        self.until(lambda: self.view._selection is not None)
        QTest.mouseMove(self.view, b)
        self.pump(0.05)
        QTest.mouseRelease(self.view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.AltModifier, b)
        self.until(lambda: "first thing" in self.clipboard.text())

    def test_escape_leaves_highlighting(self) -> None:
        self.window._start_selection()
        self.until(lambda: self.view._selection is not None)
        self.key(0x01, Qt.Key.Key_Escape)
        self.assertFalse(self.view.selecting)
        self.assertEqual(self.phone._held, set())

    # ---- safety and setup ----

    def test_opens_no_listening_ports(self) -> None:
        listening = [c for c in psutil.Process().net_connections() if c.status == psutil.CONN_LISTEN]
        self.assertEqual(listening, [])

    def test_window_names_the_model_and_takes_its_shape(self) -> None:
        self.assertIn("iPhone 15", self.window.windowTitle())
        self.assertIn("iOS 27.0", self.window.windowTitle())
        width, height = self.view.width(), self.view.height()
        self.assertAlmostEqual(width / height, simulated.WIDTH / simulated.HEIGHT, delta=0.03)

    def test_picture_is_cropped_to_the_screen_from_the_start(self) -> None:
        from handstream.core import session as session_module

        frame = self.session.picture()[0]
        saved = dict(session_module._placements)
        session_module._placements.clear()  # as if no capture had confirmed it yet
        try:
            rect = self.session.placement(frame)
        finally:
            session_module._placements.update(saved)
        self.assertEqual(
            (round(frame.width * rect[2]), round(frame.height * rect[3])), (simulated.WIDTH, simulated.HEIGHT)
        )

    def test_details_show_the_stream(self) -> None:
        from handstream.ui.main_window import phone_details

        self.until(lambda: self.session.stream_info is not None)
        text = phone_details(self.session.phone_info, self.session.stream_info, 240.0)
        self.assertIn("1184 \u00d7 2560 at 60 fps", text)

    def test_window_comes_back_as_it_was_when_mirroring_ends(self) -> None:
        import ctypes

        from PySide6.QtCore import QSize

        before = QSize(560, 780)  # the setup page's size, before the window took the phone's shape
        self.assertNotEqual(self.window.size(), before)

        def title_bar() -> bool:
            style = ctypes.windll.user32.GetWindowLongW(int(self.window.winId()), -16)  # GWL_STYLE
            return bool(style & 0x00C00000)  # WS_CAPTION: the title bar with its close button

        for ending in ("window", "maximized", "full screen"):
            with self.subTest(ending):
                if self.window._phase is not Phase.STREAMING:
                    self.window._on_status(Status(Phase.STREAMING))
                if not self.window._controls_hidden:
                    self.key(0x01, Qt.Key.Key_Escape)  # controls hidden: no frame
                self.until(lambda: self.view.frameless)
                self.assertFalse(title_bar())
                self.session.rotate(True)  # the phone turns: the window takes its landscape shape
                self.until(lambda: self.window.width() > self.window.height(), what="a landscape window")
                if ending == "maximized":  # as Windows does when a window is dragged to the screen's top
                    ctypes.windll.user32.ShowWindow(int(self.window.winId()), 3)  # SW_MAXIMIZE
                    self.until(self.window.isMaximized)
                elif ending == "full screen":
                    self.window._toggle_full_screen()
                    self.until(self.window.isFullScreen)
                self.window._on_status(Status(Phase.WAITING_FOR_AIRPLAY, "Password: 1234"))  # it stopped
                self.until(lambda: not self.window.isMaximized() and not self.window.isFullScreen())
                self.pump(0.3)  # the phone still sends pictures here: they must not reshape the window
                self.assertTrue(title_bar(), "no title bar to close the window with")
                self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
                self.assertEqual(self.window.size(), before)
                self.assertTrue(self.screen_has(self.window.frameGeometry()))
                self.session.rotate(False)
                self.until(lambda: self.session.rotation == 0)
                # Mirroring again: the window takes the phone's shape again.
                self.window._on_status(Status(Phase.STREAMING))
                self.until(lambda: self.window.height() > self.window.width() * 1.5, what="a portrait window")

    def test_closing_while_mirroring_without_a_frame_closes(self) -> None:
        if not self.window._controls_hidden:
            self.key(0x01, Qt.Key.Key_Escape)  # controls hidden: no frame
        self.until(lambda: self.view.frameless)
        self.window.close()
        # Stopping the connection reports that mirroring ended, after the window has gone.
        self.window._on_status(Status(Phase.SEARCHING, "Looking for your iPhone"))
        self.pump(0.3)
        self.assertFalse(self.window.isVisible(), "the closed window came back")

    def screen_has(self, frame) -> bool:
        return self.window.screen().availableGeometry().contains(frame)

    def test_setup_page_shows_all_its_text_at_any_window_size(self) -> None:
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QLabel, QStackedWidget, QWidget

        from handstream.ui import theme
        from handstream.ui.main_window import SetupPage

        # As in the window: the page waits behind the picture while the window changes size.
        stack, page, picture = QStackedWidget(), SetupPage(), QWidget()
        stack.setStyleSheet(theme.main_style(theme.DARK))
        stack.addWidget(page)
        stack.addWidget(picture)
        page.show_status(Status(Phase.WAITING_FOR_AIRPLAY, "Password: 1234"))
        page.set_switch_text("Use the cable instead")
        stack.resize(468, 940)
        stack.show()
        try:
            for width, height in ((1919, 1031), (560, 780), (1900, 560), (420, 640)):
                with self.subTest(size=(width, height)):
                    stack.setCurrentWidget(picture)
                    self.pump(0.05)
                    stack.resize(width, height)
                    self.pump(0.05)
                    stack.setCurrentWidget(page)
                    self.pump(0.2)
                    labels = [label for label in page.findChildren(QLabel) if label.isVisible()]
                    self.assertEqual(len(labels), 3)
                    places = [QRect(label.mapTo(page, QPoint(0, 0)), label.size()) for label in labels]
                    for label, place in zip(labels, places):  # every word-wrapped line has room
                        needs = label.heightForWidth(label.width())
                        self.assertGreaterEqual(label.height(), needs, label.text()[:40])
                        self.assertLessEqual(place.bottom(), page.height())
                    left = min(place.left() for place in places)
                    right = max(place.right() for place in places)
                    self.assertLess(abs((left + right) / 2 - page.width() / 2), 30)  # in the middle
        finally:
            stack.close()

    def test_every_setup_step_has_a_page(self) -> None:
        for phase in Phase:
            if phase is Phase.STREAMING:
                continue
            self.assertIn(phase, PAGES)
            self.window._on_status(Status(phase, "detail"))
            self.pump(0.02)
            self.assertFalse(self.window._rail.isVisible())
        self.window._on_status(Status(Phase.STREAMING))



class TrayTests(unittest.TestCase):
    """The notification area, the settings window and the intro, with the simulated phone."""

    def setUp(self) -> None:
        from PySide6.QtWidgets import QSystemTrayIcon

        from handstream.ui import preferences

        self.folder = tempfile.TemporaryDirectory()
        self.settings = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.Format.IniFormat)
        self.messages: list[str] = []
        for target, name, value in (
            (QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True)),
            (QSystemTrayIcon, "showMessage", lambda tray, title, *a, **k: self.messages.append(title)),
            (QSystemTrayIcon, "show", lambda tray: None),  # nothing in the real notification area
            (preferences, "set_start_with_windows", lambda on: True),  # never the real Run key
            (preferences, "starts_with_windows", lambda: False),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session = Session(lambda events: simulated.SimulatedPhone(events=events))
        self.window = MainWindow(self.session, self.settings, PrivateClipboard(), tray=True)
        self.closed: list[bool] = []
        self.window.closed.connect(lambda: self.closed.append(True))
        self.window.show()

    def tearDown(self) -> None:
        self.window.quit()
        AppTests.pump(self, 0.05)
        self.folder.cleanup()

    pump = AppTests.pump
    until = AppTests.until
    notices: list[str] = []

    def streaming(self) -> None:
        self.session.start()
        self.until(lambda: self.window._phase is Phase.STREAMING)

    def test_closing_keeps_it_running_and_stops_the_stream(self) -> None:
        self.streaming()
        self.window.close()
        self.pump(0.1)
        self.assertFalse(self.window.isVisible())
        self.assertEqual(self.closed, [])  # still running
        self.assertTrue(self.window._paused)  # nobody watching: the phone stopped sending
        self.assertNotEqual(self.window._phase, Phase.STREAMING)
        self.assertEqual(self.messages, ["Handstream is still running"])  # said once
        self.window.show_from_tray()
        self.until(lambda: self.window._phase is Phase.STREAMING)  # and it starts again on opening
        self.assertTrue(self.window.isVisible())
        self.window.close()
        self.pump(0.1)
        self.assertEqual(self.messages, ["Handstream is still running"])

    def test_closing_can_quit_instead(self) -> None:
        self.settings.setValue("close_to_tray", False)
        self.window.close()
        self.pump(0.05)
        self.assertEqual(self.closed, [True])
        self.assertTrue(self.window._closing)

    def test_quit_from_the_notification_area(self) -> None:
        self.window.close()
        self.pump(0.05)
        self.window.quit()
        self.assertEqual(self.closed, [True])

    def test_windows_ending_the_session_closes_it_at_once(self) -> None:
        self.streaming()
        asked: list[bool] = []
        stop = self.session.stop

        def spy(wait: bool = True) -> None:
            asked.append(wait)
            stop(wait=wait)

        with mock.patch.object(self.session, "stop", spy):
            began = time.monotonic()
            self.window.end_for_windows()
            took = time.monotonic() - began
        self.addCleanup(self.session.stop)  # it goes on stopping by itself; the test waits for it here
        self.assertEqual(asked, [False])  # the phone connection isn't waited for
        self.assertEqual(self.closed, [True])
        self.assertTrue(self.window.ended_for_windows)
        self.assertLess(took, 1.0)

    def test_mirroring_ending_hides_it_and_starting_brings_it_back(self) -> None:
        self.streaming()
        self.window._on_status(Status(Phase.WAITING_FOR_AIRPLAY, "Password: 135792"))  # the phone stopped
        self.assertFalse(self.window.isVisible())
        self.assertEqual(self.closed, [])
        self.window._on_status(Status(Phase.STREAMING))  # and started again
        self.assertTrue(self.window.isVisible())

    def test_the_cable_coming_out_hides_it_after_a_moment(self) -> None:
        self.streaming()
        self.window._on_status(Status(Phase.SEARCHING, "The connection was interrupted. Reconnecting."))
        self.assertTrue(self.window.isVisible())  # a moment's interruption is not the end
        self.window._on_status(Status(Phase.STREAMING))
        self.pump(1.8)
        self.assertTrue(self.window.isVisible())
        self.window._on_status(Status(Phase.SEARCHING))
        self.until(lambda: not self.window.isVisible(), timeout=3)

    def test_it_can_stay_open_when_mirroring_ends(self) -> None:
        self.settings.setValue("tray_when_mirroring_ends", False)
        self.streaming()
        self.window._on_status(Status(Phase.WAITING_FOR_AIRPLAY))
        self.assertTrue(self.window.isVisible())

    def test_a_restart_from_the_window_keeps_it_open(self) -> None:
        self.streaming()
        self.window._restart()
        self.window._on_status(Status(Phase.WAITING_FOR_AIRPLAY))
        self.assertTrue(self.window.isVisible())

    def test_settings_take_effect_at_once(self) -> None:
        from PySide6.QtWidgets import QPushButton

        from handstream.ui.modes import airplay_password

        self.window.show_settings()
        dialog = self.window._settings_dialog
        self.until(lambda: dialog.isVisible())
        self.assertTrue(dialog.close_toggle.isChecked())
        self.assertEqual(dialog.close_toggle.accessibleName(), "Keep running when the window is closed")
        dialog.close_toggle.click()  # closing the window quits
        self.assertFalse(self.settings.value("close_to_tray", True, bool))
        dialog.ended_toggle.click()  # the window stays open when mirroring stops
        self.assertFalse(self.settings.value("tray_when_mirroring_ends", True, bool))
        dialog.close_toggle.click()
        self.assertTrue(self.settings.value("close_to_tray", False, bool))
        old = airplay_password(self.settings)
        self.assertEqual(dialog.password_label.text(), old)
        next(b for b in dialog.findChildren(QPushButton) if b.text() == "New password").click()
        self.assertNotEqual(airplay_password(self.settings), old)
        self.assertEqual(dialog.password_label.text(), airplay_password(self.settings))
        dialog.intro_box.click()
        self.assertFalse(self.settings.value("intro", True, bool))
        dialog.close()

    def test_the_intro_plays_and_a_key_ends_it(self) -> None:
        from handstream.ui import intro

        with mock.patch.object(intro, "animations_on", lambda: True):
            self.window.play_intro()
            shown = self.window._intro
            self.assertIsNotNone(shown)
            self.pump(0.5)
            picture = shown.grab().toImage()
            self.assertEqual(picture.size(), self.window.centralWidget().size() * picture.devicePixelRatio())
            QTest.keyClick(shown, Qt.Key.Key_Space)
            self.until(lambda: self.window._intro is None, timeout=1)
            self.window.play_intro()
            self.until(lambda: self.window._intro is None, timeout=4)  # and on its own, in about two seconds

    def test_the_intro_steps_aside_for_the_phone(self) -> None:
        from handstream.ui import intro

        with mock.patch.object(intro, "animations_on", lambda: True):
            self.window.play_intro()
            self.assertIsNotNone(self.window._intro)
            self.streaming()
            self.until(lambda: self.window._intro is None, timeout=0.6)


if __name__ == "__main__":
    unittest.main()
