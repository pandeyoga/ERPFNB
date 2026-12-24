/** M-162: satuan dipilih dari yang dikenal sistem; harga per satuan ikut menyesuaikan. */
import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import ItemUnitField, { rescale, useItemUnits } from "../ItemUnitField";
import ConversionUnitsField from "@/portals/admin/ConversionUnitsField";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r?.data?.data ?? null }));
jest.mock("@/components/shared/SimpleSelect", () => ({ __esModule: true, default: ({ value, onValueChange, options, testId }) => (
  <div data-testid={testId} data-value={value}>{options.map((o) => <button type="button" key={o.value} onClick={() => onValueChange(o.value)}>{o.label}</button>)}</div>) }));

function Baris({ itemId }) {
  const [ln, setLn] = useState({ unit: "KG", cost: 15000 });
  const units = useItemUnits([itemId]);
  return (<><ItemUnitField units={units[itemId]} value={ln.unit} testId="unit" ariaLabel="Unit"
    onChange={(unit, r) => setLn((l) => ({ unit, cost: rescale(l.cost, r) }))} /><output data-testid="cost">{ln.unit}:{ln.cost}</output></>);
}

test("barang terhubung: pilihan satuan dengan isinya; harga per kg menjadi per karung", async () => {
  mockGet.mockResolvedValue({ data: { data: { gula: [{ unit: "kg", factor: 1 }, { unit: "karung", factor: 25 }, { unit: "g", factor: 0.001 }] } } });
  render(<Baris itemId="gula" />);
  const karung = await screen.findByText("karung (25 kg)");
  expect(screen.getByTestId("unit")).toHaveAttribute("data-value", "kg");
  fireEvent.click(karung);
  expect(screen.getByTestId("cost")).toHaveTextContent("karung:375000");
});

test("barang ketikan bebas: satuan tetap diketik", () => {
  render(<Baris itemId={null} />);
  fireEvent.change(screen.getByTestId("unit"), { target: { value: "ikat" } });
  expect(screen.getByTestId("cost")).toHaveTextContent("ikat:15000");
});

test("Master Data: konversi satuan bisa ditambah, diisi, dan dihapus", () => {
  function Form() { const [v, setV] = useState(null); return <><ConversionUnitsField value={v} onChange={setV} baseUnit="kg" /><output data-testid="v">{JSON.stringify(v)}</output></>; }
  render(<Form />);
  fireEvent.click(screen.getByTestId("conversion-add"));
  fireEvent.change(screen.getByTestId("conversion-unit-0"), { target: { value: "dus" } });
  fireEvent.change(screen.getByTestId("conversion-factor-0"), { target: { value: "12" } });
  expect(screen.getByTestId("v")).toHaveTextContent('[{"unit":"dus","factor":"12"}]');
  fireEvent.click(screen.getByTestId("conversion-remove-0"));
  expect(screen.getByTestId("v")).toHaveTextContent("[]");
});
