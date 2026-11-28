"""Unit + integration tests for the spacedesk client protocol layer.

Pure stdlib, runs on Windows as well as Linux (no GStreamer involved):

    python -I -m unittest discover -s <abs path>/client/tests -v
"""

import hashlib
import os
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import spacedesk_client as sd  # noqa: E402


def md5_uuid(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


class CollectSink:
    """Windowless test sink: collects every payload, no GStreamer."""

    def __init__(self):
        self.frames = []

    def open(self):
        pass

    def write(self, chunk):
        self.frames.append(bytes(chunk))

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------

class TestHeader(unittest.TestCase):
    def test_roundtrip(self):
        header = sd.build_header(sd.PacketType.VIDEO_DATA, 777)
        self.assertEqual(len(header), 128)
        self.assertEqual(sd.parse_header(header), (2, 777))
        self.assertEqual(header[8:], bytes(120))  # rest of the header stays zero

    def test_roundtrip_all_types(self):
        for ptype in sd.PacketType:
            header = sd.build_header(ptype, 123456)
            self.assertEqual(sd.parse_header(header), (int(ptype), 123456))

    def test_too_short(self):
        with self.assertRaises(ValueError):
            sd.parse_header(b"\x02\x00\x00")


class TestConnectionStart(unittest.TestCase):
    def test_layout_offsets(self):
        pkt = sd.build_connection_start(1920, 1080, quality=80, framerate=30,
                                        hostname="mint-client")
        self.assertEqual(len(pkt), 462)  # 128 header + 334 payload
        self.assertEqual(struct.unpack_from("<i", pkt, 0)[0], 0)  # CONNECTION_START
        self.assertEqual(struct.unpack_from("<i", pkt, 4)[0], 334)  # payload size
        self.assertEqual(struct.unpack_from("<6i", pkt, 8), (4, 8, 0, 1, 3, 2))
        self.assertEqual(struct.unpack_from("<i", pkt, 32)[0], 80)  # quality
        self.assertEqual(struct.unpack_from("<H", pkt, 36)[0], 4)  # compression H.264
        self.assertEqual(struct.unpack_from("<H", pkt, 44)[0], 30)  # framerate
        self.assertEqual(struct.unpack_from("<i", pkt, 52)[0], 1920)  # width
        self.assertEqual(struct.unpack_from("<i", pkt, 88)[0], 1080)  # height
        self.assertEqual(struct.unpack_from("<i", pkt, 124)[0], 0)  # license free
        # untouched multi-screen area between width and height stays zero
        self.assertEqual(pkt[56:88], bytes(32))

    def test_identification_string(self):
        pkt = sd.build_connection_start(640, 480, quality=50, hostname="mint-client")
        ident = pkt[128:].decode("utf-16-le").rstrip("\x00")
        self.assertEqual(ident, "{%s} mint-client" % md5_uuid("mint-client"))
        # everything after the string is zero padding
        self.assertEqual(pkt[128 + len(ident) * 2:], bytes(334 - len(ident) * 2))


class TestServerConnectionStart(unittest.TestCase):
    def test_parse_334byte_utf16le_sample(self):
        # Build the sample like the reference does: "{MD5(host) as UUID} {host}"
        # as UTF-16LE inside a 334-byte zero-padded buffer.
        hostname = "mockserver-pc"
        ident = "{%s} %s" % (md5_uuid(hostname), hostname)
        payload = bytearray(334)
        payload[: len(ident) * 2] = ident.encode("utf-16-le")
        info = sd.parse_connection_start_payload(bytes(payload))
        self.assertEqual(info["hostname"], hostname)
        self.assertEqual(info["uuid"], md5_uuid(hostname))
        self.assertEqual(info["identification"], ident)

    def test_parse_rejects_empty(self):
        with self.assertRaises(ValueError):
            sd.parse_connection_start_payload(bytes(334))


class TestSmallPackets(unittest.TestCase):
    def test_ack_is_128_zero_bytes_with_type_7(self):
        ack = sd.build_video_data_ack()
        self.assertEqual(len(ack), 128)
        self.assertEqual(struct.unpack_from("<i", ack, 0)[0], 7)
        self.assertEqual(struct.unpack_from("<i", ack, 4)[0], 0)  # empty payload
        self.assertEqual(ack[8:], bytes(120))

    def test_pong_value_2_at_offset_12(self):
        pong = sd.build_pong()
        self.assertEqual(len(pong), 128)
        self.assertEqual(struct.unpack_from("<i", pong, 0)[0], 1)  # type PING
        self.assertEqual(struct.unpack_from("<i", pong, 12)[0], 2)

    def test_disconnect_type_8(self):
        pkt = sd.build_disconnect()
        self.assertEqual(len(pkt), 128)
        self.assertEqual(struct.unpack_from("<i", pkt, 0)[0], 8)

    def test_ack_echo_variant(self):
        # Alternative ACK for 2.2.34: echo the VIDEO_DATA header u32s @8..28.
        frame_header = bytearray(sd.build_header(sd.PacketType.VIDEO_DATA, 5))
        struct.pack_into("<2I", frame_header, 8, 11, 22)
        ack = sd.build_video_data_ack(bytes(frame_header))
        self.assertEqual(struct.unpack_from("<i", ack, 0)[0], 7)
        self.assertEqual(struct.unpack_from("<I", ack, 8)[0], 11)
        self.assertEqual(struct.unpack_from("<I", ack, 12)[0], 22)
        self.assertEqual(ack[28:], bytes(100))
        # default (no header) stays all-zero except type 7
        self.assertEqual(sd.build_video_data_ack()[8:], bytes(120))


class TestDiscoveryAndScale(unittest.TestCase):
    """Discovery reply parsing + resolution scaling (the viewer is view-only:
    no mouse/keyboard packets are built or sent anymore)."""

    def test_parse_discovery_reply(self):
        data = make_discovery_reply(hostname="box", port=28252)
        self.assertEqual(sd.parse_discovery_reply(data), ("box", 28252))
        self.assertIsNone(sd.parse_discovery_reply(bytes(264)))
        self.assertIsNone(sd.parse_discovery_reply(make_discovery_reply(port=0)))

    def test_apply_scale(self):
        self.assertEqual(sd.apply_scale(1920, 1080, 100), (1920, 1080))
        self.assertEqual(sd.apply_scale(1920, 1080, 50), (960, 540))
        self.assertEqual(sd.apply_scale(1920, 1080, 150), (2880, 1620))
        w, h = sd.apply_scale(1366, 768, 125)  # odd results get even-rounded
        self.assertEqual(w % 2, 0)
        self.assertEqual(h % 2, 0)
        self.assertEqual(w, 1708)  # 1366*1.25 = 1707.5 -> 1708 (even)
        self.assertEqual(h, 960)


class TestPartialReads(unittest.TestCase):
    """Exercise the protocol _buf partial-read path end-to-end over a socketpair."""

    def test_dribbled_packets_reassemble(self):
        a, b = socket.socketpair()
        try:
            proto = sd.SpacedeskProtocol(b)
            b.settimeout(0.05)  # force timeouts mid-read: _buf must survive them
            frame = b"\xde\xad\xbe\xef" * 8
            packet = sd.build_header(sd.PacketType.VIDEO_DATA, len(frame)) + frame

            def dribble():
                for i in range(0, len(packet), 7):
                    a.sendall(packet[i:i + 7])
                    time.sleep(0.002)

            t = threading.Thread(target=dribble)
            t.start()
            result = None
            for _ in range(500):  # timeouts expected while data trickles in
                try:
                    result = proto.recv_packet()
                    break
                except socket.timeout:
                    continue
            t.join(5.0)
            self.assertIsNotNone(result, "no packet reassembled from dribbled bytes")
            ptype, payload, header = result
            self.assertEqual(ptype, 2)
            self.assertEqual(payload, frame)
            self.assertEqual(sd.parse_header(header), (2, len(frame)))

            # a second packet after buffer reuse must also come out intact
            b.settimeout(2)
            ping = sd.build_header(sd.PacketType.PING, 0)
            a.sendall(ping[:50])
            time.sleep(0.02)
            a.sendall(ping[50:])
            ptype2, payload2, header2 = proto.recv_packet()
            self.assertEqual((ptype2, payload2), (1, b""))
            self.assertEqual(sd.parse_header(header2), (1, 0))
        finally:
            a.close()
            b.close()

    def test_hostile_payload_size_raises_clean_error(self):
        a, b = socket.socketpair()
        try:
            proto = sd.SpacedeskProtocol(b)
            b.settimeout(2)
            for bogus in (2**31 - 1, -5):
                a.sendall(sd.build_header(sd.PacketType.VIDEO_DATA, bogus))
                with self.assertRaises(ConnectionError) as ctx:
                    proto.recv_packet()
                self.assertIn("payload size", str(ctx.exception).lower())
        finally:
            a.close()
            b.close()


class TestHexdump(unittest.TestCase):
    def test_hex_and_ascii_columns(self):
        dump = sd.hexdump(b"SPACEDESK-NET-CLIENT")
        self.assertIn("53 50 41 43", dump)
        self.assertIn("|SPACEDESK-NET-CL|", dump)

    def test_limit(self):
        dump = sd.hexdump(bytes(100), limit=16)
        self.assertEqual(dump.count("\n") + 1, 2)  # one row + omitted note
        self.assertIn("84 more bytes, total 100", dump)


def make_discovery_reply(hostname="Ryzen5", port=28252, extended=False):
    """Synthetic UDP discovery reply, shaped like the live 2.2.34 capture:
    UTF-16LE hostname @0x000 (260B area), u32 LE TCP port @0x104; the 308B
    extended variant adds u32s 10/-/4/8/11 at 0x108/0x10c/0x110/0x114/0x118."""
    data = bytearray(0x104)
    data[: len(hostname) * 2] = hostname.encode("utf-16-le")
    data += struct.pack("<I", port)
    if extended:
        data += struct.pack("<I", 10)  # 0x108
        data += struct.pack("<I", 0)   # 0x10c
        data += struct.pack("<I", 4)   # 0x110
        data += struct.pack("<I", 8)   # 0x114
        data += struct.pack("<I", 11)  # 0x118
        data += bytes(0x134 - len(data))
    return bytes(data)


class TestDiscoveryParse(unittest.TestCase):
    def test_base_reply_264b(self):
        data = make_discovery_reply()
        self.assertEqual(len(data), 264)
        self.assertTrue(sd.looks_like_discovery_reply(data))
        parsed = sd.parse_candidates(data)
        self.assertIn("hostname='Ryzen5'", parsed)
        self.assertIn("tcp_port=28252", parsed)

    def test_extended_reply_308b(self):
        data = make_discovery_reply(extended=True)
        self.assertEqual(len(data), 308)
        self.assertTrue(sd.looks_like_discovery_reply(data))
        self.assertIn("extra=[10, 4, 8, 11]", sd.parse_candidates(data))

    def test_all_zero_payload_not_flagged(self):
        self.assertFalse(sd.looks_like_discovery_reply(bytes(264)))


# ---------------------------------------------------------------------------
# Integration test against a wire-accurate mock server
# ---------------------------------------------------------------------------

class MockSpacedeskServer(threading.Thread):
    """Confirmed server 2.2.34 sequence:
    RX CS -> TX TYPE_4 + TYPE_3(@8=1,@12=1) + PING -> expect PONG ->
    TX 2 VIDEO_DATA -> expect 2 ACKs -> TX DISCONNECT."""

    def __init__(self):
        super().__init__(daemon=True)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.conn = None
        self.received = []  # (packet_type, raw 128B header, payload)
        self.errors = []
        self.frames = [
            b"\x00\x00\x00\x01\x67" + b"\x11" * 91,  # fake SPS
            b"\x00\x00\x00\x01\x41" + b"\x22" * 91,  # fake slice
        ]

    def _recv_exact(self, size):
        return sd.recv_exact(self.conn, size)

    def _recv_packet(self):
        header = self._recv_exact(sd.HEADER_SIZE)
        ptype, psize = sd.parse_header(header)
        payload = self._recv_exact(psize) if psize else b""
        return ptype, header, payload

    def run(self):
        try:
            self.conn, _ = self.listener.accept()
            self.conn.settimeout(10)

            # 1) client CONNECTION_START: type 0, 334B payload (total 462)
            ptype, header, payload = self._recv_packet()
            self.received.append((ptype, header, payload))
            if ptype != sd.PacketType.CONNECTION_START:
                raise AssertionError("expected client CONNECTION_START, got %s" % ptype)
            if struct.unpack_from("<i", header, 4)[0] != 334 or len(payload) != 334:
                raise AssertionError("expected 462-byte CONNECTION_START packet "
                                     "(payload 334), got payload %d" % len(payload))

            # 2) 2.2.34 handshake: CursorPosition (empty), Visibility
            #    (@8=1,@12=1), PING. NOTE: server 2.2.34 does NOT send its
            #    own CONNECTION_START.
            self.conn.sendall(sd.build_header(sd.PacketType.CURSOR_POSITION, 0))
            vis = bytearray(sd.build_header(sd.PacketType.VISIBILITY, 0))
            struct.pack_into("<2I", vis, 8, 1, 1)
            self.conn.sendall(bytes(vis))
            ping = bytearray(sd.build_header(sd.PacketType.PING, 0))
            struct.pack_into("<i", ping, 12, 1)  # server pings carry 1 here
            self.conn.sendall(bytes(ping))

            # 3) client must answer PONG: type 1, value 2 at header offset 12
            ptype, header, payload = self._recv_packet()
            self.received.append((ptype, header, payload))
            if ptype != sd.PacketType.PING:
                raise AssertionError("expected PONG (type 1), got %s" % ptype)
            if struct.unpack_from("<i", header, 12)[0] != 2:
                raise AssertionError("pong value at offset 12 is %d, expected 2"
                                     % struct.unpack_from("<i", header, 12)[0])

            # 4) two VIDEO_DATA frames, each must be answered by an ACK
            for frame in self.frames:
                self.conn.sendall(
                    sd.build_header(sd.PacketType.VIDEO_DATA, len(frame)) + frame)
                ptype, header, payload = self._recv_packet()
                self.received.append((ptype, header, payload))
                if ptype != sd.PacketType.VIDEO_DATA_ACK:
                    raise AssertionError("expected VIDEO_DATA_ACK, got %s" % ptype)

            # 5) (view-only client: no Mouse/Keyboard packets are expected)

            # 6) DISCONNECT -- client must end its loop cleanly
            self.conn.sendall(sd.build_header(sd.PacketType.DISCONNECT, 0))
            time.sleep(0.2)
        except Exception as exc:  # collected and asserted in the test thread
            self.errors.append(exc)
        finally:
            try:
                if self.conn is not None:
                    self.conn.close()
            except OSError:
                pass
            self.listener.close()


class TestIntegration(unittest.TestCase):
    def test_full_session_with_mock_server_2234(self):
        server = MockSpacedeskServer()
        server.start()
        sink = CollectSink()
        client = sd.SpacedeskClient("127.0.0.1", port=server.port, width=1920,
                                    height=1080, fps=30, quality=80, sink=sink,
                                    hostname="mint-client", connect_timeout=5.0,
                                    idle_timeout=5.0)
        try:
            client.connect()  # sends client CS only; no server CS on 2.2.34

            rx = threading.Thread(target=client.run, daemon=True)
            rx.start()
            # wait until both frames were ACKed (view-only: no input packets)
            deadline = time.time() + 5.0
            while client.frames < 2 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(client.frames, 2)
            rx.join(10.0)
            self.assertFalse(rx.is_alive(),
                             "receive loop did not end after server DISCONNECT")
        finally:
            client.stop()
            server.join(5.0)

        self.assertEqual(server.errors, [])
        self.assertEqual(sink.frames, server.frames)
        self.assertEqual(client.frames, 2)
        # client sent: CS, PONG, ACK, ACK
        kinds = [ptype for ptype, _, _ in server.received]
        self.assertEqual(kinds, [sd.PacketType.CONNECTION_START, sd.PacketType.PING,
                                 sd.PacketType.VIDEO_DATA_ACK,
                                 sd.PacketType.VIDEO_DATA_ACK])


class TestTimeout(unittest.TestCase):
    def test_idle_timeout_gives_clean_error(self):
        dead = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        dead.bind(("127.0.0.1", 0))
        dead.listen(1)
        port = dead.getsockname()[1]
        conns = []

        def hold():
            conns.append(dead.accept()[0])  # accept but never send anything

        t = threading.Thread(target=hold, daemon=True)
        t.start()
        client = sd.SpacedeskClient("127.0.0.1", port=port, sink=CollectSink(),
                                    connect_timeout=2.0, idle_timeout=0.5,
                                    hostname="mint-client")
        client.connect()  # no server response needed anymore on 2.2.34
        with self.assertRaises(ConnectionError) as ctx:
            client.run()
        self.assertIn("no data", str(ctx.exception).lower())
        t.join(2.0)
        for c in conns:
            c.close()
        dead.close()


# ---------------------------------------------------------------------------
# Audio speaker (type-14, second TCP connection) -- audio_protocol.md ROUND 2
# ---------------------------------------------------------------------------

class TestAudioProtocol(unittest.TestCase):
    def test_connection_start_client_type_speaker(self):
        base = sd.build_connection_start(1920, 1080, 80)
        spk = sd.build_connection_start(1920, 1080, 80,
                                        client_type=sd.CLIENT_TYPE_SPEAKER)
        self.assertEqual(len(spk), 462)  # unchanged total size
        self.assertEqual(struct.unpack_from("<i", spk, 16)[0],
                         sd.CLIENT_TYPE_SPEAKER)
        self.assertEqual(struct.unpack_from("<i", base, 16)[0],
                         sd.CLIENT_TYPE_DISPLAY)  # default stays 0
        # ONLY offset 16 differs between the display and speaker CS
        self.assertEqual(spk[:16], base[:16])
        self.assertEqual(spk[20:], base[20:])
        # server validation fields (0xeca0f..0xecaf2) still hold:
        # size 334, proto 4.8, osType<5, compression 3, flag byte @38 bit0=1
        for off, val in ((4, 334), (8, 4), (12, 8), (20, 1), (24, 3)):
            self.assertEqual(struct.unpack_from("<i", spk, off)[0], val)
        self.assertEqual(spk[38] & 1, 1)

    def test_parse_audio_header(self):
        hdr = bytearray(128)
        struct.pack_into("<ii", hdr, 0, 14, 1920)
        struct.pack_into("<3i", hdr, 8, 2, 48000, 16)
        struct.pack_into("<i", hdr, 20, 1920)  # @20 mirrors @4
        self.assertEqual(sd.parse_audio_header(bytes(hdr)), (2, 48000, 16, 1920))
        # the @20 mirror is ignored (same source register in the server builder)
        struct.pack_into("<i", hdr, 20, 12345)
        self.assertEqual(sd.parse_audio_header(bytes(hdr)), (2, 48000, 16, 1920))

    def test_parse_audio_header_too_short(self):
        with self.assertRaises(ValueError):
            sd.parse_audio_header(b"\x0e\x00\x00\x00" + b"\x00" * 15)

    def test_packet_type_names_cover_audio(self):
        # enum name wins (PacketType.AUDIO_DATA exists); the fallback table
        # also knows 14 for the raw-int case
        self.assertEqual(sd.packet_type_name(14), "AUDIO_DATA")
        self.assertEqual(sd._PACKET_TYPE_NAMES[14], "AudioSpeaker")
        self.assertEqual(int(sd.PacketType.AUDIO_DATA), 14)


class FakeAudioSink:
    """Records PCM chunks passed to write(); no GStreamer."""

    def __init__(self):
        self.chunks = []
        self.closed = False

    def open(self):
        pass

    def write(self, pcm, channels, rate, bits):
        self.chunks.append((bytes(pcm), channels, rate, bits))

    def close(self):
        self.closed = True


def _audio_packet(pcm, channels=2, rate=48000, bits=16):
    """Synthetic type-14 packet: 128B header + raw PCM payload."""
    hdr = bytearray(128)
    struct.pack_into("<ii", hdr, 0, 14, len(pcm))
    struct.pack_into("<3i", hdr, 8, channels, rate, bits)
    struct.pack_into("<i", hdr, 20, len(pcm))  # mirror of @4
    return bytes(hdr) + pcm


def _dribble_send(conn, data, chunk=7, delay=0.001):
    for off in range(0, len(data), chunk):
        conn.sendall(data[off:off + chunk])
        time.sleep(delay)


class MockAudioServer(threading.Thread):
    """Accepts sequential TCP connections and runs one script per session.

    Each script is called as script(server, conn) after the 462B
    IDENTIFICATION has been read; the clientType u32 @16 of every
    identification is recorded in ident_client_types.
    """

    def __init__(self, sessions):
        super().__init__(daemon=True)
        self.sessions = list(sessions)
        self.ident_client_types = []
        self.accept_count = 0
        self.done = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]

    def run(self):
        try:
            for script in self.sessions:
                self.sock.settimeout(15)
                conn, _addr = self.sock.accept()
                self.accept_count += 1
                conn.settimeout(5)
                data = b""
                while len(data) < 462:
                    part = conn.recv(462 - len(data))
                    if not part:
                        break
                    data += part
                if len(data) == 462:
                    self.ident_client_types.append(
                        struct.unpack_from("<i", data, 16)[0])
                script(self, conn)
                conn.close()
        finally:
            self.done.set()


