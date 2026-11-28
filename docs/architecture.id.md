[English](architecture.md) | [Bahasa Indonesia](architecture.id.md)

# Arsitektur

Seluruh klien hidup dalam satu file, `client/spacedesk_client.py`. File itu terpisah rapi menjadi lapisan protokol (murni stdlib, bisa diuji unit di mana saja), kelas-kelas pipeline GStreamer (video dan audio), dan GUI GTK3. Halaman ini menjelaskan bagaimana bagian-bagian tersebut saling terhubung dan mengapa beberapa keputusan yang tidak sepenuhnya jelas diambil.

## Komponen

| Komponen | Peran |
|---|---|
| `discover_servers()` | Probe broadcast UDP + parsing balasan; dipakai bersama oleh mode `--discover` di CLI dan tombol **Scan** di GUI |
| `SpacedeskProtocol` | Framing 128 byte di atas TCP dengan pembacaan buffered yang bisa dilanjutkan (resumable) dan jalur kirim yang dikunci |
| `SpacedeskClient` | Handshake + loop penerimaan yang toleran, kebijakan ACK, statistik stream/jaringan |
| `GstVideoSink` | Pembangunan dan pengelolaan pipeline video (H.264 atau MJPEG), pemilihan dan fallback decoder/sink |
| `GstAudioSink` | Pipeline pemutaran raw PCM dengan caps yang berubah dinamis per paket |
| `AudioClient` | Koneksi TCP kedua dalam peran speaker, dengan backoff reconnect |
| `SinkGroup` / `FileSink` / `DiscardSink` | Menyalurkan frame ke viewer langsung, ke file `--save-stream`, atau langsung dibuang |
| `ControlPanel` | Jendela utama GTK3: daftar server (discovery + IP manual), pengaturan, **Connect** |
| `ViewerWindow` | Viewer `Gtk.Overlay` layar penuh: toolbar, overlay stats, siklus hidup sesi |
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

## Model threading

| Thread | Jenis | Tugas |
|---|---|---|
| GUI / main | GLib main loop | Semua widget GTK, tick stats 1 detik, tick toolbar 1 detik, percobaan ulang saat idle; pipeline **video** dibuat dan digerakkan di sini |
| `spacedesk-net` | daemon worker | Loop penerimaan TCP: mem-parsing frame, mendorong payload ke `appsrc`, mengirim ACK |
| `spacedesk-discover` | daemon worker | Pemindaian UDP yang dipicu tombol **Scan** (hasil dikirim kembali ke thread GUI) |
| `spacedesk-audio` | daemon thread | Memiliki socket audio **dan** pipeline audio, sehingga tidak ada panggilan GStreamer yang balapan dengan thread lain |
| `spacedesk-audio-bus` | daemon thread | Mem-poll bus pipeline audio untuk error/peringatan |
| Internal GStreamer | streaming threads | Rantai decode/render (tiga streaming thread di pipeline video) |

Pipeline audio sengaja tidak membutuhkan GLib main loop: bus-nya di-poll dengan `timed_pop_filtered`, bukan dengan signal watch, karena main context bersama dimiliki oleh video sink.

## Pipeline video

H.264 (bawaan):

```mermaid
graph LR
    A["appsrc<br/>is-live, block=true,<br/>max-bytes = 2 MiB"] --> Q0["queue q0<br/>max-size-buffers = 8<br/>NOT leaky"]
    Q0 --> P["h264parse"]
    P --> D["decoder<br/>avdec_h264 default<br/>VA-API opt-in"]
    D --> QD["queue<br/>leaky=downstream<br/>3 decoded frames"]
    QD --> S["sink<br/>gtkglsink / gtksink"]
```

- Dengan sink GL, `videoconvert` dilewati: `glsinkbin` mengunggah frame hasil decode dan mengonversi warna di GPU. Jalur non-GL menyisipkan `videoconvert`.
- Varian MJPEG: `appsrc → queue (leaky=downstream, 30 buffers) → jpegdec → queue (leaky=downstream, 3) → videoconvert → sink`. JPEG yang ter-drop bersifat mandiri dan tidak berbahaya, sehingga antrean itu dibuat leaky.

### Mengapa antrean H.264 tidak boleh leaky-drop

