/** M-130: daftar saran barang/vendor tampil di luar kartu baris (dulu terpotong `truncate`/`overflow-hidden` di HP). */
import { useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import DataTable from "../DataTable";
import ItemAutocomplete from "../ItemAutocomplete";
import VendorAutocomplete from "../VendorAutocomplete";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r?.data?.data ?? null }));
beforeAll(() => { global.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }; });
beforeEach(() => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.includes("vendors")
    ? [{ id: "v1", name: "Supplier Susu", code: "V1" }] : [{ id: "i1", name: "Susu UHT", code: "SSU", unit: "l" }] } }));
});

function Form({ onPick }) {
  const [name, setName] = useState("");
  return (
    <DataTable rows={[{ id: "r1", name }]} columns={[
      { key: "item", label: "Item", primary: true, nowrap: false, render: () => (
        <ItemAutocomplete value={name} onChange={setName} onSelect={(it) => { setName(it.name); onPick(it); }} dataTestId="item" />) },
    ]} />
  );
}

test("di kartu HP: saran berada di luar kartu, bisa dipilih, dan isian tetap fokus saat mengetik", async () => {
  const onPick = jest.fn();
  render(<Form onPick={onPick} />);
  const card = screen.getByTestId("row-card-r1");
  const input = card.querySelector("input");
  act(() => input.focus());
  fireEvent.change(input, { target: { value: "susu" } });
  const saran = await screen.findByTestId("ia-results");
  expect(card).not.toContainElement(saran);
  expect(input).toHaveFocus();
  fireEvent.click(screen.getByTestId("ia-result-i1"));
  expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ id: "i1" }));
  expect(screen.queryByTestId("ia-results")).toBeNull();
  expect(input).toHaveValue("Susu UHT");
  expect(card.querySelector(".truncate")).toBeNull();
});

test("vendor: menekan di luar menutup saran, menekan kotak isian tidak", async () => {
  render(<div data-testid="kotak" className="overflow-hidden"><VendorAutocomplete value="" onChange={() => {}} dataTestId="vendor" /></div>);
  const input = screen.getByTestId("vendor");
  act(() => input.focus());
  fireEvent.change(input, { target: { value: "susu" } });
  const pilihan = await screen.findByText("Supplier Susu");
  expect(screen.getByTestId("kotak")).not.toContainElement(pilihan);
  fireEvent.mouseDown(input);
  expect(screen.getByText("Supplier Susu")).toBeInTheDocument();
  fireEvent.mouseDown(document.body);
  expect(screen.queryByText("Supplier Susu")).toBeNull();
});
