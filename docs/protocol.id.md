[English](protocol.md) | [Bahasa Indonesia](protocol.id.md)

# Protokol jaringan spacedesk (catatan clean-room)

Halaman ini mendokumentasikan protokol **sebagaimana diimplementasikan** di `client/spacedesk_client.py`. Standar kebenarannya (ground truth) adalah spacedesk **server 2.2.34** yang berjalan langsung; perilaku server yang lebih lama dicatat di tempat klien masih menoleransinya.

## Metodologi clean-room

Semua di sini diturunkan dari tiga sumber, tanpa kode vendor, isi installer, atau keluaran dekompilator yang direproduksi di proyek ini:

1. **Observasi jaringan langsung** terhadap server spacedesk 2.2.34 sungguhan — tangkapan discovery UDP dan tangkapan sesi TCP memakai hexdump `--debug` milik klien.
2. **Implementasi referensi echoscreen berlisensi MIT yang publik**, yang mendokumentasikan protokol era spacedesk 2.2.15 dan menjadi titik awal untuk framing dan skema identifikasi.
3. **Analisis statis** untuk jalur speaker audio (koneksi TCP kedua), dicek silang terhadap server 2.2.34; jalur pemutaran audio bekerja secara langsung tetapi semula diturunkan secara statis.

Di tempat perilaku era 2.2.15 berbeda dari 2.2.34, halaman ini menyatakan mana yang diimplementasikan klien dan mana yang hanya ditoleransi.

## Ikhtisar transport

| Transport | Port | Tujuan |
|---|---|---|
| UDP | 28252 | Discovery: probe broadcast, balasan server |
| TCP | 28252 | Sesi video (koneksi "display", clientType 0) |
| TCP (koneksi kedua) | 28252 | Audio opsional (koneksi "speaker", clientType 3) |

## Discovery UDP

Klien menyiarkan broadcast ke UDP 28252 — ke `255.255.255.255`, ke alamat broadcast asli setiap interface, dan ke tebakan broadcast `/24` — bergilir melalui empat payload probe: datagram kosong, magic ASCII `SPACEDESK-NET-CLIENT`, magic yang sama di-padding nol hingga 128 byte, dan header 128 byte dengan type 0 dan ukuran payload 0. Klien juga melakukan bind ke UDP 28252 sendiri untuk menangkap pengumuman dan balasan yang ditujukan ke port terkenal itu. Pemindaian mendengarkan selama **5 detik**.

Balasan dikenali sebagai datagram 264 atau 308 byte dengan tata letak berikut (teramati langsung terhadap 2.2.34):

| Offset | Ukuran | Field |
|---|---|---|
| `0x000` | hingga `0x104` | Hostname, UTF-16LE, diakhiri NUL |
| `0x104` | 4 | Port TCP, u32 LE (teramati 28252) |
| `0x108`… | 4 masing-masing | u32 tambahan pada varian 308 byte (teramati 10, 4, 8, 11 — arti tidak diketahui, diabaikan) |

## Framing TCP

Setiap paket adalah **header little-endian 128 byte** diikuti payload:

| Offset | Tipe | Field |
|---|---|---|
| 0 | i32 LE | Tipe paket |
| 4 | i32 LE | Ukuran payload dalam byte |
| 8–127 | — | Nol dari klien; server memakai u32-u32 ini pada VIDEO_DATA sebagai metadata frame |

Klien menolak header apa pun yang mengklaim payload lebih besar dari 32 MiB (`MAX_PAYLOAD`) — pembatasan sanity terhadap header yang korup atau jahat.

## Tipe paket

Sebagaimana diimplementasikan dan ditoleransi oleh klien:

