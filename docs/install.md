[English](install.md) | [Bahasa Indonesia](install.id.md)

# Install

How to build, install, and run `spacedesk-client` on the Linux target, plus the full configuration reference.

## Requirements

Primary target: Linux Mint 21/22 (Ubuntu 22.04 base), X11. Tested against spacedesk server 2.2.34.

| Package (apt) | Provides | Needed for |
|---|---|---|
| `python3` (≥ 3.8) | Interpreter | Everything |
| `python3-gi` | PyGObject | GTK3 GUI |
| `python3-gst-1.0` | GStreamer Python bindings | Video and audio pipelines |
| `gstreamer1.0-plugins-base` | `videoconvert`, `audioconvert`, `audioresample` | Pipeline plumbing |
| `gstreamer1.0-plugins-good` | `jpegdec`, `pulsesink` / `autoaudiosink` | MJPEG and audio |
| `gstreamer1.0-libav` | `avdec_h264` | Default H.264 decoding |
| `gstreamer1.0-gtk3` | `gtksink` | Video display in a GTK widget |
| `gstreamer1.0-gl` | `gtkglsink`, `glsinkbin` | GPU rendering |

Optional, only for opt-in VA-API decoding (`--decoder vah264dec` / `vaapih264dec`):

| Package | Provides |
|---|---|
| `gstreamer1.0-plugins-bad` + `intel-media-va-driver` / `mesa-va-drivers` | `vah264dec` |
| `gstreamer1.0-vaapi` | `vaapih264dec` |

One install line for the required set:

```bash
sudo apt install python3 python3-gi python3-gst-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-libav gstreamer1.0-gtk3 gstreamer1.0-gl
```

On the Windows machine, install and start the official spacedesk server software (available from datronicsoft).

## Build the .deb

Run this **on the Linux machine** — `dpkg-deb` must be available:

```bash
bash client/packaging/build_deb.sh
```

What the script does: reads the version from the Debian control file, stages the static `debian-tree` plus the current `spacedesk_client.py`, generates md5sums, and runs `dpkg-deb --build`. Output: `client/spacedesk-client_<version>_all.deb` (for version 0.4.11: `client/spacedesk-client_0.4.11_all.deb`).

## Install

```bash
sudo dpkg -i client/spacedesk-client_0.4.11_all.deb
```

or open the `.deb` with GDebi, which resolves the dependency list from the repositories automatically. If `dpkg -i` complains about missing dependencies, follow up with `sudo apt -f install`.

### What gets installed

| Path | What |
|---|---|
| `/usr/bin/spacedesk-client` | Launcher script; refuses to run without a display and prints the headless CLI hint instead |
| `/usr/share/spacedesk-client/spacedesk_client.py` | The client code |
| `/usr/share/applications/spacedesk-client.desktop` | Menu entry "spacedesk Client" (categories: Network, Utility) |
| `/usr/share/icons/hicolor/scalable/apps/spacedesk-client.svg` | Menu icon |

The package's `postinst` refreshes the desktop database and the icon cache.

## Uninstall

```bash
sudo apt remove spacedesk-client
```

User data under `~/.config/spacedesk-client/` and `~/.local/share/spacedesk-client/` is not removed automatically; delete those directories if you want a fully clean slate.

## prefs.json

Path: `~/.config/spacedesk-client/prefs.json`. The file is loaded once at startup — **edits made while the app is running are ignored and will be overwritten** on the next save. Stop the app before editing.

| Key | Type | Meaning |
|---|---|---|
| `audio_enabled` | bool | Last state of the Audio checkbox in the viewer toolbar; restored on the next session |
| `stats_overlay` | bool | Last state of the Stats checkbox (default: true) |
| `failed_pairs` | list of `"decoder+sink"` strings | Decoder/sink combinations that failed and are skipped by the automatic pairing |
| `video_sink` | `"gtk"` | Legacy key written by 0.4.9 and older; honored as an explicit override, never written again |
| `decoder` | `"avdec_h264"` | Legacy key; same treatment |

