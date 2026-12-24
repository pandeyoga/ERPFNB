/** M-175: jumlah stok tampil dengan desimalnya (2,5 tidak lagi menjadi 3); fungsi uang & hitungan tidak berubah.
 *  M-189: isian jumlah menerima koma maupun titik, dan menolak tulisan yang bisa dibaca dua cara. */
import { fmtNumber, fmtQty, fmtRp, parseQty, qtyError, qtyText } from "../format";

test.each([
  [2.5, "2,5"], [0.125, "0,125"], [44.5, "44,5"], [12, "12"], [1250.75, "1.250,75"], [0.1 + 0.2, "0,3"],
  [-0.4, "-0,4"], [-0.0001, "0"], ["7.25", "7,25"], [0, "0"], [null, "-"], [undefined, "-"], ["abc", "-"],
])("fmtQty(%p) → %s", (v, out) => expect(fmtQty(v)).toBe(out));

test("fungsi uang dan hitungan tetap seperti semula", () => {
  expect(fmtRp(1234.5)).toBe("Rp\u00A01.235");
  expect(fmtNumber(2.5)).toBe("3");
  expect(fmtNumber(2.345, 2)).toBe("2,35");
});

test.each([
  ["44,5", 44.5], ["44.5", 44.5], ["12", 12], [" 3 ", 3], [",5", 0.5], ["0.125", 0.125], ["0,125", 0.125],
  ["1.250,5", 1250.5], ["1.250.000", 1250000], ["1250", 1250], ["1,125", 1.125], ["12.", 12], ["12,", 12], [7.25, 7.25], [0, 0],
])("parseQty(%p) → %p", (v, out) => expect(parseQty(v)).toBe(out));

test.each(["", "  ", null, undefined])("parseQty(%p) kosong → null", (v) => {
  expect(parseQty(v)).toBeNull();
  expect(qtyError(v)).toBeNull();
});

test.each(["1.250", "12 kg", "-5", "1,2,3", "abc", "1.25.3"])("parseQty(%p) tidak ditebak → NaN + penjelasan", (v) => {
  expect(parseQty(v)).toBeNaN();
  expect(qtyError(v)).toBeTruthy();
});

test("angka yang bisa berarti ribuan atau desimal: pesannya memberi dua cara menulis", () => {
  expect(qtyError("1.250")).toContain("1250");
  expect(qtyError("1.250")).toContain("1,25");
});

test("nilai dari server ditulis dengan koma supaya terbaca sama saat disimpan lagi", () => {
  expect(qtyText(1.125)).toBe("1,125");
  expect(parseQty(qtyText(1.125))).toBe(1.125);
  expect(qtyText("44,")).toBe("44,");     // sedang diketik: tidak diubah
  expect(qtyText(null)).toBe("");
});
