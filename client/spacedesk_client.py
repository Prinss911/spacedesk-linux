#!/usr/bin/env python3
"""spacedesk client prototype for Linux Mint (unofficial, clean-room).

spacedesk CLIENT prototype: renders the Windows master's desktop via
GStreamer (and, optionally, plays its audio -- see the AUDIO SPEAKER section
below). The protocol layer is pure stdlib (socket/struct/hashlib/uuid) and
runs on any OS, so it is unit-testable on Windows too (see tests/).

Wire format (reverse engineered; ground truth:
re/reference/spacedesk_protocol_echoscreen.py, tested vs server 2.2.15):

  * Frame = 128-byte little-endian header + payload.
    Header: int32 packet_type @0, int32 payload_size @4, rest zero.
  * Packet types: CONNECTION_START=0, PING=1, VIDEO_DATA=2, VIDEO_DATA_ACK=7,
    DISCONNECT=8.
  * Client CONNECTION_START = 128B header + 334B UTF-16LE identification
    payload (total 462 bytes). Header fields:
      @8..32   constants 4, 8, 0, 1, 3, 2 (copied from real client captures)
      @32      quality 0-100
      @36      uint16 compression type, 4 = H.264
      @38      uint16 1
      @44      uint16 framerate
      @46      uint16 4
      @48      1 (operating system? 1 = Windows client)
      @52      width
      @88      height
      @124     license type (0 = free)
    Payload: UTF-16LE "{MD5(hostname) formatted as UUID} {hostname}",
    zero padded to 334 bytes.
  * Server CONNECTION_START: same shape, payload 334B UTF-16LE
    "{MD5(hostname) UUID} {hostname}". NOT sent by server 2.2.34 anymore
    (see below) -- still parsed gracefully for older (<=2.2.15) servers.
  * Server PING -> client answers PONG (type 1, value 2 at header offset 12).
  * Every VIDEO_DATA frame must be answered with a 128B VIDEO_DATA_ACK
    (type 7) -- flow control is ACK-per-frame.
  * DISCONNECT (type 8) ends the session either way.

  CONFIRMED server 2.2.34 handshake (live test, differs from 2.2.15 /
  echoscreen -- the server does NOT send its own CONNECTION_START):
      1. server sends CursorPosition (type=4; empty in our captures)
      2. server sends Visibility (type=3; visible flag @8 -- 0 then 1
         observed live, may repeat); both tolerated and logged
      3. server sends PING (type=1, empty) -> client PONG is accepted
      4. VIDEO_DATA (type=2) frames start flowing immediately; every frame
         must be answered with VIDEO_DATA_ACK or the server closes the
         connection after ~5 s.

  Full packet type enum (from spacedesk.min.js RE, both dumps agree --
  re/report/input_protocol.md): 0=Identification 1=Ping 2=FrameBuffer(=
  VIDEO_DATA) 3=Visibility 4=CursorPosition 5=CursorBitmap 6=PowerSuspend
  7=FlowControlAck(= VIDEO_DATA_ACK) 8=Disconnect 9=Rotation 10=Mouse
  11=Keyboard 12=Touch.

  INPUT (client -> server, 128B headers, no payload):
      Mouse (10):    X@8/Y@12 = relative deltas (i32); BUTTON_DATA@16 =
        wheel delta (~120/notch); BUTTON_FLAGS@20 = MouseEvents bitmask
        (Move=1, LeftDown=2, LeftUp=4, RightDown=8, RightUp=16, MiddleDown=32,
        MiddleUp=64, XDown=128, XUp=256, Wheel=2048, HWheel=4096); FLAGS@24=0.
      Keyboard (11): VKEYCODE@8 = SCANCODE@12 = Windows-VK-like code (i32);
        FLAGS@16 = ScanCode(0x8) | KeyUp(0x2); TIME@20 = 0.

  AUDIO SPEAKER (server -> client; re/report/audio_protocol.md ROUND 2):
      A SECOND TCP connection to the same port. The client sends the normal
      462B IDENTIFICATION with clientType (header offset 16) = 3 (SPEAKER;
      0 = display family). Validation accepted by the server: payload size
      exactly 334, proto 4.7|4.8, clientType < 4, osType < 5, compression
      {0,3} unless the flag byte @38 bit0 = 1 (our CS satisfies all).
      The server sends NO handshake for speakers: type-14 packets start
      flowing directly. Type-14 header: CountBytesBuffer@4 = payload size,
      CountChannels@8, CountSamplesPerSec@12, CountBitsPerSample@16
      (u32 @20 mirrors @4 -- ignore). Payload = raw interleaved PCM, signed
      LE (16-bit per the master driver). There is NO rate negotiation: the
      format in EVERY header is authoritative and may change mid-stream.
      Inbound types accepted on a speaker connection: {1,6,7,9..13} -- the
      client only ever sends PING-triggered PONGs; stop() closes the socket
      without a DISCONNECT (type 8 is NOT accepted from speakers).

  A GTK3 GUI (control panel + fullscreen VIEW-ONLY viewer: this device is a
  second monitor, so NO mouse or keyboard is ever sent to the master) is the
  default when no --host is given and a display exists;
  every Gtk usage is guarded, so the module imports headless (and on Windows).

  Smoothness / input notes (HD+ @ 60 fps):
    - Video sink (GUI): gtkglsink (GPU) via glsinkbin by default for
      avdec_h264, gtksink for a --decoder VA decoder; a failed GL session
      retries with gtksink and the failed decoder+sink pair is remembered in
      prefs.json (failed_pairs). --sink forces gl/gtk.
      Needs: sudo apt install gstreamer1.0-gl gstreamer1.0-gtk3
    - Decoder: avdec_h264 (CPU) by default; hardware VA is opt-in via
      --decoder vah264dec|vaapih264dec (auto sink pairs a VA decoder with
      gtksink -- GL+VA breaks on some Intel GPUs; measured slower end-to-end
      than CPU decode on GeminiLake, 2026-11-05 A/B).
    - Flow control: --ack-mode late (default) ACKs after the decoder took the
      frame (bounded queue, server paces itself); early = old behavior.
    - View-only: nothing is forwarded to the master (the primary PC keeps its
      own mouse and keyboard). Esc stops the viewer. Moving the mouse reveals
      the Stats/Audio/Stop row and the cursor for a few seconds; both hide
      again when idle.
    - A failed pairing (decoder+sink) is remembered per combination;
      --reset-fallbacks clears it (and the legacy video_sink/decoder keys).
    - "Stats for nerds" overlay (top-left of the viewer, monospace, CRD
      style): live fps/Mbps/decoder/gap latency/audio/session counters,
      toggled with the Stats checkbox and remembered as the "stats_overlay"
      prefs.json key.

The reference implementation was verified against server 2.2.15; our target is
2.2.34, where offsets may shift. Run with --debug to hexdump every packet
sent/received so the offsets can be verified live.
"""

import argparse
import collections
import enum
import json
import hashlib
import logging
import os
import re
import select
import socket
import struct
import sys
import threading
import time
import uuid

log = logging.getLogger("spacedesk")

DEFAULT_PORT = 28252
HEADER_SIZE = 128
CONNECTION_START_PAYLOAD_SIZE = 334  # identification string, zero padded
CLIENT_PACKET_PAYLOAD_SIZE = 334  # total client CONNECTION_START = 462 bytes
__version__ = "0.4.11"  # keep in sync with the .deb control Version
DEFAULT_FPS = 30
CONNECT_TIMEOUT = 5.0  # TCP connect timeout
IDLE_TIMEOUT = 10.0  # seconds without any packet before we give up
DISCOVER_DURATION = 5.0  # seconds to listen for UDP discovery replies
MAX_PAYLOAD = 32 * 1024 * 1024  # 32 MiB sanity cap against corrupt/hostile headers

# Compression type in the NATIVE CS layout (compression @36). Live-verified
# against server 2.2.34: 4 = H.264. The WEB viewer enum differs (H264=1,
# JPEG=3, MJPEGD2=4 there, written @24) -- see re/report/input_protocol.md Q3.
COMPRESSION_H264 = 4
COMPRESSION_JPEG = 3
# Set to True only after a live probe proved the native server accepts @36=3
# and returns MJPEG (JPEG SOI 0xFFD8) frames; the GUI exposes MJPEG if so.
# VERIFIED live on 2026-11-01 vs server 2.2.34 (127.0.0.1): CS with @36=3 was
# accepted and VIDEO_DATA payloads began with ff d8 ff e0 (JFIF) -- capture:
# re/captures/mjpeg_probe.log + mjpeg_probe.raw.
MJPEG_VERIFIED = True

# IDENTIFICATION clientType (audio_protocol.md ROUND 2: u32 @16, < 4).
# Live cross-check: our display connection sends 0 and gets VIDEO_DATA;
# 3 routes the connection to the "(Speaker)" comm service.
CLIENT_TYPE_DISPLAY = 0
CLIENT_TYPE_SPEAKER = 3
# No packets for this long on the audio connection -> assume it died and
# reconnect. None/0 = never (RECOMMENDED): silence on the master is a LEGAL
# state that sends NO type-14 packets at all (RE round 3: empty cyclic buffer
# -> no traffic while the connection stays open), so an idle timer causes a
# reconnect storm every N seconds while the PC plays nothing -- seen live as
# "connection lost" notification spam on the server plus audio plug/unplug
# churn. Real deaths (server close / TCP error) are still detected via recv.
AUDIO_IDLE_TIMEOUT = None
# Audio reconnects back off progressively: base * 2**(n-1), capped here, so a
# dead server is not re-dialed every base interval forever. A session that
# actually delivered audio resets the ladder back to the base.
AUDIO_RECONNECT_MAX = 30.0


class PacketType(enum.IntEnum):
    CONNECTION_START = 0
    PING = 1
    VIDEO_DATA = 2
    VISIBILITY = 3
    CURSOR_POSITION = 4
    VIDEO_DATA_ACK = 7
    DISCONNECT = 8
    MOUSE = 10
    KEYBOARD = 11
    AUDIO_DATA = 14


# Human names for every type in the wire enum (spec + RE evidence).
_PACKET_TYPE_NAMES = {
    0: "Identification", 1: "Ping", 2: "FrameBuffer/VIDEO_DATA",
    3: "Visibility", 4: "CursorPosition", 5: "CursorBitmap", 6: "PowerSuspend",
    7: "FlowControlAck/VIDEO_DATA_ACK", 8: "Disconnect", 9: "Rotation",
    10: "Mouse", 11: "Keyboard", 12: "Touch", 14: "AudioSpeaker",
}


def packet_type_name(ptype: int) -> str:
    try:
        return PacketType(ptype).name
    except ValueError:
        return _PACKET_TYPE_NAMES.get(ptype, "TYPE_%d" % ptype)


def apply_scale(width: int, height: int, scale_percent: int):
    """Requested CS resolution = base resolution x scale% (even-rounded)."""
    if scale_percent == 100:
        return width, height
    w = int(round(width * scale_percent / 100.0))
    h = int(round(height * scale_percent / 100.0))
    return max(2, w - (w % 2)), max(2, h - (h % 2))


# ---------------------------------------------------------------------------
# Packet builders / parsers (pure functions, no I/O)
# ---------------------------------------------------------------------------

def create_uuid_from_string(val: str) -> uuid.UUID:
    """MD5 of a string rendered as a UUID -- the spacedesk identification scheme."""
    return uuid.UUID(hex=hashlib.md5(val.encode("utf-8")).hexdigest())


def build_header(packet_type, payload_size: int = 0) -> bytes:
    """128-byte LE header: int32 type @0, int32 payload size @4."""
    header = bytearray(HEADER_SIZE)
    struct.pack_into("<ii", header, 0, int(packet_type), payload_size)
    return bytes(header)


def parse_header(data: bytes):
    """Return (packet_type, payload_size) from a 128-byte header."""
    if len(data) < 8:
        raise ValueError("data too short to contain a packet header (%d bytes)" % len(data))
    ptype, psize = struct.unpack_from("<ii", data, 0)
    return ptype, psize


