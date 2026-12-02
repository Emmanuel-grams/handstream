"""The two ways of reaching the phone, and what the window needs to start each."""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from PySide6.QtCore import QSettings

from ..backends.airplay import DEFAULT_DELAY_MS
from ..core import passwords
from ..backends.base import BackendEvents, PhoneBackend
from ..backends.remote import AIRPLAY, IPHONE, IPHONE_CAPTURE, SIMULATED, RemoteBackend

CABLE = "cable"  # USB (or Wi-Fi after pairing over USB); needs Developer Mode; full control
AIRPLAY_MODE = "airplay"  # the phone's own Screen Mirroring; no Developer Mode; view and sound only

Factory = Callable[[BackendEvents], PhoneBackend]

# How far behind the phone AirPlay runs, against how long a pause in the phone's Wi-Fi it hides.
DELAY_CHOICES = (
    (0, "No delay", "As close to the phone as it gets; pauses in the phone's Wi-Fi show as brief freezes"),
    (100, "0.1 s", "Hides short pauses in the phone's Wi-Fi"),
    (200, "0.2 s", "Hides most pauses in the phone's Wi-Fi"),
    (350, "0.35 s (smoothest)", "Hides nearly every pause; furthest behind the phone"),
)


def airplay_delay(settings: QSettings) -> int:
    try:
        delay = int(settings.value("airplay_delay_ms", DEFAULT_DELAY_MS))
    except (TypeError, ValueError):
        delay = DEFAULT_DELAY_MS
    return delay if delay in [c[0] for c in DELAY_CHOICES] else DEFAULT_DELAY_MS


def airplay_password(settings: QSettings) -> str:
    """This PC's six digits: made here, kept so the phone can remember them, new on request."""
    return passwords.current(settings)


def new_airplay_password(settings: QSettings) -> str:
    """A new password for this PC, unlike any it has had. AirPlay must restart to use it."""
    return passwords.renew(settings)


def factories(mode: str, settings: QSettings, demo: bool, level: int) -> tuple[Factory, Optional[Factory]]:
    """(main connection, capture connection) for a mode."""
    if demo:
        return (lambda events: RemoteBackend(events=events, target=SIMULATED, log_level=level)), None
    if mode == AIRPLAY_MODE:
        options: dict[str, Any] = {"password": airplay_password(settings), "delay_ms": airplay_delay(settings)}
        return (lambda events: RemoteBackend(events=events, target=AIRPLAY, log_level=level, options=dict(options))), None
    options = {"wireless": True} if settings.value("wireless", False, bool) else {}
    return (
        lambda events: RemoteBackend(events=events, target=IPHONE, log_level=level, options=dict(options)),
        lambda events: RemoteBackend(events=events, target=IPHONE_CAPTURE, log_level=level, options=dict(options)),
    )


__all__ = ["AIRPLAY_MODE", "CABLE", "DELAY_CHOICES", "airplay_delay", "airplay_password", "factories", "new_airplay_password", "logging"]
