"""A new version: telling an installed copy that it is there, and installing it when asked.

Once a day it asks GitHub one thing: where the project's "latest release" page leads. The answer is a
page whose address ends in the newest version's number. Nothing about this PC or the phone is sent and
nothing is downloaded: the window only says that the new version is there.

Only when the user asks for the update does it ask GitHub about that version's installer and its
signature. The signature, made with Handstream's own key (tools/sign_release.py), must name exactly
that version's installer, with its size and SHA-256 fingerprint; GitHub's own size and fingerprint for
it must be the same. Then the installer is downloaded from the release, and only an installer with that
size and fingerprint is started. It installs over this copy and opens it again.

So a release is installed only if Handstream's key signed it: someone who got into the GitHub account
could publish one, but couldn't sign it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from PySide6.QtCore import QObject, QStandardPaths, Signal

from .. import __version__

logger = logging.getLogger(__name__)

# The public half of the key that signs Handstream's installers (Ed25519), by its name: the start of its
# SHA-256. Its private half is kept by Handstream's maker, never in this repository.
RELEASE_KEYS: dict[str, str] = {
    "45f92cb1eb4353f1": "9wxe7ijTzG6+gyDgRv/IOQETNS2gJ7gyyXdBQTX6en8=",  # made 2026-12-05
}

RELEASES = "https://github.com/Emmanuel-grams/handstream/releases"
LATEST = RELEASES + "/latest"
API = "https://api.github.com/repos/Emmanuel-grams/handstream"
CHECK_EVERY = 24 * 3600  # seconds
_REDIRECTS = (301, 302, 303, 307, 308)
# Where GitHub keeps a release's files. A download is followed only to these, and only over HTTPS.
DOWNLOAD_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"})
_MOST = 1 << 30  # bytes; an installer is about 120 MB
_ANSWER_MOST = 1 << 20  # bytes of GitHub's answer about a release
_SIGNATURE_MOST = 4096  # bytes; a signature file is about 300
_CHUNK = 1 << 16
SIGNATURE_HEADER = "Handstream release signature"
_BY_HAND = "Don't install it by hand."
# RFC 8032, section 7.1, test 1: a known signature, to show that signatures can be checked at all.
_KNOWN_KEY = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
_KNOWN_SIGNATURE = (
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
)


class UpdateError(Exception):
    """Something about the update is not as it should be. The message is in words for the window."""

    page_helps = True  # GitHub's release page is still a way round


class SignatureError(UpdateError):
    """The release isn't signed with Handstream's key. Then GitHub's page is no way round either."""

    page_helps = False


class UpdateCancelled(Exception):
    pass


def parse_version(text: str) -> Optional[tuple[int, ...]]:
    """(0, 2, 0) from "v0.2.0" or "0.2"; None when it is not a plain version number."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", text.strip())
    if match is None:
        return None
    return tuple(int(part or 0) for part in match.groups())


def is_newer(latest: str, current: str = __version__) -> bool:
    new, old = parse_version(latest), parse_version(current)
    return new is not None and old is not None and new > old


def release_page(version: str) -> str:
    return f"{RELEASES}/tag/v{version}"


def installer_name(version: str) -> str:
    return f"Handstream-Setup-{version}.exe"


def installer_url(version: str) -> str:
    return f"{RELEASES}/download/v{version}/{installer_name(version)}"


def signature_name(version: str) -> str:
    return installer_name(version) + ".sig"


def signature_url(version: str) -> str:
    return installer_url(version) + ".sig"


def key_id(public: bytes) -> str:
    """A key's name: the start of its SHA-256."""
    return hashlib.sha256(public).hexdigest()[:16]


def signed_text(key: str, version: str, size: int, sha256: str) -> bytes:
    """What a signature covers: this version's installer by its name, size and SHA-256, and the key."""
    return (
        f"{SIGNATURE_HEADER}\nkey: {key}\nversion: {version}\nfile: {installer_name(version)}\n"
        f"size: {size}\nsha256: {sha256}\n"
    ).encode("ascii")


