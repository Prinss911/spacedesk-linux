[English](troubleshooting.md) | [Bahasa Indonesia](troubleshooting.id.md)

# Troubleshooting

Symptom → cause → fix, ordered by how often they come up. All paths and flags refer to version 0.4.11.

## First stop: logs and version verification

| What | Where |
|---|---|
| Session log (persistent, survives GUI launches with no console) | `~/.local/share/spacedesk-client/session.log` |
| Client version, per run | First log line of every run: `spacedesk client X.Y.Z starting` |
| Client version, in the UI | Grey stamp bottom-right of the control panel; Session line of the Stats overlay in the viewer |
| Installed package version | `dpkg -s spacedesk-client \| grep Version` |
| Raw stream capture | `--save-stream FILE` (H.264 Annex-B / MJPEG payload bytes) |
| Packet-level detail | `--debug` (verbose logging with a lazy hexdump of every packet) |

If behavior does not match this documentation, check the log's version line first — old builds behave differently (see the [changelog](changelog.md)).

## Slow start: the first 5–45 s look bad

**Symptom:** stutter, low fps, large frame gaps right after connecting; worse after a resolution change.

**Cause:** server-side encoder warm-up. The Windows Media Foundation encoder needs time to spin up at the start of every session. This is **not a client bug**.

**Fix:** wait and read the Stats overlay (Stats checkbox in the viewer toolbar). A healthy session shows Display fps climbing to the target and the Frame gap p90/max settling down. If display fps stays low *after* the ramp-up, look at the decoder and network sections below.

## Low fps on mobile-hotspot WiFi

**Symptom:** full fps on a router network, capped fps on a phone hotspot.

**Cause:** mobile hotspots run power-save warm-up behavior that caps throughput.

**Fix:** use a router WiFi network (or ethernet) — router WiFi reaches the full 60 fps.

## Old Intel GPU (GeminiLake and friends): VA-API fails or is slow

**Symptom:** errors like `start picture failed` or `Failed to upload buffer` with a VA decoder, or worse fps with VA-API than with software decode.

**Cause:** on GStreamer 1.20.x stacks, VA-API and GL contexts are mutually poisonous (known Intel GeminiLake issue).

**Fix:**

- Keep the defaults: `avdec_h264` + `gtkglsink`. The client auto-pairs — VA decoders are given `gtksink`, software decode is given GL — and never builds the VA+GL pair on its own.
- Do not combine `--decoder vah264dec` (or `vaapih264dec`) with `--sink gl`.
- Measured on a GeminiLake N5000 (1080p60, quality 100): `avdec_h264` + GL reached ~59–62 fps using ~80 % of one CPU core; VA-API + `gtksink` measured slower end-to-end because VA adds the cost of downloading frames from the GPU.
- If a crash left a bad pairing remembered, clear it:

```bash
spacedesk-client --reset-fallbacks
```

## GL sink failure

**Symptom:** the viewer fails to start or dies with a GL/driver/context error.

**Behavior/fix:** the client retries the session with `gtksink` automatically and remembers the failed decoder+`gl` pair in `prefs.json` (`failed_pairs`), so it will not try that combination again. `--reset-fallbacks` forgets the memory if it ever gets stuck. You can also force the software path with `--sink gtk`.

## The server keeps disconnecting me after a few seconds

**Cause:** the server disconnects clients that do not ACK `VIDEO_DATA` for ~5 s. The default `late` ACK mode paces ACKs to real decoding speed; some server states may dislike it.

**Fix:** try the compatibility variants:

```bash
spacedesk-client --host 192.168.1.10 --ack-mode early
spacedesk-client --host 192.168.1.10 --ack-echo
```

## Static screen shows low bitrate/fps

**Cause:** legal behavior — the server encodes only on change, so a still desktop produces few, tiny frames.

**Fix:** none needed. Judge performance from the Stats overlay while the screen is moving.

## Editing prefs.json while the app runs

`prefs.json` is loaded once at startup. Runtime edits are ignored and get overwritten on the next save. Stop the client, edit, start it again.

## Audio: the PC speakers went silent

This is expected when the **spacedesk virtual speaker** is set as the Windows default output: all PC audio routes to the Linux client, and the physical PC speakers stay silent until you switch the default output back in Windows sound settings. Audio plays on the client only when the Audio checkbox in the viewer toolbar is enabled (or the session was started with `--audio`); the checkbox state persists in `prefs.json`.

## Audio: reconnect notification spam on the server

**Cause (old builds):** an idle timeout treated PC silence as a dead link. Silence is legal — the server sends no type-14 packets while nothing plays — so the client reconnected every few seconds, spamming the server with plug/unplug notifications.

**Fix:** run 0.4.1 or newer (no audio idle timeout). Reconnect storms are further dampened by a progressive backoff (2 s × 2^(n−1), capped at 30 s) added in 0.4.10.

## Display-specific GL/VA guidance

| Hardware | Recommendation |
|---|---|
| Modern Intel/AMD iGPU | Defaults (`avdec_h264` + GL) are fine; VA-API available opt-in via `--decoder` |
| Old Intel (GeminiLake-class, GStreamer 1.20) | Keep defaults; avoid VA+GL combinations; expect ~1 CPU core at 1080p60 with software decode |
| Weak CPU, GL unavailable | `--sink gtk`; expect lower fps at HD+ resolutions |

## Collecting diagnostics for a bug report

1. Note the version: log line and/or `dpkg -s spacedesk-client`.
2. Attach `~/.local/share/spacedesk-client/session.log` — it contains per-5 s stream/decoder/network statistics. **Scrub it first**: it includes your LAN hostnames and IPs.
3. Reproduce with `--debug` for packet-level hexdumps (also contains addresses — scrub before sharing).
4. If the issue looks stream-related, add `--save-stream capture.h264` and describe what the capture shows.
5. If a decoder/sink combination behaves badly, mention whether `--reset-fallbacks` changes it.
