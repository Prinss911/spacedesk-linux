[English](install.md) | [Bahasa Indonesia](install.id.md)

# Instalasi

Cara membangun, memasang, dan menjalankan `spacedesk-client` di target Linux, plus referensi konfigurasi lengkap.

## Persyaratan

Target utama: Linux Mint 21/22 (basis Ubuntu 22.04), X11. Diuji terhadap spacedesk server 2.2.34.

| Paket (apt) | Menyediakan | Diperlukan untuk |
|---|---|---|
| `python3` (≥ 3.8) | Interpreter | Semua hal |
| `python3-gi` | PyGObject | GUI GTK3 |
| `python3-gst-1.0` | Binding Python GStreamer | Pipeline video dan audio |
| `gstreamer1.0-plugins-base` | `videoconvert`, `audioconvert`, `audioresample` | Kelengkapan dasar pipeline |
| `gstreamer1.0-plugins-good` | `jpegdec`, `pulsesink` / `autoaudiosink` | MJPEG dan audio |
| `gstreamer1.0-libav` | `avdec_h264` | Decode H.264 bawaan |
| `gstreamer1.0-gtk3` | `gtksink` | Tampilan video dalam widget GTK |
| `gstreamer1.0-gl` | `gtkglsink`, `glsinkbin` | Rendering GPU |

Opsional, hanya untuk decode VA-API opt-in (`--decoder vah264dec` / `vaapih264dec`):

| Paket | Menyediakan |
|---|---|
| `gstreamer1.0-plugins-bad` + `intel-media-va-driver` / `mesa-va-drivers` | `vah264dec` |
| `gstreamer1.0-vaapi` | `vaapih264dec` |

Satu baris instalasi untuk set yang wajib:

```bash
sudo apt install python3 python3-gi python3-gst-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-libav gstreamer1.0-gtk3 gstreamer1.0-gl
```

Di mesin Windows, pasang dan jalankan perangkat lunak server spacedesk resmi (tersedia dari datronicsoft).

## Build .deb

Jalankan ini **di mesin Linux** — `dpkg-deb` harus tersedia:

```bash
bash client/packaging/build_deb.sh
```

Yang dilakukan skrip: membaca versi dari file control Debian, menyiapkan `debian-tree` statis ditambah `spacedesk_client.py` saat ini, membuat md5sums, dan menjalankan `dpkg-deb --build`. Keluaran: `client/spacedesk-client_<version>_all.deb` (untuk versi 0.4.11: `client/spacedesk-client_0.4.11_all.deb`).

## Instal

```bash
sudo dpkg -i client/spacedesk-client_0.4.11_all.deb
```

atau buka `.deb` dengan GDebi, yang menyelesaikan daftar dependensi dari repositori secara otomatis. Jika `dpkg -i` mengeluhkan dependensi yang hilang, lanjutkan dengan `sudo apt -f install`.

### Apa yang terpasang

| Path | Keterangan |
|---|---|
| `/usr/bin/spacedesk-client` | Skrip launcher; menolak berjalan tanpa display dan mencetak petunjuk CLI headless sebagai gantinya |
| `/usr/share/spacedesk-client/spacedesk_client.py` | Kode klien |
| `/usr/share/applications/spacedesk-client.desktop` | Entri menu "spacedesk Client" (kategori: Network, Utility) |
| `/usr/share/icons/hicolor/scalable/apps/spacedesk-client.svg` | Ikon menu |

`postinst` paket menyegarkan database desktop dan cache ikon.

## Uninstal

```bash
sudo apt remove spacedesk-client
```

Data pengguna di bawah `~/.config/spacedesk-client/` dan `~/.local/share/spacedesk-client/` tidak dihapus otomatis; hapus direktori-direktori itu jika ingin mulai benar-benar bersih.

## prefs.json

Path: `~/.config/spacedesk-client/prefs.json`. File dimuat sekali saat startup — **edit yang dilakukan saat aplikasi berjalan diabaikan dan akan tertimpa** pada penyimpanan berikutnya. Hentikan aplikasi sebelum mengedit.

| Key | Tipe | Arti |
|---|---|---|
| `audio_enabled` | bool | Status terakhir checkbox Audio di toolbar viewer; dipulihkan pada sesi berikutnya |
| `stats_overlay` | bool | Status terakhir checkbox Stats (bawaan: true) |
| `failed_pairs` | daftar string `"decoder+sink"` | Kombinasi decoder/sink yang gagal dan dilewati oleh pemasangan otomatis |
| `video_sink` | `"gtk"` | Key legacy yang ditulis oleh 0.4.9 dan lebih lama; dihormati sebagai override eksplisit, tidak pernah ditulis lagi |
| `decoder` | `"avdec_h264"` | Key legacy; perlakuan sama |

