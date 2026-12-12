/** Idempotency-Key untuk POST uang (audit data 2026-12-12 P0-15 / L-09; kontrak: backend/core/idempotency.py).
 *
 * Satu kunci per AKSI pengguna (mis. sekali buka form), dipakai ulang bila tombol diklik lagi atau permintaan diulang
 * setelah timeout → server mengembalikan dokumen yang sama, bukan membuat voucher/receipt/kas kecil ganda.
 * Buat kunci baru saat form dibuka ulang. Percobaan yang ditolak server (galat) tidak mengunci kuncinya.
 */
export function newIdempotencyKey() {
  try {
    if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  } catch {
    /* konteks tidak aman (http) → pakai cadangan */
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

/** Konfigurasi axios dengan header `Idempotency-Key` (kosong bila tidak ada kunci). */
export function idempotencyConfig(key) {
  return key ? { headers: { "Idempotency-Key": key } } : {};
}