Connection settings (host, resolution, scale, FPS, quality, compression) are **not** persisted — they reset to their defaults at each launch. Deleting the file returns everything to defaults; `--reset-fallbacks` clears only the fallback keys (`video_sink`, `decoder`, `failed_pairs`).

## Full CLI reference

Flags exactly as defined by `build_arg_parser()` in `client/spacedesk_client.py`:

| Flag | Default | Description |
|---|---|---|
| `--host IP` | — | IP/hostname of the spacedesk server (Windows master); omit for GUI |
| `--port N` | `28252` | TCP port |
| `--width N` | `1920` | Requested virtual display width |
| `--height N` | `1080` | Requested virtual display height |
| `--fps N` | `30` | Requested framerate; `0` = auto |
| `--scale PERCENT` | `100` | One of 50, 75, 100, 125, 150; applied to `--width`/`--height`, rounded to even numbers |
| `--quality N` | `80` | Quality, 0–100 |
| `--compression TYPE` | `4` | Native CS compression type @36: `4` = H.264 (live-verified), `3` = MJPEG |
| `--ack-mode {late,early}` | `late` | `late` ACKs after the decoder accepted the frame (server paces itself, low latency); `early` ACKs on receipt (use if the server drops you) |
| `--ack-echo` | off | Echo the VIDEO_DATA header u32 fields @8..28 into each ACK (try if zeroed ACKs get the connection dropped) |
| `--decoder ELEMENT` | `auto` | H.264 decoder element: `auto` = `avdec_h264`; hardware VA is opt-in (`vah264dec` / `vaapih264dec`) and is auto-paired with `gtksink` |
| `--sink {auto,gl,gtk}` | `auto` | `auto`/`gl` = `gtkglsink` (GPU, falls back to `gtk` by itself); `gtk` = `gtksink` (CPU/cairo). `--no-gui` always uses `gtk` |
| `--windowed` | off | Force the windowed `autovideosink` instead of the fullscreen window |
| `--no-gui` | off | Do not open the GTK control panel (headless mode; requires `--host`) |
| `--audio` | off | Also open the second (speaker) TCP connection and play the master's audio |
| `--discover` | off | UDP discovery probe on port 28252 (no `--host` needed) |
| `--save-stream FILE` | — | Also write the raw H.264 (Annex-B) stream to FILE |
| `--debug` | off | Verbose logging including a lazy hexdump of every packet (use when offsets look wrong on a server version) |
| `--reset-fallbacks` | off | Forget the remembered decoder+sink pairings (`failed_pairs`) and the legacy `video_sink`/`decoder` keys, then try the best options again |

Without `--host` and with a usable display, the client starts the GUI; `--host` (or `--discover`) switches to CLI modes. Exit codes: `0` on success, `130` on Ctrl+C, `1` on connection/network errors.

## Running from source (without packaging)

The installed `.deb` only wraps the single source file, so running from a checkout is equivalent:

```bash
# GUI (needs a display and the apt packages above)
python3 client/spacedesk_client.py

# CLI connect
python3 client/spacedesk_client.py --host 192.168.1.10 --audio

# LAN scan
python3 client/spacedesk_client.py --discover
```

Headless (for example over plain SSH): pass `--no-gui --host ...`. The GTK/GStreamer usage is guarded, so the client still runs: without a display it warns that no live video window could be created and continues — combine it with `--save-stream FILE` if you want the stream written to disk. The full viewing experience requires a desktop session.

Run the test suite (pure stdlib, works on Linux and Windows, no GStreamer needed):

```bash
cd /path/to/spacedesk-linux
python3 -I -m unittest discover -s "$(pwd)/client/tests" -v
```

52 tests cover the header framing, CONNECTION_START building/parsing, discovery reply parsing and scale math, partial reads, hexdumps, an integration session against a mock TCP server, timeouts, the audio protocol and client session, the stats renderer, version consistency, decoder auto-pairing, failed-pair memory, and audio reconnect backoff.
