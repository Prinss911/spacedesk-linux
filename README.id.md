[English](README.md) | [Bahasa Indonesia](README.id.md)

# spacedesk-linux

Reimplementasi *clean-room* tidak resmi dari sebuah *klien* spacedesk untuk Linux: mengubah desktop Linux menjadi **layar kedua** bagi PC Windows yang menjalankan server spacedesk.

> **Penafian**
>
> Proyek ini **tidak resmi** dan **tidak berafiliasi dengan, tidak didukung oleh, dan tidak terhubung dengan datronicsoft**, pembuat spacedesk.
> Ini adalah **reimplementasi clean-room**: protokol jaringan ("wire protocol") direkonstruksi hanya dari observasi jaringan dan materi referensi publik. Tidak ada kode sumber vendor, biner, installer, atau aset berbrand yang digunakan atau direproduksi.
> "spacedesk" adalah merek dagang milik datronicsoft; nama tersebut digunakan di sini semata untuk mengidentifikasi interoperabilitas.
> Perangkat lunak ini disediakan apa adanya — **gunakan dengan risiko Anda sendiri**.

## Apa ini

Versi klien **0.4.11**, diuji terhadap spacedesk **server 2.2.34** (Windows) di Linux Mint 21/22 (X11, MATE).

- **Klien Python 3 satu file**: `client/spacedesk_client.py` (~3.300 baris), GTK3 + GStreamer.
- **Monitor kedua view-only**: menerima video dan audio, tidak meneruskan input sama sekali — pilihan desain yang disengaja.
- **Lapisan protokol murni stdlib**: bisa diuji unit di mana saja (52 tes di `client/tests/test_protocol.py`).
- **Paket Debian** untuk Linux Mint 21/22 (basis Ubuntu 22.04).

## Fitur

| Area | Fungsinya |
|---|---|
| Discovery | Pemindaian broadcast UDP (~5 detik) menemukan server spacedesk di LAN; entri IP host manual sebagai fallback |
| Panel kontrol | Panel GTK3: daftar server, resolusi (native laptop terdeteksi otomatis atau kustom hingga 7680×4320), skala 50–150 %, FPS auto/30/60, kualitas 0–100, kompresi H.264 atau MJPEG |
| Viewer layar penuh | Rendering `Gtk.Overlay` + GStreamer `gtkglsink` (OpenGL), fallback otomatis ke `gtksink`; Escape atau Stop mengakhiri sesi dengan bersih |
| View-only | Tidak ada mouse, keyboard, atau sentuhan yang pernah dikirim ke master — PC utama tetap memegang inputnya sendiri (disengaja sejak 0.4.7) |
| Toolbar sembunyi-otomatis | Baris Stats/Audio/Stop semi-transparan di atas video; tersembunyi setelah ~4 detik idle, muncul kembali saat mouse digerakkan; kursor kosong di atas video |
| "Stats for nerds" | Overlay: resolusi, fps/bitrate stream, fps decoder, fps tampilan/jumlah yang di-drop, frame gap p50/p90/max, jaringan ack→frame/transfer/throughput, status/format audio, uptime sesi + versi klien |
| Video | H.264 utama (encoder Media Foundation di server), MJPEG opsional; fallback decoder/sink otomatis dengan pemisahan blame; flow control late-ACK dengan latensi terbatas |
| Audio (opsional) | Koneksi TCP kedua ke port server yang sama; pemutaran raw PCM; tanpa idle timeout (senyap itu legal); reconnect dengan backoff progresif |
| Diagnostik | `session.log` bergulir dengan statistik stream/decoder/jaringan per 5 detik; rekaman mentah via `--save-stream`; hexdump via `--debug`; `--reset-fallbacks` |
| Packaging | `build_deb.sh` membangun `spacedesk-client_0.4.11_all.deb`: launcher menu, ikon, wrapper `/usr/bin/spacedesk-client` |

Toggle Audio, toggle overlay Stats, dan pasangan fallback decoder/sink yang diingat disimpan di `~/.config/spacedesk-client/prefs.json`. Pengaturan koneksi tidak disimpan — lihat [docs/install.id.md](docs/install.id.md).

