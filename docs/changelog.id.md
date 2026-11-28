[English](changelog.md) | [Bahasa Indonesia](changelog.id.md)

# Riwayat versi

Terbaru di atas. Hanya tonggak yang terverifikasi yang dicantumkan; pasangan versi yang dirilis bersamaan berbagi satu bagian.

## 0.4.11

- **Perbaikan flicker overlay.** Jendela GTK3 secara bawaan bersifat client-side, sehingga paint GL per-frame menimpa piksel widget overlay. Kini video dan widget overlay (toolbar, kotak stats) dipaksa ke jendela X sungguhan (`ensure_native`), jendela video ditumpuk paling bawah, wrapper toolbar transparan, dan kursor diatur per jendela. Efek terukur: churn repaint toplevel turun dari ~42/s ke ~1/s.

## 0.4.10

- Pemasangan decoder/sink otomatis: `avdec_h264` + GL (`gtkglsink`) menjadi bawaan; decoder VA-API bersifat opt-in dan dipasangkan otomatis dengan `gtksink`.
- Persistensi fallback per kombinasi: pasangan decoder+sink yang gagal diingat per kombinasi (`failed_pairs`).
- Perbaikan kebisingan: backoff reconnect audio dan level log yang lebih bersih.

## 0.4.8 / 0.4.9

- Diagnostik jaringan per-frame: latensi ack→frame, waktu transfer, dan throughput link di log dan overlay stats.
- Perbaikan penutupan jendela.
- String versi ditampilkan di UI dan ditulis pada baris awal sesi di setiap log.

## 0.4.6 / 0.4.7

- Monitor kesehatan decoder plus rantai fallback decoder/sink otomatis dengan pemisahan blame.
- **Desain ulang view-only:** penerusan mouse dan keyboard dihapus dengan sengaja — perangkat Linux adalah monitor kedua, bukan perangkat input.

## 0.4.2

- Overlay "Stats for nerds" (monospace, gaya CRD, segarkan 1 detik).

## 0.4.1

- Perbaikan badai reconnect audio: koneksi audio tidak lagi punya idle timeout — senyapnya PC adalah kondisi legal tanpa paket, dan timer idle lama memicu badai reconnect (dengan spam notifikasi "connection lost" di server) setiap kali tidak ada yang diputar.

## 0.4.0

- Kontribusi penulisan ulang besar:
  - Mode late-ACK dengan jendela inflight terbatas (server menyesuaikan tempo dengan kecepatan decode nyata, latensi berkurang).
  - `gtkglsink` sebagai sink bawaan dengan fallback `gtksink`.
  - Pemilihan decoder otomatis.
  - Penerimaan resumable (socket timeout di tengah frame tidak lagi mendesinkronisasi stream).
  - Era peta keyboard lengkap.
  - (Penerusan input dihapus lagi kemudian — lihat 0.4.6/0.4.7.)

## 0.3.0

- Pemutaran speaker audio lewat koneksi TCP kedua (raw PCM, paket type-14).
- Preferensi decode GPU (VA-API).
- Perbaikan state-wait: pipeline live diterima ketika perubahan state mengembalikan ASYNC; hanya FAILURE yang fatal.

## 0.2.0

- Rilis end-to-end yang pertama kali benar-benar bekerja: panel kontrol GTK dengan discovery UDP, viewer layar penuh, H.264 terverifikasi langsung, dukungan MJPEG, penerusan mouse+keyboard (dihapus di versi berikutnya), overlay Stop, dan paket `.deb`.