| Type | Name | Arah | Arti |
|---|---|---|---|
| 0 | CONNECTION_START / Identification | klien → server (selalu); server → klien hanya pada ≤ 2.2.15 | Penyiapan sesi |
| 1 | PING / PONG | server → klien / klien → server | Server mengirim ping; klien menjawab PONG (nilai 2 di offset header 12) |
| 2 | VIDEO_DATA / FrameBuffer | server → klien | Satu frame video terenkode |
| 3 | Visibility | server → klien | Ditoleransi dan di-log (flag visible @8) |
| 4 | CursorPosition | server → klien | Ditoleransi dan di-log (2.2.34 mengirimnya tepat setelah CS klien; kosong di tangkapan) |
| 7 | VIDEO_DATA_ACK / FlowControlAck | klien → server | Flow control: satu ACK per frame VIDEO_DATA |
| 8 | DISCONNECT | kedua arah | Mengakhiri sesi |
| 14 | AudioSpeaker | server → klien | Potongan audio PCM mentah (hanya koneksi speaker) |

Enum tipe lengkap yang teramati di lapangan: 5 CursorBitmap, 6 PowerSuspend, 9 Rotation, 10 Mouse, 11 Keyboard, 12 Touch. Klien ini tidak mengirim satu pun dari 9–12 — sifatnya view-only.

## CONNECTION_START (klien → server)

Total **462 byte** = header 128 byte + payload 334 byte. Offset field header (terverifikasi langsung terhadap 2.2.34):

| Offset | Nilai | Arti |
|---|---|---|
| 8 | 4 | Protocol major |
| 12 | 8 | Protocol minor (server menerima 7 atau 8) |
| 16 | 0 atau 3 | Tipe klien: 0 = keluarga display, 3 = speaker (audio) — server merutekan koneksi berdasarkan field ini |
| 20 | 1 | Tipe OS (1 = klien Windows) |
| 24 | 3 | Konstanta kompresi (validasi menerima {0, 3} kecuali byte flag @38 bit0 = 1, yang di-set paket kita) |
| 28 | 2 | Konstanta |
| 32 | 0–100 | Kualitas |
| 36 | u16 | Tipe kompresi: **4 = H.264**, **3 = MJPEG** (keduanya terverifikasi langsung) |
| 38 | u16 | 1 (byte flag; bit0 di-set) |
| 44 | u16 | Framerate (0 = auto) |
| 46 | u16 | 4 (konstanta) |
| 48 | 1 | Konstanta (keluarga OS) |
| 52 | i32 | Lebar display virtual |
| 88 | i32 | Tinggi display virtual |
| 124 | i32 | Tipe lisensi (0 = gratis) |

Payload: string `"{MD5(hostname) formatted as UUID} {hostname}"`, UTF-16LE, di-padding nol hingga 334 byte. Koneksi speaker mengirim paket 462 byte yang sama dengan clientType = 3 di offset 16.

Catatan untuk implementer: varian viewer **web** dari paket ini memakai offset berbeda (kompresi @24, resolusi klien @56/@92). Tata letak native di atas adalah yang terverifikasi langsung terhadap 2.2.34 dan yang dikirim klien ini.

## Handshake server (2.2.34, terkonfirmasi langsung)

Server 2.2.34 **tidak** mengirim CONNECTION_START miliknya sendiri (perilaku itu milik server ≤ 2.2.15; CS mereka tetap di-parsing dan di-log dengan anggun jika muncul). Urutan yang teramati setelah CS klien:

1. CursorPosition (type 4, kosong di tangkapan)
2. Visibility (type 3, flag visible @8 — teramati 0 lalu 1, bisa berulang)
3. PING (type 1, kosong) — klien menjawab PONG, kapan pun
4. Frame VIDEO_DATA (type 2) mulai seketika; setiap frame wajib di-ACK

