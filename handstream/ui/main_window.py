"""The window: setup steps until the phone is streaming, then the phone with its controls."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from PySide6.QtCore import (
    QBuffer,
    QEvent,
    QIODevice,
    QMimeData,
    QPoint,
    QProcess,
    QRect,
    QRectF,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QIcon,
    QIconEngine,
    QImage,
    QPainter,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..backends.base import BatteryLevel, Button, Capability, ClipboardContent, Phase, PhoneInfo, Status, StreamInfo
from ..core import keymap, ocr
from ..core.hotkey import GlobalHotkey
from ..core.session import Exact, Quality, Session, Stats
from ..core.updates import (
    UpdateChecker,
    UpdateDownloader,
    due,
    is_newer,
    release_page,
    run_installer,
)
from . import theme, title_row
from .fonts import ui_font, use_everywhere
from .preferences import (
    APP_NAME,
    BATTERY,
    EXTRAS,
    FOLLOW_WINDOWS,
    HOTKEY,
    HOTKEY_TEXT,
    RECORDING,
    SCREENSHOT_TO_CLIPBOARD,
    SHOW_TAPS,
    TRAY_HINT_SHOWN,
    UPDATES,
    SettingsDialog,
    close_to_tray,
    extra,
    tray_when_ended,
    waves_style,
)
from .title_row import TITLE_HEIGHT, TitleRow
from .video_view import VideoView, is_controls_key
from .waves import WavesBackground

logger = logging.getLogger(__name__)

# Windows' message while a window edge is dragged, and which edge (WMSZ_*).
WM_SIZING = 0x0214
_LEFT, _RIGHT, _TOP, _TOP_LEFT, _TOP_RIGHT, _BOTTOM, _BOTTOM_LEFT, _BOTTOM_RIGHT = range(1, 9)


def keep_aspect(
    rect: tuple[int, int, int, int], edge: int, extra: tuple[int, int], aspect: float
) -> tuple[int, int, int, int]:
    """The window rectangle (left, top, right, bottom) a drag of ``edge`` asks for, changed so the
    picture keeps its shape. ``extra`` is the room the window has besides the picture (frame, title
    bar, controls); ``aspect`` is the picture's width over its height. The opposite edge stays put."""
    left, top, right, bottom = rect
    width = max(1, right - left - extra[0])
    height = max(1, bottom - top - extra[1])
    if edge in (_LEFT, _RIGHT):
        height = round(width / aspect)
    elif edge in (_TOP, _BOTTOM):
        width = round(height * aspect)
    elif round(width / aspect) >= height:  # a corner: whichever way it was pulled further
        height = round(width / aspect)
    else:
        width = round(height * aspect)
    if edge in (_LEFT, _TOP_LEFT, _BOTTOM_LEFT):
        left = right - width - extra[0]
    else:
        right = left + width + extra[0]
    if edge in (_TOP, _TOP_LEFT, _TOP_RIGHT):
        top = bottom - height - extra[1]
    else:
        bottom = top + height + extra[1]
    return left, top, right, bottom

# Windows tells every window when its colours or its light or dark change.
WM_SETTINGCHANGE, WM_SYSCOLORCHANGE, WM_THEMECHANGED = 0x001A, 0x0015, 0x031A
LOW_BATTERY = 20  # percent: at or below this, one warning, until it is charged again
RECORD_GLYPH = 0xE7C8
UPDATE_CHECKED_AT, UPDATE_TOLD = "update_checked_at", "update_told"
UPDATE_INSTALLING = "update_installing"  # the version whose installer closed the app, until it opens again
_FIRST_UPDATE_CHECK_MS = 10_000  # after starting, so starting stays quick
_UPDATED_NOTE_MS = 15_000  # how long the connect page says the update is in
_CLEAN_UP_MS = 60_000  # after an update, when its installer has surely finished


def battery_glyph(level: BatteryLevel) -> int:
    """Segoe Fluent Icons' battery, filled to the nearest tenth; with a plug while charging."""
    tenth = min(10, max(0, round(level.percent / 10)))
    if level.charging:
        return 0xE85A + tenth if tenth <= 8 else (0xE83E if tenth == 9 else 0xEA93)
    return 0xE850 + tenth if tenth < 10 else 0xE83F


def show_in_folder(path: Path) -> None:
    """Open the file's folder in File Explorer, with the file selected."""
    process = QProcess()
    process.setProgram("explorer.exe")
    if sys.platform == "win32":
        process.setNativeArguments(f'/select,"{path}"')
    else:
        process.setArguments([str(path.parent)])
    if not process.startDetached():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


