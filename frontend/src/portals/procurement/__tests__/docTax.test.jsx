/** Pajak PO & GR: kolomnya persen, dan total di layar = yang dibukukan server. */
import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { TaxPercentInput, docTotals, taxFraction, taxPercent } from "../docTax";

test('"11" = 11%, pecahan lama 0,11 tetap 11%', () => {
  expect(["11", 11, 0.11, "0.11", 1.1, 1, "", null].map(taxFraction)).toEqual([0.11, 0.11, 0.11, 0.11, 0.011, 0.01, 0, 0]);
  expect([0.11, 11, 0.12, 0].map(taxPercent)).toEqual([11, 11, 12, 0]);
});

test("total mengikuti diskon & pajak tiap baris, dibulatkan seperti server", () => {
  // angka yang sama dengan backend tests/test_uat_p.py::test_total_gr_mengikuti_diskon_dan_pajak_tiap_baris_po
  const t = docTotals([{ net: 2 * 33333.33 - 10000 * 2 / 3, rate: 0.11 }, { net: 200000, rate: 0 }]);
  expect(t).toEqual({ subtotal: 259999.99, tax: 6600, grand: 266599.99 });
});

test("ketikan 0,11 dirapikan menjadi 11 saat kotak ditinggalkan", () => {
  const Demo = () => { const [v, setV] = useState(0); return <TaxPercentInput value={v} onChange={setV} testId="t" />; };
  render(<Demo />);
  fireEvent.change(screen.getByTestId("t"), { target: { value: "0,11" } });
  fireEvent.blur(screen.getByTestId("t"));
  expect(screen.getByTestId("t")).toHaveValue("11");
});
