"""A make-believe iPhone, for trying and testing the app with no phone attached.

It is faithful where it matters: the picture goes through a real HEVC encoder held to the bit rate
Apple uses, is cut into RTP packets that can be lost or reordered, and only changes are sent. Touch,
typing, buttons, clipboard and exact captures act on a small drawn screen.
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Optional, Sequence

import av
import numpy as np
from av.video.frame import PictureType
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen, QTransform

from ..core import rtp
from .base import (
    BatteryLevel,
    Button,
    Capability,
    ClipboardContent,
    Contact,
    Phase,
    PhoneBackend,
    PhoneInfo,
    Status,
    StreamInfo,
)
from .models import marketing_name

WIDTH, HEIGHT = 1179, 2556  # iPhone 15
CODED_WIDTH, CODED_HEIGHT = 1184, 2560

ARTICLE = [
    "Reading on a phone",
    "",
    "The first thing people notice about a",
    "mirrored screen is whether the text is",
    "sharp. Small type shows every flaw that",
    "video compression leaves behind.",
    "",
    "Order number 48213-KX",
    "Meet at 19 Harbour Street, 4:30 pm",
    "support@example.com",
    "",
    "When nothing on the screen is moving,",
    "each pixel you see here should match",
    "the phone exactly. Scroll, and it turns",
    "into live video until you stop.",
    "",
    "Select this paragraph to copy it. The",
    "words go to the clipboard of the PC.",
] + [f"Line {n}: the quick brown fox jumps over the lazy dog." for n in range(1, 40)]

PLAY_BUTTON = QRectF(80, 2180, 490, 150)
COPY_BUTTON = QRectF(610, 2180, 490, 150)
TEXT_FIELD = QRectF(80, 2000, 1020, 130)

SOUND_RATE = 48000
_SOUND_STEP = 0.02  # seconds of sound in each piece handed on

_HID_TO_CHAR = {0x04 + i: chr(ord("a") + i) for i in range(26)}
_HID_TO_CHAR |= {0x1E + i: "1234567890"[i] for i in range(10)}
_HID_TO_CHAR |= {0x2C: " ", 0x2D: "-", 0x36: ",", 0x37: "."}


@dataclass
class SimulatedPhone(PhoneBackend):
    fps: int = 60
    loss: float = 0.0
    reorder: float = 0.0
    capture_delay: float = 0.09
    bit_rate: int = 6_000_000
    upright_captures: bool = True

    # What the "phone" experienced; tests read these.
    touches: list[Contact] = field(default_factory=list)
    typed: str = ""
    pressed: list[Button] = field(default_factory=list)
    clipboard: ClipboardContent = field(default_factory=ClipboardContent)
    scroll: float = 0.0
    playing: bool = False
    rotation: int = 0
    battery: BatteryLevel = BatteryLevel(76)
    battery_reports: bool = False
    sound_tap: bool = False
    stats: rtp.RtpStats = field(default_factory=rtp.RtpStats)

    def __post_init__(self) -> None:
        self._executor = ThreadPoolExecutor(1)
        self._keyframe = True
        self._dirty = True
        self._tail = 0
        self._down: dict[int, Contact] = {}
        self._drag: Optional[tuple[float, float]] = None
        self._held: set[int] = set()
        self._sequence = random.randrange(65536)
        self._random = random.Random(7)
        self._started = time.monotonic()
        self._receiver = rtp.HevcReceiver(self.events.access_unit, self.request_keyframe)
        self._receiver.stats = self.stats
        self._last_image: Optional[QImage] = None

    async def run(self) -> None:
        self.events.status(Status(Phase.CONNECTING, "Starting the simulated iPhone"))
        self.events.connected(
            PhoneInfo(
                "Simulated iPhone", "iPhone15,4", "27.0",
                Capability.VIDEO | Capability.LOSSLESS | Capability.TOUCH | Capability.KEYBOARD
                | Capability.BUTTONS | Capability.CLIPBOARD | Capability.ROTATE,
                marketing_name=marketing_name("iPhone15,4"),
                screen_size=(WIDTH, HEIGHT),
                refresh_rate=60.0,
                color_gamut="displayP3",
                physical_size=(2.64, 5.72),
            )
        )
        self.events.rotation(self.rotation)
        self.events.stream_info(StreamInfo(CODED_WIDTH, CODED_HEIGHT, float(self.fps), self.bit_rate))
        self.events.stream_reset()
        self.events.status(Status(Phase.STREAMING))
        if self.battery_reports:
            self.events.battery(self.battery)
        encoder = self._make_encoder()
        loop = asyncio.get_running_loop()
        held: Optional[bytes] = None
        index = 0
        sound = asyncio.create_task(self._sound_loop())
        try:
            while True:
                tick = loop.time()
                if self.playing:
                    self._dirty = True
                if self._dirty or self._keyframe or self._tail:
                    if self._dirty:
                        self._tail = 12  # an encoder keeps polishing for a moment after a change
                    elif self._tail:
                        self._tail -= 1
                    self._dirty = False
                    key, self._keyframe = self._keyframe, False
                    index += 1
                    packets = await loop.run_in_executor(self._executor, self._encode, encoder, index, key)
                    for packet in packets:
                        if self._random.random() < self.loss:
                            continue
                        if held is None and self._random.random() < self.reorder:
                            held = packet
                            continue
                        self._receiver.feed(packet)
                        if held is not None:
                            self._receiver.feed(held)
                            held = None
                await asyncio.sleep(max(0.0, 1 / self.fps - (loop.time() - tick)))
        except asyncio.CancelledError:
            self.events.status(Status(Phase.CLOSED))
            raise
        finally:
            sound.cancel()
            self._executor.shutdown(wait=True)

    async def _sound_loop(self) -> None:
        """While tapped: silence, or a soft tone while the demo's animation plays."""
        step = round(SOUND_RATE * _SOUND_STEP)
        played = 0
        while True:
            await asyncio.sleep(_SOUND_STEP)
            if not self.sound_tap:
                continue
            if self.playing:
                t = (np.arange(step) + played) / SOUND_RATE
                mono = (np.sin(2 * np.pi * 330 * t) * 2000).astype("<i2")
            else:
                mono = np.zeros(step, "<i2")
            played += step
            self.events.sound(np.repeat(mono, 2).tobytes(), SOUND_RATE)

    # ---- encoding -----------------------------------------------------------------------------

    def _make_encoder(self) -> Any:
        encoder = av.CodecContext.create("libx265", "w")
        encoder.width, encoder.height = CODED_WIDTH, CODED_HEIGHT
        encoder.pix_fmt = "yuv420p"
        encoder.time_base = Fraction(1, self.fps)
        encoder.framerate = Fraction(self.fps, 1)
        encoder.bit_rate = self.bit_rate
        encoder.gop_size = 100000
        encoder.options = {
            "preset": "ultrafast",
            "tune": "zerolatency",
            "forced-idr": "1",  # a keyframe asked for is one a stream can start from, as the iPhone's is
            "x265-params": f"log-level=none:repeat-headers=1:vbv-maxrate={self.bit_rate // 1000}"
            f":vbv-bufsize={self.bit_rate // 2000}:colormatrix=bt709:colorprim=bt709:transfer=bt709",
        }
        return encoder

    def _encode(self, encoder: Any, index: int, key: bool) -> list[bytes]:
        image = self._draw()
        self._last_image = image
        padded = np.zeros((CODED_HEIGHT, CODED_WIDTH, 4), np.uint8)
        pixels = np.frombuffer(image.constBits(), np.uint8).reshape(HEIGHT, image.bytesPerLine())
        padded[:HEIGHT, :WIDTH] = pixels[:, : WIDTH * 4].reshape(HEIGHT, WIDTH, 4)
        frame = av.VideoFrame.from_ndarray(padded, format="rgba").reformat(
            format="yuv420p", dst_colorspace="ITU709"
        )
        frame.pts = index
        if key:
            frame.pict_type = PictureType.I
        out: list[bytes] = []
        for unit in encoder.encode(frame):
            out += self._packetize(bytes(unit), index * 24000 // self.fps)
        return out

    def _packetize(self, unit: bytes, timestamp: int, mtu: int = 1180) -> list[bytes]:
        nals = [n.rstrip(b"\x00") for n in unit.replace(b"\x00\x00\x00\x01", b"\x00\x00\x01").split(b"\x00\x00\x01")]
        payloads: list[bytes] = []
        for nal in (n for n in nals if n):
            kind = rtp.nal_type(nal)
            if kind < 32:
                nal += rtp._APPLE_TRAILER
            if len(nal) <= mtu:
                payloads.append(nal)
                continue
            header = bytes([(nal[0] & 0x81) | (rtp.NAL_FU << 1), nal[1]])
            body = nal[2:]
            parts = [body[i : i + mtu] for i in range(0, len(body), mtu)]
            for i, part in enumerate(parts):
                flags = (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0)
                payloads.append(header + bytes([flags | kind]) + part)
        packets = []
        for i, payload in enumerate(payloads):
            marker = 0x80 if i == len(payloads) - 1 else 0
            packets.append(
                bytes([0x80, marker | 100]) + self._sequence.to_bytes(2, "big")
                + (timestamp & 0xFFFFFFFF).to_bytes(4, "big") + (0x1234).to_bytes(4, "big") + payload
            )
            self._sequence = (self._sequence + 1) & 0xFFFF
        return packets

    # ---- the drawn screen -----------------------------------------------------------------------

    def _draw(self) -> QImage:
        image = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGBA8888)
        image.fill(QColor("#f7f5f0"))
        p = QPainter(image)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont("Segoe UI")
        for i, line in enumerate(ARTICLE):
            y = 260 + i * 84 - self.scroll
            if not 120 < y < 1960:
                continue
            font.setPixelSize(64 if i == 0 else 46)
            font.setBold(i == 0)
            p.setFont(font)
            p.setPen(QColor("#1b1b1f"))
            p.drawText(QPointF(80, y), line)
        gradient = QLinearGradient(0, 1960, WIDTH, HEIGHT)
        gradient.setColorAt(0, QColor("#26435f"))
        gradient.setColorAt(1, QColor("#6a3d5b"))
        p.fillRect(QRectF(0, 1960, WIDTH, HEIGHT - 1960), gradient)
        font.setPixelSize(48)
        font.setBold(False)
        p.setFont(font)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        for rect in (TEXT_FIELD, PLAY_BUTTON, COPY_BUTTON):
            p.drawRoundedRect(rect, 28, 28)
        p.setPen(QColor("#1b1b1f"))
        p.drawText(TEXT_FIELD.adjusted(30, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.typed or "Type here")
        p.drawText(PLAY_BUTTON, Qt.AlignmentFlag.AlignCenter, "Stop" if self.playing else "Play")
        p.drawText(COPY_BUTTON, Qt.AlignmentFlag.AlignCenter, "Copy")
        if self.playing:
            t = time.monotonic() - self._started
            p.setPen(Qt.PenStyle.NoPen)
            for n in range(14):
                p.setBrush(QColor.fromHsv((n * 26 + int(t * 60)) % 360, 190, 220))
                x = WIDTH / 2 + math.sin(t * 2 + n) * 420
                y = 1000 + math.cos(t * 1.7 + n * 1.3) * 560
                p.drawEllipse(QPointF(x, y), 70, 70)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for c in list(self._down.values()):
            p.setPen(QPen(QColor("#0a84ff"), 8))
            p.drawEllipse(QPointF(c.x * WIDTH, c.y * HEIGHT), 46, 46)
        p.end()
        return image

    # ---- PhoneBackend ---------------------------------------------------------------------------

    async def capture(self) -> bytes:
        await asyncio.sleep(self.capture_delay / 2)
        image = await asyncio.get_running_loop().run_in_executor(None, self._draw)
        if self.upright_captures and self.rotation:
            image = image.transformed(QTransform().rotate(self.rotation))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG", 80)
        await asyncio.sleep(self.capture_delay / 2)
        return bytes(buffer.data())

    def request_keyframe(self) -> None:
        self._keyframe = True

    async def touch(self, contacts: Sequence[Contact]) -> None:
        for c in contacts:
            self.touches.append(c)
            point = QPointF(c.x * WIDTH, c.y * HEIGHT)
            if c.touching and c.identity not in self._down:
                self._drag = (c.x, c.y)
            elif c.touching and self._drag is not None and len(contacts) == 1:
                self.scroll = max(0.0, self.scroll + (self._drag[1] - c.y) * HEIGHT)
                self._drag = (c.x, c.y)
            elif not c.touching:
                if PLAY_BUTTON.contains(point):
                    self.playing = not self.playing
                elif COPY_BUTTON.contains(point):
                    self.events.clipboard(ClipboardContent(text="Copied on the phone: " + ARTICLE[7]))
            if c.touching:
                self._down[c.identity] = c
            else:
                self._down.pop(c.identity, None)
        self._dirty = True

    async def keys(self, usages: Sequence[int]) -> None:
        now = set(usages)
        command = bool(now & {0xE3, 0xE7})
        shift = bool(now & {0xE1, 0xE5})
        for usage in now - self._held:
            if command:
                if usage == 0x19 and self.clipboard.text:
                    self.typed += self.clipboard.text
                elif usage == 0x06:
                    self.events.clipboard(ClipboardContent(text=self.typed))
            elif usage == 0x2A:
                self.typed = self.typed[:-1]
            elif usage in _HID_TO_CHAR:
                char = _HID_TO_CHAR[usage]
                self.typed += char.upper() if shift else char
        self._held = now
        self._dirty = True

    async def button(self, button: Button) -> None:
        self.pressed.append(button)

    async def rotate(self, clockwise: bool) -> None:
        self.rotation = (self.rotation + (90 if clockwise else -90)) % 360
        self.events.rotation(self.rotation)

    async def set_clipboard(self, content: ClipboardContent) -> None:
        self.clipboard = content

    async def set_audio(self, enabled: bool) -> None:
        self.audio = enabled

    async def set_sound_tap(self, enabled: bool) -> None:
        self.sound_tap = enabled

    async def set_battery_reports(self, enabled: bool) -> None:
        self.battery_reports = enabled
        if enabled:
            self.events.battery(self.battery)

    def set_battery(self, level: BatteryLevel) -> None:
        """For tests: the battery changes."""
        self.battery = level
        if self.battery_reports:
            self.events.battery(level)