Pengaturan koneksi (host, resolusi, skala, FPS, kualitas, kompresi) **tidak** disimpan — semuanya kembali ke bawaan setiap kali aplikasi dijalankan. Menghapus file mengembalikan semuanya ke bawaan; `--reset-fallbacks` hanya menghapus key fallback (`video_sink`, `decoder`, `failed_pairs`).

## Referensi CLI lengkap

Flag persis seperti yang didefinisikan oleh `build_arg_parser()` di `client/spacedesk_client.py`:

| Flag | Default | Deskripsi |
|---|---|---|
| `--host IP` | — | IP/hostname server spacedesk (master Windows); kosongkan untuk GUI |
| `--port N` | `28252` | Port TCP |
| `--width N` | `1920` | Lebar display virtual yang diminta |
| `--height N` | `1080` | Tinggi display virtual yang diminta |
| `--fps N` | `30` | Framerate yang diminta; `0` = auto |
| `--scale PERCENT` | `100` | Salah satu dari 50, 75, 100, 125, 150; diterapkan ke `--width`/`--height`, dibulatkan ke angka genap |
| `--quality N` | `80` | Kualitas, 0–100 |
| `--compression TYPE` | `4` | Tipe kompresi CS native @36: `4` = H.264 (terverifikasi langsung), `3` = MJPEG |
| `--ack-mode {late,early}` | `late` | `late` mengirim ACK setelah decoder menerima frame (server menyesuaikan tempo sendiri, latensi rendah); `early` mengirim ACK saat diterima (pakai jika server memutus koneksi Anda) |
| `--ack-echo` | off | Echo field u32 header VIDEO_DATA @8..28 ke setiap ACK (coba jika ACK nol membuat koneksi diputus) |
| `--decoder ELEMENT` | `auto` | Elemen decoder H.264: `auto` = `avdec_h264`; VA perangkat keras bersifat opt-in (`vah264dec` / `vaapih264dec`) dan dipasangkan otomatis dengan `gtksink` |
| `--sink {auto,gl,gtk}` | `auto` | `auto`/`gl` = `gtkglsink` (GPU, fallback sendiri ke `gtk`); `gtk` = `gtksink` (CPU/cairo). `--no-gui` selalu memakai `gtk` |
| `--windowed` | off | Paksa `autovideosink` berjendela alih-alih jendela layar penuh |
| `--no-gui` | off | Jangan buka panel kontrol GTK (mode headless; butuh `--host`) |
| `--audio` | off | Sekaligus membuka koneksi TCP kedua (speaker) dan memutar audio dari master |
| `--discover` | off | Probe discovery UDP di port 28252 (tidak perlu `--host`) |
| `--save-stream FILE` | — | Sekaligus menulis stream H.264 (Annex-B) mentah ke FILE |
| `--debug` | off | Logging verbose termasuk hexdump lazy untuk setiap paket (pakai saat offset tampak salah pada versi server tertentu) |
| `--reset-fallbacks` | off | Lupakan pasangan decoder+sink yang diingat (`failed_pairs`) dan key legacy `video_sink`/`decoder`, lalu coba opsi terbaik lagi |

Tanpa `--host` dan dengan display yang bisa dipakai, klien menjalankan GUI; `--host` (atau `--discover`) beralih ke mode CLI. Kode keluar: `0` saat sukses, `130` saat Ctrl+C, `1` saat error koneksi/jaringan.

## Menjalankan dari kode sumber (tanpa paket)

.deb yang terpasang hanya membungkus satu file kode sumber, jadi menjalankan dari checkout setara:

```bash
# GUI (needs a display and the apt packages above)
python3 client/spacedesk_client.py

# CLI connect
python3 client/spacedesk_client.py --host 192.168.1.10 --audio

# LAN scan
python3 client/spacedesk_client.py --discover
```

Headless (misalnya lewat SSH polos): berikan `--no-gui --host ...`. Pemakaian GTK/GStreamer dijaga, jadi klien tetap berjalan: tanpa display ia memperingatkan bahwa jendela video langsung tidak bisa dibuat dan melanjutkan — kombinasikan dengan `--save-stream FILE` jika ingin stream ditulis ke disk. Pengalaman menonton penuh butuh sesi desktop.

Jalankan rangkaian tes (murni stdlib, bekerja di Linux dan Windows, tanpa GStreamer):

```bash
cd /path/to/spacedesk-linux
python3 -I -m unittest discover -s "$(pwd)/client/tests" -v
```

52 tes mencakup framing header, pembangunan/parsing CONNECTION_START, parsing balasan discovery dan perhitungan skala, pembacaan parsial, hexdump, satu sesi integrasi terhadap server TCP tiruan (mock), timeout, protokol audio dan sesi klien, renderer stats, konsistensi versi, pemasangan decoder otomatis, memori failed-pair, dan backoff reconnect audio.