Frame H.264 saling bergantung secara codec: P-frame merujuk frame-frame sebelumnya sebagai sumber prediksi. Kehilangan satu NAL/AU merusak rantai referensi, dan gambar berubah menjadi sampah makroblok sampai frame IDR berikutnya. Karena itu `q0` adalah antrean batas thread biasa (8 buffer) tanpa mode leak. Batas latensi yang sesungguhnya datang dari jendela late-ACK dan dari `appsrc block=true`, bukan dari membuang data terenkode. Sebaliknya, frame hasil decode sudah pernah dipakai sebagai referensi dan boleh dibuang dengan aman — karenanya antrean leaky kecil setelah decoder hanya menyimpan 3 frame terbaru agar renderer yang lambat tidak menambah latensi.

### Pemilihan dan pemasangan decoder

- Bawaan: `avdec_h264` (software) dipasangkan dengan sink GL (`gtkglsink` di dalam `glsinkbin`).
- Decoder VA-API (`vah264dec`, `vaapih264dec`) bersifat **opt-in** lewat `--decoder` dan dipasangkan otomatis dengan `gtksink`: pada stack GStreamer 1.20.x, VA-API dan konteks GL saling merusak (isu Intel GeminiLake yang dikenal: `start picture failed` / `Failed to upload buffer`), dan pengukuran A/B menunjukkan VA lebih lambat end-to-end dibanding decode CPU di sana.
- Kandidat decoder diuji sampai status `READY` sebelum dipakai, sehingga driver VA yang hilang gagal lebih awal, bukan di tengah sesi.

## Flow control late-ACK

Server mewajibkan satu `VIDEO_DATA_ACK` per frame dan memutus klien yang diam selama ~5 detik. Karena itu kebijakan ACK menukar dua mode kegagalan satu dengan yang lain:

| Mode | Perilaku | Konsekuensi |
|---|---|---|
| `late` (bawaan) | ACK dikirim hanya setelah `sink.write()` kembali, yaitu setelah pipeline mengambil frame | Decoder yang lambat memperlambat ACK, server menyesuaikan tempo dengan kecepatan decode nyata; latensi tetap terbatas |
| `early` | ACK saat diterima | Perilaku lama; decoder yang lambat menumpuk frame di TCP dan di antrean (latensi terus tumbuh) — tapi gunakan ini jika server berperilaku buruk dengan pacing late |

Mekanisme `late`: `appsrc` dibatasi (`block=true`, max-bytes = 2 MiB). Ketika decoder tertinggal, mendorong satu frame akan memblokir thread penerima, socket berhenti dibaca, jendela TCP terisi, dan ACK melambat — server melihat backpressure itu. Di atas itu, penghitung frame membatasi pipeline: **`MAX_INFLIGHT = 6`** frame boleh didorong tetapi belum diambil oleh thread decoder (~100 ms pada 60 fps). Batas byte saja tidak cukup karena desktop yang sebagian besar statis menghasilkan frame kecil (~1 KB): 2 MiB bisa menampung sekitar 2000 frame, sekitar 30 detik lag. ACK baru dikirim setelah `sink.write()` kembali — sink yang mati tidak pernah memblokir, dan loop melempar error fatal pada giliran berikutnya.

`--ack-echo` adalah fallback kompatibilitas terpisah: ia meng-echo field u32 header VIDEO_DATA @8..28 kembali ke setiap ACK, alih-alih mengirim nol.

## Hardening jendela X pada overlay (0.4.11)

`GdkWindow` GTK3 secara bawaan bersifat client-side (virtual) — tidak punya jendela X sungguhan. Frame video GL melewati double buffering cairo GTK3 dan mengecat ulang semua yang berbagi surface toplevel pada frame rate — itulah flicker overlay di 0.4.10: piksel toolbar dan kotak stats tertimpa oleh paint video, dan toplevel mengecat ulang ~42 kali per detik.

Perbaikannya, semuanya terverifikasi di kode saat ini:

1. Setiap anak overlay (baris toolbar, kotak stats) dibungkus `Gtk.EventBox` berjendela dengan visual RGBA, sehingga translusensinya bertahan.
2. Setelah `show_all()` dan sebelum frame video pertama, `_harden_overlay_windows()` memanggil `ensure_native()` pada wrapper video dan kedua wrapper overlay, memaksa jendela X sungguhan yang secara fisik tidak bisa disentuh paint GL.
3. Jendela video diturunkan di bawah jendela-jendela overlay; wrapper toolbar bersifat `app_paintable` dengan latar transparan; kursor diatur per jendela (kosong di atas video, normal di atas toolbar).
4. Wrapper stats mendapat `set_overlay_pass_through(True)` sehingga pergerakan pointer di bawahnya tetap membangunkan toolbar.

