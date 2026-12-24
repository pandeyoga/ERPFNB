/** PR dengan barang tanpa perkiraan harga: totalnya terlalu kecil, jadi jenjang persetujuannya bisa lebih rendah dari
 *  seharusnya. Server tidak melarang (barang baru memang bisa belum ada harganya) — pembuatnya diberi tahu dulu. */
import { confirmDialog } from "@/components/shared/confirmDialog";

export const withoutPrice = (lines) => (lines || []).filter((l) => !(Number(l.est_cost) > 0));

export async function confirmZeroPrice(lines) {
  const names = withoutPrice(lines).map((l) => l.item_name || "Barang tanpa nama");
  if (!names.length) return true;
  const shown = names.slice(0, 5).join(", ") + (names.length > 5 ? `, dan ${names.length - 5} barang lain` : "");
  return confirmDialog({
    title: "Ajukan dengan harga Rp 0?",
    description: `${shown} belum punya perkiraan harga. Total PR jadi lebih kecil dari belanja sebenarnya, dan persetujuannya bisa berhenti di jenjang terendah.`,
    confirmText: "Tetap ajukan", cancelText: "Isi harga dulu", testId: "pr-zero-price",
  });
}
