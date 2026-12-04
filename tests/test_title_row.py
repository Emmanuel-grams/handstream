"""The window's own title row, in place of Windows' title bar: "Handstream" and the window's buttons on the
window's background, with Windows' frame kept (corners, shadow, snapping) and told what is where."""

import ctypes
import ctypes.wintypes as wt
import os
import tempfile
import time
import unittest
from typing import Optional
from unittest import mock

from PySide6.QtCore import QPoint, QRect, QSettings, Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from handstream.backends import simulated
from handstream.backends.base import Phase
from handstream.core.session import Session
from handstream.ui import preferences, theme, title_row
from handstream.ui.main_window import MainWindow
from handstream.ui.title_row import TITLE_HEIGHT
from tests import test_app
from tests.test_app import PrivateClipboard

user32 = ctypes.WinDLL("user32")
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.c_void_p]
kernel32 = ctypes.WinDLL("kernel32")
WS_CAPTION, WS_THICKFRAME, WS_MAXIMIZEBOX = 0x00C00000, 0x00040000, 0x00010000
GUI_INMENUMODE = 0x04


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hwndActive", wt.HWND),
        ("hwndFocus", wt.HWND),
        ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND),
        ("hwndMoveSize", wt.HWND),
        ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


def screen_point(window: MainWindow, at: QPoint) -> wt.POINT:
    """A point in the window, in Windows' screen pixels."""
    ratio = window.devicePixelRatioF()
    point = wt.POINT(round(at.x() * ratio), round(at.y() * ratio))
    user32.ClientToScreen(int(window.winId()), ctypes.byref(point))
    return point


def send(window: MainWindow, message: int, wparam: int = 0, at: Optional[QPoint] = None) -> int:
    """Sends Windows' message to the window, with the pointer at `at` (in the window) if given."""
    lparam = 0
    if at is not None:
        point = screen_point(window, at)
        lparam = (point.x & 0xFFFF) | ((point.y & 0xFFFF) << 16)
    return user32.SendMessageW(int(window.winId()), message, wparam, lparam)


def window_menu(
    window: MainWindow, message: int, wparam: int = 0, at: Optional[QPoint] = None, lparam: int = 0
) -> dict:
    """Sends a message that should open the window menu, and looks at the menu from inside its own loop
    (then closes it, choosing nothing): whether it is open, for this window, and where."""
    seen: dict = {}
    end = time.monotonic() + 0.4

    def look() -> None:
        thread = kernel32.GetCurrentThreadId()
        info = GuiThreadInfo(cbSize=ctypes.sizeof(GuiThreadInfo))
        user32.GetGUIThreadInfo(thread, ctypes.byref(info))
        seen["open"] = bool(info.flags & GUI_INMENUMODE) and int(info.hwndMenuOwner or 0) == int(window.winId())
        menu = user32.FindWindowW("#32768", None)  # a menu's window
        if menu and user32.GetWindowThreadProcessId(menu, None) == thread:
            rect = wt.RECT()
            user32.GetWindowRect(menu, ctypes.byref(rect))
            seen["at"] = (rect.left, rect.top)
        user32.EndMenu()

    QTimer.singleShot(250, look)
    if at is None:
        user32.SendMessageW(int(window.winId()), message, wparam, lparam)
    else:
        send(window, message, wparam, at)
    while time.monotonic() < end:  # a menu that didn't open: the look still comes, and finds nothing
        QApplication.processEvents()
        time.sleep(0.003)
    return seen


def hit(window: MainWindow, at: QPoint) -> int:
    return send(window, title_row.WM_NCHITTEST, 0, at)


def centre(window: MainWindow, widget) -> QPoint:
    return widget.mapTo(window, widget.rect().center())


