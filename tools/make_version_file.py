"""Writes build/version_info.txt, the Windows version resource of Handstream.exe, and prints the version.

The version comes from handstream/__init__.py.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "Handstream"

version = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "handstream" / "__init__.py").read_text("utf-8")).group(1)
numbers = tuple(([int(n) for n in re.findall(r"\d+", version)] + [0, 0, 0, 0])[:4])
text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', '{NAME}'),
      StringStruct('FileDescription', '{NAME}'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', '{NAME}'),
      StringStruct('LegalCopyright', 'GPL-3.0-or-later'),
      StringStruct('OriginalFilename', '{NAME}.exe'),
      StringStruct('ProductName', '{NAME}'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
out = ROOT / "build" / "version_info.txt"
out.parent.mkdir(exist_ok=True)
out.write_text(text, encoding="utf-8")
print(version)
sys.exit(0)
