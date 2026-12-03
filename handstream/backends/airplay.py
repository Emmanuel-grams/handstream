"""Mirroring over AirPlay: no Developer Mode, no cable, picture and sound only.

The phone's own Screen Mirroring sends to an AirPlay receiver. That receiver is UxPlay (GPL-3,
built from source on this PC; see the README), run hidden. It needs a password, and it hands the
decrypted video and sound to this process as RTP over the loopback interface only.

Safety: while AirPlay mode is on, UxPlay listens on the local network (TCP 7000/7001/7100, UDP
6000/6001/7011, and mDNS) so phones can find it. Only someone who knows the password can mirror.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from ..core import rtp
from ..core.audio import AudioUnavailable, WindowsPlayer
from .base import (
    Button,
    Capability,
    ClipboardContent,
    Contact,
    NotSupported,
    Phase,
    PhoneBackend,
    PhoneInfo,
    Status,
)

logger = logging.getLogger(__name__)

TOOLS = Path(r"D:\phoneshare-tools")
# Installed, Handstream carries UxPlay and the part of GStreamer it uses in uxplay\ beside it, laid
# out as bin, lib\gstreamer-1.0 and libexec\gstreamer-1.0 (tools/bundle_uxplay.py). From source, it
# uses the build under D:\phoneshare-tools.
BUNDLED: Optional[Path] = Path(sys.executable).resolve().parent / "uxplay" if getattr(sys, "frozen", False) else None
if BUNDLED is not None and (BUNDLED / "bin" / "uxplay.exe").exists():
    UXPLAY = BUNDLED / "bin" / "uxplay.exe"
    RUNTIME = BUNDLED / "bin"
else:
    BUNDLED = None
    UXPLAY = TOOLS / "src" / "UxPlay" / "build" / "uxplay.exe"
    RUNTIME = TOOLS / "msys64" / "ucrt64" / "bin"  # the DLLs and GStreamer it was built against


def gstreamer_env(root: Optional[Path]) -> dict[str, str]:
    """For the bundled receiver: GStreamer loads only the plugins beside it and keeps its plugin list
    with Handstream's own files, apart from any other GStreamer on the PC."""
    if root is None:
        return {}
    data = Path(os.environ.get("LOCALAPPDATA") or root) / "Handstream"
    return {
        "GST_PLUGIN_SYSTEM_PATH_1_0": str(root / "lib" / "gstreamer-1.0"),
        "GST_PLUGIN_PATH_1_0": "",
        "GST_PLUGIN_SCANNER_1_0": str(root / "libexec" / "gstreamer-1.0" / "gst-plugin-scanner.exe"),
        "GST_REGISTRY_1_0": str(data / "gstreamer-registry.bin"),
    }

AIRPLAY_RATE = 44100  # UxPlay forwards sound as 16-bit stereo at 44.1 kHz, big-endian
# The phone's Wi-Fi delivers in fits and starts: pauses of 100-200 ms are routine, longer ones
# happen. With a delay, UxPlay (patched, see tools/uxplay-forward-timestamps.patch) sends every
# picture and every sound out that long after the phone made it, on one clock: pauses shorter than
# the delay never show, and the PC runs that far behind the phone. With none (the default), each
# packet goes on the moment it arrives: as close to the phone as it gets, and pauses show.
DEFAULT_DELAY_MS = 0
# After UxPlay sends them, a picture takes about this long to reach the screen (decoding, drawing,
# the display), and the sound player holds sound this long (Windows adds next to nothing: measured).
# So UxPlay sends the sound early by the difference, and both arrive together.
_SHOW_MS = 20
_SOUND_HOLD_MS = 60
_SOUND_SLACK_MS = 30  # a backlog beyond the hold is cut, so the sound never drifts behind
_SOUND_REPORT_SECONDS = 30.0
# A still screen sends no video at all, so silence alone never ends a session: only the receiver
# reporting a closed connection, followed by this long without a picture, does.
_ENDED_SECONDS = 2.0
_BONJOUR_RETRY_SECONDS = 15.0
BONJOUR_MISSING = (
    "AirPlay mode needs Apple's Bonjour service, which isn't on this PC. It comes with iTunes. "
    "Once it's installed, AirPlay mode starts by itself."
)
_RECEIVE_BUFFER = 16 * 1024 * 1024  # a 4K keyframe arrives as one burst of hundreds of packets
_NOT_HERE = "Not available over AirPlay. Clicking, typing, buttons and the clipboard need the cable mode."


