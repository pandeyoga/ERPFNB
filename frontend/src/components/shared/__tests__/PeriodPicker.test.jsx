/** M-064: layar yang memakai pemilih ini hanya mendukung satu bulan penuh, jadi pilihannya hanya bulan. */
import { fireEvent, render, screen } from "@testing-library/react";
import PeriodPicker, { monthOptions } from "../PeriodPicker";
import { periodJakarta } from "@/lib/format";

// Radix Select tidak bisa dibuka di jsdom → tiap opsi jadi satu tombol, nilai aktif ditandai aria-pressed
jest.mock("@/components/shared/SimpleSelect", () => function Select({ value, onValueChange, options, testId }) {
  return (
    <div data-testid={testId}>
      {options.map((o) => (
        <button key={o.value} aria-pressed={o.value === value} onClick={() => onValueChange(o.value)}>{o.value}</button>
      ))}
    </div>
  );
});
const active = () => screen.getByRole("button", { pressed: true }).textContent;

test("hanya menawarkan bulan: tidak ada Hari Ini / Minggu Ini / Quarter / YTD / Custom", () => {
  const opts = monthOptions(periodJakarta());
  expect(opts).toHaveLength(12);
  expect(opts.every((o) => /^\d{4}-\d{2}$/.test(o.value))).toBe(true);
  render(<PeriodPicker value={periodJakarta()} onChange={() => {}} />);
  expect(screen.getAllByRole("button")).toHaveLength(12);
});

test("dikendalikan induknya: nilai tampil sesuai, onChange hanya saat pengguna memilih", () => {
  const onChange = jest.fn();
  const { rerender } = render(<PeriodPicker value="month" onChange={onChange} />);
  expect(screen.getByTestId("period-picker")).toBeInTheDocument();
  expect(active()).toBe(periodJakarta());
  expect(onChange).not.toHaveBeenCalled();          // dulu terpanggil saat muncul → bulan pilihan kembali ke bulan ini
  fireEvent.click(screen.getByRole("button", { name: periodJakarta(1) }));
  expect(onChange).toHaveBeenCalledWith({ preset: "month", period: periodJakarta(1) });
  rerender(<PeriodPicker value={periodJakarta(1)} onChange={onChange} />);
  expect(active()).toBe(periodJakarta(1));
});

test("bulan lama yang sedang ditampilkan tetap ada di daftar", () => {
  expect(monthOptions("2020-01").map((o) => o.value)).toContain("2020-01");
});
