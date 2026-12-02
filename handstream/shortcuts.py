"""Create the two shortcuts in the project folder: ``python -m handstream.shortcuts``.

Plain shortcuts to this folder's own Python. They are created here and nowhere else.
"""

from __future__ import annotations

from pathlib import Path


def icon_file(folder: Path) -> Path:
    return folder / "handstream" / "icon.ico"


def main() -> None:
    from win32com.client import Dispatch

    folder = Path(__file__).resolve().parent.parent
    python = folder / ".venv" / "Scripts" / "pythonw.exe"
    if not python.exists():
        raise SystemExit("Run setup.cmd first.")
    icon = icon_file(folder)
    shell = Dispatch("WScript.Shell")
    for name, arguments, about in (
        ("Handstream", "-m handstream", "Mirror and control an iPhone"),
        ("Handstream demo", "-m handstream --demo", "Try Handstream with a simulated iPhone"),
    ):
        link = shell.CreateShortcut(str(folder / f"{name}.lnk"))
        link.TargetPath = str(python)
        link.Arguments = arguments
        link.WorkingDirectory = str(folder)
        link.IconLocation = str(icon)
        link.Description = about
        link.Save()
        print(f"Created {name}.lnk")


if __name__ == "__main__":
    main()
