"""The top of the window, in place of Windows' title bar: "Handstream" on the left, the window's buttons on
the right, drawn on the window's own background (the connect page's waves, or the dark behind the phone).

Windows still owns the frame: main_window.py removes only the caption strip and tells Windows which parts of
this row move the window, and where the maximize button is, so dragging, double-clicking, the edges, the
system menu (Alt+Space) and Windows 11's snap layouts all work as in any window.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import sys
from typing import Any, Optional

from PySide6.QtCore import QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QToolButton, QWidget

from . import theme

TITLE_HEIGHT = 42  # EG's title bar
BUTTON_WIDTH = 46  # EG's (and Windows') window buttons: 46 x the title bar
MINIMIZE, MAXIMIZE, RESTORE, CLOSE = 0xE921, 0xE922, 0xE923, 0xE8BB  # Segoe Fluent Icons
CLOSE_RED = "#c42b1c"  # Windows' close button under the pointer; white on it is 5.4:1
CLOSE_PRESSED = QColor(0xC4, 0x2B, 0x1C, 230)  # the same, a little see-through, as Windows does


class CaptionButton(QAbstractButton):
    """Minimize, maximize or close: a glyph on the window's background, a shade under the pointer, red for
    close. The maximize button's pointer and clicks come from Windows (so it can show snap layouts), which
    is why `hovered` and `pressed` can be set from outside."""

    def __init__(self, glyph: int, name: str, tip: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.setFixedSize(BUTTON_WIDTH, TITLE_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # as Windows' own: Alt+Space and Win+arrows do it by keys
        self.setAccessibleName(tip)
        self.setToolTip(tip)
        self.glyph = glyph
        self.hovered = False  # set by Windows' messages (the maximize button)
        self.pressed = False
        self.active = True  # the window is the one in front
        self._theme = theme.DARK

    def set_theme(self, t: theme.Theme) -> None:
        self._theme = t
        self.update()

    def set_glyph(self, glyph: int, tip: str) -> None:
        self.glyph = glyph
        self.setAccessibleName(tip)
        self.setToolTip(tip)
        self.update()

    def set_state(self, hovered: Optional[bool] = None, pressed: Optional[bool] = None) -> None:
        if hovered is not None:
            self.hovered = hovered
        if pressed is not None:
            self.pressed = pressed
        self.update()

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(BUTTON_WIDTH, TITLE_HEIGHT)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        from .main_window import icon_font

        t = self._theme
        contrast = t.name == theme.CONTRAST_NAME
        pressed = self.pressed or self.isDown()
        hovered = self.hovered or self.underMouse()
        p = QPainter(self)
        colour = QColor(t.text if self.active else t.text2)
        if pressed or hovered:
            if self.objectName() == "close" and not contrast:
                p.fillRect(self.rect(), CLOSE_PRESSED if pressed else QColor(CLOSE_RED))
                colour = QColor("#ffffff")
            else:
                p.fillRect(self.rect(), QColor(t.pressed if pressed else t.raised))
                if contrast:
                    colour = QColor(t.icon_hover)
        font = QFont(icon_font())
        font.setPixelSize(10)
        strategy = QFont.StyleStrategy
        font.setStyleStrategy(strategy(strategy.NoFontMerging | strategy.NoSubpixelAntialias))
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        p.setFont(font)
        p.setPen(colour)
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, chr(self.glyph))


class TitleRow(QWidget):
    """The row itself. It has no background of its own: whatever is behind it shows through."""

    def __init__(self, parent: QWidget, title: str, settings_icon) -> None:
        super().__init__(parent)
        self.setObjectName("titlerow")
        self.setFixedHeight(TITLE_HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 0, 0, 0)
        row.setSpacing(0)
        self.title = QLabel(title, objectName="caption")
        row.addWidget(self.title)
        row.addStretch(1)
        # The connect page's settings, beside the window's buttons (while mirroring, it is on the rail).
        self.gear = QToolButton(objectName="gear")
        self.gear.setFixedSize(36, 36)
        self.gear.setIcon(settings_icon)
        self.gear.setIconSize(QSize(16, 16))
        self.gear.setToolTip("Settings")
        self.gear.setAccessibleName("Settings")
        self.gear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        row.addWidget(self.gear, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(6)
        self.minimize = CaptionButton(MINIMIZE, "minimize", "Minimize")
        self.maximize = CaptionButton(MAXIMIZE, "maximize", "Maximize")
        self.close_button = CaptionButton(CLOSE, "close", "Close")
        for button in (self.minimize, self.maximize, self.close_button):
            row.addWidget(button)
        self.buttons = (self.minimize, self.maximize, self.close_button)

    def set_theme(self, t: theme.Theme) -> None:
        for button in self.buttons:
            button.set_theme(t)

    def set_active(self, active: bool) -> None:
        """The window in front has its title in the text colour; behind others, a step dimmer."""
        if self.title.property("active") != active:
            self.title.setProperty("active", active)
            self.title.style().unpolish(self.title)
            self.title.style().polish(self.title)
        for button in self.buttons:
            button.active = active
            button.update()

    def set_maximized(self, maximized: bool) -> None:
        self.maximize.set_glyph(RESTORE if maximized else MAXIMIZE, "Restore Down" if maximized else "Maximize")

    def part_at(self, pos: QPoint) -> str:
        """What is at `pos` (in this row's coordinates), for Windows: "maximize" (where Windows shows snap
        layouts), "button" (clicked here), "caption" (moves the window), or "" when outside the row."""
        if not self.isVisible() or not self.rect().contains(pos):
            return ""
        child = self.childAt(pos)
        while child is not None and child is not self:
            if child is self.maximize:
                return "maximize"
            if child in (self.minimize, self.close_button, self.gear):
                return "button"
            child = child.parentWidget()
        return "caption"


# ---- Windows: the frame without its caption -------------------------------------------------------------
#
# As Windows Terminal does: the window keeps its frame (WS_CAPTION, WS_THICKFRAME...), so Windows still
# rounds its corners, gives it a shadow, animates it and snaps it; only the caption strip is taken away, in
# WM_NCCALCSIZE. Qt notices on its own (it compares the window's and the client area's sizes) and places
# the window right. WM_NCHITTEST then says what is where: the row moves the window, its top edge resizes it,
# and the maximize button is HTMAXBUTTON, so Windows 11 shows snap layouts over it. The window menu (a
# right-click on the row, Alt+Space) is opened here, since Windows and Qt would look for the old caption.

WM_NCCALCSIZE, WM_NCHITTEST, WM_NCMOUSEMOVE, WM_NCMOUSELEAVE = 0x0083, 0x0084, 0x00A0, 0x02A2
WM_NCLBUTTONDOWN, WM_NCLBUTTONUP, WM_NCLBUTTONDBLCLK = 0x00A1, 0x00A2, 0x00A3
HTCLIENT, HTCAPTION, HTMAXBUTTON, HTTOP = 1, 2, 9, 12
_SM_CYSIZEFRAME, _SM_CXPADDEDBORDER = 33, 92
WM_WINDOWPOSCHANGING, WM_NCRBUTTONUP, WM_SYSKEYDOWN, WM_SYSCOMMAND = 0x0046, 0x00A5, 0x0104, 0x0112
VK_SPACE = 0x20
_SC_SIZE, _SC_MOVE, _SC_MINIMIZE, _SC_MAXIMIZE, _SC_CLOSE, _SC_RESTORE = 0xF000, 0xF010, 0xF020, 0xF030, 0xF060, 0xF120
_MF_BYCOMMAND, _MF_GRAYED = 0x0000, 0x0001
_TPM_RIGHTBUTTON, _TPM_NONOTIFY, _TPM_RETURNCMD = 0x0002, 0x0080, 0x0100
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0020
_SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020 | 0x0200  # no size, move, z-order, activation; frame changed
_TME_LEAVE, _TME_NONCLIENT = 0x02, 0x10


class _TrackMouse(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("dwFlags", wt.DWORD), ("hwndTrack", wt.HWND), ("dwHoverTime", wt.DWORD)]


class _WindowPos(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("hwndInsertAfter", wt.HWND),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("cx", ctypes.c_int),
        ("cy", ctypes.c_int),
        ("flags", wt.UINT),
    ]


_user32: Any = None
if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32")  # its own copy, so these prototypes touch nothing else
    _user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _user32.GetDpiForWindow.argtypes = [wt.HWND]
    _user32.GetDpiForWindow.restype = wt.UINT
    _user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wt.UINT]
    _user32.GetSystemMetricsForDpi.restype = ctypes.c_int
    _user32.IsZoomed.argtypes = [wt.HWND]
    _user32.IsZoomed.restype = wt.BOOL
    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL
    _user32.ScreenToClient.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
    _user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    _user32.TrackMouseEvent.argtypes = [ctypes.POINTER(_TrackMouse)]
    _user32.GetSystemMenu.argtypes = [wt.HWND, wt.BOOL]
    _user32.GetSystemMenu.restype = wt.HMENU
    _user32.EnableMenuItem.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
    _user32.SetMenuDefaultItem.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
    _user32.TrackPopupMenuEx.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p]
    _user32.TrackPopupMenuEx.restype = wt.BOOL  # the chosen command, with TPM_RETURNCMD
    _user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]


def frame_thickness(hwnd: int) -> int:
    """How far a maximized window reaches past the screen, and how deep its top resize edge is, in pixels."""
    dpi = _user32.GetDpiForWindow(hwnd) or 96
    metric = _user32.GetSystemMetricsForDpi
    return metric(_SM_CYSIZEFRAME, dpi) + metric(_SM_CXPADDEDBORDER, dpi)


def remove_caption(msg: wt.MSG) -> int:
    """WM_NCCALCSIZE: Windows' frame on the left, right and bottom; no caption at the top. A maximized
    window reaches past the screen's edges by the frame's width, so its top is moved back onto it."""
    rect = wt.RECT.from_address(msg.lParam)  # NCCALCSIZE_PARAMS starts with the new client rectangle
    top = rect.top
    _user32.DefWindowProcW(msg.hWnd, msg.message, msg.wParam, msg.lParam)
    rect.top = top + (frame_thickness(msg.hWnd) if _user32.IsZoomed(msg.hWnd) else 0)
    return 0


def hit_test(msg: wt.MSG, window: QWidget, row: TitleRow) -> int:
    """WM_NCHITTEST: what is under the pointer, for Windows."""
    result = _user32.DefWindowProcW(msg.hWnd, msg.message, msg.wParam, msg.lParam)
    if result != HTCLIENT:
        return result  # the frame's left, right and bottom edges
    return _client_hit(msg.hWnd, msg.lParam, window, row)


def _client_hit(hwnd: int, lparam: int, window: QWidget, row: TitleRow) -> int:
    """What is at a screen point packed as a message's lParam, inside the client area."""
    point = wt.POINT(*message_point(lparam))
    _user32.ScreenToClient(hwnd, ctypes.byref(point))
    if not _user32.IsZoomed(hwnd) and point.y < frame_thickness(hwnd):
        return HTTOP  # the top edge, where the caption's top edge was
    ratio = window.devicePixelRatioF()
    local = QPoint(math.floor(point.x / ratio), math.floor(point.y / ratio))
    part = row.part_at(row.mapFrom(window, local))
    return {"maximize": HTMAXBUTTON, "caption": HTCAPTION}.get(part, HTCLIENT)


