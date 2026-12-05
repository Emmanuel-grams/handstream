"""What the user can choose: what closing does, what happens when mirroring ends, the AirPlay password,
the intro, starting with Windows, the waves behind the connect page, and the extras; and the window to
choose them in."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import eg, theme, waves

APP_NAME = "Handstream"

CLOSE_TO_TRAY = "close_to_tray"  # closing the window keeps the app running in the notification area
TRAY_WHEN_ENDED = "tray_when_mirroring_ends"  # the window goes there when the phone stops mirroring
INTRO = "intro"
TRAY_HINT_SHOWN = "tray_hint_shown"

# The waves behind the connect page: on, in the EG family's orange, unless chosen otherwise.
WAVES = "waves"
WAVES_COLOURS = "waves_colours"  # one of waves.PRESETS, or waves.CUSTOM
WAVES_BACKGROUND = "waves_background"  # the custom colours, as #rrggbb
WAVES_COLOUR = "waves_colour"
WAVES_SPEED = "waves_speed"  # one of waves.SPEEDS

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
CHECK_NOW = "Check now"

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


def waves_on(settings: QSettings) -> bool:
    return bool(settings.value(WAVES, True, bool))


def _colour(settings: QSettings, key: str, default: str) -> str:
    colour = QColor(str(settings.value(key, default)))
    return colour.name() if colour.isValid() else default


def waves_colours_custom(settings: QSettings) -> tuple[str, str]:
    """Your own colours: (the background, the waves). Orange's until chosen."""
    _, background, wave = waves.PRESETS[waves.ORANGE]
    return _colour(settings, WAVES_BACKGROUND, background), _colour(settings, WAVES_COLOUR, wave)


def waves_colours(settings: QSettings) -> tuple[str, str, str]:
    """The colour set chosen: (its key, the background, the waves)."""
    name = str(settings.value(WAVES_COLOURS, waves.ORANGE))
    if name in waves.PRESETS:
        _, background, wave = waves.PRESETS[name]
        return name, background, wave
    return (waves.CUSTOM, *waves_colours_custom(settings))


def waves_speed(settings: QSettings) -> str:
    speed = str(settings.value(WAVES_SPEED, waves.NORMAL))
    return speed if speed in waves.SPEEDS else waves.NORMAL


def waves_style(settings: QSettings) -> Optional[waves.WaveStyle]:
    """The waves as chosen, or None when they are off."""
    if not waves_on(settings):
        return None
    _, background, wave = waves_colours(settings)
    return waves.WaveStyle(background, wave, waves.SPEEDS[waves_speed(settings)])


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
        f"Once a day the installed {APP_NAME} asks GitHub for the newest version's number, and nothing else. "
        f"When there is one, Update now downloads it from GitHub, checks that {APP_NAME}'s key signed it "
        "and installs it.",
    ),
)


