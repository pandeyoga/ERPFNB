/** Hitungan opname di layar: kunci batch, selisih per baris, kiriman simpan, dan tanda "jauh dari stok sistem" (M-189).
 *
 * `counts` = { item_id: { counted_qty, notes, batches?: { kunci_batch: qty } } }; nilainya angka dari server atau teks yang
 * sedang diketik → selalu dibaca lewat `parseQty`.
 */
import { parseQty } from "@/lib/format";

export const filled = (v) => String(v ?? "").trim() !== "";
// kunci baris batch: id batch (snapshot sesi) atau nomor|kedaluwarsa (batch yang ditemukan saat hitung)
export const batchKey = (r) => r.batch_id || `${r.batch_no || ""}|${r.expiry_date || ""}`;
const batchRef = (r) => (r.batch_id ? { batch_id: r.batch_id }
  : { ...(r.batch_no ? { batch_no: r.batch_no } : {}), ...(r.expiry_date ? { expiry_date: r.expiry_date } : {}) });
const readable = (v) => filled(v) && !Number.isNaN(parseQty(v));

/** Selisih qty baris: item ber-batch = Σ (fisik − sistem) batch yang sudah diisi; null = belum dihitung/belum terbaca. */
export function lineVariance(ln, c) {
  if (ln.batches?.length) {
    const rows = ln.batches.filter((r) => readable(c?.batches?.[batchKey(r)]));
    if (!rows.length) return null;
    return rows.reduce((s, r) => s + parseQty(c.batches[batchKey(r)]) - Number(r.system_qty || 0), 0);
  }
  return readable(c?.counted_qty) ? parseQty(c.counted_qty) - Number(ln.system_qty || 0) : null;
}

/** Nama barang yang isiannya belum bisa dibaca sebagai angka. */
export function unreadableItems(lines, counts) {
  const bad = (v) => filled(v) && Number.isNaN(parseQty(v));
  return (lines || []).filter((ln) => {
    const c = counts[ln.item_id];
    return ln.batches?.length ? ln.batches.some((r) => bad(c?.batches?.[batchKey(r)])) : bad(c?.counted_qty);
  }).map((ln) => ln.item_name || ln.item_id);
}

/** Baris yang berubah dibanding yang tersimpan, untuk PATCH /lines. Hitungan yang dikosongkan dikirim `null` (= belum
 *  dihitung), bukan dilewati diam-diam. */
export function collectUpdates(lines, counts) {
  return (lines || []).flatMap((ln) => {
    const c = counts[ln.item_id];
    if (!c) return [];
    const { item_id } = ln;
    const notes = c.notes != null && c.notes !== (ln.notes || "") ? { notes: c.notes } : null;
    if (ln.batches?.length) {
      // item ber-batch: satu baris per batch terhitung → selisih dibukukan ke batch itu (bukan FEFO)
      const out = ln.batches.flatMap((r) => {
        const qty = parseQty(c.batches?.[batchKey(r)]);
        return qty === (r.counted_qty ?? null) ? [] : [{ item_id, ...batchRef(r), counted_qty: qty }];
      });
      return notes ? [...out, { item_id, ...notes }] : out;
    }
    const qty = parseQty(c.counted_qty);
    if (qty === (ln.counted_qty ?? null)) return notes ? [{ item_id, ...notes }] : [];
    return [{ item_id, counted_qty: qty, ...notes }];
  });
}

/** Hitungan jauh dari stok sistem — aturan & angka batas yang sama dengan server (`_inventory/opname_check.is_large`). */
export function isFar(systemQty, countedQty, unitCost, rule) {
  if (!rule) return false;
  const system = Number(systemQty || 0);
  const diff = Math.abs(countedQty - system);
  if (diff < 1e-6) return false;
  const value = diff * Number(unitCost || 0);
  const shifted = system > 0 && countedQty > 0 && Math.max(countedQty / system, system / countedQty) >= rule.times - 1e-6;
  if (shifted && (value >= rule.times_min_value || !Number(unitCost))) return true;
  return diff >= rule.share * Math.abs(system) - 1e-6 && value >= rule.share_min_value;
}
