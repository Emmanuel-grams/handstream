"""Starting: the log comes first and keeps every error, and a second copy talks to the one that runs."""

import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication

from handstream import __main__ as start

APP = QApplication.instance() or QApplication(sys.argv[:1])

SECOND_COPY = """
import logging, sys
from PySide6.QtCore import QCoreApplication
from handstream.__main__ import _tell_running_copy

logging.basicConfig(level=logging.INFO, format="%(message)s")
app = QCoreApplication(sys.argv[:1])
print(_tell_running_copy(sys.argv[1], sys.argv[2] == "show"))
"""


class LoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        root, ours = logging.getLogger(), logging.getLogger("handstream")
        handlers, level, our_level = root.handlers[:], root.level, ours.level

        def restore() -> None:  # before the folder goes: Windows can't delete an open log
            for handler in root.handlers:
                handler.close()
            root.handlers[:] = handlers
            root.setLevel(level)
            ours.setLevel(our_level)

        self.addCleanup(restore)

    def set_up(self, folder: Path) -> None:
        with mock.patch.object(sys, "stderr", None):  # as when Windows starts it: no console
            start._set_up_logging(False, folder)

    def test_the_log_replaces_whatever_logging_there_was(self) -> None:
        earlier = logging.StreamHandler()
        logging.getLogger().addHandler(earlier)
        self.set_up(self.folder)
        handlers = logging.getLogger().handlers
        self.assertNotIn(earlier, handlers)
        self.assertEqual([type(h).__name__ for h in handlers], ["RotatingFileHandler"])

    def test_every_letter_reaches_the_file(self) -> None:
        self.set_up(self.folder)
        logging.getLogger("handstream.test").info("connected to Zoë’s iPhone 🍎")
        for handler in logging.getLogger().handlers:
            handler.flush()
        self.assertIn("Zoë’s iPhone 🍎", (self.folder / "handstream.log").read_text(encoding="utf-8"))

    def test_it_starts_when_the_log_cant_be_written(self) -> None:
        blocked = self.folder / "a file, not a folder"
        blocked.write_text("")
        self.set_up(blocked)
        self.assertEqual([type(h).__name__ for h in logging.getLogger().handlers], ["NullHandler"])


class ErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        hooks = sys.excepthook, threading.excepthook

        def restore() -> None:
            sys.excepthook, threading.excepthook = hooks

        self.addCleanup(restore)
        start._log_errors()

    def test_an_error_nobody_caught_is_written_down(self) -> None:
        error = ValueError("broken")
        with self.assertLogs("handstream.start", "CRITICAL") as logs:
            sys.excepthook(ValueError, error, None)
        self.assertIn("didn't handle", logs.output[0])

    def test_an_error_on_a_thread_is_written_down(self) -> None:
        def fail() -> None:
            raise RuntimeError("broken")

        with self.assertLogs("handstream.start", "ERROR") as logs:
            thread = threading.Thread(target=fail, name="probe")
            thread.start()
            thread.join()
        self.assertIn("the probe thread stopped with an error", logs.output[0])

    def test_an_error_already_written_down_is_not_written_twice(self) -> None:
        error = ValueError("broken")
        error._handstream_logged = True
        with self.assertNoLogs("handstream.start"):
            sys.excepthook(ValueError, error, None)


class RunningCopyTests(unittest.TestCase):
    count = 0

    def name(self) -> str:
        RunningCopyTests.count += 1
        return f"handstream-test-{os.getpid()}-{RunningCopyTests.count}"

    def server(self, name: str) -> QLocalServer:
        """A copy that is stuck: it takes the connection and never answers."""
        server = QLocalServer()
        self.assertTrue(server.listen(name))
        self.addCleanup(server.close)
        return server

    def ask(self, name: str, show: bool = True, **timing) -> tuple[threading.Thread, list[bool]]:
        """The second copy, on a thread, so that this one can answer meanwhile."""
        result: list[bool] = []
        thread = threading.Thread(target=lambda: result.append(start._tell_running_copy(name, show, **timing)))
        thread.start()
        return thread, result

    def wait(self, thread: threading.Thread, seconds: float = 8.0) -> None:
        end = time.monotonic() + seconds
        while thread.is_alive() and time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.005)
        self.assertFalse(thread.is_alive())

    def test_with_no_copy_running_this_one_starts(self) -> None:
        self.assertFalse(start._tell_running_copy(self.name(), show=True))

    def second_copy(self, name: str, show: bool) -> tuple[str, str]:
        """A second copy is a process of its own (on a thread, its waiting would hold up this one's
        answer). What it decided, and what it wrote in the log."""
        process = subprocess.Popen(
            [sys.executable, "-c", SECOND_COPY, name, "show" if show else "tray"],
            cwd=Path(__file__).resolve().parent.parent,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        end = time.monotonic() + 20
        while process.poll() is None and time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.005)
        if process.poll() is None:
            process.kill()
        out, err = process.communicate()
        return out.strip(), err

    def listen(self, name: str) -> list[bool]:
        shown: list[bool] = []
        server = start._listen_for_copies(name, APP, mock.Mock(show_from_tray=lambda: shown.append(True)))
        self.addCleanup(server.deleteLater)
        self.addCleanup(server.close)
        return shown

    def test_the_running_copy_answers_and_shows_its_window(self) -> None:
        name = self.name()
        shown = self.listen(name)
        decided, said = self.second_copy(name, show=True)
        self.assertEqual(decided, "True", said)  # the second copy ends
        self.assertEqual(shown, [True])
        self.assertIn(f"already running (ok, process {os.getpid()}); it was asked to show its window", said)

    def test_at_sign_in_the_running_copy_stays_hidden(self) -> None:
        name = self.name()
        shown = self.listen(name)
        decided, said = self.second_copy(name, show=False)
        self.assertEqual((decided, shown), ("True", []), said)

    def test_a_copy_that_is_closing_is_waited_for(self) -> None:
        name = self.name()
        server = self.server(name)
        began = time.monotonic()
        thread, result = self.ask(name, answer_ms=150, closing_seconds=6)
        while time.monotonic() - began < 0.6:
            time.sleep(0.01)
        server.close()  # it has closed
        self.wait(thread)
        self.assertEqual(result, [False])  # so this one starts
        self.assertLess(time.monotonic() - began, 3)

    def test_a_stuck_copy_ends_this_one_and_says_so(self) -> None:
        name = self.name()
        self.server(name)
        with self.assertLogs("handstream.start", "WARNING") as logs:
            thread, result = self.ask(name, answer_ms=150, closing_seconds=0.5)
            self.wait(thread)
        self.assertEqual(result, [True])
        self.assertTrue(any("doesn't answer is still running" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
