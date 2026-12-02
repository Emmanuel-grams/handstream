r"""Makes Handstream's icon files and the pictures of its intro from the chosen drawing, Waves
(tools/draw_concepts.py):

    handstream/icon.ico                 the app's icon, at every size Windows asks for
    handstream/assets/intro/tile.png    the dark tile, its glow and its rim
                            phone.png   the white phone
                            near.png    the orange wave
                            far.png     the grey wave

Each picture is 512 px and lies exactly over the others: the intro moves them apart and brings them
together. Needs PySide6 and Microsoft Edge or Chrome:
    python tools\draw_intro.py
"""
import shutil
import sys
from pathlib import Path

from PySide6.QtGui import QGuiApplication

import draw_concepts as concepts
import icon_parts as base

ROOT = Path(__file__).resolve().parent.parent
CHOSEN = "02-waves"
LAYERS = {"tile": None, "phone": "w", "near": "a", "far": "g"}  # picture -> the paint role it holds


def layer(role):
    d = concepts.Draw(512, "icon", f"intro_{role or 'tile'}_")
    d.k *= min(1.0, 19.2 / concepts.EXTENT["waves"])  # as draw_concepts.draw() scales it
    concepts.waves(d)
    if role is None:
        d.shapes = []
    else:
        d.shapes = [shape for shape in d.shapes if shape[0] == role]
        d.with_tile = False
    return d.svg()


def main():
    QGuiApplication.instance() or QGuiApplication(["draw_intro", "-platform", "offscreen"])
    icon = ROOT / "brand" / "icons" / CHOSEN / "icon.ico"
    if not icon.exists():
        sys.exit(f"{icon} is missing: run tools/draw_concepts.py first")
    shutil.copyfile(icon, ROOT / "handstream" / "icon.ico")
    folder = ROOT / "handstream" / "assets" / "intro"
    folder.mkdir(parents=True, exist_ok=True)
    images = base.render({name: (layer(role), 512) for name, role in LAYERS.items()})
    for name, image in images.items():
        image.save(str(folder / f"{name}.png"))
        print(f"wrote {folder / name}.png")
    print(f"copied {icon} to handstream/icon.ico")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
