[English](README.md) | [Bahasa Indonesia](README.id.md)

# spacedesk-linux

An unofficial, clean-room reimplementation of a spacedesk *client* for Linux: it turns a Linux desktop into a **second screen** for a Windows PC running the spacedesk server.

> **Disclaimer**
>
> This project is **unofficial** and is **not affiliated with, endorsed by, or connected to datronicsoft**, the maker of spacedesk.
> It is a **clean-room reimplementation**: the wire protocol was reconstructed from network observation and public reference material only. No vendor source code, binaries, installers, or branded assets were used or reproduced.
> "spacedesk" is a trademark of datronicsoft; the name is used here solely to identify interoperability.
> The software is provided as-is — **use at your own risk**.

## What it is

Client version **0.4.11**, tested against spacedesk **server 2.2.34** (Windows) on Linux Mint 21/22 (X11, MATE).

- **Single-file Python 3 client**: `client/spacedesk_client.py` (~3,300 lines), GTK3 + GStreamer.
- **View-only second monitor**: receives video and audio, forwards no input — deliberate design.
- **Pure-stdlib protocol layer**: unit-testable anywhere (52 tests in `client/tests/test_protocol.py`).
- **Debian packaging** for Linux Mint 21/22 (Ubuntu 22.04 base).

## Features

| Area | What it does |
|---|---|
| Discovery | UDP broadcast scan (~5 s) finds spacedesk servers on the LAN; manual host IP entry as fallback |
| Control panel | GTK3 panel: server list, resolution (laptop native auto-detected or custom up to 7680×4320), scale 50–150 %, FPS auto/30/60, quality 0–100, compression H.264 or MJPEG |
| Fullscreen viewer | `Gtk.Overlay` + GStreamer `gtkglsink` (OpenGL) rendering, automatic fallback to `gtksink`; Escape or Stop ends the session cleanly |
| View-only | No mouse, keyboard, or touch is ever sent to the master — the primary PC keeps its own input (deliberate since 0.4.7) |
| Auto-hiding toolbar | Semi-transparent Stats/Audio/Stop row over the video; hides after ~4 s idle, reappears on mouse move; blank cursor over the video |
| "Stats for nerds" | Overlay: resolution, stream fps/bitrate, decoder fps, display fps/dropped, frame gap p50/p90/max, network ack→frame/transfer/throughput, audio state/format, session uptime + client version |
| Video | H.264 primary (server Media Foundation encoder), MJPEG optional; automatic decoder/sink fallback with blame separation; late-ACK flow control with bounded latency |
| Audio (optional) | Second TCP connection to the same server port; raw PCM playback; no idle timeout (silence is legal); reconnect with progressive backoff |
| Diagnostics | Rolling `session.log` with per-5 s stream/decoder/network stats; `--save-stream` raw capture; `--debug` hexdump; `--reset-fallbacks` |
| Packaging | `build_deb.sh` builds `spacedesk-client_0.4.11_all.deb`: menu launcher, icon, `/usr/bin/spacedesk-client` wrapper |

The Audio toggle, the Stats overlay toggle, and the remembered decoder/sink fallback pairs persist in `~/.config/spacedesk-client/prefs.json`. Connection settings are not persisted — see [docs/install.md](docs/install.md).

## Quick start

On the Windows machine, install and start the official spacedesk server software (available from datronicsoft). Then, on the Linux machine (tested on Linux Mint 21/22, X11):

### 1. Install dependencies

```bash
sudo apt install python3 python3-gi python3-gst-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-libav gstreamer1.0-gtk3 gstreamer1.0-gl
```

### 2. Build the .deb

Run this **on the Linux machine** (needs `dpkg-deb`):

```bash
bash client/packaging/build_deb.sh
# -> client/spacedesk-client_0.4.11_all.deb
```

### 3. Install

```bash
sudo dpkg -i client/spacedesk-client_0.4.11_all.deb
# or open the .deb with GDebi
```

### 4. Launch

Menu entry **spacedesk Client**, or from a terminal:

```bash
spacedesk-client
```

## Using the GUI

1. Start the client — the control panel opens.
2. Click **Scan**: the client broadcasts UDP probes for ~5 s and lists every server found. If nothing is found, type the server's IP (for example `192.168.1.10`) in the manual entry field.
3. Pick your settings:
   - **Resolution** — "Laptop native" (auto-detected from the screen) or a custom width × height (640–7680 × 480–4320, even numbers).
   - **Scale** — 50/75/100/125/150 %. Above 100 % gives more desktop area at a smaller UI size; below 100 % zooms in.
   - **FPS** — Auto (0), 30, or 60. **Quality** — 0–100.
   - **Compression** — H.264 (default, live-verified) or MJPEG.
4. Click **Connect**. The fullscreen viewer opens.
5. Move the mouse to reveal the toolbar:
   - **Stats** — toggles the "Stats for nerds" overlay.
   - **Audio** — starts/stops the speaker connection (the toggle is remembered).
   - **Stop** — ends the session. **Escape** does the same.
6. To hear the PC's audio on the Linux client, enable **Audio** and set the *spacedesk virtual speaker* as the default output device in Windows. All PC sound then plays on the client; the PC speakers stay silent until you switch the default output back.

## Command-line usage

Without `--host` (and with a display), the client launches the GUI. All flags, exactly as implemented in `build_arg_parser()`:

