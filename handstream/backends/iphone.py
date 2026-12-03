"""iPhone over USB, through the developer services Apple's own Xcode uses.

Safety properties this module keeps:

* USB only. It never looks for, or connects to, a phone over the network.
* No admin rights, no driver, no listening port: the tunnel runs inside this process.
* Nothing is installed on the phone, and no setting is changed, unless the user agreed to it in the
  window (see ``reveal_developer_mode`` and ``allow_developer_image``).
* Screen contents, keystrokes and clipboard contents are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Optional, Sequence

from packaging.version import Version
from pymobiledevice3 import usbmux
from pymobiledevice3.exceptions import (
    AlreadyMountedError,
    DeviceNotFoundError,
    ConnectionFailedToUsbmuxdError,
    InvalidServiceError,
    MuxException,
    NotPairedError,
    PairingDialogResponsePendingError,
    PasscodeRequiredError,
    PasswordRequiredError,
    RemotePairingCompletedError,
    UserDeniedPairingError,
    UserspaceTunnelUnavailableError,
)
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.bonjour import iter_browse_remotepairing
from pymobiledevice3.pair_records import iter_remote_pair_records_by_identifier, iter_remote_paired_identifiers
from pymobiledevice3.remote import tunnel_service, userspace_tunnel
from pymobiledevice3.remote.tunnel_service import RemotePairingLockdownService
from pymobiledevice3.remote.core_device.device_info import DeviceInfoService, display_rotation, select_display
from pymobiledevice3.remote.core_device.display_service import (
    VIDEO_STREAM_MIN_VERSION,
    DisplayService,
    is_media_in_use_error,
)
from pymobiledevice3.remote.core_device.hid_service import (
    HID_BUTTON_STATE_DOWN,
    HID_BUTTON_STATE_UP,
    IndigoHIDService,
    TouchscreenContact,
    UniversalHIDServiceService,
)
from pymobiledevice3.remote.core_device.orientation_service import ROTATE_LEFT, ROTATE_RIGHT, OrientationService
from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardContent, PasteboardMonitor
from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
from pymobiledevice3.services.amfi import AmfiService
from pymobiledevice3.services.cryptexd import fetch_cryptex_ddi
from pymobiledevice3.services.mobile_image_mounter import (
    auto_mount_personalized,
    fetch_personalized_ddi,
    uses_cryptex_image,
)
from pymobiledevice3.services.diagnostics import DiagnosticsService
from pymobiledevice3.services.power_assertion import PowerAssertionService

from ..core import rtp
from ..core.audio import RATE as PHONE_SOUND_RATE
from ..core.audio import AacEldDecoder, AudioUnavailable, WindowsPlayer
from ..core.perf import perf
from .base import (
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
from .models import marketing_name

logger = logging.getLogger(__name__)

MIN_VERSION = Version("17.4")  # the first iOS with a tunnel that needs no admin rights

_BUTTONS: dict[Button, tuple[int, int, float]] = {  # HID usage page, usage, seconds held
    Button.HOME: (0x0C, 0x40, 0.05),
    Button.LOCK: (0x0C, 0x30, 0.05),
    Button.VOLUME_UP: (0x0C, 0xE9, 0.05),
    Button.VOLUME_DOWN: (0x0C, 0xEA, 0.05),
    Button.MUTE: (0x0C, 0xE2, 0.05),
    Button.SIRI: (0x0C, 0xCF, 1.0),
}

# iOS re-authenticates the touch surfaces a moment after the stream starts, and silently drops
# anything sent before that.
_TOUCH_SETTLE = 0.6
_AUDIO_SILENCE_SECONDS = 6.0  # without a single sound packet (silence sends 100 a second)
_AUDIO_RETRY_SECONDS = 1.0
_BATTERY_SECONDS = 60.0  # a percent takes minutes to change
_NOT_SENT = object()
_KEY_GAP, _BUTTON_GAP = 0.012, 0.08  # reports closer together than this can be taken for one
_KEYBOARD_IDLE_CLOSE = 12.0  # give the on-screen keyboard back after this long without a key
_STALL_SECONDS = 3.5
_KEYFRAME_WAIT = 1.5

_STREAMING_SERVICES = (DisplayService.SERVICE_NAME, UniversalHIDServiceService.SERVICE_NAME)


def with_display(info: PhoneInfo, display: dict[str, Any]) -> PhoneInfo:
    """``info`` completed from a display entry of ``DeviceInfoService.get_display_info``."""

    def pair(value: Any, kind: type) -> Optional[tuple[Any, Any]]:
        try:
            first, second = (kind(v) for v in value)
        except (TypeError, ValueError):
            return None
        return (first, second) if first > 0 and second > 0 else None

    mode = display.get("currentMode") or {}
    rate = mode.get("refreshRate")
    return replace(
        info,
        screen_size=pair(display.get("nativeSize") or mode.get("size"), lambda v: int(round(float(v)))),
        refresh_rate=float(rate) if isinstance(rate, (int, float)) and rate > 0 else None,
        color_gamut=str(mode.get("colorGamut") or ""),
        physical_size=pair(display.get("physicalSize"), float),
    )


async def open_tunnel(serial: str) -> userspace_tunnel.UserspaceRsdTunnel:
    """A private connection to the phone over USB, inside this process."""

    async def provider() -> userspace_tunnel.TunnelProvider:
        lockdown = await create_using_usbmux(serial=serial, connection_type="USB", autopair=False)
        try:
            if not lockdown.paired:
                await lockdown.validate_pairing()
            return userspace_tunnel.TunnelProvider(await tunnel_service.CoreDeviceTunnelProxy.create(lockdown), lockdown)
        except BaseException:
            await lockdown.close()
            raise

    tunnel = userspace_tunnel.UserspaceRsdTunnel(serial=serial, provider_factory=provider)
    await asyncio.wait_for(tunnel.aopen(), 30)
    return tunnel


def wireless_records() -> list[str]:
    """The phones this PC can reach over Wi-Fi: those with a Wi-Fi pairing record (by UDID)."""
    return sorted(set(iter_remote_paired_identifiers()))


def _hosts(addresses: Sequence[Any]) -> list[str]:
    """The addresses a phone announced, as connectable host strings, the likeliest first.

    A link-local IPv6 address needs its network interface. The library names it with the adapter's
    description ("Intel(R) Ethernet Connection ..."), which Windows does not accept, so it is
    replaced by the interface's number here.
    """
    import ipaddress

    import ifaddr

    numbers = {adapter.nice_name: adapter.index for adapter in ifaddr.get_adapters()}
    ranked: list[tuple[int, str]] = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.ip)
        except ValueError:
            continue
        if ip.version == 6 and ip.is_link_local:
            number = numbers.get(address.iface)
            if number is None:
                continue
            ranked.append((2, f"{address.ip}%{number}"))
        elif ip.is_link_local:
            ranked.append((3, address.ip))
        else:
            ranked.append((0 if ip.version == 4 else 1, address.ip))
    return [host for _, host in sorted(ranked)]


async def open_wireless_tunnel(record: str, search_seconds: float = 6.0) -> userspace_tunnel.UserspaceRsdTunnel:
    """A private connection to a paired phone over Wi-Fi, found by its Bonjour announcement.

    Only the phone of this pairing record is contacted: its announcement carries a tag only it can
    make. The search listens for network announcements (mDNS, UDP 5353) for a few seconds.
    """
    alt_irk = next(
        (r.get(tunnel_service.PEER_ALT_IRK_KEY) for i, _p, r in iter_remote_pair_records_by_identifier() if i == record),
        None,
    )
    if alt_irk is None:
        raise UserspaceTunnelUnavailableError(f"no usable Wi-Fi pairing for {record}")
    service = None
    answers = iter_browse_remotepairing(timeout=search_seconds)
    try:
        async for answer in answers:
            if tunnel_service._match_remote_pair_record(answer, {record: alt_irk}) is None:
                continue  # another phone
            for host in _hosts(answer.addresses):
                try:
                    service = await tunnel_service.create_core_device_tunnel_service_using_remotepairing(
                        record, host, answer.port, connect_timeout=5
                    )
                    break
                except Exception as exc:  # an address that does not work: try the next
                    logger.debug("no connection at an announced address: %s: %s", type(exc).__name__, exc)
            if service is not None:
                break
    finally:
        await answers.aclose()
    if service is None:
        raise DeviceNotFoundError(record, "not found on the network")

    async def provider() -> userspace_tunnel.TunnelProvider:
        return userspace_tunnel.TunnelProvider(service)

    tunnel = userspace_tunnel.UserspaceRsdTunnel(serial=record, provider_factory=provider)
    try:
        await asyncio.wait_for(tunnel.aopen(), 25)
    except BaseException:
        with contextlib.suppress(Exception):
            await service.close()
        raise
    return tunnel


async def pair_for_wireless(serial: str) -> bool:
    """Make the Wi-Fi pairing record for the phone on the cable. Returns True if one was made now.

    Done over the already-trusted cable, so the phone shows no prompt. The phone remembers this PC
    for Wi-Fi from then on; Settings > General > Transfer or Reset iPhone > Reset > Reset Location
    & Privacy forgets it.
    """
    if serial in wireless_records():
        return False
    lockdown = await create_using_usbmux(serial=serial, connection_type="USB", autopair=False)
    try:
        if not lockdown.paired:
            await lockdown.validate_pairing()
        service = await RemotePairingLockdownService.create(lockdown)
        try:
            await asyncio.wait_for(service.connect(autopair=True), 30)
        except RemotePairingCompletedError:
            pass  # paired; the phone closes this channel when it is done
        finally:
            with contextlib.suppress(Exception):
                await service.close()
    finally:
        await lockdown.close()
    made = serial in wireless_records()
    logger.info("Wi-Fi pairing %s", "made" if made else "not made")
    return made


async def capture_once(rsd: Any, display: Optional[str] = None) -> bytes:
    """One exact capture, on a connection of its own.

    A connection reused for a second 9 MB capture slowed to a sixth of the speed (measured: 1.6 s
    fresh, 9.6 s reused), so each capture gets a new one, which costs a few milliseconds.
    """
    service = ScreenCaptureService(rsd)
    await asyncio.wait_for(service.connect(), 5)
    try:
        began = time.monotonic()
        reply = await asyncio.wait_for(service.capture_screenshot(display), 10)
        perf.sample("capture_ms", (time.monotonic() - began) * 1000)
        perf.sample("capture_kb", len(reply["image"]) / 1000)
        return bytes(reply["image"])
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(service.close(), 2)


class _Disconnected(Exception):
    pass


class _Retry(Exception):
    """Start over, after telling the user why."""

    def __init__(self, status: Status, delay: float = 2.0) -> None:
        super().__init__(status.detail)
        self.status = status
        self.delay = delay


@dataclass
class _Stream:
    service: DisplayService
    transport: Any
    local_ssrc: int
    remote_ssrc: int
    destination: Optional[tuple[str, int]]
    started: float
    last_packet: float
    waiting_since: Optional[float] = None
    audio: Optional["_AudioStream"] = None
    session_id: Optional[uuid.UUID] = None


@dataclass
class _AudioStream:
    service: DisplayService
    transport: Any
    local_ssrc: int
    remote_ssrc: int
    destination: Optional[tuple[str, int]]
    highest_seq: int = 0


@dataclass
class IPhoneBackend(PhoneBackend):
    wireless: bool = False  # also connect over Wi-Fi when the cable is out (needs pairing over USB once)
    _rsd: Any = None
    _stream: Optional[_Stream] = None
    _receiver: Any = None
    _display: dict[str, Any] = field(default_factory=dict)
    _can_stream: bool = False
    _image_allowed: bool = False
    _image_consent: Optional[asyncio.Event] = None
    _reveal_requested: bool = False

    def __post_init__(self) -> None:
        self._receiver = rtp.HevcReceiver(self._on_unit, self._on_loss)
        self._input: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._pending_move: Optional[list[Any]] = None
        self._capture_lock = asyncio.Lock()
        self._monitor: Optional[PasteboardMonitor] = None
        self._restart_stream = asyncio.Event()
        self._last_keyframe_request = 0.0
        self._keyframe_wanted: Optional[float] = None  # since when
        self._audio_enabled = True
        self._sound_tap = False  # the sound goes to events.sound too, to be recorded
        self._player: Optional[WindowsPlayer] = None
        self._player_failed = False
        self._fir_sequence = 0
        self._battery_reports = False
        self._battery_wanted = asyncio.Event()
        self._battery_sent: Any = _NOT_SENT

    # ---- session ----------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            try:
                await self._session()
                delay = 1.0
            except asyncio.CancelledError:
                self.events.status(Status(Phase.CLOSED))
                raise
            except _Retry as retry:
                self.events.status(retry.status)
                delay = retry.delay
            except (ConnectionFailedToUsbmuxdError, ConnectionRefusedError):
                self.events.status(
                    Status(
                        Phase.FAILED,
                        "Apple's device service is not running. Install or start the Apple Devices app "
                        "(or iTunes), then try again.",
                    )
                )
                delay = 4.0
            except (_Disconnected, MuxException, OSError, asyncio.TimeoutError) as exc:
                logger.info("session ended: %s: %s", type(exc).__name__, exc)
                self.events.status(Status(Phase.SEARCHING, "The connection was interrupted. Reconnecting."))
                delay = 1.5
            except Exception as exc:
                logger.exception("session failed")
                self.events.status(Status(Phase.FAILED, f"{type(exc).__name__}: {exc}"))
                delay = 4.0
            await asyncio.sleep(delay)

    async def _session(self) -> None:
        found = await self._find_phone()
        if isinstance(found, str):
            await self._wireless_session(found)
            return
        device = found
        self._usb_serial = device.serial
        lockdown = await self._open_lockdown(device.serial)
        try:
            version = Version(lockdown.product_version)
            name = str(lockdown.all_values.get("DeviceName") or "iPhone")
            model = str(lockdown.product_type or "iPhone")
            if version < MIN_VERSION:
                raise _Retry(
                    Status(Phase.FAILED, f"{name} runs iOS {version}. iOS {MIN_VERSION} or later is needed."), 10
                )
            await self._require_developer_mode(lockdown)
        finally:
            await lockdown.close()

        self.events.status(Status(Phase.CONNECTING, f"Opening a private USB connection to {name}"))
        tunnel = await self._open_tunnel(device.serial)
        try:
            self._can_stream = version >= VIDEO_STREAM_MIN_VERSION
            if not self._has_services():
                await self._install_developer_image(name)
                # The phone lists its new services on a fresh connection.
                await tunnel.aclose()
                tunnel = await self._open_tunnel(device.serial)
                if not self._has_services():
                    raise _Retry(
                        Status(Phase.FAILED, "The phone accepted Apple's developer image but is not offering its "
                               "screen service. Restart the phone and try again."), 10
                    )
            info = PhoneInfo(name, model, str(version), self._capabilities(), marketing_name=marketing_name(model))
            if self.wireless:
                self._background(self._pair_quietly(device.serial))
            await self._use(tunnel, info)
        finally:
            self._rsd = None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(tunnel.aclose(), 4)

    async def _find_phone(self) -> Any:
        """The phone on the cable (preferred), or the record of one to reach over Wi-Fi."""
        announced = None
        while True:
            device = await usbmux.select_device(connection_type="USB")
            if device is not None:
                return device
            records = wireless_records() if self.wireless else []
            if announced != bool(records):
                detail = "Or wake it on the same Wi-Fi network as this PC." if records else ""
                self.events.status(Status(Phase.SEARCHING, detail))
                announced = bool(records)
            if records:
                return records[0]
            await asyncio.sleep(1.0)

    async def _wireless_session(self, record: str) -> None:
        self._usb_serial = None
        try:
            tunnel = await open_wireless_tunnel(record)
        except (DeviceNotFoundError, UserspaceTunnelUnavailableError, asyncio.TimeoutError, OSError) as exc:
            logger.debug("not reachable over Wi-Fi: %s: %s", type(exc).__name__, exc)
            raise _Retry(Status(Phase.SEARCHING, "Or wake it on the same Wi-Fi network as this PC."), 1) from None
        try:
            self._rsd = tunnel.rsd
            properties = (tunnel.rsd.peer_info or {}).get("Properties", {})
            name = str(properties.get("DeviceName") or "iPhone")
            model = str(tunnel.rsd.product_type or "iPhone")
            version = Version(tunnel.rsd.product_version)
            self._can_stream = version >= VIDEO_STREAM_MIN_VERSION
            if not self._has_services():
                await self._install_developer_image(name)
                await tunnel.aclose()
                tunnel = await open_wireless_tunnel(record)
                self._rsd = tunnel.rsd
            info = PhoneInfo(
                name, model, str(version), self._capabilities(), marketing_name=marketing_name(model), over_wifi=True
            )
            self.events.notice(f"Connected to {name} over Wi-Fi.")
            use = asyncio.create_task(self._use(tunnel, info))
            watch = asyncio.create_task(self._leave_wifi_when_plugged_in())
            try:
                done, _ = await asyncio.wait({use, watch}, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in (use, watch):
                    task.cancel()
                await asyncio.gather(use, watch, return_exceptions=True)
        finally:
            self._rsd = None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(tunnel.aclose(), 4)

    async def _leave_wifi_when_plugged_in(self) -> None:
        """The cable is faster and steadier: move to it when it appears, or when Wi-Fi is switched off."""
        while True:
            await asyncio.sleep(2.0)
            if not self.wireless:
                raise _Retry(Status(Phase.SEARCHING), 0.5)
            if await usbmux.select_device(connection_type="USB") is not None:
                raise _Retry(Status(Phase.CONNECTING, "Moving to the USB cable"), 0.5)

    async def set_wireless(self, enabled: bool) -> None:
        self.wireless = enabled
        if enabled and getattr(self, "_usb_serial", None):
            self._background(self._pair_quietly(self._usb_serial))

    async def _pair_quietly(self, serial: str) -> None:
        try:
            if await pair_for_wireless(serial):
                self.events.notice("Wi-Fi is set up. You can unplug the iPhone and keep mirroring.")
        except Exception as exc:
            logger.warning("Wi-Fi pairing failed: %s: %s", type(exc).__name__, exc)
            self.events.notice("Wi-Fi could not be set up just now. It will try again when you reconnect.")

    async def _open_lockdown(self, serial: str) -> Any:
        self.events.status(Status(Phase.CONNECTING, "Talking to the iPhone"))
        lockdown = await create_using_usbmux(serial=serial, connection_type="USB", autopair=False)
        try:
            if not lockdown.paired:
                await lockdown.validate_pairing()
        except Exception:
            logger.debug("existing pairing not usable", exc_info=True)
        if lockdown.paired:
            return lockdown
        self.events.status(Status(Phase.NEEDS_TRUST))
        try:
            await lockdown.pair(timeout=120)
            if not await lockdown.validate_pairing():
                raise NotPairedError
            return lockdown
        except UserDeniedPairingError:
            await lockdown.close()
            raise _Retry(
                Status(Phase.NEEDS_TRUST, "The iPhone declined. Unplug it, plug it back in, and tap Trust."), 5
            ) from None
        except (PairingDialogResponsePendingError, NotPairedError):
            await lockdown.close()
            raise _Retry(Status(Phase.NEEDS_TRUST), 1) from None
        except (PasswordRequiredError, PasscodeRequiredError):
            await lockdown.close()
            raise _Retry(Status(Phase.NEEDS_UNLOCK), 2) from None
        except BaseException:
            await lockdown.close()
            raise

    async def _require_developer_mode(self, lockdown: Any) -> None:
        if await lockdown.get_developer_mode_status():
            return
        self.events.status(Status(Phase.NEEDS_DEVELOPER_MODE))
        while True:
            if self._reveal_requested:
                self._reveal_requested = False
                # Only makes the switch visible in Settings. The user turns it on.
                await AmfiService(lockdown).reveal_developer_mode_option_in_ui()
                self.events.notice("The Developer Mode switch is now visible on the iPhone.")
            await asyncio.sleep(1.0)
            # Turning it on restarts the phone, which ends this connection and starts the session over.
            if await lockdown.get_developer_mode_status():
                return

    async def reveal_developer_mode(self) -> None:
        self._reveal_requested = True

    async def _open_tunnel(self, serial: str) -> userspace_tunnel.UserspaceRsdTunnel:
        tunnel = await open_tunnel(serial)
        self._rsd = tunnel.rsd
        return tunnel

    def _offers(self, service: str) -> bool:
        try:
            self._rsd.get_service_port(service)
            return True
        except InvalidServiceError:
            return False

    def _has_services(self) -> bool:
        needed = (*_STREAMING_SERVICES, ScreenCaptureService.SERVICE_NAME)
        if not self._can_stream:
            needed = (ScreenCaptureService.SERVICE_NAME,)
        return all(self._offers(name) for name in needed)

    def allow_developer_image(self) -> None:
        self._image_allowed = True
        if self._image_consent is not None:
            self._image_consent.set()

    async def _install_developer_image(self, name: str) -> None:
        if not self._image_allowed:
            self._image_consent = asyncio.Event()
            self.events.status(Status(Phase.NEEDS_DEVELOPER_IMAGE))
            consent = asyncio.create_task(self._image_consent.wait())
            try:
                while not consent.done():
                    await asyncio.wait({consent}, timeout=1.5)
                    if self._rsd is None or await usbmux.select_device(connection_type="USB") is None:
                        raise _Disconnected("unplugged")
            finally:
                consent.cancel()
                self._image_consent = None
        self.events.status(Status(Phase.CONNECTING, "Downloading Apple's developer image"))
        # Ahead of time and off this loop, which has to keep the connection to the phone alive.
        fetch = fetch_cryptex_ddi if uses_cryptex_image(self._rsd) else fetch_personalized_ddi
        await asyncio.get_running_loop().run_in_executor(None, fetch)
        self.events.status(Status(Phase.CONNECTING, f"Installing Apple's developer image on {name}"))
        try:
            await auto_mount_personalized(self._rsd)
        except AlreadyMountedError:
            # An older image is there, without the services needed.
            await auto_mount_personalized(self._rsd, replace=True)
        except (PasswordRequiredError, PasscodeRequiredError):
            raise _Retry(Status(Phase.NEEDS_UNLOCK), 2) from None

    def _capabilities(self) -> Capability:
        caps = Capability.LOSSLESS | Capability.CLIPBOARD | Capability.BUTTONS
        if self._can_stream:
            caps |= Capability.VIDEO | Capability.TOUCH | Capability.KEYBOARD | Capability.ROTATE
        return caps

    async def _use(self, tunnel: Any, info: PhoneInfo) -> None:
        await self._resolve_display()
        info = with_display(info, self._display)
        logger.info(
            "phone: %s (%s), iOS %s, screen %s at %s Hz",
            info.model_name, info.model, info.os_version,
            "x".join(map(str, info.screen_size)) if info.screen_size else "unknown", info.refresh_rate or "unknown",
        )
        self.events.connected(info)
        try:
            async with asyncio.TaskGroup() as group:
                if self._can_stream:
                    group.create_task(self._stream_loop(tunnel), name="stream")
                else:
                    self.events.status(Status(Phase.STREAMING))
                    self.events.notice(
                        f"iOS {info.os_version} cannot stream live video to a PC; that needs iOS 27. "
                        "Showing exact still captures instead."
                    )
                    group.create_task(self._watch_tunnel(tunnel), name="watch")
                group.create_task(self._input_loop(), name="input")
                group.create_task(self._display_loop(), name="display")
                group.create_task(self._keep_awake_loop(), name="keep-awake")
                group.create_task(self._clipboard_loop(), name="clipboard")
                group.create_task(self._battery_loop(), name="battery")
        except BaseExceptionGroup as errors:
            # One task failing cancels the rest; report the one that matters.
            retry = errors.subgroup(_Retry)
            raise (retry or errors).exceptions[0] from None
        finally:
            await self._stop_stream()

    # ---- video ------------------------------------------------------------------------------

    async def _stream_loop(self, tunnel: Any) -> None:
        fruitless = 0  # streams in a row that never produced a picture
        while True:
            await self._start_stream()
            patience = min(_STALL_SECONDS * 2**fruitless, 20.0)
            try:
                await self._run_stream(tunnel, patience)
            finally:
                got_picture = not self._receiver.waiting_for_key
                await self._stop_stream()
            fruitless = 0 if got_picture else fruitless + 1
            if fruitless == 1:
                self.events.notice("No picture from the phone. If its screen is off, wake it.")

    async def _start_audio(self, session_id: uuid.UUID) -> Optional[_AudioStream]:
        """The phone's sound, as its own stream. Without it the picture still works."""
        service = DisplayService(self._rsd)
        transport = None
        try:
            await asyncio.wait_for(service.connect(), 8)
            transport = userspace_tunnel.UserspaceUdp()
            sender = self._rsd.service.address[0]
            answer = await asyncio.wait_for(
                service.start_audio_stream(
                    receiver_ip=transport.local_ip,
                    receiver_port=transport.port,
                    sender_ip=sender,
                    client_session_id=session_id,
                ),
                10,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("no sound from the phone: %s: %s", type(exc).__name__, exc)
            if transport is not None:
                transport.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(service.close(), 2)
            return None
        config = answer["connection"].get("streamConfig", {})
        port = int(config.get("SourcePort", 0))
        return _AudioStream(
            service=service,
            transport=transport,
            local_ssrc=int(config.get("RemoteSSRC", 0)) & 0xFFFFFFFF,
            remote_ssrc=int(config.get("LocalSSRC", 0)) & 0xFFFFFFFF,
            destination=(sender, port) if port else None,
        )

    async def _start_stream(self) -> None:
        # Sound first, then picture, under one session id, as Xcode does: the phone pairs them.
        session_id = uuid.uuid4()
        sound = await self._start_audio(session_id)
        while True:
            service = DisplayService(self._rsd)
            transport = None
            try:
                await asyncio.wait_for(service.connect(), 8)
                transport = userspace_tunnel.UserspaceUdp()
                sender = self._rsd.service.address[0]
                answer = await asyncio.wait_for(
                    service.start_video_stream(
                        receiver_ip=transport.local_ip,
                        receiver_port=transport.port,
                        sender_ip=sender,
                        display_id=int(self._display.get("displayId", 1)),
                        client_session_id=session_id,
                        allow_rtcp_fb=True,  # without it the phone ignores keyframe requests
                    ),
                    15,
                )
            except BaseException as exc:
                if transport is not None:
                    transport.close()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(service.close(), 2)
                if is_media_in_use_error(exc):
                    self.events.status(
                        Status(
                            Phase.BLOCKED,
                            "iOS pauses screen sharing while an app uses the camera or microphone. "
                            "Close that app to continue.",
                        )
                    )
                    await asyncio.sleep(2.0)
                    continue
                if sound is not None:
                    await self._stop_audio(sound)
                if isinstance(exc, asyncio.TimeoutError):
                    raise _Retry(
                        Status(Phase.FAILED, "The iPhone did not start its screen stream. Unlock it; if this "
                               "repeats, restart the phone."), 3
                    ) from None
                raise
            break

        # Names in the answer are from the phone's side: its "local" SSRC is the one we receive.
        config = answer["connection"].get("streamConfig", {})
        port = int(config.get("SourcePort", 0))
        now = time.monotonic()
        self._receiver.reset()
        self._keyframe_wanted = None
        perf.reset_media()
        self._stream = _Stream(
            service=service,
            transport=transport,
            local_ssrc=int(config.get("RemoteSSRC", 0)) & 0xFFFFFFFF,
            remote_ssrc=int(config.get("LocalSSRC", 0)) & 0xFFFFFFFF,
            destination=(sender, port) if port else None,
            started=now,
            last_packet=now,
            audio=sound,
            session_id=session_id,
        )
        self._restart_stream.clear()
        stream_info = StreamInfo(
            width=int(config.get("CustomWidth", 0)),
            height=int(config.get("CustomHeight", 0)),
            fps=float(config.get("Framerate", 0)),
            max_bitrate=int(config.get("TXMaxBitrate", 0)),
        )
        logger.info(
            "stream: %dx%d at %g fps, up to %.1f Mbps",
            stream_info.width, stream_info.height, stream_info.fps, stream_info.max_bitrate / 1e6,
        )
        self.events.stream_info(stream_info)
        self.events.stream_reset()
        self.events.status(Status(Phase.STREAMING))

    async def _run_stream(self, tunnel: Any, patience: float) -> None:
        stream = self._stream
        assert stream is not None

        async def receive() -> None:
            while True:
                packet = await stream.transport.recv(65535)
                arrived = time.monotonic()
                perf.sample("packet_gap_ms", (arrived - stream.last_packet) * 1000)
                perf.count("packets")
                perf.count("kbit", len(packet) * 8 / 1000)
                stream.last_packet = arrived
                try:
                    self._receiver.feed(packet)
                except Exception:
                    logger.exception("dropped a packet that could not be parsed")

        async def feedback() -> None:
            while True:
                await asyncio.sleep(1.0)
                if stream.destination is not None and self._receiver.stats.packets:
                    report = rtp.receiver_report(
                        stream.local_ssrc, stream.remote_ssrc, self._receiver.highest_seq
                    )
                    await stream.transport.sendto(report, *stream.destination)

        async def watch() -> None:
            while True:
                await asyncio.sleep(0.25)
                if tunnel.rsd is None:
                    raise _Disconnected("tunnel closed")
                now = time.monotonic()
                if now - stream.last_packet > patience or self._restart_stream.is_set():
                    logger.info("restarting the stream")
                    return
                if self._receiver.waiting_for_key and now - stream.started > _KEYFRAME_WAIT:
                    stream.waiting_since = stream.waiting_since or now
                    if now - stream.waiting_since > max(_KEYFRAME_WAIT, patience - _STALL_SECONDS):
                        logger.info("no keyframe arrived; restarting the stream")
                        return
                    self.request_keyframe()
                else:
                    stream.waiting_since = None
                wanted = self._keyframe_wanted
                if wanted is not None and now - wanted > _KEYFRAME_WAIT:
                    logger.info("the phone did not send the keyframe asked for; restarting the stream")
                    return

        jobs = [receive(), feedback(), watch()]
        if stream.audio is not None:
            jobs.append(self._audio_loop(stream))
        tasks = [asyncio.create_task(c) for c in jobs]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _watch_tunnel(self, tunnel: Any) -> None:
        while tunnel.rsd is not None:
            await asyncio.sleep(0.5)
        raise _Disconnected("tunnel closed")

    async def _stop_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        # Without this the phone keeps showing that it is being observed. It ends the sound too.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(stream.service.stop_media_stream(stop_all=True), 2)
        with contextlib.suppress(Exception):
            stream.transport.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(stream.service.close(), 2)
        if stream.audio is not None:
            await self._stop_audio(stream.audio)

    async def _stop_audio(self, sound: _AudioStream) -> None:
        with contextlib.suppress(Exception):
            sound.transport.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(sound.service.close(), 2)
        if self._player is not None:
            self._player.clear()

    async def _receive_audio(self, sound: _AudioStream) -> None:
        decoder = AacEldDecoder()
        while True:
            try:
                packet = await asyncio.wait_for(sound.transport.recv(65535), _AUDIO_SILENCE_SECONDS)
            except asyncio.TimeoutError:
                return  # not even silence: the stream has ended
            if len(packet) < 12 or 64 <= packet[1] & 0x7F <= 95:
                continue
            seq = int.from_bytes(packet[2:4], "big")
            last = sound.highest_seq & 0xFFFF
            cycles = sound.highest_seq >> 16
            if seq < last and last - seq > 0x8000:
                cycles += 1
            sound.highest_seq = max(sound.highest_seq, (cycles << 16) | seq)
            perf.count("audio_packets")
            playing, tapped = self._audio_enabled, self._sound_tap
            if not (playing or tapped):
                continue  # not even decoded
            header = 12 + (packet[0] & 0x0F) * 4
            pcm = decoder.decode(packet[header:])
            if not pcm:
                continue
            if playing:
                player = self._ensure_player()
                if player is not None:
                    player.push(pcm)
            if tapped:
                self.events.sound(pcm, PHONE_SOUND_RATE)

    async def _audio_loop(self, stream: _Stream) -> None:
        """Play the phone's sound, and start the sound stream again whenever it goes quiet.

        Silence still arrives as 100 tiny packets a second, so a gap means the stream ended. The
        phone sends its sound only to the newest stream, so anything else that asks for it (Xcode,
        another copy of this app) silently ends ours.
        """
        while True:
            sound = stream.audio
            if sound is not None:
                jobs = [asyncio.create_task(self._receive_audio(sound)), asyncio.create_task(self._keep_audio_alive(sound))]
                try:
                    done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
                    for job in done:
                        job.result()
                finally:
                    for job in jobs:
                        job.cancel()
                    await asyncio.gather(*jobs, return_exceptions=True)
                logger.info("the phone stopped sending sound; asking for it again")
                await self._stop_audio(sound)
                stream.audio = None
            await asyncio.sleep(_AUDIO_RETRY_SECONDS)
            stream.audio = await self._start_audio(stream.session_id or uuid.uuid4())

    async def _keep_audio_alive(self, sound: _AudioStream) -> None:
        """A receiver report every second, even in silence, or the phone ends the sound after 20 s."""
        while True:
            await asyncio.sleep(1.0)
            if sound.destination is not None:
                report = rtp.receiver_report(sound.local_ssrc, sound.remote_ssrc, sound.highest_seq)
                with contextlib.suppress(OSError):
                    await sound.transport.sendto(report, *sound.destination)

    def _ensure_player(self) -> Optional[WindowsPlayer]:
        if self._player is None and not self._player_failed:
            try:
                self._player = WindowsPlayer()
            except AudioUnavailable as exc:
                self._player_failed = True
                self.events.notice(str(exc))
        return self._player

    async def set_audio(self, enabled: bool) -> None:
        self._audio_enabled = enabled
        if not enabled and self._player is not None:
            self._player.clear()

    async def set_sound_tap(self, enabled: bool) -> None:
        self._sound_tap = enabled

    def _on_unit(self, data: bytes, is_key: bool) -> None:
        perf.count("frames_in")
        perf.media_time(self._receiver.timestamp)
        if is_key:
            self._keyframe_wanted = None
        self.events.access_unit(data, is_key)

    def _on_loss(self) -> None:
        self.request_keyframe()

    def request_keyframe(self) -> None:
        now = time.monotonic()
        stream = self._stream
        if stream is None:
            return
        if self._keyframe_wanted is None:
            self._keyframe_wanted = now  # the stream is restarted if none comes (see watch)
        # The encoder stutters if asked too often.
        if stream.destination is None or now - self._last_keyframe_request < 0.5:
            return
        self._last_keyframe_request = now
        self._fir_sequence += 1
        packet = rtp.full_intra_request(stream.local_ssrc, stream.remote_ssrc, self._fir_sequence)
        packet += rtp.picture_loss(stream.local_ssrc, stream.remote_ssrc)

        async def send() -> None:
            with contextlib.suppress(OSError):
                await stream.transport.sendto(packet, *stream.destination)

        self._background(send())

    def _background(self, coroutine: Any) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks = getattr(self, "_tasks", set())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @property
    def stats(self) -> rtp.RtpStats:
        return self._receiver.stats

    # ---- display ----------------------------------------------------------------------------

    async def _resolve_display(self) -> None:
        try:
            async with DeviceInfoService(self._rsd) as info:
                self._display = select_display(await info.get_display_info())
        except Exception:
            logger.debug("display info unavailable", exc_info=True)
            self._display = {"displayId": 1}
        self.events.rotation(display_rotation(self._display))

    async def _display_loop(self) -> None:
        while True:
            try:
                async with DeviceInfoService(self._rsd) as info:
                    async for update in info.display_info_updates():
                        before = self._display.get("displayId"), self._display.get("uniqueId")
                        self._display = select_display(update)
                        self.events.rotation(display_rotation(self._display))
                        if (self._display.get("displayId"), self._display.get("uniqueId")) != before:
                            self._restart_stream.set()  # folded or unfolded
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("display updates interrupted", exc_info=True)
            await asyncio.sleep(2.0)

    async def rotate(self, clockwise: bool) -> None:
        if not self._can_stream:
            raise NotSupported("Rotating needs iOS 27.")
        async with OrientationService(self._rsd) as service:
            await service.rotate(ROTATE_RIGHT if clockwise else ROTATE_LEFT)

    # ---- exact captures ---------------------------------------------------------------------

    async def capture(self) -> bytes:
        async with self._capture_lock:
            if self._rsd is None:
                raise NotSupported("Not connected.")
            display = None if self._display.get("primary", True) else self._display.get("uniqueId")
            return await capture_once(self._rsd, display)

    # ---- input ------------------------------------------------------------------------------

    async def touch(self, contacts: Sequence[Contact]) -> None:
        if not self._can_stream:
            raise NotSupported("Touch needs iOS 27.")
        report = [
            TouchscreenContact(c.identity, round(c.x * 65535), round(c.y * 65535), c.touching) for c in contacts
        ]
        # Collapse moves that have not been sent yet, or a slow moment would play back as lag. A
        # finger going down or up is never collapsed.
        key = tuple((c.identity, c.touching) for c in report)
        pending = self._pending_move
        if pending is not None and pending[0] == key and all(c.touching for c in report):
            pending[1] = report
            perf.count("touch_merged")
            return
        entry = [key, report, time.monotonic()]
        self._pending_move = entry
        self._input.put_nowait(("touch", entry))

    async def keys(self, usages: Sequence[int]) -> None:
        if not self._can_stream:
            raise NotSupported("Typing needs iOS 27.")
        self._pending_move = None
        self._input.put_nowait(("keys", tuple(usages)))

    async def button(self, button: Button) -> None:
        self._pending_move = None
        self._input.put_nowait(("button", button))

    async def _input_loop(self) -> None:
        """One consumer, so input reaches the phone in the order it happened."""
        touch: Optional[UniversalHIDServiceService] = None
        touch_id = 0
        keyboard: Optional[UniversalHIDServiceService] = None
        keyboard_id = 0
        buttons: Optional[IndigoHIDService] = None
        owner: Optional[_Stream] = None

        async def close(service: Any) -> None:
            if service is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(service.close(), 2)

        while not self._input.empty():  # anything left over belongs to a previous connection
            self._input.get_nowait()
        self._pending_move = None
        try:
            while True:
                try:
                    timeout = _KEYBOARD_IDLE_CLOSE if keyboard is not None else None
                    kind, value = await asyncio.wait_for(self._input.get(), timeout)
                except asyncio.TimeoutError:
                    await close(keyboard)
                    keyboard = None
                    continue
                if self._pending_move is value:
                    self._pending_move = None
                try:
                    if self._can_stream:
                        stream = self._stream
                        if stream is None:
                            continue  # nothing would receive it
                        if stream is not owner:
                            # A new stream republishes the touch surfaces; old handles go nowhere.
                            await close(touch)
                            await close(keyboard)
                            touch = keyboard = None
                            owner = stream
                            settle = _TOUCH_SETTLE - (time.monotonic() - stream.started)
                            if settle > 0:
                                await asyncio.sleep(settle)
                    if kind == "touch":
                        if touch is None:
                            touch = UniversalHIDServiceService(self._rsd)
                            await asyncio.wait_for(touch.connect(), 5)
                            touch_id = await touch.touchscreen_service_id(self._display.get("uniqueId"))
                        sent = time.monotonic()
                        await asyncio.wait_for(touch.send_multitouch(value[1], touch_id), 3)
                        perf.sample("touch_wait_ms", (sent - value[2]) * 1000)
                        perf.sample("touch_send_ms", (time.monotonic() - sent) * 1000)
                    elif kind == "keys":
                        if keyboard is None:
                            if not value:
                                continue
                            keyboard = UniversalHIDServiceService(self._rsd)
                            await asyncio.wait_for(keyboard.connect(), 5)
                            keyboard_id = await keyboard.create_keyboard_service(
                                product="Handstream keyboard", manufacturer="Handstream"
                            )
                        await asyncio.wait_for(keyboard.send_keyboard(keyboard_id, value), 3)
                        await asyncio.sleep(_KEY_GAP)
                    elif kind == "button":
                        if buttons is None:
                            buttons = IndigoHIDService(self._rsd)
                            await asyncio.wait_for(buttons.connect(), 5)
                        page, usage, hold = _BUTTONS[value]
                        await buttons.send_button(page, usage, HID_BUTTON_STATE_DOWN)
                        await asyncio.sleep(hold)
                        await buttons.send_button(page, usage, HID_BUTTON_STATE_UP)
                        await asyncio.sleep(_BUTTON_GAP)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Never log the value: it may be keystrokes.
                    logger.warning("sending %s input failed", kind, exc_info=True)
                    if kind == "touch":
                        await close(touch)
                        touch = None
                    elif kind == "keys":
                        await close(keyboard)
                        keyboard = None
                    else:
                        await close(buttons)
                        buttons = None
        finally:
            for service in (touch, keyboard, buttons):
                await close(service)

    # ---- clipboard and power ----------------------------------------------------------------

    async def _clipboard_loop(self) -> None:
        def changed(content: PasteboardContent) -> None:
            self.events.clipboard(ClipboardContent(content.text, content.image))

        monitor = PasteboardMonitor(self._rsd, changed)
        await monitor.start()
        self._monitor = monitor
        try:
            await asyncio.Event().wait()
        finally:
            self._monitor = None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(monitor.stop(), 3)

    async def set_clipboard(self, content: ClipboardContent) -> None:
        monitor = self._monitor
        if monitor is None:
            raise NotSupported("Not connected.")
        if content.image is not None:
            await monitor.set_image(content.image)
        elif content.text is not None:
            await monitor.set_text(content.text)

    async def _keep_awake_loop(self) -> None:
        """Hold off auto-lock while mirroring; it lapses by itself if this app goes away."""
        while True:
            try:
                async with PowerAssertionService(self._rsd) as service:
                    async with service.create_power_assertion(
                        "PreventUserIdleSystemSleep", "Handstream", 180, "Mirroring to a PC"
                    ):
                        pass
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("keep-awake not renewed", exc_info=True)
            await asyncio.sleep(90)

    # ---- battery ----------------------------------------------------------------------------------

    async def set_battery_reports(self, enabled: bool) -> None:
        self._battery_reports = enabled
        self._battery_sent = _NOT_SENT  # turned on again: say it again
        self._battery_wanted.set()

    async def _battery_loop(self) -> None:
        """While asked for: the battery now, then each minute, told only when it changed."""
        self._battery_sent = _NOT_SENT  # a new connection: say it again
        while True:
            if self._battery_reports:
                level = await self._read_battery()
                if level != self._battery_sent:
                    self._battery_sent = level
                    self.events.battery(level)
            self._battery_wanted.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._battery_wanted.wait(), _BATTERY_SECONDS)

    async def _read_battery(self) -> Optional[BatteryLevel]:
        try:
            async with DiagnosticsService(self._rsd) as service:
                info = await asyncio.wait_for(service.get_battery_info(), 10)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("battery not read", exc_info=True)
            return None
        if info is None or info.level is None:
            return None
        return BatteryLevel(max(0, min(100, int(info.level))), bool(info.is_charging))