def show_window_menu(hwnd: int, x: int, y: int, right_button: bool = False) -> None:
    """Windows' window menu (restore, move, size, minimize, maximize, close) at a screen point, with what
    can be done now enabled, as Windows does on a caption. Windows doesn't open it itself on a right-click
    once the caption is gone, and Qt's Alt+Space puts it where the caption was, over the row."""
    menu = _user32.GetSystemMenu(hwnd, False)
    if not menu:
        return
    zoomed = bool(_user32.IsZoomed(hwnd))
    for command, on in (
        (_SC_RESTORE, zoomed),
        (_SC_MOVE, not zoomed),
        (_SC_SIZE, not zoomed),
        (_SC_MINIMIZE, True),
        (_SC_MAXIMIZE, not zoomed),
        (_SC_CLOSE, True),
    ):
        _user32.EnableMenuItem(menu, command, _MF_BYCOMMAND | (0 if on else _MF_GRAYED))
    _user32.SetMenuDefaultItem(menu, _SC_CLOSE, False)
    flags = _TPM_RETURNCMD | _TPM_NONOTIFY | (_TPM_RIGHTBUTTON if right_button else 0)
    command = _user32.TrackPopupMenuEx(menu, flags, x, y, hwnd, None)
    if command:
        _user32.PostMessageW(hwnd, WM_SYSCOMMAND, command, 0)


