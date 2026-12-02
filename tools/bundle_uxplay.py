"""Copies UxPlay and the part of GStreamer that Handstream's AirPlay mode uses into one folder.

    python tools/bundle_uxplay.py <folder>

The layout is MSYS2's, so GStreamer finds its plugins and its plugin scanner beside it:

    bin\\uxplay.exe              and every DLL it and the plugins load
    lib\\gstreamer-1.0\\         the plugins of the forwarding pipelines (no display, no speakers)
    libexec\\gstreamer-1.0\\     gst-plugin-scanner.exe
    licenses\\                   UxPlay's licence, Handstream's patch to it, the licence of every MSYS2
                                package used, and PACKAGES.txt: each package and its exact version

Needs the UxPlay build under D:\\phoneshare-tools and pefile (installed with the build tools).
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pefile

TOOLS = Path(r"D:\phoneshare-tools")
MSYS = TOOLS / "msys64"
UCRT = MSYS / "ucrt64"
UXPLAY_SOURCE = TOOLS / "src" / "UxPlay"
UXPLAY = UXPLAY_SOURCE / "build" / "uxplay.exe"
# What UxPlay checks for when it starts, and what its forwarding pipelines are made of
# (renderers/video_renderer.c and audio_renderer.c with -vrtp and -artp).
PLUGINS = (
    "coreelements",  # queue, capsfilter
    "app",  # appsrc
    "videoparsersbad",  # h264parse, h265parse
    "rtp",  # rtph264pay, rtph265pay, rtpL16pay
    "udp",  # udpsink
    "libav",  # avdec_aac, avdec_alac: the phone's sound
    "audioconvert",
    "audioresample",
    "volume",
    "playback",  # checked for at start
    "autodetect",  # checked for at start
)


def imports(path: Path) -> list[str]:
    """The DLLs a program or DLL loads, including those it loads only when first needed."""
    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
            ]
        )
        entries = [*getattr(pe, "DIRECTORY_ENTRY_IMPORT", []), *getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])]
        return [entry.dll.decode("ascii").lower() for entry in entries]
    finally:
        pe.close()


def msys(command: str) -> str:
    """Run a command in MSYS2's shell and return what it printed."""
    env = {**os.environ, "MSYSTEM": "UCRT64", "CHERE_INVOKING": "1"}
    bash = MSYS / "usr" / "bin" / "bash.exe"
    done = subprocess.run([str(bash), "-lc", command], capture_output=True, text=True, env=env, check=True)
    return done.stdout


def uxplay_commit() -> str:
    """The commit the UxPlay source was checked out at, read from its .git folder."""
    git = UXPLAY_SOURCE / ".git"
    head = (git / "HEAD").read_text("ascii").strip()
    if not head.startswith("ref: "):
        return head
    ref = head[len("ref: ") :]
    loose = git / ref
    if loose.exists():
        return loose.read_text("ascii").strip()
    for line in (git / "packed-refs").read_text("ascii").splitlines():
        if line.endswith(" " + ref):
            return line.split()[0]
    raise SystemExit(f"cannot tell which UxPlay commit {ref} is")


def write_licences(files: list[Path], folder: Path) -> int:
    shutil.copy2(UXPLAY_SOURCE / "LICENSE", folder / "UxPlay-LICENSE.txt")
    shutil.copy2(Path(__file__).with_name("uxplay-forward-timestamps.patch"), folder)
    paths = " ".join(shlex.quote("/ucrt64/" + f.relative_to(UCRT).as_posix()) for f in files)
    packages = sorted(set(msys(f"pacman -Qqo {paths}").split()))
    info: dict[str, dict[str, str]] = {}
    for block in msys("pacman -Qi " + " ".join(packages)).strip().split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
        info[fields["Name"]] = fields
    # Each package's own licence files, where it installs them.
    for line in msys("pacman -Ql " + " ".join(packages)).splitlines():
        package, _, path = line.partition(" ")
        if path.startswith("/ucrt64/share/licenses/") and not path.endswith("/"):
            source = UCRT / path[len("/ucrt64/") :]
            target = folder / package / source.name
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(source, target)
    lines = [
        "Handstream's AirPlay receiver: UxPlay (GPL-3.0), built from https://github.com/FDH2/UxPlay",
        f"at commit {uxplay_commit()}, with uxplay-forward-timestamps.patch applied.",
        "",
        "The DLLs beside it are unchanged files from these MSYS2 packages (https://www.msys2.org).",
        "Their source code: https://repo.msys2.org/mingw/sources/ (each package and version below),",
        "and the build recipes: https://github.com/msys2/MINGW-packages",
        "",
    ]
    for name in packages:
        fields = info.get(name, {})
        lines.append(f"{name} {fields.get('Version', '?')}  [{fields.get('Licenses', '?')}]")
    (folder / "PACKAGES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(packages)


def main(out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    bin_dir = out / "bin"
    plugin_dir = out / "lib" / "gstreamer-1.0"
    libexec = out / "libexec" / "gstreamer-1.0"
    licences = out / "licenses"
    for folder in (bin_dir, plugin_dir, libexec, licences):
        folder.mkdir(parents=True)
    shutil.copy2(UXPLAY, bin_dir)
    scanner = UCRT / "libexec" / "gstreamer-1.0" / "gst-plugin-scanner.exe"
    shutil.copy2(scanner, libexec)
    from_msys = [scanner]
    for name in PLUGINS:
        plugin = UCRT / "lib" / "gstreamer-1.0" / f"libgst{name}.dll"
        shutil.copy2(plugin, plugin_dir)
        from_msys.append(plugin)
    available = {p.name.lower(): p for p in (UCRT / "bin").iterdir() if p.suffix.lower() == ".dll"}
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    taken: dict[str, Path] = {}
    missing: set[str] = set()
    todo = [UXPLAY, *from_msys]
    while todo:
        for name in imports(todo.pop()):
            if name in taken or name in missing:
                continue
            if name in available:
                taken[name] = available[name]
                todo.append(available[name])
            elif not (name.startswith(("api-ms-", "ext-ms-")) or (system / name).exists()):
                missing.add(name)
    if missing:
        raise SystemExit(f"UxPlay needs DLLs that are neither in MSYS2 nor in Windows: {sorted(missing)}")
    for path in taken.values():
        shutil.copy2(path, bin_dir)
    packages = write_licences(from_msys + list(taken.values()), licences)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"UxPlay: {len(taken)} DLLs and {len(PLUGINS)} plugins from {packages} MSYS2 packages, {size / 2**20:.0f} MB")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]))