@dataclass
class IPhoneCapture(PhoneBackend):
    """Exact captures only, over a USB connection of its own, in a process of its own.

    A capture is several megabytes, and moving it through the connection's network stack (pure
    Python) delays the video packets queued behind it by up to 400 ms. With its own process and
    connection, the video is not held up at all (measured on an iPhone 17 Pro Max). Pairing and
    setup are left to the main connection: this one waits until the phone is ready.
    """

    _rsd: Any = None

    wireless: bool = False

    async def set_wireless(self, enabled: bool) -> None:
        self.wireless = enabled

    async def run(self) -> None:
        while True:
            try:
                device = await usbmux.select_device(connection_type="USB")
                records = wireless_records() if self.wireless and device is None else []
                if device is not None or records:
                    tunnel = await (open_tunnel(device.serial) if device is not None else open_wireless_tunnel(records[0]))
                    try:
                        rsd = tunnel.rsd
                        rsd.get_service_port(ScreenCaptureService.SERVICE_NAME)  # set up yet?
                        self._rsd = rsd
                        logger.info("exact captures have a connection of their own")
                        while tunnel.rsd is not None:
                            await asyncio.sleep(0.5)
                    finally:
                        self._rsd = None
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(tunnel.aclose(), 4)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("capture connection not ready: %s: %s", type(exc).__name__, exc)
            await asyncio.sleep(2.0)

    async def capture(self) -> bytes:
        if self._rsd is None:
            raise NotSupported("")
        return await capture_once(self._rsd)

    async def capture_prepared(self, video_thumb: Any, portrait: bool, rotation: int) -> tuple[bytes, bytes, int, int]:
        from ..core import exact

        png = await self.capture()
        began = time.monotonic()
        rgba = await asyncio.get_running_loop().run_in_executor(None, exact.prepare, png, video_thumb, portrait, rotation)
        perf.sample("capture_prepare_ms", (time.monotonic() - began) * 1000)
        if rgba is None:
            raise ValueError("the phone sent a capture that could not be decoded")
        return png, rgba.tobytes(), rgba.shape[1], rgba.shape[0]

    def request_keyframe(self) -> None:
        pass

    async def touch(self, contacts: Sequence[Contact]) -> None:
        raise NotSupported("")

    async def keys(self, usages: Sequence[int]) -> None:
        raise NotSupported("")

    async def button(self, button: Button) -> None:
        raise NotSupported("")

    async def rotate(self, clockwise: bool) -> None:
        raise NotSupported("")

    async def set_clipboard(self, content: ClipboardContent) -> None:
        raise NotSupported("")
