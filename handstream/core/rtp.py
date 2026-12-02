"""RTP/HEVC (RFC 3550 + RFC 7798): datagrams in, complete Annex-B access units out.

A damaged access unit is dropped whole and the stream is held until the next keyframe. Decoders
conceal missing references by guessing, which shows up as smearing that never goes away, so a brief
freeze is the better trade.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Callable, Optional

NAL_AP = 48
NAL_FU = 49
NAL_VPS, NAL_SPS, NAL_PPS = 32, 33, 34
_KEY_NALS = (19, 20, 21)  # IDR_W_RADL, IDR_N_LP, CRA
_START_CODE = b"\x00\x00\x00\x01"

# Apple's screen encoder appends this constant to each slice. It is not HEVC, so drop it.
_APPLE_TRAILER = bytes.fromhex("04f00ac0000003000004ec0ab003")

_MAX_AU_BYTES = 16 * 1024 * 1024  # a malformed stream must not grow without bound
_REORDER_LIMIT = 16


def nal_type(nal: bytes) -> int:
    return (nal[0] >> 1) & 0x3F


@dataclass
class RtpStats:
    packets: int = 0
    bytes: int = 0
    lost: int = 0
    units: int = 0
    dropped_units: int = 0


class HevcReceiver:
    def __init__(
        self,
        on_access_unit: Callable[[bytes, bool], None],
        on_need_keyframe: Callable[[], None],
    ) -> None:
        self._on_access_unit = on_access_unit
        self._on_need_keyframe = on_need_keyframe
        # After a loss, hold the picture until the next keyframe (when one can be asked for), or carry
        # on with the next whole frame and let the decoder conceal the damage (when it cannot).
        self.hold_for_keyframe = True
        self.stats = RtpStats()
        self.reset()

    def reset(self) -> None:
        self._next_seq: Optional[int] = None
        self._pending: dict[int, bytes] = {}
        self._fragment = bytearray()
        self._nals: list[bytes] = []
        self._au_bytes = 0
        self._corrupt = False
        self._waiting_for_key = True
        self.timestamp = 0  # RTP timestamp of the newest packet
        self.highest_seq = 0  # extended (cycles << 16 | seq), for receiver reports
        self.sender_ssrc = 0

    @property
    def waiting_for_key(self) -> bool:
        return self._waiting_for_key

    def feed(self, packet: bytes) -> None:
        if len(packet) < 12 or packet[0] >> 6 != 2:
            return
        if 64 <= packet[1] & 0x7F <= 95:  # RTCP sharing the socket
            return
        self.stats.packets += 1
        self.stats.bytes += len(packet)
        seq = int.from_bytes(packet[2:4], "big")
        self.timestamp = int.from_bytes(packet[4:8], "big")
        self.sender_ssrc = int.from_bytes(packet[8:12], "big")
        self._track_highest(seq)

        if self._next_seq is None:
            self._next_seq = seq
        ahead = (seq - self._next_seq) & 0xFFFF
        if ahead >= 0x8000:
            return  # duplicate, or too late to matter
        self._pending[seq] = packet
        self._drain()
        if len(self._pending) > _REORDER_LIMIT:  # the gap is not going to fill
            nearest = min(self._pending, key=lambda s: (s - self._next_seq) & 0xFFFF)
            self.stats.lost += (nearest - self._next_seq) & 0xFFFF
            self._mark_gap()
            self._next_seq = nearest
            self._drain()

    def _track_highest(self, seq: int) -> None:
        cycles = self.highest_seq >> 16
        last = self.highest_seq & 0xFFFF
        if seq < last and last - seq > 0x8000:
            cycles = (cycles + 1) & 0xFFFF
        extended = (cycles << 16) | seq
        if self.stats.packets <= 1 or (extended - self.highest_seq) & 0xFFFFFFFF < 0x80000000:
            self.highest_seq = extended

    def _drain(self) -> None:
        while self._next_seq in self._pending:
            packet = self._pending.pop(self._next_seq)
            self._next_seq = (self._next_seq + 1) & 0xFFFF
            self._accept(packet)

    def _mark_gap(self) -> None:
        self._fragment.clear()
        self._corrupt = True

    def _accept(self, packet: bytes) -> None:
        header = 12 + (packet[0] & 0x0F) * 4
        if packet[0] & 0x10:
            if len(packet) < header + 4:
                return
            header += 4 + int.from_bytes(packet[header + 2 : header + 4], "big") * 4
        end = len(packet)
        if packet[0] & 0x20 and end > header:  # padding
            end -= packet[-1]
        payload = packet[header:end]
        if len(payload) >= 2:
            self._depacketize(payload)
        if packet[1] & 0x80:
            self._finish_unit()

    def _depacketize(self, payload: bytes) -> None:
        kind = nal_type(payload)
        if kind == NAL_AP:
            i = 2
            while i + 2 <= len(payload):
                size = int.from_bytes(payload[i : i + 2], "big")
                i += 2
                if size < 2 or i + size > len(payload):
                    self._corrupt = True
                    return
                self._add(payload[i : i + size])
                i += size
        elif kind == NAL_FU:
            if len(payload) < 4:
                self._corrupt = True
                return
            fu = payload[2]
            if fu & 0x80:
                self._fragment[:] = bytes([(payload[0] & 0x81) | ((fu & 0x3F) << 1), payload[1]])
            elif not self._fragment:
                self._corrupt = True  # joined in the middle
                return
            self._fragment += payload[3:]
            if len(self._fragment) > _MAX_AU_BYTES:
                self._mark_gap()
                return
            if fu & 0x40:
                self._add(bytes(self._fragment))
                self._fragment.clear()
        else:
            self._add(payload)

    def _add(self, nal: bytes) -> None:
        if nal.endswith(_APPLE_TRAILER):
            nal = nal[: -len(_APPLE_TRAILER)]
        self._au_bytes += len(nal)
        if len(nal) < 2 or self._au_bytes > _MAX_AU_BYTES:
            self._corrupt = True
            return
        self._nals.append(nal)

    def _finish_unit(self) -> None:
        nals, self._nals = self._nals, []
        corrupt, self._corrupt = self._corrupt or bool(self._fragment), False
        self._fragment.clear()
        self._au_bytes = 0
        if corrupt:
            self.stats.dropped_units += 1
            if self.hold_for_keyframe:
                self._waiting_for_key = True
            self._on_need_keyframe()
            return
        if not nals:
            return
        is_key = self._is_key(nals)
        if self._waiting_for_key and not is_key:
            self.stats.dropped_units += 1
            return
        self._waiting_for_key = False
        self.stats.units += 1
        self._on_access_unit(b"".join(_START_CODE + n for n in nals), is_key)

    def _is_key(self, nals: list[bytes]) -> bool:
        return any(nal_type(n) in _KEY_NALS for n in nals)


# ---- H.264 (RFC 6184), which AirPlay often sends instead -------------------------------------

H264_STAP_A, H264_FU_A = 24, 28
_H264_IDR, _H264_SPS = 5, 7


def h264_type(nal: bytes) -> int:
    return nal[0] & 0x1F


class H264Receiver(HevcReceiver):
    """The same reassembly and loss handling, with H.264's packet formats."""

    def _depacketize(self, payload: bytes) -> None:
        kind = h264_type(payload)
        if kind == H264_STAP_A:
            i = 1
            while i + 2 <= len(payload):
                size = int.from_bytes(payload[i : i + 2], "big")
                i += 2
                if size < 1 or i + size > len(payload):
                    self._corrupt = True
                    return
                self._add(payload[i : i + size])
                i += size
        elif kind == H264_FU_A:
            if len(payload) < 3:
                self._corrupt = True
                return
            fu = payload[1]
            if fu & 0x80:
                self._fragment[:] = bytes([(payload[0] & 0xE0) | (fu & 0x1F)])
            elif not self._fragment:
                self._corrupt = True
                return
            self._fragment += payload[2:]
            if len(self._fragment) > _MAX_AU_BYTES:
                self._mark_gap()
                return
            if fu & 0x40:
                self._add(bytes(self._fragment))
                self._fragment.clear()
        elif 1 <= kind <= 23:
            self._add(payload)

    def _add(self, nal: bytes) -> None:  # no Apple trailer on this path
        self._au_bytes += len(nal)
        if len(nal) < 1 or self._au_bytes > _MAX_AU_BYTES:
            self._corrupt = True
            return
        self._nals.append(nal)

    def _is_key(self, nals: list[bytes]) -> bool:
        return any(h264_type(n) in (_H264_IDR, _H264_SPS) for n in nals)