def build_connection_start(width: int, height: int, quality: int,
                           framerate: int = DEFAULT_FPS, hostname: str = None,
                           license_type: int = 0,
                           compression: int = COMPRESSION_H264,
                           client_type: int = CLIENT_TYPE_DISPLAY) -> bytes:
    """Client CONNECTION_START packet: 128B header + 334B UTF-16LE payload = 462B.

    Field offsets (within the header, i.e. also within the full packet):
    proto major/minor @8/@12, clientType @16 (0 = display family, 3 = SPEAKER
    -- audio_protocol.md ROUND 2; the server routes the connection by it),
    osType @20, compression@24, quality@32, compression=4(H.264)@36,
    framerate@44, width@52, height@88, license@124 -- see module docstring.
    """
    if hostname is None:
        hostname = socket.gethostname()
    # Identification string must fit 334 bytes in UTF-16LE (167 chars).
    hostname = hostname[:CONNECTION_START_PAYLOAD_SIZE // 2 - 34]
    identification = "{%s} %s" % (create_uuid_from_string(hostname).hex, hostname)

    msg = bytearray(HEADER_SIZE)
    struct.pack_into("<ii", msg, 0, PacketType.CONNECTION_START,
                     CONNECTION_START_PAYLOAD_SIZE)
    # Constants copied from intercepted real-client packets (echoscreen):
    # proto major=4, minor=8, clientType, osType=1, compression=3, @28=2.
    # Server validation (0xeca34-0xecaf2): major=4, minor in {7,8},
    # clientType<4, osType<5, compression in {0,3} unless flag byte @38
    # bit0=1 (ours is 1, written below) -- so all of this passes as-is.
    struct.pack_into("<6i", msg, 8, 4, 8, client_type, 1, 3, 2)
    # DISCREPANCY (input_protocol.md Q3/Q4): the WEB viewer writes
    # compression@24 (H264=1/JPEG=3/MJPEGD2=4), clientType=WebBrowser@16,
    # resMode@48 (1=client-res/2=custom), customW@56, customH@92, quality
    # clamped >=1 and framerate i16@44 (0=auto). OUR NATIVE layout below
    # (compression@36=4, width@52, height@88) was LIVE-VERIFIED against
    # server 2.2.34 -- keep it as the default.
    struct.pack_into("<i", msg, 32, quality)          # quality 0-100
    struct.pack_into("<HH", msg, 36, compression, 1)  # compression type, then 1
    struct.pack_into("<i", msg, 40, 0)
    struct.pack_into("<HH", msg, 44, framerate, 4)    # framerate, then constant 4
    struct.pack_into("<i", msg, 48, 1)                # OS? 1 = Windows client
    struct.pack_into("<i", msg, 52, width)            # virtual display width
    struct.pack_into("<i", msg, 88, height)           # virtual display height
    struct.pack_into("<i", msg, 124, license_type)    # 0 = free license
    # keep 56..88 and 92..124 zero (multi-screen fields, unused)

    payload = bytearray(CONNECTION_START_PAYLOAD_SIZE)
    raw = identification.encode("utf-16-le")[:CONNECTION_START_PAYLOAD_SIZE]
    # truncate before the slice-assign: astral chars become 4B surrogate pairs in
    # UTF-16LE, so `raw` could otherwise GROW the bytearray and desync the packet
    payload[: len(raw)] = raw
    return bytes(msg) + bytes(payload)


def parse_connection_start_payload(payload: bytes) -> dict:
    """Parse the 334B UTF-16LE identification payload.

    Returns {"identification", "uuid", "hostname"}. Raises ValueError if the
    payload holds no printable identification string.
    """
    text = payload.decode("utf-16-le", errors="replace")
    text = text.split("\x00", 1)[0].strip()
    if not text:
        raise ValueError("empty identification string")
    uuid_part, _, host = text.partition(" ")
    return {
        "identification": text,
        "uuid": uuid_part.strip("{}").lower(),
        "hostname": host.strip(),
    }


def build_pong() -> bytes:
    """128B PONG: type 1, value 2 at header offset 12 (server PING carries 1)."""
    pong = bytearray(HEADER_SIZE)
    struct.pack_into("<i", pong, 0, PacketType.PING)
    struct.pack_into("<i", pong, 12, 2)
    return bytes(pong)


def build_video_data_ack(frame_header: bytes = None) -> bytes:
    """128B VIDEO_DATA_ACK: type 7, everything else zero, empty payload.

    With `frame_header` (the received VIDEO_DATA packet's 128B header), the
    u32 fields @8..28 are echoed back into the ACK instead of zeros -- that
    is an alternative ACK shape to try if server 2.2.34 rejects the zero ACK.
    """
    ack = bytearray(HEADER_SIZE)
    struct.pack_into("<i", ack, 0, PacketType.VIDEO_DATA_ACK)
    if frame_header is not None and len(frame_header) >= 28:
        ack[8:28] = frame_header[8:28]
    return bytes(ack)


def build_disconnect() -> bytes:
    """128B DISCONNECT: type 8, empty payload.

    The HTML5 viewer sends a 28-byte variant (headerKVMLength) -- our 128B
    version was live-accepted by server 2.2.34, so we keep 128B everywhere.
    """
    return build_header(PacketType.DISCONNECT, 0)


def parse_audio_header(header: bytes):
    """Audio (type-14) header -> (channels, samples_per_sec, bits, nbytes).

    Layout (audio_protocol.md Q1/R2.4, mirrors the VIDEO_DATA header):
    CountBytesBuffer i32 @4 = payload size, CountChannels @8,
    CountSamplesPerSec @12, CountBitsPerSample @16. The u32 @20 is a
    duplicate of @4 (same source register in the server's builder) and is
    ignored. There is NO rate negotiation -- this per-packet format is
    authoritative and may change mid-stream.
    """
    if len(header) < 20:
        raise ValueError("audio header too short (%d bytes)" % len(header))
    nbytes = struct.unpack_from("<i", header, 4)[0]
    channels, rate, bits = struct.unpack_from("<3i", header, 8)
    return channels, rate, bits, nbytes


def recv_exact(sock: socket.socket, size: int, what: str = "data") -> bytes:
    """Read exactly `size` bytes (socket.timeout propagates to the caller)."""
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError(
                "Connection closed by server while receiving %s (%d/%d bytes)"
                % (what, len(buf), size))
        buf.extend(chunk)
    return bytes(buf)


def hexdump(data: bytes, limit: int = None) -> str:
    """Classic hex + ASCII dump, e.g. '0000  48 65 ...  |Hel...|'."""
    shown = data if limit is None else data[:limit]
    lines = []
    for off in range(0, len(shown), 16):
        chunk = shown[off:off + 16]
        hexpart = " ".join("%02x" % b for b in chunk).ljust(16 * 3 - 1)
        asciipart = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append("%04x  %s  |%s|" % (off, hexpart, asciipart))
    if limit is not None and len(data) > limit:
        lines.append("....  (%d more bytes, total %d)" % (len(data) - limit, len(data)))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Protocol engine (socket-like object injected -- separable from rendering)
# ---------------------------------------------------------------------------

class SpacedeskProtocol:
    """Framing over a socket-like object, with buffered reads (TCP-safe)."""

    def __init__(self, sock, logger=None):
        self.sock = sock
        self.log = logger or log
        # Resumable receive state. A socket.timeout in the middle of a frame
        # must not lose data NOR forget which part (header/payload) we were
        # reading -- otherwise the next call would parse payload bytes as a
        # header and desync the stream (Wi-Fi hiccup > 1 s = dead session).
        self._rx = None        # bytearray being filled
        self._rx_got = 0
        self._pending = None   # (ptype, psize, header, t_header) once the header is read
        self.last_header_t = None  # monotonic: the last packet's header was complete
        self.last_done_t = None    # monotonic: the last packet's payload was complete
        self._send_lock = threading.Lock()  # ACK (rx thread) + input (UI thread)

    def _recv_into_buf(self, size: int) -> bytes:
        """Read exactly `size` bytes with recv_into (no per-chunk copies).

        Partial data survives socket timeouts: call again with the same size
        to resume."""
        if self._rx is None or len(self._rx) != size:
            self._rx = bytearray(size)
            self._rx_got = 0
        view = memoryview(self._rx)
        while self._rx_got < size:
            n = self.sock.recv_into(view[self._rx_got:])
            if not n:
                raise ConnectionError(
                    "Connection closed by server (%d/%d bytes read)"
                    % (self._rx_got, size))
            self._rx_got += n
        data, self._rx, self._rx_got = bytes(self._rx), None, 0
        return data

    def send_raw(self, data: bytes, label: str = "packet"):
        # Send with no socket timeout: a timed-out sendall can leave a partial
        # packet on the wire and desync the stream. The packets we send are
        # tiny (128 B header, ACKs) and the socket has TCP_NODELAY, so a
        # blocking send is fine and cannot wedge the loop.
        # The send lock makes this thread-safe: the receive thread ACKs while
        # the GUI thread may send the DISCONNECT on Stop/Esc.
        with self._send_lock:
            prev_timeout = self.sock.gettimeout()
            if prev_timeout is not None:
                self.sock.settimeout(None)
            try:
                self.sock.sendall(data)
            finally:
                if prev_timeout is not None:
                    self.sock.settimeout(prev_timeout)
        if self.log.isEnabledFor(logging.DEBUG):  # hexdump is expensive: lazy
            self.log.debug("TX %s (%d bytes):\n%s", label, len(data), hexdump(data))

    def recv_packet(self):
        """Read one full packet; returns (packet_type, payload_bytes, header).

        The raw 128B header is returned too, so callers can inspect the
        frame-metadata u32 fields @8..28 of VIDEO_DATA packets.
        Resumable: after a socket.timeout, calling again continues the same
        packet where it stopped.
        """
        if self._pending is None:
            header = self._recv_into_buf(HEADER_SIZE)
            ptype, psize = parse_header(header)
            if not 0 <= psize <= MAX_PAYLOAD:
                # server-controlled field: a corrupt/hostile or desynced stream
                # could claim a multi-GB (or negative) payload and hang/OOM us
                raise ConnectionError(
                    "Unreasonable payload size %d in %s packet header -- stream is "
                    "corrupt or hostile; refusing to read it"
                    % (psize, packet_type_name(ptype)))
            self._pending = (ptype, psize, header, time.monotonic())
        ptype, psize, header, t_header = self._pending
        payload = self._recv_into_buf(psize) if psize > 0 else b""
        self._pending = None
        self.last_header_t = t_header
        self.last_done_t = time.monotonic()
        if self.log.isEnabledFor(logging.DEBUG):
            # frames AND audio chunks are big: only ever dump the first 64 B
            self.log.debug("RX %s (payload %d bytes):\n%s",
                           packet_type_name(ptype), len(payload),
                           hexdump(header) + ("\n-- payload:\n" + hexdump(payload, 64)
                                              if payload else ""))
        return ptype, payload, header


class SpacedeskClient:
    """spacedesk client session: handshake + receive loop (thread-friendly)."""

    def __init__(self, host: str, port: int = DEFAULT_PORT,
                 width: int = 1920, height: int = 1080, fps: int = DEFAULT_FPS,
                 quality: int = 80, sink=None, hostname: str = None,
                 connect_timeout: float = CONNECT_TIMEOUT,
                 idle_timeout: float = IDLE_TIMEOUT, ack_echo: bool = False,
                 compression: int = COMPRESSION_H264, logger=None,
                 ack_mode: str = "late"):
        self.host = host
        self.port = port
        self.width = width
        self.height = height
        self.fps = fps
        self.quality = quality
        self.compression = compression  # native CS @36; 4 = H.264 (live-verified)
        self.sink = sink  # object with write(payload) -- raw frame bytes
        self.hostname = hostname or socket.gethostname()
        self.connect_timeout = connect_timeout
        self.idle_timeout = idle_timeout
        self.ack_echo = ack_echo  # ACK variant: echo VIDEO_DATA header fields
        # "late"  = ACK after the sink accepted the frame: a slow decoder
        #           slows the ACKs, so the server paces itself to what we can
        #           decode (bounded latency, server may skip frames itself).
        # "early" = ACK on receipt (old behavior): the server never throttles,
        #           so a slow decoder piles frames up in TCP/queues (latency).
        self.ack_mode = ack_mode if ack_mode in ("early", "late") else "late"
        self.log = logger or log
        self.sock = None
        self.proto = None
        self.server_info = None
        self.frames = 0
        self._total_bytes = 0  # cumulative payload bytes (Stats overlay)
        self._connected_at = None  # monotonic stamp set in connect() (uptime)
        self._stop = threading.Event()
        # lightweight stream stats (logged every stats_interval of wall time):
        # frames/s, Mbps and inter-frame gaps diagnose stutter (ngeframe)
        self.stats_interval = 5.0
        self._stats_t0 = None
        self._stats_last = None
        self._stats_frames = 0
        self._stats_bytes = 0
        self._stats_gaps = []
        self._stats_writes = []  # seconds spent inside sink.write per frame
        # network/server timing per frame: (t_done, wait_s|None, xfer_s, bytes)
        #   wait = our ACK -> the next frame's header (RTT + the server's own
        #          encode/"nothing changed yet" time)
        #   xfer = header -> last payload byte (time on the wire for that frame)
        self._net_samples = collections.deque(maxlen=20000)
        self._last_ack_t = None
        self._gap_hist = collections.deque(maxlen=20000)
        self._gap_max = 0.0
        self._first_frame_t = None
        self._last_frame_bytes = 0
        self._silence_stage = 0  # how many "no frames" warnings were issued

    # -- handshake ----------------------------------------------------------

    def connect(self):
        """TCP connect and send our CONNECTION_START (462 B).

        Server 2.2.34 does NOT answer with its own CONNECTION_START (it sends
        TYPE_4 / TYPE_3 / PING and then video, see run()) -- so this only
        opens the socket and sends our identification.
        """
        self.log.info("Connecting to spacedesk server %s:%d (%dx%d @ %dfps, quality %d)",
                      self.host, self.port, self.width, self.height, self.fps, self.quality)
        self.sock = socket.create_connection((self.host, self.port),
                                             timeout=self.connect_timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.proto = SpacedeskProtocol(self.sock, self.log)
        cs = build_connection_start(self.width, self.height, self.quality,
                                    self.fps, self.hostname,
                                    compression=self.compression)
        self.proto.send_raw(cs, "CONNECTION_START (client)")
        self._connected_at = time.monotonic()
        self.log.info("CONNECTION_START sent (462 B) -- waiting for server packets")

    def _parse_server_start(self, payload: bytes) -> dict:
        try:
            info = parse_connection_start_payload(payload)
            self.log.info("Server identification: uuid=%s hostname=%r",
                          info["uuid"], info["hostname"])
        except ValueError as exc:
            # 2.2.34 may have shifted fields -- do not die, just report.
            self.log.warning("Cannot parse server CONNECTION_START payload (%s) -- "
                             "continuing anyway; run with --debug to inspect offsets", exc)
            self.log.debug("Server CONNECTION_START payload hexdump:\n%s", hexdump(payload))
            info = {"identification": "", "uuid": "", "hostname": ""}
        return info

    # -- receive loop ---------------------------------------------------------

    def run(self):
        """Tolerant receive loop (confirmed server 2.2.34 sequence).

        After our CONNECTION_START the 2.2.34 server sends TYPE_4, TYPE_3
        (possibly repeated) and PING packets, then starts VIDEO_DATA right
        away -- no server CONNECTION_START. We therefore answer PING->PONG
        at ANY time, tolerate/log TYPE_3 and TYPE_4, and transition to
        STREAMING on the first VIDEO_DATA; every frame is ACKed immediately.
        A CONNECTION_START from older (<=2.2.15) servers is still parsed and
        logged gracefully. DISCONNECT (or stop()) ends the loop.
        """
        if self.proto is None:
            raise RuntimeError("connect() must be called before run()")
        idle_deadline = time.monotonic() + self.idle_timeout
        while not self._stop.is_set():
            self._check_silence()
            # A fatal sink error (GStreamer pipeline failure) must end the
            # session with a clean error instead of ACKing into a dead window.
            fatal = getattr(self.sink, "fatal", None)
            if fatal:
                raise ConnectionError(fatal)
            try:
                self.sock.settimeout(1.0)  # tick size: keeps Ctrl+C/stop responsive
                ptype, payload, header = self.proto.recv_packet()
            except socket.timeout:
                if time.monotonic() >= idle_deadline:
                    raise ConnectionError(
                        "No data from server for %ds -- connection assumed dead"
                        % self.idle_timeout) from None
                continue
            except (ConnectionError, OSError):
                if self._stop.is_set():
                    break  # stop() closed the socket under us -- that is fine
                raise
            idle_deadline = time.monotonic() + self.idle_timeout

            if ptype == PacketType.PING:
                self.proto.send_raw(build_pong(), "PONG")
            elif ptype == PacketType.VIDEO_DATA:
                if self.frames == 0:
                    self.log.info("Streaming started: first VIDEO_DATA received "
                                  "(%d bytes payload)", len(payload))
                now = time.monotonic()
                if self._silence_stage:
                    self.log.info("Video resumed after %.1f s without frames",
                                  now - (self._stats_last or now))
                    self._silence_stage = 0
                if self._stats_t0 is None:
                    self._stats_t0 = self._stats_last = now
                    self._first_frame_t = now
                else:
                    gap = now - self._stats_last
                    self._stats_gaps.append(gap)
                    self._gap_hist.append(gap)
                    self._gap_max = max(self._gap_max, gap)
                self._stats_last = now
                self._last_frame_bytes = len(payload)
                t_hdr = self.proto.last_header_t
                t_done = self.proto.last_done_t
                if t_hdr is not None and t_done is not None:
                    wait = (t_hdr - self._last_ack_t
                            if self._last_ack_t is not None else None)
                    self._net_samples.append((t_done, wait, t_done - t_hdr,
                                              len(payload)))
                self._stats_frames += 1
                self._stats_bytes += len(payload)
                self._total_bytes += len(payload)
                if now - self._stats_t0 >= self.stats_interval:
                    elapsed = now - self._stats_t0
                    gaps = sorted(self._stats_gaps)
                    n = max(1, len(gaps))
                    writes = self._stats_writes
                    net = self._net_summary(elapsed)
                    self.log.info(
                        "stream: %4.1f fps | %5.1f Mbps | gap ms p50=%.0f "
                        "p90=%.0f max=%.0f | ack->frame ms p50=%s p90=%s | "
                        "xfer ms p50=%s p90=%s | throughput ~%s Mbps | sink.write ms "
                        "avg=%.1f max=%.0f | %d frames in %.0fs",
                        self._stats_frames / elapsed,
                        self._stats_bytes * 8 / elapsed / 1e6,
                        gaps[n // 2] * 1000 if gaps else 0,
                        gaps[min(int(n * 0.9), n - 1)] * 1000 if gaps else 0,
                        gaps[-1] * 1000 if gaps else 0,
                        _stats_num(net["wait_p50_ms"], "%.0f"),
                        _stats_num(net["wait_p90_ms"], "%.0f"),
                        _stats_num(net["xfer_p50_ms"], "%.0f"),
                        _stats_num(net["xfer_p90_ms"], "%.0f"),
                        _link_text(net["link_mbps"]),
                        sum(writes) / len(writes) * 1000 if writes else 0,
                        max(writes) * 1000 if writes else 0,
                        self._stats_frames, elapsed)
                    self._stats_t0 = now
                    self._stats_frames = 0
                    self._stats_bytes = 0
                    self._stats_gaps = []
                    self._stats_writes = []
                self.frames += 1
                if self.frames == 1 or self.frames % 60 == 0:
                    # Map the 2.2.34 frame metadata (u32 fields @8..28).
                    fields = struct.unpack_from("<5I", header, 8)
                    self.log.info("VIDEO_DATA #%d: payload=%d B, header u32 "
                                  "@8/@12/@16/@20/@24 = %s", self.frames,
                                  len(payload), "/".join(str(v) for v in fields))
                ack = build_video_data_ack(header if self.ack_echo else None)
                if self.ack_mode == "early":
                    self.proto.send_raw(ack, "VIDEO_DATA_ACK")
                    self._last_ack_t = time.monotonic()
                if self.sink is not None:
                    t_write = time.monotonic()
                    self.sink.write(payload)  # may block: bounded appsrc queue
                    self._stats_writes.append(time.monotonic() - t_write)
                if self.ack_mode != "early":
                    # ACK once the sink took the frame. The sink only blocks
                    # when the decoder is behind (bounded queue), which is
                    # exactly when the server should slow down. A dead sink
                    # never blocks (fatal -> loop raises on the next turn).
                    self.proto.send_raw(ack, "VIDEO_DATA_ACK")
                    self._last_ack_t = time.monotonic()
                if self.sink is not None and getattr(self.sink, "user_closed", False):
                    self.log.info("Viewer window closed by user -- ending session")
                    break
            elif ptype == PacketType.CURSOR_POSITION:
                # 2.2.34 sends this right after our CS (empty in captures);
                # layout per spec: CursorBitmap-family header, just log it.
                self.log.info("Server CursorPosition packet -- tolerated")
            elif ptype == PacketType.VISIBILITY:
                v8, v12 = struct.unpack_from("<2I", header, 8)
                self.log.info("Server Visibility packet: visible=%d (u32 @12=%d) "
                              "-- tolerated", 1 if v8 == 1 else 0, v12)
            elif ptype == PacketType.CONNECTION_START:
                self.log.info("Received CONNECTION_START from server "
                              "(pre-2.2.34 handshake?)")
                self._parse_server_start(payload)
            elif ptype == PacketType.DISCONNECT:
                self.log.info("Server sent DISCONNECT -- ending session")
                break
            else:
                self.log.info("Ignoring unknown packet type %s (payload %d bytes) "
                              "-- run with --debug for the hexdump",
                              packet_type_name(ptype), len(payload))
        return 0

    # -- diagnostics ------------------------------------------------------------

    SILENCE_WARN_SECONDS = (5.0, 30.0)  # warn once at each threshold of quiet
    NET_BIG_FRAME = 16 * 1024  # frames this large measure the link, not the latency

    def _check_silence(self):
        """Say so when the server stops sending video: a silent stream leaves
        no trace otherwise (the 'stream:' line only appears when frames arrive).
        Static screens legitimately send nothing -- the wording says so."""
        if self._connected_at is None or self._silence_stage >= len(self.SILENCE_WARN_SECONDS):
            return
        now = time.monotonic()
        ref = self._stats_last if self._stats_last is not None else self._connected_at
        quiet = now - ref
        if quiet < self.SILENCE_WARN_SECONDS[self._silence_stage]:
            return
        self._silence_stage += 1
        if self.frames == 0:
            self.log.warning("No video frame %.0f s after connecting (server still "
                             "starting the encoder, or the network is stalled)", quiet)
        else:
            self.log.warning("No video frames for %.0f s (last: frame #%d, %d B) -- "
                             "a static screen sends nothing; otherwise the server "
                             "or the network has stalled", quiet, self.frames,
                             self._last_frame_bytes)

    def _net_summary(self, window=5.0):
        """ack->frame / xfer percentiles and the delivered link rate over the
        last `window` seconds. ack->frame is RTT + the server's encode time and
        only means something while the screen is MOVING (a static screen sends
        nothing). link = bytes / transfer time over frames >= NET_BIG_FRAME,
        i.e. the throughput the connection really delivers."""
        now = time.monotonic()
        samples = [x for x in list(self._net_samples) if now - x[0] <= window]
        waits = sorted(x[1] for x in samples if x[1] is not None)
        xfers = sorted(x[2] for x in samples)
        big = [(x[2], x[3]) for x in samples if x[3] >= self.NET_BIG_FRAME and x[2] > 0]

        def pct(values, q):
            return values[min(int(len(values) * q), len(values) - 1)] * 1000 if values else None
        link = None
        if big:
            total_t = sum(t for t, _ in big)
            if total_t > 0:
                link = sum(b for _, b in big) * 8 / total_t / 1e6
        return {"wait_p50_ms": pct(waits, 0.5), "wait_p90_ms": pct(waits, 0.9),
                "xfer_p50_ms": pct(xfers, 0.5), "xfer_p90_ms": pct(xfers, 0.9),
                "link_mbps": link, "big_frames": len(big)}

    def summary_text(self):
        """One line describing the whole session (logged when it ends)."""
        now = time.monotonic()
        duration = now - self._connected_at if self._connected_at is not None else 0
        stream_t = now - self._first_frame_t if self._first_frame_t is not None else 0
        gaps = sorted(self._gap_hist)
        n = len(gaps)

        def gp(q):
            return gaps[min(int(n * q), n - 1)] * 1000 if n else None
        net = self._net_summary(1e9)
        return ("%.0fs connected | %d frames | %s fps avg | %s Mbps avg | gap ms "
                "p50=%s p99=%s max=%.0f | ack->frame p50=%s ms | xfer p90=%s ms | "
                "throughput ~%s Mbps" % (
                    duration, self.frames,
                    _stats_num(self.frames / stream_t if stream_t > 0 else None, "%.1f"),
                    _stats_num(self._total_bytes * 8 / stream_t / 1e6
                               if stream_t > 0 else None, "%.1f"),
                    _stats_num(gp(0.5), "%.0f"), _stats_num(gp(0.99), "%.0f"),
                    self._gap_max * 1000,
                    _stats_num(net["wait_p50_ms"], "%.0f"),
                    _stats_num(net["xfer_p90_ms"], "%.0f"),
                    _link_text(net["link_mbps"])))

    def stop(self):
        """Send DISCONNECT and close the socket (idempotent, thread-safe)."""
        if self._stop.is_set():
            return
        self._stop.set()
        if self.sock is not None:
            try:
                self.proto.send_raw(build_disconnect(), "DISCONNECT")
            except OSError:
                pass
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass

    # -- Stats for nerds snapshot (read-only) --------------------------------

    def snapshot_stats(self):
        """Cumulative session stats for the viewer's Stats overlay: a PURE
        read -- nothing is reset or consumed, so the 5 s "stream:" log window
        keeps running untouched. gap p50/p90/max and the sink.write times
        cover the in-flight (unfinished) log window only. Safe to call from
        the GUI thread while run() is receiving.
        """
        now = time.monotonic()
        gaps = sorted(self._stats_gaps)
        n = max(1, len(gaps))
        writes = self._stats_writes
        return {
            "frames": self.frames,
            "total_bytes": self._total_bytes,
            "last_gap_seconds": (now - self._stats_last
                                 if self._stats_last is not None else None),
            "gap_p50_ms": gaps[n // 2] * 1000 if gaps else None,
            "gap_p90_ms": gaps[min(int(n * 0.9), n - 1)] * 1000 if gaps else None,
            "gap_max_ms": gaps[-1] * 1000 if gaps else None,
            "write_avg_ms": sum(writes) / len(writes) * 1000 if writes else None,
            "write_max_ms": max(writes) * 1000 if writes else None,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "quality": self.quality,
            "ack_mode": self.ack_mode,
            "uptime_seconds": (now - self._connected_at
                               if self._connected_at is not None else 0),
            **self._net_summary(5.0),
        }


# ---------------------------------------------------------------------------
# Video sinks (GStreamer live view / raw file / discard)
# ---------------------------------------------------------------------------

class GstVideoSink:
    """H.264 viewer via GStreamer (the Linux Mint rendering path).

    Requires python3-gi + python3-gst-1.0 and gstreamer1.0-libav (avdec_h264).
    Rendering prefers gtkglsink (GPU scaling/colour conversion; package
    gstreamer1.0-gl + gstreamer1.0-gtk3), then gtksink (CPU/cairo -- slow at
    HD+/60fps on small CPUs), then a windowed autovideosink. --windowed
    forces the last one.

    Pipeline (three streaming threads so decode and render overlap):
      appsrc(bounded, blocking) ! queue ! h264parse ! decoder
        ! queue(leaky, 3 decoded frames) ! [videoconvert] ! sink
    """

    APPSRC_COMMON = ('appsrc name=src is-live=true do-timestamp=true '
                     'format=time emit-signals=false')
    # H.264: block=true + max-bytes = REAL backpressure. When the decoder is
    # behind, push-buffer blocks the receive thread, so the socket is not
    # read, TCP fills and (with --ack-mode late) the ACKs slow down and the
    # server paces itself. Before, appsrc grew without bound (block=false)
    # and a 2048-buffer queue could hold ~30 s of video = growing lag.
    APPSRC_MAX_BYTES = 2 * 1024 * 1024
    APPSRC = (APPSRC_COMMON + ' block=true max-bytes=%d '
              'caps="video/x-h264,stream-format=byte-stream,alignment=au"'
              % APPSRC_MAX_BYTES)
    APPSRC_JPEG = APPSRC_COMMON + ' caps="image/jpeg"'
    # leaky queue right after appsrc (MJPEG only: a dropped JPEG is
    # self-contained and harmless)
    QUEUE = ('! queue leaky=downstream max-size-buffers=30 max-size-bytes=0 '
             'max-size-time=0')
    # H.264 *encoded* data must NEVER be dropped: losing one NAL/AU corrupts
    # the reference chain (macroblock garbage until the next IDR). So this
    # queue is not leaky; it is only the thread boundary. The real bound is
    # MAX_INFLIGHT below (it must stay below this queue's size).
    QUEUE_H264 = ('! queue name=q0 max-size-buffers=8 max-size-bytes=0 '
                  'max-size-time=0')
    # Max H.264 frames pushed but not yet taken by the decoder thread.
    # appsrc's max-bytes alone is NOT enough: a mostly-static desktop makes
    # tiny frames (~1 KB), so 2 MiB would still queue ~2000 frames (~30 s of
    # lag). Counting frames is version-independent (appsrc max-buffers needs
    # GStreamer >= 1.20). 6 frames = ~100 ms at 60 fps.
    MAX_INFLIGHT = 6
    # DECODED frames may be dropped safely (the decoder already used them as
    # references): keep only the newest 3 so a slow renderer never adds
    # latency, and it gives decode and render their own thread.
    QUEUE_DECODED = ('! queue leaky=downstream max-size-buffers=3 '
                     'max-size-bytes=0 max-size-time=0')
    # hardware decoders, best first: "va" (gst-plugins-bad >= 1.20, package
    # gstreamer1.0-plugins-bad + intel-media-va-driver / mesa-va-drivers),
    # then the legacy gstreamer1.0-vaapi element
    H264_HW_DECODERS = ("vah264dec", "vaapih264dec")

    @staticmethod
    def _is_va_decoder(name):
        """Hardware VA-API decoders (vah264dec / vaapih264dec)."""
        return bool(name) and name.startswith(("vah264", "vaapi"))

    @classmethod
    def _decoder_works(cls, gst, name):
        """True when the element exists AND can reach READY (a VA decoder
        opens the GPU device there; a missing VA driver fails right away,
        which beats failing later on PLAYING)."""
        if gst.ElementFactory.find(name) is None:
            return False
        element = gst.ElementFactory.make(name, None)
        if element is None:
            return False
        try:
            return element.set_state(gst.State.READY) != gst.StateChangeReturn.FAILURE
        finally:
            element.set_state(gst.State.NULL)

    @classmethod
    def _pick_h264_decoder(cls, gst, preferred="auto", logger=None):
        """avdec_h264 (CPU) unless an element is forced with --decoder. VA
        decoders (vah264dec/vaapih264dec) are never auto-picked: 2026-11-05
        A/B 1080p60 q100 on GeminiLake N5000, vaapih264dec+gtksink = 8.4 fps
        shown vs avdec_h264+gtksink 13.4 -- VA adds the cost of downloading
        frames from the GPU; avdec+GL = 58.7-62.5 fps replay."""
        lg = logger or log
        if preferred and preferred != "auto":
            if preferred == "avdec_h264" or cls._decoder_works(gst, preferred):
                return preferred
            lg.warning("Decoder %r unavailable or failed to open -- using "
                       "avdec_h264", preferred)
        return "avdec_h264"

    @classmethod
    def _pipeline_top(cls, codec, decoder="avdec_h264", convert=True):
        """Pipeline up to the element named 'conv' (the video sink is linked
        to it later). convert=False (GL sink) skips videoconvert: glsinkbin
        uploads the decoded frame and converts colours on the GPU. NOTE: GL+VA
        breaks on some Intel GPUs (GeminiLake + GStreamer 1.20.3: GL context
        reaches the decoder -> "start picture failed"/"Failed to upload
        buffer"), so auto never builds the GL+VA pair (guarded in
        _make_video_sink and in pick_auto_pairing); --sink gl forces GL."""
        if codec == "mjpeg":
            head = cls.APPSRC_JPEG + " " + cls.QUEUE + " ! jpegdec name=dec"
        else:
            head = (cls.APPSRC + " " + cls.QUEUE_H264 +
                    " ! h264parse ! %s name=dec" % decoder)
        if convert:
            return (head + " " + cls.QUEUE_DECODED +
                    " name=dq ! videoconvert name=conv")
        return head + " " + cls.QUEUE_DECODED + " name=conv"  # the queue is 'conv'


    @classmethod
    def _pipeline_autovideo(cls, codec, decoder="avdec_h264"):
        """Standalone pipeline ending in autovideosink (windowed fallback)."""
        return (cls._pipeline_top(codec, decoder, convert=True) +
                " ! autovideosink name=out sync=false")

    def __init__(self, width, height, fps, windowed=False, embed_target=None,
                 codec="h264", logger=None, decoder="auto", sink="auto"):
        self.log = logger or log
        self.width, self.height, self.fps = width, height, fps
        self.windowed = windowed
        self.embed_target = embed_target  # Gtk.Window/Overlay to put video in (GUI)
        self.codec = codec  # "h264" (verified native) or "mjpeg" (jpeg frames)
        self.decoder_pref = decoder  # "auto" or an element name
        self.sink_pref = sink  # "auto" | "gl" | "gtk"
        self.sink_kind = None  # what actually got built: gl | gtk | autovideosink
        self.decoder_name = None
        self.pipeline = None
        self.appsrc = None
        self.video_widget = None  # the sink's GtkWidget (for input handling)
        self.video_wrap = None  # EventBox isolating the video (GUI mode)
        self.fatal = None  # set on GStreamer ERROR; client ends the session
        self.user_closed = False  # set when the viewer window is closed
        self._gst = None
        self._gdk = None
        self._gtk = None
        self._gtksink = None  # element added to the pipeline (glsinkbin or gtksink)
        self._inner = None    # element that owns the widget (gtkglsink or gtksink)
        self._window = None
        self._bus = None
        self._loop = None
        self._dec_t0 = None
        self._dec_frames = 0
        self._dec_total = 0  # cumulative decoded frames (Stats overlay)
        self._dec_render0 = 0  # _render_total at the previous "decoder:" log line
        self._dec_snap = None  # (monotonic, total) at the previous snapshot()
        self._render_total = 0  # frames that reached the sink (after the leaky queue)
        self._drop_total = 0  # frames the leaky queue threw away (render too slow)
        self._sink_in_total = 0  # frames that entered the sink element itself
        # decoder health (see _check_health): a hardware decoder can open fine
        # and still fail every frame, which is not a pipeline ERROR
        self.decoder_failed = False
        self.fatal_src = None  # element name of the first fatal GStreamer ERROR
        self._writes = 0
        self._first_write_t = None
        self._writes_at_dec = 0  # value of _writes when the last frame was decoded
        self._last_dec_t = None
        self._bad_warns = 0
        self._render_snap = None  # (monotonic, rendered, dropped) at the previous snapshot()
        self._size_cache = (0.0, None)
        # backpressure accounting (H.264 only: the MJPEG queue is leaky, so
        # buffers can vanish there and a counter would never drain)
        self._max_inflight = self.MAX_INFLIGHT if codec != "mjpeg" else 0
        self._inflight = 0
        self._cv = threading.Condition()
        self._stopping = False

    def _make_video_sink(self, Gst):
        """(outer, inner, kind): gtkglsink inside glsinkbin, else gtksink."""
        gl_ok = self.embed_target is not None
        if self.embed_target is None and self.sink_pref in ("auto", "gl"):
            # The standalone CLI window is created on the main thread but its
            # events run on our helper GLib thread; a GL widget needs both on
            # the SAME thread (the GUI's Gtk.main() provides that).
            self.log.info("Standalone (--no-gui) viewer uses gtksink; the GL "
                          "sink is only available in the GUI")
        if (gl_ok and self.sink_pref == "auto"
                and self._is_va_decoder(self.decoder_name)):
            # Seen live on Gemini Lake + GStreamer 1.20.3: a GL sink makes the VA
            # decoder fail every frame ("start picture failed", "Failed to
            # upload buffer"). Hardware decode + gtksink is the safe pairing;
            # --sink gl still forces GL.
            self.log.info("Hardware decoder %s: auto sink = gtksink (GL + VA is "
                          "known to break on some Intel GPUs; --sink gl forces "
                          "GL)", self.decoder_name)
            gl_ok = False
        if gl_ok and self.sink_pref in ("auto", "gl"):
            inner = Gst.ElementFactory.make("gtkglsink", "glsink")
            outer = Gst.ElementFactory.make("glsinkbin", "out")
            if inner is not None and outer is not None:
                outer.set_property("sink", inner)
                return outer, inner, "gl"
            self.log.info("gtkglsink/glsinkbin not available (sudo apt install "
                          "gstreamer1.0-gl gstreamer1.0-gtk3) -- using gtksink")
        if self.sink_pref in ("auto", "gl", "gtk"):
            sink = Gst.ElementFactory.make("gtksink", "out")
            if sink is not None:
                return sink, sink, "gtk"
        return None, None, None

    def open(self):
        import gi  # PyGObject -- only present on the Linux target

        gi.require_version("Gst", "1.0")
        from gi.repository import GLib, Gst

        Gst.init(None)
        self._gst = Gst

        decoder = "avdec_h264"
        if self.codec == "h264":
            decoder = self._pick_h264_decoder(Gst, self.decoder_pref, self.log)
            self.log.info("H.264 decoder: %s%s", decoder,
                          "" if decoder != "avdec_h264" else
                          " (CPU; hardware decode needs a working VA-API "
                          "driver, see --decoder)")
        self.decoder_name = decoder

        # a Gtk-widget sink lets us make a real fullscreen window with input
        # handling (ximagesink/xvimagesink/autovideosink have no fullscreen
        # property on Mint/X11)
        if self.windowed:
            self._gtksink = self._inner = None
        else:
            self._gtksink, self._inner, self.sink_kind = self._make_video_sink(Gst)
        if self._gtksink is not None:
            self._open_gtksink(decoder)
        else:
            if not self.windowed:
                self.log.info("gtksink not available -- windowed autovideosink "
                              "(install gstreamer1.0-gtk3 for true fullscreen)")
            self.sink_kind = "autovideosink"
            self.log.info("GStreamer pipeline: %s",
                          self._pipeline_autovideo(self.codec, decoder))
            self.pipeline = Gst.parse_launch(
                self._pipeline_autovideo(self.codec, decoder))
            self.appsrc = self.pipeline.get_by_name("src")
        self._install_probes()

        # bus watch on the shared GLib main context (mainloop thread below):
        # pipeline errors must end the session, not get swallowed
        self._bus = self.pipeline.get_bus()
        self._bus.add_signal_watch()
        self._bus.connect("message", self._on_bus_message)

        # Who iterates the default GLib main context? In GUI mode (embed_target)
        # Gtk.main() already does, in the main thread. A second loop thread on
        # the same context would run GTK/GL callbacks (gtkglsink creates its GL
        # context there) on the WRONG thread -> GLX BadAccess, which Gdk
        # treats as fatal. Only the standalone CLI viewer needs its own loop.
        if self.embed_target is None:
            self._loop = GLib.MainLoop()
            threading.Thread(target=self._loop.run, name="glib-mainloop",
                             daemon=True).start()

        self.pipeline.set_state(Gst.State.PLAYING)
        ret, _state, _pending = self.pipeline.get_state(2 * self._gst.SECOND)
        # A live pipeline (appsrc is-live=true) may legitimately report ASYNC
        # or NO_PREROLL: preroll only completes on the first decoded frame
        # (H.264 needs SPS/PPS+IDR first), which can take longer than the
        # state-change timeout. Requiring SUCCESS here is an intermittent
        # race ("pipeline failed to reach PLAYING" on some connects) -- only
        # FAILURE is fatal.
        if ret == self._gst.StateChangeReturn.FAILURE:
            raise RuntimeError("GStreamer pipeline failed to start "
                               "(state change: %s)" % ret)
        self.log.info("GStreamer pipeline state after PLAYING request: %s "
                      "(live source: preroll completes on first data)", ret)

    def _open_gtksink(self, decoder):
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, Gtk

        self._gdk, self._gtk = Gdk, Gtk
        top = self._pipeline_top(self.codec, decoder,
                                 convert=self.sink_kind != "gl")
        self.log.info("GStreamer pipeline (%s sink): %s ! %s name=out",
                      self.sink_kind, top,
                      "gtkglsink" if self.sink_kind == "gl" else "gtksink")
        self.pipeline = self._gst.parse_launch(top)
        self.appsrc = self.pipeline.get_by_name("src")
        self.pipeline.add(self._gtksink)
        # Render each frame as soon as it arrives (remote-desktop semantics:
        # latency matters more than perfect clock pacing). qos=false: never
        # let the sink ask the decoder to skip frames.
        self._inner.set_property("sync", False)
        self._inner.set_property("qos", False)
        self.pipeline.get_by_name("conv").link(self._gtksink)

        widget = self._inner.get_property("widget")
        if widget is None:
            raise RuntimeError("%s sink returned no widget" % self.sink_kind)
        self.video_widget = widget
        if self.embed_target is not None:
            # GUI mode: the caller owns the window/overlay and the input
            # handlers; we only place the video widget into its container.
            # The video lives in its own EventBox which start() turns into
            # a real X window: GL frames then paint (and invalidate) there
            # instead of the toplevel, so they stop dragging the overlay
            # widgets through ~40 repaints/s -- the 0.4.10 overlay flicker.
            box = Gtk.EventBox()
            # motion over the video must reach the viewer (toolbar wake-up):
            # the EventBox owns the X window there once it is native
            box.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
            box.add(widget)
            self.embed_target.add(box)
            box.show()
            widget.show()
            self.video_wrap = box
        else:
            self._window = Gtk.Window(title="spacedesk viewer (Escape = quit)")
            self._window.add(widget)
            self._window.connect("realize", lambda w: w.fullscreen())
            self._window.connect("key-press-event", self._on_key_press)
            self._window.connect("delete-event", self._on_delete)
            widget.show()
            self._window.show_all()
            self.log.info("Fullscreen Gtk viewer created (%s); Escape closes it",
                          self.sink_kind)

    # -- diagnostics ---------------------------------------------------------

    def _install_probes(self):
        """Count decoded frames/s: compare with the 'stream:' fps line. If
        decoded fps < stream fps the DECODER (CPU) is the bottleneck."""
        try:
            dec = self.pipeline.get_by_name("dec")
            pad = dec.get_static_pad("src") if dec is not None else None
            if pad is not None:
                pad.add_probe(self._gst.PadProbeType.BUFFER, self._on_decoded)
            conv = self.pipeline.get_by_name("conv")
            dq = self.pipeline.get_by_name("dq") or conv  # the leaky decoded queue
            if dq is not None:
                try:
                    dq.connect("overrun", self._on_overrun)  # fires once per drop
                except Exception as exc:
                    self.log.debug("overrun signal unavailable: %s", exc)
            cpad = conv.get_static_pad("src") if conv is not None else None
            if cpad is not None:  # frames handed to the sink = what is displayed
                cpad.add_probe(self._gst.PadProbeType.BUFFER, self._on_rendered)
            spad = (self._gtksink.get_static_pad("sink")
                    if self._gtksink is not None else None)
            if spad is not None:  # frames that actually entered the sink element
                spad.add_probe(self._gst.PadProbeType.BUFFER, self._on_sink_in)
            if self._max_inflight:
                q0 = self.pipeline.get_by_name("q0")
                qpad = q0.get_static_pad("src") if q0 is not None else None
                if qpad is None:
                    self._max_inflight = 0  # cannot count -> do not block
                else:
                    qpad.add_probe(self._gst.PadProbeType.BUFFER, self._on_dequeued)
        except Exception as exc:
            self._max_inflight = 0
            self.log.debug("Probes not installed: %s", exc)

    def _on_dequeued(self, _pad, _info):
        """A frame left the input queue (decoder thread took it)."""
        with self._cv:
            if self._inflight > 0:
                self._inflight -= 1
            self._cv.notify()
        return self._gst.PadProbeReturn.OK

    def summary_text(self):
        return ("decoded %d | shown %d | dropped %d (decoder %s, sink %s)"
                % (self._dec_total, self._render_total, self._drop_total,
                   self.decoder_name, self.sink_kind))

    def _on_overrun(self, _queue):
        self._drop_total += 1

    def _on_rendered(self, _pad, _info):
        self._render_total += 1
        return self._gst.PadProbeReturn.OK

    def _on_sink_in(self, _pad, _info):
        self._sink_in_total += 1
        return self._gst.PadProbeReturn.OK

    def _on_decoded(self, _pad, _info):
        now = time.monotonic()
        if self._dec_t0 is None:
            self._dec_t0 = now
        self._dec_frames += 1
        self._dec_total += 1
        self._last_dec_t = now
        self._writes_at_dec = self._writes
        if now - self._dec_t0 >= 5.0:
            dt = now - self._dec_t0
            shown = self._render_total - self._dec_render0
            self.log.info("decoder: %4.1f fps decoded | %4.1f fps shown | dropped %d "
                          "(%s, sink: %s)", self._dec_frames / dt, shown / dt,
                          self._drop_total, self.decoder_name, self.sink_kind)
            self._dec_t0 = now
            self._dec_frames = 0
            self._dec_render0 = self._render_total
        return self._gst.PadProbeReturn.OK

    def video_size(self):
        """Decoded video (width, height) from the negotiated caps; falls back
        to the requested size until the first frame is decoded. Cached 1 s."""
        now = time.monotonic()
        stamp, cached = self._size_cache
        if cached is not None and now - stamp < 1.0:
            return cached
        size = (self.width, self.height)
        try:
            conv = self.pipeline.get_by_name("conv") if self.pipeline else None
            pad = conv.get_static_pad("src") if conv is not None else None
            caps = pad.get_current_caps() if pad is not None else None
            if caps is not None and caps.get_size() > 0:
                st = caps.get_structure(0)
                ok_w, w = st.get_int("width")
                ok_h, h = st.get_int("height")
                if ok_w and ok_h and w > 0 and h > 0:
                    size = (w, h)
        except Exception as exc:
            self.log.debug("video_size() failed: %s", exc)
        self._size_cache = (now, size)
        return size

    def snapshot(self):
        """One Stats-overlay sample. Rates come from the DELTA since the previous
        snapshot() call (None when calls are < 0.2 s apart / no data yet).
        decoded = frames out of the decoder; rendered = frames that reached the
        sink; dropped = decoded - rendered (the leaky queue threw them away
        because rendering could not keep up). Safe from the GUI thread."""
        now = time.monotonic()
        dropped_total = self._drop_total
        decoded_fps = render_fps = dropped_per_s = None
        if self._dec_snap is not None:
            dt = now - self._dec_snap[0]
            if dt >= 0.2:
                decoded_fps = (self._dec_total - self._dec_snap[1]) / dt
        if self._render_snap is not None:
            dt = now - self._render_snap[0]
            if dt >= 0.2:
                render_fps = (self._render_total - self._render_snap[1]) / dt
                dropped_per_s = (dropped_total - self._render_snap[2]) / dt
        self._dec_snap = (now, self._dec_total)
        self._render_snap = (now, self._render_total, dropped_total)
        return {"decoded_fps": decoded_fps,
                "render_fps": render_fps,
                "dropped_total": dropped_total,
                "dropped_per_s": dropped_per_s,
                "sink_in_total": self._sink_in_total,
                "inflight": self._inflight if self._max_inflight else None,
                "max_inflight": self._max_inflight or None,
                "decoder_name": self.decoder_name,
                "sink_kind": self.sink_kind,
                "video_size": self.video_size()}

    def _on_bus_message(self, _bus, message):
        """Runs on the GLib main-context thread (Gtk main thread in GUI mode)
        -- never raise here (PyGObject swallows callback exceptions); record
        the failure for the client."""
        if message.type == self._gst.MessageType.ERROR:
            err, debug = message.parse_error()
            src = message.src.get_name() if message.src is not None else "?"
            self.log.error("GStreamer ERROR from %s: %s (debug: %s)", src,
                           err.message, debug)
            self.fatal = "GStreamer pipeline error from %s: %s" % (src, err.message)
            self.fatal_src = src
            self.decoder_failed = src == "dec"
            with self._cv:
                self._cv.notify_all()
            try:
                self.pipeline.set_state(self._gst.State.NULL)  # flush session
            except Exception:
                pass
        elif message.type == self._gst.MessageType.WARNING:
            warn, wdebug = message.parse_warning()
            src = message.src.get_name() if message.src is not None else "?"
            self.log.warning("GStreamer warning from %s: %s", src, warn.message)
            text = ("%s %s" % (warn.message, wdebug or "")).lower()
            if any(pat in text for pat in self._DECODE_FAIL_PATTERNS):
                self._bad_warns += 1
                self._check_health()
        elif message.type == self._gst.MessageType.EOS:
            self.log.info("GStreamer reached EOS")

    def _on_key_press(self, _window, event):
        if event.keyval == self._gdk.KEY_Escape:
            self.log.info("Escape pressed -- closing viewer window")
            self.user_closed = True
            if self._loop is not None:
                self._loop.quit()
            return True
        self.log.debug("Key %s pressed (Escape closes the viewer)",
                       self._gdk.keyval_name(event.keyval))
        return False

    def _on_delete(self, _window, _event):
        self.log.info("Viewer window closed")
        self.user_closed = True
        if self._loop is not None:
            self._loop.quit()
        return False

    # decoder health thresholds (seconds / frames)
    DECODER_START_TIMEOUT = 5.0   # no decoded frame at all after >= 8 frames pushed
    DECODER_STALL_TIMEOUT = 6.0   # output stopped while >= 30 more frames went in
    DECODER_BAD_WARNINGS = 5      # "start picture failed"-style messages
    # Blocked in write() (queue full) this long with NO decoded frame in between:
    # the decoder swallowed what it could hold and then stopped. Independent of
    # how many frames the decoder happens to buffer (the count thresholds above
    # are not: a shallower decoder never reaches them).
    DECODER_BLOCKED_TIMEOUT = 5.0
    _DECODE_FAIL_PATTERNS = ("start picture failed", "end picture failed",
                             "failed to upload buffer", "failed to decode",
                             "decode failed", "could not decode")

    def _fail_decoder(self, reason):
        """The decoder is unusable: end the session with a clear error (the GUI
        retries once with the software decoder)."""
        if self.fatal:
            return
        self.decoder_failed = True
        self.fatal_src = "dec"
        self.fatal = ("GStreamer pipeline error from dec: %s (decoder %s)"
                      % (reason, self.decoder_name))
        self.log.error("Decoder failure: %s (decoder %s)", reason, self.decoder_name)
        with self._cv:
            self._cv.notify_all()

    def _check_health(self):
        """Detect a decoder that opens fine but never delivers. Hardware
        decoders do this (wrong VA driver, GL/VA mix): they log warnings and
        output nothing, with no pipeline ERROR to trigger any fallback."""
        if self.fatal or self._stopping or self._first_write_t is None:
            return
        now = time.monotonic()
        if (self._dec_total == 0 and self._writes >= 8
                and now - self._first_write_t >= self.DECODER_START_TIMEOUT):
            self._fail_decoder("no frame decoded after %d frames / %.0f s"
                               % (self._writes, now - self._first_write_t))
        elif (self._last_dec_t is not None
                and self._writes - self._writes_at_dec >= 30
                and now - self._last_dec_t >= self.DECODER_STALL_TIMEOUT):
            self._fail_decoder("decoder output stalled for %.0f s"
                               % (now - self._last_dec_t))
        elif self._bad_warns >= self.DECODER_BAD_WARNINGS:
            self._fail_decoder("%d decode failures reported" % self._bad_warns)

    def write(self, chunk: bytes):
        """Push one frame. For H.264 this BLOCKS (bounded appsrc) while the
        decoder is behind -- that is the backpressure. A flushing/NULL
        pipeline returns immediately, so it cannot hang after an error."""
        if self._first_write_t is None:
            self._first_write_t = time.monotonic()
        self._writes += 1
        self._check_health()
        if self._max_inflight:
            with self._cv:
                blocked_since = None
                seen_decoded = self._dec_total
                while (self._inflight >= self._max_inflight and not self.fatal
                       and not self._stopping):
                    now = time.monotonic()
                    if blocked_since is None or self._dec_total != seen_decoded:
                        blocked_since, seen_decoded = now, self._dec_total  # progress
                    elif now - blocked_since >= self.DECODER_BLOCKED_TIMEOUT:
                        self._fail_decoder(
                            "decoder accepted no frame for %.0f s (input queue full, "
                            "nothing decoded)" % (now - blocked_since))
                        break
                    self._cv.wait(0.25)  # periodic recheck: fatal/stop
                    self._check_health()  # a wedged decoder never frees the queue
                if self.fatal or self._stopping:
                    return  # dead pipeline: the client loop ends the session
                self._inflight += 1
        buf = self._gst.Buffer.new_wrapped(bytes(chunk))
        self.appsrc.emit("push-buffer", buf)

    def abort(self):
        """Unblock a write() stuck on a wedged pipeline (stop path): NULL
        flushes appsrc, so push-buffer returns at once."""
        with self._cv:
            self._stopping = True
            self._cv.notify_all()
        try:
            if self.pipeline is not None:
                self.pipeline.set_state(self._gst.State.NULL)
        except Exception as exc:
            self.log.debug("Sink abort failed: %s", exc)

    def close(self):
        with self._cv:
            self._stopping = True
            self._cv.notify_all()
        try:
            if self._bus is not None:
                self._bus.remove_signal_watch()
                self._bus = None
        except Exception as exc:
            self.log.debug("Bus watch removal failed: %s", exc)
        try:
            if self.appsrc is not None and self.pipeline is not None:
                state = self.pipeline.get_state(0)[1]
                if state != self._gst.State.NULL:  # already flushed on error
                    self.appsrc.emit("end-of-stream")  # EOS
            if self._loop is not None:
                self._loop.quit()
            if self.pipeline is not None:
                self.pipeline.set_state(self._gst.State.NULL)
            self.log.info("GStreamer pipeline stopped")
        except Exception as exc:
            self.log.debug("Error closing GStreamer sink: %s", exc)


# bitsPerSample (type-14 header @16) -> GStreamer raw audio format.
# The master driver offers 16-bit PCM only (audio_protocol.md Q2), but the
# header is authoritative, so a couple of fallbacks cost nothing.
_BITS_TO_GST_FORMAT = {8: "U8", 16: "S16LE", 24: "S24LE", 32: "S32LE"}


class GstAudioSink:
    """Raw-PCM speaker via GStreamer (appsrc -> audioconvert/resample -> sink).

    Created and driven from the AudioClient worker thread. Caps are DYNAMIC:
    every type-14 header carries the format, and a change mid-stream is
    handled by setting new caps on the appsrc -- the pipeline is never
    rebuilt. Bus errors are polled (timed_pop_filtered) instead of a signal
    watch, so no GLib MainLoop/main-context is needed here (the video sink
    owns the shared one).
    """

    APPSRC = "appsrc name=src is-live=true do-timestamp=true format=time"
    # leaky + small: if playback stalls, old PCM is dropped to keep latency low
    QUEUE = ("! queue leaky=downstream max-size-buffers=20 max-size-bytes=0 "
             "max-size-time=100000000")  # 100 ms
    REST = "! audioconvert ! audioresample ! %s"

    def __init__(self, logger=None):
        self.log = logger or log
        self.pipeline = None
        self.appsrc = None
        self.fatal = None  # set on GStreamer ERROR; AudioClient disables audio
        self.caps_str = None
        self._gst = None
        self._bus = None
        self._watch_stop = threading.Event()
        self._watch = None
        self._unknown_bits_logged = False

    def open(self):
        import gi  # PyGObject -- only present on the Linux target

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        self._gst = Gst
        sink = Gst.ElementFactory.make("pulsesink", "out")
        if sink is not None:
            self.log.info("Audio pipeline: %s %s %s (pulsesink)",
                          self.APPSRC, self.QUEUE, self.REST % "pulsesink")
            self.pipeline = Gst.parse_launch(
                self.APPSRC + " " + self.QUEUE + " ! audioconvert ! "
                "audioresample name=conv")
            self.pipeline.add(sink)
            self.pipeline.get_by_name("conv").link(sink)
        else:
            self.log.info("pulsesink unavailable -- falling back to autoaudiosink")
            self.log.info("Audio pipeline: %s %s %s",
                          self.APPSRC, self.QUEUE, self.REST % "autoaudiosink")
            self.pipeline = Gst.parse_launch(
                self.APPSRC + " " + self.QUEUE + " " + self.REST % "autoaudiosink")
        self.appsrc = self.pipeline.get_by_name("src")

        self._bus = self.pipeline.get_bus()
        self._watch = threading.Thread(target=self._bus_watch,
                                       name="spacedesk-audio-bus", daemon=True)
        self._watch.start()

        self.pipeline.set_state(Gst.State.PLAYING)
        ret, _state, _pending = self.pipeline.get_state(2 * Gst.SECOND)
        # Live source (appsrc is-live=true): ASYNC/NO_PREROLL are normal --
        # preroll completes on the first PCM buffer. Only FAILURE is fatal
        # (same reasoning as GstVideoSink.open).
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("audio pipeline failed to start "
                               "(state change: %s)" % ret)
        self.log.info("Audio pipeline state after PLAYING request: %s "
                      "(live source: preroll completes on first data)", ret)

    def _bus_watch(self):
        """Poll the bus for errors/warnings (no main context needed)."""
        error = self._gst.MessageType.ERROR
        warning = self._gst.MessageType.WARNING
        while not self._watch_stop.is_set():
            msg = self._bus.timed_pop_filtered(100 * self._gst.MSECOND,
                                               error | warning)
            if msg is None:
                continue
            if msg.type == error:
                err, debug = msg.parse_error()
                src = msg.src.get_name() if msg.src is not None else "?"
                self.log.error("Audio GStreamer ERROR from %s: %s (debug: %s)",
                               src, err.message, debug)
                self.fatal = "audio pipeline error from %s: %s" % (src, err.message)
                try:
                    self.pipeline.set_state(self._gst.State.NULL)
                except Exception:
                    pass
                return
            warn, _debug = msg.parse_warning()
            self.log.warning("Audio GStreamer warning: %s", warn.message)

    def write(self, pcm: bytes, channels: int, rate: int, bits: int):
        """Push one PCM chunk; (re)set caps whenever the header format changes."""
        fmt = _BITS_TO_GST_FORMAT.get(bits)
        if fmt is None:
            if not self._unknown_bits_logged:
                self._unknown_bits_logged = True
                self.log.warning("Unsupported bitsPerSample %d -- audio chunk "
                                 "dropped (master normally sends 16)", bits)
            return
        caps_str = ("audio/x-raw,format=%s,layout=interleaved,channels=%d,"
                    "rate=%d" % (fmt, channels, rate))
        if caps_str != self.caps_str:
            self.caps_str = caps_str
            self.log.info("Audio caps: %s", caps_str)
            self.appsrc.set_property("caps", self._gst.Caps.from_string(caps_str))
        self.appsrc.emit("push-buffer", self._gst.Buffer.new_wrapped(bytes(pcm)))

    def close(self):
        self._watch_stop.set()
        try:
            if self.pipeline is not None:
                self.pipeline.set_state(self._gst.State.NULL)
            self.log.info("Audio pipeline stopped")
        except Exception as exc:
            self.log.debug("Error closing audio sink: %s", exc)


class FileSink:
    """Writes the raw H.264 byte stream (Annex-B, as received) to a file."""

    def __init__(self, path, logger=None):
        self.path = path
        self.log = logger or log
        self._file = None

    def open(self):
        # unbuffered: every frame hits disk immediately, so the capture
        # survives even a hard process kill (timeout/taskkill)
        self._file = open(self.path, "wb", buffering=0)

    def write(self, chunk: bytes):
        self._file.write(chunk)

    def close(self):
        if self._file is not None:
            size = self._file.tell()
            self._file.close()
            self._file = None
            self.log.info("Raw H.264 stream saved: %s (%d bytes) -- playable with "
                          "e.g. 'mpv %s' or gst-play-1.0", self.path, size, self.path)


class DiscardSink:
    """No-op sink: frames are dropped but still ACKed (keeps flow control alive)."""

    def __init__(self, logger=None):
        self.log = logger or log
        self.frames = 0

    def open(self):
        pass

    def write(self, chunk: bytes):
        self.frames += 1
        if self.frames == 1:
            self.log.info("First frame discarded (%d bytes) -- no video sink configured",
                          len(chunk))

    def close(self):
        if self.frames:
            self.log.info("Discarded %d frames in total", self.frames)


class SinkGroup:
    """Fan-out to several sinks; a failing sink is disabled, not fatal.

    Aggregates the optional `fatal` / `user_closed` attributes of child sinks
    (set by GstVideoSink's bus watch / window handlers) so the client can end
    the session on a pipeline error or a closed viewer window.
    """

    def __init__(self, sinks, logger=None):
        self.sinks = list(sinks)
        self.log = logger or log
        self._fatal = None

    @property
    def fatal(self):
        if self._fatal:
            return self._fatal
        for sink in self.sinks:  # live: a pipeline error must end the session now
            child_fatal = getattr(sink, "fatal", None)
            if child_fatal:
                self._fatal = child_fatal
                return child_fatal
        return None

    @property
    def user_closed(self):
        return any(getattr(s, "user_closed", False) for s in self.sinks)

    def write(self, chunk: bytes):
        alive = []
        for sink in self.sinks:
            child_fatal = getattr(sink, "fatal", None)
            if child_fatal and not self._fatal:
                # capture before write() disables the failed sink
                self._fatal = child_fatal
            try:
                sink.write(chunk)
                alive.append(sink)
            except Exception as exc:
                self.log.error("Video sink %s failed (%s) -- disabling it",
                               type(sink).__name__, exc)
        self.sinks = alive

    def close(self):
        for sink in self.sinks:
            try:
                sink.close()
            except Exception as exc:
                self.log.debug("Error closing sink %s: %s", type(sink).__name__, exc)
        self.sinks = []


class AudioClient:
    """Second TCP connection that plays the master's audio (speaker role).

    Wire (audio_protocol.md ROUND 2, static-confirmed vs spacedeskService.exe
    2.2.34 -- not yet live-verified): connect to the SAME port as the display
    connection and send the normal 462B IDENTIFICATION with clientType=3
    (SPEAKER) at header offset 16. The server answers with NO handshake:
    type-14 packets (raw PCM, format in each 128B header) start flowing.
    PING is answered with PONG; we send nothing else. The speaker receiver
    accepts inbound types {1,6,7,9..13}, so stop() just closes the socket --
    sending DISCONNECT (type 8) would be rejected.

    Threading: one worker thread owns the socket AND the audio pipeline
    (create/push/close), so no GStreamer calls race. start() spawns it,
    stop() unblocks the receiver and joins. A dropped connection is retried
    with a progressive backoff (base `reconnect_interval` x 2**(n-1), capped
    at AUDIO_RECONNECT_MAX; a session that delivered at least one packet
    resets the ladder) while audio stays enabled; a server DISCONNECT or a
    fatal pipeline error disables audio permanently (the
    server does "existing audio speaker instance found -- disconnecting"
    when another viewer takes the speaker, and reconnecting would fight it).
    """

    def __init__(self, host: str, port: int = DEFAULT_PORT,
                 width: int = 1920, height: int = 1080,
                 fps: int = DEFAULT_FPS, quality: int = 80,
                 hostname: str = None, connect_timeout: float = CONNECT_TIMEOUT,
                 reconnect_interval: float = 2.0,
                 idle_timeout: float = AUDIO_IDLE_TIMEOUT,
                 sink_factory=None, logger=None):
        self.host = host
        self.port = port
        # IDENTIFICATION display fields -- sent unchanged ("sama persis"),
        # the speaker route only looks at clientType@16
        self.width, self.height, self.fps, self.quality = width, height, fps, quality
        self.hostname = hostname or socket.gethostname()
        self.connect_timeout = connect_timeout
        self.reconnect_interval = reconnect_interval
        self.idle_timeout = idle_timeout
        self.sink_factory = sink_factory  # test seam: () -> sink with open/write/close
        self.log = logger or log
        self.sink = None
        self.packets = 0  # type-14 packets received (across reconnects)
        self.caps_str = None  # last audio format, e.g. "S16LE 2ch 48000Hz"
        self.connected = False
        self._stop = threading.Event()
        self._thread = None
        self._sock = None

    # -- lifecycle -----------------------------------------------------------

    def start(self):
        """Spawn the worker thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_forever,
                                        name="spacedesk-audio", daemon=True)
        self._thread.start()

    def stop(self):
        """Clean stop: signal, force-unblock the receiver, join the worker.

        The worker closes its own audio pipeline (pipeline NULL + socket
        close happen before the join returns). Idempotent.
        """
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() \
                and threading.current_thread() is not thread:
            thread.join(5.0)

    def snapshot(self):
        """Pure-read state for the Stats overlay (no reset, GUI-thread safe)."""
        return {"connected": self.connected,
                "caps_str": self.caps_str,
                "packets": self.packets}

    # -- worker --------------------------------------------------------------

    def _run_forever(self):
        # Progressive backoff: a failed session that delivered NO packet
        # doubles the wait (capped at AUDIO_RECONNECT_MAX); a session that
        # actually streamed resets the ladder, so a real death right after a
        # working session still reconnects at the base interval.
        attempt = 0
        try:
            while not self._stop.is_set():
                packets_before = self.packets
                error = None
                try:
                    if self._session():
                        break  # permanent end (server DISCONNECT / fatal sink)
                except (ConnectionError, OSError) as exc:
                    if self._stop.is_set():
                        break
                    error = exc
                except Exception as exc:
                    self.log.error("Audio disabled (%s: %s)", type(exc).__name__, exc)
                    break
                attempt = attempt + 1 if self.packets == packets_before else 1
                delay = audio_backoff_delay(self.reconnect_interval, attempt)
                if error is not None:
                    self.log.warning("Audio connection lost (%s) -- reconnecting "
                                     "in %gs", error, delay)
                if self._stop.is_set():
                    break
                self._stop.wait(delay)
        finally:
            self._close_sink()
            self.log.info("Audio client stopped (%d type-14 packets received)",
                          self.packets)

    def _session(self):
        """One TCP session. Returns True when audio must NOT be retried."""
        self.log.info("Audio: connecting to %s:%d (IDENTIFICATION clientType=3 "
                      "SPEAKER)", self.host, self.port)
        sock = socket.create_connection((self.host, self.port),
                                        timeout=self.connect_timeout)
        self._sock = sock
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            proto = SpacedeskProtocol(sock, self.log)
            cs = build_connection_start(self.width, self.height, self.quality,
                                        self.fps, self.hostname,
                                        client_type=CLIENT_TYPE_SPEAKER)
            proto.send_raw(cs, "CONNECTION_START (speaker)")
            self.connected = True
            self.log.info("Speaker identification sent -- no handshake expected, "
                          "type-14 PCM starts when the master plays audio")
            last_rx = time.monotonic()
            while not self._stop.is_set():
                sock.settimeout(1.0)  # tick keeps stop() responsive
                try:
                    ptype, payload, header = proto.recv_packet()
                except socket.timeout:
                    # Silence sends NO packets (RE round 3) -- it is a legal
                    # state, not a dead connection: only reconnect on the idle
                    # timer when the caller explicitly enabled one.
                    if self.idle_timeout and \
                            time.monotonic() - last_rx > self.idle_timeout:
                        raise ConnectionError(
                            "no audio data for %ds" % self.idle_timeout) from None
                    continue
                except (ConnectionError, OSError):
                    if self._stop.is_set():
                        return True
                    raise
                last_rx = time.monotonic()

                if ptype == PacketType.PING:
                    proto.send_raw(build_pong(), "PONG")
                elif ptype == PacketType.AUDIO_DATA:
                    self.packets += 1
                    channels, rate, bits, nbytes = parse_audio_header(header)
                    self.caps_str = "S%dLE %dch %dHz" % (bits, channels, rate)
                    if nbytes != len(payload):
                        self.log.debug("type-14 header says %d PCM bytes, "
                                       "received %d", nbytes, len(payload))
                    if self.packets == 1 or self.packets % 500 == 0:
                        self.log.info("Audio packet #%d: %d ch, %d Hz, %d bits, "
                                      "%d B PCM", self.packets, channels, rate,
                                      bits, len(payload))
                    if self.sink is None:
                        self.sink = self._make_sink()
                    self.sink.write(payload, channels, rate, bits)
                elif ptype == PacketType.DISCONNECT:
                    self.log.warning("Server DISCONNECT on the audio connection "
                                     "(another viewer may have taken the speaker) "
                                     "-- audio disabled")
                    return True
                else:
                    self.log.info("Audio connection: ignoring %s packet "
                                  "(payload %d bytes)", packet_type_name(ptype),
                                  len(payload))
                fatal = getattr(self.sink, "fatal", None)
                if fatal:
                    self.log.error("Audio sink fatal (%s) -- audio disabled", fatal)
                    return True
        finally:
            self.connected = False
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass
            self._close_sink()  # per-session teardown (fresh pipeline on reconnect)
        return False

    def _make_sink(self):
        factory = self.sink_factory or GstAudioSink
        try:
            sink = factory()
            sink.open()
            return sink
        except Exception as exc:
            raise RuntimeError("cannot open the audio sink (%s: %s) -- install "
                               "python3-gst-1.0 + gstreamer1.0-plugins-base/good, "
                               "or run without audio" % (type(exc).__name__, exc)
                               ) from None

    def _close_sink(self):
        sink, self.sink = self.sink, None
        if sink is None:
            return
        try:
            sink.close()
        except Exception as exc:
            self.log.debug("Error closing audio sink: %s", exc)


# ---------------------------------------------------------------------------
# "Stats for nerds" overlay text (pure formatting -- unit-testable)
# ---------------------------------------------------------------------------

def _stats_num(value, fmt="%.1f"):
    """Format one stat value; missing/non-numeric values become '-'."""
    try:
        return fmt % value
    except (TypeError, ValueError):
        return "-"


def _link_text(mbps):
    """Throughput for display: above 1 Gbps (loopback / fast LAN) the number
    only reflects scheduler noise, so say '>1000'."""
    if mbps is None:
        return "-"
    return ">1000" if mbps >= 1000 else "%.0f" % mbps


def format_stats_for_nerds(info: dict) -> str:
    """Render the viewer's 'Stats for nerds' overlay text (Chrome Remote
    Desktop style, one short line per topic). Pure and total: missing or
    None keys render as '-' and this NEVER raises. stream_fps/mbps are supplied
    by the caller (ViewerWindow computes the deltas between its own ticks).

    How to read it: Stream fps = what the network delivers; Decode fps = what
    the decoder produces; Display fps = what reaches the screen. A lower
    Decode than Stream = decoder (CPU) bottleneck; Display lower than Decode
    (and `dropped` growing) = render bottleneck; large Frame gap p90/max with
    enough fps = network/Wi-Fi jitter. Frame gap is the time BETWEEN frames,
    not end-to-end latency (the protocol carries no timestamps).
    Network line (meaningful while the screen is moving): ack->frame = our ACK
    until the next frame arrives = RTT + the server's encode time; xfer = time
    to receive one frame's bytes; link = the throughput really delivered. Big
    xfer / low link = the connection is the limit; big ack->frame with a fast
    link (and a small ping) = the server (encoder/CPU) is the limit.
    """
    info = info if isinstance(info, dict) else {}
    try:
        gap = info.get("last_gap_seconds")
        gap_ms = gap * 1000 if isinstance(gap, (int, float)) else None

        def size_text(value):
            if (isinstance(value, (tuple, list)) and len(value) == 2
                    and all(isinstance(v, int) for v in value)):
                return "%dx%d" % (value[0], value[1])
            return "-"

        audio = info.get("audio")
        if isinstance(audio, dict):
            state = audio.get("connected")
            audio_text = " | ".join((
                "connected" if state else
                "disconnected" if state is not None else "-",
                audio.get("caps_str") or "-",
                "%s pkt" % _stats_num(audio.get("packets"), "%d")))
        else:
            audio_text = "-"

        return "\n".join((
            "Resolution  %sx%s requested -> %s actual" % (
                _stats_num(info.get("width"), "%d"),
                _stats_num(info.get("height"), "%d"),
                size_text(info.get("video_size"))),
            "Stream      %s fps | %s Mbps" % (_stats_num(info.get("stream_fps")),
                                              _stats_num(info.get("mbps"))),
            "Decode      %s fps (%s, sink %s)" % (
                _stats_num(info.get("decoded_fps")),
                info.get("decoder_name") or "-",
                info.get("sink_kind") or "-"),
            "Display     %s fps | dropped %s (%s/s) | queue %s/%s" % (
                _stats_num(info.get("render_fps")),
                _stats_num(info.get("dropped_total"), "%d"),
                _stats_num(info.get("dropped_per_s")),
                _stats_num(info.get("inflight"), "%d"),
                _stats_num(info.get("max_inflight"), "%d")),
            "Frame gap   now %sms | p50 %sms | p90 %sms | max %sms" % (
                _stats_num(gap_ms, "%.0f"), _stats_num(info.get("gap_p50_ms"),
                                                       "%.0f"),
                _stats_num(info.get("gap_p90_ms"), "%.0f"),
                _stats_num(info.get("gap_max_ms"), "%.0f")),
            "Network     ack->frame p50 %sms p90 %sms | xfer p50 %sms p90 %sms | "
            "throughput ~%s Mbps" % (
                _stats_num(info.get("wait_p50_ms"), "%.0f"),
                _stats_num(info.get("wait_p90_ms"), "%.0f"),
                _stats_num(info.get("xfer_p50_ms"), "%.0f"),
                _stats_num(info.get("xfer_p90_ms"), "%.0f"),
                _link_text(info.get("link_mbps"))),
            "Backpressure sink.write avg %sms | max %sms" % (
                _stats_num(info.get("write_avg_ms")),
                _stats_num(info.get("write_max_ms"), "%.0f")),
            "Audio       %s" % audio_text,
            "Session     v%s | %ss | %s frames | ACK %s" % (
                info.get("version") or "-",
                _stats_num(info.get("uptime_seconds"), "%.0f"),
                _stats_num(info.get("frames"), "%d"),
                info.get("ack_mode") or "-"),
        ))
    except Exception:  # belt and braces: the overlay must never raise
        return "Stats unavailable"


def make_sinks(args):
    """Build sinks from CLI flags: GStreamer live view and/or --save-stream.

    A failing --save-stream path is fatal: already-open sinks are closed and
    SystemExit(1) is raised with an actionable message (no traceback).
    """
    sinks = []
    try:
        gst = GstVideoSink(args.width, args.height, args.fps,
                           windowed=getattr(args, "windowed", False),
                           decoder=getattr(args, "decoder", "auto"),
                           sink=getattr(args, "sink", "auto"))
        gst.open()
        sinks.append(gst)
    except Exception as exc:
        if isinstance(exc, (ImportError, ValueError)):  # missing gi / typelib
            log.warning("GStreamer/PyGObject not available (%s: %s) -- no live "
                        "video window.", type(exc).__name__, exc)
            log.warning("On Linux Mint install with: sudo apt install python3-gi "
                        "python3-gst-1.0 gstreamer1.0-libav gstreamer1.0-gtk3")
        else:  # installed, but the window could not be created at runtime
            log.warning("Live video window could not be created (%s: %s) -- "
                        "continuing without one. DISPLAY=%r WAYLAND_DISPLAY=%r: "
                        "run this from a desktop session (not plain SSH) and check "
                        "gstreamer1.0-gtk3 is installed.", type(exc).__name__, exc,
                        os.environ.get("DISPLAY"), os.environ.get("WAYLAND_DISPLAY"))
    if getattr(args, "save_stream", None):
        file_sink = FileSink(args.save_stream)
        try:
            file_sink.open()
        except OSError as exc:
            for opened in sinks:  # e.g. the Gst window is already up -- close it
                try:
                    opened.close()
                except Exception:
                    pass
            raise SystemExit(
                "Cannot write stream file %r: %s -- check the path and "
                "permissions (exiting)" % (args.save_stream, exc))
        sinks.append(file_sink)
        log.info("Writing raw H.264 (Annex-B) stream to %r", args.save_stream)
    if not sinks:
        log.warning("No video sink: frames will be discarded but still ACKed "
                    "(use --save-stream to keep them).")
        sinks.append(DiscardSink())
    return sinks


# ---------------------------------------------------------------------------
# GTK3 GUI: control panel + fullscreen view-only viewer
# ---------------------------------------------------------------------------

def gui_usable() -> bool:
    """True when the GTK3 GUI can run here (display + PyGObject available)."""
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return False
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        return True
    except Exception:
        return False


PREFS_PATH = os.path.join(os.path.expanduser("~"), ".config", "spacedesk-client",
                          "prefs.json")


def load_prefs() -> dict:
    """Load saved GUI preferences (JSON, stdlib -- no GSettings schema needed).

    Missing/corrupt file just returns {} (defaults win).
    """
    try:
        with open(PREFS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        log.debug("No saved preferences (%s) -- using defaults", exc)
        return {}


def save_prefs(prefs: dict):
    """Atomically persist GUI preferences (tmp file + os.replace)."""
    try:
        os.makedirs(os.path.dirname(PREFS_PATH), exist_ok=True)
        tmp = PREFS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(prefs, fh)
        os.replace(tmp, PREFS_PATH)
    except OSError as exc:
        log.debug("Cannot save preferences to %s: %s", PREFS_PATH, exc)


# ---------------------------------------------------------------------------
# Decoder+sink pairing memory and audio backoff (pure helpers, unit-testable
# headless -- no gi/GStreamer import here)
# ---------------------------------------------------------------------------

FAILED_PAIRS_KEY = "failed_pairs"


def failed_pair_key(decoder, sink_kind):
    """Memory key of one decoder+sink combination, e.g. 'avdec_h264+gl'."""
    return "%s+%s" % (decoder, sink_kind)


def parse_failed_pairs(prefs):
    """Tolerant read of the failed_pairs pref: list of 'decoder+sink' strings
    (junk in prefs.json never raises, missing key -> [])."""
    if not isinstance(prefs, dict):
        return []
    raw = prefs.get(FAILED_PAIRS_KEY)
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, str) and item]


def remember_failed_pair(prefs, decoder, sink_kind):
    """Record one failed decoder+sink combination (in place, deduplicated).
    Returns True when the memory changed. Never touches the legacy
    video_sink/decoder keys -- those stay explicit user/old-build overrides."""
    if not isinstance(prefs, dict) or not decoder or not sink_kind:
        return False
    key = failed_pair_key(decoder, sink_kind)
    pairs = parse_failed_pairs(prefs)
    if key in pairs:
        return False
    pairs.append(key)
    prefs[FAILED_PAIRS_KEY] = pairs
    return True


def pick_auto_pairing(failed_pairs, gui, decoder="avdec_h264"):
    """GUI pairing decision -> (decoder, sink_kind). GL only for the CPU
    decoder, and only while its gl pairing has not failed before; a VA
    decoder never gets GL here (GL+VA breaks on some Intel GPUs -- same
    intent as the _make_video_sink guard, which still protects the CLI's
    'auto'); no GUI -> gtksink."""
    if (not gui or GstVideoSink._is_va_decoder(decoder)
            or failed_pair_key(decoder, "gl") in set(failed_pairs or ())):
        return (decoder, "gtk")
    return (decoder, "gl")


def audio_backoff_delay(base, attempt, cap=None):
    """Progressive reconnect delay: base * 2**(attempt-1), capped at
    AUDIO_RECONNECT_MAX (cap=None = the module default)."""
    limit = AUDIO_RECONNECT_MAX if cap is None else cap
    return min(base * 2 ** max(0, attempt - 1), limit)


def run_gui(args):
    """GTK3 control panel + fullscreen view-only viewer (no input forwarding).

    Threading model: Gtk stays on the MAIN thread (panel + viewer windows);
    the network client runs in a worker thread; network -> UI goes through
    GLib.idle_add.
    """
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    class ControlPanel(Gtk.Window):
        """Main window: host list (discovery + manual), settings, [Connect]."""

        def __init__(self):
            super().__init__(
                title="spacedesk Client v%s (unofficial, clean-room)"
                % __version__)
            self.set_border_width(10)
            self.set_default_size(560, 460)
            self.connect("delete-event", self.on_delete)
            self._viewer = None
            self._scanning = False
            self._prefs = load_prefs()
            # legacy remembered fallbacks (written by 0.4.9 and older): honored
            # as explicit overrides, never written again by the automatic
            # fallback below (that uses failed_pairs now)
            self._legacy_gtk = self._prefs.get("video_sink") == "gtk"
            self._legacy_sw = self._prefs.get("decoder") == "avdec_h264"
            self._failed_pairs = parse_failed_pairs(self._prefs)
            self.audio_enabled = bool(self._prefs.get("audio_enabled", False))

            screen = Gdk.Screen.get_default()
            self.native_w = screen.get_width() if screen else 1920
            self.native_h = screen.get_height() if screen else 1080

            grid = Gtk.Grid(column_spacing=8, row_spacing=8)

            # -- host list + manual entry + scan
            self.host_store = Gtk.ListStore(str, str, int)  # label, ip, port
            self.host_view = Gtk.TreeView(model=self.host_store)
            for idx, title in ((0, "Server"), (1, "Address")):
                cell = Gtk.CellRendererText()
                col = Gtk.TreeViewColumn(title, cell, text=idx)
                col.set_resizable(True)
                self.host_view.append_column(col)
            self.host_selection = self.host_view.get_selection()
            self.host_selection.set_mode(Gtk.SelectionMode.SINGLE)
            host_scroll = Gtk.ScrolledWindow()
            host_scroll.set_size_request(380, 110)
            host_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            host_scroll.set_shadow_type(Gtk.ShadowType.IN)
            host_scroll.add(self.host_view)
            self.scan_btn = Gtk.Button(label="Scan")
            self.scan_btn.connect("clicked", self.on_scan)
            self.host_entry = Gtk.Entry()
            self.host_entry.set_placeholder_text("manual host IP, e.g. 192.168.1.10")
            host_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            host_box.pack_start(host_scroll, True, True, 0)
            manual_row = Gtk.Box(spacing=6)
            manual_row.pack_start(Gtk.Label(label="Host IP:"), False, False, 0)
            manual_row.pack_start(self.host_entry, True, True, 0)
            manual_row.pack_start(self.scan_btn, False, False, 0)
            host_box.pack_start(manual_row, False, False, 0)
            grid.attach(Gtk.Label(label="Server:"), 0, 0, 1, 1)
            grid.attach(host_box, 1, 0, 1, 1)

            # -- resolution + scale
            self.res_store = Gtk.ListStore(str, int, int)  # label, w, h (-1 = custom)
            self.res_store.append(["Laptop native (%dx%d)"
                                   % (self.native_w, self.native_h),
                                   self.native_w, self.native_h])
            self.res_store.append(["Custom…", -1, -1])
            self.res_combo = Gtk.ComboBox(model=self.res_store)
            res_cell = Gtk.CellRendererText()
            self.res_combo.pack_start(res_cell, True)
            self.res_combo.add_attribute(res_cell, "text", 0)
            self.res_combo.set_active(0)
            self.res_combo.connect("changed", self._on_res_changed)
            self.w_spin = Gtk.SpinButton.new_with_range(640, 7680, 2)
            self.h_spin = Gtk.SpinButton.new_with_range(480, 4320, 2)
            self.w_spin.set_value(1920)
            self.h_spin.set_value(1080)
            for spin in (self.w_spin, self.h_spin):
                spin.connect("value-changed", lambda *_: self._update_scale_label())
            self.custom_box = Gtk.Box(spacing=6)
            self.custom_box.pack_start(Gtk.Label(label="W"), False, False, 0)
            self.custom_box.pack_start(self.w_spin, True, True, 0)
            self.custom_box.pack_start(Gtk.Label(label="H"), False, False, 0)
            self.custom_box.pack_start(self.h_spin, True, True, 0)
            self.custom_box.set_sensitive(False)
            grid.attach(Gtk.Label(label="Resolution:"), 0, 1, 1, 1)
            grid.attach(self.res_combo, 1, 1, 1, 1)
            grid.attach(self.custom_box, 1, 2, 1, 1)

            self.scale_combo = Gtk.ComboBoxText()
            for pct in (50, 75, 100, 125, 150):
                self.scale_combo.append_text("%d%%" % pct)
            self.scale_combo.set_active(2)  # 100%
            self.scale_combo.connect("changed", lambda *_: self._update_scale_label())
            grid.attach(Gtk.Label(label="Scale:"), 0, 3, 1, 1)
            grid.attach(self.scale_combo, 1, 3, 1, 1)

            self.fps_combo = Gtk.ComboBoxText()
            for label in ("Auto (0)", "30", "60"):
                self.fps_combo.append_text(label)
            self.fps_combo.set_active(1)  # 30
            self.fps_combo.connect("changed", lambda *_: self._update_scale_label())
            grid.attach(Gtk.Label(label="FPS:"), 0, 4, 1, 1)
            grid.attach(self.fps_combo, 1, 4, 1, 1)

            self.quality_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            self.quality_scale.set_value(80)
            self.quality_scale.set_digits(0)
            grid.attach(Gtk.Label(label="Quality:"), 0, 5, 1, 1)
            grid.attach(self.quality_scale, 1, 5, 1, 1)

            self.comp_combo = Gtk.ComboBoxText()
            self.comp_values = [COMPRESSION_H264]
            self.comp_combo.append_text("H.264 (verified)")
            if MJPEG_VERIFIED:
                self.comp_values.append(COMPRESSION_JPEG)
                self.comp_combo.append_text("MJPEG (verified live)")
            self.comp_combo.set_active(0)
            grid.attach(Gtk.Label(label="Compression:"), 0, 6, 1, 1)
            grid.attach(self.comp_combo, 1, 6, 1, 1)

            self.scale_label = Gtk.Label(label="")
            self._update_scale_label()
            grid.attach(self.scale_label, 1, 7, 1, 1)

            self.connect_btn = Gtk.Button(label="Connect")
            self.connect_btn.connect("clicked", self.on_connect)
            self.status_label = Gtk.Label(label="idle")
            grid.attach(self.connect_btn, 0, 8, 1, 1)
            grid.attach(self.status_label, 1, 8, 1, 1)

            # bottom-right version stamp: makes deployed builds identifiable
            # at a glance (grey via markup -- no CSS needed)
            version_label = Gtk.Label()
            version_label.set_markup('<span foreground="grey">v%s</span>'
                                     % __version__)
            version_label.set_halign(Gtk.Align.END)
            grid.attach(version_label, 1, 9, 1, 1)

            self.add(grid)

        # -- helpers -------------------------------------------------------
        def _on_res_changed(self, *_):
            """Enable the W/H fields only for the "Custom…" preset."""
            treeiter = self.res_combo.get_active_iter()
            custom = (treeiter is not None
                      and self.res_store[treeiter][1] < 0)
            self.custom_box.set_sensitive(custom)
            self._update_scale_label()

        def _effective_resolution(self):
            treeiter = self.res_combo.get_active_iter()
            if treeiter is None:
                treeiter = self.res_store.get_iter_first()
            w, h = self.res_store[treeiter][1], self.res_store[treeiter][2]
            if w < 0:  # Custom...
                w, h = int(self.w_spin.get_value()), int(self.h_spin.get_value())
            pct = (50, 75, 100, 125, 150)[max(0, self.scale_combo.get_active())]
            return apply_scale(w, h, pct)

        def _update_scale_label(self):
            width, height = self._effective_resolution()
            fps = (0, 30, 60)[max(0, self.fps_combo.get_active())]
            self.scale_label.set_text("→ %dx%d @ %s fps"
                                      % (width, height, "auto" if fps == 0 else fps))

        def _selected_host(self):
            model, treeiter = self.host_selection.get_selected()
            if treeiter is not None:
                return model[treeiter][1]  # ip column
            return self.host_entry.get_text().strip() or None

        def set_status(self, text):
            self.status_label.set_text(text)

        def on_delete(self, *_args):
            if self._viewer is not None:
                self._viewer.stop_session()
            Gtk.main_quit()
            return False

        # -- actions -------------------------------------------------------
        def on_scan(self, _btn):
            if self._scanning:
                return
            self._scanning = True
            self.scan_btn.set_sensitive(False)
            self.set_status("scanning (UDP broadcast, ~%gs) ..." % DISCOVER_DURATION)

            def worker():
                servers, err = [], None
                try:
                    servers = discover_servers(timeout=DISCOVER_DURATION)
                except Exception as exc:
                    err = str(exc)
                GLib.idle_add(self._scan_done, servers, err)

            threading.Thread(target=worker, name="spacedesk-discover",
                             daemon=True).start()

        def _scan_done(self, servers, err):
            self._scanning = False
            self.scan_btn.set_sensitive(True)
            self.host_store.clear()
            if err:
                self.set_status("scan failed: %s" % err)
            elif servers:
                for ip, hostname, port in servers:
                    self.host_store.append(["%s (%s:%d)" % (hostname, ip, port),
                                            ip, port])
                self.host_selection.select_path(Gtk.TreePath.new_first())
                self.set_status("%d server(s) found" % len(servers))
            else:
                self.set_status("no server found -- enter the host IP manually")

        def on_connect(self, _btn):
            if self._viewer is not None:
                return
            host = self._selected_host()
            if not host:
                self.set_status("select a discovered server or enter a host IP")
                return
            width, height = self._effective_resolution()
            fps = (0, 30, 60)[max(0, self.fps_combo.get_active())]
            quality = int(self.quality_scale.get_value())
            comp = self.comp_values[max(0, self.comp_combo.get_active())]
            codec = "mjpeg" if comp == COMPRESSION_JPEG else "h264"
            cli_dec = getattr(args, "decoder", "auto")
            # "auto" always means avdec_h264 now (VA is opt-in via --decoder);
            # the legacy remembered "decoder" key applies only to a CLI auto
            # and is a no-op there (it can only record avdec_h264 itself)
            decoder_pref = cli_dec if cli_dec != "auto" else "avdec_h264"
            cli_sink = getattr(args, "sink", "auto")
            if cli_sink != "auto":
                sink_pref = cli_sink
            elif self._legacy_gtk:
                sink_pref = "gtk"
            else:
                # decoder-aware pairing: a VA decoder (and any decoder whose
                # gl pairing failed before) gets gtksink, the rest GL
                sink_pref = pick_auto_pairing(self._failed_pairs, gui=True,
                                              decoder=decoder_pref)[1]
            log.info("Viewer options: sink=%s | decoder=%s | ack=%s",
                     sink_pref, decoder_pref, getattr(args, "ack_mode", "late"))
            try:
                self._viewer = ViewerWindow(
                    self, host, width, height, fps, quality, comp, codec,
                    audio_enabled=self.audio_enabled, sink_pref=sink_pref,
                    decoder_pref=decoder_pref,
                    ack_mode=getattr(args, "ack_mode", "late"))
            except Exception as exc:
                self._viewer = None
                self._error_dialog("Cannot start viewer: %s" % exc)
                return
            self.connect_btn.set_sensitive(False)
            self.set_status("connecting to %s ..." % host)
            try:
                self._viewer.start()
            except Exception as exc:
                viewer, self._viewer = self._viewer, None
                try:
                    viewer.sink.close()  # tear down a half-started pipeline
                except Exception:
                    pass
                viewer.destroy()
                self.connect_btn.set_sensitive(True)
                if (self._try_gl_fallback(viewer, str(exc))
                        or self._try_decoder_fallback(viewer, str(exc))):
                    return
                self._error_dialog("Cannot start viewer: %s" % exc)
                self.set_status("viewer failed")

        def _try_gl_fallback(self, viewer, reason):
            """GL sink failed (driver/context): retry with gtksink and
            remember the failed decoder+gl pair. Not done when the user
            forced --sink gl (a legacy video_sink=gtk session never has a
            gl sink, so the sink_kind guard covers it)."""
            if (getattr(args, "sink", "auto") == "gl"
                    or getattr(viewer.sink, "sink_kind", None) != "gl"):
                return False
            log.warning("GL video sink failed (%s) -- retrying with gtksink "
                        "and remembering %s+gl", reason,
                        viewer.sink.decoder_name)
            remember_failed_pair(self._prefs, viewer.sink.decoder_name, "gl")
            save_prefs(self._prefs)
            self._failed_pairs = parse_failed_pairs(self._prefs)
            self.set_status("GL sink failed -- retrying with gtksink")
            GLib.idle_add(self._retry_connect)
            return True

        def _try_decoder_fallback(self, viewer, reason):
            """A HARDWARE decoder failed (opened but never delivered / errored):
            retry once with avdec_h264 and remember it. Not done when the user
            forced a decoder with --decoder."""
            sink = viewer.sink
            # Evidence the DECODER is to blame: it said so (decoder_failed /
            # error from 'dec' / decode-failure warnings) -- or the sink is not
            # GL AND the fatal did not come from the sink element itself (named
            # 'out'): e.g. "Output widget was destroyed" at window close is the
            # sink's own death, seen live (2026-11-02) to misblame vaapih264dec
            # and permanently remember avdec_h264. GStreamer often reports
            # decoder trouble from an upstream element such as 'src'.
            blamed = (sink.decoder_failed or sink.fatal_src == "dec"
                      or sink._bad_warns > 0
                      or (sink.sink_kind != "gl" and sink.fatal_src != "out"))
            if (self._legacy_sw or getattr(args, "decoder", "auto") != "auto"
                    or not sink._is_va_decoder(getattr(sink, "decoder_name", None))
                    or not blamed):
                return False
            log.warning("Hardware decoder %s failed (%s) -- retrying with the "
                        "software decoder avdec_h264 and remembering that choice",
                        sink.decoder_name, reason)
            remember_failed_pair(self._prefs, sink.decoder_name,
                                 getattr(sink, "sink_kind", None) or "gtk")
            save_prefs(self._prefs)
            self._failed_pairs = parse_failed_pairs(self._prefs)
            self.set_status("hardware decoder failed -- retrying with software decode")
            GLib.idle_add(self._retry_connect)
            return True

        def _retry_connect(self):
            self.on_connect(None)
            return False

        def on_viewer_closed(self, viewer, error=None):
            if self._viewer is viewer:
                self._viewer = None
            self.connect_btn.set_sensitive(True)
            if error and "pipeline error" in error:
                # a dead decoder first (it also kills GL sessions), then GL itself
                if (self._try_decoder_fallback(viewer, error)
                        or self._try_gl_fallback(viewer, error)):
                    return
            if error:
                self.set_status("disconnected: %s" % error)
                self._error_dialog(error)
            else:
                self.set_status("disconnected")

        def _error_dialog(self, message):
            dialog = Gtk.MessageDialog(transient_for=self, modal=True,
                                       message_type=Gtk.MessageType.ERROR,
                                       buttons=Gtk.ButtonsType.OK, text=message)
            dialog.run()
            dialog.destroy()

    class ViewerWindow(Gtk.Window):
        """Fullscreen second-screen window (VIEW-ONLY): video + an overlay row
        (Stats / Audio / Stop) that appears when the mouse moves + a "Stats for
        nerds" overlay (top-left, 1 s tick). Esc stops. No mouse or keyboard
        event is ever sent to the master."""

        def __init__(self, panel, host, width, height, fps, quality,
                     compression, codec, audio_enabled=False,
                     sink_pref="auto", decoder_pref="auto", ack_mode="late"):
            super().__init__(
                title="spacedesk viewer v%s -- %s (Esc = stop)"
                % (__version__, host))
            self.panel = panel
            self.host = host
            self.codec = codec
            self.width, self.height, self.fps, self.quality = width, height, fps, quality
            self.closing = False
            self.connected = False
            self._audio = None
            self._stats_id = 0       # GLib source id of the 1 s stats tick
            self._stats_prev = None  # (monotonic, frames, total_bytes)
            self._stats_err_logged = False
            self._toolbar_timer = 0  # GLib source id of the 1 s toolbar/cursor idle tick
            self._last_activity = time.monotonic()  # last pointer movement
            self._end_reason = None  # who/what ended the session (logged at the end)

            self.overlay = Gtk.Overlay()
            self.add(self.overlay)

            self.sink = GstVideoSink(width, height, fps,
                                     embed_target=self.overlay, codec=codec,
                                     decoder=decoder_pref, sink=sink_pref)
            self.client = SpacedeskClient(host, width=width, height=height,
                                          fps=fps, quality=quality,
                                          compression=compression,
                                          sink=SinkGroup([self.sink]),
                                          ack_mode=ack_mode)

            # overlay controls: [x] Stats  [x] Audio  [Stop] -- top-right row
            self.stats_check = Gtk.CheckButton(label="Stats")
            self.stats_check.set_active(bool(load_prefs().get("stats_overlay",
                                                              True)))
            self.stats_check.set_tooltip_text(
                "Show the 'Stats for nerds' overlay (top-left, 1 s refresh)")
            self.stats_check.connect("toggled", self.on_stats_toggled)
            self.audio_check = Gtk.CheckButton(label="Audio")
            self.audio_check.set_active(audio_enabled)
            self.audio_check.set_tooltip_text(
                "Open the second (speaker) TCP connection and play the "
                "master's audio")
            self.audio_check.connect("toggled", self.on_audio_toggled)
            self.stop_btn = Gtk.Button(label="Stop")
            self.stop_btn.connect("clicked", self.on_stop_clicked)
            self.stop_box = Gtk.Box(spacing=8)
            self.stop_box.pack_start(self.stats_check, False, False, 0)
            self.stop_box.pack_start(self.audio_check, False, False, 0)
            self.stop_box.pack_start(self.stop_btn, False, False, 0)
            self.stop_box.set_halign(Gtk.Align.END)
            self.stop_box.set_valign(Gtk.Align.START)
            self.stop_box.set_margin_top(8)
            self.stop_box.set_margin_end(8)
            self.stop_box.set_opacity(0.6)

            # "Stats for nerds" overlay: monospace white text on a dark translucent
            # box, top-left over the video. Hidden widgets never show by
            # themselves (no_show_all), so start() shows label + box explicitly.
            self.stats_box = Gtk.Box()
            self.stats_box.set_halign(Gtk.Align.START)
            self.stats_box.set_valign(Gtk.Align.START)
            self.stats_box.set_margin_top(8)
            self.stats_box.set_margin_start(8)
            self.stats_box.set_no_show_all(True)
            self.stats_label = Gtk.Label(label="")
            self.stats_label.set_selectable(False)
            self.stats_label.set_halign(Gtk.Align.START)
            self.stats_label.set_valign(Gtk.Align.START)
            self.stats_box.pack_start(self.stats_label, False, False, 0)
            try:
                css = Gtk.CssProvider()
                css.load_from_data(
                    b".stats-box { background-color: rgba(0,0,0,0.70); "
                    b"border-radius: 4px; padding: 6px 10px; } "
                    b".stats-label { color: #ffffff; font-family: monospace; "
                    b"font-size: 11px; }")
                self.stats_box.get_style_context().add_class("stats-box")
                self.stats_label.get_style_context().add_class("stats-label")
                # provider_for_screen: a provider added to ONE widget's context
                # only styles that widget, not the box/label inside the overlay
                Gtk.StyleContext.add_provider_for_screen(
                    Gdk.Screen.get_default(), css,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            except Exception as exc:
                log.debug("Stats overlay CSS unavailable (%s) -- plain label", exc)

            # 0.4.11 anti-flicker: each overlay child goes into its own
            # windowed EventBox.  GL video frames bypass GTK3's cairo double
            # buffering and repaint everything sharing the toplevel surface
            # at frame rate (the 0.4.10 flicker); a real X window per
            # overlay physically cannot be touched by the GL paint.  start()
            # forces the windows native (GTK3 GdkWindows are client-side
            # virtual by default) via _harden_overlay_windows().
            self.stop_wrap = self._wrap_overlay_child(self.stop_box)
            self.stats_wrap = self._wrap_overlay_child(self.stats_box)
            # the translucent background now belongs to the wrapper window;
            # the box itself stays background-free inside it
            self.stats_box.get_style_context().remove_class("stats-box")
            self.stats_wrap.get_style_context().add_class("stats-box")
            # show/hide of the stats overlay targets the wrapper (the CSS
            # background lives there now); no_show_all keeps show_all() from
            # popping it up before the Stats checkbox says so
            self.stats_wrap.set_no_show_all(True)
            # nothing paints the toolbar wrapper's background: transparent
            # (its X window background is set after ensure_native in start())
            self.stop_wrap.set_app_paintable(True)

        def _wrap_overlay_child(self, child):
            """Put an overlay child into a windowed EventBox, moving the
            overlay placement (aligns/margins) onto the wrapper."""
            eb = Gtk.EventBox()
            visual = Gdk.Screen.get_default().get_rgba_visual()
            if visual is not None:
                eb.set_visual(visual)  # 32-bit ARGB: translucent bgs survive
            eb.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
            eb.add(child)
            eb.set_halign(child.get_halign())
            eb.set_valign(child.get_valign())
            eb.set_margin_top(child.get_margin_top())
            eb.set_margin_start(child.get_margin_start())
            eb.set_margin_end(child.get_margin_end())
            eb.set_margin_bottom(child.get_margin_bottom())
            child.set_halign(Gtk.Align.FILL)
            child.set_valign(Gtk.Align.FILL)
            child.set_margin_top(0)
            child.set_margin_start(0)
            child.set_margin_end(0)
            child.set_margin_bottom(0)
            return eb

        # -- lifecycle -----------------------------------------------------
        def start(self):
            # pipeline + video widget must be built on the Gtk main thread
            self.sink.open()
            self.overlay.add_overlay(self.stop_wrap)
            self.overlay.add_overlay(self.stats_wrap)  # stays above the video
            # pointer events must reach the window under the stats box, or moving
            # the mouse over it would not wake the toolbar
            self.overlay.set_overlay_pass_through(self.stats_wrap, True)
            self.fullscreen()
            self.show_all()
            self.stats_label.show()  # show_all() skips no_show_all subtrees
            if self.stats_check.get_active():
                self.stats_wrap.show()
            self._harden_overlay_windows()
            self._attach_view_input()
            threading.Thread(target=self._worker, name="spacedesk-net",
                             daemon=True).start()
            if self.stats_check.get_active():
                self._stats_start()
            if self.audio_check.get_active():
                self._audio_start()

        def _harden_overlay_windows(self):
            """0.4.11: GTK3 GdkWindows are client-side (virtual) by default --
            no real X window, so the GL video still paints over the overlay
            widgets.  Force real X windows on the video and the two overlay
            wrappers (harness-verified: toplevel repaints drop from ~40/s to
            ~1/s and the overlays stop flickering), then restore the
            per-window settings that the recreation resets.  Must run after
            show_all() but before the first video frame arrives."""
            video_wrap = getattr(self.sink, "video_wrap", None)
            for wrap in (video_wrap, self.stats_wrap, self.stop_wrap):
                if wrap is None or wrap.get_window() is None:
                    continue
                try:
                    wrap.get_window().ensure_native()
                except Exception as exc:
                    log.debug("ensure_native failed (%s) -- overlays may "
                              "still flicker", exc)
            try:
                # the video window must sit below the overlay windows
                if video_wrap is not None:
                    video_wrap.get_window().lower()
            except Exception as exc:
                log.debug("video window restack failed: %s", exc)
            try:
                # ensure_native recreates the X window: re-apply transparency
                self.stop_wrap.get_window().set_background_rgba(
                    Gdk.RGBA(0, 0, 0, 0))
            except Exception as exc:
                log.debug("transparent toolbar window failed: %s", exc)

        def _worker(self):
            error = None
            try:
                self.client.connect()
                self.connected = True
                GLib.idle_add(self.panel.set_status, "streaming from %s" % self.host)
                self.client.run()
            except Exception as exc:
                if not self.closing:
                    error = str(exc)
                    log.error("Session error: %s", exc)
            finally:
                self.connected = False
                try:
                    reason = (self._end_reason or
                              ("error: %s" % error if error else "server ended the session"))
                    log.info("Session ended: %s", reason)
                    log.info("Session summary: %s | %s", self.client.summary_text(),
                             self.sink.summary_text())
                except Exception:
                    pass  # diagnostics must never break the teardown
                self._audio_stop()  # audio never outlives the viewer
                self._stats_stop()  # the 1 s tick must not outlive the window
                self.client.stop()
                self.sink.close()
                GLib.idle_add(self._finish, error)

        def _finish(self, error):
            if self._toolbar_timer:
                GLib.source_remove(self._toolbar_timer)
                self._toolbar_timer = 0
            self.destroy()
            self.panel.on_viewer_closed(self, error)
            return False  # remove the idle source

        def stop_session(self, reason="user stop"):
            """Clean stop: DISCONNECT, then the worker finalizes sink+window."""
            if self.closing:
                return
            self.closing = True
            self._end_reason = reason
            self._audio_stop()
            self._stats_stop()
            self.client.stop()
            # A frame write can block (bounded appsrc = backpressure). If the
            # worker is still alive 1.5 s later the pipeline is wedged: flush
            # it so the receive thread can finish.
            GLib.timeout_add(1500, self._abort_if_stuck)

        def _abort_if_stuck(self):
            if self.connected:
                log.warning("Receive thread still busy after stop -- "
                            "flushing the video pipeline")
                self.sink.abort()
            return False

        # -- audio ---------------------------------------------------------
        def on_audio_toggled(self, btn):
            active = btn.get_active()
            prefs = load_prefs()
            prefs["audio_enabled"] = active
            save_prefs(prefs)
            if active:
                self._audio_start()
            else:
                self._audio_stop()

        def _audio_start(self):
            if self._audio is not None or self.closing:
                return
            self._audio = AudioClient(self.host, width=self.width,
                                      height=self.height, fps=self.fps,
                                      quality=self.quality)
            self._audio.start()
            log.info("Audio client started for %s (second TCP connection)",
                     self.host)

        def _audio_stop(self):
            audio, self._audio = self._audio, None
            if audio is not None:
                # AudioClient.stop() joins its worker (up to 5 s when it sits in
                # a pending connect): never do that on the GTK thread
                threading.Thread(target=audio.stop, name="audio-stop",
                                 daemon=True).start()

        # -- toolbar + cursor: shown on pointer movement, hidden when idle ------
        TOOLBAR_IDLE_SECONDS = 4

        def _set_cursor_hidden(self, hidden):
            """Blank the local cursor over the video (it means nothing here: the
            pointer is not forwarded).  The video sits in its own X window
            (0.4.11), so its cursor must be set there as well."""
            try:
                gdk_window = self.get_window()
                if gdk_window is None:
                    return
                cursor = None
                if hidden:
                    cursor = Gdk.Cursor.new_for_display(
                        Gdk.Display.get_default(), Gdk.CursorType.BLANK_CURSOR)
                targets = [gdk_window]
                video_wrap = getattr(self.sink, "video_wrap", None)
                if video_wrap is not None:
                    vwin = video_wrap.get_window()
                    if vwin is not None:
                        targets.append(vwin)
                for win in targets:
                    win.set_cursor(cursor)
            except Exception as exc:
                log.debug("Cursor change failed: %s", exc)

        def _pointer_over_toolbar(self):
            """True while the pointer rests on the Stats/Audio/Stop row (its
            buttons consume the motion events, so the idle tick checks)."""
            try:
                gdk_window = self.get_window()
                seat = Gdk.Display.get_default().get_default_seat()
                _w, x, y, _m = gdk_window.get_device_position(seat.get_pointer())
                # an overlay child's allocation is relative to ITS OWN window;
                # translate to the toplevel's coordinates (where x, y live)
                origin = self.stop_box.translate_coordinates(self, 0, 0)
                if origin is None:
                    return False
                alloc = self.stop_box.get_allocation()
                return (origin[0] <= x <= origin[0] + alloc.width
                        and origin[1] <= y <= origin[1] + alloc.height)
            except Exception:
                return False

        def _on_pointer_activity(self, _widget, _event):
            """Motion anywhere over the viewer: wake the toolbar and the cursor.
            Called at pointer rate, so touch GTK only when the state changes."""
            self._last_activity = time.monotonic()
            if not self.stop_box.get_visible():
                self.stop_box.show()
                self._set_cursor_hidden(False)
            return False  # never consume the event

        def _toolbar_tick(self):
            if self.closing:
                self._toolbar_timer = 0  # GLib drops the source when we return False
                return False
            if (self.stop_box.get_visible()
                    and not self._pointer_over_toolbar()
                    and time.monotonic() - self._last_activity >= self.TOOLBAR_IDLE_SECONDS):
                self.stop_box.hide()
                self._set_cursor_hidden(True)
            return True

        # -- stats for nerds -----------------------------------------------
        def on_stats_toggled(self, btn):
            active = btn.get_active()
            prefs = load_prefs()
            prefs["stats_overlay"] = active
            save_prefs(prefs)
            if active:
                self.stats_label.show()
                self.stats_wrap.show()
                self._stats_start()
            else:
                self._stats_stop()
                self.stats_wrap.hide()

        def _stats_start(self):
            if self._stats_id:
                return
            self._update_stats()  # first paint without waiting a second
            self._stats_id = GLib.timeout_add_seconds(1, self._update_stats)

        def _stats_stop(self):
            if self._stats_id:
                try:
                    GLib.source_remove(self._stats_id)
                except Exception:
                    pass  # already gone (window destroyed / loop quit)
                self._stats_id = 0

        def _update_stats(self):
            """1 s tick: assemble one info dict (deltas between ticks included)
            and render it into the overlay label. Never lets an exception kill
            the tick (returns True so GLib keeps the source)."""
            try:
                now = time.monotonic()
                client = self.client.snapshot_stats()
                info = dict(client)
                info.update(self.sink.snapshot())
                # fullscreen hides the title bar, so stamp the version here too
                info["version"] = __version__
                info["audio"] = (self._audio.snapshot()
                                 if self._audio is not None else None)
                prev = self._stats_prev
                if prev is not None and now > prev[0]:
                    info["stream_fps"] = (client.get("frames", 0) - prev[1]) \
                        / (now - prev[0])
                    info["mbps"] = (client.get("total_bytes", 0) - prev[2]) \
                        * 8 / (now - prev[0]) / 1e6
                self._stats_prev = (now, client.get("frames", 0),
                                    client.get("total_bytes", 0))
                self.stats_label.set_text(format_stats_for_nerds(info))
            except Exception:
                # a stats glitch must never take the viewer down -- but say so once
                if not self._stats_err_logged:
                    self._stats_err_logged = True
                    log.warning("Stats overlay update failed (further errors "
                                "hidden)", exc_info=True)
            return True

        def on_stop_clicked(self, _btn):
            log.info("Stop button pressed -- stopping the viewer")
            self.stop_session("Stop button")

        # -- view-only input: Esc stops, nothing is sent to the master ----------
        def _attach_view_input(self):
            self.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
            self.connect("motion-notify-event", self._on_pointer_activity)
            widget = self.sink.video_widget
            if widget is not None:
                widget.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
                widget.connect("motion-notify-event", self._on_pointer_activity)
            self.connect("key-press-event", self.on_key)
            # Alt+F4 / window-manager close must end the session like Esc --
            # otherwise GTK destroys the video widget while the pipeline is
            # still PLAYING and the sink's "Output widget was destroyed" fatal
            # ends the session the ugly way (2026-11-02 incident).
            self.connect("delete-event", self.on_window_delete)
            self._last_activity = time.monotonic()  # toolbar starts visible
            self._toolbar_timer = GLib.timeout_add_seconds(1, self._toolbar_tick)

        def on_window_delete(self, _window, _event):
            self.stop_session("window closed")
            return True  # the worker finalizes: _finish() calls destroy()

        def on_key(self, _window, event):
            if event.keyval == Gdk.KEY_Escape:
                log.info("Esc pressed -- stopping the viewer")
                self.stop_session("Esc")
            return True  # every key is swallowed: nothing else reacts, nothing is forwarded

    panel = ControlPanel()
    panel.show_all()
    Gtk.main()
    return 0


# ---------------------------------------------------------------------------
# UDP discovery probe (exploration tool -- the broadcast format is UNKNOWN)
# ---------------------------------------------------------------------------

def list_ipv4_interfaces():
    """Return [(name, ip, broadcast), ...] for local IPv4 interfaces.

    Linux: SIOCGIFCONF + SIOCGIFBRDADDR ioctls (pure stdlib, no subprocess).
    Other OS / failure: getaddrinfo fallback, broadcast left empty (/24 guess
    is applied by the caller).
    """
    result = []
    try:
        import array
        import fcntl  # Linux-only; guarded so the module imports on Windows

        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # SIOCGIFCONF = 0x8912
        buf = array.array("B", b"\x00" * 4096)
        out = fcntl.ioctl(s.fileno(), 0x8912,
                          struct.pack("iL", 4096, buf.buffer_info()[0]))
        size = struct.unpack("iL", out)[0]
        data = buf.tobytes()[:size]
        step = 40  # sizeof(struct ifreq) on LP64 Linux
        for off in range(0, len(data) - step + 1, step):
            ifr = data[off:off + step]
            name = ifr[:16].split(b"\x00", 1)[0].decode("ascii", "replace")
            if struct.unpack_from("<H", ifr, 16)[0] != socket.AF_INET:
                continue
            ip = socket.inet_ntoa(ifr[20:24])
            bcast = ""
            try:
                # SIOCGIFBRDADDR = 0x8919
                res = fcntl.ioctl(s.fileno(), 0x8919, struct.pack("16s16x", ifr[:16]))
                if struct.unpack_from("<H", res, 16)[0] == socket.AF_INET:
                    bcast = socket.inet_ntoa(res[20:24])
            except OSError:
                pass
            result.append((name, ip, bcast))
        s.close()
    except Exception as exc:
        log.debug("SIOCGIFCONF enumeration failed (%s); using getaddrinfo fallback", exc)
        seen = set()
        try:
            infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        except OSError:
            infos = []
        for info in infos:
            ip = info[4][0]
            if ip not in seen and not ip.startswith("127."):
                seen.add(ip)
                result.append(("?", ip, ""))
    return result


def parse_candidates(data: bytes) -> str:
    """Best-effort interpretation of an unknown UDP payload (exploration aid)."""
    notes = []
    # spacedesk discovery-reply pattern (observed live against server 2.2.34,
    # see discover_capture.txt): 264B/308B datagram, UTF-16LE hostname @0x000,
    # u32 LE TCP reply port @0x104 (= 28252); the 308B variant adds u32s
    # 0x108=10, 0x110=4, 0x114=8, 0x118=11 (meaning unknown).
    if len(data) >= 0x108:
        (port,) = struct.unpack_from("<I", data, 0x104)
        if 1 <= port <= 65535:
            host = data[:0x104].decode("utf-16-le", errors="ignore").split("\x00")[0]
            if host:
                extra = ([struct.unpack_from("<I", data, o)[0]
                          for o in (0x108, 0x110, 0x114, 0x118)]
                         if len(data) >= 0x11c else [])
                notes.append("SPACESDESK-DISCOVERY-REPLY? hostname=%r tcp_port=%d "
                             "extra=%s" % (host, port, extra))
    if len(data) >= 8:
        ptype, psize = parse_header(data)
        notes.append("as 128B-header: type=%d payload_size=%d" % (ptype, psize))
    for run in re.findall(rb"[\x20-\x7e]{4,}", data)[:5]:
        notes.append("ascii=%r" % run.decode("ascii"))
    try:
        text = data.decode("utf-16-le", errors="ignore")
        for run in re.findall(r"[ -~]{4,}", text)[:5]:
            notes.append("utf16le=%r" % run)
    except Exception:
        pass
    for off in range(0, max(0, min(len(data), 16) - 1)):
        if struct.unpack_from("<H", data, off)[0] == DEFAULT_PORT:
            notes.append("u16==28252 @%d" % off)
    for off in range(0, max(0, min(len(data), 16) - 3)):
        if struct.unpack_from("<I", data, off)[0] == DEFAULT_PORT:
            notes.append("u32==28252 @%d" % off)
    return " | ".join(notes) if notes else "no recognizable structure"


def parse_discovery_reply(data: bytes):
    """Return (hostname, tcp_port) if the datagram matches the live-observed
    spacedesk discovery reply (UTF-16LE hostname @0x000, u32 LE TCP port
    @0x104), else None."""
    if len(data) < 0x108:
        return None
    (port,) = struct.unpack_from("<I", data, 0x104)
    host = data[:0x104].decode("utf-16-le", errors="ignore").split("\x00")[0]
    if not (1 <= port <= 65535 and host and any(ch.isprintable() for ch in host)):
        return None
    return host, port


def looks_like_discovery_reply(data: bytes) -> bool:
    """Heuristic wrapper around parse_discovery_reply()."""
    return parse_discovery_reply(data) is not None


def discover_servers(timeout: float = DISCOVER_DURATION, on_packet=None):
    """Broadcast UDP discovery probes and collect server replies.

    Shared core of the CLI --discover mode and the GUI [Scan] button.
    Returns a list of (ip, hostname, tcp_port), one entry per responding
    host (deduplicated by IP). If `on_packet` is given it is called as
    on_packet((ip, port), data) for EVERY datagram received (exploration).
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    probe.bind(("", 0))
    socks = [probe]
    wellknown = None
    try:
        wellknown = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wellknown.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        wellknown.bind(("", DEFAULT_PORT))
        socks.append(wellknown)
        log.info("Also listening on UDP %d (catches server announcements and "
                 "replies addressed to the well-known port)", DEFAULT_PORT)
    except OSError as exc:
        log.warning("Cannot listen on UDP %d (%s) -- continuing with the "
                    "ephemeral listener only", DEFAULT_PORT, exc)
        if wellknown is not None:
            wellknown.close()  # created but not bound -- do not leak it

    try:
        targets = ["255.255.255.255"]
        for name, ip, bcast in list_ipv4_interfaces():
            candidates = [bcast, ip.rsplit(".", 1)[0] + ".255" if ip else ""]  # real + /24 guess
            for t in candidates:
                if t and t not in targets:
                    targets.append(t)
            log.info("interface %s: ip=%s broadcast=%s%s", name, ip, bcast or "-",
                     " (also probing /24 guess)" if not bcast else "")

        probes = [
            ("empty datagram", b""),
            ("ASCII magic 'SPACEDESK-NET-CLIENT'", b"SPACEDESK-NET-CLIENT"),
            ("128B zero-padded ASCII magic", b"SPACEDESK-NET-CLIENT".ljust(128, b"\x00")),
            ("128B header type=0 payload=0", build_header(PacketType.CONNECTION_START, 0)),
        ]
        for target in targets:
            for label, payload in probes:
                try:
                    probe.sendto(payload, (target, DEFAULT_PORT))
                    log.info("probe -> %s:%d  [%s]  (%d bytes)", target, DEFAULT_PORT,
                             label, len(payload))
                except OSError as exc:
                    log.warning("sendto %s failed: %s", target, exc)

        log.info("Listening for UDP replies for %gs ...", timeout)
        deadline = time.monotonic() + timeout
        servers = {}  # ip -> (hostname, tcp_port)
        while time.monotonic() < deadline:
            readable, _, _ = select.select(socks, [], [], 0.5)
            for s in readable:
                try:
                    data, addr = s.recvfrom(65535)
                except OSError:
                    continue
                if on_packet is not None:
                    try:
                        on_packet(addr, data)
                    except Exception as exc:
                        log.debug("on_packet callback failed: %s", exc)
                reply = parse_discovery_reply(data)
                if reply is not None:
                    servers.setdefault(addr[0], reply)
        return [(ip, host, port) for ip, (host, port) in sorted(servers.items())]
    finally:
        for s in socks:
            s.close()


def cmd_discover(args):
    """UDP discovery probe: broadcast candidates, dump everything received."""
    log.info("UDP discovery probe -- exploration tool (broadcast format is UNKNOWN; "
             "every datagram received is dumped)")

    def on_packet(addr, data):
        print("\n=== UDP from %s:%d (local port %d, %d bytes) ==="
              % (addr[0], addr[1], DEFAULT_PORT, len(data)))
        print(hexdump(data))
        print("-- candidates: %s" % parse_candidates(data))

    found = discover_servers(timeout=DISCOVER_DURATION, on_packet=on_packet)
    print()
    if found:
        log.info("spacedesk server(s) found (discovery reply matched):")
        for ip, hostname, port in found:
            log.info("  %s (%s:%d) -- try: --host %s --port %d",
                     hostname, ip, port, ip, port)
    else:
        log.warning("No spacedesk discovery reply within %gs. Check: server "
                    "running? same subnet? firewall allows UDP/TCP %d? "
                    "Cross-VLAN/AP-isolation? -- then just use --host <ip> "
                    "directly.", DISCOVER_DURATION, DEFAULT_PORT)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _rx_thread(client: SpacedeskClient):
    try:
        client.run()
        log.info("Receive loop finished (%d frames)", client.frames)
    except Exception as exc:
        if client._stop.is_set():
            return
        client.rx_error = exc  # cmd_connect turns this into a non-zero exit code
        log.error("Receive loop stopped: %s", exc)


def cmd_connect(args):
    sinks = make_sinks(args)
    group = SinkGroup(sinks)
    width, height = apply_scale(args.width, args.height, args.scale)
    client = SpacedeskClient(args.host, port=args.port, width=width, height=height,
                             fps=args.fps, quality=args.quality, sink=group,
                             ack_echo=args.ack_echo, compression=args.compression,
                             ack_mode=getattr(args, "ack_mode", "late"))
    audio = None
    if getattr(args, "audio", False):
        audio = AudioClient(args.host, port=args.port, width=width, height=height,
                            fps=args.fps, quality=args.quality)
        audio.start()
    try:
        client.connect()  # handshake in the main thread -> errors surface cleanly
        rx = threading.Thread(target=_rx_thread, args=(client,),
                              name="spacedesk-rx", daemon=True)
        rx.start()
        while rx.is_alive():
            rx.join(0.2)  # short join keeps Ctrl+C responsive
    finally:
        if audio is not None:
            audio.stop()
        client.stop()
        group.close()
    log.info("Session summary: %s", client.summary_text())
    log.info("Session ended (%d video frames received, %d audio packets)",
             client.frames, audio.packets if audio is not None else 0)
    return 1 if getattr(client, "rx_error", None) else 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spacedesk_client.py",
        description="Unofficial spacedesk CLIENT prototype for Linux "
                    "(video + optional audio speaker, reverse-engineered "
                    "protocol).")
    parser.add_argument("--host", metavar="IP",
                        help="IP/hostname of the spacedesk server (Windows master)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="TCP port (default: %(default)s)")
    parser.add_argument("--width", type=int, default=1920,
                        help="requested virtual display width (default: %(default)s)")
    parser.add_argument("--height", type=int, default=1080,
                        help="requested virtual display height (default: %(default)s)")
    parser.add_argument("--fps", type=int, default=DEFAULT_FPS,
                        help="requested framerate, 0 = auto (default: %(default)s)")
    parser.add_argument("--scale", type=int, default=100, metavar="PERCENT",
                        choices=(50, 75, 100, 125, 150),
                        help="resolution scale applied to --width/--height, "
                             "rounded to even numbers (default: %(default)s)")
    parser.add_argument("--quality", type=int, default=80,
                        help="quality 0-100 (default: %(default)s)")
    parser.add_argument("--compression", type=int, default=COMPRESSION_H264,
                        metavar="TYPE",
                        help="native CS compression type @36 (default: %d = "
                             "H.264, live-verified; %d = MJPEG probe)"
                             % (COMPRESSION_H264, COMPRESSION_JPEG))
    parser.add_argument("--reset-fallbacks", dest="reset_fallbacks",
                        action="store_true",
                        help="forget the remembered decoder+sink pairings "
                             "(failed_pairs) and the legacy video_sink/decoder "
                             "keys, then try the best options again")
    parser.add_argument("--debug", action="store_true",
                        help="verbose logging incl. hexdump of every packet "
                             "(use this when offsets look wrong on server 2.2.34)")
    parser.add_argument("--save-stream", dest="save_stream", metavar="FILE",
                        help="also write the raw H.264 (Annex-B) stream to FILE")
    parser.add_argument("--ack-echo", action="store_true",
                        help="ACK variant: echo the VIDEO_DATA header u32 fields "
                             "@8..28 back into each ACK (try this if the default "
                             "zero ACK gets the connection dropped by the server)")
    parser.add_argument("--ack-mode", dest="ack_mode", choices=("late", "early"),
                        default="late",
                        help="late (default): ACK after the decoder accepted the "
                             "frame, so the server paces itself to what this PC "
                             "can decode (low latency); early: ACK on receipt "
                             "(old behavior -- use if the server drops you)")
    parser.add_argument("--decoder", default="auto", metavar="ELEMENT",
                        help="H.264 decoder element: auto (avdec_h264 (CPU); "
                             "hardware VA needs --decoder and is auto-paired "
                             "with gtksink), or e.g. vah264dec / "
                             "vaapih264dec / avdec_h264")
    parser.add_argument("--sink", choices=("auto", "gl", "gtk"), default="auto",
                        help="video sink (GUI): auto/gl = gtkglsink (GPU, smooth at "
                             "HD+/60fps; falls back to gtk by itself), "
                             "gtk = gtksink (CPU/cairo). --no-gui always "
                             "uses gtk")
    parser.add_argument("--windowed", action="store_true",
                        help="force the windowed autovideosink instead of the "
                             "gtksink fullscreen window")
    parser.add_argument("--no-gui", action="store_true",
                        help="do not open the GTK control panel (headless mode "
                             "requires --host)")
    parser.add_argument("--audio", action="store_true",
                        help="also open the second (speaker) TCP connection "
                             "and play the master's audio (raw PCM type-14; "
                             "audio_protocol.md, static RE)")
    parser.add_argument("--discover", action="store_true",
                        help="UDP discovery probe on port %d (exploration tool; "
                             "does not need --host)" % DEFAULT_PORT)
    return parser


def main(argv=None):
    args = build_arg_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s")
    # version in every log (console + session.log) lets old logs be
    # attributed to the build that ran
    log.info("spacedesk client %s starting", __version__)
    # persistent session log (GUI launches have no console): keeps the
    # per-second stream stats available for post-session diagnosis
    try:
        log_dir = os.path.join(os.path.expanduser("~"), ".local", "share",
                               "spacedesk-client")
        os.makedirs(log_dir, exist_ok=True)
        fh = logging.FileHandler(os.path.join(log_dir, "session.log"))
        fh.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s %(message)s"))
        logging.getLogger().addHandler(fh)
    except OSError:
        pass  # logging must never break the client
    if args.reset_fallbacks:
        prefs = load_prefs()
        for key in ("video_sink", "decoder", FAILED_PAIRS_KEY):
            prefs.pop(key, None)
        save_prefs(prefs)
        log.info("Remembered fallbacks cleared (video_sink, decoder, "
                 "failed_pairs)")
    if not args.discover and not args.host:
        # GUI is the default when a display exists; --no-gui (or no display /
        # no PyGObject) keeps the old headless behavior.
        if not args.no_gui and gui_usable():
            return run_gui(args)
        build_arg_parser().error("--host is required (or use --discover); GUI "
                                 "unavailable here (no DISPLAY/PyGObject)")
    try:
        if args.discover:
            return cmd_discover(args)
        return cmd_connect(args)
    except KeyboardInterrupt:
        log.info("Interrupted by user (Ctrl+C)")
        return 130
    except ConnectionError as exc:
        log.error("%s", exc)
        return 1
    except OSError as exc:
        log.error("Network error: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())