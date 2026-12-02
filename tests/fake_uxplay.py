"""Stands in for uxplay.exe in tests: real H.264 video and L16 sound as RTP, the way UxPlay forwards them.

Usage: fake_uxplay.py <video port> <audio port> <seconds> [exit code] [pause at frame] [pause seconds] [drop at frame]
                      [linger seconds]

A pause is a still screen: no pictures, only the parameter sets UxPlay repeats every second. A drop
loses one packet, as a full buffer would. Lingering is the receiver running on after the phone has gone.
"""

import socket
import sys
import time
from fractions import Fraction

import av
import numpy as np


def packets(nals: list[bytes], seq: int, timestamp: int, mtu: int = 1000) -> tuple[list[bytes], int]:
    out = []
    payloads = []
    for nal in nals:
        if len(nal) <= mtu:
            payloads.append(nal)
            continue
        kind, body = nal[0] & 0x1F, nal[1:]
        parts = [body[i : i + mtu] for i in range(0, len(body), mtu)]
        for i, part in enumerate(parts):
            flags = (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0) | kind
            payloads.append(bytes([(nal[0] & 0xE0) | 28, flags]) + part)
    for i, payload in enumerate(payloads):
        marker = 0x80 if i == len(payloads) - 1 else 0
        out.append(bytes([0x80, marker | 96]) + seq.to_bytes(2, "big") + timestamp.to_bytes(4, "big")
                   + (0xA1A1).to_bytes(4, "big") + payload)
        seq = (seq + 1) & 0xFFFF
    return out, seq


def main() -> None:
    video_port, audio_port, seconds = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
    exit_code = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    pause_at = int(sys.argv[5]) if len(sys.argv) > 5 else -1
    pause_seconds = float(sys.argv[6]) if len(sys.argv) > 6 else 0.0
    drop_at = int(sys.argv[7]) if len(sys.argv) > 7 else -1
    linger = float(sys.argv[8]) if len(sys.argv) > 8 else 0.0
    parameter_sets: list[bytes] = []
    print("UxPlay 1.74 (stand-in)", flush=True)
    print("raop_rtp_mirror starting mirroring", flush=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 320, 240, "yuv420p"
    encoder.time_base = Fraction(1, 30)
    encoder.options = {"preset": "ultrafast", "tune": "zerolatency", "x264-params": "repeat-headers=1"}
    seq, audio_seq, start, index = 0, 0, time.monotonic(), 0
    while time.monotonic() - start < seconds:
        if index == pause_at:
            print("Connection closed on socket 99", flush=True)  # another socket; mirroring goes on
            until = time.monotonic() + pause_seconds
            while time.monotonic() < until:
                sent, seq = packets(parameter_sets, seq, index * 3000)
                for p in sent:
                    sock.sendto(p, ("127.0.0.1", video_port))
                time.sleep(0.5)
        image = np.full((240, 320, 3), (index * 7) % 255, np.uint8)
        frame = av.VideoFrame.from_ndarray(image, format="rgb24").reformat(format="yuv420p")
        frame.pts = index
        for unit in encoder.encode(frame):
            data = bytes(unit).replace(b"\x00\x00\x00\x01", b"\x00\x00\x01")
            nals = [n.rstrip(b"\x00") for n in data.split(b"\x00\x00\x01") if n]
            parameter_sets = parameter_sets or [n for n in nals if n[0] & 0x1F in (7, 8)]
            sent, seq = packets(nals, seq, index * 3000, mtu=300)
            if index == drop_at and len(sent) > 1:
                del sent[len(sent) // 2]
            for p in sent:
                sock.sendto(p, ("127.0.0.1", video_port))
        # 1/30 s of a 441 Hz tone, big-endian like rtpL16pay
        t = (np.arange(1470) + index * 1470) / 44100
        tone = (np.sin(2 * np.pi * 441 * t) * 8000).astype(">i2")
        stereo = np.repeat(tone, 2).tobytes()
        sock.sendto(bytes([0x80, 96]) + audio_seq.to_bytes(2, "big") + bytes(8) + stereo, ("127.0.0.1", audio_port))
        audio_seq = (audio_seq + 1) & 0xFFFF
        index += 1
        time.sleep(1 / 30)
    print("connection closed", flush=True)
    time.sleep(linger)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