def detect_codec(payload: bytes) -> Optional[str]:
    """"h264" or "hevc" once a packet starts a sequence (parameter sets), else None.

    Their NAL headers differ: an H.264 SPS starts 0x67 (or 0x27/0x47), which as HEVC would be an
    invalid header; an HEVC VPS/SPS starts 0x40 0x01 / 0x42 0x01.
    """
    if len(payload) < 3:
        return None
    first = payload[0]
    if first & 0x80:
        return None  # the forbidden bit
    if first & 0x1F == _H264_SPS:
        return "h264"
    if first & 0x1F == H264_STAP_A and len(payload) > 3 and payload[3] & 0x1F == _H264_SPS:
        return "h264"
    if first & 0x1F == H264_FU_A and payload[1] & 0x80 and payload[1] & 0x1F == _H264_SPS:
        return "h264"
    if first & 0x01 == 0 and payload[1] & 0x07:  # an HEVC header: layer 0, temporal id + 1 > 0
        kind = nal_type(payload)
        if kind in (NAL_VPS, NAL_SPS):
            return "hevc"
        if kind == NAL_AP and len(payload) > 5 and nal_type(payload[4:]) in (NAL_VPS, NAL_SPS):
            return "hevc"
    return None


# ---- RTCP ------------------------------------------------------------------------------------


def receiver_report(local_ssrc: int, remote_ssrc: int, highest_seq: int) -> bytes:
    """Compound RR + SDES. Apple's encoder stops after ~20 s without one."""
    rr = struct.pack(
        "!BBHIIIIIII", 0x81, 201, 7, local_ssrc, remote_ssrc, 0, highest_seq & 0xFFFFFFFF, 0, 0, 0
    )
    sdes = struct.pack("!BBHIBBBB", 0x81, 202, 2, local_ssrc, 1, 0, 0, 0)
    return rr + sdes


def full_intra_request(local_ssrc: int, remote_ssrc: int, sequence: int) -> bytes:
    """RFC 5104 FIR. Apple's encoder answers this one; it ignores picture loss indications."""
    return struct.pack("!BBHIIIB3x", 0x84, 206, 4, local_ssrc, 0, remote_ssrc, sequence & 0xFF)


def picture_loss(local_ssrc: int, remote_ssrc: int) -> bytes:
    """Asks the encoder for a keyframe."""
    return struct.pack("!BBHII", 0x81, 206, 2, local_ssrc, remote_ssrc)
