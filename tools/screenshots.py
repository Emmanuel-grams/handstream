r"""Takes the README's pictures with the simulated iPhone, in settings of their own (never the user's):

    docs/mirror.png       the phone in its window, with the controls
    docs/phone-only.png   controls hidden: only the phone
    docs/text.png         words on the phone's screen highlighted to copy
    docs/airplay.png      waiting for AirPlay, with the password
    docs/cable.png        the first step over the cable
    docs/waves.png        the connect page's waves: the EG orange, blue, and the light theme
    docs/settings.png     the settings, all of them
    docs/extras.png       some extras on: the battery, a recording, a tap shown; and the light theme
    docs/tray.png         the menu in the notification area
    docs/intro.png        the intro
    docs/overview.png     three of them side by side, for the top of the README
    assets/handstream*.png|svg|ico   the icon, from brand/icons/02-waves

Windows come up on the screen for a moment while it runs. From the project folder:
    .venv\Scripts\python.exe tools\screenshots.py
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QRect, QRectF, QSettings, QSize, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QSurfaceFormat  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QSystemTrayIcon  # noqa: E402

from handstream.ui.video_view import default_surface_format  # noqa: E402

QSurfaceFormat.setDefaultFormat(default_surface_format())
APP = QApplication(sys.argv[:1])
APP.styleHints().setColorScheme(Qt.ColorScheme.Dark)

from handstream.backends import simulated  # noqa: E402
from handstream.backends.base import Phase, Status  # noqa: E402
from handstream.core import passwords  # noqa: E402
from handstream.core.session import Session  # noqa: E402
from handstream.ui import intro as intro_module  # noqa: E402
from handstream.ui import main_window as main_window_module  # noqa: E402
from handstream.ui import fonts, preferences, theme, waves  # noqa: E402
from handstream.ui.main_window import MainWindow  # noqa: E402

DOCS, ASSETS = ROOT / "docs", ROOT / "assets"
SAMPLE_PASSWORD = "472915"  # made up for the pictures
BACKDROP = QColor("#151517")  # the family's frame colour, around pictures put together
BORDER = QColor(255, 255, 255, 28)  # Windows 11's hairline around a window: seen on dark, not on light


class Clipboard:
    """Keeps the pictures' copying away from the real clipboard."""

    def __init__(self):
        self._text = ""

    def setText(self, text):
        self._text = text

    def text(self):
        return self._text

    def setMimeData(self, mime):
        pass

    def mimeData(self):
        from PySide6.QtCore import QMimeData

        return QMimeData()


def pump(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.005)


def until(condition, timeout=15.0):
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            raise SystemExit(f"timed out waiting for {condition}")
        APP.processEvents()
        time.sleep(0.005)


def settings(folder, **values):
    s = QSettings(os.path.join(folder, f"{len(os.listdir(folder))}.ini"), QSettings.Format.IniFormat)
    s.setValue(passwords.LEGACY, SAMPLE_PASSWORD)  # becomes this PC's password in these settings
    for key, value in values.items():
        s.setValue(key, value)
    return s


def save(image, name):
    DOCS.mkdir(exist_ok=True)
    image.save(str(DOCS / f"{name}.png"))
    print(f"docs/{name}.png  {image.width()} x {image.height()}")
    return image


def grab(widget):
    image = widget.grab().toImage()
    image.setDevicePixelRatio(1.0)
    return image


def streaming_window(folder, **values):
    session = Session(lambda events: simulated.SimulatedPhone(events=events))
    window = MainWindow(session, settings(folder, **values), Clipboard())
    window.show()
    session.start()
    until(lambda: window._phase is Phase.STREAMING)
    until(lambda: session.tracker.view().fully_exact and session.picture()[1] is not None)
    pump(0.6)
    return window