def _session_three_packets(_server, conn):
    _dribble_send(conn, _audio_packet(b"\x01\x02" * 480))            # stereo 48k
    _dribble_send(conn, _audio_packet(b"\x03\x04" * 240))
    _dribble_send(conn, _audio_packet(b"\x05\x06" * 441, rate=44100))  # caps change
    conn.sendall(sd.build_disconnect())


def _session_send_then_drop(_server, conn):
    conn.sendall(_audio_packet(b"\x07\x08" * 100))
    conn.close()  # abrupt: no DISCONNECT -> client must reconnect


def _session_disconnect(_server, conn):
    conn.sendall(sd.build_disconnect())


class TestAudioClientSession(unittest.TestCase):
    def _make_audio(self, server):
        created = []

        def factory():
            sink = FakeAudioSink()
            created.append(sink)
            return sink

        audio = sd.AudioClient("127.0.0.1", port=server.port,
                               reconnect_interval=0.2, sink_factory=factory)
        return audio, created

    def test_type14_stream_format_change_then_disconnect(self):
        server = MockAudioServer([_session_three_packets])
        server.start()
        audio, created = self._make_audio(server)
        audio.start()
        self.assertTrue(server.done.wait(15), "audio server session did not finish")
        audio.stop()
        self.assertEqual(server.ident_client_types, [3])  # SPEAKER identification
        self.assertEqual(server.accept_count, 1)
        self.assertEqual(len(created), 1)
        chunks = created[0].chunks
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0], (b"\x01\x02" * 480, 2, 48000, 16))
        self.assertEqual(chunks[1], (b"\x03\x04" * 240, 2, 48000, 16))
        self.assertEqual(chunks[2], (b"\x05\x06" * 441, 2, 44100, 16))  # new caps
        self.assertTrue(created[0].closed)
        self.assertEqual(audio.packets, 3)
        self.assertFalse(audio._thread.is_alive())

        # server DISCONNECT disabled audio: no reconnect attempt afterwards
        time.sleep(3 * audio.reconnect_interval)
        self.assertEqual(server.accept_count, 1)

    def test_reconnect_after_dropped_connection(self):
        server = MockAudioServer([_session_send_then_drop, _session_disconnect])
        server.start()
        audio, created = self._make_audio(server)
        audio.start()
        self.assertTrue(server.done.wait(15), "reconnect session did not finish")
        audio.stop()
        self.assertEqual(server.ident_client_types, [3, 3])
        self.assertEqual(server.accept_count, 2)  # reconnected exactly once
        self.assertEqual(audio.packets, 1)
        self.assertEqual(created[0].chunks,
                         [(b"\x07\x08" * 100, 2, 48000, 16)])
        self.assertFalse(audio._thread.is_alive())

    def test_type14_dribbled_packet_reassembles(self):
        # same dribble pattern as TestPartialReads, but for type-14 framing
        a, b = socket.socketpair()
        try:
            proto = sd.SpacedeskProtocol(b)
            b.settimeout(0.05)
            pcm = bytes(range(256)) * 4  # 1024 B
            packet = _audio_packet(pcm)

            def dribble():
                for off in range(0, len(packet), 7):
                    a.sendall(packet[off:off + 7])
                    time.sleep(0.002)

            t = threading.Thread(target=dribble)
            t.start()
            result = None
            for _ in range(500):
                try:
                    result = proto.recv_packet()
                    break
                except socket.timeout:
                    continue
            t.join(5.0)
            self.assertIsNotNone(result, "type-14 packet did not reassemble")
            ptype, payload, header = result
            self.assertEqual(ptype, sd.PacketType.AUDIO_DATA)
            self.assertEqual(payload, pcm)
            self.assertEqual(sd.parse_audio_header(header),
                             (2, 48000, 16, len(pcm)))
        finally:
            a.close()
            b.close()