Hasil terukur: churn repaint toplevel turun dari ~42/s ke ~1/s dan overlay berhenti berkedip.

## Klien audio

- Koneksi TCP kedua ke port server yang sama; klien mengirim CONNECTION_START 462 byte yang biasa dengan `clientType = 3` (speaker). Server **tidak mengirim handshake**: paket type-14 langsung mengalir.
- Setiap header type-14 membawa channels/rate/bits-per-sample. Tidak ada negosiasi rate: format di setiap header bersifat otoritatif dan bisa berubah di tengah stream. Caps pipeline di-set ulang setiap kali format berubah; pipeline itu sendiri tidak pernah dibangun ulang: `appsrc → queue (leaky=downstream, 20 buffers / 100 ms) → audioconvert → audioresample → pulsesink` (fallback `autoaudiosink`).
- **Tanpa idle timeout.** Senyapnya PC adalah kondisi legal tanpa paket (buffer siklik yang kosong tidak mengirim apa pun), sehingga timer idle memicu badai reconnect selagi tidak ada yang diputar — teramati langsung sebagai spam notifikasi "connection lost" di server. Karena itu `AUDIO_IDLE_TIMEOUT` adalah `None`; kematian sungguhan (server menutup koneksi, error TCP) tetap terdeteksi lewat jalur penerimaan.
- Reconnect mundur secara progresif: dasar 2 detik × 2^(n−1), dibatasi maksimum 30 detik; sesi yang mengirimkan setidaknya satu paket mengatur ulang tangga ke nilai dasar.
- DISCONNECT dari server atau error pipeline yang fatal mematikan audio secara permanen untuk sesi tersebut — server menolak instance speaker kedua ("existing audio speaker instance found"), dan menyambung ulang akan bertengkar dengan viewer yang mengambil alih.
- Koneksi speaker ditutup tanpa suara saat stop: mengirim DISCONNECT (type 8) tidak diterima dari speaker.

## Penanganan kegagalan dan memori fallback

- Pembangunan pipeline menguji sink dan decoder sebelum menyambungnya; rantai GL adalah `gtkglsink → gtksink → windowed autovideosink`.
- Pada tingkat sesi, kegagalan sink GL mencoba ulang seluruh sesi dengan `gtksink`; kegagalan decoder VA mencoba ulang dengan `avdec_h264`. Percobaan ulang dilewati bila pengguna memaksa pilihan dengan `--sink`/`--decoder`.
- **Pemisahan blame:** error GStreamer yang fatal diatribusikan ke elemen sumbernya. Error fatal yang berasal dari elemen sink itu sendiri (misalnya "Output widget was destroyed" saat jendela ditutup) tidak pernah disimpan sebagai kegagalan decoder — salah blame saat live pernah mengingat `avdec_h264` secara permanen untuk kematian sink.
- Kombinasi decoder+sink yang gagal diingat di `prefs.json` di bawah `failed_pairs` (daftar string `"decoder+sink"`, dibaca secara toleran). `--reset-fallbacks` menghapusnya bersama key legacy `video_sink`/`decoder`.
- Penjaga di lapisan protokol: ukuran payload dibatasi maksimum 32 MiB terhadap header yang korup atau jahat; pembacaan bisa dilanjutkan sehingga socket timeout di tengah frame tidak mendesinkronisasi stream; pengiriman diserialisasi oleh lock sehingga thread penerima (ACK) dan thread GUI (DISCONNECT saat Stop/Esc) tidak pernah saling menyisipkan paket parsial.

## Diagnostik

- `~/.local/share/spacedesk-client/session.log`: semua yang ter-log, plus satu baris statistik per 5 detik waktu stream — fps, Mbps, persentil frame gap, persentil ack→frame dan transfer, throughput link, backpressure `sink.write`.
- Overlay "Stats for nerds" (disegarkan tiap detik) menampilkan: resolusi yang diminta vs aktual, fps/Mbps stream, fps decode dengan nama decoder dan sink, fps tampilan dengan jumlah yang di-drop dan kedalaman antrean, frame gap kini/p50/p90/max, jaringan ack→frame p50/p90, transfer p50/p90 dan throughput, backpressure rata-rata/maks, status/format/paket koneksi audio, serta versi/uptime/jumlah frame/mode ACK sesi.
- `--save-stream FILE` merekam byte payload mentah (H.264 Annex-B atau MJPEG) untuk analisis offline; `--debug` mengaktifkan hexdump lazy untuk setiap paket yang dikirim dan diterima.
