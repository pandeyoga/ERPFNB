/** Jenis penyesuaian stok (M-193): arah ditentukan jenis yang dipilih, bukan tanda minus yang diketik pengguna.
 *  `reason` + arah dikirim ke server, yang menolak kombinasi berlawanan (`inventory_service._check_direction`). */
import { fmtQty } from "@/lib/format";

export const ADJUSTMENT_TYPES = [
  { value: "waste", reason: "waste", direction: "out", label: "Terbuang (stok berkurang)" },
  { value: "damage", reason: "damage", direction: "out", label: "Rusak (stok berkurang)" },
  { value: "expired", reason: "expired", direction: "out", label: "Kedaluwarsa (stok berkurang)" },
  { value: "correction_out", reason: "correction", direction: "out", label: "Koreksi kurang" },
  { value: "correction_in", reason: "correction", direction: "in", label: "Koreksi tambah" },
  { value: "other_out", reason: "other", direction: "out", label: "Lainnya, stok berkurang" },
  { value: "other_in", reason: "other", direction: "in", label: "Lainnya, stok bertambah" },
];

const REASON_LABELS = { waste: "Terbuang", damage: "Rusak", expired: "Kedaluwarsa", correction: "Koreksi", other: "Lainnya", production: "Produksi" };
export const reasonLabel = (reason) => REASON_LABELS[String(reason || "").trim().toLowerCase()] || reason || "—";

/** −2,5 / +1 */
export function signedQty(qty) {
  const n = Number(qty || 0);
  return `${n < 0 ? "−" : n > 0 ? "+" : ""}${fmtQty(Math.abs(n))}`;
}

/** "Terbuang: Susu UHT −2,5 kg, Beras −1 kg, dan 3 barang lain" */
export function adjustmentSummary(a, max = 5) {
  const lines = a?.lines || [];
  const parts = lines.slice(0, max).map((l) => `${l.item_name || l.item_id} ${signedQty(l.qty_delta)} ${l.unit || ""}`.trim());
  if (lines.length > max) parts.push(`dan ${lines.length - max} barang lain`);
  return `${reasonLabel(a?.reason)}: ${parts.join(", ")}`;
}
