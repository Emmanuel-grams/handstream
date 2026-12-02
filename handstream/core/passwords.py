"""The AirPlay password: six digits, made on this PC, for this PC.

- Each PC makes its own at random (Python's ``secrets``) and keeps it under a fingerprint of Windows'
  machine ID. Settings copied or roamed to another PC don't bring the password along: that PC makes one of
  its own, and each keeps its own from then on.
- A new one is never one this PC has had, never another PC's in the same settings, and never an easy one
  (111111, 123456, 121212, 123123).
- Earlier passwords are kept only as fingerprints, to tell a repeat. The machine ID itself is never stored.
"""

from __future__ import annotations

import hashlib
import platform
import secrets
from typing import Callable

from PySide6.QtCore import QSettings

GROUP = "airplay_passwords"  # one group per PC, named by its fingerprint
LEGACY = "airplay_password"  # from before passwords belonged to a PC
_KEEP = 1000  # earlier passwords remembered, as fingerprints


def machine_id() -> str:
    """Windows' own ID for this installation (made when Windows was set up; the same for every user)."""
    try:
        import winreg

        access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, access) as key:
            value = str(winreg.QueryValueEx(key, "MachineGuid")[0])
            if value:
                return value
    except (ImportError, OSError):
        pass
    return platform.node()


def machine_tag(machine: str) -> str:
    return hashlib.sha256(f"AirPlay password\0{machine}".encode()).hexdigest()[:32]


def _fingerprint(tag: str, password: str) -> str:
    return hashlib.sha256(f"{tag}\0{password}".encode()).hexdigest()[:20]


def valid(password: str) -> bool:
    return len(password) == 6 and password.isdigit()


def easy(password: str) -> bool:
    """One digit over and over, a run up or down, or a short pattern repeated."""
    digits = [int(c) for c in password]
    steps = {b - a for a, b in zip(digits, digits[1:])}
    return (
        len(set(digits)) == 1
        or steps in ({1}, {-1})
        or password == password[:2] * 3
        or password == password[:3] * 2
    )


def _text(settings: QSettings, key: str) -> str:
    return str(settings.value(key, "") or "")


def _history(settings: QSettings, tag: str) -> list[str]:
    value = settings.value(f"{GROUP}/{tag}/history", [])
    if isinstance(value, str):  # QSettings keeps a list of one as plain text
        return [value] if value else []
    return [str(v) for v in value or []]


def _others(settings: QSettings, tag: str) -> set[str]:
    """The passwords of the other PCs these settings have been on."""
    settings.beginGroup(GROUP)
    tags = settings.childGroups()
    settings.endGroup()
    return {_text(settings, f"{GROUP}/{t}/password") for t in tags if t != tag}


def current(settings: QSettings, machine: Callable[[], str] = machine_id) -> str:
    """This PC's password, made the first time it is needed."""
    tag = machine_tag(machine())
    password = _text(settings, f"{GROUP}/{tag}/password")
    if valid(password):
        return password
    legacy = _text(settings, LEGACY)
    if valid(legacy):
        # Made on this PC before passwords belonged to one: kept, so the phone that knows it still does.
        settings.remove(LEGACY)
        settings.setValue(f"{GROUP}/{tag}/password", legacy)
        return legacy
    return renew(settings, machine)


def renew(settings: QSettings, machine: Callable[[], str] = machine_id) -> str:
    """A new password for this PC, unlike any it has had."""
    tag = machine_tag(machine())
    history = _history(settings, tag)
    old = _text(settings, f"{GROUP}/{tag}/password")
    if valid(old):
        history.append(_fingerprint(tag, old))
    used, others = set(history), _others(settings, tag)
    while True:
        password = f"{secrets.randbelow(10**6):06d}"
        if not easy(password) and password not in others and _fingerprint(tag, password) not in used:
            break
    settings.setValue(f"{GROUP}/{tag}/password", password)
    settings.setValue(f"{GROUP}/{tag}/history", history[-_KEEP:])
    return password
