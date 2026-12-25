import { fmtApprovalAmount } from "../format";

test("antrean persetujuan: cuti dalam hari, lembur dalam jam, sisanya rupiah", () => {
  expect(fmtApprovalAmount({ days_count: 1.5 })).toBe("1,5 hari");
  expect(fmtApprovalAmount({ amount: 2, amount_label: "Hari" })).toBe("2 hari");
  expect(fmtApprovalAmount({ amount: 3, amount_label: "Jam" })).toBe("3 jam");
  expect(fmtApprovalAmount({ amount: 50000, days_count: 2 })).toMatch(/^Rp\s50\.000$/);
  expect(fmtApprovalAmount({ amount: 50000, amount_unknown: true })).toBe("Harga belum diketahui");
  expect(fmtApprovalAmount({ amount: 50000, amount_label: "Total Estimasi" })).toMatch(/^Rp\s50\.000 \(perkiraan\)$/);   // nominal PR
});
