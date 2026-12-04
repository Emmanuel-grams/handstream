"""Copies the licence of everything inside the installed app into one folder.

    python tools/collect_licences.py <folder>

For each package in requirements.lock: its licence files, from its .dist-info, in a folder of its own.
Then Python's own licence, PyInstaller's (its start-up program is inside Handstream.exe), and
PACKAGES.txt, which lists each package, its exact version and its licence, and the typeface, EG Tessel,
when tools/bundle_font.py has put its licence (OFL-1.1.txt) in the folder first.
"""

from __future__ import annotations

import re
import shutil
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LICENCE_FILE = re.compile(r"(licen[cs]e|copying|notice|authors)", re.IGNORECASE)
# Built into Handstream.exe and its runtime, not listed in requirements.lock.
EXTRA = ("pyinstaller",)
# Left out of the installed app (build.ps1 says why).
LEFT_OUT = ("pytun-pmd3",)


def locked() -> list[str]:
    names = re.findall(r"^([A-Za-z0-9_.-]+)==", (ROOT / "requirements.lock").read_text("utf-8"), re.MULTILINE)
    return [*(n for n in names if n.lower() not in LEFT_OUT), *EXTRA]


def licence_of(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return "; ".join(classifiers)
    text = (meta.get("License") or "").strip()
    return text.splitlines()[0] if text else "see its files"


def typeface(out: Path) -> list[str]:
    """The notice for EG Tessel, with the copyright line from the top of its licence, if it is built in."""
    licence = out / "OFL-1.1.txt"
    if not licence.is_file():
        return []
    copyright = " ".join(licence.read_text("utf-8").split("\n\n")[0].split())
    return ["", "The typeface inside Handstream:", f"EG Tessel  [OFL-1.1]  (OFL-1.1.txt)  {copyright}"]


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    lines = ["The Python packages inside Handstream, each with its own licence files in the folder of its name.", ""]
    for name in locked():
        dist = metadata.distribution(name)
        folder = out / dist.metadata["Name"]
        copied = 0
        for file in dist.files or []:
            if ".dist-info" in str(file) and LICENCE_FILE.search(file.name):
                folder.mkdir(exist_ok=True)
                shutil.copy2(file.locate(), folder / file.name)
                copied += 1
        if not copied:
            # Some packages carry no licence file; their metadata names the licence.
            folder.mkdir(exist_ok=True)
            (folder / "LICENSE-from-metadata.txt").write_text(
                f"{dist.metadata['Name']} {dist.version}: {licence_of(dist)}\n"
                f"{dist.metadata.get('Home-page') or ''}\n",
                encoding="utf-8",
            )
        lines.append(f"{dist.metadata['Name']} {dist.version}  [{licence_of(dist)}]")
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", out / "Python-LICENSE.txt")
    lines += ["", f"Python {sys.version.split()[0]}  [PSF-2.0]  (Python-LICENSE.txt)"]
    lines += typeface(out)
    (out / "PACKAGES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"licences of {len(locked())} packages")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]))