def check_signature(signature: bytes, version: str, size: int, sha256: str) -> str:
    """Check that a signature file is a signature by one of RELEASE_KEYS of exactly this version's
    installer, with this size and SHA-256. Returns the key's name; raises SignatureError.

    The file is the signed text and a last line, ``signature: <Ed25519 signature in base64>``."""
    wrong = SignatureError(f"Version {version}'s signature doesn't match it, so it can't be trusted. {_BY_HAND}")
    lines = signature.split(b"\n")
    if len(lines) != 8 or lines[7] != b"" or not lines[1].startswith(b"key: ") or not lines[6].startswith(b"signature: "):
        raise wrong
    key = lines[1][len(b"key: ") :].decode("ascii", "replace")
    if key not in RELEASE_KEYS:
        raise SignatureError(f"Version {version} isn't signed with Handstream's key, so it can't be trusted. {_BY_HAND}")
    text = signed_text(key, version, size, sha256)
    if b"\n".join(lines[:6]) + b"\n" != text:
        raise wrong
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(RELEASE_KEYS[key], validate=True))
        public.verify(base64.b64decode(lines[6][len(b"signature: ") :], validate=True), text)
    except (ValueError, InvalidSignature) as error:
        raise wrong from error
    return key


def self_check() -> None:
    """Raises if signatures can't be checked: a known signature fails, or a key in RELEASE_KEYS isn't
    one or isn't under its own name. The built app runs this in its self-test (handstream/selftest.py)."""
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(_KNOWN_KEY)).verify(bytes.fromhex(_KNOWN_SIGNATURE), b"")
    if not RELEASE_KEYS:
        raise ValueError("there is no release key")
    for key, public in RELEASE_KEYS.items():
        raw = base64.b64decode(public, validate=True)
        Ed25519PublicKey.from_public_bytes(raw)
        if key_id(raw) != key:
            raise ValueError(f"release key {key} is under another key's name")


def _agent() -> dict[str, str]:
    return {"User-Agent": f"Handstream/{__version__}"}


