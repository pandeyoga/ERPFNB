/** Harga baris PR/KDO/BDO/FDO (M-126): harga yang dikosongkan diisi server dari pembelian terakhir dan ditandai `price_source`.
 *  Barang yang belum pernah dibeli tetap tanpa harga: nilai dokumennya tidak diketahui dan naik ke penyetuju tertinggi —
 *  bukan Rp 0. */
import { confirmDialog } from "@/components/shared/confirmDialog";
import { fmtRp } from "@/lib/format";

const SOURCE_LABEL = {
  last_purchase: "harga pembelian terakhir", reference: "harga acuan", offer: "penawaran supplier", estimate: "perkiraan",
};

export const linePrice = (l) => Number(l?.est_cost || l?.unit_cost || 0);
export const hasPrice = (l) => linePrice(l) > 0;
/** Asal harga perkiraan; "" = harga diketik pembuatnya. */
export const priceSourceLabel = (l) => (hasPrice(l) && SOURCE_LABEL[l?.price_source]) || "";
export const linesTotal = (lines) => (lines || []).reduce((s, l) => s + Number(l.qty || 0) * linePrice(l), 0);
export const withoutPrice = (lines) => (lines || []).filter((l) => !hasPrice(l));
/** Total perkiraan yang jujur: { text, note } — tanpa satu pun harga = "Belum diketahui", bukan Rp 0. */
export const estimateTotal = (lines) => {
  const unpriced = withoutPrice(lines).length;
  if (unpriced && unpriced === lines.length) return { text: "Belum diketahui", note: "" };
  return { text: fmtRp(linesTotal(lines)), note: unpriced ? `belum termasuk ${unpriced} barang tanpa harga` : "" };
};
export const namesOf = (lines) => {
  const names = lines.map((l) => l.item_name || l.name || "Barang tanpa nama");
  return names.slice(0, 5).join(", ") + (names.length > 5 ? `, dan ${names.length - 5} barang lain` : "");
};

/** Ditanya sebelum diajukan, hanya untuk barang yang pasti tidak ada riwayat harganya: nama yang diketik bebas, atau yang
 *  sudah dicari server dan tidak ketemu. Barang terdaftar yang kosong akan diisi server, jadi tidak ditanyakan. */
export async function confirmZeroPrice(lines) {
  const unknown = withoutPrice(lines).filter((l) => !l.item_id || l.price_source === "unknown");
  if (!unknown.length) return true;
  return confirmDialog({
    title: "Harga belum diketahui",
    description: `${namesOf(unknown)} belum punya riwayat harga, jadi nilai PR ini tidak bisa dihitung. Bila tetap diajukan, PR naik sampai penyetuju tertinggi.`,
    confirmText: "Tetap ajukan", cancelText: "Isi harga dulu", destructive: false, testId: "pr-zero-price",
  });
}
