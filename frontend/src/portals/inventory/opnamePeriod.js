/** Bulan opname di layar (M-030): bulan ini, atau bulan lalu yang bukunya belum ditutup. Selisih bulan lalu dicatat per hari
 *  terakhir bulan itu; hari menghitungnya (`counted_on`) tampil terpisah. Pilihan & tanggalnya dari server
 *  (`_inventory/opname_booking.py`). */
import { fmtDate, periodLabel } from "@/lib/format";

/** Pilihan SimpleSelect: hanya bulan yang masih bisa dibukukan, plus periode sesi sekarang supaya nilainya tetap terbaca. */
export function periodOptions(choices, current) {
  const open = (choices || []).filter((c) => !c.closed)
    .map((c) => ({ value: c.period, label: `${periodLabel(c.period)} (${c.current ? "bulan ini" : "bulan lalu"})` }));
  return !current || open.some((o) => o.value === current) ? open : [...open, { value: current, label: periodLabel(current) }];
}

/** Apa yang terjadi dengan selisihnya bila memilih `choice`. */
export function bookingNote(choice) {
  if (!choice) return null;
  const day = fmtDate(choice.book_date);
  if (choice.current) return `Selisihnya dicatat pada hari opname diajukan. Bila hari ini: per ${day}.`;
  return `Selisihnya dicatat per ${day}, jadi masuk laba rugi ${periodLabel(choice.period)}. Barang yang datang atau dipakai sesudah `
    + "tanggal itu harus sudah dicatat; yang belum tercatat ikut tampak sebagai selisih.";
}

/** Kenapa sebuah bulan tidak ditawarkan. */
export function closedNote(choices) {
  const closed = (choices || []).filter((c) => c.closed).map((c) => periodLabel(c.period));
  return closed.length ? `${closed.join(" dan ")} tidak bisa dipilih karena bukunya sudah ditutup. Manajer keuangan bisa membukanya kembali.` : null;
}

/** Baris kecil di daftar opname: tanggal pembukuannya, bila berbeda dari hari menghitung. */
export function bookedLine(s) {
  if (!s.opname_date || s.status === "cancelled" || s.opname_date === s.counted_on) return null;
  if (s.status === "in_progress" && s.opname_date > (s.counted_on || "")) return null;
  return `${s.status === "posted" ? "dicatat" : "akan dicatat"} per ${fmtDate(s.opname_date)}`;
}