class _Stay(urllib.request.HTTPRedirectHandler):
    """Don't follow the redirect: where it points is the answer."""

    def redirect_request(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        return None


class _GitHubOnly(urllib.request.HTTPRedirectHandler):
    """A download goes from the release's address to GitHub's file servers. Anywhere else, or
    without HTTPS, and it stops."""

    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        address = urlparse(newurl)
        if address.scheme != "https" or address.hostname not in DOWNLOAD_HOSTS:
            raise UpdateError(f"GitHub sent the download somewhere unexpected ({address.hostname}), so it stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def latest_version(timeout: float = 10.0) -> str:
    """The newest released version's number, as GitHub says. Raises when it can't be found out."""
    request = urllib.request.Request(LATEST, method="HEAD", headers=_agent())
    try:
        with urllib.request.build_opener(_Stay).open(request, timeout=timeout) as response:
            location = response.headers.get("Location")
    except urllib.error.HTTPError as error:
        if error.code not in _REDIRECTS:
            raise
        location = error.headers.get("Location")
    if not location:
        raise ValueError("GitHub did not point to a release")
    address = urlparse(location)
    tag = address.path.rstrip("/").rsplit("/", 1)[-1]
    if address.netloc not in ("", "github.com") or "/releases/tag/" not in address.path or parse_version(tag) is None:
        raise ValueError(f"GitHub pointed somewhere unexpected: {location}")
    return tag.lstrip("v")


def due(last_check: float, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return not 0 <= now - last_check < CHECK_EVERY


@dataclass(frozen=True)
class Installer:
    """A version's installer, as GitHub describes it."""

    version: str
    url: str
    size: int  # bytes
    sha256: str  # hex


def find_installer(version: str, timeout: float = 15.0) -> Installer:
    """Ask GitHub about the version's release: its installer's size and SHA-256, and the installer's
    signature. Raises UpdateError when the release isn't a finished, public one with exactly the
    installer expected, and SignatureError unless Handstream's key signed that installer."""
    if parse_version(version) is None:
        raise UpdateError(f"{version} is not a version number.")
    request = urllib.request.Request(
        f"{API}/releases/tags/v{version}",
        headers={**_agent(), "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with urllib.request.build_opener(_Stay).open(request, timeout=timeout) as response:
            answer = response.read(_ANSWER_MOST + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise UpdateError(f"GitHub has no release {version}.") from error
        raise
    if len(answer) > _ANSWER_MOST:
        raise UpdateError("GitHub's answer about the release was far too long.")
    try:
        release = json.loads(answer)
    except ValueError as error:
        raise UpdateError("GitHub's answer about the release could not be read.") from error
    if not isinstance(release, dict) or release.get("tag_name") != f"v{version}":
        raise UpdateError(f"GitHub answered about another release than {version}.")
    if release.get("draft") or release.get("prerelease"):
        raise UpdateError(f"Version {version} is not finished yet.")
    name = installer_name(version)
    asset = next((a for a in release.get("assets") or () if isinstance(a, dict) and a.get("name") == name), None)
    if asset is None:
        raise UpdateError(f"The release has no {name}.")
    if asset.get("state") != "uploaded" or asset.get("browser_download_url") != installer_url(version):
        raise UpdateError(f"{name} is not in its usual place on GitHub.")
    size = asset.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= _MOST:
        raise UpdateError(f"GitHub gives {name} an unlikely size.")
    match = re.fullmatch(r"sha256:([0-9a-f]{64})", str(asset.get("digest") or ""))
    if match is None:
        raise UpdateError(f"GitHub gives no SHA-256 fingerprint for {name}, so it can't be checked.")
    sha256 = match.group(1)
    key = check_signature(_signature(release, version, timeout), version, size, sha256)
    logger.info("%s is signed with key %s", name, key)
    return Installer(version, installer_url(version), size, sha256)


def _signature(release: dict, version: str, timeout: float) -> bytes:
    """The installer's signature file, from its usual place on the release."""
    name = signature_name(version)
    asset = next((a for a in release.get("assets") or () if isinstance(a, dict) and a.get("name") == name), None)
    if asset is None:
        raise SignatureError(f"Version {version} isn't signed with Handstream's key, so it can't be trusted. {_BY_HAND}")
    size = asset.get("size")
    if (
        asset.get("state") != "uploaded"
        or asset.get("browser_download_url") != signature_url(version)
        or not isinstance(size, int)
        or isinstance(size, bool)
        or not 0 < size <= _SIGNATURE_MOST
    ):
        raise SignatureError(f"Version {version}'s signature is not in its usual place, so it can't be trusted. {_BY_HAND}")
    request = urllib.request.Request(signature_url(version), headers=_agent())
    with urllib.request.build_opener(_GitHubOnly).open(request, timeout=timeout) as response:
        signature = response.read(_SIGNATURE_MOST + 1)
    if len(signature) > _SIGNATURE_MOST:
        raise SignatureError(f"Version {version}'s signature doesn't match it, so it can't be trusted. {_BY_HAND}")
    return signature


def download(
    installer: Installer,
    folder: Path,
    progress: Optional[Callable[[int, int], None]] = None,
    cancelled: Callable[[], bool] = lambda: False,
    timeout: float = 30.0,
) -> Path:
    """Download the installer into the folder, and keep it only if it has the size and SHA-256
    GitHub gave and its signature names (find_installer). Returns where it is."""
    if urlparse(installer.url).hostname != "github.com" or not installer.url.startswith("https://"):
        raise UpdateError("The installer's address is not GitHub's.")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / installer_name(installer.version)
    part = target.with_name(target.name + ".part")
    fingerprint = hashlib.sha256()
    done = 0
    request = urllib.request.Request(installer.url, headers=_agent())
    try:
        with urllib.request.build_opener(_GitHubOnly).open(request, timeout=timeout) as response, part.open("wb") as out:
            while True:
                if cancelled():
                    raise UpdateCancelled()
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if done > installer.size:
                    raise UpdateError("The download was bigger than GitHub said, so it was thrown away.")
                fingerprint.update(chunk)
                out.write(chunk)
                if progress is not None:
                    progress(done, installer.size)
        if done != installer.size:
            raise UpdateError("The download stopped before the end.")
        if fingerprint.hexdigest() != installer.sha256:
            raise UpdateError("The download didn't match GitHub's fingerprint for it, so it was thrown away.")
        os.replace(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    logger.info("downloaded and checked %s (%d bytes, SHA-256 %s)", target.name, done, installer.sha256)
    return target


def run_installer(path: Path, in_tray: bool) -> None:
    """Start the installer on its own; it needs nothing more from this app. It is silent: only its
    progress shows. It closes this app if it is still running, installs over it in the same place and
    for the same users, keeps the shortcuts chosen before, and opens it again as it was: in the
    notification area or with its window (/RELAUNCH, installer/Handstream.iss)."""
    subprocess.Popen(
        [str(path), "/SILENT", "/NORESTART", "/SP-", f"/RELAUNCH={'tray' if in_tray else 'window'}"],
        cwd=str(path.parent),
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )
    logger.info("started %s", path.name)


def updates_folder() -> Path:
    """Where installers are downloaded: beside the log, in %LOCALAPPDATA%\\Handstream\\updates."""
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)) / "updates"


def remove_installers(folder: Path) -> None:
    """Earlier downloads go. One that is still running stays until next time."""
    for path in folder.glob("Handstream-Setup-*"):
        try:
            path.unlink()
        except OSError:
            pass


class UpdateChecker(QObject):
    """Asks on a thread of its own; ``finished`` brings the newest version's number, or None."""

    finished = Signal(object)  # Optional[str]

    def __init__(self, ask=latest_version) -> None:  # type: ignore[no-untyped-def]
        super().__init__()
        self._ask = ask
        self._busy = False

    @property
    def busy(self) -> bool:
        return self._busy

    def check(self) -> bool:
        """Start asking. False if it is already asking."""
        if self._busy:
            return False
        self._busy = True
        threading.Thread(target=self._run, name="update-check", daemon=True).start()
        return True

    def _run(self) -> None:
        try:
            latest: Optional[str] = self._ask()
            logger.info("newest version on GitHub: %s (this is %s)", latest, __version__)
        except Exception as exc:
            logger.info("could not find out the newest version: %s: %s", type(exc).__name__, exc)
            latest = None
        self._busy = False
        self.finished.emit(latest)


class UpdateDownloader(QObject):
    """Finds and downloads a version's installer on a thread of its own. ``finished`` brings the
    checked installer's path; ``failed`` says in words what went wrong."""

    progress = Signal(int, int)  # bytes so far, of
    finished = Signal(object)  # Path
    failed = Signal(str, bool)  # in words; whether GitHub's release page is still a way round

    def __init__(self, find=find_installer, fetch=download, folder: Optional[Path] = None) -> None:  # type: ignore[no-untyped-def]
        super().__init__()
        self._find, self._fetch = find, fetch
        self._folder = folder
        self._busy = False
        self._cancel = threading.Event()

    @property
    def busy(self) -> bool:
        return self._busy

    def start(self, version: str) -> bool:
        """Start downloading. False if it is already downloading."""
        if self._busy:
            return False
        self._busy = True
        self._cancel.clear()
        threading.Thread(target=self._run, args=(version,), name="update-download", daemon=True).start()
        return True

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def folder(self) -> Path:
        return self._folder if self._folder is not None else updates_folder()

    def clean_up(self) -> None:
        """The installers downloaded earlier go."""
        if not self._busy:
            remove_installers(self.folder)

    def _run(self, version: str) -> None:
        folder = self.folder
        shown = -1

        def report(done: int, size: int) -> None:
            nonlocal shown
            percent = done * 100 // size
            if percent != shown:  # at most a hundred times
                shown = percent
                self.progress.emit(done, size)

        try:
            remove_installers(folder)
            installer = self._find(version)
            path = self._fetch(installer, folder, report, self._cancel.is_set)
        except UpdateCancelled:
            logger.info("the download of %s was cancelled", version)
            self._busy = False
            return
        except UpdateError as exc:
            logger.warning("update to %s: %s", version, exc)
            self._busy = False
            self.failed.emit(str(exc), exc.page_helps)
            return
        except Exception as exc:  # the network, the disk
            logger.warning("update to %s: %s: %s", version, type(exc).__name__, exc)
            self._busy = False
            self.failed.emit(_in_words(exc), True)
            return
        self._busy = False
        self.finished.emit(path)


def _in_words(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"GitHub answered {exc.code} {exc.reason}."
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return "GitHub couldn't be reached just now."
    if isinstance(exc, OSError):
        return f"The installer couldn't be saved: {exc.strerror or exc}."
    return f"{type(exc).__name__}: {exc}"


__all__ = [
    "API",
    "CHECK_EVERY",
    "DOWNLOAD_HOSTS",
    "Installer",
    "RELEASES",
    "RELEASE_KEYS",
    "SIGNATURE_HEADER",
    "SignatureError",
    "UpdateCancelled",
    "UpdateChecker",
    "UpdateDownloader",
    "UpdateError",
    "check_signature",
    "download",
    "due",
    "find_installer",
    "installer_name",
    "installer_url",
    "is_newer",
    "key_id",
    "latest_version",
    "parse_version",
    "release_page",
    "remove_installers",
    "run_installer",
    "self_check",
    "signature_name",
    "signature_url",
    "signed_text",
    "updates_folder",
]