class TestStatsForNerds(unittest.TestCase):
    def _full_info(self):
        return {
            "width": 1920, "height": 1080, "video_size": (1920, 1080),
            "stream_fps": 58.04, "mbps": 7.23,
            "decoded_fps": 57.9, "decoder_name": "vah264dec", "sink_kind": "gtk",
            "last_gap_seconds": 0.017,
            "gap_p50_ms": 16.0, "gap_p90_ms": 19.0, "gap_max_ms": 38.0,
            "write_avg_ms": 0.5, "write_max_ms": 3.0,
            "audio": {"connected": True, "caps_str": "S16LE 2ch 48000Hz",
                      "packets": 1428},
            "uptime_seconds": 754.2, "frames": 8421, "ack_mode": "late",
            "version": "0.4.9",
        }

    def test_format_full_dict(self):
        text = sd.format_stats_for_nerds(self._full_info())
        self.assertIsInstance(text, str)
        self.assertIn("1920x1080 requested -> 1920x1080 actual", text)
        self.assertIn("58.0 fps | 7.2 Mbps", text)
        self.assertIn("57.9 fps (vah264dec, sink gtk)", text)
        self.assertIn("Frame gap   now 17ms", text)
        self.assertIn("p50 16ms", text)
        self.assertIn("p90 19ms", text)
        self.assertIn("max 38ms", text)
        self.assertIn("avg 0.5ms | max 3ms", text)
        self.assertIn("connected | S16LE 2ch 48000Hz | 1428 pkt", text)
        self.assertIn("v0.4.9 | 754s | 8421 frames | ACK late", text)

    def test_format_empty_dict(self):
        text = sd.format_stats_for_nerds({})
        self.assertIsInstance(text, str)
        self.assertIn("-", text)
        self.assertTrue(all(line for line in text.splitlines()))

    def test_format_junk_never_raises(self):
        text = sd.format_stats_for_nerds({"width": "x", "video_size": 5,
                                          "audio": "nope", "stream_fps": None,
                                          "last_gap_seconds": "soon"})
        self.assertIsInstance(text, str)
        self.assertIn("-", text)
        self.assertNotIn("Stats unavailable", text)

    def test_client_snapshot_stats_is_pure(self):
        client = sd.SpacedeskClient("127.0.0.1")
        snap = client.snapshot_stats()  # no connection -- must not raise
        self.assertEqual(snap["frames"], 0)
        self.assertEqual(snap["total_bytes"], 0)
        self.assertIsNone(snap["last_gap_seconds"])
        self.assertEqual(snap["uptime_seconds"], 0)
        self.assertEqual(snap["ack_mode"], "late")
        self.assertEqual((snap["width"], snap["height"]), (1920, 1080))
        # pure read: the 5 s log window was not created or consumed
        self.assertIsNone(client._stats_t0)
        self.assertEqual(client._stats_frames, 0)
        self.assertEqual(client._stats_gaps, [])

    def test_sink_snapshot_decoded_fps_delta(self):
        sink = sd.GstVideoSink(1920, 1080, 30)  # headless: no Gst needed
        first = sink.snapshot()
        self.assertIsNone(first["decoded_fps"])  # no delta window yet
        self.assertIsNone(first["decoder_name"])
        self.assertEqual(first["video_size"], (1920, 1080))  # caps fallback
        sink._dec_total = 15  # simulate decoded frames
        time.sleep(0.25)
        second = sink.snapshot()
        self.assertGreater(second["decoded_fps"], 0)
        third = sink.snapshot()  # < 0.2 s apart -> no fps number
        self.assertIsNone(third["decoded_fps"])

    def test_audio_snapshot(self):
        audio = sd.AudioClient("127.0.0.1")
        snap = audio.snapshot()
        self.assertFalse(snap["connected"])
        self.assertIsNone(snap["caps_str"])
        self.assertEqual(snap["packets"], 0)