class _Datagrams(asyncio.DatagramProtocol):
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def datagram_received(self, data: bytes, addr: Any) -> None:
        with contextlib.suppress(Exception):
            self._handler(data)


def sound_offset_ms(delay_ms: int) -> int:
    """When UxPlay sends the sound, so that it is heard as its picture is seen."""
    return max(0, delay_ms + _SHOW_MS - _SOUND_HOLD_MS)


def _loopback_socket(buffer: int) -> Any:
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer)
    sock.bind(("127.0.0.1", 0))
    return sock


def uxplay_command(
    exe: str, name: str, password: str, video_port: int, audio_port: int, delay_ms: int = DEFAULT_DELAY_MS
) -> list[str]:
    if delay_ms <= 0:
        picture = sound = "sync=false"  # on the moment it arrives: nothing added
    else:  # sync=true: send each packet at its time (the phone's, plus the delay)
        picture = f"sync=true ts-offset={delay_ms * 1_000_000}"
        sound = f"sync=true ts-offset={sound_offset_ms(delay_ms) * 1_000_000}"
    return [
        exe,
        "-n", name, "-nh",  # the name shown in the phone's Screen Mirroring list
        "-p",  # fixed, well-known ports, so a firewall rule can name them
        "-pw", password,
        "-nohold",  # a new phone may take over from the current one
        "-h265",  # accept H.265 as well as H.264, for higher resolutions
        "-s", "2880x2880@60",  # ask for full height in portrait; the phone picks the nearest it offers
        "-fps", "60",
        "-vrtp", f"config-interval=1 ! udpsink host=127.0.0.1 port={video_port} {picture}",
        "-artp", f"pt=96 ! udpsink host=127.0.0.1 port={audio_port} {sound}",
    ]  # fmt: skip


