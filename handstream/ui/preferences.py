"""What the user can choose: what closing does, what happens when mirroring ends, the AirPlay password,
the intro and starting with Windows; and the window to choose them in."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "Handstream"

CLOSE_TO_TRAY = "close_to_tray"  # closing the window keeps the app running in the notification area
TRAY_WHEN_ENDED = "tray_when_mirroring_ends"  # the window goes there when the phone stops mirroring
INTRO = "intro"
TRAY_HINT_SHOWN = "tray_hint_shown"

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def close_to_tray(settings: QSettings) -> bool:
    return bool(settings.value(CLOSE_TO_TRAY, True, bool))


def tray_when_ended(settings: QSettings) -> bool:
    return bool(settings.value(TRAY_WHEN_ENDED, True, bool))


def intro_on(settings: QSettings) -> bool:
    return bool(settings.value(INTRO, True, bool))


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

SETTINGS_STYLE = """
QDialog { background: #15171c; }
QLabel#section { font-size: 15px; font-weight: 600; color: #ffffff; }
QLabel#password { font-family: "Cascadia Mono", Consolas; font-size: 24px; font-weight: 600; color: #ffffff; }
QRadioButton, QCheckBox { spacing: 10px; padding: 3px 0; }
QPushButton#secondary { background: #262a33; border: 1px solid #3a3f4a; padding: 7px 16px; font-weight: 400; }
QPushButton#secondary:hover { background: #2e323c; border-color: #4a505c; }
QPushButton#secondary:pressed { background: #23262d; }
QPushButton:focus { outline: none; border: 1px solid #8cc8ff; }
"""


class SettingsDialog(QDialog):
    """Choices take effect at once; Close only closes."""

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
        self.setStyleSheet(SETTINGS_STYLE)
        self.setMinimumWidth(480)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 20)
        outer.setSpacing(6)

        def section(title: str, first: bool = False) -> None:
            if not first:
                outer.addSpacing(18)
            outer.addWidget(QLabel(title, objectName="section"))
            outer.addSpacing(2)

        def note(text: str) -> QLabel:
            label = QLabel(text, objectName="muted", wordWrap=True)
            label.setContentsMargins(0, 0, 0, 0)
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

        outer.addSpacing(22)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        done = QPushButton("Close")
        done.setCursor(Qt.CursorShape.PointingHandCursor)
        done.setDefault(True)
        done.clicked.connect(self.close)
        buttons.addWidget(done)
        outer.addLayout(buttons)

    def _on_new_password(self) -> None:
        self.password_label.setText(self._new_password())

    def _on_startup(self, on: bool) -> None:
        if not set_start_with_windows(on):
            self.startup_box.blockSignals(True)
            self.startup_box.setChecked(starts_with_windows())
            self.startup_box.blockSignals(False)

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


__all__ = [
    "APP_NAME",
    "SettingsDialog",
    "close_to_tray",
    "intro_on",
    "set_start_with_windows",
    "starts_with_windows",
    "tray_when_ended",
]