class ConnectPageTests(unittest.TestCase):
    PLACE = QRect(200, 150, 560, 780)

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.settings = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.Format.IniFormat)
        for target, name, value in (
            (QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True)),
            (QSystemTrayIcon, "showMessage", lambda tray, *a, **k: None),
            (QSystemTrayIcon, "show", lambda tray: None),  # nothing in the real notification area
            (preferences, "set_start_with_windows", lambda on: True),
            (preferences, "starts_with_windows", lambda: False),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session = Session(lambda events: simulated.SimulatedPhone(events=events))
        self.window = MainWindow(self.session, self.settings, PrivateClipboard(), tray=True)
        self.window.setGeometry(self.PLACE)
        self.window.show()
        self.pump(0.3)
        self.row = self.window._title_row

    def tearDown(self) -> None:
        if self.window._settings_dialog is not None:
            self.window._settings_dialog.close()
        self.window.quit()
        self.pump(0.05)

    pump = test_app.AppTests.pump
    until = test_app.AppTests.until
    notices: list = []

    def test_windows_frame_without_its_caption(self) -> None:
        hwnd = int(self.window.winId())
        self.assertFalse(title_row.has_caption(hwnd))
        style = user32.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF  # GWL_STYLE
        for part in (WS_CAPTION, WS_THICKFRAME, WS_MAXIMIZEBOX):  # Windows still rounds, shadows and snaps it
            self.assertTrue(style & part, hex(part))
        frame, client = wt.RECT(), wt.POINT(0, 0)
        user32.GetWindowRect(hwnd, ctypes.byref(frame))
        user32.ClientToScreen(hwnd, ctypes.byref(client))
        self.assertEqual(client.y, frame.top)  # the page reaches the window's top edge
        self.assertEqual(self.window.geometry(), self.PLACE)  # and the window is where it was put

    def test_the_row_over_the_page(self) -> None:
        self.assertTrue(self.row.isVisible())
        self.assertEqual(self.row.geometry(), QRect(0, 0, self.window.width(), TITLE_HEIGHT))
        self.assertEqual(self.row.title.text(), "Handstream")
        self.assertLess(self.row.title.mapTo(self.window, QPoint(0, 0)).x(), 20)  # on the left
        for widget in (self.row.gear, self.row.minimize, self.row.maximize, self.row.close_button):
            self.assertTrue(widget.isVisible(), widget.objectName())
        self.assertEqual(self.row.close_button.mapTo(self.window, QPoint(0, 0)).x() + 46, self.window.width())
        self.assertEqual(self.window._setup.mapTo(self.window, QPoint(0, 0)), QPoint(0, 0))  # the waves behind it

    def test_what_windows_is_told_is_where(self) -> None:
        width = self.window.width()
        for name, at, expected in (
            ("the title", centre(self.window, self.row.title), title_row.HTCAPTION),
            ("the empty row", QPoint(width // 2, TITLE_HEIGHT // 2), title_row.HTCAPTION),
            ("the top edge", QPoint(width // 2, 1), title_row.HTTOP),
            ("maximize", centre(self.window, self.row.maximize), title_row.HTMAXBUTTON),
            ("minimize", centre(self.window, self.row.minimize), title_row.HTCLIENT),
            ("close", centre(self.window, self.row.close_button), title_row.HTCLIENT),
            ("the gear", centre(self.window, self.row.gear), title_row.HTCLIENT),
            ("the page", QPoint(width // 2, 300), title_row.HTCLIENT),
        ):
            self.assertEqual(hit(self.window, at), expected, name)

    def test_maximize_comes_from_windows(self) -> None:
        button, at = self.row.maximize, centre(self.window, self.row.maximize)
        send(self.window, title_row.WM_NCMOUSEMOVE, title_row.HTMAXBUTTON, at)
        self.assertTrue(button.hovered)
        send(self.window, title_row.WM_NCLBUTTONDOWN, title_row.HTMAXBUTTON, at)
        self.assertTrue(button.pressed)
        send(self.window, title_row.WM_NCLBUTTONUP, title_row.HTMAXBUTTON, at)
        self.until(self.window.isMaximized)
        self.pump(0.2)
        self.assertEqual(button.toolTip(), "Restore Down")
        self.assertEqual(button.glyph, title_row.RESTORE)
        hwnd = int(self.window.winId())
        client = wt.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(client))
        top = round(self.window.screen().availableGeometry().top() * self.window.devicePixelRatioF())
        self.assertEqual(client.y, top)  # not past the screen's edge
        self.assertEqual(hit(self.window, QPoint(self.window.width() // 2, 1)), title_row.HTCAPTION)  # no resizing
        at = centre(self.window, button)
        send(self.window, title_row.WM_NCLBUTTONDOWN, title_row.HTMAXBUTTON, at)
        send(self.window, title_row.WM_NCLBUTTONUP, title_row.HTMAXBUTTON, at)
        self.until(lambda: not self.window.isMaximized())
        self.until(lambda: self.window.geometry() == self.PLACE, what="the window as it was")
        send(self.window, title_row.WM_NCMOUSELEAVE)
        self.assertFalse(button.hovered)
        self.assertEqual(button.glyph, title_row.MAXIMIZE)

    def test_the_other_buttons(self) -> None:
        QTest.mouseClick(self.row.gear, Qt.MouseButton.LeftButton)
        self.until(lambda: self.window._settings_dialog is not None and self.window._settings_dialog.isVisible())
        self.window._settings_dialog.close()
        QTest.mouseClick(self.row.minimize, Qt.MouseButton.LeftButton)
        self.until(self.window.isMinimized)
        self.window.showNormal()
        self.until(lambda: not self.window.isMinimized())
        QTest.mouseClick(self.row.close_button, Qt.MouseButton.LeftButton)
        self.until(lambda: not self.window.isVisible())  # as Windows' close did: to the notification area

    def test_double_click_maximizes_and_restores(self) -> None:
        at = centre(self.window, self.row.title)
        send(self.window, title_row.WM_NCLBUTTONDBLCLK, title_row.HTCAPTION, at)
        self.until(self.window.isMaximized)
        send(self.window, title_row.WM_NCLBUTTONDBLCLK, title_row.HTCAPTION, centre(self.window, self.row.title))
        self.until(lambda: not self.window.isMaximized())
        self.until(lambda: self.window.geometry() == self.PLACE, what="the window as it was")

    def test_the_window_menu(self) -> None:
        at = centre(self.window, self.row.title)
        pointer = screen_point(self.window, at)
        seen = window_menu(self.window, title_row.WM_NCRBUTTONUP, title_row.HTCAPTION, at)
        self.assertTrue(seen.get("open"), "a right-click on the row")
        self.assertEqual(seen.get("at"), (pointer.x, pointer.y))  # at the pointer
        alt_space = 1 | (0x39 << 16) | (1 << 29)  # once, the space bar's scan code, Alt held
        seen = window_menu(self.window, title_row.WM_SYSKEYDOWN, title_row.VK_SPACE, lparam=alt_space)
        self.assertTrue(seen.get("open"), "Alt+Space")
        below = screen_point(self.window, QPoint(0, TITLE_HEIGHT))
        self.assertEqual(seen.get("at"), (below.x, below.y))  # under the row, not over it
        self.assertFalse(window_menu(self.window, title_row.WM_NCRBUTTONUP, title_row.HTCLIENT, at).get("open"))
        self.assertTrue(self.window.isVisible())  # nothing chosen

    def test_dimmer_behind_other_windows(self) -> None:
        t = self.window._theme
        for active, colour in ((False, t.text2), (True, t.text)):
            self.row.set_active(active)
            self.assertEqual(self.row.title.palette().color(QPalette.ColorRole.WindowText).name(), colour)
            self.assertEqual(self.row.close_button.active, active)

    def test_close_turns_red_except_with_high_contrast(self) -> None:
        close, minimize = self.row.close_button, self.row.minimize
        close.set_state(hovered=True)
        minimize.set_state(hovered=True)
        contrast = theme.contrast(QApplication.palette())
        for t, red in ((theme.DARK, True), (theme.LIGHT, True), (contrast, False)):
            self.row.set_theme(t)
            colour = close.grab().toImage().pixelColor(2, 2).name()
            self.assertEqual(colour, title_row.CLOSE_RED if red else t.raised, t.name)  # Windows' colours there
            self.assertEqual(minimize.grab().toImage().pixelColor(2, 2).name(), t.raised, t.name)
        self.row.set_theme(self.window._theme)


class MirroringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        settings = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.Format.IniFormat)
        self.session = Session(lambda events: simulated.SimulatedPhone(events=events))
        self.window = MainWindow(self.session, settings, PrivateClipboard())
        self.window.show()
        self.session.start()
        self.until(lambda: self.window._phase is Phase.STREAMING)
        self.until(lambda: self.exact(), what="an exact picture")
        self.pump(0.3)
        self.row = self.window._title_row

    def tearDown(self) -> None:
        self.window.close()
        self.pump(0.05)

    pump = test_app.AppTests.pump
    until = test_app.AppTests.until
    exact = test_app.AppTests.exact
    notices: list = []

    def test_the_phone_and_the_controls_start_below_the_row(self) -> None:
        window, view = self.window, self.window.view
        self.assertTrue(self.row.isVisible())
        self.assertFalse(self.row.gear.isVisible())  # the rail has the settings while mirroring
        self.assertEqual(view.mapTo(window, QPoint(0, 0)), QPoint(0, TITLE_HEIGHT))
        self.assertEqual(window._rail.mapTo(window, QPoint(0, 0)).y(), TITLE_HEIGHT)
        self.assertEqual(window.height(), TITLE_HEIGHT + view.height() + window._strip.height())
        self.assertEqual(hit(window, QPoint(view.width() // 2, view.height() // 2 + TITLE_HEIGHT)), title_row.HTCLIENT)

    def test_no_row_with_only_the_phone_or_full_screen(self) -> None:
        window, view = self.window, self.window.view
        picture = QRect(view.mapToGlobal(QPoint(0, 0)), view.size())
        window._toggle_controls()
        self.until(lambda: view.frameless)
        self.pump(0.3)
        self.assertFalse(self.row.isVisible())
        self.assertEqual(view.mapTo(window, QPoint(0, 0)), QPoint(0, 0))
        self.until(lambda: QRect(view.mapToGlobal(QPoint(0, 0)), view.size()) == picture, what="the picture in place")
        window._toggle_controls()
        self.until(lambda: not view.frameless)
        self.until(lambda: self.row.isVisible())
        self.until(lambda: QRect(view.mapToGlobal(QPoint(0, 0)), view.size()) == picture, what="the picture in place")
        self.assertFalse(title_row.has_caption(int(window.winId())))
        window._toggle_full_screen()
        self.until(window.isFullScreen)
        self.pump(0.2)
        self.assertFalse(self.row.isVisible())
        window._toggle_full_screen()
        self.until(lambda: not window.isFullScreen())
        self.until(lambda: self.row.isVisible())


if __name__ == "__main__":
    unittest.main()