@dataclass
class AirPlayBackend(PhoneBackend):
    password: str = ""
    name: str = "Handstream"
    uxplay: str = str(UXPLAY)
    runtime: str = str(RUNTIME)
    delay_ms: int = DEFAULT_DELAY_MS

    def __post_init__(self) -> None:
        self._codec: Optional[str] = None
        self._receiver: Optional[rtp.HevcReceiver] = None
        self._ssrc = 0
        self._last_video = 0.0
        self._streaming = False
        self._audio_enabled = True
        self._sound_tap = False  # the sound goes to events.sound too, to be recorded
        self._player: Optional[WindowsPlayer] = None
        self._player_failed = False
        self._last_audio = 0.0
        self._audio_late_ms = 0  # the longest wait between sound packets since the last report
        self._sound_report = time.monotonic()
        self._client: Optional[str] = None
        self._closed_hint = 0.0  # when the receiver last reported a connection closing
        self._no_bonjour = False  # the receiver could not announce itself: Bonjour is missing
        self.stats = rtp.RtpStats()

    # ---- running UxPlay -------------------------------------------------------------------

    async def run(self) -> None:
        if not Path(self.uxplay).exists():
            self.events.status(
                Status(Phase.FAILED, f"AirPlay mode needs UxPlay, which was not found at {self.uxplay}.")
            )
            await asyncio.Event().wait()
        if len(self.password) < 6:
            raise ValueError("an AirPlay password of at least six characters is required")
        loop = asyncio.get_running_loop()
        video, _ = await loop.create_datagram_endpoint(
            lambda: _Datagrams(self._on_video), sock=_loopback_socket(_RECEIVE_BUFFER)
        )
        # Sound has a thread of its own, so nothing the video does can hold it up.
        audio = _loopback_socket(1024 * 1024)
        threading.Thread(target=self._receive_sound, args=(audio,), name="airplay-sound", daemon=True).start()
        try:
            while True:
                fresh = await self._run_once(video.get_extra_info("sockname")[1], audio.getsockname()[1])
                if not fresh:
                    # Without Bonjour it is tried again now and then, so installing it is enough.
                    await asyncio.sleep(_BONJOUR_RETRY_SECONDS if self._no_bonjour else 2.0)
        finally:
            video.close()
            audio.close()
            if self._player is not None:
                self._player.close()

    async def _run_once(self, video_port: int, audio_port: int) -> bool:
        """Runs UxPlay until it stops. True when it was stopped to start a fresh one at once."""
        loop = asyncio.get_running_loop()
        env = dict(os.environ)
        env["PATH"] = self.runtime + os.pathsep + env.get("PATH", "")
        env.update(gstreamer_env(BUNDLED))
        command = uxplay_command(self.uxplay, self.name, self.password, video_port, audio_port, self.delay_ms)
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ended = loop.create_future()

        def read() -> None:
            assert process.stdout is not None
            for raw in process.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                loop.call_soon_threadsafe(self._on_line, line)
            loop.call_soon_threadsafe(lambda: ended.done() or ended.set_result(process.wait()))

        threading.Thread(target=read, name="uxplay-output", daemon=True).start()
        # After Bonjour was found missing, the message stays until the receiver gets past it.
        explained, self._no_bonjour = self._no_bonjour, False
        if not explained:
            self._waiting()
        started = time.monotonic()
        try:
            while not ended.done():
                await asyncio.wait({ended}, timeout=0.5)
                now = time.monotonic()
                if explained and not self._no_bonjour and now - started > 5.0:
                    explained = False
                    self._waiting()
                if (
                    self._streaming
                    and self._closed_hint
                    and now - max(self._last_video, self._closed_hint) > _ENDED_SECONDS
                ):
                    logger.info("AirPlay: the phone stopped mirroring")
                    self._end_session()
                    # UxPlay resets its picture only when the phone says goodbye. A phone that fell
                    # asleep or left the network doesn't, and the next time it mirrors no picture
                    # comes: it took a second try. A fresh receiver has nothing left over.
                    return True
                if now - self._sound_report >= _SOUND_REPORT_SECONDS:
                    self._sound_report = now
                    self._report_sound()
            if self._no_bonjour:
                if not explained:
                    logger.warning("AirPlay: Bonjour is not installed")
                    self.events.status(Status(Phase.FAILED, BONJOUR_MISSING))
                return False
            logger.warning("the AirPlay receiver stopped (exit code %s); starting it again", ended.result())
            self.events.notice("The AirPlay receiver stopped; starting it again.")
            return False
        finally:
            if process.poll() is None:
                process.terminate()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(loop.run_in_executor(None, process.wait), 5)
            if process.poll() is None:
                process.kill()
            if process.stdout is not None:
                with contextlib.suppress(Exception):
                    process.stdout.close()

    def _waiting(self) -> None:
        self.events.status(Status(Phase.WAITING_FOR_AIRPLAY, f"Password: {self.password}"))

    def _end_session(self) -> None:
        """The phone stopped mirroring: forget its stream, so the next one starts afresh."""
        self._streaming = False
        self._closed_hint = 0.0
        self._codec = None
        self._receiver = None
        self._ssrc = 0
        self._waiting()

    def _on_line(self, line: str) -> None:
        if self.password and self.password in line:
            line = line.replace(self.password, "******")  # never into the log
        lowered = line.lower()
        if "could not initialize dnssd" in lowered:  # Bonjour's dnssd.dll is not on this PC
            self._no_bonjour = True
            logger.debug("AirPlay receiver: %s", line[:200])
        elif "starting mirroring" in lowered:
            logger.info("AirPlay: the phone started mirroring")
        elif "connection closed" in lowered or "teardown" in lowered or "lost connection" in lowered:
            self._closed_hint = time.monotonic()
            logger.info("AirPlay: %s", line[:120])
        elif "error" in lowered or "failed" in lowered:
            logger.warning("AirPlay receiver: %s", line[:200])
        else:
            logger.debug("AirPlay receiver: %s", line[:200])

    # ---- picture ----------------------------------------------------------------------------

    def _on_video(self, packet: bytes) -> None:
        if len(packet) < 12 or 64 <= packet[1] & 0x7F <= 95:
            return
        self._last_video = time.monotonic()
        ssrc = int.from_bytes(packet[8:12], "big")
        if ssrc != self._ssrc:  # a new mirroring session
            self._ssrc = ssrc
            self._codec = None
        self._closed_hint = 0.0  # pictures still coming: whatever closed, it was not the mirroring
        header = 12 + (packet[0] & 0x0F) * 4
        found = rtp.detect_codec(packet[header:])
        # Parameter sets are repeated every second; only a different codec, or a new session, starts over.
        if found is not None and found != self._codec:
            self._codec = found
            receiver_class = rtp.H264Receiver if found == "h264" else rtp.HevcReceiver
            self._receiver = receiver_class(self._on_unit, lambda: None)
            self._receiver.hold_for_keyframe = False  # AirPlay cannot be asked for a keyframe
            self._receiver.stats = self.stats
            self.events.stream_reset(found)
            logger.info("AirPlay video: %s", "H.264" if found == "h264" else "H.265")
        if self._receiver is not None:
            self._receiver.feed(packet)

    def _on_unit(self, data: bytes, is_key: bool) -> None:
        if not self._streaming:
            self._streaming = True
            self.events.connected(PhoneInfo("iPhone", "AirPlay", "", Capability.VIDEO, marketing_name="AirPlay"))
            self.events.rotation(0)  # AirPlay sends the picture already upright
            self.events.status(Status(Phase.STREAMING))
        self.events.access_unit(data, is_key)

    def request_keyframe(self) -> None:
        pass  # UxPlay repeats parameter sets every second; the stream recovers at the next keyframe

    # ---- sound ----------------------------------------------------------------------------------

    def _receive_sound(self, sock: Any) -> None:
        while True:
            try:
                packet = sock.recv(65536)
            except OSError:
                return  # closed: the backend stopped
            try:
                self._on_audio(packet)
            except Exception:
                logger.debug("sound packet dropped", exc_info=True)

    def _on_audio(self, packet: bytes) -> None:
        playing, tapped = self._audio_enabled, self._sound_tap
        if not (playing or tapped) or len(packet) <= 12 or 64 <= packet[1] & 0x7F <= 95:
            return
        header = 12 + (packet[0] & 0x0F) * 4
        payload = packet[header:]
        payload = payload[: len(payload) - len(payload) % 4]
        if not payload:
            return
        pcm = np.frombuffer(payload, ">i2").astype("<i2").tobytes()  # network byte order to the PC's
        if tapped:
            self.events.sound(pcm, AIRPLAY_RATE)
        if not playing:
            return
        now = time.monotonic()
        if self._last_audio and now - self._last_audio < 1.0:  # longer is the phone going quiet
            self._audio_late_ms = max(self._audio_late_ms, round((now - self._last_audio) * 1000))
        self._last_audio = now
        if self._player is None and not self._player_failed:
            try:
                # A fixed hold (it does not grow on gaps): the timing is UxPlay's, and stays matched.
                self._player = WindowsPlayer(
                    rate=AIRPLAY_RATE, start_ms=_SOUND_HOLD_MS, slack_ms=_SOUND_SLACK_MS, max_ms=_SOUND_HOLD_MS
                )
            except AudioUnavailable as exc:
                self._player_failed = True
                self.events.notice(str(exc))
        if self._player is not None:
            self._player.push(pcm)

    def _report_sound(self) -> None:
        """Note in the log when the sound did not play smoothly, and why."""
        late, self._audio_late_ms = self._audio_late_ms, 0
        if self._player is None:
            return
        stats = self._player.take_stats()
        if stats.gaps or stats.skipped_ms:
            logger.info(
                "AirPlay sound, last %d s: %d gap(s), longest wait %d ms; %d ms skipped to keep up;"
                " packets up to %d ms apart; now holding back %d ms",
                _SOUND_REPORT_SECONDS, stats.gaps, stats.longest_gap_ms, stats.skipped_ms, late, stats.buffer_ms,
            )  # fmt: skip

    async def set_audio(self, enabled: bool) -> None:
        self._audio_enabled = enabled
        if not enabled and self._player is not None:
            self._player.clear()

    async def set_sound_tap(self, enabled: bool) -> None:
        self._sound_tap = enabled

    # ---- what AirPlay cannot do -------------------------------------------------------------------

    async def capture(self) -> bytes:
        raise NotSupported(_NOT_HERE)

    async def touch(self, contacts: Sequence[Contact]) -> None:
        raise NotSupported(_NOT_HERE)

    async def keys(self, usages: Sequence[int]) -> None:
        raise NotSupported(_NOT_HERE)

    async def button(self, button: Button) -> None:
        raise NotSupported(_NOT_HERE)

    async def rotate(self, clockwise: bool) -> None:
        raise NotSupported(_NOT_HERE)

    async def set_clipboard(self, content: ClipboardContent) -> None:
        raise NotSupported(_NOT_HERE)
