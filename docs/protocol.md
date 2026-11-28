[English](protocol.md) | [Bahasa Indonesia](protocol.id.md)

# The spacedesk wire protocol (clean-room notes)

This page documents the protocol **as implemented** in `client/spacedesk_client.py`. Ground truth is a live spacedesk **server 2.2.34**; behavior of older servers is noted where the client still tolerates it.

## Clean-room methodology

Everything here was derived from three sources, with no vendor code, installer contents, or decompiler output reproduced in this project:

1. **Live network observation** of a real spacedesk 2.2.34 server — UDP discovery captures and TCP session captures using the client's `--debug` hexdumps.
2. The **public MIT-licensed echoscreen reference implementation**, which documents the spacedesk 2.2.15-era protocol and provided the starting point for framing and the identification scheme.
3. **Static analysis** for the audio speaker path (the second TCP connection), cross-checked against the 2.2.34 server; the audio playback path works live but was originally derived statically.

Where 2.2.15-era behavior differs from 2.2.34, this page states which one the client implements and which one it merely tolerates.

## Transport overview

| Transport | Port | Purpose |
|---|---|---|
| UDP | 28252 | Discovery: broadcast probes, server replies |
| TCP | 28252 | Video session ("display" connection, clientType 0) |
| TCP (second connection) | 28252 | Optional audio ("speaker" connection, clientType 3) |

## UDP discovery

The client broadcasts to UDP 28252 — to `255.255.255.255`, to every interface's real broadcast address, and to a `/24`-guess broadcast — cycling through four probe payloads: an empty datagram, the ASCII magic `SPACEDESK-NET-CLIENT`, the same magic zero-padded to 128 bytes, and a 128-byte header with type 0 and payload size 0. It also binds UDP 28252 itself to catch announcements and replies addressed to the well-known port. The scan listens for **5 seconds**.

A reply is recognized as a 264- or 308-byte datagram with this layout (live-observed against 2.2.34):

| Offset | Size | Field |
|---|---|---|
| `0x000` | up to `0x104` | Hostname, UTF-16LE, NUL-terminated |
| `0x104` | 4 | TCP port, u32 LE (28252 observed) |
| `0x108`… | 4 each | Extra u32s in the 308-byte variant (observed 10, 4, 8, 11 — meaning unknown, ignored) |

## TCP framing

Every packet is a **128-byte little-endian header** followed by a payload:

| Offset | Type | Field |
|---|---|---|
| 0 | i32 LE | Packet type |
| 4 | i32 LE | Payload size in bytes |
| 8–127 | — | Zero from the client; the server uses these u32s on VIDEO_DATA as frame metadata |

The client rejects any header claiming a payload larger than 32 MiB (`MAX_PAYLOAD`) — a sanity cap against corrupt or hostile headers.

## Packet types

As implemented and tolerated by the client:

| Type | Name | Direction | Meaning |
|---|---|---|---|
| 0 | CONNECTION_START / Identification | client → server (always); server → client on ≤ 2.2.15 only | Session setup |
| 1 | PING / PONG | server → client / client → server | Server pings; client answers PONG (value 2 at header offset 12) |
| 2 | VIDEO_DATA / FrameBuffer | server → client | One encoded video frame |
| 3 | Visibility | server → client | Tolerated and logged (visible flag @8) |
| 4 | CursorPosition | server → client | Tolerated and logged (2.2.34 sends it right after the client CS; empty in captures) |
| 7 | VIDEO_DATA_ACK / FlowControlAck | client → server | Flow control: one ACK per VIDEO_DATA frame |
| 8 | DISCONNECT | both | Ends the session |
| 14 | AudioSpeaker | server → client | Raw PCM audio chunk (speaker connection only) |

The full type enum seen in the wild: 5 CursorBitmap, 6 PowerSuspend, 9 Rotation, 10 Mouse, 11 Keyboard, 12 Touch. This client sends none of 9–12 — it is view-only.

## CONNECTION_START (client → server)

Total **462 bytes** = 128-byte header + 334-byte payload. Header field offsets (live-verified against 2.2.34):

| Offset | Value | Meaning |
|---|---|---|
| 8 | 4 | Protocol major |
| 12 | 8 | Protocol minor (the server accepts 7 or 8) |
| 16 | 0 or 3 | Client type: 0 = display family, 3 = speaker (audio) — the server routes the connection by this field |
| 20 | 1 | OS type (1 = Windows client) |
| 24 | 3 | Compression constant (validation accepts {0, 3} unless the flag byte @38 bit0 = 1, which ours sets) |
| 28 | 2 | Constant |
| 32 | 0–100 | Quality |
| 36 | u16 | Compression type: **4 = H.264**, **3 = MJPEG** (both live-verified) |
| 38 | u16 | 1 (flag byte; bit0 set) |
| 44 | u16 | Framerate (0 = auto) |
| 46 | u16 | 4 (constant) |
| 48 | 1 | Constant (OS family) |
| 52 | i32 | Virtual display width |
| 88 | i32 | Virtual display height |
| 124 | i32 | License type (0 = free) |