def clock(seconds: float) -> str:
    """0:42, 12:05, 1:02:09."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"

# (phase) -> title, body, button label, note
PAGES: dict[Phase, tuple[str, str, str, str]] = {
    Phase.SEARCHING: (
        "Connect your iPhone",
        "Plug it into this PC with a USB cable that carries data, then unlock it.",
        "",
        "Wi-Fi is off: Handstream only uses the cable. Turn on Wi-Fi with the button on the right once connected.",
    ),
    Phase.NEEDS_TRUST: (
        "Trust this PC",
        "Unlock the iPhone. Tap Trust on the message it shows, then enter your passcode on the phone.",
        "",
        "You can undo this later: Settings > General > Transfer or Reset iPhone > Reset > "
        "Reset Location & Privacy.",
    ),
    Phase.NEEDS_UNLOCK: ("Unlock the iPhone", "Enter your passcode on the phone to continue.", "", ""),
    Phase.NEEDS_DEVELOPER_MODE: (
        "Turn on Developer Mode",
        "On the iPhone, open Settings > Privacy & Security > Developer Mode and turn it on. The phone "
        "restarts; unlock it and tap Turn On.\n\nIf you do not see Developer Mode there, use the button below first.",
        "Show the Developer Mode switch",
        "Why it is needed: the Apple services that let a computer see and control the screen only run in this "
        "mode. What it changes: it lowers some of iOS's protections. A computer you have trusted can do more with "
        "the phone over the cable, and apps signed for development can run. Turn it off again in the same place "
        "when you are done.",
    ),
    Phase.NEEDS_DEVELOPER_IMAGE: (
        "Install Apple's developer image",
        "Screen sharing is part of a small Apple package (about 20 MB) that Xcode normally installs. Handstream can "
        "install it for you.",
        "Install it",
        "It is downloaded from the public DeveloperDiskImage project on GitHub, and Apple's signing server "
        "approves it for your phone, which involves sending Apple the phone's chip identifier. The iPhone checks "
        "Apple's signature and refuses anything altered. It is not an app, and it only works while Developer "
        "Mode is on.",
    ),
    Phase.WAITING_FOR_AIRPLAY: (
        "Mirror with AirPlay",
        "On the iPhone, open Control Center, tap Screen Mirroring, and choose Handstream. Enter this password "
        "when the phone asks for it.",
        "",
        "AirPlay shows the screen and plays the sound; clicking, typing and the phone's clipboard need the cable "
        "mode. The phone and this PC must be on the same network. If Handstream is missing from the list, allow "
        "uxplay.exe in Windows Firewall when it asks.",
    ),
    Phase.CONNECTING: ("Connecting", "", "", ""),
    Phase.BLOCKED: ("Screen sharing is paused", "", "", ""),
    Phase.FAILED: ("That did not work", "", "", "Trying again automatically."),
    Phase.CLOSED: ("Disconnected", "", "", ""),
}


_GAMUTS = {"displayP3": "Display P3", "sRGB": "sRGB", "extendedSRGB": "Extended sRGB"}


def phone_details(info: Optional[PhoneInfo], stream: Optional[StreamInfo], monitor_hz: Optional[float]) -> str:
    """What the info button shows. Plain text, one fact per line."""
    if info is None:
        return "No phone is connected."
    lines = [f"{info.model_name} ({info.model})" if info.marketing_name and info.marketing_name != info.model else info.model]
    lines.append(f"iOS {info.os_version}")
    lines.append("")
    if info.screen_size:
        screen = f"Screen: {info.screen_size[0]} × {info.screen_size[1]}"
        if info.refresh_rate:
            screen += f" at {info.refresh_rate:g} Hz"
        lines.append(screen)
    if info.color_gamut:
        lines.append(f"Colour: {_GAMUTS.get(info.color_gamut, info.color_gamut)}")
    if info.diagonal_inches:
        lines.append(f"Size: {info.diagonal_inches:.1f}-inch")
    if stream is not None:
        lines.append(
            f"Stream from the phone: {stream.width} × {stream.height} at {stream.fps:g} fps,"
            f" up to {stream.max_bitrate / 1e6:.1f} Mbps"
        )
    else:
        lines.append("Stream from the phone: not started")
    if monitor_hz:
        lines.append(f"This PC's monitor: {monitor_hz:.0f} Hz")
    if stream is not None and info.refresh_rate and stream.fps and info.refresh_rate > stream.fps:
        lines.append("")
        lines.append(
            f"The phone streams at most {stream.fps:g} fps over its screen-sharing service, "
            f"even though its screen runs at {info.refresh_rate:g} Hz."
        )
    return "\n".join(lines)


def icon_font() -> str:
    families = QFontDatabase.families()
    return "Segoe Fluent Icons" if "Segoe Fluent Icons" in families else "Segoe MDL2 Assets"


PIN, PINNED = 0xE718, 0xE841  # Segoe Fluent Icons: the pin, and the pin pressed in


class Glyph(QIconEngine):
    """A Segoe Fluent Icons glyph (or a few letters) painted as an icon, in the colour of its state:
    a step dimmer than text at rest, white under the pointer, blue when on, faint when unavailable.

    Painted without sub-pixel smoothing: as text, Windows' ClearType gave the icons colour fringes.
    """

    REST, HOVER, ON, DISABLED = theme.DARK.icon, theme.DARK.icon_hover, theme.DARK.icon_on, theme.DARK.icon_off
    RECORD = theme.DARK.record  # "on" for the record button, and for a low battery

    @classmethod
    def use(cls, t: theme.Theme) -> None:
        cls.REST, cls.HOVER, cls.ON, cls.DISABLED, cls.RECORD = t.icon, t.icon_hover, t.icon_on, t.icon_off, t.record

    def __init__(self, glyph: int = 0, letters: str = "", record: bool = False) -> None:
        super().__init__()
        self._glyph, self._letters, self._record = glyph, letters, record

    def clone(self) -> "Glyph":
        return Glyph(self._glyph, self._letters, self._record)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        if mode == QIcon.Mode.Disabled:
            colour = self.DISABLED
        elif state == QIcon.State.On:
            colour = self.RECORD if self._record else self.ON
        elif mode in (QIcon.Mode.Active, QIcon.Mode.Selected):
            colour = self.HOVER
        else:
            colour = self.REST
        if self._letters:
            font = ui_font(max(1, round(rect.height() * 0.78)), QFont.Weight.DemiBold)
        else:
            font = QFont(icon_font())
            font.setPixelSize(max(1, min(rect.width(), rect.height())))
        font.setStyleStrategy(QFont.StyleStrategy(QFont.StyleStrategy.NoFontMerging | QFont.StyleStrategy.NoSubpixelAntialias))
        painter.save()
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        painter.setFont(font)
        painter.setPen(QColor(colour))
        painter.drawText(QRectF(rect).adjusted(-4, -4, 4, 4), Qt.AlignmentFlag.AlignCenter, self._letters or chr(self._glyph))
        painter.restore()

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State, scale: float) -> QPixmap:
        pixmap = QPixmap(round(size.width() * scale), round(size.height() * scale))
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, QRect(QPoint(0, 0), size), mode, state)
        painter.end()
        return pixmap


def glyph_icon(glyph: int = 0, letters: str = "", record: bool = False) -> QIcon:
    return QIcon(Glyph(glyph, letters, record))
SETUP_SIZE = QSize(560, 780)  # the window before a phone is mirrored


SETTINGS_GLYPH = 0xE713


class SetupPage(QWidget):
    action = Signal()
    switch_mode = Signal()
    update_now = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("body")
        # Made first, so everything else is drawn over it.
        self.waves = WavesBackground(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(40, 40, 40, 40)
        outer.addStretch(2)
        self._title = QLabel(objectName="title", wordWrap=True)
        self._text = QLabel(objectName="text", wordWrap=True)
        self._button = QPushButton()
        self._button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._button.clicked.connect(self.action)
        self._note = QLabel(objectName="note", wordWrap=True)
        self._switch = QPushButton(objectName="link")
        self._switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self._switch.clicked.connect(self.switch_mode)
        # A new version, and how its update is going: under everything else, until there is none.
        self.update_line = QWidget()
        lines = QVBoxLayout(self.update_line)
        lines.setContentsMargins(0, 6, 0, 0)
        lines.setSpacing(0)
        self.update_text = QLabel(objectName="muted", wordWrap=True)
        self.update_button = QPushButton(objectName="link")
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.clicked.connect(self.update_now)
        policy = self.update_button.sizePolicy()
        policy.setRetainSizeWhenHidden(True)  # the page stays put while the link comes and goes
        self.update_button.setSizePolicy(policy)
        lines.addWidget(self.update_text)
        lines.addWidget(self.update_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.update_line.hide()
        # The words sit in a column of their own, at most 440 wide, in the middle of the page. Being
        # a widget, the column is measured at the width it is drawn at, so no line is ever cut off.
        box = QWidget()
        box.setMaximumWidth(440)
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(14)
        for widget in (self._title, self._text, self._button, self._note, self._switch, self.update_line):
            align = Qt.AlignmentFlag.AlignLeft if widget in (self._button, self._switch) else Qt.AlignmentFlag(0)
            column.addWidget(widget, 0, align)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(box, 6)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(3)
        self._box = box  # the waves fade out behind it
        box.installEventFilter(self)

    def show_status(self, status: Status) -> None:
        title, text, button, note = PAGES.get(status.phase, ("", "", "", ""))
        self._title.setText(title)
        self._text.setText("\n\n".join(t for t in (text, status.detail) if t))
        self._button.setText(button)
        self._button.setVisible(bool(button))
        self._note.setText(note)
        self._note.setVisible(bool(note))

    def set_switch_text(self, text: str) -> None:
        self._switch.setText(text)
        self._switch.setVisible(bool(text))

    def show_update(self, text: str, button: str = "") -> None:
        """A word about a new version, and what a click on the link below it does; nothing hides it."""
        self.update_text.setText(text)
        self.update_button.setText(button)
        self.update_button.setVisible(bool(button))
        self.update_line.setVisible(bool(text))

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self.waves.setGeometry(self.rect())

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if watched is self._box and event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self.waves.set_clear([self._box.geometry()])
        return super().eventFilter(watched, event)


class MainWindow(QMainWindow):
    closed = Signal()  # really closed, not to the notification area
    _words_found = Signal(object, object, object)  # Exact, words, size
    _selection_failed = Signal(str)
    _saved = Signal(str, object, object)  # message, the file (or None), the picture (or None)
    _paste_ready = Signal(bool)

    def __init__(
        self,
        session: Session,
        settings: QSettings,
        clipboard: Any = None,
        modes: Optional[Callable[[str], tuple[Any, Any]]] = None,
        tray: bool = False,
        demo: bool = False,
        update_checker: Optional[Any] = None,
        update_downloader: Optional[Any] = None,
    ) -> None:
        super().__init__()
        use_everywhere(QGuiApplication.instance())  # EG Tessel, for what no style sheet reaches too
        self._modes = modes  # mode name -> (main connection, capture connection) factories
        self._demo = demo
        # The system clipboard, unless a test hands in its own.
        self._clipboard = clipboard if clipboard is not None else QGuiApplication.clipboard()
        self._session = session
        self._settings = settings
        self._phase = Phase.SEARCHING
        # The rail and the strip can be hidden (H or Esc). Full screen hides them too, and keeps its
        # own choice, so leaving full screen brings back the window as it was.
        self._controls_hidden = settings.value("controls_hidden", False, bool)
        self._full_screen_controls = False
        self._sized_for: Optional[tuple[int, int]] = None
        # The window as it was for the setup page, before it took the phone's shape: it goes back to
        # that when mirroring ends.
        self._setup_size, self._setup_maximized, self._setup_kept = SETUP_SIZE, False, False
        self._closing = False  # once closed, the connection's last news must not bring it back
        self._quitting = False  # closing quits, whatever the settings say
        self.ended_for_windows = False  # Windows ended the session: nothing waits
        self._in_tray = False  # hidden in the notification area, ready for the phone
        self._paused = False  # the cable connection stopped while hidden; it starts again on opening
        self._restarting = False  # this window restarted the connection: its stream ending is no news
        self._settings_dialog: Optional[SettingsDialog] = None
        self._intro: Optional[Any] = None
        # A moment's interruption over the cable is not the end of mirroring.
        self._end_timer = QTimer(self, singleShot=True, interval=1500)
        self._end_timer.timeout.connect(self._ended_for_good)
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="ocr")
        self._theme = theme.DARK
        self._battery: Optional[BatteryLevel] = None
        self._low_warned = False
        self._hotkey: Optional[GlobalHotkey] = None
        self._hotkey_note = ""
        self._recording_problem = ""
        self._message_action: Optional[Callable[[], None]] = None  # what a click on the notification does
        # A new version: asked about once a day, by the installed app only (a copy run from its source
        # code is a developer's, kept up to date with git). Check now in the settings works in both.
        self.auto_update_checks = bool(getattr(sys, "frozen", False))
        self._updates = update_checker if update_checker is not None else UpdateChecker()
        self._update_asked = False
        self._update_status = ""  # what the last check said
        self._new_version: Optional[str] = None
        # Update now downloads the new version's installer, checks it and starts it; then the app
        # closes, and the installer opens it again. Only an installed copy installs; one run from its
        # source code opens the release's page instead.
        self.installs_updates = bool(getattr(sys, "frozen", False))
        self._downloader = update_downloader if update_downloader is not None else UpdateDownloader()
        self._run_installer = run_installer  # a test hands in its own
        self._update_progress: Optional[int] = None  # percent, while downloading
        self._update_ready: Optional[Path] = None  # the downloaded and checked installer
        self._update_error = ""
        self._update_page_helps = True  # whether GitHub's release page is offered after a failure
        self._updated_note = ""  # the update that was just installed, for a moment
        self.setWindowTitle(APP_NAME)

        self.view = VideoView(session)
        self._setup = SetupPage()
        self._pages = QStackedWidget()
        self._pages.addWidget(self._setup)
        self._pages.addWidget(self.view)

        body = QWidget(objectName="body")
        outer = QVBoxLayout(body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(0)
        row.addWidget(self._pages, 1)
        self._rail = self._build_rail()
        row.addWidget(self._rail)
        outer.addLayout(row, 1)
        self._strip = self._build_strip()
        outer.addWidget(self._strip)
        self.setCentralWidget(body)
        self._outer = outer
        # In place of Windows' title bar: the title and the window's buttons, over the page's own
        # background. While mirroring, the phone and the controls start below it.
        self._title_row = TitleRow(body, APP_NAME, glyph_icon(SETTINGS_GLYPH))
        self._title_row.minimize.clicked.connect(self.showMinimized)
        self._title_row.maximize.clicked.connect(self._toggle_maximized)
        self._title_row.close_button.clicked.connect(self.close)
        self._title_row.gear.clicked.connect(self.show_settings)
        body.installEventFilter(self)  # the row follows the window's width
        self._set_controls_visible(False)

        session.status_changed.connect(self._on_status)
        session.connected.connect(self._on_connected)
        session.clipboard_received.connect(self._on_phone_clipboard)
        session.notice.connect(self._toast)
        session.stats_changed.connect(self._on_stats)
        session.rotation_changed.connect(self._on_rotation)
        session.frame_ready.connect(self._fit_once)
        self._setup.action.connect(self._on_setup_action)
        self._setup.switch_mode.connect(self._switch_mode)
        self.view.paste_requested.connect(self._paste)
        self.view.select_requested.connect(self._start_selection)
        self.view.selection_ended.connect(lambda: self._select_button.setChecked(False))
        self.view.text_selected.connect(self._on_text_selected)
        self.view.shortcut.connect(self._on_shortcut)
        self.view.controls_toggled.connect(self._toggle_controls)
        self.view.full_screen_requested.connect(self._toggle_full_screen)
        # With the controls hidden, a pin floats over the picture while the mouse is over it.
        self._float_pin = self._tool(PIN, "Keep this window on top", self._set_on_top, True)
        self._float_pin.setObjectName("float")
        self._float_pin.setFixedSize(32, 32)
        self._float_pin.setParent(self.view)
        self._float_pin.hide()
        self._float_timer = QTimer(self, singleShot=True, interval=2500)
        self._float_timer.timeout.connect(self._fade_float)
        self.view.installEventFilter(self)
        self._words_found.connect(self._on_words)
        self._selection_failed.connect(self._on_selection_failed)
        self._saved.connect(self._on_saved)
        self._paste_ready.connect(self._on_paste_ready)
        session.battery_changed.connect(self._on_battery)
        session.recording_finished.connect(self._on_recording_finished)
        session.recording_failed.connect(self._on_recording_failed)
        self._updates.finished.connect(self._on_update_result)
        self._downloader.progress.connect(self._on_update_progress)
        self._downloader.finished.connect(self._on_update_downloaded)
        self._downloader.failed.connect(self._on_update_failed)
        self._setup.update_now.connect(self.update_now)
        self._update_timer = QTimer(self, interval=3600 * 1000)  # whether a day has passed, each hour
        self._update_timer.timeout.connect(self._check_for_updates_if_due)
        self._theme_timer = QTimer(self, singleShot=True, interval=300)  # Windows sends a few at once
        self._theme_timer.timeout.connect(self._follow_windows)
        self._record_timer = QTimer(self, interval=500)
        self._record_timer.timeout.connect(self._show_recording_time)

        self._sync_button.setChecked(settings.value("clipboard_from_phone", True, bool))
        self._wifi_button.setChecked(settings.value("wireless", False, bool))
        sound = settings.value("sound_on_pc", True, bool)
        self._sound_button.setChecked(sound)
        session.set_audio(sound)

        on_top = settings.value("always_on_top", False, bool)
        self._set_on_top(on_top)
        try:
            quality = Quality(settings.value("quality", Quality.AUTO.value))
        except ValueError:
            quality = Quality.AUTO
        self._quality_buttons[quality].setChecked(True)
        session.set_quality(quality)
        self.resize(SETUP_SIZE)
        self._tray = self._build_tray() if tray else None
        self._update_switch_text()
        self._setup.show_status(Status(Phase.SEARCHING))
        self.apply_theme()
        for key in EXTRAS:
            if key != FOLLOW_WINDOWS:  # done just above
                self._apply_extra(key, extra(settings, key), starting=True)
        self._update_tray()
        QTimer.singleShot(0, self._after_update)

    # ---- building -----------------------------------------------------------------------------

    def _tool(self, glyph: int, tip: str, action: Any, checkable: bool = False) -> QToolButton:
        button = QToolButton()
        button.setFixedSize(36, 36)
        button.setIcon(glyph_icon(glyph))
        button.setIconSize(QSize(16, 16))
        button.setAutoRaise(True)  # the icon brightens under the pointer
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.setCheckable(checkable)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(action)
        return button

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame(objectName="divider")
        line.setFixedSize(24, 9)  # a 1 px hairline with 4 px of room above and below
        return line

    def _build_rail(self) -> QWidget:
        rail = QWidget(objectName="rail")
        rail.setFixedWidth(52)
        column = QVBoxLayout(rail)
        column.setContentsMargins(8, 10, 8, 10)
        column.setSpacing(4)
        s = self._session
        self._select_button = self._tool(0xE7E6, "Highlight text to copy (Alt+T, or Alt+drag)", self._toggle_selection, True)
        self._sync_button = self._tool(
            0xE8C8, "Copy on the phone, paste on this PC", self._on_sync_toggled, True
        )
        self._pin_button = self._tool(PIN, "Keep this window on top", self._set_on_top, True)
        self._wifi_button = self._tool(
            0xE701,
            "Also connect over Wi-Fi when the cable is out.\nNeeds the cable once to set up. While on, Handstream "
            "listens for the phone's announcements on your network.",
            self._on_wireless_toggled,
            True,
        )
        self._sound_button = self._tool(0xE7F3, "Play the phone's sound on this PC.\nThe phone sends full sound at any volume except zero, so you can turn it right down on the phone.", self._on_sound_toggled, True)
        self._pixels_button = self._tool(0, "Actual pixels, one to one (Alt+1)", self._toggle_pixels, True)
        self._pixels_button.setIcon(glyph_icon(letters="1:1"))  # what viewers call it; no glyph says it
        self._pixels_button.setIconSize(QSize(24, 16))
        self._mode_button = self._tool(0xEC15, "", self._switch_mode)
        self._hide_button = self._tool(0xED1A, "Hide controls (Esc shows them again)", self._toggle_controls)
        self._delay_button = self._tool(0xE916, "How far behind the phone AirPlay runs", self._show_delay_menu)
        keys = [
            self._tool(0xE80F, "Home (Alt+H, or middle click)", lambda: s.button(Button.HOME)),
            self._tool(0xE7C4, "App switcher (Alt+A)", self._app_switcher),
            self._tool(0xE72E, "Lock or wake (Alt+L)", lambda: s.button(Button.LOCK)),
        ]
        sides = [
            self._tool(0xE995, "Volume up", lambda: s.button(Button.VOLUME_UP)),
            self._tool(0xE993, "Volume down", lambda: s.button(Button.VOLUME_DOWN)),
            self._tool(0xE7AD, "Rotate (Alt+R)", lambda: s.rotate(True)),
        ]
        paste = self._tool(0xE77F, "Paste this PC's clipboard on the phone (Ctrl+V)", self._paste)
        self._record_button = self._tool(RECORD_GLYPH, "Record the screen and sound (Alt+V)", self._toggle_recording, True)
        self._record_button.setObjectName("record")
        self._record_button.setIcon(glyph_icon(RECORD_GLYPH, record=True))
        self._record_button.hide()
        # Buttons by what they need from the phone. Where it can never do it (AirPlay), they don't show.
        self._needs = {Capability.TOUCH: [*keys, *sides, paste, self._sync_button, self._wifi_button]}
        # At the top, what acts on the phone; at the bottom, how this window and Handstream behave.
        top = [
            keys,
            sides,
            [
                self._select_button,
                paste,
                self._tool(0xE722, "Save a screenshot (Alt+S)", self._save_screenshot),
                self._record_button,
            ],
        ]
        bottom = [
            [
                self._pixels_button,
                self._tool(0xE740, "Full screen (F11; Esc leaves it)", self._toggle_full_screen),
                self._hide_button,
                self._pin_button,
            ],
            [
                self._sound_button,
                self._sync_button,
                self._wifi_button,
                self._delay_button,
                self._mode_button,
                self._tool(0xE946, "About this phone and its stream (Alt+I)", self._show_details),
                self._tool(SETTINGS_GLYPH, "Settings", self.show_settings),
            ],
        ]
        self._rail_sections: list[list[tuple[Optional[QFrame], list[QToolButton]]]] = []
        for groups in (top, bottom):
            section = []
            for i, group in enumerate(groups):
                line = self._divider() if i else None
                if line is not None:
                    column.addWidget(line, 0, Qt.AlignmentFlag.AlignHCenter)
                for button in group:
                    column.addWidget(button)
                section.append((line, group))
            self._rail_sections.append(section)
            if groups is top:
                column.addStretch(1)
        return rail

    def _tidy_rail(self) -> None:
        """A hairline only between two groups that both show something."""
        for section in self._rail_sections:
            above = False
            for line, group in section:
                showing = any(not button.isHidden() for button in group)
                if line is not None:
                    line.setVisible(above and showing)
                above = above or showing

    def _build_strip(self) -> QWidget:
        strip = QWidget(objectName="strip")
        strip.setFixedHeight(38)
        row = QHBoxLayout(strip)
        row.setContentsMargins(10, 0, 10, 0)
        row.setSpacing(10)
        self._pill = QLabel("", objectName="pill")
        self._pill.setFixedHeight(22)
        self._numbers = QLabel("", objectName="muted")
        row.addWidget(self._pill)
        row.addWidget(self._numbers)
        row.addStretch(1)
        self._battery_icon = QLabel()
        self._battery_icon.setFixedSize(20, 16)
        self._battery_text = QLabel("", objectName="muted")
        battery = QHBoxLayout()
        battery.setSpacing(4)
        battery.addWidget(self._battery_icon)
        battery.addWidget(self._battery_text)
        row.addLayout(battery)
        row.addSpacing(6)
        for widget in (self._battery_icon, self._battery_text):
            widget.hide()
        # The quality switch: EG's segmented control, the chosen one a lighter pill in a well.
        well = QFrame(objectName="well")
        well.setFixedHeight(26)
        choices = QHBoxLayout(well)
        choices.setContentsMargins(2, 2, 2, 2)
        choices.setSpacing(2)
        row.addWidget(well)
        self._quality_group = QButtonGroup(self)
        self._quality_buttons: dict[Quality, QToolButton] = {}
        for quality, label, tip in (
            (Quality.AUTO, "Auto", "Live video while things move; pixel-exact wherever the screen is still"),
            (Quality.SMOOTH, "Smooth", "Live video only"),
            (Quality.EXACT, "Exact", "Lossless captures only: pixel-exact, at a low frame rate"),
        ):
            button = QToolButton(objectName="seg")
            button.setFixedHeight(20)
            button.setText(label)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.clicked.connect(lambda _=False, q=quality: self._set_quality(q))
            self._quality_group.addButton(button)
            self._quality_buttons[quality] = button
            choices.addWidget(button)
        return strip

    def _set_controls_visible(self, streaming: bool) -> None:
        shown = self._full_screen_controls if self.isFullScreen() else not self._controls_hidden
        self._rail.setVisible(streaming and shown)
        self._strip.setVisible(streaming and shown)
        self._update_title_row()

    def _controls_keys(self) -> str:
        return "Esc" if self.view.keys_to_phone else "H or Esc"

    def _toggle_controls(self) -> None:
        """Hide or show the rail and the strip. In a window, the picture keeps its size."""
        if self._phase is not Phase.STREAMING:
            return
        if self.isFullScreen():
            self._full_screen_controls = not self._full_screen_controls
            self._set_controls_visible(True)
        else:
            picture = QRect(self.view.mapToGlobal(QPoint(0, 0)), self.view.size())
            self._controls_hidden = not self._controls_hidden
            self._settings.setValue("controls_hidden", self._controls_hidden)
            self._set_controls_visible(True)
            # The window gives up the controls' room and its frame, or takes them back.
            place = QRect(picture.topLeft() - QPoint(0, self._above_picture()), picture.size() + self._chrome())
            if not self._apply_frame(place) and not self.isMaximized():
                self.setGeometry(place)
                self._keep_on_screen()
        if not self._rail.isVisible():
            self._toast(self._hidden_hint())
        self.view.setFocus()

    def _hidden_hint(self) -> str:
        hint = f"Controls hidden: {self._controls_keys()} shows them"
        if self.view.frameless:
            hint += "; Ctrl+drag moves the window" if self.view.touch_to_phone else "; drag to move the window"
        return hint

    def _chrome(self) -> QSize:
        """What the window shows besides the picture: the controls and the title row above, when they
        are shown."""
        if self._rail.isHidden():
            return QSize(0, 0)
        return QSize(self._rail.minimumWidth(), self._strip.minimumHeight() + self._above_picture())

    def _above_picture(self) -> int:
        """The title row's height while it is over the picture: in a window, with the controls shown."""
        return 0 if self._rail.isHidden() or self.isFullScreen() else TITLE_HEIGHT

    def _keep_on_screen(self) -> None:
        area, frame = self.screen().availableGeometry(), self.frameGeometry()
        if area.contains(frame):
            return
        frame.moveRight(min(frame.right(), area.right()))
        frame.moveBottom(min(frame.bottom(), area.bottom()))
        frame.moveLeft(max(frame.left(), area.left()))
        frame.moveTop(max(frame.top(), area.top()))
        self.move(frame.topLeft())

    def _apply_frame(self, place: Optional[QRect] = None) -> bool:
        """No frame or title bar while the controls are hidden in a window: only the phone shows.

        When the frame comes or goes, the inside of the window is put at `place` (by default, where
        the picture and the controls are now). Returns whether the frame changed.
        """
        if self._closing:
            return False
        borderless = self._phase is Phase.STREAMING and self._controls_hidden and not self.isFullScreen()
        self.view.frameless = borderless
        if not borderless:
            self._float_pin.hide()
        if self.isFullScreen() or bool(self.windowFlags() & Qt.WindowType.FramelessWindowHint) == borderless:
            return False
        if place is None:
            top_left = self.view.mapToGlobal(QPoint(0, 0)) - QPoint(0, self._above_picture())
            place = QRect(top_left, self.view.size() + self._chrome())
        maximized = self.isMaximized()
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, borderless)  # this hides the window
        if self._in_tray:  # it stays hidden, and opens as it is now
            if not maximized:
                self.setGeometry(place)
            self.setWindowState(Qt.WindowState.WindowMaximized if maximized else Qt.WindowState.WindowNoState)
        elif maximized:
            self.showMaximized()
        else:
            # Placed while hidden: just after the frame changes, Qt still counts the old frame, and
            # a window placed once it shows lands off by the frame's size.
            self.setGeometry(place)
            self.show()
            self._keep_on_screen()
        if not borderless:
            self.view.unsetCursor()
        self._update_title_row()
        return True

    # ---- the title row, in place of Windows' title bar (title_row.py) -------------------------------

    def _own_frame(self) -> bool:
        """Whether the window has Windows' frame with the title row instead of its caption: not while
        it is only the phone (no frame at all) or full screen."""
        return (
            sys.platform == "win32"
            and not self.windowFlags() & Qt.WindowType.FramelessWindowHint
            and not self.isFullScreen()
        )

    def _update_title_row(self) -> None:
        """The row over the connect page's background, with the settings in it; while mirroring, above
        the phone and the controls, which start below it."""
        row = self._title_row
        shown = self._own_frame()
        streaming = self._phase is Phase.STREAMING
        row.setVisible(shown)
        row.gear.setVisible(not streaming)
        top = TITLE_HEIGHT if shown and streaming else 0
        if self._outer.contentsMargins().top() != top:
            self._outer.setContentsMargins(0, top, 0, 0)
        row.setGeometry(0, 0, self.centralWidget().width(), TITLE_HEIGHT)
        row.set_maximized(self.isMaximized())
        row.raise_()

    def _fit_own_frame(self) -> None:
        """A new window starts with Windows' caption. Qt changes the frame once it has made the window,
        which takes the caption away; if it hasn't by now, change it here. Either way the window keeps
        its place (title_row.keep_client_in_place)."""
        if self._own_frame() and title_row.has_caption(int(self.winId())):
            title_row.refresh_frame(int(self.winId()))

    def _toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _maximize_button_message(self, msg: ctypes.wintypes.MSG) -> bool:
        """Windows sends the maximize button's pointer and clicks as its own (non-client) messages, as it
        does for its own buttons: show them on the button, and maximize on a click. True when handled."""
        button = self._title_row.maximize
        on_it = msg.wParam == title_row.HTMAXBUTTON
        if msg.message == title_row.WM_NCMOUSEMOVE:
            if on_it != button.hovered:
                button.set_state(hovered=on_it, pressed=button.pressed and on_it)
                if on_it:
                    title_row.track_leave(msg.hWnd)
            return False  # Windows goes on: snap layouts
        if msg.message == title_row.WM_NCMOUSELEAVE:
            button.set_state(hovered=False, pressed=False)
            return False
        if msg.message in (title_row.WM_NCLBUTTONDOWN, title_row.WM_NCLBUTTONDBLCLK) and on_it:
            button.set_state(pressed=True)
            return True  # not Windows' own: it would draw its old button
        if msg.message == title_row.WM_NCLBUTTONUP and on_it:
            clicked = button.pressed
            button.set_state(pressed=False)
            if clicked:
                self._toggle_maximized()
            return True
        return False

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            self._title_row.set_active(self.isActiveWindow())
        elif event.type() == QEvent.Type.WindowStateChange:
            self._update_title_row()

    # ---- session ----------------------------------------------------------------------------------

    def _on_status(self, status: Status) -> None:
        if self._closing:
            return
        began = status.phase is Phase.STREAMING and self._phase is not Phase.STREAMING
        ended = self._phase is Phase.STREAMING and status.phase is not Phase.STREAMING
        # The phone stopped (AirPlay ended, or the cable came out), not this window restarting it.
        gone = ended and not self._restarting and status.phase in (Phase.WAITING_FOR_AIRPLAY, Phase.SEARCHING, Phase.CLOSED)
        if status.phase in (Phase.WAITING_FOR_AIRPLAY, Phase.SEARCHING, Phase.STREAMING):
            self._restarting = False
        if began:
            self._end_timer.stop()
            self._keep_setup_size()
            if self._intro is not None:
                self._intro.skip()  # the phone comes first: the intro fades at once
            if self._in_tray:
                self._reveal()  # the phone started mirroring: here it is
        if ended and self._session.recording:
            self._session.stop_recording()
        if status.phase in (Phase.SEARCHING, Phase.CLOSED, Phase.FAILED, Phase.WAITING_FOR_AIRPLAY) and self._battery:
            self._battery = None
            self._show_battery()
        if gone and self._can_hide() and tray_when_ended(self._settings) and self.isVisible():
            if status.phase is Phase.WAITING_FOR_AIRPLAY:
                self._to_tray()  # AirPlay's end is already sure: away before the window changes size
            else:
                self._end_timer.start()
        self._phase = status.phase
        streaming = status.phase is Phase.STREAMING
        if not streaming:
            self._setup.show_status(status)
            if self.view.selecting:
                self.view.cancel_selection()
            self.view.clear_taps()
        self._pages.setCurrentWidget(self.view if streaming else self._setup)
        self._set_controls_visible(streaming)
        if ended:
            self._back_to_setup_size()
        self._apply_frame()
        if streaming:
            self.view.setFocus()
        if began and not self._rail.isVisible():
            self._toast(self._hidden_hint())
        self._update_tray()

    def _apply_capabilities(self, capabilities: Capability) -> None:
        for needed, buttons in self._needs.items():
            for button in buttons:
                button.setEnabled(bool(capabilities & needed))
                button.setVisible(bool(capabilities & needed))
        self.view.keys_to_phone = bool(capabilities & Capability.KEYBOARD)
        self.view.touch_to_phone = bool(capabilities & Capability.TOUCH)
        tip = f"Hide controls ({self._controls_keys()} shows them again)"
        self._hide_button.setToolTip(tip)
        self._hide_button.setAccessibleName(tip)
        exact = bool(capabilities & Capability.LOSSLESS)
        self._quality_buttons[Quality.EXACT].setEnabled(exact)
        # Without exact captures there is only live video: nothing to choose, nothing to report.
        for button in self._quality_buttons.values():
            button.setVisible(exact)
        self._pill.setVisible(exact)
        self._update_record_button()
        if not exact and self._session.quality is Quality.EXACT:
            self._quality_buttons[Quality.AUTO].setChecked(True)

    # ---- connection mode ----

    @property
    def mode(self) -> str:
        from .modes import CABLE

        return str(self._settings.value("mode", CABLE))

    def _switch_mode(self) -> None:
        from .modes import AIRPLAY_MODE, CABLE

        if self._modes is None:
            return
        new = CABLE if self.mode == AIRPLAY_MODE else AIRPLAY_MODE
        self._settings.setValue("mode", new)
        self._update_switch_text()
        self._setup.show_status(Status(Phase.CONNECTING, "Switching"))
        self._restart(new)

    def _update_switch_text(self) -> None:
        from .modes import AIRPLAY_MODE

        if self._modes is None:
            text = ""
        elif self.mode == AIRPLAY_MODE:
            text = "Use the cable instead (full control; needs Developer Mode)"
        else:
            text = "Use AirPlay instead (no Developer Mode; view and sound only)"
        self._setup.set_switch_text(text)
        self._mode_button.setToolTip(text)
        self._mode_button.setAccessibleName(text)
        self._mode_button.setIcon(glyph_icon(0xE88E if self.mode == AIRPLAY_MODE else 0xEC15))  # cable, or casting
        self._mode_button.setVisible(bool(text))
        self._delay_button.setVisible(self._modes is not None and self.mode == AIRPLAY_MODE)
        self._tidy_rail()
        self._update_tray()

    def _restart(self, mode: Optional[str] = None) -> None:
        """Connect again, in this mode (or as before). Its stream ending is no news: the window stays."""
        self._restarting = True
        if self._modes is not None:
            self._session.switch(*self._modes(mode or self.mode))
        else:
            self._session.restart()

    @property
    def _airplay(self) -> bool:
        from .modes import AIRPLAY_MODE

        return self._modes is not None and not self._demo and self.mode == AIRPLAY_MODE

    def new_password(self) -> str:
        """A new AirPlay password for this PC. AirPlay starts again with it: phones ask for it."""
        from .modes import AIRPLAY_MODE, new_airplay_password

        password = new_airplay_password(self._settings)
        if self._modes is not None and self.mode == AIRPLAY_MODE:
            self._setup.show_status(Status(Phase.CONNECTING, "Changing the password"))
            self._restart(AIRPLAY_MODE)
        self._update_tray()
        if self._tray is not None and not self.isVisible():
            self._message_action = None
            self._tray.showMessage(
                "New AirPlay password", f"{password}. Phones that knew the old one ask for this one.", app_icon()
            )
        return password

    def _show_delay_menu(self) -> None:
        from .modes import DELAY_CHOICES, airplay_delay

        menu = QMenu(self)
        group = QActionGroup(menu)
        current = airplay_delay(self._settings)
        for delay, label, tip in DELAY_CHOICES:
            action = QAction(label, menu, checkable=True, checked=delay == current)
            action.setToolTip(tip)
            action.triggered.connect(lambda _=False, d=delay: self._set_delay(d))
            group.addAction(action)
            menu.addAction(action)
        menu.setToolTipsVisible(True)
        menu.exec(self._delay_button.mapToGlobal(QPoint(-menu.sizeHint().width(), 0)))

    def _set_delay(self, delay_ms: int) -> None:
        """Run AirPlay this far behind the phone. UxPlay starts again, so the phone reconnects."""
        from .modes import AIRPLAY_MODE, airplay_delay

        if self._modes is None or delay_ms == airplay_delay(self._settings):
            return
        self._settings.setValue("airplay_delay_ms", delay_ms)
        self._setup.show_status(Status(Phase.CONNECTING, "Changing the delay"))
        self._restart(AIRPLAY_MODE)

    def _on_connected(self, info: PhoneInfo) -> None:
        self._apply_capabilities(info.capabilities)
        link = " · Wi-Fi" if info.over_wifi else ""
        self.setWindowTitle(f"{info.name} — {info.model_name} (iOS {info.os_version}){link}")
        if info.screen_size:  # the window takes the phone's shape now, before the first frame
            width, height = info.screen_size
            self._fit_to((height, width) if self._session.rotation in (90, 270) else (width, height))

    def _show_details(self) -> None:
        text = phone_details(self._session.phone_info, self._session.stream_info, self.screen().refreshRate())
        box = QMessageBox(QMessageBox.Icon.NoIcon, "About this phone", text, QMessageBox.StandardButton.Ok, self)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.exec()
        self.view.setFocus()

    def _on_setup_action(self) -> None:
        if self._phase is Phase.NEEDS_DEVELOPER_MODE:
            self._session.reveal_developer_mode()
        elif self._phase is Phase.NEEDS_DEVELOPER_IMAGE:
            self._session.allow_developer_image()

    def _on_stats(self, stats: Stats) -> None:
        if self._phase is not Phase.STREAMING:
            return
        share = stats.exact_share
        if share >= 0.999:
            text, (color, background) = "Exact", self._theme.exact
        elif share > 0.5:
            text, (color, background) = f"{int(share * 100)}% exact", self._theme.partly
        else:
            text, (color, background) = "Live", self._theme.live
        self._pill.setText(text)
        self._pill.setStyleSheet(f"color: {color}; background: {background};")
        self._pill.setToolTip("How much of the picture is pixel-exact at this moment; the rest is live video.")
        parts = []
        if stats.video_fps >= 1:
            parts.append(f"{stats.video_fps:.0f} fps")
        if stats.video_mbps >= 0.05:
            parts.append(f"{stats.video_mbps:.1f} Mbps")
        if self._session.quality is Quality.EXACT and stats.exact_fps:
            parts.append(f"{stats.exact_fps:.1f} exact/s")
        if stats.lost_packets:
            parts.append(f"{stats.lost_packets} lost")
        self._numbers.setText("  ·  ".join(parts))

    def _on_rotation(self, _degrees: int) -> None:
        self._sized_for = None
        self.view.update()
        QTimer.singleShot(60, self._fit_once)

    def _fit_once(self) -> None:
        """Give the window the phone's shape when its shape is first known, or changes."""
        if self._phase is not Phase.STREAMING:
            return  # the setup page keeps its own size
        size = self.view.upright_size()
        if size is not None:
            self._fit_to(size)

    def _fit_to(self, size: tuple[int, int]) -> None:
        if self._phase is not Phase.STREAMING:
            self._keep_setup_size()  # before the window leaves it
        if self.isFullScreen() or self.isMaximized():
            return
        shape = (round(size[0] / 40), round(size[1] / 40))
        if shape == self._sized_for:
            return
        self._sized_for = shape
        area = self.screen().availableGeometry()
        hidden = self._controls_hidden
        chrome = QSize(0, 0) if hidden else QSize(self._rail.minimumWidth(), self._strip.minimumHeight() + TITLE_HEIGHT)
        frame_h = 0 if hidden else self.frameGeometry().height() - self.height()
        room_w, room_h = area.width() * 0.9 - chrome.width(), area.height() * 0.94 - chrome.height() - frame_h
        scale = min(room_w / size[0], room_h / size[1], 1.0)
        width = round(size[0] * scale)
        self.resize(width + chrome.width(), round(width * size[1] / size[0]) + chrome.height())
        frame = self.frameGeometry()
        if not area.contains(frame):
            frame.moveCenter(area.center())
            self.move(frame.topLeft())

    def _keep_setup_size(self) -> None:
        """Remember the window as it is for the setup page, before it takes the phone's shape."""
        if self._setup_kept:
            return
        self._setup_kept = True
        if self.isFullScreen():
            return  # keep the last one
        self._setup_maximized = self.isMaximized()
        if not self._setup_maximized:
            self._setup_size = self.size()

    def _back_to_setup_size(self) -> None:
        """Mirroring ended: the window comes back as it was for the setup page, with its title bar.

        Out of full screen and out of maximized (Windows maximizes a window dragged to the top of
        the screen), at its old size, around where it is now.
        """
        if self._closing:
            return
        self._sized_for = None  # the next stream gives the window the phone's shape again
        self._setup_kept = False
        self._full_screen_controls = False
        self.centralWidget().setStyleSheet("")
        place = QRect(QPoint(0, 0), self._setup_size)
        place.moveCenter(self.frameGeometry().center())
        framed = not self.windowFlags() & Qt.WindowType.FramelessWindowHint
        if framed and not self.isFullScreen():
            if self._setup_maximized:
                self._show_as(maximized=True)
                return
            if self.isMaximized():
                self._show_as(maximized=False)
            self.setGeometry(place)
        else:
            # Changed while hidden: just after the frame or full screen goes, Qt still counts the
            # old frame, and a window placed once it shows lands off by the frame's size.
            self.hide()
            self.setWindowState(Qt.WindowState.WindowNoState)
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
            self.setGeometry(place)
            if self._setup_maximized:
                self._show_as(maximized=True)
                return
            self._show_as(maximized=False)
        self._keep_on_screen()

    def _show_as(self, maximized: bool) -> None:
        """Show the window, maximized or not; in the notification area, only set how it will open."""
        if self._in_tray:
            self.setWindowState(Qt.WindowState.WindowMaximized if maximized else Qt.WindowState.WindowNoState)
        elif maximized:
            self.showMaximized()
        elif self.isMaximized():
            self.showNormal()
        else:
            self.show()

    # ---- clipboard ----------------------------------------------------------------------------------

    def _on_wireless_toggled(self, on: bool) -> None:
        self._settings.setValue("wireless", on)
        self._session.set_wireless(on)
        self._toast(
            "Wi-Fi on: setting it up over the cable. After that you can unplug."
            if on
            else "Wi-Fi off: Handstream uses the cable only"
        )

    def _on_sound_toggled(self, on: bool) -> None:
        self._settings.setValue("sound_on_pc", on)
        self._session.set_audio(on)
        self._toast(
            "Playing the phone's sound here. Turn the phone down to its lowest step to hear it only here."
            if on
            else "Sound stays on the phone"
        )

    def _on_sync_toggled(self, on: bool) -> None:
        self._settings.setValue("clipboard_from_phone", on)
        self._toast("Copying on the phone now copies on this PC" if on else "Phone clipboard is no longer shared")

    def _on_phone_clipboard(self, content: ClipboardContent) -> None:
        if not self._sync_button.isChecked():
            return
        clipboard = self._clipboard
        if content.image is not None:
            image = QImage.fromData(content.image)
            if image.isNull():
                self._toast("The phone copied a picture in a format Windows cannot read")
                return
            mime = QMimeData()
            mime.setImageData(image)
            if content.text:
                mime.setText(content.text)
            clipboard.setMimeData(mime)
            self._toast("Copied a picture from the phone")
        elif content.text:
            clipboard.setText(content.text)
            self._toast("Copied from the phone")

    def _paste(self) -> None:
        """The PC's clipboard goes to the phone only here, when asked; never in the background."""
        mime = self._clipboard.mimeData()
        content = ClipboardContent()
        if mime is not None and mime.hasImage() and not mime.hasText():
            image = self._clipboard.image()
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if image.save(buffer, "PNG"):
                content = ClipboardContent(image=bytes(buffer.data()))
        elif mime is not None and mime.hasText():
            content = ClipboardContent(text=mime.text())
        if not content:
            self._toast("There is no text or picture on this PC's clipboard")
            return
        future = self._session.set_clipboard(content)
        future.add_done_callback(lambda f: self._paste_ready.emit(not f.cancelled() and f.exception() is None))

    def _on_paste_ready(self, ok: bool) -> None:
        if ok:  # the phone takes a moment to make the new contents available
            QTimer.singleShot(180, lambda: self.view.press_command(keymap.KEY_V))

    # ---- highlighting text ------------------------------------------------------------------------------

    def _toggle_selection(self, *_: Any) -> None:
        if self.view.selecting:
            self.view.cancel_selection()
            self._select_button.setChecked(False)
        else:
            self._start_selection()

    def _start_selection(self) -> None:
        self._select_button.setChecked(True)
        self._toast("Reading the screen…")
        rotation = self._session.rotation
        future = self._session.take_exact()

        def read(done: Future[Exact]) -> None:
            try:
                exact = done.result()
                upright = exact.image.transformed(QTransform().rotate(rotation)) if rotation else exact.image
                bgra = upright.convertToFormat(QImage.Format.Format_RGB32)
                pixels = np.frombuffer(bgra.constBits(), np.uint8).reshape(bgra.height(), bgra.bytesPerLine())
                pixels = pixels[:, : bgra.width() * 4].reshape(bgra.height(), bgra.width(), 4).copy()
                words = ocr.recognize(pixels)
                self._words_found.emit(exact, words, (bgra.width(), bgra.height()))
            except ocr.OcrUnavailable as exc:
                self._selection_failed.emit(str(exc))
            except Exception:
                logger.exception("reading the screen failed")
                self._selection_failed.emit("The phone's screen could not be read just now")

        future.add_done_callback(lambda done: self._worker.submit(read, done))

    def _on_words(self, exact: Exact, words: list[ocr.Word], size: tuple[int, int]) -> None:
        if self._phase is not Phase.STREAMING or not self._select_button.isChecked():
            return
        if not words:
            self._on_selection_failed("No text found on this screen")
            return
        self.view.begin_selection(exact, words, size)
        self._toast("Drag across text to copy it. Esc to leave.")

    def _on_selection_failed(self, message: str) -> None:
        self.view.cancel_selection()
        self._select_button.setChecked(False)
        self._toast(message)

    def _on_text_selected(self, text: str) -> None:
        self._clipboard.setText(text)
        count = len(text.split())
        self._toast(f"Copied {count} word{'s' if count != 1 else ''}")

    # ---- other commands -----------------------------------------------------------------------------------

    def _app_switcher(self) -> None:
        self._session.button(Button.HOME)
        self._session.button(Button.HOME)

    def _set_quality(self, quality: Quality) -> None:
        self._settings.setValue("quality", quality.value)
        self._session.set_quality(quality)
        self.view.setFocus()

    def _toggle_pixels(self, *_: Any) -> None:
        self.view.actual_pixels = not self.view.actual_pixels
        self._pixels_button.setChecked(self.view.actual_pixels)
        self.view.update()

    def _set_on_top(self, on: bool) -> None:
        self._settings.setValue("always_on_top", on)
        for pin in (self._pin_button, self._float_pin):
            pin.setChecked(on)
            pin.setIcon(glyph_icon(PINNED if on else PIN))
        if bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) == on:
            return
        visible, geometry = self.isVisible(), self.geometry()
        normal = not (self.isMaximized() or self.isFullScreen())
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)  # hides the window
        if visible:
            self.show()
            if normal:
                self.setGeometry(geometry)  # exactly where it was
        self.view.setFocus()

    # ---- the floating pin ----

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if watched is self.centralWidget() and event.type() == QEvent.Type.Resize:
            self._title_row.setGeometry(0, 0, self.centralWidget().width(), TITLE_HEIGHT)
        if watched is self.view:
            kind = event.type()
            if kind in (QEvent.Type.Enter, QEvent.Type.MouseMove, QEvent.Type.HoverMove):
                self._show_float()
            elif kind == QEvent.Type.Leave:
                QTimer.singleShot(0, self._fade_float)  # unless the mouse went onto the pin
            elif kind == QEvent.Type.Resize:
                self._place_float()
        return super().eventFilter(watched, event)

    def _place_float(self) -> None:
        self._float_pin.move(self.view.width() - self._float_pin.width() - 10, 10)

    def _show_float(self) -> None:
        if not self.view.frameless:
            self._float_pin.hide()
            return
        self._place_float()
        self._float_pin.show()
        self._float_pin.raise_()
        self._float_timer.start()

    def _fade_float(self) -> None:
        """Hide the pin once the mouse has left the picture or stood still, unless it is on the pin."""
        if self._float_pin.isVisible() and self._float_pin.rect().contains(self._float_pin.mapFromGlobal(QCursor.pos())):
            self._float_timer.start()
            return
        self._float_pin.hide()

    def _toggle_full_screen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self._full_screen_controls = False
            self.showFullScreen()
        self._set_controls_visible(self._phase is Phase.STREAMING)
        self._apply_frame()
        self.centralWidget().setStyleSheet("background: #000000;" if self.isFullScreen() else "")
        self.view.update()
        self.view.setFocus()

    def _leave_full_screen(self) -> None:
        if self.isFullScreen():
            self._toggle_full_screen()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._colour_title_bar()  # a borderless switch makes the window anew, without it
        self._fit_own_frame()  # and with Windows' caption
        self._update_title_row()

    def nativeEvent(self, event_type, message):  # type: ignore[override]
        """While an edge is dragged, keep the picture the phone's exact shape: no bars around it."""
        if sys.platform == "win32" and bytes(event_type) == b"windows_generic_MSG":
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if self._own_frame():
                if msg.message == title_row.WM_WINDOWPOSCHANGING:
                    title_row.keep_client_in_place(msg)  # and Qt goes on with it
                if msg.message == title_row.WM_NCCALCSIZE and msg.wParam:
                    return True, title_row.remove_caption(msg)
                if msg.message == title_row.WM_NCHITTEST:
                    return True, title_row.hit_test(msg, self, self._title_row)
                if msg.message == title_row.WM_NCRBUTTONUP and msg.wParam == title_row.HTCAPTION:
                    title_row.show_window_menu(msg.hWnd, *title_row.message_point(msg.lParam), right_button=True)
                    return True, 0
                alt = msg.lParam & (1 << 29)
                if msg.message == title_row.WM_SYSKEYDOWN and msg.wParam == title_row.VK_SPACE and alt:
                    title_row.show_window_menu(msg.hWnd, *title_row.window_menu_point(msg.hWnd, self.devicePixelRatioF()))
                    return True, 0
                if self._maximize_button_message(msg):
                    return True, 0
            if msg.message in (WM_SETTINGCHANGE, WM_SYSCOLORCHANGE, WM_THEMECHANGED):
                self._theme_timer.start()  # the theme, high contrast or animation effects may have changed
            size = self.view.upright_size()
            if (
                msg.message == WM_SIZING
                and size is not None
                and self._phase is Phase.STREAMING
                and not self.isFullScreen()
                and not self.isMaximized()
            ):
                rect = ctypes.wintypes.RECT.from_address(msg.lParam)
                now = ctypes.wintypes.RECT()
                ctypes.windll.user32.GetWindowRect(ctypes.wintypes.HWND(msg.hWnd), ctypes.byref(now))
                ratio = self.devicePixelRatioF()
                extra = (
                    now.right - now.left - round(self.view.width() * ratio),
                    now.bottom - now.top - round(self.view.height() * ratio),
                )
                got = keep_aspect((rect.left, rect.top, rect.right, rect.bottom), msg.wParam, extra, size[0] / size[1])
                rect.left, rect.top, rect.right, rect.bottom = got
                return True, 1
        return super().nativeEvent(event_type, message)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_F11 or (event.key() == Qt.Key.Key_Escape and self.isFullScreen()):
            self._toggle_full_screen()
        elif not event.isAutoRepeat() and is_controls_key(event.key(), event.modifiers(), self.view.keys_to_phone):
            self._toggle_controls()
        else:
            super().keyPressEvent(event)

    def _on_shortcut(self, key: int) -> None:
        s = self._session
        actions = {
            Qt.Key.Key_H: lambda: s.button(Button.HOME),
            Qt.Key.Key_A: self._app_switcher,
            Qt.Key.Key_L: lambda: s.button(Button.LOCK),
            Qt.Key.Key_R: lambda: s.rotate(True),
            Qt.Key.Key_S: self._save_screenshot,
            Qt.Key.Key_V: self._toggle_recording,
            Qt.Key.Key_T: self._toggle_selection,
            Qt.Key.Key_1: self._toggle_pixels,
            Qt.Key.Key_I: self._show_details,
            Qt.Key.Key_F4: self.close,
            Qt.Key.Key_Return: self._toggle_full_screen,
            Qt.Key.Key_F11: self._toggle_full_screen,
            Qt.Key.Key_Escape: self._leave_full_screen,
        }
        action = actions.get(Qt.Key(key))
        if action is not None:
            action()

    def _save_screenshot(self) -> None:
        pictures = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        folder = Path(pictures) / "Handstream"
        path = folder / f"iPhone {datetime.now():%Y-%m-%d %H.%M.%S}.png"

        def save(done: Future[Exact]) -> None:
            try:
                exact = done.result()
                folder.mkdir(parents=True, exist_ok=True)
                path.write_bytes(exact.png)  # the phone's own file, not a re-encode
                self._saved.emit(f"Saved to Pictures\\Handstream: {path.name}", path, exact.png)
            except Exception:
                logger.exception("screenshot failed")
                self._saved.emit("The screenshot could not be taken", None, None)

        self._session.take_exact().add_done_callback(save)

    def _on_saved(self, message: str, path: Optional[Path], png: Optional[bytes]) -> None:
        if path is None or png is None or not extra(self._settings, SCREENSHOT_TO_CLIPBOARD):
            self._toast(message)
            return
        image = QImage.fromData(png)
        if not image.isNull():
            mime = QMimeData()
            mime.setImageData(image)
            self._clipboard.setMimeData(mime)
            message = f"Saved to Pictures\\Handstream and copied: {path.name}"
        self._toast(message, lambda: show_in_folder(path), "Show in folder")

    def _toast(self, message: str, action: Optional[Callable[[], None]] = None, action_text: str = "") -> None:
        self.view.toast(message, action, action_text)

    # ---- the extras -----------------------------------------------------------------------------------

    def _apply_extra(self, key: str, on: bool, starting: bool = False) -> None:
        """An extra was turned on or off in the settings (or the window is starting with it)."""
        if key == RECORDING:
            self._session.keep_recent_video(on)
            if not on and self._session.recording:
                self._session.stop_recording()
            self._update_record_button()
        elif key == SHOW_TAPS:
            self.view.show_taps = on
            if not on:
                self.view.clear_taps()
        elif key == BATTERY:
            self._session.set_battery_reports(on)
            if not on:
                self._battery, self._low_warned = None, False
            self._show_battery()
        elif key == HOTKEY:
            self._apply_hotkey(on)
        elif key == FOLLOW_WINDOWS:
            self.apply_theme()
        elif key == UPDATES:
            self._apply_updates(on, starting)
        # Copying screenshots needs nothing until the next screenshot.

    # ---- recording ----

    def _update_record_button(self) -> None:
        shown = extra(self._settings, RECORDING) and bool(self._session.capabilities & Capability.VIDEO)
        self._record_button.setVisible(shown)
        self._record_button.setEnabled(shown)
        self._tidy_rail()

    def _toggle_recording(self, *_: Any) -> None:
        if self._session.recording:
            self._session.stop_recording()
        elif self._phase is Phase.STREAMING and self._record_button.isEnabled():
            videos = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
            path = Path(videos) / "Handstream" / f"iPhone {datetime.now():%Y-%m-%d %H.%M.%S}.mp4"
            self._recording_problem = ""
            self._session.start_recording(path)
            self._record_timer.start()
            self._show_recording_time()
            self._toast("Recording the screen and sound. Alt+V stops.")
        self._record_button.setChecked(self._session.recording)
        tip = "Stop recording (Alt+V)" if self._session.recording else "Record the screen and sound (Alt+V)"
        self._record_button.setToolTip(tip)
        self._record_button.setAccessibleName(tip)

    def _show_recording_time(self) -> None:
        if not self._session.recording:
            self._record_timer.stop()
            self.view.set_recording("")
            return
        self.view.set_recording(clock(self._session.recording_seconds))

    def _on_recording_failed(self, message: str) -> None:
        self._recording_problem = message
        self._session.stop_recording()

    def _on_recording_finished(self, paths: list[Path]) -> None:
        self._record_timer.stop()
        self.view.set_recording("")
        self._record_button.setChecked(self._session.recording)
        self._record_button.setToolTip("Record the screen and sound (Alt+V)")
        self._record_button.setAccessibleName("Record the screen and sound (Alt+V)")
        problem, self._recording_problem = self._recording_problem, ""
        if self._closing:
            return
        if not paths:
            self._toast(problem or "Nothing was recorded: no picture came from the phone")
            return
        more = f" and {len(paths) - 1} more" if len(paths) > 1 else ""
        if problem:
            message = f"{problem}. What came before is saved."
        else:
            message = f"Saved to Videos\\Handstream: {paths[0].name}{more}"
        last = paths[-1]
        self._toast(message, lambda: show_in_folder(last), "Show in folder")

    # ---- battery ----

    def _on_battery(self, level: Optional[BatteryLevel]) -> None:
        if not extra(self._settings, BATTERY):
            return
        self._battery = level
        if level is not None:
            if level.charging or level.percent > LOW_BATTERY:
                self._low_warned = False  # charged again: the next time it runs low, it says so again
            elif not self._low_warned:
                self._low_warned = True
                self._tell(f"The iPhone's battery is at {level.percent}%", "Charge it soon.")
        self._show_battery()

    def _show_battery(self) -> None:
        level = self._battery
        for widget in (self._battery_icon, self._battery_text):
            widget.setVisible(level is not None)
        if level is not None:
            low = level.percent <= LOW_BATTERY and not level.charging
            icon = glyph_icon(battery_glyph(level), record=True)
            state = QIcon.State.On if low else QIcon.State.Off
            self._battery_icon.setPixmap(icon.pixmap(QSize(20, 16), self.devicePixelRatioF(), QIcon.Mode.Normal, state))
            self._battery_text.setText(f"{level.percent}%")
            self._battery_text.setObjectName("low" if low else "muted")
            self._battery_text.style().unpolish(self._battery_text)
            self._battery_text.style().polish(self._battery_text)
            tip = f"The iPhone's battery: {level.percent}%" + (", charging" if level.charging else "")
            for widget in (self._battery_icon, self._battery_text):
                widget.setToolTip(tip)
                widget.setAccessibleName(tip)
        self._update_tray()

    def _tell(self, title: str, text: str, action: Optional[Callable[[], None]] = None, action_text: str = "") -> None:
        """Something worth knowing: in the window when it shows, else from the notification area. A
        click on it does the action, if there is one."""
        if self._tray is not None and (not self.isVisible() or self._in_tray):
            self._message_action = action
            self._tray.showMessage(title, text, app_icon())
        elif action is not None:
            self._toast(title, action, action_text)
        else:
            self._toast(f"{title}. {text}")

    # ---- a new version ----

    def _apply_updates(self, on: bool, starting: bool = False) -> None:
        if not on:
            self._update_timer.stop()
            self._downloader.cancel()
            self._forget_update()
            self._set_update_status("")
            return
        if self.auto_update_checks:
            self._update_timer.start()
            QTimer.singleShot(_FIRST_UPDATE_CHECK_MS if starting else 0, self._check_for_updates_if_due)

    def _check_for_updates_if_due(self) -> None:
        if not extra(self._settings, UPDATES) or self._closing:
            return
        try:
            last = float(self._settings.value(UPDATE_CHECKED_AT, 0.0))
        except (TypeError, ValueError):
            last = 0.0
        if due(last):
            self._check_for_updates(asked=False)

    def check_for_updates_now(self) -> None:
        """The settings' Check now."""
        self._check_for_updates(asked=True)

    def _check_for_updates(self, asked: bool) -> None:
        self._update_asked = self._update_asked or asked
        self._settings.setValue(UPDATE_CHECKED_AT, time.time())
        if asked:
            self._set_update_status("Asking GitHub…")
        self._updates.check()

    def _on_update_result(self, latest: Optional[str]) -> None:
        asked, self._update_asked = self._update_asked, False
        if self._closing:
            return
        if latest is None:
            if asked:
                self._set_update_status("GitHub could not be reached just now. Try again later.")
            return
        if not is_newer(latest):
            if not self._downloader.busy:
                self._forget_update()
            self._set_update_status(f"You have the newest version, {__version__}." if asked else "")
            return
        if latest != self._new_version and not self._downloader.busy:
            self._forget_update()
            self._new_version = latest
        self._set_update_status("")
        if not asked and self._settings.value(UPDATE_TOLD, "") != latest:
            self._settings.setValue(UPDATE_TOLD, latest)  # once per version
            if self.installs_updates:
                words, click = "Click to update. It downloads from GitHub and installs.", "Update now"
            else:
                words, click = "Click to open its page on GitHub.", "Open"
            self._tell(f"{APP_NAME} {latest} is out", words, self.update_now, click)

    def _set_update_status(self, text: str) -> None:
        self._update_status = text
        self._show_update()

    def _forget_update(self) -> None:
        self._new_version, self._update_ready, self._update_progress, self._update_error = None, None, None, ""
        self._show_update()

    def update_now(self) -> None:
        """Update now: download the new version's installer from GitHub, check it and install it. A
        copy run from its source code opens the release's page instead."""
        version = self._new_version
        if version is None or self._closing:
            return
        if not self.installs_updates:
            QDesktopServices.openUrl(QUrl(release_page(version)))
            return
        if self._update_ready is not None:
            self._install_update()
            return
        if not self._downloader.start(version):
            return  # already downloading
        logger.info("downloading version %s", version)
        self._update_progress, self._update_error = 0, ""
        self._show_update()
        if self._phase is Phase.STREAMING:
            self._tell(f"Downloading {APP_NAME} {version}", "When it's here, you choose when it installs.")
        elif not self.isVisible() or self._in_tray:
            self._tell(f"Downloading {APP_NAME} {version}", "It installs when the download is done.")

    def _on_update_progress(self, done: int, size: int) -> None:
        if self._update_progress is not None and size > 0:
            self._update_progress = min(100, done * 100 // size)
            self._show_update()

    def _on_update_failed(self, problem: str, page_helps: bool = True) -> None:
        """page_helps is False when the release isn't signed with Handstream's key: then GitHub's page
        is not offered as a way round."""
        if self._new_version is None:
            return  # turned off meanwhile
        self._update_progress, self._update_error, self._update_page_helps = None, problem, page_helps
        self._show_update()
        if not self._closing and (not self.isVisible() or self._in_tray or self._phase is Phase.STREAMING):
            self._tell(f"{APP_NAME} {self._new_version} didn't download", problem)

    def _on_update_downloaded(self, path: Path) -> None:
        if self._new_version is None or self._closing:
            return  # turned off or closed meanwhile
        self._update_progress, self._update_ready = None, Path(path)
        self._show_update()
        if self._phase is Phase.STREAMING or self._session.recording:
            # Installing closes the app, and the mirroring with it: the user says when.
            self._tell(
                f"{APP_NAME} {self._new_version} is ready to install",
                f"Click to install it. {APP_NAME} closes for a moment and the mirroring ends.",
                self._install_update,
                "Install now",
            )
            return
        self._install_update()

    def _install_update(self) -> None:
        """Start the checked installer and close: it opens the app again when it has installed."""
        path, version = self._update_ready, self._new_version
        if path is None or version is None or self._closing:
            return
        self._settings.setValue(UPDATE_INSTALLING, version)
        self._settings.sync()
        try:
            self._run_installer(path, not self.isVisible() or self._in_tray)
        except OSError as exc:
            logger.warning("the installer for %s didn't start: %s", version, exc)
            self._settings.remove(UPDATE_INSTALLING)
            self._update_ready, self._update_error = None, f"The installer didn't start: {exc.strerror or exc}."
            self._update_page_helps = True
            self._show_update()
            return
        self.quit()

    def _after_update(self) -> None:
        """Opened by the installer of an update: say whether the new version is in."""
        wanted = str(self._settings.value(UPDATE_INSTALLING, "") or "")
        if not wanted or self._closing:
            return
        self._settings.remove(UPDATE_INSTALLING)
        if wanted == __version__:
            logger.info("updated to %s", __version__)
            title, words = f"{APP_NAME} is updated", f"This is version {__version__}."
            self._updated_note = f"{APP_NAME} is updated to version {__version__}."
        else:
            logger.warning("the update to %s didn't install; this is still %s", wanted, __version__)
            title, words = f"{APP_NAME} {wanted} wasn't installed", "The installer stopped before the end."
            self._updated_note = f"{title}: the installer stopped before the end."
        # On the connect page for a moment; otherwise in a message.
        QTimer.singleShot(_UPDATED_NOTE_MS, self, self._end_updated_note)
        self._show_update()
        if not self.isVisible() or self._in_tray or self._phase is Phase.STREAMING:
            self._tell(title, words)
        if self.installs_updates:
            QTimer.singleShot(_CLEAN_UP_MS, self, self._downloader.clean_up)

    def _end_updated_note(self) -> None:
        self._updated_note = ""
        self._show_update()

    def _show_update(self) -> None:
        """How the new version is getting on, everywhere it shows: in the settings, on the connect page
        and in the notification area's menu."""
        version = self._new_version
        button, busy = "", False  # the settings' button: Check now, unless it says otherwise
        page_text, page_button = self._updated_note, ""
        tray, tray_on = "", True
        if version is None:
            text = self._update_status
        elif not self.installs_updates:
            page = release_page(version)  # the settings colour the link as their theme is
            text = f'Version {version} is out; you have {__version__}. <a href="{page}">Get it from GitHub</a>'
            page_text, page_button = f"Version {version} is out.", "Get it from GitHub"
            tray = f"Get version {version}…"
        elif self._update_progress is not None:
            text = page_text = tray = f"Downloading version {version}: {self._update_progress}%"
            button, busy, tray_on = "Updating…", True, False
        elif self._update_ready is not None:
            text = (
                f"Version {version} is downloaded and checked. Installing it closes {APP_NAME} for a moment; "
                "it opens again when it's done."
            )
            page_text, page_button = f"Version {version} is ready to install.", "Install now"
            button, tray = "Install now", f"Install version {version}"
        elif self._update_error:
            text = f"The update didn't download. {self._update_error}"
            if self._update_page_helps:
                text += f' <a href="{release_page(version)}">Get it from GitHub</a>'
            page_text = f"The update to version {version} didn't download. {self._update_error}"
            page_button = "Try again"
            button, tray = "Try again", f"Update to version {version}"
        else:
            page = release_page(version)
            text = f'Version {version} is out; you have {__version__}. <a href="{page}">What\'s new</a>'
            page_text, page_button = f"Version {version} is out.", "Update now"
            button, tray = "Update now", f"Update to version {version}"
        if self._settings_dialog is not None:
            self._settings_dialog.set_update_status(text, button, busy)
        self._setup.show_update(page_text, page_button)
        if getattr(self, "_tray", None) is not None:
            self._tray_update.setText(tray)
            self._tray_update.setVisible(bool(tray))
            self._tray_update.setEnabled(tray_on)

    # ---- the shortcut from any app ----

    def _apply_hotkey(self, on: bool) -> None:
        note = ""
        if on:
            if self._hotkey is None:
                self._hotkey = GlobalHotkey()
                self._hotkey.pressed.connect(self._on_hotkey)
            if not self._hotkey.register():
                note = (
                    f"Another app is already using {HOTKEY_TEXT}, so Windows can't give it to {APP_NAME}. "
                    "Once that app lets it go, turn this off and on again."
                )
        elif self._hotkey is not None:
            self._hotkey.unregister()
        self._hotkey_note = note
        if self._settings_dialog is not None:
            self._settings_dialog.set_extra_note(HOTKEY, note)

    def _on_hotkey(self) -> None:
        """Hide the window if it is in front; otherwise bring it."""
        if self._closing:
            return
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            if self._can_hide():
                self._close_to_tray()
            else:
                self.showMinimized()
        else:
            self.show_from_tray()

    # ---- light, dark and high contrast ----

    def apply_theme(self) -> None:
        """Dark, or as Windows is when "Follow Windows" is on. Everything is drawn again in it."""
        t = theme.choose(extra(self._settings, FOLLOW_WINDOWS))
        self._theme = t
        Glyph.use(t)
        self.setStyleSheet(theme.main_style(t))
        self._colour_title_bar()
        self._title_row.set_theme(t)
        self.view.set_theme(t)
        if self._settings_dialog is not None:
            self._settings_dialog.set_theme(t)
        for button in self.findChildren(QToolButton):
            button.update()
        if self._battery is not None:
            self._show_battery()
        self._apply_waves()

    def _colour_title_bar(self) -> None:
        """Windows' frame in the theme: dark in a dark theme (its edge, and the window menu); with high
        contrast, Windows' own colours. The title row takes the caption's place (title_row.py), but the
        caption colour is still set, for the moment a new window shows before its caption is taken away."""
        from .eg import set_caption, tokens

        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            set_caption(self, tokens(self._theme))

    def _follow_windows(self) -> None:
        """Windows changed its colours, contrast or animation effects (or may have, while hidden)."""
        if extra(self._settings, FOLLOW_WINDOWS) and theme.choose(True) != self._theme:
            self.apply_theme()
        else:
            self._apply_waves()

    def _apply_waves(self) -> None:
        """The connect page's background as chosen: plain with Windows' high contrast, still when
        Windows' animation effects are off."""
        from .intro import animations_on

        style = waves_style(self._settings)
        if style is not None and (self._theme.name == theme.CONTRAST_NAME or theme.high_contrast_on()):
            style = None
        self._setup.waves.set_style(style, self._theme, animations_on())

    # ---- the notification area ----------------------------------------------------------------------

    def _build_tray(self) -> QSystemTrayIcon:
        tray = QSystemTrayIcon(app_icon(), self)
        menu = QMenu(self)
        opener = menu.addAction(f"Open {APP_NAME}", self.show_from_tray)
        menu.setDefaultAction(opener)  # in bold: what a click on the icon does
        self._tray_update = menu.addAction("", self.update_now)
        self._tray_update.setVisible(False)
        menu.addSeparator()
        self._tray_state = menu.addAction("")
        self._tray_state.setEnabled(False)
        self._tray_password = menu.addAction("")
        self._tray_password.setEnabled(False)
        self._tray_new_password = menu.addAction("New AirPlay password", self.new_password)
        menu.addSeparator()
        menu.addAction("Settings…", self.show_settings)
        menu.addSeparator()
        menu.addAction(f"Quit {APP_NAME}", self.quit)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.messageClicked.connect(self._on_message_clicked)
        tray.show()
        return tray

    def _on_message_clicked(self) -> None:
        action, self._message_action = self._message_action, None
        if action is not None:
            action()
        else:
            self.show_from_tray()

    def _can_hide(self) -> bool:
        return self._tray is not None and QSystemTrayIcon.isSystemTrayAvailable()

    def _update_tray(self) -> None:
        if getattr(self, "_tray", None) is None:
            return
        from .modes import airplay_password

        if self._paused:
            state = "Cable connection paused until the window opens"
        elif self._phase is Phase.STREAMING:
            state = "Mirroring"
        elif self._phase is Phase.WAITING_FOR_AIRPLAY:
            state = "Ready for AirPlay"
        else:
            state = PAGES.get(self._phase, ("",))[0] or "Starting"
        airplay = self._airplay
        password = airplay_password(self._settings) if airplay else ""
        self._tray_state.setText(state)
        self._tray_password.setText(f"AirPlay password: {password}")
        self._tray_password.setVisible(airplay)
        self._tray_new_password.setVisible(airplay)
        tip = f"{APP_NAME}\n{state}"
        if self._battery is not None:
            tip += f"\niPhone battery: {self._battery.percent}%" + (", charging" if self._battery.charging else "")
        if airplay:
            tip += f"\nAirPlay password: {password}"
        self._tray.setToolTip(tip)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_from_tray()

    def _to_tray(self) -> None:
        """Hide in the notification area, ready for the phone."""
        self._end_timer.stop()
        if self._intro is not None:
            self._intro.finish()
        self._in_tray = True
        self.hide()
        if self._tray is not None and not self._settings.value(TRAY_HINT_SHOWN, False, bool):
            self._settings.setValue(TRAY_HINT_SHOWN, True)
            self._message_action = None
            self._tray.showMessage(
                f"{APP_NAME} is still running",
                "It opens when the phone starts mirroring. To quit, or to change this, right-click its icon here.",
                app_icon(),
            )
        self._update_tray()

    def _ended_for_good(self) -> None:
        if self._phase in (Phase.SEARCHING, Phase.CLOSED) and self.isVisible() and not self._closing:
            self._to_tray()

    def start_in_tray(self) -> bool:
        """Start hidden (at sign-in). False when there is no notification area to start in."""
        if not self._can_hide():
            return False
        self._in_tray = True
        self._update_tray()
        return True

    def show_from_tray(self) -> None:
        if self._closing:
            return
        self._in_tray = False
        if self._paused:
            self._paused = False
            self._restart()
        self._reveal()

    def _reveal(self) -> None:
        """Show the window in front. Windows lets a program in the background show a window but not take
        the keyboard: a moment on top brings it to the front without taking it."""
        self._in_tray = False
        self._follow_windows()  # Windows may have changed while the window was hidden
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32" and not self._settings.value("always_on_top", False, bool):
            hwnd = ctypes.wintypes.HWND(int(self.winId()))
            flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            ctypes.windll.user32.SetWindowPos(hwnd, ctypes.wintypes.HWND(-1), 0, 0, 0, 0, flags)  # HWND_TOPMOST
            ctypes.windll.user32.SetWindowPos(hwnd, ctypes.wintypes.HWND(-2), 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
        self._update_tray()

    def _close_to_tray(self) -> None:
        streaming = self._phase is Phase.STREAMING
        self._to_tray()
        if not streaming:
            return
        # Nobody is watching, so nothing should run: the phone stops sending.
        if self._airplay:
            self._restart()  # the phone's mirroring ends; the next one opens the window again
        else:
            self._session.stop()  # over the cable, until the window opens again
            self._paused = True
        self._update_tray()

    # ---- settings ----------------------------------------------------------------------------------

    def show_settings(self) -> None:
        from .modes import airplay_password

        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(
                self._settings, lambda: airplay_password(self._settings), self.new_password, self.play_intro_now, self
            )
            self._settings_dialog.extra_changed.connect(self._apply_extra)
            self._settings_dialog.check_now.connect(self.check_for_updates_now)
            self._settings_dialog.update_now.connect(self.update_now)
            self._settings_dialog.waves_changed.connect(self._apply_waves)
            self._settings_dialog.set_theme(self._theme)
            self._settings_dialog.set_extra_note(HOTKEY, self._hotkey_note)
            self._show_update()
        else:
            self._settings_dialog.refresh()
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    # ---- the intro ----------------------------------------------------------------------------------

    def play_intro(self) -> None:
        """The icon comes together and the name appears, over the window; a click or a key ends it."""
        from .intro import Intro, animations_on

        if not animations_on() or self._phase is Phase.STREAMING or not self.isVisible():
            return
        if self._intro is not None:
            self._intro.finish()
        self._intro = Intro(self.centralWidget(), self._theme.window, self._theme.intro_text)
        self._intro.done.connect(self._intro_done)
        self._intro.play()
        self._title_row.raise_()  # the window's buttons stay usable, as Windows' title bar did

    def play_intro_now(self) -> None:
        if not self.isVisible():
            self.show_from_tray()
        self.play_intro()

    def _intro_done(self) -> None:
        self._intro = None

    # ---- closing ----------------------------------------------------------------------------------

    def quit(self) -> None:
        self._quitting = True
        if self.isVisible():
            self.close()
        else:
            self._shut_down()

    def end_for_windows(self) -> None:
        """Windows is signing out, restarting or shutting down. It waits for an answer, so the window
        closes at once and the phone connection isn't waited for."""
        if self._closing:
            return
        logger.info("Windows is ending the session, so Handstream closes")
        self.ended_for_windows = True
        self.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._quitting and not self._closing and self._can_hide() and close_to_tray(self._settings):
            event.ignore()
            self._close_to_tray()
            return
        self._shut_down()
        event.accept()

    def _shut_down(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._end_timer.stop()
        self._update_timer.stop()
        self._downloader.cancel()
        self._record_timer.stop()
        if self._hotkey is not None:
            self._hotkey.unregister()
        self.hide()
        if self._settings_dialog is not None:
            self._settings_dialog.close()
        if self._tray is not None:
            self._tray.hide()
        self._session.stop(wait=not self.ended_for_windows)
        self._worker.shutdown(wait=False, cancel_futures=True)
        self.view.cleanup()
        self.closed.emit()


ICON_FILE = Path(__file__).resolve().parent.parent / "icon.ico"


def app_icon() -> QIcon:
    """The Waves icon (tools/draw_intro.py), at every size Windows asks for."""
    return QIcon(str(ICON_FILE))


__all__ = ["MainWindow", "app_icon"]
