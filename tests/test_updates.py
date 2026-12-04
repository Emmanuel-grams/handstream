"""Telling an installed copy about a new version: what is asked, and what the answer means."""

import email.message
import hashlib
import io
import json
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from handstream.core import updates

APP = QCoreApplication.instance() or QCoreApplication([])
INSTALLER = b"MZ" + bytes(range(256)) * 300  # stands in for Handstream-Setup-9.1.0.exe
DIGEST = hashlib.sha256(INSTALLER).hexdigest()


def redirect_to(location: str, code: int = 302) -> mock.Mock:
    """An opener whose answer is GitHub's: a redirect, not followed."""
    headers = email.message.Message()
    headers["Location"] = location
    opener = mock.Mock()
    opener.open.side_effect = urllib.error.HTTPError(updates.LATEST, code, "Found", headers, None)
    return opener


class VersionTests(unittest.TestCase):
    def test_version_numbers(self) -> None:
        self.assertEqual(updates.parse_version("v0.2.0"), (0, 2, 0))
        self.assertEqual(updates.parse_version("1.4"), (1, 4, 0))
        self.assertIsNone(updates.parse_version("v1.0-beta"))
        self.assertIsNone(updates.parse_version("latest"))

    def test_newer(self) -> None:
        self.assertTrue(updates.is_newer("0.2.0", "0.1.1"))
        self.assertTrue(updates.is_newer("0.10.0", "0.9.9"))  # as numbers, not as text
        self.assertFalse(updates.is_newer("0.1.1", "0.1.1"))
        self.assertFalse(updates.is_newer("0.1.0", "0.1.1"))
        self.assertFalse(updates.is_newer("nonsense", "0.1.1"))

    def test_once_a_day(self) -> None:
        now = time.time()
        self.assertTrue(updates.due(0.0, now))
        self.assertFalse(updates.due(now - 3600, now))
        self.assertTrue(updates.due(now - 25 * 3600, now))
        self.assertTrue(updates.due(now + 3600, now))  # a clock set back: ask again rather than never

    def test_release_page(self) -> None:
        self.assertEqual(updates.release_page("0.2.0"), "https://github.com/Emmanuel-grams/handstream/releases/tag/v0.2.0")


class LatestVersionTests(unittest.TestCase):
    def ask(self, opener: mock.Mock) -> str:
        with mock.patch.object(updates.urllib.request, "build_opener", return_value=opener):
            return updates.latest_version()

    def test_the_answer_is_where_github_points(self) -> None:
        opener = redirect_to("https://github.com/Emmanuel-grams/handstream/releases/tag/v0.3.1")
        self.assertEqual(self.ask(opener), "0.3.1")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "HEAD")  # only the headers: no page, no download
        self.assertEqual(request.full_url, updates.LATEST)
        self.assertEqual(set(request.headers), {"User-agent"})  # nothing else about this PC
        self.assertTrue(request.headers["User-agent"].startswith("Handstream/"))

    def test_anything_unexpected_is_no_answer(self) -> None:
        for location in (
            "https://example.com/Emmanuel-grams/handstream/releases/tag/v9.0.0",  # another site
            "https://github.com/Emmanuel-grams/handstream/releases",  # no release at all
            "https://github.com/Emmanuel-grams/handstream/releases/tag/nightly",  # not a version
        ):
            with self.subTest(location=location), self.assertRaises(ValueError):
                self.ask(redirect_to(location))

    def test_github_failing_is_no_answer(self) -> None:
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError(updates.LATEST, 503, "Unavailable", email.message.Message(), None)
        with self.assertRaises(urllib.error.HTTPError):
            self.ask(opener)



def release(version: str = "9.1.0", **changes) -> dict:  # type: ignore[no-untyped-def]
    """GitHub's answer about a release, as it gives it for Handstream's."""
    asset = {
        "name": f"Handstream-Setup-{version}.exe",
        "state": "uploaded",
        "size": len(INSTALLER),
        "digest": f"sha256:{DIGEST}",
        "browser_download_url": f"https://github.com/Emmanuel-grams/handstream/releases/download/v{version}/Handstream-Setup-{version}.exe",
    }
    asset.update(changes.pop("asset", {}))
    answer = {"tag_name": f"v{version}", "draft": False, "prerelease": False, "assets": [asset]}
    answer.update(changes)
    return answer