```mermaid
sequenceDiagram
    participant C as Client (Linux)
    participant S as Server (Windows 2.2.34)
    Note over C,S: UDP discovery
    C->>S: broadcast probes (UDP 28252)
    S-->>C: reply: hostname UTF-16LE + TCP port
    Note over C,S: TCP display connection
    C->>S: CONNECTION_START (462 B: resolution, quality, compression=4, clientType=0)
    S-->>C: CursorPosition (type 4)
    S-->>C: Visibility (type 3)
    S->>C: PING (type 1)
    C-->>S: PONG (type 1, value 2 @12)
    loop video stream
        S-->>C: VIDEO_DATA (type 2, H.264 Annex-B / MJPEG)
        C-->>S: VIDEO_DATA_ACK (type 7, after decode in late mode)
    end
    opt audio enabled
        C->>S: TCP CONNECTION_START (clientType=3)
        loop audio
            S-->>C: AudioSpeaker (type 14, raw PCM)
        end
    end
    C->>S: DISCONNECT (type 8) on Stop / Escape
```

## Semantik VIDEO_DATA dan ACK

- **Payload**: H.264 dalam format byte-stream Annex-B (`video/x-h264,stream-format=byte-stream,alignment=au`) atau MJPEG (JFIF; SOI `ff d8 ff e0` teramati).
- Server membawa metadata per-frame di field u32 header @8..28; klien meng-log-nya setiap 60 frame tetapi tidak membutuhkannya untuk pemutaran.
- **Flow control adalah ACK per frame.** Klien yang tidak mengirim ACK selama ~5 detik diputus oleh server.
- **Mode late ACK (bawaan)**: ACK dikirim hanya setelah pipeline GStreamer klien mengambil frame. Ini membuat server menyesuaikan temponya dengan kecepatan nyata decoder sementara latensi tetap dibatasi oleh jendela inflight 6 frame (lihat [architecture.id.md](architecture.id.md)). `--ack-mode early` mengembalikan ACK-saat-diterima untuk server yang berperilaku buruk dengan pacing late; `--ack-echo` meng-echo field u32 header kembali di setiap ACK sebagai fallback kompatibilitas lain.
- **DISCONNECT (type 8)** dari salah satu sisi mengakhiri sesi display.

## Paket speaker audio (type 14)

Dikirim di koneksi speaker tanpa handshake, langsung setelah CS klien. Field header:

| Offset | Tipe | Field |
|---|---|---|
| 4 | u32 | CountBytesBuffer (ukuran payload) |
| 8 | u32 | CountChannels |
| 12 | u32 | CountSamplesPerSec |
| 16 | u32 | CountBitsPerSample (teramati 16; driver master yang menentukan) |
| 20 | u32 | Cermin dari @4 (diabaikan) |

Payload: **PCM interleaved mentah, signed little-endian**. Tidak ada **negosiasi rate**: format di *setiap* header bersifat otoritatif dan bisa berubah di tengah stream; klien men-set ulang caps pipeline-nya setiap kali berubah. Format master yang tipikal: S16LE, 2 channel, 48000 Hz.

Catatan perilaku, semuanya disengaja:

- **Tidak ada paket selama PC senyap adalah kondisi legal** (server tidak mengirim apa pun dari buffer siklik yang kosong), sehingga klien tidak punya idle timeout di koneksi ini. Timer idle di sini memicu badai reconnect, terlihat langsung sebagai spam notifikasi "connection lost" di server.
- Tipe masuk yang diterima di koneksi speaker: {1, 6, 7, 9..13}; klien hanya pernah menjawab PONG yang dipicu PING.
- **DISCONNECT (type 8) tidak diterima dari speaker**: klien berhenti dengan menutup socket tanpa mengirimnya.

## Catatan ketahanan

- **Pembacaan resumable**: socket timeout di tengah header atau payload tidak pernah kehilangan alignment; pembacaan berikutnya melanjutkan paket yang sama.
- **Pengiriman terserialisasi**: ACK (thread penerima) dan DISCONNECT (thread GUI) diserialisasi oleh lock; pengiriman memakai `sendall` yang blocking sehingga paket parsial tidak pernah sampai ke jaringan.
- **Batas payload**: header yang mengklaim payload lebih dari 32 MiB menghentikan sesi dengan error, bukan menggantung atau kehabisan memori (OOM).
