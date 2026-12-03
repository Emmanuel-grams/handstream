"""Start Handstream: ``python -m handstream`` (add ``--demo`` to try it with no phone)."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
from pathlib import Path


def _set_up_logging(verbose: bool) -> None:
    from PySide6.QtCore import QStandardPaths

    folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    folder.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(folder / "handstream.log", maxBytes=1_000_000, backupCount=2)
    ]
    if sys.stderr is not None:  # None under pythonw
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers
    )
    # Only this app's own messages. The device library can log protocol traffic, which would include
    # keystrokes and clipboard contents.
    logging.getLogger("handstream").setLevel(logging.DEBUG if verbose else logging.INFO)
    logging.getLogger("pymobiledevice3").setLevel(logging.ERROR)


def _settings() -> "QSettings":
    """Handstream's settings. The first time, those of PhoneShare (its working title) come along."""
    from PySide6.QtCore import QSettings

    settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "Handstream", "Handstream")
    old = Path(settings.fileName()).parent.parent / "PhoneShare" / "PhoneShare.ini"
    if not settings.allKeys() and old.is_file():
        earlier = QSettings(str(old), QSettings.Format.IniFormat)
        for key in earlier.allKeys():
            settings.setValue(key, earlier.value(key))
        settings.sync()
    return settings


def _instance_name(demo: bool) -> str:
    import getpass

    return f"Handstream-{getpass.getuser()}" + ("-demo" if demo else "")


def _tell_running_copy(name: str, show: bool) -> bool:
    """When Handstream already runs (in the notification area, say), it shows its window, and this copy
    ends: two would fight over the phone and over AirPlay's ports."""
    from PySide6.QtNetwork import QLocalSocket

    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        return False
    if show and sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY: the running copy may come to the front
    socket.write(b"show\n" if show else b"\n")
    socket.waitForBytesWritten(500)
    socket.disconnectFromServer()
    return True


def _listen_for_copies(name: str, app, window) -> None:
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(name):
        logging.getLogger(__name__).warning("cannot listen for other copies: %s", server.errorString())
        return

    def connected() -> None:
        socket = server.nextPendingConnection()

        def read() -> None:
            while socket.canReadLine():
                if bytes(socket.readLine().data()).strip() == b"show":
                    window.show_from_tray()

        socket.readyRead.connect(read)
        socket.disconnected.connect(socket.deleteLater)

    server.newConnection.connect(connected)


def main() -> int:
    parser = argparse.ArgumentParser(prog="handstream", description="Mirror and control an iPhone from this PC.")
    parser.add_argument("--demo", action="store_true", help="use a simulated iPhone instead of a real one")
    parser.add_argument("--verbose", action="store_true", help="log more detail")
    parser.add_argument("--tray", action="store_true", help="start in the notification area, without the window")
    parser.add_argument("--self-test", metavar="REPORT", help=argparse.SUPPRESS)  # build.ps1's check
    args = parser.parse_args()
    if args.self_test:
        from .selftest import run

        return run(args.self_test)
    # Decoding, drawing and the phone connection each run on a thread and take turns with Python's
    # lock. Shorter turns keep any one of them from making the others wait.
    sys.setswitchinterval(0.001)

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication

    from .ui.video_view import default_surface_format

    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Handstream")
    QSurfaceFormat.setDefaultFormat(default_surface_format())
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Handstream")
    instance = _instance_name(args.demo)
    if _tell_running_copy(instance, show=not args.tray):
        return 0
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)  # until the window applies the chosen theme
    _set_up_logging(args.verbose)

    from .core.session import Session
    from .ui.main_window import MainWindow, app_icon

    # The phone connection runs in a process of its own, so it never holds up the picture.
    level = logging.DEBUG if args.verbose else logging.INFO

    app.setWindowIcon(app_icon())
    settings = _settings()
    # Exact captures get a process and USB connection of their own, so they never delay the video.
    from .ui.modes import CABLE, factories

    mode = str(settings.value("mode", CABLE))
    session = Session(*factories(mode, settings, args.demo, level))
    window = MainWindow(
        session, settings, modes=lambda m: factories(m, settings, args.demo, level), tray=True, demo=args.demo
    )
    # Closing the window can leave the app running in the notification area: it ends when the window
    # really closes. Windows signing out or shutting down closes it for good.
    app.setQuitOnLastWindowClosed(False)
    window.closed.connect(app.quit)
    _listen_for_copies(instance, app, window)
    app.commitDataRequest.connect(lambda _manager: window.quit(), Qt.ConnectionType.DirectConnection)
    if not (args.tray and window.start_in_tray()):
        window.show()
    session.start()
    if window.isVisible():
        from .ui.preferences import intro_on

        if intro_on(settings):
            window.play_intro()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