def setup_window(folder, phase, detail="", mode="cable", **values):
    with mock.patch.object(QSystemTrayIcon, "show", lambda tray: None):  # nothing in the real notification area
        window = MainWindow(
            Session(lambda events: simulated.SimulatedPhone(events=events)),
            settings(folder, mode=mode, **values),
            Clipboard(),
            modes=lambda m: (None, None),  # only for the words that offer the other mode; never called
            tray=True,
        )
    window.show()
    window._on_status(Status(phase, detail))
    pump(0.3)
    # the waves at the same moment in every picture
    background = window._setup.waves
    background._timer.stop()
    background._phase = waves.START_PHASE
    background.update()
    pump(0.1)
    return window


def with_overlay(window):
    """The window's picture leaves out what the view draws over the phone; its own picture has it."""
    shot = grab(window)
    painter = QPainter(shot)
    painter.drawImage(window.view.mapTo(window, QPoint(0, 0)), window.view.grabFramebuffer())
    painter.end()
    return shot


def folders(folder):
    """Videos and Pictures in the pictures' own folder, never the user's."""
    paths = mock.Mock()
    paths.writableLocation.return_value = folder
    return paths


def rounded(image, radius=10):
    """The picture with Windows 11's rounded corners and its hairline border: a dark window's title row
    is the backdrop's colour, and the border is what shows where the window starts, as on the desktop."""
    out = QImage(image.size(), QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, image.width(), image.height(), radius, radius)
    p.setClipPath(path)
    p.drawImage(0, 0, image)
    p.setClipping(False)
    p.setPen(QPen(BORDER, 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(0.5, 0.5, image.width() - 1, image.height() - 1), radius - 0.5, radius - 0.5)
    p.end()
    return out


def side_by_side(images, height=760, gap=32, margin=40):
    scaled = [i.scaledToHeight(height, Qt.TransformationMode.SmoothTransformation) for i in images]
    width = sum(i.width() for i in scaled) + gap * (len(scaled) - 1) + 2 * margin
    out = QImage(width, height + 2 * margin, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(BACKDROP)
    p = QPainter(out)
    x = margin
    for image in scaled:
        p.drawImage(x, margin, rounded(image))
        x += image.width() + gap
    p.end()
    return out


def main():
    if fonts.family() != fonts.FAMILY:  # the installed app has it; pictures in Segoe UI would show another app
        raise SystemExit(f"{fonts.FAMILY} isn't in {fonts.folder()}, so the pictures would be in {fonts.FALLBACK}.")
    with tempfile.TemporaryDirectory() as folder:
        # the phone, with the controls; then on its own
        window = streaming_window(folder)
        mirror = save(grab(window), "mirror")
        window._toggle_controls()
        pump(0.8)
        window.view._toast = ""  # the hint about the hidden controls, for this picture only
        window.view.update()
        pump(0.2)
        save(grab(window), "phone-only")
        window._toggle_controls()
        pump(0.5)

        # words highlighted to copy: the order number and the address
        window._start_selection()
        until(lambda: window.view._selection is not None, timeout=30)
        selection = window.view._selection
        texts = [w.text for w in selection.words]
        first, last = texts.index("Order"), texts.index("pm")
        selection.chosen = selection.words[first : last + 1]
        window.view.update()
        pump(0.3)
        save(with_overlay(window), "text")
        window.view.cancel_selection()
        window.quit()
        pump(0.2)

        # the setup pages
        airplay = setup_window(folder, Phase.WAITING_FOR_AIRPLAY, f"Password: {SAMPLE_PASSWORD}", mode="airplay")
        airplay_shot = save(grab(airplay), "airplay")

        # the intro, as it is about a second and a half in
        with_intro = intro_module.Intro(airplay.centralWidget())
        with_intro.show()
        with_intro._t = 1.45
        with_intro.update()
        pump(0.2)
        save(grab(with_intro), "intro")
        with_intro.finish()

        # the settings: what shows when they open, and the whole page, extras and all
        airplay.show_settings()
        pump(0.4)
        dialog = airplay._settings_dialog
        dialog.search.clearFocus()  # no caret blinking in the pictures
        pump(0.1)
        settings_shot = grab(dialog)
        page = dialog._page
        tall = page.heightForWidth(page.width())  # rows that wrap are as tall as the width makes them
        page.resize(page.width(), tall if tall > 0 else page.sizeHint().height())
        pump(0.2)
        header, body = grab(dialog._header), grab(page)  # the title and the search stay above what scrolls
        whole = QImage(body.width(), header.height() + body.height(), QImage.Format.Format_ARGB32_Premultiplied)
        whole.fill(dialog.palette().window().color())
        painter = QPainter(whole)
        painter.drawImage(0, 0, header)
        painter.drawImage(0, header.height(), body)
        painter.end()
        save(whole, "settings")
        dialog.close()

        # the menu in the notification area, as it is with AirPlay waiting
        airplay._update_tray()
        tray_menu = airplay._tray.contextMenu()
        tray_menu.adjustSize()
        save(grab(tray_menu), "tray")
        airplay.quit()

        cable = setup_window(folder, Phase.SEARCHING)
        cable_shot = save(grab(cable), "cable")
        cable.quit()
        pump(0.2)

        # the waves in another colour set, and in the light theme
        blue = setup_window(folder, Phase.SEARCHING, **{preferences.WAVES_COLOURS: waves.BLUE})
        blue_shot = grab(blue)
        blue.quit()
        pump(0.2)
        with mock.patch.object(theme, "apps_use_light_theme", return_value=True), mock.patch.object(
            theme, "high_contrast_on", return_value=False
        ):
            light = setup_window(folder, Phase.SEARCHING, **{preferences.FOLLOW_WINDOWS: True})
            light_shot = grab(light)
            light.quit()
            pump(0.2)
        theme.choose(False)
        save(side_by_side([cable_shot, blue_shot, light_shot], height=640), "waves")

        save(side_by_side([mirror, airplay_shot, settings_shot]), "overview")

        # the extras: the battery, a recording under way and a tap shown, in the dark; then the light theme
        on = {preferences.BATTERY: True, preferences.RECORDING: True, preferences.SHOW_TAPS: True}
        with mock.patch.object(main_window_module, "QStandardPaths", folders(folder)):
            extras = streaming_window(folder, **on)
            until(lambda: extras._battery_text.text().endswith("%"))
            extras._toggle_recording()
            pump(3.2)  # a real recording, a few seconds in
            view = extras.view
            x, y = view.viewport().from_panel(0.5, 0.42)
            ratio = view.devicePixelRatio()
            QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=QPoint(round(x / ratio), round(y / ratio)))
            view._toast = ""
            view.update()
            pump(0.15)
            dark_shot = with_overlay(extras)
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=QPoint(round(x / ratio), round(y / ratio)))
            extras._toggle_recording()
            until(lambda: not extras._session.recording)
            extras.quit()
            pump(0.3)
        with mock.patch.object(theme, "apps_use_light_theme", return_value=True), mock.patch.object(
            theme, "high_contrast_on", return_value=False
        ):
            light = streaming_window(folder, **{preferences.FOLLOW_WINDOWS: True, preferences.BATTERY: True})
            until(lambda: light._battery_text.text().endswith("%"))
            light.view._toast = ""
            light.view.update()
            pump(0.3)
            light_shot = with_overlay(light)
            light.quit()
            pump(0.2)
        theme.choose(False)
        save(side_by_side([dark_shot, light_shot], height=700), "extras")

    # the icon beside the README's title
    ASSETS.mkdir(exist_ok=True)
    icons = ROOT / "brand" / "icons" / "02-waves"
    for variant, name in (("icon", "handstream"), ("icon-light", "handstream-light")):
        for suffix in (".png", ".svg", ".ico"):
            shutil.copyfile(icons / f"{variant}{suffix}", ASSETS / f"{name}{suffix}")
    print("assets/handstream*.png|svg|ico")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