def window_menu_point(hwnd: int, ratio: float) -> tuple[int, int]:
    """Where Alt+Space opens the window menu: at the window's left, just below the row."""
    point = wt.POINT(0, round(TITLE_HEIGHT * ratio))
    _user32.ClientToScreen(hwnd, ctypes.byref(point))
    return point.x, point.y


def message_point(lparam: int) -> tuple[int, int]:
    """The screen point packed in a mouse message's lParam."""
    return ctypes.c_short(lparam & 0xFFFF).value, ctypes.c_short((lparam >> 16) & 0xFFFF).value


def caption_height(hwnd: int) -> int:
    """How far below the window's top Windows still puts the client area because of its caption, in
    pixels; 0 once the caption is gone (a new window's first frame is Windows' own). Without it the
    client area starts at the top, or a frame's width below it while maximized (and for a moment after
    a restore), so anything deeper is the caption."""
    window, client = wt.RECT(), wt.POINT(0, 0)
    _user32.GetWindowRect(hwnd, ctypes.byref(window))
    _user32.ClientToScreen(hwnd, ctypes.byref(client))
    below = client.y - window.top
    return below if below > frame_thickness(hwnd) else 0


def has_caption(hwnd: int) -> bool:
    return caption_height(hwnd) > 0


def keep_client_in_place(msg: wt.MSG) -> None:
    """WM_WINDOWPOSCHANGING: when a frame change is about to take Windows' caption away, the window's
    top comes down by the caption's height, so what the app placed (the client area) stays where it was
    put and the same size, instead of growing upwards by the caption."""
    pos = _WindowPos.from_address(msg.lParam)
    if not pos.flags & _SWP_FRAMECHANGED or _user32.IsZoomed(msg.hWnd) or _user32.IsIconic(msg.hWnd):
        return
    caption = caption_height(msg.hWnd)
    if not caption:
        return
    now = wt.RECT()
    _user32.GetWindowRect(msg.hWnd, ctypes.byref(now))
    if pos.flags & _SWP_NOMOVE:
        pos.x, pos.y = now.left, now.top
    if pos.flags & _SWP_NOSIZE:
        pos.cx, pos.cy = now.right - now.left, now.bottom - now.top
    pos.y += caption
    pos.cy -= caption
    pos.flags &= ~(_SWP_NOMOVE | _SWP_NOSIZE)