## Mulai cepat

Di mesin Windows, pasang dan jalankan perangkat lunak server spacedesk resmi (tersedia dari datronicsoft). Lalu, di mesin Linux (diuji di Linux Mint 21/22, X11):

### 1. Pasang dependensi

```bash
sudo apt install python3 python3-gi python3-gst-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-libav gstreamer1.0-gtk3 gstreamer1.0-gl
```

### 2. Build .deb

Jalankan ini **di mesin Linux** (butuh `dpkg-deb`):

```bash
bash client/packaging/build_deb.sh
# -> client/spacedesk-client_0.4.11_all.deb
```

### 3. Instal

```bash
sudo dpkg -i client/spacedesk-client_0.4.11_all.deb
# or open the .deb with GDebi
```

### 4. Jalankan

Entri menu **spacedesk Client**, atau dari terminal:

```bash
spacedesk-client
```

## Menggunakan GUI

1. Jalankan klien — panel kontrol terbuka.
2. Klik **Scan**: klien menyiarkan probe UDP selama ~5 detik dan mencantumkan setiap server yang ditemukan. Jika tidak ada yang ditemukan, ketik IP server (misalnya `192.168.1.10`) di kolom entri manual.
3. Pilih pengaturan Anda:
   - **Resolution** — "Laptop native" (terdeteksi otomatis dari layar) atau lebar × tinggi kustom (640–7680 × 480–4320, angka genap).
   - **Scale** — 50/75/100/125/150 %. Di atas 100 % memberi lebih banyak area desktop dengan ukuran UI lebih kecil; di bawah 100 % memperbesar (zoom in).
   - **FPS** — Auto (0), 30, atau 60. **Quality** — 0–100.
   - **Compression** — H.264 (bawaan, terverifikasi langsung) atau MJPEG.
4. Klik **Connect**. Jendela viewer layar penuh terbuka.
5. Gerakkan mouse untuk memunculkan toolbar:
   - **Stats** — menampilkan/menyembunyikan overlay "Stats for nerds".
   - **Audio** — memulai/menghentikan koneksi speaker (status toggle diingat).
   - **Stop** — mengakhiri sesi. **Escape** berfungsi sama.
6. Untuk mendengar audio PC di klien Linux, aktifkan **Audio** dan atur *spacedesk virtual speaker* sebagai perangkat output bawaan di Windows. Seluruh suara PC lalu diputar di klien; speaker PC tetap senyap sampai Anda mengembalikan output bawaan.

## Penggunaan baris perintah

Tanpa `--host` (dan dengan display), klien menjalankan GUI. Semua flag, persis seperti yang diimplementasikan di `build_arg_parser()`:

| Flag | Default | Deskripsi |
|---|---|---|
| `--host IP` | — | IP/hostname server spacedesk (master Windows); kosongkan untuk GUI |
| `--port N` | `28252` | Port TCP |
| `--width N` | `1920` | Lebar display virtual yang diminta |
| `--height N` | `1080` | Tinggi display virtual yang diminta |
| `--fps N` | `30` | Framerate yang diminta; `0` = auto |
| `--scale PERCENT` | `100` | Salah satu dari 50, 75, 100, 125, 150; diterapkan ke `--width`/`--height`, dibulatkan ke angka genap |
| `--quality N` | `80` | Kualitas, 0–100 |
| `--compression TYPE` | `4` | Tipe kompresi native: `4` = H.264 (terverifikasi langsung), `3` = MJPEG |
| `--ack-mode {late,early}` | `late` | `late` mengirim ACK setelah decoder menerima frame (latensi terbatas); `early` mengirim ACK saat diterima (pakai jika server memutus koneksi Anda) |
| `--ack-echo` | off | Echo field header VIDEO_DATA @8..28 ke setiap ACK (varian fallback jika ACK berisi nol membuat koneksi Anda diputus) |
| `--decoder ELEMENT` | `auto` | Elemen decoder H.264: `auto` = `avdec_h264`; `vah264dec`/`vaapih264dec` mengaktifkan VA-API (dipasangkan otomatis dengan `gtksink`) |
| `--sink {auto,gl,gtk}` | `auto` | `gl` = `gtkglsink` (GPU; fallback sendiri ke `gtk`), `gtk` = `gtksink` (CPU/cairo) |
| `--windowed` | off | Paksa `autovideosink` berjendela alih-alih jendela layar penuh |
| `--no-gui` | off | Mode headless (butuh `--host`) |
| `--audio` | off | Sekaligus membuka koneksi TCP kedua (speaker) dan memutar audio dari master |
| `--discover` | off | Probe discovery UDP di port 28252, lalu keluar |
| `--save-stream FILE` | — | Sekaligus menulis stream H.264 (Annex-B) / MJPEG mentah ke FILE |
| `--debug` | off | Logging verbose termasuk hexdump lazy untuk setiap paket |
| `--reset-fallbacks` | off | Lupakan pasangan decoder+sink yang diingat (`failed_pairs`) serta key legacy `video_sink`/`decoder` |