Payload: the string `"{MD5(hostname) formatted as UUID} {hostname}"`, UTF-16LE, zero-padded to 334 bytes. The speaker connection sends the same 462-byte packet with clientType = 3 at offset 16.

Note for implementers: the **web** viewer's variant of this packet uses different offsets (compression @24, client resolution @56/@92). The native layout above is what is live-verified against 2.2.34 and what this client sends.

## Server handshake (2.2.34, live-confirmed)

The 2.2.34 server does **not** send its own CONNECTION_START (that behavior belongs to ≤ 2.2.15 servers; their CS is still parsed and logged gracefully if it appears). Observed sequence after the client's CS:

1. CursorPosition (type 4, empty in captures)
2. Visibility (type 3, visible flag @8 — 0 then 1 observed, may repeat)
3. PING (type 1, empty) — client answers PONG, at any time
4. VIDEO_DATA (type 2) frames start immediately; every frame must be ACKed

```mermaid
sequenceDiagram
    participant C as Client (Linux)
    participant S as Server (Windows 2.2.34)
    Note over C,S: UDP discovery
    C->>S: broadcast probes (UDP 28252)
    S-->>C: reply: hostname UTF-16LE + TCP port
    Note over C,S: TCP display connection
    C->>S: CONNECTION_START (462 B: resolution, quality, compression=4, clientType=0)
    S-->>C: CursorPosition (type 4)
    S-->>C: Visibility (type 3)
    S->>C: PING (type 1)
    C-->>S: PONG (type 1, value 2 @12)
    loop video stream
        S-->>C: VIDEO_DATA (type 2, H.264 Annex-B / MJPEG)
        C-->>S: VIDEO_DATA_ACK (type 7, after decode in late mode)
    end
    opt audio enabled
        C->>S: TCP CONNECTION_START (clientType=3)
        loop audio
            S-->>C: AudioSpeaker (type 14, raw PCM)
        end
    end
    C->>S: DISCONNECT (type 8) on Stop / Escape
```

## VIDEO_DATA and ACK semantics

- **Payloads**: H.264 in Annex-B byte-stream format (`video/x-h264,stream-format=byte-stream,alignment=au`) or MJPEG (JFIF; SOI `ff d8 ff e0` observed).
- The server carries per-frame metadata in the header's u32 fields @8..28; the client logs it every 60 frames but does not need it for playback.
- **Flow control is ACK-per-frame.** A client that does not ACK for ~5 s is disconnected by the server.
- **Late ACK mode (default)**: the ACK is sent only after the client's GStreamer pipeline has taken the frame. This makes the server pace itself to the decoder's real speed while latency stays bounded by a 6-frame inflight window (see [architecture.md](architecture.md)). `--ack-mode early` restores ACK-on-receipt for servers that misbehave with late pacing; `--ack-echo` echoes the header u32 fields back in each ACK as another compatibility fallback.
- **DISCONNECT (type 8)** from either side ends the display session.

## Audio speaker packets (type 14)

Sent on the speaker connection with no handshake, straight after the client's CS. Header fields:

| Offset | Type | Field |
|---|---|---|
| 4 | u32 | CountBytesBuffer (payload size) |
| 8 | u32 | CountChannels |
| 12 | u32 | CountSamplesPerSec |
| 16 | u32 | CountBitsPerSample (16 observed; the master driver decides) |
| 20 | u32 | Mirror of @4 (ignored) |

Payload: **raw interleaved PCM, signed little-endian**. There is **no rate negotiation**: the format in *every* header is authoritative and may change mid-stream; the client re-sets its pipeline caps whenever it changes. Typical master format: S16LE, 2 channels, 48000 Hz.

Behavioral notes, all deliberate:

- **No packets during PC silence is a legal state** (the server sends nothing from an empty cyclic buffer), so the client has no idle timeout on this connection. An idle timer here caused a reconnect storm, seen live as "connection lost" notification spam on the server.
- Inbound types accepted on a speaker connection: {1, 6, 7, 9..13}; the client only ever answers PING-triggered PONGs.
- **DISCONNECT (type 8) is not accepted from speakers**: the client stops by closing the socket without sending it.

## Robustness notes

- **Resumable reads**: a socket timeout in the middle of a header or payload never loses alignment; the next read resumes the same packet.
- **Serialized sends**: ACKs (receive thread) and DISCONNECT (GUI thread) are serialized by a lock; sends use blocking `sendall` so a partial packet can never hit the wire.
- **Payload cap**: headers claiming more than 32 MiB of payload abort the session with an error instead of hanging or OOMing.
