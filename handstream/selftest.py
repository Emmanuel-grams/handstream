"""Checks that a built copy of Handstream has everything it loads later: every part of Handstream, and
through them the code for the phone, AirPlay and the captures. build.ps1 runs it on each app it builds:

    Handstream.exe --self-test report.txt

The installed app has no console, so it writes "ok", or what failed, to the file. It returns 0 or 1.
Version 0.1.0 shipped without a piece that the phone's code looks up when it loads, and only showed it
once a phone was connected; this finds such a gap while building. It also loads the window's typeface,
EG Tessel, when the build put it in, and checks a known signature the way updates are checked.
"""

import importlib
import pkgutil
import traceback
from pathlib import Path

_AT_LEAST = 20  # fewer parts found means the search itself went wrong


def run(report: str) -> int:
    import handstream

    names = sorted(m.name for m in pkgutil.walk_packages(handstream.__path__, "handstream."))
    failed = []
    for name in names:
        try:
            importlib.import_module(name)
        except Exception:
            failed.append(f"{name}:\n{traceback.format_exc()}")
    if len(names) < _AT_LEAST:
        failed.append(f"only {len(names)} parts of Handstream were found: {names}")
    family = _typeface(failed)
    signatures = _signatures(failed)
    lines = [f"{len(names)} parts of Handstream loaded; the window's words are in {family}; {signatures}"] + (failed or ["ok"])
    Path(report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if failed else 0


def _signatures(failed: list) -> str:
    """Updates are installed only with a signature by Handstream's key; without the code that checks
    one, no update could be installed."""
    from handstream.core import updates

    try:
        updates.self_check()
    except Exception:
        failed.append(f"update signatures can't be checked:\n{traceback.format_exc()}")
        return "update signatures can't be checked"
    return f"updates are checked against key {', '.join(updates.RELEASE_KEYS)}"


def _typeface(failed: list) -> str:
    """Loads the window's typeface. EG Tessel built in but not loading is a failure; not built in is not."""
    from PySide6.QtGui import QGuiApplication

    from handstream.ui import fonts

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 (Qt loads fonts only with one)
    family = fonts.family()
    if fonts.folder().is_dir() and family != fonts.FAMILY:
        failed.append(f"{fonts.FAMILY} is in {fonts.folder()} but could not be loaded")
    return family