class TestVersion(unittest.TestCase):
    def test_version_string(self):
        # shown in window titles, the stats overlay and session.log
        self.assertIsInstance(sd.__version__, str)
        self.assertRegex(sd.__version__, r"^\d+\.\d+\.\d+$")


class TestAutoPairing(unittest.TestCase):
    """Decoder-aware GUI pairing (0.4.10): GL only for the CPU decoder and
    only while its gl pairing has not failed before; a VA decoder always
    gets gtksink; no GUI always gtksink. Plus the headless regression for
    _pick_h264_decoder: 'auto' must never touch GStreamer (0.4.9 raised
    AttributeError here and could auto-pick a VA decoder)."""

    def test_gl_default_for_cpu_decoder(self):
        self.assertEqual(sd.pick_auto_pairing([], True), ("avdec_h264", "gl"))

    def test_failed_gl_pair_falls_back_to_gtk(self):
        self.assertEqual(sd.pick_auto_pairing(["avdec_h264+gl"], True),
                         ("avdec_h264", "gtk"))

    def test_va_failure_does_not_block_avdec_gl(self):
        # a remembered va+gl / va+gtk failure must not affect the CPU decoder
        self.assertEqual(sd.pick_auto_pairing(
            ["vaapih264dec+gl", "vah264dec+gtk"], True,
            decoder="avdec_h264"), ("avdec_h264", "gl"))

    def test_no_gui_uses_gtk(self):
        self.assertEqual(sd.pick_auto_pairing([], False), ("avdec_h264", "gtk"))

    def test_va_decoder_gets_gtk(self):
        self.assertEqual(sd.pick_auto_pairing([], True, decoder="vaapih264dec"),
                         ("vaapih264dec", "gtk"))
        self.assertEqual(sd.pick_auto_pairing([], True, decoder="vah264dec"),
                         ("vah264dec", "gtk"))

    def test_va_gl_failure_keeps_gtk(self):
        self.assertEqual(sd.pick_auto_pairing(
            ["vaapih264dec+gl"], True, decoder="vaapih264dec"),
            ("vaapih264dec", "gtk"))

    def test_pairing_memory_is_per_decoder(self):
        # remembered VA pairs leave the avdec_h264 pairing untouched
        self.assertEqual(sd.pick_auto_pairing(
            ["vah264dec+gl", "vaapih264dec+gtk"], True), ("avdec_h264", "gl"))

    def test_failed_pair_key(self):
        self.assertEqual(sd.failed_pair_key("avdec_h264", "gl"),
                         "avdec_h264+gl")

    def test_pick_h264_decoder_headless(self):
        # 'auto' never probes GStreamer for a VA decoder anymore
        self.assertEqual(sd.GstVideoSink._pick_h264_decoder(None, "auto"),
                         "avdec_h264")
        self.assertEqual(sd.GstVideoSink._pick_h264_decoder(None, "avdec_h264"),
                         "avdec_h264")


