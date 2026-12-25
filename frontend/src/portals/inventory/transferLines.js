/** Yang salah pada satu baris kiriman, atau null. Baris yang salah ditandai dan menahan simpan, tidak dibuang diam-diam. */
export function transferLineProblem(line, itemName) {
  if (!line.item_id) return "Pilih barangnya, atau hapus baris ini.";
  return Number(line.qty) > 0 ? null : `Isi jumlah ${itemName || "barang ini"} lebih dari 0, atau hapus baris ini.`;
}
