"""What the user can choose: what closing does, what happens when mirroring ends, the AirPlay password,
the intro, starting with Windows, the waves behind the connect page, and the extras; and the window to
choose them in."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, QSettings, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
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


def _plain(text: str) -> str:
    """Words as the search compares them: any case, apostrophes and hyphens or not, colour or color."""
    text = text.casefold().replace("’", "").replace("'", "").replace("-", " ")
    return text.replace("colour", "color")


@dataclass
class _Row:
    title: str
    line: QWidget
    parting: Optional[QFrame]  # the hairline above it, after the group's first row
    words: str  # what the search finds it by, as _plain makes them


@dataclass
class _Group:
    box: QWidget  # the heading and its card
    title: str
    rows: list[_Row] = field(default_factory=list)


NOTHING_FOUND = "No settings match “{}”"
_SCROLL_BAR = 12  # its width, as eg's style sheet gives it

# Other words someone might search an extra by.
_SEARCH_ALSO = {
    RECORDING: "video capture",
    SCREENSHOT_TO_CLIPBOARD: "picture capture copy",
    SHOW_TAPS: "taps touches pointer mouse cursor presentation",
    BATTERY: "charge charging power",
    HOTKEY: "shortcut keyboard key",
    FOLLOW_WINDOWS: "theme dark mode light mode appearance",
    UPDATES: "updates upgrade check",
}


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

        # The title and the search stay where they are. Everything else scrolls when the screen is too
        # short for it all, except Close.
        self._header = QWidget(objectName="header")
        top = QHBoxLayout(self._header)
        top.setContentsMargins(24, 20, 24 + _SCROLL_BAR, 0)  # the search ends where the cards do
        top.setSpacing(16)
        top.addWidget(_label("Settings", "title"), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings")
        self.search.setAccessibleName("Search settings")
        self.search.setToolTip("Search settings (Ctrl+F)")
        self.search.setFixedWidth(256)
        self._search_icon = self.search.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        self._search_icon.triggered.connect(self._focus_search)
        self._clear = self.search.addAction(QIcon(), QLineEdit.ActionPosition.TrailingPosition)
        self._clear.setToolTip("Clear (Esc)")
        self._clear.setVisible(False)
        self._clear.triggered.connect(self.search.clear)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        top.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self, self._focus_search)

        page = QWidget(objectName="page")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 0, 24, 8)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._page, self._scroll = page, scroll
        # The rows keep their place when the scroll bar goes (as a search can make it): its room stays.
        scroll.verticalScrollBar().rangeChanged.connect(
            lambda _low, high: outer.setContentsMargins(24, 0, 24 if high > 0 else 24 + _SCROLL_BAR, 8)
        )
        self._groups: list[_Group] = []

        def group(title: str, about: str = "") -> QVBoxLayout:
            """A heading, and a card for the group's rows. The search hides both when nothing in it
            matches."""
            box = QWidget()
            column = QVBoxLayout(box)
            column.setContentsMargins(0, 22, 0, 0)
            column.setSpacing(0)
            column.addWidget(_label(title, "heading"))
            if about:
                column.addSpacing(2)
                column.addWidget(_label(about, "caption", wrap=True))
            column.addSpacing(8)
            card = eg.Card()
            body = QVBoxLayout(card)
            body.setContentsMargins(16, 4, 16, 4)
            body.setSpacing(0)
            column.addWidget(card)
            outer.addWidget(box)
            self._groups.append(_Group(box, title))
            return body

        def add_row(body: QVBoxLayout, line: QWidget, title: str, words: str) -> None:
            """A row of the latest group, parted from the one before by a hairline. The search finds it by
            its group's name, its title and ``words``."""
            current = self._groups[-1]
            parting = None
            if current.rows:
                parting = eg.hline()
                body.addWidget(parting)
            body.addWidget(line)
            current.rows.append(_Row(title, line, parting, _plain(f"{current.title} {title} {words}")))

        def row(
            body: QVBoxLayout, title: str, about: str = "", *controls: QWidget, also: str = ""
        ) -> tuple[QLabel, QVBoxLayout]:
            """A setting: its name and what it does on the left, its controls on the right. ``also``: other
            words someone might search for it by."""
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
            add_row(body, line, title, f"{about} {also}")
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
            also="tray background minimise minimize exit",
        )
        self.ended_toggle = switch(
            bool(settings.value(TRAY_WHEN_ENDED, True, bool)), lambda on: settings.setValue(TRAY_WHEN_ENDED, on)
        )
        row(
            cards,
            "Go to the notification area when mirroring stops",
            "The window opens again when the phone starts mirroring.",
            self.ended_toggle,
            also="tray hide minimise minimize",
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
        add_row(cards, line, "AirPlay password", f"New password code {self.password_note.text()}")

        cards = group("Starting")
        self.intro_box = switch(intro_on(settings), lambda on: settings.setValue(INTRO, on))
        row(
            cards,
            "Play the intro when it starts",
            "",
            button("Play it now", show_intro),
            self.intro_box,
            also="animation opening",
        )
        self.startup_box = switch(starts_with_windows(), self._on_startup)
        row(
            cards,
            "Start with Windows",
            "In the notification area, without the window.",
            self.startup_box,
            also="startup sign in log in login boot automatically tray",
        )

        cards = group("Waves")
        self.waves_box = switch(waves_on(settings), self._on_waves)
        row(
            cards,
            "Waves on the connect page",
            "They move only while that page is open, and stand still when Windows' animation effects are off. "
            "With high contrast, the page is plain.",
            self.waves_box,
            also="background",
        )
        self.waves_options = QWidget()
        options = QVBoxLayout(self.waves_options)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(0)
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
        presets = " ".join(names[0] for names in waves.PRESETS.values())
        self._colours_note, _ = row(options, "Colours", " ", swatches, also=f"{presets} theme")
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
            also="custom pick",
        )
        self.speed = eg.Segmented()
        for key, text in ((waves.SLOW, "Slow"), (waves.NORMAL, "Normal"), (waves.FAST, "Fast")):
            self.speed.add(key, text)
        self.speed.setAccessibleName("Speed")
        self.speed.picked.connect(self._on_waves_speed)
        self.speed_buttons = self.speed.buttons
        row(options, "Speed", "", self.speed, also="slow normal fast animation")
        self._show_waves_choices()

        cards = group("Extras", "Each one is off until you turn it on, except telling you about a new version.")
        self.extra_boxes: dict[str, eg.ToggleSwitch] = {}
        self.extra_notes: dict[str, QLabel] = {}
        for key, text, about in _EXTRAS_SHOWN:
            toggle = switch(extra(settings, key), lambda on, k=key: self._on_extra(k, on))
            self.extra_boxes[key] = toggle
            also = _SEARCH_ALSO.get(key, "")
            if key == UPDATES:
                self.check_button = button(CHECK_NOW, self._on_update_button)
                note, words = row(cards, text, about, self.check_button, toggle, also=also)
                self.update_status = _label("", "caption", wrap=True)
                self.update_status.setOpenExternalLinks(True)
                self.update_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                self.update_status.hide()
                words.addSpacing(2)
                words.addWidget(self.update_status)
            else:
                note, _ = row(cards, text, about, toggle, also=also)
            self.extra_notes[key] = note

        # What the search says when nothing matches.
        self._nothing = QWidget()
        column = QVBoxLayout(self._nothing)
        column.setContentsMargins(0, 56, 0, 0)
        column.setSpacing(0)
        self._nothing_icon = QLabel()
        self._nothing_icon.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(self._nothing_icon)
        column.addSpacing(12)
        self.nothing_found = _label("", "subtitle", wrap=True)
        self.nothing_found.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(self.nothing_found)
        column.addSpacing(4)
        hint = _label("Check the spelling, or try other words.", "secondary", wrap=True)
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(hint)
        self._nothing.hide()
        outer.addWidget(self._nothing)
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
        frame.addWidget(self._header)
        frame.addWidget(scroll, 1)
        frame.addWidget(self._footer)
        self.set_theme(theme.DARK)
        self._fit_to_screen()

    def _fit_to_screen(self) -> None:
        """As tall as everything in it, but never taller than most of the screen: then it scrolls."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        room = screen.availableGeometry().height() * 0.86 if screen is not None else 800
        width = max(self.minimumWidth(), 600)
        tall = self._page.heightForWidth(width - _SCROLL_BAR)  # room for the scroll bar
        wanted = (
            (tall if tall > 0 else self._page.sizeHint().height())
            + self._header.sizeHint().height()
            + self._footer.sizeHint().height()
        )
        self.resize(width, int(min(wanted, room)))

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        eg.set_caption(self, self._tokens)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self.search.clear()  # it opens again with every setting

    # ---- the search ----

    def _focus_search(self) -> None:
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        """In the search, Esc empties it before it closes the window, and Enter goes to the first match
        instead of closing the window."""
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            if key == Qt.Key.Key_Escape and self.search.text():
                self.search.clear()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._go_to_first_match()
                return True
        return super().eventFilter(watched, event)

    def _go_to_first_match(self) -> None:
        for group in self._groups:
            for found in group.rows:
                if not found.line.isVisibleTo(self):
                    continue
                for control in found.line.findChildren(QWidget):
                    if control.isVisibleTo(self) and control.isEnabled() and control.focusPolicy() & Qt.FocusPolicy.TabFocus:
                        control.setFocus(Qt.FocusReason.TabFocusReason)
                        self._scroll.ensureWidgetVisible(control)
                        return

    def _filter(self, text: str) -> None:
        """Only the settings whose words hold every word searched for; their groups' headings with them."""
        wanted = _plain(text).split()
        self._clear.setVisible(bool(text))
        found = 0
        for group in self._groups:
            earlier = False  # a row of this group is shown above
            for each in group.rows:
                shown = all(word in each.words for word in wanted)
                each.line.setVisible(shown)
                if each.parting is not None:
                    each.parting.setVisible(shown and earlier)
                earlier = earlier or shown
                found += shown
            group.box.setVisible(earlier)
        if not found:
            self.nothing_found.setText(NOTHING_FOUND.format(text.strip()))
            colour = self._tokens.text2 if self._tokens.contrast else self._tokens.text3
            self._nothing_icon.setPixmap(eg.glyph(eg.SEARCH, colour).pixmap(QSize(40, 40), self.devicePixelRatioF()))
        self._nothing.setVisible(not found)
        self._scroll.verticalScrollBar().setValue(0)

    def shown(self) -> list[str]:
        """The settings shown now, by their titles."""
        return [each.title for group in self._groups for each in group.rows if each.line.isVisibleTo(self)]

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
        dim = k.text2 if k.contrast else k.text3  # high contrast's dim colour is for what is unavailable
        self._search_icon.setIcon(eg.glyph(eg.SEARCH, dim))
        self._clear.setIcon(eg.glyph(eg.CLEAR, k.text2))
        if self.search.text():
            self._filter(self.search.text())  # the empty state's icon in the new colours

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
