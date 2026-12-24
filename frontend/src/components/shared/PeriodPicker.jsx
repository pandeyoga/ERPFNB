/**
 * PeriodPicker — pemilih BULAN untuk layar eksekutif (Sales Analytics, drilldown brand/toko).
 *
 * M-064: endpoint layar ini hanya mengenal satu bulan penuh (`period` = YYYY-MM). Pemilih lama juga menawarkan Hari Ini,
 * Minggu Ini, Quarter, YTD, dan rentang bebas, tetapi yang dipakai tetap bulannya — jadi pilihannya kini hanya bulan.
 *
 * Dikendalikan induknya: `value` = "YYYY-MM" ("month"/kosong = bulan ini); onChange({ preset: "month", period }) hanya
 * dipanggil saat pengguna memilih (tidak saat komponen muncul).
 */
import SimpleSelect from "@/components/shared/SimpleSelect";
import { cn } from "@/lib/utils";
import { fmtDate, periodJakarta } from "@/lib/format";

const MONTHS = 12;

/** 12 bulan terakhir (terbaru dulu) + bulan yang sedang ditampilkan bila lebih lama. */
export function monthOptions(current) {
  const values = Array.from({ length: MONTHS }, (_, i) => periodJakarta(i));
  if (current && !values.includes(current)) values.push(current);
  return values.map((value) => ({ value, label: fmtDate(`${value}-01`, "MMMM YYYY") }));
}

export default function PeriodPicker({ value, onChange, className }) {
  const current = /^\d{4}-\d{2}$/.test(value || "") ? value : periodJakarta();
  return (
    <SimpleSelect
      value={current}
      onValueChange={(period) => onChange?.({ preset: "month", period })}
      options={monthOptions(current)}
      ariaLabel="Bulan"
      className={cn("w-[170px]", className)}
      testId="period-picker"
    />
  );
}
