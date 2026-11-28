[English](changelog.md) | [Bahasa Indonesia](changelog.id.md)

# Changelog

Newest first. Only verified milestones are listed; paired versions that shipped together share a section.

## 0.4.11

- **Overlay flicker fix.** GTK3 windows are client-side by default, so per-frame GL painting overwrote the overlay widgets' pixels. The video and the overlay widgets (toolbar, stats box) are now forced onto real X windows (`ensure_native`), the video window is stacked lowest, the toolbar wrapper is transparent, and cursors are set per window. Measured effect: top-level repaint churn dropped from ~42/s to ~1/s.

## 0.4.10

- Automatic decoder/sink pairing: `avdec_h264` + GL (`gtkglsink`) is the default; VA-API decoders are opt-in and get auto-paired with `gtksink`.
- Per-combination fallback persistence: failed decoder+sink pairs are remembered per combination (`failed_pairs`).
- Noise fixes: audio reconnect backoff and cleaner log levels.

## 0.4.8 / 0.4.9

- Per-frame network diagnostics: ack→frame latency, transfer time, and link throughput in the log and the stats overlay.
- Window-close fix.
- Version string shown in the UI and written to every log line's session start.

## 0.4.6 / 0.4.7

- Decoder health monitor plus an automatic decoder/sink fallback chain with blame separation.
- **View-only redesign:** mouse and keyboard forwarding deliberately removed — the Linux device is a second monitor, not an input device.

## 0.4.2

- "Stats for nerds" overlay (monospace, CRD style, 1 s refresh).

## 0.4.1

- Audio reconnect storm fix: the audio connection no longer has an idle timeout — PC silence is a legal no-packet state, and the old idle timer caused a reconnect storm (with "connection lost" notification spam on the server) whenever nothing played.

## 0.4.0

- Major rewrite contribution:
  - Late-ACK mode with a bounded inflight window (server paces itself to real decode speed, reduced latency).
  - `gtkglsink` as the default sink with `gtksink` fallback.
  - Decoder auto-selection.
  - Resumable receive (socket timeouts mid-frame no longer desync the stream).
  - Full keyboard map era.
  - (Input forwarding was removed again later — see 0.4.6/0.4.7.)

## 0.3.0

- Audio speaker playback over a second TCP connection (raw PCM, type-14 packets).
- GPU decode preference (VA-API).
- State-wait fix: live pipelines are accepted when the state change returns ASYNC; only FAILURE is fatal.

## 0.2.0

- First working end-to-end release: GTK control panel with UDP discovery, fullscreen viewer, live-verified H.264, MJPEG support, mouse+keyboard forwarding (removed in later versions), Stop overlay, and `.deb` packaging.
