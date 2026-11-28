[English](troubleshooting.md) | [Bahasa Indonesia](troubleshooting.id.md)

# Pemecahan masalah

Gejala → penyebab → solusi, diurutkan menurut seberapa sering muncul. Semua path dan flag merujuk ke versi 0.4.11.

## Langkah pertama: log dan verifikasi versi

| Apa | Di mana |
|---|---|
| Log sesi (persisten, bertahan antar peluncuran GUI tanpa konsol) | `~/.local/share/spacedesk-client/session.log` |
| Versi klien, per eksekusi | Baris log pertama setiap eksekusi: `spacedesk client X.Y.Z starting` |
| Versi klien, di UI | Cap abu-abu di kanan-bawah panel kontrol; baris Session di overlay Stats pada viewer |
| Versi paket terpasang | `dpkg -s spacedesk-client \| grep Version` |
| Rekaman stream mentah | `--save-stream FILE` (byte payload H.264 Annex-B / MJPEG) |
| Detail tingkat paket | `--debug` (logging verbose dengan hexdump lazy untuk setiap paket) |

Jika perilaku tidak cocok dengan dokumentasi ini, cek dulu baris versi di log — build lama berperilaku berbeda (lihat [changelog](changelog.id.md)).

## Awal yang lambat: 5–45 detik pertama terlihat buruk

**Gejala:** patah-patah, fps rendah, frame gap besar tepat setelah tersambung; lebih buruk setelah perubahan resolusi.

**Penyebab:** warm-up encoder di sisi server. Encoder Windows Media Foundation butuh waktu untuk siap di awal setiap sesi. Ini **bukan bug klien**.

**Solusi:** tunggu dan baca overlay Stats (checkbox Stats di toolbar viewer). Sesi yang sehat memperlihatkan Display fps menanjak ke target dan Frame gap p90/max mereda. Jika display fps tetap rendah *setelah* masa ramp-up, lihat bagian decoder dan jaringan di bawah.

## FPS rendah di WiFi hotspot ponsel

**Gejala:** fps penuh di jaringan router, fps terbatas di hotspot ponsel.

**Penyebab:** hotspot ponsel menjalankan perilaku warm-up power-save yang membatasi throughput.

**Solusi:** pakai jaringan WiFi router (atau ethernet) — WiFi router mencapai 60 fps penuh.

## GPU Intel lama (GeminiLake dan sejenisnya): VA-API gagal atau lambat

**Gejala:** error seperti `start picture failed` atau `Failed to upload buffer` dengan decoder VA, atau fps lebih buruk dengan VA-API dibanding decode software.

**Penyebab:** pada stack GStreamer 1.20.x, VA-API dan konteks GL saling merusak (isu Intel GeminiLake yang dikenal).

**Solusi:**

- Biarkan bawaan: `avdec_h264` + `gtkglsink`. Klien memasangkan otomatis — decoder VA diberi `gtksink`, decode software diberi GL — dan tidak pernah menyusun pasangan VA+GL sendiri.
- Jangan kombinasikan `--decoder vah264dec` (atau `vaapih264dec`) dengan `--sink gl`.
- Terukur di GeminiLake N5000 (1080p60, kualitas 100): `avdec_h264` + GL mencapai ~59–62 fps memakai ~80 % satu core CPU; VA-API + `gtksink` terukur lebih lambat end-to-end karena VA menambah biaya menarik frame kembali dari GPU.
- Jika crash menyisakan pemasangan buruk yang teringat, bersihkan:

```bash
spacedesk-client --reset-fallbacks
```

## Kegagalan sink GL

**Gejala:** viewer gagal dijalankan atau mati dengan error GL/driver/konteks.

**Perilaku/solusi:** klien mencoba ulang sesi dengan `gtksink` secara otomatis dan mengingat pasangan decoder+`gl` yang gagal di `prefs.json` (`failed_pairs`), sehingga kombinasi itu tidak dicoba lagi. `--reset-fallbacks` melupakan ingatan itu jika suatu saat macet. Anda juga bisa memaksa jalur software dengan `--sink gtk`.

## Server terus memutus koneksi saya setelah beberapa detik

**Penyebab:** server memutus klien yang tidak meng-ACK `VIDEO_DATA` selama ~5 detik. Mode ACK `late` bawaan menyesuaikan tempo ACK dengan kecepatan decode nyata; beberapa kondisi server mungkin tidak menyukainya.

**Solusi:** coba varian kompatibilitas:

```bash
spacedesk-client --host 192.168.1.10 --ack-mode early
spacedesk-client --host 192.168.1.10 --ack-echo
```

## Layar statis memperlihatkan bitrate/fps rendah

**Penyebab:** perilaku yang wajar — server hanya mengenkode saat ada perubahan, sehingga desktop yang diam menghasilkan sedikit frame kecil-kecil.

**Solusi:** tidak perlu apa-apa. Nilai performa dari overlay Stats saat layar sedang bergerak.

## Mengedit prefs.json saat aplikasi berjalan

`prefs.json` dimuat sekali saat startup. Edit saat runtime diabaikan dan tertimpa pada penyimpanan berikutnya. Hentikan klien, edit, jalankan lagi.

## Audio: speaker PC jadi senyap

Ini memang diharapkan ketika **spacedesk virtual speaker** di-set sebagai output bawaan Windows: semua audio PC diarahkan ke klien Linux, dan speaker fisik PC tetap senyap sampai Anda mengembalikan output bawaan di pengaturan suara Windows. Audio diputar di klien hanya ketika checkbox Audio di toolbar viewer aktif (atau sesi dijalankan dengan `--audio`); status checkbox tersimpan di `prefs.json`.

## Audio: spam notifikasi reconnect di server

**Penyebab (build lama):** idle timeout menganggap senyapnya PC sebagai tautan mati. Senyap itu legal — server tidak mengirim paket type-14 selagi tidak ada yang diputar — sehingga klien reconnect setiap beberapa detik, membanjiri server dengan notifikasi plug/unplug.

**Solusi:** jalankan 0.4.1 atau lebih baru (tanpa idle timeout audio). Badai reconnect semakin diredam oleh backoff progresif (2 detik × 2^(n−1), maksimal 30 detik) yang ditambahkan di 0.4.10.

## Panduan GL/VA menurut perangkat keras

| Perangkat keras | Rekomendasi |
|---|---|
| iGPU Intel/AMD modern | Bawaan (`avdec_h264` + GL) sudah baik; VA-API tersedia opt-in lewat `--decoder` |
| Intel lama (kelas GeminiLake, GStreamer 1.20) | Pertahankan bawaan; hindari kombinasi VA+GL; perkirakan ~1 core CPU di 1080p60 dengan decode software |
| CPU lemah, GL tidak tersedia | `--sink gtk`; perkirakan fps lebih rendah di resolusi HD+ |

## Mengumpulkan diagnostik untuk laporan bug

1. Catat versinya: baris log dan/atau `dpkg -s spacedesk-client`.
2. Lampirkan `~/.local/share/spacedesk-client/session.log` — berisi statistik stream/decoder/jaringan per 5 detik. **Bersihkan dulu**: berisi hostname dan IP LAN Anda.
3. Reproduksi dengan `--debug` untuk hexdump tingkat paket (juga berisi alamat — bersihkan sebelum dibagikan).
4. Jika masalahnya tampak berhubungan dengan stream, tambahkan `--save-stream capture.h264` dan jelaskan apa yang ditunjukkan rekamannya.
5. Jika kombinasi decoder/sink berperilaku buruk, sebutkan apakah `--reset-fallbacks` mengubahnya.