def refresh_frame(hwnd: int) -> None:
    """Makes Windows ask WM_NCCALCSIZE again."""
    _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, _SWP_FLAGS)


def track_leave(hwnd: int) -> None:
    """Asks Windows for WM_NCMOUSELEAVE when the pointer leaves the maximize button."""
    track = _TrackMouse(ctypes.sizeof(_TrackMouse), _TME_LEAVE | _TME_NONCLIENT, hwnd, 0)
    _user32.TrackMouseEvent(ctypes.byref(track))


__all__ = [
    "BUTTON_WIDTH",
    "CLOSE_RED",
    "HTCAPTION",
    "HTCLIENT",
    "HTMAXBUTTON",
    "HTTOP",
    "TITLE_HEIGHT",
    "VK_SPACE",
    "WM_NCCALCSIZE",
    "WM_NCHITTEST",
    "WM_NCLBUTTONDBLCLK",
    "WM_NCLBUTTONDOWN",
    "WM_NCLBUTTONUP",
    "WM_NCMOUSELEAVE",
    "WM_NCMOUSEMOVE",
    "WM_NCRBUTTONUP",
    "WM_SYSCOMMAND",
    "WM_SYSKEYDOWN",
    "WM_WINDOWPOSCHANGING",
    "CaptionButton",
    "TitleRow",
    "caption_height",
    "frame_thickness",
    "has_caption",
    "hit_test",
    "keep_client_in_place",
    "message_point",
    "refresh_frame",
    "remove_caption",
    "show_window_menu",
    "track_leave",
    "window_menu_point",
]
