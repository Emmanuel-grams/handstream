"""A shortcut that works from any app, through Windows' own RegisterHotKey: Windows tells this app when
the keys are pressed, and nothing watches the keyboard otherwise. While another app holds the same
keys, Windows refuses them, and the settings say so.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import sys

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal

logger = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
VK_H = 0x48
_ID = 0x4853  # this app's number for its one shortcut ("HS")


class _Filter(QAbstractNativeEventFilter):
    def __init__(self, hotkey: "GlobalHotkey") -> None:
        super().__init__()
        self._hotkey = hotkey

    def nativeEventFilter(self, event_type, message):  # type: ignore[no-untyped-def, override]
        if bytes(event_type) == b"windows_generic_MSG":
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == _ID:
                self._hotkey.pressed.emit()
                return True, 0
        return False, 0


class GlobalHotkey(QObject):
    pressed = Signal()

    def __init__(self, modifiers: int = MOD_CONTROL | MOD_ALT, key: int = VK_H) -> None:
        super().__init__()
        self._modifiers, self._key = modifiers, key
        self._filter = _Filter(self)
        self._registered = False

    @property
    def registered(self) -> bool:
        return self._registered

    def register(self) -> bool:
        """Ask Windows for the keys. False when another app has them (or this isn't Windows)."""
        if self._registered:
            return True
        if sys.platform != "win32":
            return False
        user32 = ctypes.windll.user32
        # Messages for no window go to this thread: the one the app's windows run on.
        if not user32.RegisterHotKey(None, _ID, self._modifiers | MOD_NOREPEAT, self._key):
            logger.info("the shortcut is taken by another app (error %d)", ctypes.GetLastError())
            return False
        app = QCoreApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._filter)
        self._registered = True
        return True

    def unregister(self) -> None:
        if not self._registered:
            return
        self._registered = False
        ctypes.windll.user32.UnregisterHotKey(None, _ID)
        app = QCoreApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self._filter)


__all__ = ["GlobalHotkey", "MOD_ALT", "MOD_CONTROL", "VK_H", "WM_HOTKEY"]
