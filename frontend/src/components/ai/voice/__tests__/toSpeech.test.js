/** toSpeech (markdown → teks bacaan) & chunkText (potongan TTS browser) — fungsi murni. */
import { MORE_ON_SCREEN, toSpeech } from "../toSpeech";
import { chunkText } from "../speech";

jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: jest.fn(), get: jest.fn() } }));

describe("toSpeech", () => {
  test.each([
    [
      "judul, tebal, miring, tautan, daftar, kode inline, kutipan, emoji",
      "## Ringkasan Sales\n\nPenjualan **minggu ini** naik *12%* dibanding minggu lalu 📈. Lihat [laporan sales](/reports/sales) untuk detail.\n\n- Toko A: Rp 12.500.000\n- Toko B: Rp 9.800.000\n1. Cek stok `daging_sapi`\n> Catatan: data sampai kemarin",
      "Ringkasan Sales. Penjualan minggu ini naik 12% dibanding minggu lalu. Lihat laporan sales untuk detail. Toko A: Rp 12.500.000. Toko B: Rp 9.800.000. Cek stok daging sapi. Catatan: data sampai kemarin.",
    ],
    [
      "tabel di tengah → hanya bagian sebelum tabel",
      "Berikut perbandingan per toko:\n\n| Toko | Sales |\n|---|---|\n| A | 100 |\n\nKesimpulan: toko A unggul.",
      `Berikut perbandingan per toko: ${MORE_ON_SCREEN}`,
    ],
    [
      "dibuka tabel → kalimat sesudahnya",
      "| Toko | Sales |\n|---|---|\n| A | 100 |\n\nToko A unggul minggu ini.",
      `Toko A unggul minggu ini. ${MORE_ON_SCREEN}`,
    ],
    ["blok kode dibuang", "Contoh query:\n```sql\nSELECT * FROM x;\n```\nSelesai ✅", `Contoh query: Selesai. ${MORE_ON_SCREEN}`],
    ["hanya tabel", "| a | b |\n|---|---|\n| 1 | 2 |", "Jawabannya ada di layar."],
    ["URL mentah & gambar dibuang, ~ → sekitar", "Sumber: https://bps.go.id/data?x=1 ![grafik](http://x/y.png) harga naik ~5%.", "Sumber: harga naik sekitar 5%."],
    ["kosong", "   ", ""],
    ["paragraf tanpa titik diberi jeda", "Halo Pak Budi\n\nAda 3 PO menunggu approval\nSilakan cek", "Halo Pak Budi. Ada 3 PO menunggu approval. Silakan cek."],
    ["checklist", "- [x] Tutup kas\n- [ ] Rekonsiliasi bank", "Tutup kas. Rekonsiliasi bank."],
  ])("%s", (_name, md, expected) => {
    expect(toSpeech(md, 1500)).toBe(expected);
  });

  test("null/undefined aman", () => {
    expect(toSpeech(null)).toBe("");
    expect(toSpeech(undefined)).toBe("");
  });

  test("panjang dipotong di batas kalimat, total ≤ maxChars, diakhiri 'Rinciannya ada di layar.'", () => {
    const long = Array.from({ length: 60 }, (_, i) => `Kalimat nomor ${i + 1} berisi informasi penting tentang penjualan.`).join(" ");
    const out = toSpeech(long, 300);
    expect(out.length).toBeLessThanOrEqual(300);
    expect(out.endsWith(`penjualan. ${MORE_ON_SCREEN}`)).toBe(true);
    expect(out.startsWith("Kalimat nomor 1 berisi")).toBe(true);
  });

  test("tanpa batas kalimat → dipotong dengan elipsis, tetap ≤ maxChars", () => {
    const out = toSpeech("a".repeat(2000), 200);
    expect(out.length).toBeLessThanOrEqual(200);
    expect(out.endsWith(`… ${MORE_ON_SCREEN}`)).toBe(true);
  });

  test("maxChars terlalu kecil dinaikkan ke 80", () => {
    const long = Array.from({ length: 20 }, (_, i) => `Kalimat ${i}.`).join(" ");
    expect(toSpeech(long, 10).length).toBeLessThanOrEqual(80);
  });
});

describe("chunkText", () => {
  test("potongan ≤ ukuran, tidak memecah angka Rp 1.234.567, isi utuh", () => {
    const t = "Penjualan minggu ini naik 12% dibanding minggu lalu. Toko A paling tinggi! Apakah stok aman? "
      + "Kalimat yang sangat panjang sekali, berisi banyak klausa, dipisah koma, supaya diuji pemotongannya di batas koma, "
      + "lalu spasi, dan seterusnya tanpa titik sama sekali hingga melewati batas ukuran potongan yang ditentukan oleh "
      + "fungsi ini sehingga harus dipecah lagi.";
    const parts = chunkText(t, 180);
    expect(parts.length).toBeGreaterThan(1);
    parts.forEach((p) => expect(p.length).toBeLessThanOrEqual(180));
    expect(parts.join(" ").replace(/\s+/g, " ")).toBe(t.replace(/\s+/g, " "));

    const n = "Total penjualan Rp 1.234.567 hari ini. ".repeat(8);
    const nums = chunkText(n, 90);
    nums.forEach((p) => expect(p).not.toMatch(/Rp 1\.$|^234/));
    expect(nums.join(" ").match(/Rp 1\.234\.567/g)).toHaveLength(8);
  });

  test("kosong & pendek", () => {
    expect(chunkText("", 100)).toEqual([]);
    expect(chunkText("Halo", 100)).toEqual(["Halo"]);
  });
});
