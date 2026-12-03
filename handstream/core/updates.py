"""Telling an installed copy that there is a new version.

Once a day it asks GitHub one thing: where the project's "latest release" page leads. The answer is a
page whose address ends in the newest version's number. Nothing about this PC or the phone is sent,
nothing is downloaded, and nothing is installed: the window only says that the new version is there.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urlparse

from PySide6.QtCore import QObject, Signal

from .. import __version__

logger = logging.getLogger(__name__)

RELEASES = "https://github.com/Emmanuel-grams/handstream/releases"
LATEST = RELEASES + "/latest"
CHECK_EVERY = 24 * 3600  # seconds
_REDIRECTS = (301, 302, 303, 307, 308)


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


class _Stay(urllib.request.HTTPRedirectHandler):
    """Don't follow the redirect: where it points is the answer."""

    def redirect_request(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        return None


def latest_version(timeout: float = 10.0) -> str:
    """The newest released version's number, as GitHub says. Raises when it can't be found out."""
    request = urllib.request.Request(LATEST, method="HEAD", headers={"User-Agent": f"Handstream/{__version__}"})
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


__all__ = ["CHECK_EVERY", "RELEASES", "UpdateChecker", "due", "is_newer", "latest_version", "parse_version", "release_page"]
