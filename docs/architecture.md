[English](architecture.md) | [Bahasa Indonesia](architecture.id.md)

# Architecture

The whole client lives in one file, `client/spacedesk_client.py`. It separates cleanly into a protocol layer (pure stdlib, unit-testable anywhere), GStreamer pipeline classes (video and audio), and a GTK3 GUI. This page describes how those pieces fit together and why a few non-obvious decisions were made.

## Components

| Component | Role |
|---|---|
| `discover_servers()` | UDP broadcast probes + reply parsing; shared by the CLI `--discover` mode and the GUI **Scan** button |
| `SpacedeskProtocol` | 128-byte framing over TCP with resumable, buffered reads and a locked send path |
| `SpacedeskClient` | Handshake + tolerant receive loop, ACK policy, stream/network statistics |
| `GstVideoSink` | Video pipeline construction and management (H.264 or MJPEG), decoder/sink selection and fallback |
| `GstAudioSink` | Raw-PCM playback pipeline with caps that change dynamically per packet |
| `AudioClient` | Second TCP connection in the speaker role, with reconnect backoff |
| `SinkGroup` / `FileSink` / `DiscardSink` | Fan frames out to the live viewer, the `--save-stream` file, or nowhere |
| `ControlPanel` | GTK3 main window: server list (discovery + manual IP), settings, **Connect** |
| `ViewerWindow` | Fullscreen `Gtk.Overlay` viewer: toolbar, stats overlay, session lifecycle |
| `load_prefs()` / `save_prefs()` | `~/.config/spacedesk-client/prefs.json` |

```mermaid
graph LR
    subgraph GUI thread
        CP[ControlPanel] --> VW[ViewerWindow]
        VW --> SG[SinkGroup]
        VW --> AC[AudioClient]
        VW --> ST[Stats overlay]
    end
    SG --> GVS[GstVideoSink]
    AC --> GAS[GstAudioSink]
    subgraph Worker threads
        SC[SpacedeskClient<br/>spacedesk-net] --> SP[SpacedeskProtocol]
        AC --> GAS
    end
    SP -->|TCP 28252<br/>video| SRV[(spacedesk server<br/>Windows)]
    AC -->|TCP 28252<br/>audio| SRV
    DS[discover_servers] -->|UDP 28252| SRV
    CP --> DS
    SC --> SG
```

## Threading model

| Thread | Kind | Work |
|---|---|---|
| GUI / main | GLib main loop | All GTK widgets, the 1 s stats tick, the 1 s toolbar tick, idle retries; the **video** pipeline is created and driven here |
| `spacedesk-net` | daemon worker | TCP receive loop: parse frames, push payloads into `appsrc`, send ACKs |
| `spacedesk-discover` | daemon worker | UDP scan triggered by the **Scan** button (results posted back to the GUI thread) |
| `spacedesk-audio` | daemon thread | Owns the audio socket **and** the audio pipeline, so no GStreamer call races with another thread |
| `spacedesk-audio-bus` | daemon thread | Polls the audio pipeline bus for errors/warnings |
| GStreamer internal | streaming threads | The decode/render chain (three streaming threads in the video pipeline) |

The audio pipeline deliberately avoids needing a GLib main loop: its bus is polled with `timed_pop_filtered` instead of a signal watch, because the shared main context belongs to the video sink.

## Video pipeline

H.264 (default):

```mermaid
graph LR
    A["appsrc<br/>is-live, block=true,<br/>max-bytes = 2 MiB"] --> Q0["queue q0<br/>max-size-buffers = 8<br/>NOT leaky"]
    Q0 --> P["h264parse"]
    P --> D["decoder<br/>avdec_h264 default<br/>VA-API opt-in"]
    D --> QD["queue<br/>leaky=downstream<br/>3 decoded frames"]
    QD --> S["sink<br/>gtkglsink / gtksink"]
```

- With the GL sink, `videoconvert` is skipped: `glsinkbin` uploads the decoded frame and converts colors on the GPU. Non-GL paths insert `videoconvert`.
- MJPEG variant: `appsrc → queue (leaky=downstream, 30 buffers) → jpegdec → queue (leaky=downstream, 3) → videoconvert → sink`. A dropped JPEG is self-contained and harmless, so that queue is leaky.

### Why the H.264 queue must never leaky-drop

H.264 frames are codec-interdependent: P-frames reference earlier frames as prediction sources. Losing a single NAL/AU corrupts the reference chain, and the picture turns into macroblock garbage until the next IDR frame. For that reason `q0` is a plain thread-boundary queue (8 buffers) with no leak mode. The real latency bound comes from the late-ACK window and from `appsrc block=true`, not from dropping encoded data. Decoded frames, in contrast, have already served as references and may be dropped safely — hence the small leaky queue after the decoder keeps only the newest 3 so a slow renderer never adds latency.

### Decoder selection and pairing

- Default: `avdec_h264` (software) paired with the GL sink (`gtkglsink` inside `glsinkbin`).
- VA-API decoders (`vah264dec`, `vaapih264dec`) are **opt-in** via `--decoder` and are auto-paired with `gtksink`: on GStreamer 1.20.x stacks, VA-API and GL contexts are mutually poisonous (known Intel GeminiLake issue: `start picture failed` / `Failed to upload buffer`), and A/B measurements showed VA slower end-to-end than CPU decode there.
- Decoder candidates are probed to `READY` before use, so a missing VA driver fails early instead of mid-session.

## Late-ACK flow control

The server requires one `VIDEO_DATA_ACK` per frame and disconnects a client that stays silent for ~5 s. The ACK policy therefore trades two failure modes against each other:

| Mode | Behavior | Consequence |
|---|---|---|
| `late` (default) | ACK is sent only after `sink.write()` returned, i.e. after the pipeline took the frame | A slow decoder slows the ACKs, the server paces itself to real decoding speed; latency stays bounded |
| `early` | ACK on receipt | Old behavior; a slow decoder piles frames up in TCP and queues (growing latency) — but use it if a server misbehaves with late pacing |

Mechanics of `late`: `appsrc` is bounded (`block=true`, max-bytes = 2 MiB). When the decoder is behind, pushing a frame blocks the receive thread, the socket stops being read, the TCP window fills, and the ACKs slow down — the server sees the backpressure. On top of that, a frame counter bounds the pipeline: **`MAX_INFLIGHT = 6`** frames may be pushed but not yet taken by the decoder thread (~100 ms at 60 fps). Byte limits alone are not enough because a mostly-static desktop produces tiny frames (~1 KB): 2 MiB could hold roughly 2000 frames, about 30 s of lag. The ACK is sent only once `sink.write()` has returned — a dead sink never blocks, and the loop raises on the fatal error at the next turn.

`--ack-echo` is a separate compatibility fallback: it echoes the VIDEO_DATA header u32 fields @8..28 back into each ACK instead of sending zeros.

## Overlay X-window hardening (0.4.11)

GTK3 `GdkWindow`s are client-side (virtual) by default — they have no real X window. GL video frames bypass GTK3's cairo double buffering and repaint everything that shares the toplevel surface at frame rate, which was the 0.4.10 overlay flicker: toolbar and stats box pixels were overwritten by the video paint, and the toplevel repainted ~42 times per second.

The fix, all verified in the current code:

1. Each overlay child (toolbar row, stats box) is wrapped in a windowed `Gtk.EventBox` with an RGBA visual, so translucency survives.
2. After `show_all()` and before the first video frame, `_harden_overlay_windows()` calls `ensure_native()` on the video wrapper and both overlay wrappers, forcing real X windows that a GL paint physically cannot touch.
3. The video window is lowered below the overlay windows; the toolbar wrapper is `app_paintable` with a transparent background; cursors are set per window (blank over the video, normal over the toolbar).
4. The stats wrapper gets `set_overlay_pass_through(True)` so pointer motion beneath it still wakes the toolbar.

Measured result: toplevel repaint churn dropped from ~42/s to ~1/s and the overlays stopped flickering.

## Audio client

- Second TCP connection to the same server port; the client sends the normal 462-byte CONNECTION_START with `clientType = 3` (speaker). The server sends **no handshake**: type-14 packets start flowing directly.
- Each type-14 header carries channels/rate/bits-per-sample. There is no rate negotiation: the format in every header is authoritative and may change mid-stream. The pipeline's caps are re-set whenever the format changes; the pipeline itself is never rebuilt: `appsrc → queue (leaky=downstream, 20 buffers / 100 ms) → audioconvert → audioresample → pulsesink` (fallback `autoaudiosink`).
- **No idle timeout.** PC silence is a legal no-packet state (an empty cyclic buffer sends nothing), so an idle timer causes a reconnect storm while nothing plays — observed live as "connection lost" notification spam on the server. `AUDIO_IDLE_TIMEOUT` is therefore `None`; real deaths (server close, TCP error) are still detected via the receive path.
- Reconnects back off progressively: base 2 s × 2^(n−1), capped at 30 s; a session that delivered at least one packet resets the ladder to the base.
- A server DISCONNECT or a fatal pipeline error disables audio permanently for the session — the server rejects a second speaker instance ("existing audio speaker instance found"), and reconnecting would fight the viewer that took over.
- The speaker connection is closed silently on stop: sending DISCONNECT (type 8) is not accepted from speakers.

## Failure handling and fallback memory

- Pipeline construction probes sinks and decoders before wiring them; the GL chain is `gtkglsink → gtksink → windowed autovideosink`.
- At session level, a GL sink failure retries the whole session with `gtksink`; a VA decoder failure retries with `avdec_h264`. Retries are skipped when the user forced a choice with `--sink`/`--decoder`.
- **Blame separation:** a fatal GStreamer error is attributed to its source element. A fatal coming from the sink element itself (for example "Output widget was destroyed" at window close) is never persisted as a decoder failure — a live misblame once permanently remembered `avdec_h264` for a sink death.
- Failed decoder+sink combinations are remembered in `prefs.json` under `failed_pairs` (list of `"decoder+sink"` strings, read tolerantly). `--reset-fallbacks` clears them together with the legacy `video_sink`/`decoder` keys.
- Protocol-layer guards: payload sizes are capped at 32 MiB against corrupt or hostile headers; reads are resumable so a socket timeout mid-frame cannot desync the stream; sends are serialized by a lock so the receive thread (ACKs) and the GUI thread (DISCONNECT on Stop/Esc) never interleave partial packets.

## Diagnostics

- `~/.local/share/spacedesk-client/session.log`: everything logged, plus one stat line per 5 s of stream time — fps, Mbps, frame-gap percentiles, ack→frame and transfer percentiles, link throughput, `sink.write` backpressure.
- The "Stats for nerds" overlay (refreshed every second) renders: requested vs actual resolution, stream fps/Mbps, decode fps with decoder and sink names, display fps with dropped counts and queue depth, frame gap now/p50/p90/max, network ack→frame p50/p90, transfer p50/p90 and throughput, backpressure avg/max, audio connection state/format/packets, and session version/uptime/frame count/ACK mode.
- `--save-stream FILE` records the raw payload bytes (H.264 Annex-B or MJPEG) for offline analysis; `--debug` enables the lazy hexdump of every packet sent and received.