def _label(text: str, kind: str = "", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    if kind:
        label.setProperty("type", kind)
    label.setWordWrap(wrap)
    return label


class SettingsDialog(QDialog):
    """Choices take effect at once; Close only closes. In the EG family's look: groups of settings on
    cards, a switch for each one, and one orange button."""

    extra_changed = Signal(str, bool)  # key, on
    check_now = Signal()
    update_now = Signal()
    waves_changed = Signal()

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
        self._tokens = eg.tokens(theme.DARK)
        self._update_text = ""
        self._update_button_updates = False  # the button says Check now; else Update now or Install now
        # Asks for a colour; a test hands in its own. An invalid colour: the choice was cancelled.
        self.pick_colour: Callable[[QColor, str], QColor] = lambda initial, title: QColorDialog.getColor(
            initial, self, title
        )
        self.setWindowTitle(f"{APP_NAME} settings")
        self.setMinimumWidth(520)

        # Everything but Close scrolls, when the screen is too short for it all.
        page = QWidget(objectName="page")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 20, 24, 8)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._page, self._scroll = page, scroll
        outer.addWidget(_label("Settings", "title"))

        def group(title: str, about: str = "") -> QVBoxLayout:
            """A heading, and a card for the group's rows."""
            outer.addSpacing(22)
            outer.addWidget(_label(title, "heading"))
            if about:
                outer.addSpacing(2)
                outer.addWidget(_label(about, "caption", wrap=True))
            outer.addSpacing(8)
            card = eg.Card()
            body = QVBoxLayout(card)
            body.setContentsMargins(16, 4, 16, 4)
            body.setSpacing(0)
            outer.addWidget(card)
            return body

        def row(body: QVBoxLayout, title: str, about: str = "", *controls: QWidget) -> tuple[QLabel, QVBoxLayout]:
            """A setting: its name and what it does on the left, its controls on the right. Rows on a
            card are parted by a hairline."""
            if body.count():
                body.addWidget(eg.hline())
            line = QWidget()
            h = QHBoxLayout(line)
            h.setContentsMargins(0, 10, 0, 10)
            h.setSpacing(16)
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(_label(title, wrap=True))
            note = _label(about, "caption", wrap=True)
            note.setVisible(bool(about))
            words.addWidget(note)
            h.addLayout(words, 1)
            for control in controls:
                h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
                if isinstance(control, eg.ToggleSwitch):  # a screen reader says what it turns on
                    control.setAccessibleName(title)
                    control.setAccessibleDescription(about)
            body.addWidget(line)
            return note, words

        def switch(on: bool, changed: Callable[[bool], None]) -> eg.ToggleSwitch:
            toggle = eg.ToggleSwitch()
            toggle.setChecked(on)
            toggle.toggled.connect(changed)
            return toggle

        def button(text: str, clicked: Callable[[], None]) -> QPushButton:
            push = QPushButton(text)
            push.setCursor(Qt.CursorShape.PointingHandCursor)
            push.clicked.connect(clicked)
            return push

        cards = group("Window")
        self.close_toggle = switch(
            bool(settings.value(CLOSE_TO_TRAY, True, bool)), lambda on: settings.setValue(CLOSE_TO_TRAY, on)
        )
        row(
            cards,
            "Keep running when the window is closed",
            f"In the notification area, ready for the phone. When it's off, closing the window quits {APP_NAME}.",
            self.close_toggle,
        )
        self.ended_toggle = switch(
            bool(settings.value(TRAY_WHEN_ENDED, True, bool)), lambda on: settings.setValue(TRAY_WHEN_ENDED, on)
        )
        row(
            cards,
            "Go to the notification area when mirroring stops",
            "The window opens again when the phone starts mirroring.",
            self.ended_toggle,
        )

        cards = group("AirPlay password")
        self.password_label = QLabel(password(), objectName="password")
        self.password_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.password_label.setAccessibleName("AirPlay password")
        line = QWidget()
        h = QHBoxLayout(line)
        h.setContentsMargins(0, 12, 0, 12)
        h.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(4)
        words.addWidget(self.password_label)
        self.password_note = _label(
            "Made on this PC, for this PC. A new one is never one this PC has used before. Phones that knew "
            "the old one will ask for the new one, and any mirroring stops.",
            "caption",
            wrap=True,
        )
        words.addWidget(self.password_note)
        h.addLayout(words, 1)
        h.addWidget(button("New password", self._on_new_password), 0, Qt.AlignmentFlag.AlignTop)
        cards.addWidget(line)

        cards = group("Starting")
        self.intro_box = switch(intro_on(settings), lambda on: settings.setValue(INTRO, on))
        row(cards, "Play the intro when it starts", "", button("Play it now", show_intro), self.intro_box)
        self.startup_box = switch(starts_with_windows(), self._on_startup)
        row(cards, "Start with Windows", "In the notification area, without the window.", self.startup_box)

        cards = group("Waves")
        self.waves_box = switch(waves_on(settings), self._on_waves)
        row(
            cards,
            "Waves on the connect page",
            "They move only while that page is open, and stand still when Windows' animation effects are off. "
            "With high contrast, the page is plain.",
            self.waves_box,
        )
        self.waves_options = QWidget()
        options = QVBoxLayout(self.waves_options)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(0)
        options.addWidget(eg.hline())
        cards.addWidget(self.waves_options)
        swatches = QWidget()
        swatch_row = QHBoxLayout(swatches)
        swatch_row.setContentsMargins(0, 0, 0, 0)
        swatch_row.setSpacing(2)
        self.swatches: dict[str, eg.Swatch] = {}
        swatch_group = QButtonGroup(self)
        for name in (*waves.PRESETS, waves.CUSTOM):
            swatch = eg.Swatch(waves.PRESETS[name][0] if name != waves.CUSTOM else "Your own colours")
            swatch.clicked.connect(lambda _=False, n=name: self._on_waves_colours(n))
            swatch_group.addButton(swatch)
            self.swatches[name] = swatch
            swatch_row.addWidget(swatch)
        self._colours_note, _ = row(options, "Colours", " ", swatches)
        self._colours_note.setAccessibleName("The colours chosen")
        self.background_button = button("Background…", lambda: self._choose_colour(WAVES_BACKGROUND))
        self.waves_colour_button = button("Waves…", lambda: self._choose_colour(WAVES_COLOUR))
        for push in (self.background_button, self.waves_colour_button):
            push.setIconSize(waves.CHIP_SIZE)
        row(
            options,
            "Your own colours",
            "If the words would be hard to read on your background, it is made darker or lighter.",
            self.background_button,
            self.waves_colour_button,
        )
        self.speed = eg.Segmented()
        for key, text in ((waves.SLOW, "Slow"), (waves.NORMAL, "Normal"), (waves.FAST, "Fast")):
            self.speed.add(key, text)
        self.speed.setAccessibleName("Speed")
        self.speed.picked.connect(self._on_waves_speed)
        self.speed_buttons = self.speed.buttons
        row(options, "Speed", "", self.speed)
        self._show_waves_choices()

        cards = group("Extras", "Each one is off until you turn it on, except telling you about a new version.")
        self.extra_boxes: dict[str, eg.ToggleSwitch] = {}
        self.extra_notes: dict[str, QLabel] = {}
        for key, text, about in _EXTRAS_SHOWN:
            toggle = switch(extra(settings, key), lambda on, k=key: self._on_extra(k, on))
            self.extra_boxes[key] = toggle
            if key == UPDATES:
                self.check_button = button(CHECK_NOW, self._on_update_button)
                note, words = row(cards, text, about, self.check_button, toggle)
                self.update_status = _label("", "caption", wrap=True)
                self.update_status.setOpenExternalLinks(True)
                self.update_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                self.update_status.hide()
                words.addSpacing(2)
                words.addWidget(self.update_status)
            else:
                note, _ = row(cards, text, about, toggle)
            self.extra_notes[key] = note
        outer.addStretch(1)

        self._footer = QWidget()
        buttons = QHBoxLayout(self._footer)
        buttons.setContentsMargins(24, 12, 24, 20)
        buttons.addStretch(1)
        done = QPushButton("Close")
        done.setProperty("accent", True)
        done.setCursor(Qt.CursorShape.PointingHandCursor)
        done.setDefault(True)
        done.clicked.connect(self.close)
        buttons.addWidget(done)
        frame = QVBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        frame.addWidget(scroll, 1)
        frame.addWidget(self._footer)
        self.set_theme(theme.DARK)
        self._fit_to_screen()

    def _fit_to_screen(self) -> None:
        """As tall as everything in it, but never taller than most of the screen: then it scrolls."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        room = screen.availableGeometry().height() * 0.86 if screen is not None else 800
        width = max(self.minimumWidth(), 600)
        tall = self._page.heightForWidth(width - 12)  # room for the scroll bar
        wanted = (tall if tall > 0 else self._page.sizeHint().height()) + self._footer.sizeHint().height()
        self.resize(width, int(min(wanted, room)))

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        eg.set_caption(self, self._tokens)

    def _on_new_password(self) -> None:
        self.password_label.setText(self._new_password())

    def _on_startup(self, on: bool) -> None:
        if not set_start_with_windows(on):
            self.startup_box.blockSignals(True)
            self.startup_box.setChecked(starts_with_windows())
            self.startup_box.blockSignals(False)

    # ---- the waves ----

    def _show_waves_choices(self) -> None:
        """The waves' controls as the settings are now."""
        name, background, wave = waves_colours(self._settings)
        custom = waves_colours_custom(self._settings)
        for key, swatch in self.swatches.items():
            colours = waves.PRESETS[key][1:] if key != waves.CUSTOM else custom
            swatch.set_picture(waves.swatch(*colours), colours[1])
            swatch.setChecked(key == name)
        self._colours_note.setText(waves.PRESETS[name][0] if name != waves.CUSTOM else "Your own colours")
        self.background_button.setIcon(waves.chip(background))
        self.waves_colour_button.setIcon(waves.chip(wave))
        self.speed.set_current(waves_speed(self._settings))
        self.waves_box.blockSignals(True)
        self.waves_box.setChecked(waves_on(self._settings))
        self.waves_box.blockSignals(False)
        self.waves_options.setEnabled(waves_on(self._settings))

    def _changed_waves(self) -> None:
        self._show_waves_choices()
        self.waves_changed.emit()

    def _on_waves(self, on: bool) -> None:
        self._settings.setValue(WAVES, on)
        self._changed_waves()

    def _on_waves_colours(self, name: str) -> None:
        self._settings.setValue(WAVES_COLOURS, name)
        self._changed_waves()

    def _on_waves_speed(self, speed: str) -> None:
        self._settings.setValue(WAVES_SPEED, speed)
        self._changed_waves()

    def _choose_colour(self, key: str) -> None:
        """Your own background or waves colour, starting from the colours shown now."""
        _, background, wave = waves_colours(self._settings)
        title = "Background colour" if key == WAVES_BACKGROUND else "Waves colour"
        colour = self.pick_colour(QColor(background if key == WAVES_BACKGROUND else wave), title)
        if not colour.isValid():
            return
        self._settings.setValue(WAVES_BACKGROUND, background)
        self._settings.setValue(WAVES_COLOUR, wave)
        self._settings.setValue(key, colour.name())
        self._settings.setValue(WAVES_COLOURS, waves.CUSTOM)
        self._changed_waves()

    # ---- the extras ----

    def _on_extra(self, key: str, on: bool) -> None:
        self._settings.setValue(key, on)
        self.extra_changed.emit(key, on)

    def set_extra_note(self, key: str, text: str) -> None:
        """Say something about an extra under it (that its shortcut is taken, say), or the usual words."""
        default = next(about for k, _, about in _EXTRAS_SHOWN if k == key)
        label = self.extra_notes[key]
        label.setText(text or default)
        label.setVisible(bool(text or default))

    def set_update_status(self, text: str, button: str = "", busy: bool = False) -> None:
        """What the last check found, or how the update is going. May hold a link (rich text). The
        button checks, unless it is given other words (Update now, Install now): then it updates."""
        self._update_text = text
        self.update_status.setText(eg.links(text, self._tokens))
        self.update_status.setVisible(bool(text))
        self._update_button_updates = bool(button)
        self.check_button.setText(button or CHECK_NOW)
        self.check_button.setEnabled(not busy)

    def _on_update_button(self) -> None:
        (self.update_now if self._update_button_updates else self.check_now).emit()

    def set_theme(self, t: theme.Theme) -> None:
        """EG's dark or light colours, or Windows' high contrast ones."""
        k = self._tokens = eg.tokens(t)
        eg.Painted.k = k
        self.setStyleSheet(eg.style_sheet(k))
        self.setPalette(eg.palette(k, self.palette()))
        if self.isVisible():
            eg.set_caption(self, k)
        self.update_status.setText(eg.links(self._update_text, k))
        for painted in self.findChildren(QWidget):
            if isinstance(painted, (eg.ToggleSwitch, eg.Swatch, eg.Segmented)):
                painted.update()

    def refresh(self) -> None:
        """The choices as they are now (they may have changed while it was closed)."""
        for toggle, on in (
            (self.close_toggle, bool(self._settings.value(CLOSE_TO_TRAY, True, bool))),
            (self.ended_toggle, bool(self._settings.value(TRAY_WHEN_ENDED, True, bool))),
            (self.intro_box, intro_on(self._settings)),
            (self.startup_box, starts_with_windows()),
            *((box, extra(self._settings, key)) for key, box in self.extra_boxes.items()),
        ):
            toggle.blockSignals(True)
            toggle.setChecked(on)
            toggle.blockSignals(False)
        self.password_label.setText(self._password())
        self._show_waves_choices()


__all__ = [
    "APP_NAME",
    "BATTERY",
    "CHECK_NOW",
    "EXTRAS",
    "FOLLOW_WINDOWS",
    "HOTKEY",
    "HOTKEY_TEXT",
    "RECORDING",
    "SCREENSHOT_TO_CLIPBOARD",
    "SHOW_TAPS",
    "SettingsDialog",
    "UPDATES",
    "WAVES",
    "WAVES_BACKGROUND",
    "WAVES_COLOUR",
    "WAVES_COLOURS",
    "WAVES_SPEED",
    "close_to_tray",
    "extra",
    "intro_on",
    "set_start_with_windows",
    "starts_with_windows",
    "tray_when_ended",
    "waves_colours",
    "waves_colours_custom",
    "waves_on",
    "waves_speed",
    "waves_style",
]
