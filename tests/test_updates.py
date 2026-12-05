"""Telling an installed copy about a new version: what is asked, and what the answer means."""

import base64
import email.message
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PySide6.QtCore import QCoreApplication

from handstream.core import updates

APP = QCoreApplication.instance() or QCoreApplication([])
INSTALLER = b"MZ" + bytes(range(256)) * 300  # stands in for Handstream-Setup-9.1.0.exe
DIGEST = hashlib.sha256(INSTALLER).hexdigest()


def raw(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


KEY = Ed25519PrivateKey.generate()  # stands in for Handstream's key
KEY_ID = updates.key_id(raw(KEY))
OTHER_KEY = Ed25519PrivateKey.generate()  # someone else's


def signature(version: str = "9.1.0", size: int = len(INSTALLER), sha256: str = DIGEST, key=KEY, name=None) -> bytes:  # type: ignore[no-untyped-def]
    """A signature file as tools/sign_release.py writes it."""
    text = updates.signed_text(name or updates.key_id(raw(key)), version, size, sha256)
    return text + b"signature: " + base64.b64encode(key.sign(text)) + b"\n"


def with_our_key(test: unittest.TestCase) -> None:
    patcher = mock.patch.dict(updates.RELEASE_KEYS, {KEY_ID: base64.b64encode(raw(KEY)).decode()}, clear=True)
    patcher.start()
    test.addCleanup(patcher.stop)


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


class ReleaseKeyTests(unittest.TestCase):
    def test_handstreams_key_is_in(self) -> None:
        updates.self_check()  # a known signature checks out; each key is one, under its own name
        self.assertEqual(len(updates.RELEASE_KEYS), 1)

    def test_a_key_under_another_name_is_caught(self) -> None:
        with mock.patch.dict(updates.RELEASE_KEYS, {KEY_ID: base64.b64encode(raw(OTHER_KEY)).decode()}, clear=True):
            with self.assertRaises(ValueError):
                updates.self_check()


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
    signed = {
        "name": f"Handstream-Setup-{version}.exe.sig",
        "state": "uploaded",
        "size": 300,
        "browser_download_url": f"https://github.com/Emmanuel-grams/handstream/releases/download/v{version}/Handstream-Setup-{version}.exe.sig",
    }
    signed.update(changes.pop("signature", {}))
    answer = {"tag_name": f"v{version}", "draft": False, "prerelease": False, "assets": [asset, signed]}
    answer.update(changes)
    return answer


def answering(body: bytes) -> mock.Mock:
    opener = mock.Mock()
    opener.open.return_value.__enter__ = lambda self: io.BytesIO(body)
    opener.open.return_value.__exit__ = lambda self, *exc: False
    return opener


def github(answer: bytes, signed: bytes) -> mock.Mock:
    """An opener that answers as GitHub does: about the release from the API, and with the signature
    file from the release."""
    opener = mock.Mock()

    def open_(request, timeout=None):  # type: ignore[no-untyped-def]
        body = signed if request.full_url.endswith(".sig") else answer
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(body)
        return response

    opener.open.side_effect = open_
    return opener


class FindInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        with_our_key(self)

    def find(self, answer, version: str = "9.1.0", signed: bytes = b"") -> updates.Installer:  # type: ignore[no-untyped-def]
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.opener = github(body, signed or signature())
        with mock.patch.object(updates.urllib.request, "build_opener", return_value=self.opener) as self.build:
            return updates.find_installer(version)

    def test_the_installer_as_github_describes_it(self) -> None:
        found = self.find(release())
        self.assertEqual(found, updates.Installer("9.1.0", updates.installer_url("9.1.0"), len(INSTALLER), DIGEST))
        about, signed = (call.args[0] for call in self.opener.open.call_args_list)
        self.assertEqual(about.full_url, "https://api.github.com/repos/Emmanuel-grams/handstream/releases/tags/v9.1.0")
        self.assertEqual(about.get_method(), "GET")
        self.assertEqual(set(about.headers), {"User-agent", "Accept", "X-github-api-version"})  # nothing about this PC
        # The signature comes from the release, like the installer: only from GitHub's file servers.
        self.assertEqual(signed.full_url, updates.signature_url("9.1.0"))
        self.assertEqual(set(signed.headers), {"User-agent"})
        self.assertEqual([call.args for call in self.build.call_args_list], [(updates._Stay,), (updates._GitHubOnly,)])

    def test_only_a_release_signed_with_handstreams_key(self) -> None:
        changed = bytearray(signature())
        changed[-5] ^= 1  # one character of the signature
        for why, answer, signed in (
            ("no signature", release(assets=[release()["assets"][0]]), b""),
            ("the signature elsewhere", release(signature={"browser_download_url": "https://example.com/x.sig"}), b""),
            ("half uploaded", release(signature={"state": "starter"}), b""),
            ("a signature far too big", release(signature={"size": 5000}), b""),
            ("an answer far too big", release(), signature() + b"x" * 5000),
            ("of another version", release(), signature(version="9.0.0")),
            ("of another installer", release(), signature(sha256="0" * 64)),
            ("of another size", release(), signature(size=len(INSTALLER) - 1)),
            ("GitHub's fingerprint isn't the signed one", release(asset={"digest": "sha256:" + "1" * 64}), b""),
            ("by someone else's key", release(), signature(key=OTHER_KEY)),
            ("by someone else's key, under ours", release(), signature(key=OTHER_KEY, name=KEY_ID)),
            ("changed", release(), bytes(changed)),
            ("Windows' line ends", release(), signature().replace(b"\n", b"\r\n")),
            ("a line more", release(), signature() + b"note: hi\n"),
            ("not a signature", release(), b"<html>Not Found</html>"),
        ):
            with self.subTest(why), self.assertRaises(updates.SignatureError) as caught:
                self.find(answer, signed=signed)
            self.assertFalse(caught.exception.page_helps)  # GitHub's page is no way round then
            self.assertIn("can't be trusted. Don't install it by hand.", str(caught.exception))

    def test_the_signature_checked(self) -> None:
        self.assertEqual(updates.check_signature(signature(), "9.1.0", len(INSTALLER), DIGEST), KEY_ID)
        with self.assertRaises(updates.SignatureError):
            updates.check_signature(signature(), "9.1.1", len(INSTALLER), DIGEST)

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
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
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
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        found = updates.Installer("9.1.0", updates.installer_url("9.1.0"), 1000, DIGEST)
        downloader = updates.UpdateDownloader(find=lambda version: found, fetch=fetch, folder=folder)
        progress, finished, failed = [], [], []
        downloader.progress.connect(lambda *a: progress.append(a))
        downloader.finished.connect(finished.append)
        downloader.failed.connect(lambda *a: failed.append(a))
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
        unsigned = "Version 9.1.0 isn't signed with Handstream's key, so it can't be trusted. Don't install it by hand."
        for problem, words, page_helps in (
            (updates.UpdateError("The download stopped before the end."), "The download stopped before the end.", True),
            (urllib.error.URLError("no route"), "GitHub couldn't be reached just now.", True),
            (TimeoutError(), "GitHub couldn't be reached just now.", True),
            (updates.SignatureError(unsigned), unsigned, False),
        ):
            def fetch(*_args, problem=problem):  # type: ignore[no-untyped-def]
                raise problem

            with self.subTest(words):
                _, finished, failed = self.run_it(fetch)
                self.assertEqual((finished, failed), ([], [(words, page_helps)]))


if __name__ == "__main__":
    unittest.main()
