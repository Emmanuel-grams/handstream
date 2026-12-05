"""Start Handstream: ``python -m handstream`` (add ``--demo`` to try it with no phone)."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

from . import __version__

log = logging.getLogger("handstream.start")


def _log_folder() -> Path:
    """%LOCALAPPDATA%\\Handstream. It can be found before the app exists, so the log starts first."""
    from PySide6.QtCore import QCoreApplication, QStandardPaths

    QCoreApplication.setApplicationName("Handstream")
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))


def _set_up_logging(verbose: bool, folder: Path | None = None) -> None:
    """Handstream's log, before anything else, so that every start and every error is written down. It
    replaces whatever logging there was. When the file can't be written, Handstream starts anyway."""
    handlers: list[logging.Handler] = []
    try:
        folder = folder or _log_folder()
        folder.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                folder / "handstream.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
            )
        )
    except OSError:
        pass
    if sys.stderr is not None:  # None under pythonw
        handlers.append(logging.StreamHandler())
    if not handlers:
        handlers.append(logging.NullHandler())
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    # Only this app's own messages. The device library can log protocol traffic, which would include
    # keystrokes and clipboard contents.
    logging.getLogger("handstream").setLevel(logging.DEBUG if verbose else logging.INFO)
    logging.getLogger("pymobiledevice3").setLevel(logging.ERROR)


def _log_errors() -> None:
    """Errors nobody catches go into the log. Without a console they would vanish: in a click's handler,
    on a thread, or while starting."""

    def unhandled(kind, error, trace) -> None:
        if not getattr(error, "_handstream_logged", False):
            log.critical("an error Handstream didn't handle", exc_info=(kind, error, trace))

    def on_thread(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "?"
        log.error("the %s thread stopped with an error", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = unhandled
    threading.excepthook = on_thread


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


_ANSWER_MS = 3000  # a running copy answers at once
_CLOSING_SECONDS = 20.0  # one that doesn't answer is closing (or stuck): time for it to finish


def _tell_running_copy(
    name: str, show: bool, answer_ms: int = _ANSWER_MS, closing_seconds: float = _CLOSING_SECONDS
) -> bool:
    """When Handstream already runs (in the notification area, say), it shows its window, and this copy
    ends: two would fight over the phone and over AirPlay's ports. The running copy answers. One that
    doesn't is still closing: this copy waits for it to go, then starts."""
    from PySide6.QtNetwork import QLocalSocket

    until = time.monotonic() + closing_seconds
    waiting = False
    while True:
        socket = QLocalSocket()
        socket.connectToServer(name)
        if not socket.waitForConnected(500):
            if waiting:
                log.info("the copy that was closing has gone; this one starts")
            return False
        if show and sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY: the running copy may come to the front
        socket.write(b"show\n" if show else b"\n")
        socket.waitForBytesWritten(500)
        answer = b""
        deadline = time.monotonic() + answer_ms / 1000
        while b"\n" not in answer and time.monotonic() < deadline:
            if socket.waitForReadyRead(max(1, int((deadline - time.monotonic()) * 1000))):
                answer += bytes(socket.readAll().data())
            elif socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
                break
        socket.abort()
        if answer.startswith(b"ok"):
            what = "show its window" if show else "keep running"
            log.info("Handstream is already running (%s); it was asked to %s", answer.decode(errors="replace").strip(), what)
            return True
        if time.monotonic() >= until:
            log.warning("a copy of Handstream that doesn't answer is still running, so this one ends")
            return True
        if not waiting:
            log.info("a copy of Handstream is running but doesn't answer; waiting for it to close")
            waiting = True
        time.sleep(0.25)


def _listen_for_copies(name: str, app, window) -> "QLocalServer | None":
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(name):
        log.warning("cannot listen for other copies: %s", server.errorString())
        return None

    def connected() -> None:
        socket = server.nextPendingConnection()

        def read() -> None:
            while socket.canReadLine():
                if bytes(socket.readLine().data()).strip() == b"show":
                    window.show_from_tray()
                socket.write(f"ok, process {os.getpid()}\n".encode())
                socket.flush()

        socket.readyRead.connect(read)
        socket.disconnected.connect(socket.deleteLater)

    server.newConnection.connect(connected)
    return server


def _end_now(settings, code: int) -> None:
    """Windows is signing out, restarting or shutting down: end at once, without waiting for the phone
    connection, which Windows ends anyway. Waiting made Windows report Handstream as not responding."""
    import multiprocessing

    settings.sync()
    for child in multiprocessing.active_children():
        child.terminate()
    log.info("ended for Windows (exit code %s)", code)
    logging.shutdown()
    os._exit(code)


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
    _set_up_logging(args.verbose)
    _log_errors()
    how = " at sign-in, in the notification area" if args.tray else ""
    log.info("started%s: version %s, process %s", how, __version__, os.getpid())
    try:
        code = _start(args)
    except BaseException as error:
        if not isinstance(error, (SystemExit, KeyboardInterrupt)):
            log.critical("Handstream couldn't start", exc_info=True)
            error._handstream_logged = True  # type: ignore[attr-defined]  # once is enough
        raise
    log.info("ended (exit code %s)", code)
    return code


def _start(args: argparse.Namespace) -> int:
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
    app.commitDataRequest.connect(lambda _manager: window.end_for_windows(), Qt.ConnectionType.DirectConnection)
    if not (args.tray and window.start_in_tray()):
        if args.tray:
            log.warning("the notification area isn't there, so the window opens")
        window.show()
    session.start()
    if window.isVisible():
        from .ui.preferences import intro_on

        if intro_on(settings):
            window.play_intro()
    code = app.exec()
    if window.ended_for_windows:
        _end_now(settings, code)
    return code


if __name__ == "__main__":
    sys.exit(main())
