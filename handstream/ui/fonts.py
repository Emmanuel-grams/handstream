"""The window's typeface: EG Tessel, the EG family's own, with Segoe UI if it can't be loaded.

EG Tessel is free under the SIL Open Font License 1.1, with "EG Tessel" as its Reserved Font Name. It comes
with the installed app, and its licence with it (licenses\\OFL-1.1.txt). Its files are not in this
repository, though: the EG font family is its home. build.ps1 copies them from there into a `fonts` folder
next to Handstream.exe, and a copy run from source uses the EG font family folder beside the project.

The static TTFs are used (hinted, the sharpest at 100 % scaling): Regular, Italic, SemiBold and Bold, and
Light for the intro. They are registered with Qt for this app only; nothing is installed in Windows. If any
of them is missing or can't be loaded, the window uses Segoe UI, rather than a typeface with weights missing.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication

logger = logging.getLogger(__name__)

FAMILY = "EG Tessel"
FALLBACK = "Segoe UI"
FILES = tuple(f"EGTessel-{style}.ttf" for style in ("Regular", "Italic", "SemiBold", "Bold", "Light"))
# The EG font family, beside the project (D:\Claude Code\EG font family next to D:\Claude Code\EG-PhoneShare).
FONT_FAMILY = Path(__file__).resolve().parents[3] / "EG font family" / "fonts" / "EG-Tessel"

_family: Optional[str] = None


def folder() -> Path:
    """Where EG Tessel's files are looked for: next to the installed app, or in the EG font family."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "fonts"
    return FONT_FAMILY / "TTF"


def available() -> bool:
    """Whether all of EG Tessel's files are there."""
    return all((folder() / name).is_file() for name in FILES)


def family() -> str:
    """The family to ask Qt for: EG Tessel once its files are registered (the first time this is asked),
    or Segoe UI."""
    global _family
    if _family is None:
        _family = _register()
    return _family


def _register() -> str:
    where = folder()
    if not available():
        logger.warning("%s isn't in %s: the window's words are in %s", FAMILY, where, FALLBACK)
        return FALLBACK
    for name in FILES:
        index = QFontDatabase.addApplicationFont(str(where / name))
        if index < 0 or FAMILY not in QFontDatabase.applicationFontFamilies(index):
            logger.warning("could not load %s: the window's words are in %s", name, FALLBACK)
            return FALLBACK
    logger.info("the window's words are in %s, from %s", FAMILY, where)
    return FAMILY


def ui_font(pixels: Optional[int] = None, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """The window's typeface at a size in pixels (the application's own size if None) and weight."""
    font = QFont(family())
    if pixels is not None:
        font.setPixelSize(pixels)
    font.setWeight(weight)
    return font


def use_everywhere(app: QGuiApplication) -> None:
    """The application's own font: what no style sheet reaches, such as tooltips and Qt's dialogs."""
    font = QFont(app.font())
    font.setFamily(family())
    app.setFont(font)


__all__ = ["FAMILY", "FALLBACK", "FILES", "FONT_FAMILY", "available", "family", "folder", "ui_font", "use_everywhere"]