class TestFailedPairMemory(unittest.TestCase):
    def test_remember_dedup_and_order(self):
        prefs = {}
        self.assertTrue(sd.remember_failed_pair(prefs, "avdec_h264", "gl"))
        self.assertFalse(sd.remember_failed_pair(prefs, "avdec_h264", "gl"))
        self.assertTrue(sd.remember_failed_pair(prefs, "vaapih264dec", "gtk"))
        self.assertEqual(prefs[sd.FAILED_PAIRS_KEY],
                         ["avdec_h264+gl", "vaapih264dec+gtk"])

    def test_legacy_keys_never_written(self):
        prefs = {"audio_enabled": True}  # a clean pre-0.4.10 prefs.json
        sd.remember_failed_pair(prefs, "avdec_h264", "gl")
        self.assertEqual(prefs, {"audio_enabled": True,
                                 sd.FAILED_PAIRS_KEY: ["avdec_h264+gl"]})

    def test_parse_tolerates_junk(self):
        self.assertEqual(sd.parse_failed_pairs({}), [])
        self.assertEqual(sd.parse_failed_pairs("junk"), [])
        self.assertEqual(sd.parse_failed_pairs(
            {"failed_pairs": [1, None, "a+b", ""]}), ["a+b"])

    def test_no_retry_loop_three_steps(self):
        # gl fails -> gtk; gtk fails -> gtk stays (stable, no ping-pong)
        prefs = {}
        pick = sd.pick_auto_pairing
        self.assertEqual(pick(sd.parse_failed_pairs(prefs), True),
                         ("avdec_h264", "gl"))
        sd.remember_failed_pair(prefs, "avdec_h264", "gl")
        self.assertEqual(pick(sd.parse_failed_pairs(prefs), True),
                         ("avdec_h264", "gtk"))
        sd.remember_failed_pair(prefs, "avdec_h264", "gtk")
        self.assertEqual(pick(sd.parse_failed_pairs(prefs), True),
                         ("avdec_h264", "gtk"))


class TestAudioBackoff(unittest.TestCase):
    def test_ladder_caps_at_max(self):
        self.assertEqual(sd.audio_backoff_delay(2.0, 1), 2.0)
        self.assertEqual(sd.audio_backoff_delay(2.0, 2), 4.0)
        self.assertEqual(sd.audio_backoff_delay(2.0, 3), 8.0)
        self.assertEqual(sd.audio_backoff_delay(2.0, 4), 16.0)
        self.assertEqual(sd.audio_backoff_delay(2.0, 5), 30.0)
        self.assertEqual(sd.audio_backoff_delay(2.0, 9), 30.0)

    def test_base_interval_unchanged_for_first_retry(self):
        # keeps the existing reconnect test pace (reconnect_interval=0.2)
        self.assertEqual(sd.audio_backoff_delay(0.2, 1), 0.2)

    def test_zero_base_stays_zero(self):
        self.assertEqual(sd.audio_backoff_delay(0.0, 7), 0.0)


if __name__ == "__main__":
    unittest.main()
