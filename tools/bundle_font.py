r"""Puts EG Tessel, the window's typeface, into the built app, with its licence.

    python tools/bundle_font.py <EG-Tessel folder> <app folder>

The EG-Tessel folder is the EG font family's (fonts\EG-Tessel, holding TTF\ and OFL.txt). Its static TTFs
go to <app>\fonts, where handstream\ui\fonts.py looks for them, and OFL.txt to <app>\licenses\OFL-1.1.txt.
EG Tessel is under the SIL Open Font License 1.1, which lets any software carry it as long as its licence
comes along. If a file is missing, it says so and puts nothing in: the app then uses Segoe UI.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from handstream.ui.fonts import FAMILY, FILES  # noqa: E402

LICENCE = "OFL-1.1.txt"


def bundle(source: Path, app: Path) -> bool:
    """Copies the typeface and its licence into the app. False, with nothing copied, if any file is missing."""
    wanted = [source / "TTF" / name for name in FILES] + [source / "OFL.txt"]
    missing = [str(path) for path in wanted if not path.is_file()]
    if missing:
        print(f"WARNING: {FAMILY} is not built in, so the app will use Segoe UI. Missing: {', '.join(missing)}")
        return False
    if "SIL Open Font License, Version 1.1" not in (source / "OFL.txt").read_text("utf-8"):
        raise SystemExit(f"{source / 'OFL.txt'} is not the SIL Open Font License 1.1")
    fonts, licences = app / "fonts", app / "licenses"
    fonts.mkdir(parents=True, exist_ok=True)
    licences.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        shutil.copy2(source / "TTF" / name, fonts / name)
    shutil.copy2(source / "OFL.txt", licences / LICENCE)
    print(f"{FAMILY}: {len(FILES)} fonts and its licence")
    return True


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    bundle(Path(sys.argv[1]), Path(sys.argv[2]))
