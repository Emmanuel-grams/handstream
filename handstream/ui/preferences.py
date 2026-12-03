"""What the user can choose: what closing does, what happens when mirroring ends, the AirPlay password,
the intro, starting with Windows, and the extras; and the window to choose them in."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import theme

APP_NAME = "Handstream"

CLOSE_TO_TRAY = "close_to_tray"  # closing the window keeps the app running in the notification area
TRAY_WHEN_ENDED = "tray_when_mirroring_ends"  # the window goes there when the phone stops mirroring
INTRO = "intro"
TRAY_HINT_SHOWN = "tray_hint_shown"

# The extras. Each is off until turned on, except telling about a new version.
RECORDING = "recording"  # a record button on the rail
SCREENSHOT_TO_CLIPBOARD = "screenshot_to_clipboard"
SHOW_TAPS = "show_taps"  # a circle where the mouse touches the phone's screen
BATTERY = "battery"  # the phone's battery below the picture and in the notification area
HOTKEY = "hotkey"  # Ctrl+Alt+H shows or hides the window from any app
FOLLOW_WINDOWS = "follow_windows_theme"  # light or dark as Windows is, and high contrast
UPDATES = "check_for_updates"  # ask GitHub once a day for the newest version's number
EXTRAS = {
    RECORDING: False,
    SCREENSHOT_TO_CLIPBOARD: False,
    SHOW_TAPS: False,
    BATTERY: False,
    HOTKEY: False,
    FOLLOW_WINDOWS: False,
    UPDATES: True,
}
HOTKEY_TEXT = "Ctrl+Alt+H"

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def close_to_tray(settings: QSettings) -> bool:
    return bool(settings.value(CLOSE_TO_TRAY, True, bool))


def tray_when_ended(settings: QSettings) -> bool:
    return bool(settings.value(TRAY_WHEN_ENDED, True, bool))


def intro_on(settings: QSettings) -> bool:
    return bool(settings.value(INTRO, True, bool))


def extra(settings: QSettings, key: str) -> bool:
    """Whether an extra is on: as chosen, or as it comes."""
    return bool(settings.value(key, EXTRAS[key], bool))


# ---- starting with Windows: a value under the user's own Run key, nothing else ---------------------------


def start_command() -> str:
    """How Windows starts the app at sign-in: in the notification area, without its window."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    launcher = Path(__file__).resolve().parents[2] / "run.pyw"
    return f'"{pythonw}" "{launcher}" --tray'


def starts_with_windows() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except (ImportError, OSError):
        return False