Contoh:

```bash
# scan the LAN for servers
python3 client/spacedesk_client.py --discover

# headless connect with audio
python3 client/spacedesk_client.py --host 192.168.1.10 --audio

# 60 fps H.264 with GPU rendering
python3 client/spacedesk_client.py --host 192.168.1.10 --fps 60 --sink gl
```

## Cara kerja sebuah sesi

Discovery berjalan lewat UDP, sesi video lewat satu koneksi TCP, dan (opsional) audio lewat koneksi TCP kedua ke port yang sama. Detail lengkap di [docs/protocol.id.md](docs/protocol.id.md).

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

## Persyaratan

| Persyaratan | Catatan |
|---|---|
| Linux Mint 21/22 (X11, MATE) | Target utama (basis Ubuntu 22.04); Wayland belum diuji |
| Python 3.8+ dengan PyGObject | `python3-gi` |
| GStreamer 1.x dengan binding Python | `python3-gst-1.0` |
| `gstreamer1.0-libav` | Menyediakan `avdec_h264`, decoder bawaan |
| `gstreamer1.0-gl` + `gstreamer1.0-gtk3` | Sink OpenGL di dalam widget GTK |
| `gstreamer1.0-plugins-base`, `gstreamer1.0-plugins-good` | Elemen videoconvert, jpegdec, dan audio |
| Server spacedesk Windows | Klien ini diuji terhadap versi 2.2.34 |

## Struktur repo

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

`client/spacedesk-client_<version>_all.deb` muncul setelah Anda membangun paket; itu artefak build, bukan kode sumber.

## Keterbatasan yang diketahui

- **View-only** — tidak ada penerusan mouse, keyboard, atau sentuhan ke master.
- **Tanpa enkripsi, tanpa autentikasi kata sandi.**
- Tidak ada mode pointer absolut.
- Diujikan di X11 (Linux Mint 21/22); Wayland belum diuji.
- 5–45 detik pertama setiap sesi menanjak perlahan (warm-up encoder di sisi server) — lihat [docs/troubleshooting.id.md](docs/troubleshooting.id.md).

## Dokumentasi

| Dokumen | Isi |
|---|---|
| [docs/install.id.md](docs/install.id.md) | Persyaratan, build dan instal, key prefs.json, referensi CLI lengkap, menjalankan dari kode sumber |
| [docs/architecture.id.md](docs/architecture.id.md) | Komponen, model threading, pipeline video/audio, late-ACK, hardening overlay |
| [docs/protocol.id.md](docs/protocol.id.md) | Discovery, framing, tipe paket, handshake, semantik ACK, audio, metodologi clean-room |
| [docs/troubleshooting.id.md](docs/troubleshooting.id.md) | Gejala → penyebab → solusi, log, panduan GL/VA, verifikasi versi |
| [docs/changelog.id.md](docs/changelog.id.md) | Riwayat versi |

## Kontributor

- **GLM 5.3 Flash** (Zhipu AI) — agent pemrogram: implementasi client, dukungan rekonstruksi protokol, packaging, dokumentasi.
- **Prinss911** — pemilik proyek: arahan, pengujian di perangkat nyata, publikasi.
