"""Signs Handstream's installers. From 0.2.5 on, an installed copy takes an update only when Handstream's
key signed its installer (handstream/core/updates.py: RELEASE_KEYS, check_signature).

    .venv\\Scripts\\python.exe tools\\sign_release.py new-key     (once: makes the key)
    .venv\\Scripts\\python.exe tools\\sign_release.py sign releases\\Handstream-Setup-0.2.5.exe
    .venv\\Scripts\\python.exe tools\\sign_release.py check Handstream-Setup-0.2.5.exe

sign writes Handstream-Setup-<version>.exe.sig beside the installer; it goes on the release with it.
build.ps1 signs each installer it makes. check needs no key: anyone can see with it that an installer
is one that Handstream's key signed.

The private key is never in the repository. It is "%USERPROFILE%\\Handstream signing key\\
handstream-release.key", or the file HANDSTREAM_SIGNING_KEY names. Back it up as the READ ME beside it
says.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from handstream.core import updates  # noqa: E402

KEY_NAME = "handstream-release.key"
_INSTALLER = re.compile(r"Handstream-Setup-(\d+\.\d+\.\d+)\.exe")

READ_ME = """\
Handstream's release signing key
================================

handstream-release.key   The private key. It signs each installer of Handstream, and Handstream
                         (0.2.5 and later) installs an update only when it carries this key's
                         signature. Keep it secret: never put it on GitHub or send it to anyone.
handstream-release.pub   The public half. It is inside Handstream too; nothing secret.

Key {key}, made {made}.

Back it up now, in two places away from this PC: for example a USB stick kept somewhere safe, and
your password manager (open the .key file in Notepad and keep its text as a secure note). Copy it
back into this folder to sign on another PC.

If the key is lost, installed copies can't take updates any more: a version with a new key has to be
installed by hand once.
If someone else gets the key, they still need your GitHub account to publish an update. Make a new
key with tools\\sign_release.py new-key, and put out a version with it, to be installed by hand once.
"""


def default_key() -> Path:
    named = os.environ.get("HANDSTREAM_SIGNING_KEY")
    return Path(named) if named else Path.home() / "Handstream signing key" / KEY_NAME


def outside_repository(path: Path) -> Path:
    path = path.resolve()
    if path == ROOT or ROOT in path.parents:
        raise SystemExit(f"The private key must not be inside the repository ({path}).")
    return path


def version_of(installer: Path) -> str:
    match = _INSTALLER.fullmatch(installer.name)
    if match is None:
        raise SystemExit(f"{installer.name} isn't named like Handstream's installers (Handstream-Setup-<version>.exe).")
    return match.group(1)


def fingerprint(path: Path) -> tuple[int, str]:
    """The file's size and SHA-256."""
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def public_line(private: Ed25519PrivateKey) -> tuple[str, str]:
    """The key's name and its public half in base64, as RELEASE_KEYS holds them."""
    raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return updates.key_id(raw), base64.b64encode(raw).decode("ascii")


def new_key(key_file: Path, made: str) -> tuple[str, str]:
    """Make a key at key_file, never over one that is there. Returns its name and public half."""
    key_file = outside_repository(key_file)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    private = Ed25519PrivateKey.generate()
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    with key_file.open("xb") as out:
        out.write(pem)
    key, public = public_line(private)
    key_file.with_suffix(".pub").write_text(f"Handstream release key {key} {public}\n", encoding="ascii")
    (key_file.parent / "READ ME.txt").write_text(READ_ME.format(key=key, made=made), encoding="utf-8")
    return key, public


def load_key(key_file: Path) -> tuple[str, Ed25519PrivateKey]:
    key_file = outside_repository(key_file)
    if not key_file.is_file():
        raise SystemExit(f"There is no signing key at {key_file}.")
    private = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise SystemExit(f"{key_file} is not an Ed25519 key.")
    return public_line(private)[0], private


def sign(installer: Path, key_file: Path) -> Path:
    """Write the installer's signature beside it, and check it as an installed copy will."""
    version = version_of(installer)
    key, private = load_key(key_file)
    if key not in updates.RELEASE_KEYS:
        raise SystemExit(f"Key {key} isn't one Handstream trusts (RELEASE_KEYS in handstream/core/updates.py).")
    size, sha256 = fingerprint(installer)
    text = updates.signed_text(key, version, size, sha256)
    signature = text + b"signature: " + base64.b64encode(private.sign(text)) + b"\n"
    target = installer.with_name(updates.signature_name(version))
    target.write_bytes(signature)
    check(installer, target)
    return target


def check(installer: Path, signature: Optional[Path] = None) -> str:
    """The name of the key that signed the installer; UpdateError if none of Handstream's did."""
    version = version_of(installer)
    signature = signature or installer.with_name(updates.signature_name(version))
    if not signature.is_file():
        raise updates.SignatureError(f"There is no signature {signature.name} beside the installer.")
    size, sha256 = fingerprint(installer)
    return updates.check_signature(signature.read_bytes(), version, size, sha256)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Sign Handstream's installers, or check their signatures.")
    commands = parser.add_subparsers(dest="command", required=True)
    made = commands.add_parser("new-key", help="make the signing key (once)")
    made.add_argument("--key", type=Path, default=None, help="where to keep it")
    signing = commands.add_parser("sign", help="sign an installer")
    signing.add_argument("installer", type=Path)
    signing.add_argument("--key", type=Path, default=None)
    checking = commands.add_parser("check", help="check an installer's signature")
    checking.add_argument("installer", type=Path)
    checking.add_argument("signature", type=Path, nargs="?")
    args = parser.parse_args(argv)

    if args.command == "new-key":
        import datetime

        key_file = args.key or default_key()
        key, public = new_key(key_file, datetime.date.today().isoformat())
        print(f"Made key {key} in {key_file}\nFor RELEASE_KEYS in handstream/core/updates.py:\n    {key!r}: {public!r},")
        return 0
    if args.command == "sign":
        target = sign(args.installer, args.key or default_key())
        print(f"Signed: {target}")
        return 0
    try:
        key = check(args.installer, args.signature)
    except updates.UpdateError as problem:
        print(f"Not signed by Handstream's key: {problem}")
        return 1
    size, sha256 = fingerprint(args.installer)
    print(f"{args.installer.name} is signed with Handstream's key {key} ({size} bytes, SHA-256 {sha256}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
