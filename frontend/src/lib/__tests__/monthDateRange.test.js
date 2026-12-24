/** M-022: filter bulan mengirim hari TERAKHIR bulan itu (batas atas ikut dihitung server), bukan tanggal 1 bulan berikut. */
import { monthDateRange } from "../format";

test("rentang satu bulan berhenti di hari terakhirnya", () => {
  expect(monthDateRange("2026-11")).toEqual({ date_from: "2026-11-01", date_to: "2026-11-30" });
  expect(monthDateRange("2026-12")).toEqual({ date_from: "2026-12-01", date_to: "2026-12-31" });
  expect(monthDateRange("2028-02")).toEqual({ date_from: "2028-02-01", date_to: "2028-02-29" });
  expect(monthDateRange("")).toEqual({});
  expect(monthDateRange(undefined)).toEqual({});
});