| Flag | Default | Description |
|---|---|---|
| `--host IP` | — | IP/hostname of the spacedesk server (Windows master); omit for GUI |
| `--port N` | `28252` | TCP port |
| `--width N` | `1920` | Requested virtual display width |
| `--height N` | `1080` | Requested virtual display height |
| `--fps N` | `30` | Requested framerate; `0` = auto |
| `--scale PERCENT` | `100` | One of 50, 75, 100, 125, 150; applied to `--width`/`--height`, rounded to even numbers |
| `--quality N` | `80` | Quality, 0–100 |
| `--compression TYPE` | `4` | Native compression type: `4` = H.264 (live-verified), `3` = MJPEG |
| `--ack-mode {late,early}` | `late` | `late` ACKs after the decoder accepted the frame (bounded latency); `early` ACKs on receipt (use if the server drops you) |
| `--ack-echo` | off | Echo the VIDEO_DATA header fields @8..28 into each ACK (fallback variant if zeroed ACKs get you dropped) |
| `--decoder ELEMENT` | `auto` | H.264 decoder element: `auto` = `avdec_h264`; `vah264dec`/`vaapih264dec` opt into VA-API (auto-paired with `gtksink`) |
| `--sink {auto,gl,gtk}` | `auto` | `gl` = `gtkglsink` (GPU; falls back to `gtk` by itself), `gtk` = `gtksink` (CPU/cairo) |
| `--windowed` | off | Force the windowed `autovideosink` instead of the fullscreen window |
| `--no-gui` | off | Headless mode (requires `--host`) |
| `--audio` | off | Also open the second (speaker) TCP connection and play the master's audio |
| `--discover` | off | UDP discovery probe on port 28252, then exit |
| `--save-stream FILE` | — | Also write the raw H.264 (Annex-B) / MJPEG stream to FILE |
| `--debug` | off | Verbose logging including a lazy hexdump of every packet |
| `--reset-fallbacks` | off | Forget the remembered decoder+sink pairings (`failed_pairs`) and the legacy `video_sink`/`decoder` keys |

Examples:

```bash
# scan the LAN for servers
python3 client/spacedesk_client.py --discover

# headless connect with audio
python3 client/spacedesk_client.py --host 192.168.1.10 --audio

# 60 fps H.264 with GPU rendering
python3 client/spacedesk_client.py --host 192.168.1.10 --fps 60 --sink gl
```

## How a session works

Discovery runs over UDP, the video session over one TCP connection, and (optionally) audio over a second TCP connection to the same port. Full details in [docs/protocol.md](docs/protocol.md).

```mermaid
sequenceDiagram
    participant C as Linux client
    participant S as Windows server (2.2.34)
    C->>S: UDP broadcast probes (port 28252)
    S-->>C: reply: hostname (UTF-16LE) + TCP port
    C->>S: TCP CONNECTION_START (462 B: resolution, quality, compression)
    S-->>C: CursorPosition, Visibility, PING
    C-->>S: PONG
    loop video stream
        S-->>C: VIDEO_DATA (H.264 Annex-B or MJPEG)
        C-->>S: VIDEO_DATA_ACK (one per frame)
    end
    opt audio enabled
        C->>S: TCP CONNECTION_START with clientType=3 (speaker)
        S-->>C: type-14 packets: raw PCM, format in every header
    end
```

## Requirements

| Requirement | Notes |
|---|---|
| Linux Mint 21/22 (X11, MATE) | Primary target (Ubuntu 22.04 base); Wayland untested |
| Python 3.8+ with PyGObject | `python3-gi` |
| GStreamer 1.x with Python bindings | `python3-gst-1.0` |
| `gstreamer1.0-libav` | Provides `avdec_h264`, the default decoder |
| `gstreamer1.0-gl` + `gstreamer1.0-gtk3` | OpenGL sink inside a GTK widget |
| `gstreamer1.0-plugins-base`, `gstreamer1.0-plugins-good` | videoconvert, jpegdec, audio elements |
| Windows spacedesk server | Version 2.2.34 is what this client was tested against |

## Repo layout

```
spacedesk-linux/
├── README.md
├── docs/
│   ├── architecture.md       # components, threading, pipelines
│   ├── changelog.md          # version history
│   ├── install.md            # build/install, prefs.json, full CLI reference
│   ├── protocol.md           # clean-room wire protocol notes
│   └── troubleshooting.md    # symptom → cause → fix
└── client/
    ├── spacedesk_client.py   # the whole client (protocol, pipelines, GUI)
    ├── packaging/
    │   ├── build_deb.sh      # builds the .deb (run on the Linux machine)
    │   └── debian-tree/      # control, postinst, wrapper, .desktop, icon
    └── tests/
        └── test_protocol.py  # 52 unit/integration tests (pure stdlib)
```

`client/spacedesk-client_<version>_all.deb` appears when you build the package; it is a build artifact, not source.

## Known limitations

- **View-only** — no mouse, keyboard, or touch forwarding to the master.
- **No encryption, no password authentication.**
- No absolute-pointer mode.
- Tested on X11 (Linux Mint 21/22); Wayland is untested.
- The first 5–45 s of every session ramp up slowly (server-side encoder warm-up) — see [docs/troubleshooting.md](docs/troubleshooting.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/install.md](docs/install.md) | Requirements, build and install, prefs.json keys, full CLI reference, running from source |
| [docs/architecture.md](docs/architecture.md) | Components, threading model, video/audio pipelines, late-ACK, overlay hardening |
| [docs/protocol.md](docs/protocol.md) | Discovery, framing, packet types, handshake, ACK semantics, audio, clean-room methodology |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptom → cause → fix, logs, GL/VA guidance, version verification |
| [docs/changelog.md](docs/changelog.md) | Version history |

## Contributors

- **GLM 5.3 Flash** (Zhipu AI) — coding agent: client implementation, protocol reconstruction support, packaging, documentation.
- **Prinss911** — project owner: direction, testing on real hardware, publishing.