def answering(body: bytes) -> mock.Mock:
    opener = mock.Mock()
    opener.open.return_value.__enter__ = lambda self: io.BytesIO(body)
    opener.open.return_value.__exit__ = lambda self, *exc: False
    return opener


class FindInstallerTests(unittest.TestCase):
    def find(self, answer, version: str = "9.1.0") -> updates.Installer:  # type: ignore[no-untyped-def]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.opener = answering(body)
        with mock.patch.object(updates.urllib.request, "build_opener", return_value=self.opener):
            return updates.find_installer(version)

    def test_the_installer_as_github_describes_it(self) -> None:
        found = self.find(release())
        self.assertEqual(found, updates.Installer("9.1.0", updates.installer_url("9.1.0"), len(INSTALLER), DIGEST))
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/Emmanuel-grams/handstream/releases/tags/v9.1.0")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(set(request.headers), {"User-agent", "Accept", "X-github-api-version"})  # nothing about this PC

    def test_anything_unexpected_is_refused(self) -> None:
        for why, answer in (
            ("another release", release(tag_name="v9.0.0")),
            ("a draft", release(draft=True)),
            ("a pre-release", release(prerelease=True)),
            ("no installer", release(assets=[])),
            ("another file", release(asset={"name": "Handstream-Setup-9.1.0.msi"})),
            ("half uploaded", release(asset={"state": "starter"})),
            ("from elsewhere", release(asset={"browser_download_url": "https://example.com/Handstream-Setup-9.1.0.exe"})),
            ("no fingerprint", release(asset={"digest": None})),
            ("another kind of fingerprint", release(asset={"digest": "md5:0123456789abcdef0123456789abcdef"})),
            ("no size", release(asset={"size": 0})),
            ("far too big", release(asset={"size": 5 << 30})),
            ("not JSON", b"<html>"),
            ("not a release", b"[]"),
        ):
            with self.subTest(why), self.assertRaises(updates.UpdateError):
                self.find(answer)

    def test_no_such_release(self) -> None:
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError("x", 404, "Not Found", email.message.Message(), None)
        with mock.patch.object(updates.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(updates.UpdateError, "no release 9.1.0"):
                updates.find_installer("9.1.0")

    def test_only_a_version_number(self) -> None:
        with self.assertRaises(updates.UpdateError):
            updates.find_installer("../../evil")


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.installer = updates.Installer("9.1.0", updates.installer_url("9.1.0"), len(INSTALLER), DIGEST)

    def fetch(self, body: bytes, installer=None, cancelled=lambda: False) -> Path:  # type: ignore[no-untyped-def]
        self.seen: list[tuple[int, int]] = []
        self.opener = answering(body)
        with mock.patch.object(updates.urllib.request, "build_opener", return_value=self.opener) as build:
            path = updates.download(installer or self.installer, self.folder, lambda *a: self.seen.append(a), cancelled)
        self.assertEqual(build.call_args.args, (updates._GitHubOnly,))
        return path

    def files(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir())

    def test_kept_when_it_matches(self) -> None:
        path = self.fetch(INSTALLER)
        self.assertEqual(path, self.folder / "Handstream-Setup-9.1.0.exe")
        self.assertEqual(path.read_bytes(), INSTALLER)
        self.assertEqual(self.files(), ["Handstream-Setup-9.1.0.exe"])
        self.assertEqual(self.seen[-1], (len(INSTALLER), len(INSTALLER)))
        self.assertEqual(self.opener.open.call_args.args[0].full_url, updates.installer_url("9.1.0"))

    def test_thrown_away_when_it_does_not(self) -> None:
        changed = INSTALLER[:-1] + b"!"
        for why, body in (("one byte changed", changed), ("too short", INSTALLER[:-10]), ("too long", INSTALLER + b"!")):
            with self.subTest(why), self.assertRaises(updates.UpdateError):
                self.fetch(body)
            self.assertEqual(self.files(), [])  # not even the part

    def test_cancelled(self) -> None:
        with self.assertRaises(updates.UpdateCancelled):
            self.fetch(INSTALLER, cancelled=lambda: True)
        self.assertEqual(self.files(), [])

    def test_only_from_github(self) -> None:
        elsewhere = updates.Installer("9.1.0", "https://example.com/Handstream-Setup-9.1.0.exe", len(INSTALLER), DIGEST)
        with self.assertRaises(updates.UpdateError):
            self.fetch(INSTALLER, installer=elsewhere)

    def test_redirects_only_to_githubs_file_servers(self) -> None:
        follow = updates._GitHubOnly()
        request = urllib.request.Request(updates.installer_url("9.1.0"))
        for place in ("https://release-assets.githubusercontent.com/x?sig=1", "https://objects.githubusercontent.com/x"):
            self.assertEqual(follow.redirect_request(request, None, 302, "Found", {}, place).full_url, place)
        for place in ("http://release-assets.githubusercontent.com/x", "https://example.com/x", "https://githubusercontent.com.evil.example/x"):
            with self.subTest(place), self.assertRaises(updates.UpdateError):
                follow.redirect_request(request, None, 302, "Found", {}, place)

    def test_earlier_installers_go(self) -> None:
        for name in ("Handstream-Setup-9.0.0.exe", "Handstream-Setup-9.1.0.exe.part", "keep.txt"):
            (self.folder / name).write_bytes(b"x")
        updates.remove_installers(self.folder)
        self.assertEqual(self.files(), ["keep.txt"])


class RunInstallerTests(unittest.TestCase):
    def test_silent_and_opens_the_app_again_as_it_was(self) -> None:
        path = Path(tempfile.gettempdir()) / "Handstream-Setup-9.1.0.exe"
        for in_tray, how in ((True, "tray"), (False, "window")):
            with mock.patch.object(updates.subprocess, "Popen") as popen:
                updates.run_installer(path, in_tray)
            args, kwargs = popen.call_args
            self.assertEqual(args[0], [str(path), "/SILENT", "/NORESTART", "/SP-", f"/RELAUNCH={how}"])
            self.assertTrue(kwargs["creationflags"] & subprocess.DETACHED_PROCESS)  # it outlives the app


class UpdateDownloaderTests(unittest.TestCase):
    def run_it(self, fetch) -> tuple[list, list, list]:  # type: ignore[no-untyped-def]
        folder = Path(tempfile.mkdtemp())
        found = updates.Installer("9.1.0", updates.installer_url("9.1.0"), 1000, DIGEST)
        downloader = updates.UpdateDownloader(find=lambda version: found, fetch=fetch, folder=folder)
        progress, finished, failed = [], [], []
        downloader.progress.connect(lambda *a: progress.append(a))
        downloader.finished.connect(finished.append)
        downloader.failed.connect(failed.append)
        self.assertTrue(downloader.start("9.1.0"))
        self.assertFalse(downloader.start("9.1.0"))  # one at a time
        end = time.monotonic() + 5
        while (downloader.busy or not (finished or failed)) and time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.005)
        APP.processEvents()
        return progress, finished, failed

    def test_finished(self) -> None:
        def fetch(installer, folder, progress, cancelled):  # type: ignore[no-untyped-def]
            for done in range(0, 1001, 5):  # 201 reports: a hundred and one get through
                progress(done, 1000)
            return folder / "Handstream-Setup-9.1.0.exe"

        progress, finished, failed = self.run_it(fetch)
        self.assertEqual([p.name for p in finished], ["Handstream-Setup-9.1.0.exe"])
        self.assertEqual(failed, [])
        self.assertEqual(len(progress), 101)

    def test_failed_in_words(self) -> None:
        for problem, words in (
            (updates.UpdateError("The download stopped before the end."), "The download stopped before the end."),
            (urllib.error.URLError("no route"), "GitHub couldn't be reached just now."),
            (TimeoutError(), "GitHub couldn't be reached just now."),
        ):
            def fetch(*_args, problem=problem):  # type: ignore[no-untyped-def]
                raise problem

            with self.subTest(words):
                _, finished, failed = self.run_it(fetch)
                self.assertEqual((finished, failed), ([], [words]))


if __name__ == "__main__":
    unittest.main()
