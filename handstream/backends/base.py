"""The contract between the app and a phone.

Everything above this module (decoding, drawing, input mapping, clipboard, the window) is written
against ``PhoneBackend`` only, so supporting another kind of phone means adding one subclass. The
iPhone lives in ``iphone.py``; Android is planned as a sibling module.

A backend runs entirely on one asyncio loop, on the session thread. It reports back by calling the
``BackendEvents`` callbacks, which the session layer marshals to wherever they are needed.
"""

from __future__ import annotations

import abc
import enum
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence


class Capability(enum.Flag):
    NONE = 0
    VIDEO = enum.auto()  # live compressed video
    LOSSLESS = enum.auto()  # exact still captures
    TOUCH = enum.auto()
    KEYBOARD = enum.auto()
    BUTTONS = enum.auto()
    CLIPBOARD = enum.auto()
    ROTATE = enum.auto()


class Phase(enum.Enum):
    """Where a session is. The window shows one page per phase."""

    SEARCHING = "searching"
    NEEDS_TRUST = "needs_trust"
    NEEDS_UNLOCK = "needs_unlock"
    NEEDS_DEVELOPER_MODE = "needs_developer_mode"
    NEEDS_DEVELOPER_IMAGE = "needs_developer_image"
    CONNECTING = "connecting"
    WAITING_FOR_AIRPLAY = "waiting_for_airplay"  # ready; the user starts Screen Mirroring on the phone
    STREAMING = "streaming"
    BLOCKED = "blocked"  # connected, but the phone refuses to stream right now
    FAILED = "failed"
    CLOSED = "closed"


@dataclass(frozen=True)
class Status:
    phase: Phase
    detail: str = ""


@dataclass(frozen=True)
class PhoneInfo:
    name: str
    model: str  # the vendor's model code, e.g. "iPhone18,2"
    os_version: str
    capabilities: Capability
    # What the phone says about itself and its screen; empty when it does not say.
    marketing_name: str = ""  # e.g. "iPhone 17 Pro Max"
    screen_size: Optional[tuple[int, int]] = None  # native pixels, portrait
    refresh_rate: Optional[float] = None  # of the screen, in Hz
    color_gamut: str = ""  # e.g. "displayP3"
    physical_size: Optional[tuple[float, float]] = None  # of the screen, in inches
    over_wifi: bool = False  # connected over Wi-Fi rather than the cable

    @property
    def model_name(self) -> str:
        return self.marketing_name or self.model

    @property
    def diagonal_inches(self) -> Optional[float]:
        if not self.physical_size:
            return None
        width, height = self.physical_size
        return (width**2 + height**2) ** 0.5


@dataclass(frozen=True)
class StreamInfo:
    """What the phone agreed to send when the video stream started."""

    width: int
    height: int
    fps: float
    max_bitrate: int  # bits per second


@dataclass(frozen=True)
class BatteryLevel:
    percent: int
    charging: bool = False


@dataclass(frozen=True)
class Contact:
    """One finger. ``x``/``y`` are 0..1 in the panel's native (portrait) orientation."""

    identity: int
    x: float
    y: float
    touching: bool = True


@dataclass(frozen=True)
class ClipboardContent:
    text: Optional[str] = None
    image: Optional[bytes] = None  # encoded (PNG/JPEG/HEIC...)

    def __bool__(self) -> bool:
        return self.text is not None or self.image is not None

    def __repr__(self) -> str:  # never let clipboard contents reach a log
        text = None if self.text is None else f"<{len(self.text)} chars>"
        image = None if self.image is None else f"<{len(self.image)} bytes>"
        return f"ClipboardContent(text={text}, image={image})"


def _ignore(*_args: object) -> None:
    pass


@dataclass
class BackendEvents:
    status: Callable[[Status], None] = _ignore
    connected: Callable[[PhoneInfo], None] = _ignore
    access_unit: Callable[[bytes, bool], None] = _ignore  # (annex-b bytes, is_keyframe)
    stream_reset: Callable[..., None] = _ignore  # the next access unit starts a new stream; arg: codec
    rotation: Callable[[int], None] = _ignore  # clockwise degrees that make the panel image upright
    clipboard: Callable[[ClipboardContent], None] = _ignore
    notice: Callable[[str], None] = _ignore  # short message worth showing once
    stream_info: Callable[[StreamInfo], None] = _ignore  # each time a video stream starts
    # Only while asked for (set_sound_tap): the phone's sound as 16-bit little-endian stereo, and its rate.
    sound: Callable[[bytes, int], None] = _ignore
    battery: Callable[[Optional[BatteryLevel]], None] = _ignore  # while asked for (set_battery_reports)


class Button(enum.Enum):
    HOME = "home"
    LOCK = "lock"
    VOLUME_UP = "volume-up"
    VOLUME_DOWN = "volume-down"
    MUTE = "mute"
    SIRI = "siri"


class NotSupported(Exception):
    """The connected phone cannot do this."""


@dataclass
class PhoneBackend(abc.ABC):
    events: BackendEvents = field(default_factory=BackendEvents)

    @abc.abstractmethod
    async def run(self) -> None:
        """Find the phone, connect, and stream until cancelled, reconnecting as needed."""

    # User consent for setup steps; a backend ignores the ones it has no use for.
    async def reveal_developer_mode(self) -> None:
        raise NotSupported

    def allow_developer_image(self) -> None:
        """The user agreed to install the vendor's developer image on the phone."""

    @abc.abstractmethod
    async def capture(self) -> bytes:
        """An exact capture of the screen, as PNG bytes."""

    async def capture_prepared(self, video_thumb: Any, portrait: bool, rotation: int) -> tuple[bytes, bytes, int, int]:
        """A capture already decoded for drawing: (png, rgba, width, height). See ``core.exact.prepare``."""
        raise NotSupported("")

    @abc.abstractmethod
    def request_keyframe(self) -> None: ...

    @abc.abstractmethod
    async def touch(self, contacts: Sequence[Contact]) -> None:
        """Every contact still down, plus any being lifted (``touching=False``)."""

    @abc.abstractmethod
    async def keys(self, usages: Sequence[int]) -> None:
        """The full set of HID keyboard usages now held down."""

    @abc.abstractmethod
    async def button(self, button: Button) -> None: ...

    @abc.abstractmethod
    async def rotate(self, clockwise: bool) -> None: ...

    @abc.abstractmethod
    async def set_clipboard(self, content: ClipboardContent) -> None: ...

    async def set_audio(self, enabled: bool) -> None:
        """Play the phone's sound on this PC, or stop."""

    async def set_wireless(self, enabled: bool) -> None:
        """Also connect over Wi-Fi when the cable is out."""

    async def set_sound_tap(self, enabled: bool) -> None:
        """Hand the phone's sound to ``events.sound`` as well (to record it), whether or not it plays."""

    async def set_battery_reports(self, enabled: bool) -> None:
        """Report the phone's battery to ``events.battery`` now and whenever it changes; None when it can't."""
