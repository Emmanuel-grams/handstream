"""A backend for testing the process boundary. It runs in the connection process."""

import asyncio
import logging
import os
from dataclasses import dataclass, field
from typing import Sequence

from handstream.backends.base import (
    BatteryLevel,
    Button,
    Capability,
    ClipboardContent,
    Contact,
    NotSupported,
    Phase,
    PhoneBackend,
    PhoneInfo,
    Status,
    StreamInfo,
)
from handstream.core.rtp import RtpStats

logger = logging.getLogger("handstream.tests.fake_remote")
UNITS = 300


@dataclass
class FakeRemotePhone(PhoneBackend):
    stats: RtpStats = field(default_factory=RtpStats)
    wireless: bool = False

    async def set_wireless(self, enabled: bool) -> None:
        self.wireless = enabled
        self.events.notice(f"wireless {enabled}")

    def __post_init__(self) -> None:
        self.received: list[object] = []

    async def run(self) -> None:
        self.events.connected(PhoneInfo("Fake", "Fake1,1", "27.0", Capability.VIDEO))
        self.events.status(Status(Phase.STREAMING))
        self.events.stream_reset()
        for i in range(UNITS):
            self.events.access_unit(i.to_bytes(4, "big") * 250, i % 30 == 0)
        self.stats.packets = 1234
        self.events.stream_info(StreamInfo(1328, 2880, 60.0, 6_000_000))
        self.events.notice(f"started with wireless {self.wireless}")
        logger.info("all units sent")
        try:
            await asyncio.Event().wait()
        finally:
            # Releasing the phone on the way out, which a stop must wait for.
            self.events.notice("released")

    async def capture(self) -> bytes:
        return bytes(range(256)) * 40000  # 10 MB

    def request_keyframe(self) -> None:
        self.events.notice("keyframe")

    def allow_developer_image(self) -> None:
        self.events.notice("allowed")

    async def touch(self, contacts: Sequence[Contact]) -> None:
        self.received.append(contacts)
        if contacts and contacts[0].x < 0:
            os._exit(3)  # simulate a crash
        self.events.notice(f"touch {len(self.received)} {contacts[0].x}")

    async def keys(self, usages: Sequence[int]) -> None:
        raise ValueError("cannot type")

    async def button(self, button: Button) -> None:
        self.events.notice(f"button {button.value}")

    async def rotate(self, clockwise: bool) -> None:
        raise NotSupported("Rotating needs iOS 27.")

    async def set_clipboard(self, content: ClipboardContent) -> None:
        self.events.notice(f"clipboard {len(content.text or '')}")

    async def set_battery_reports(self, enabled: bool) -> None:
        self.events.battery(BatteryLevel(42, charging=True) if enabled else None)

    async def set_sound_tap(self, enabled: bool) -> None:
        if enabled:
            for i in range(3):
                self.events.sound(bytes([i]) * 1920, 48000)  # 10 ms of 48 kHz stereo each