def set_start_with_windows(on: bool) -> bool:
    """Returns whether it worked."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if on:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, start_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except (ImportError, OSError):
        return False


# ---- the window -------------------------------------------------------------------------------------------

# (key, the choice, what it does). Shown in this order.
_EXTRAS_SHOWN = (
    (
        RECORDING,
        "Record the screen",
        "Adds a record button to the controls (Alt+V). It saves the phone's picture and sound as they "
        "arrive, without re-encoding, to Videos\\Handstream.",
    ),
    (
        SCREENSHOT_TO_CLIPBOARD,
        "Copy screenshots to the clipboard as well",
        "They are still saved to Pictures\\Handstream, and a click on the message that says so opens the folder.",
    ),
    (
        SHOW_TAPS,
        "Show where you click on the phone's screen",
        "A circle follows each click and drag, for anyone watching your screen. It is drawn on this PC only: "
        "not on the phone, and not in recordings.",
    ),
    (
        BATTERY,
        "Show the phone's battery",
        "Below the phone and in the notification area, with a warning at 20%. Over the cable and Wi-Fi; "
        "AirPlay doesn't tell.",
    ),
    (HOTKEY, f"Show or hide {APP_NAME} with {HOTKEY_TEXT} from any app", ""),
    (
        FOLLOW_WINDOWS,
        "Follow Windows: light or dark, and high contrast",
        f"When it's off, {APP_NAME} stays dark.",
    ),
    (
        UPDATES,
        "Tell me when there is a new version",
        f"Once a day the installed {APP_NAME} asks GitHub for the newest version's number. Nothing else is "
        "sent, and nothing is downloaded: it only tells you.",
    ),
)


class SettingsDialog(QDialog):
    """Choices take effect at once; Close only closes."""

    extra_changed = Signal(str, bool)  # key, on
    check_now = Signal()

    def __init__(
        self,
        settings: QSettings,
        password: Callable[[], str],
        new_password: Callable[[], str],
        show_intro: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._password = password
        self._new_password = new_password
        self.setWindowTitle(f"{APP_NAME} settings")
        self.setStyleSheet(theme.settings_style(theme.DARK))
        self.setMinimumWidth(500)

        # Everything but Close scrolls, when the screen is too short for it all.
        page = QWidget(objectName="page")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 22, 24, 8)
        outer.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._page, self._scroll = page, scroll

        def section(title: str, first: bool = False) -> None:
            if not first:
                outer.addSpacing(18)
            outer.addWidget(QLabel(title, objectName="section"))
            outer.addSpacing(2)

        def note(text: str, indent: bool = False) -> QLabel:
            label = QLabel(text, objectName="muted", wordWrap=True)
            label.setContentsMargins(30 if indent else 0, 0, 0, 4 if indent else 0)
            outer.addWidget(label)
            return label

        def choice(key: str, default: bool, on: str, off: str) -> QButtonGroup:
            group = QButtonGroup(self)
            for value, text in ((True, on), (False, off)):
                button = QRadioButton(text)
                button.setChecked(bool(settings.value(key, default, bool)) == value)
                button.toggled.connect(lambda checked, v=value: checked and settings.setValue(key, v))
                group.addButton(button)
                outer.addWidget(button)
            return group

        section("When I close the window", first=True)
        self.close_choice = choice(
            CLOSE_TO_TRAY,
            True,
            "Keep running in the notification area, ready for the phone",
            f"Quit {APP_NAME}",
        )
        section("When the phone stops mirroring")
        self.ended_choice = choice(
            TRAY_WHEN_ENDED, True, "Go to the notification area", "Keep the window open"
        )
        note("The window opens again when the phone starts mirroring.")

        section("AirPlay password")
        row = QHBoxLayout()
        row.setSpacing(16)
        self.password_label = QLabel(password(), objectName="password")
        self.password_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.password_label.setAccessibleName("AirPlay password")
        new = QPushButton("New password", objectName="secondary")
        new.setCursor(Qt.CursorShape.PointingHandCursor)
        new.clicked.connect(self._on_new_password)
        row.addWidget(self.password_label)
        row.addWidget(new)
        row.addStretch(1)
        outer.addLayout(row)
        self.password_note = note(
            "Made on this PC, for this PC. A new one is never one this PC has used before. Phones that knew "
            "the old one will ask for the new one, and any mirroring stops."
        )

        section("Starting")
        self.intro_box = QCheckBox("Play the intro when it starts")
        self.intro_box.setChecked(intro_on(settings))
        self.intro_box.toggled.connect(lambda on: settings.setValue(INTRO, on))
        replay = QPushButton("Play it now", objectName="secondary")
        replay.setCursor(Qt.CursorShape.PointingHandCursor)
        replay.clicked.connect(show_intro)
        row = QHBoxLayout()
        row.addWidget(self.intro_box)
        row.addStretch(1)
        row.addWidget(replay)
        outer.addLayout(row)
        self.startup_box = QCheckBox("Start with Windows, in the notification area")
        self.startup_box.setChecked(starts_with_windows())
        self.startup_box.toggled.connect(self._on_startup)
        outer.addWidget(self.startup_box)

        section("Extras")
        note("Each one is off until you turn it on, except telling you about a new version.")
        outer.addSpacing(4)
        self.extra_boxes: dict[str, QCheckBox] = {}
        self.extra_notes: dict[str, QLabel] = {}
        for key, text, about in _EXTRAS_SHOWN:
            box = QCheckBox(text)
            box.setChecked(extra(settings, key))
            box.toggled.connect(lambda on, k=key: self._on_extra(k, on))
            self.extra_boxes[key] = box
            if key == UPDATES:
                row = QHBoxLayout()
                row.addWidget(box)
                row.addStretch(1)
                self.check_button = QPushButton("Check now", objectName="secondary")
                self.check_button.setCursor(Qt.CursorShape.PointingHandCursor)
                self.check_button.clicked.connect(self.check_now)
                row.addWidget(self.check_button)
                outer.addLayout(row)
            else:
                outer.addWidget(box)
            self.extra_notes[key] = note(about, indent=True)
            self.extra_notes[key].setVisible(bool(about))
        self.update_status = QLabel("", objectName="muted", wordWrap=True)
        self.update_status.setContentsMargins(30, 0, 0, 0)
        self.update_status.setOpenExternalLinks(True)
        self.update_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.update_status.hide()
        outer.addWidget(self.update_status)
        outer.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(24, 12, 24, 20)
        buttons.addStretch(1)
        done = QPushButton("Close")
        done.setCursor(Qt.CursorShape.PointingHandCursor)
        done.setDefault(True)
        done.clicked.connect(self.close)
        buttons.addWidget(done)
        frame = QVBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        frame.addWidget(scroll, 1)
        frame.addLayout(buttons)
        self._fit_to_screen()

    def _fit_to_screen(self) -> None:
        """As tall as everything in it, but never taller than most of the screen: then it scrolls."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        room = screen.availableGeometry().height() * 0.86 if screen is not None else 800
        self._page.adjustSize()
        wanted = self._page.sizeHint().height() + 70  # and the row with Close
        self.resize(max(self.minimumWidth(), self._page.sizeHint().width()), int(min(wanted, room)))

    def _on_new_password(self) -> None:
        self.password_label.setText(self._new_password())

    def _on_startup(self, on: bool) -> None:
        if not set_start_with_windows(on):
            self.startup_box.blockSignals(True)
            self.startup_box.setChecked(starts_with_windows())
            self.startup_box.blockSignals(False)

    def _on_extra(self, key: str, on: bool) -> None:
        self._settings.setValue(key, on)
        self.extra_changed.emit(key, on)

    def set_extra_note(self, key: str, text: str) -> None:
        """Say something about an extra under it (that its shortcut is taken, say), or the usual words."""
        default = next(about for k, _, about in _EXTRAS_SHOWN if k == key)
        label = self.extra_notes[key]
        label.setText(text or default)
        label.setVisible(bool(text or default))

    def set_update_status(self, text: str) -> None:
        """What the last check found. May hold a link (rich text)."""
        self.update_status.setText(text)
        self.update_status.setVisible(bool(text))

    def set_theme(self, t: theme.Theme) -> None:
        self.setStyleSheet(theme.settings_style(t))

    def refresh(self) -> None:
        """The choices as they are now (they may have changed while it was closed)."""
        for group, key in ((self.close_choice, CLOSE_TO_TRAY), (self.ended_choice, TRAY_WHEN_ENDED)):
            on = bool(self._settings.value(key, True, bool))
            group.buttons()[0 if on else 1].setChecked(True)
        self.intro_box.setChecked(intro_on(self._settings))
        self.password_label.setText(self._password())
        self.startup_box.blockSignals(True)
        self.startup_box.setChecked(starts_with_windows())
        self.startup_box.blockSignals(False)
        for key, box in self.extra_boxes.items():
            box.blockSignals(True)
            box.setChecked(extra(self._settings, key))
            box.blockSignals(False)


__all__ = [
    "APP_NAME",
    "BATTERY",
    "EXTRAS",
    "FOLLOW_WINDOWS",
    "HOTKEY",
    "HOTKEY_TEXT",
    "RECORDING",
    "SCREENSHOT_TO_CLIPBOARD",
    "SHOW_TAPS",
    "SettingsDialog",
    "UPDATES",
    "close_to_tray",
    "extra",
    "intro_on",
    "set_start_with_windows",
    "starts_with_windows",
    "tray_when_ended",
]
