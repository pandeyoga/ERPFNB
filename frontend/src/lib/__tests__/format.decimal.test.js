/** Angka pecahan di layar memakai koma: "88,6 hari", "+6,57%", "GP 88,9%" (uji layar M-005/M-030/M-042). */
import { fmtNumber, fmtPct, fmtPctChange } from "../format";

test.each([
  [88.9, undefined, "88,9%"], [94, undefined, "94%"], [6.57, 2, "6,57%"], [-0.04, undefined, "0%"], [1234.5, undefined, "1.234,5%"],
  ["12.5", undefined, "12,5%"], [null, undefined, "-"], [undefined, undefined, "-"],
])("fmtPct(%p, %p) → %s", (v, d, out) => expect(fmtPct(v, d)).toBe(out));

test.each([[6.57, 2, "+6,57%"], [-3.21, undefined, "-3,2%"], [0, undefined, "0%"], [0.02, undefined, "0%"], [null, undefined, "-"]])(
  "fmtPctChange(%p, %p) → %s", (v, d, out) => expect(fmtPctChange(v, d)).toBe(out));

test("jumlah hari & singkatan juta", () => {
  expect(`${fmtNumber(88.6, 1)} hari`).toBe("88,6 hari");
  expect(`${fmtNumber(1.5, 1)}M`).toBe("1,5M");
});
