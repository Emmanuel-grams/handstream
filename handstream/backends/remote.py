"""Runs a backend in a process of its own.

The phone connection includes a network stack written in pure Python. In the window's process it
competed with decoding and drawing for Python's lock, so every large transfer from the phone made the
picture hitch. In its own process it has a lock of its own.

The window's side is ``RemoteBackend``, which looks like any other backend. The other side is
``serve``, started by ``RemoteBackend`` in a new process. They talk over a pipe that belongs to the
two processes, with no network involved. If the connection process crashes, it is started again; if
the window's process goes away, the connection process notices the pipe closing and exits.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import itertools
import logging
import multiprocessing
import os
import sys
import threading
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from typing import Any, Optional, Sequence

from ..core.rtp import RtpStats
from .base import (
    BackendEvents,
    Button,
    ClipboardContent,
    Contact,
    NotSupported,
    Phase,
    PhoneBackend,
    Status,
)

logger = logging.getLogger(__name__)

IPHONE = "handstream.backends.iphone:IPhoneBackend"
IPHONE_CAPTURE = "handstream.backends.iphone:IPhoneCapture"
AIRPLAY = "handstream.backends.airplay:AirPlayBackend"
SIMULATED = "handstream.backends.simulated:SimulatedPhone"

_EVENTS = ("status", "connected", "stream_reset", "rotation", "clipboard", "notice", "stream_info", "sound", "battery")
_STOP_SECONDS = 8.0  # time for the connection process to release the phone before it is ended
_RESTART_SECONDS = 2.0
# The connection process exits with this when the code for the phone cannot even be loaded (a part
# missing from the installed app, say). Trying again at once would only fail again.
CANNOT_LOAD = 78  # EX_CONFIG in BSD's sysexits.h: something is missing from the installation
_RETRY_LOAD_SECONDS = 60.0
CANNOT_LOAD_TEXT = (
    "Handstream could not load the part that connects to the phone. Reinstalling Handstream should fix "
    "this. The details are in its log."
)


class ConnectionLost(NotSupported):
    pass


def _safe_exception(error: BaseException) -> Exception:
    """The exception itself if it survives the trip between processes, else a plain stand-in."""
    import pickle

    try:
        pickle.loads(pickle.dumps(error))
        return error  # type: ignore[return-value]
    except Exception:
        return RuntimeError(f"{type(error).__name__}: {error}")


# ---- the window's side ------------------------------------------------------------------------


@dataclass
class RemoteBackend(PhoneBackend):
    target: str = IPHONE
    log_level: int = logging.INFO
    options: dict[str, Any] = field(default_factory=dict)  # passed to the backend's constructor
    stats: RtpStats = field(default_factory=RtpStats)

    def __post_init__(self) -> None:
        self._connection: Optional[Connection] = None
        self._send_lock = threading.Lock()
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._ids = itertools.count(1)
        self._process: Optional[Any] = None

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            context = multiprocessing.get_context("spawn")
            ours, theirs = context.Pipe(duplex=True)
            process = context.Process(
                target=serve,
                args=(theirs, self.target, self.log_level, dict(self.options)),
                name="handstream-connection",
                daemon=True,
            )
            await loop.run_in_executor(None, process.start)
            theirs.close()
            self._process = process
            closed: asyncio.Future[None] = loop.create_future()
            with self._send_lock:
                self._connection = ours
            reader = threading.Thread(
                target=self._read, args=(ours, loop, closed), name="connection-reader", daemon=True
            )
            reader.start()
            try:
                await closed
            except asyncio.CancelledError:
                await self._stop(loop, process)
                raise
            finally:
                with self._send_lock:
                    self._connection = None
                for future in self._pending.values():
                    if not future.done():
                        future.set_exception(ConnectionLost("The connection to the phone restarted."))
                self._pending.clear()
                with contextlib.suppress(Exception):
                    ours.close()
            await loop.run_in_executor(None, process.join, 2)
            if process.exitcode == CANNOT_LOAD:
                logger.warning("the connection process could not load %s; trying again in a minute", self.target)
                self.events.status(Status(Phase.FAILED, CANNOT_LOAD_TEXT))
                await asyncio.sleep(_RETRY_LOAD_SECONDS)
                continue
            logger.warning("the connection process ended (exit code %s); starting it again", process.exitcode)
            self.events.status(Status(Phase.SEARCHING, "The connection stopped unexpectedly. Reconnecting."))
            await asyncio.sleep(_RESTART_SECONDS)

    async def _stop(self, loop: asyncio.AbstractEventLoop, process: Any) -> None:
        self._send(("stop",), quiet=True)
        await loop.run_in_executor(None, process.join, _STOP_SECONDS)
        if process.is_alive():
            logger.warning("the connection process did not stop in time; ending it")
            process.terminate()
            await loop.run_in_executor(None, process.join, 2)

    def _read(self, connection: Connection, loop: asyncio.AbstractEventLoop, closed: asyncio.Future[None]) -> None:
        """Reader thread. Video goes straight on to the decoder; nothing here waits on the loop."""
        events = self.events
        try:
            while True:
                message = connection.recv()
                kind = message[0]
                try:
                    if kind == "au":
                        events.access_unit(message[1], message[2])
                    elif kind == "reply":
                        loop.call_soon_threadsafe(self._resolve, *message[1:])
                    elif kind == "stats":
                        self.stats = message[1]
                    elif kind == "log":
                        record = logging.makeLogRecord(message[1])
                        logging.getLogger(record.name).handle(record)
                    elif kind in _EVENTS:
                        getattr(events, kind)(*message[1:])
                except Exception:
                    # One message this side cannot handle must not end the connection.
                    logger.exception("a %r message from the connection process could not be handled", kind)
        except (EOFError, OSError):
            pass
        except Exception:
            logger.exception("the connection process sent something unreadable")
        finally:
            loop.call_soon_threadsafe(lambda: closed.done() or closed.set_result(None))

    def _resolve(self, call_id: int, ok: bool, value: Any) -> None:
        future = self._pending.pop(call_id, None)
        if future is None or future.done():
            return
        if ok:
            future.set_result(value)
        else:
            future.set_exception(value)

    def _send(self, message: tuple[Any, ...], quiet: bool = False) -> None:
        with self._send_lock:
            connection = self._connection
            if connection is None:
                if quiet:
                    return
                raise ConnectionLost("Not connected.")
            try:
                connection.send(message)
            except (OSError, ValueError) as exc:
                if not quiet:
                    raise ConnectionLost("Not connected.") from exc

    async def _call(self, name: str, *arguments: Any) -> Any:
        future = asyncio.get_running_loop().create_future()
        call_id = next(self._ids)
        self._pending[call_id] = future
        try:
            self._send(("call", call_id, name, arguments))
        except BaseException:
            self._pending.pop(call_id, None)
            raise
        return await future

    # ---- PhoneBackend ----

    async def capture(self) -> bytes:
        return await self._call("capture")

    async def capture_prepared(self, video_thumb: Any, portrait: bool, rotation: int) -> tuple[bytes, bytes, int, int]:
        return await self._call("capture_prepared", video_thumb, portrait, rotation)

    def request_keyframe(self) -> None:
        self._send(("keyframe",), quiet=True)

    def allow_developer_image(self) -> None:
        self._send(("allow_image",), quiet=True)

    async def reveal_developer_mode(self) -> None:
        await self._call("reveal_developer_mode")

    async def touch(self, contacts: Sequence[Contact]) -> None:
        await self._call("touch", list(contacts))

    async def keys(self, usages: Sequence[int]) -> None:
        await self._call("keys", list(usages))

    async def button(self, button: Button) -> None:
        await self._call("button", button)

    async def rotate(self, clockwise: bool) -> None:
        await self._call("rotate", clockwise)

    async def set_clipboard(self, content: ClipboardContent) -> None:
        await self._call("set_clipboard", content)

    async def set_audio(self, enabled: bool) -> None:
        await self._call("set_audio", enabled)

    async def set_wireless(self, enabled: bool) -> None:
        # Remembered for the next start of the connection process, too.
        self.options["wireless"] = enabled
        await self._call("set_wireless", enabled)

    async def set_sound_tap(self, enabled: bool) -> None:
        await self._call("set_sound_tap", enabled)

    async def set_battery_reports(self, enabled: bool) -> None:
        await self._call("set_battery_reports", enabled)


# ---- the connection process's side --------------------------------------------------------------


class _PipeLogHandler(logging.Handler):
    def __init__(self, send: Any) -> None:
        super().__init__()
        self._send = send

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.exc_info:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            fields = dict(record.__dict__, msg=record.getMessage(), args=None, exc_info=None)
            fields.pop("message", None)
            self._send(("log", fields))
        except Exception:
            pass


def drawing_app() -> Any:
    """A Qt application object with no window, for drawing in the connection process."""
    from PySide6.QtGui import QGuiApplication

    # Without a window system Qt finds no fonts of its own, and text comes out as empty boxes.
    windows = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(windows, "Fonts"))
    return QGuiApplication(["handstream-connection", "-platform", "offscreen"])


def _can_draw_text() -> bool:
    """For the tests: run in a process of its own, as the connection is."""
    from PySide6.QtGui import QFont, QFontMetrics

    _app = drawing_app()  # noqa: F841
    return QFontMetrics(QFont("Segoe UI")).inFont("A")


def serve(connection: Connection, target: str, log_level: int, options: Optional[dict[str, Any]] = None) -> None:
    """Entry point of the connection process."""
    lock = threading.Lock()

    def send(message: tuple[Any, ...]) -> None:
        with lock:
            connection.send(message)

    root = logging.getLogger()
    root.handlers[:] = [_PipeLogHandler(send)]
    root.setLevel(logging.WARNING)
    logging.getLogger("handstream").setLevel(log_level)
    logging.getLogger("pymobiledevice3").setLevel(logging.ERROR)  # can log protocol traffic
    sys.setswitchinterval(0.001)

    try:
        if target == SIMULATED:  # it draws with Qt, which needs an application object; no window
            _app = drawing_app()  # noqa: F841
        module_name, class_name = target.split(":")
        backend_class = getattr(importlib.import_module(module_name), class_name)
    except Exception:
        # Said in the window's log. Left to escape, it would be printed to an error stream that an
        # app without a console doesn't have, and Windows would show that failure in a box instead.
        logging.getLogger("handstream").exception("the connection process could not load %s", target)
        raise SystemExit(CANNOT_LOAD) from None
    loop = asyncio.SelectorEventLoop()  # the tunnel's network stack needs a selector loop
    asyncio.set_event_loop(loop)

    events = BackendEvents(
        status=lambda status: send(("status", status)),
        connected=lambda info: send(("connected", info)),
        access_unit=lambda data, key: send(("au", data, key)),
        stream_reset=lambda codec="hevc": send(("stream_reset", codec)),
        rotation=lambda degrees: send(("rotation", degrees)),
        clipboard=lambda content: send(("clipboard", content)),
        notice=lambda text: send(("notice", text)),
        stream_info=lambda info: send(("stream_info", info)),
        sound=lambda pcm, rate: send(("sound", pcm, rate)),
        battery=lambda level: send(("battery", level)),
    )
    backend: PhoneBackend = backend_class(events=events, **(options or {}))
    tasks: set[asyncio.Task[Any]] = set()

    async def call(call_id: int, name: str, arguments: tuple[Any, ...]) -> None:
        try:
            result = await getattr(backend, name)(*arguments)
            send(("reply", call_id, True, result))
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            send(("reply", call_id, False, _safe_exception(exc)))

    def dispatch(message: tuple[Any, ...]) -> None:
        kind = message[0]
        if kind == "call":
            task = loop.create_task(call(*message[1:]))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        elif kind == "keyframe":
            backend.request_keyframe()
        elif kind == "allow_image":
            backend.allow_developer_image()

    async def report() -> None:
        from ..core.perf import perf

        while True:
            await asyncio.sleep(1.0)
            stats = getattr(backend, "stats", None)
            if stats is not None:
                send(("stats", stats))
            perf.flush()

    async def main() -> None:
        reporter = asyncio.create_task(report())
        try:
            await backend.run()
        finally:
            reporter.cancel()

    main_task = loop.create_task(main())

    def read() -> None:
        try:
            while True:
                message = connection.recv()
                if message[0] == "stop":
                    break
                loop.call_soon_threadsafe(dispatch, message)
        except (EOFError, OSError):
            pass  # the window's process is gone
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(main_task.cancel)

    threading.Thread(target=read, name="commands", daemon=True).start()
    try:
        loop.run_until_complete(main_task)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    except BaseException:
        logging.getLogger("handstream").exception("the connection process failed")
    finally:
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()
        with contextlib.suppress(Exception):
            connection.close()
    # Background threads of the device library must not hold the process open.
    os._exit(0)
