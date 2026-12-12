# ADR-0003: Efek samping alur uang lewat transactional outbox

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: backend · Temuan: L-33 (R1-10, R2-03, R4-13), P1-13
- Kode: `backend/core/outbox.py`, `backend/services/outbox_handlers.py`

## Konteks
Alur uang (GR, mark-paid, payment run, …) menjalankan notifikasi, WhatsApp/Telegram, hook AI dan cek anomali
"setelah commit, best-effort". Proses yang mati tepat sesudah commit (restart, OOM, deploy) menghilangkan efek itu
tanpa jejak; efek yang gagal hanya tercatat di log.

## Keputusan
- Niat efek samping ditulis sebagai dokumen koleksi `outbox` DI DALAM transaksi yang sama dengan dokumen bisnis:
  `await outbox.enqueue(kind, payload, key=...)` di `_write()`; commit → niat pasti ada, abort → ikut batal.
- Sesudah commit `await outbox.flush([key])` mengirim segera; sisanya dikirim job `outbox_dispatch` (tiap menit).
- Jaminan at-least-once: klaim atomik per entri (beberapa worker tidak mengirim entri sama), lease 300 dtk untuk
  pekerja yang mati, backoff 30 dtk × 2^n (maks 1 jam), `dead` setelah `MAX_ATTEMPTS` (8) → audit_log + alarm,
  terlihat di Admin › Monitoring, bisa dikirim ulang.
- `key` unik = idempotensi enqueue (retry transaksi/klik ganda tidak menggandakan entri). Handler per `kind`
  didaftarkan di `services/outbox_handlers.py` dan WAJIB idempoten (menerima `dispatch_key`).
- Mode fallback (tanpa transaksi): enqueue menulis langsung, galatnya dicatat & ditelan (perilaku lama). Di dalam
  transaksi galat enqueue diteruskan — lebih baik transaksi batal daripada efek hilang diam-diam.
- Retensi: hanya entri `done` dihapus setelah 30 hari (registri `core/collections.py`).

## Konsekuensi
- Efek samping tidak hilang; kegagalan terlihat dan bisa ditindaklanjuti.
- Efek bisa terkirim lebih dari sekali → handler harus idempoten; tanpa `flush` efek tertunda ≤ 1 menit.
- Efek samping baru di alur transaksi wajib lewat `outbox.enqueue`, bukan dipanggil langsung sesudah tulis.
