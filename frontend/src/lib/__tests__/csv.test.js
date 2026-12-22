/** csv — sel aman dari CSV injection (sama dengan backend core/export_safe.py) + kutip/escape. */
import { safeCell, toCsv } from "../csv";

describe("safeCell", () => {
  test("teks berawalan = + - @ TAB CR → diberi prefiks '", () => {
    expect(safeCell('=HYPERLINK("http://x","klik")')).toBe('\'=HYPERLINK("http://x","klik")');
    expect(safeCell("+62 812")).toBe("'+62 812");
    expect(safeCell("@SUM(A1)")).toBe("'@SUM(A1)");
    expect(safeCell("-cmd")).toBe("'-cmd");
    expect(safeCell("\tx")).toBe("'\tx");
  });

  test("angka & teks biasa tidak berubah; null → kosong", () => {
    expect(safeCell("-1500")).toBe("-1500");
    expect(safeCell("+3,5")).toBe("+3,5");
    expect(safeCell(-1500)).toBe("-1500");
    expect(safeCell("Budi")).toBe("Budi");
    expect(safeCell(null)).toBe("");
    expect(safeCell(undefined)).toBe("");
  });
});

describe("toCsv", () => {
  test("header + baris dikutip, kutip ganda di-escape, formula dinetralkan", () => {
    const out = toCsv(["Nama", "Catatan"], [['Ani "A"', "=1+1"], ["Budi", 20]]);
    expect(out.split("\n")).toEqual([
      '"Nama","Catatan"',
      '"Ani ""A""","\'=1+1"',
      '"Budi","20"',
    ]);
  });
});
