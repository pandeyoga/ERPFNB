/** M-193: penyesuaian stok — pilih jenis dulu, isi jumlah positif; layar menampilkan akibatnya sebelum disimpan dan mengirim
 *  tanda yang benar. Dulu jumlah positif dengan alasan Waste menambah stok bahan yang sudah dibuang. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import AdjustmentList from "../AdjustmentList";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { toast } from "sonner";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockRows = [];
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) }, unwrap: (r) => r?.data?.data ?? null }));
jest.mock("@/hooks/useListQuery", () => ({ usePaginatedList: () => ({ data: { data: mockRows, meta: { total: mockRows.length, per_page: 20 } }, isLoading: false, refetch: () => {} }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true, user: {} }) }));
const mockToko = [{ id: "o1", name: "Toko A" }];
const mockScope = { scopedOutlets: mockToko, allOutlets: mockToko, outletId: "o1", currentOutlet: mockToko[0], setOutletId: () => {}, allLabel: "Semua toko" };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => mockScope }));
jest.mock("@/components/shared/SimpleSelect", () => ({ __esModule: true, default: ({ value, onValueChange, testId, ariaLabel }) => (
  <input data-testid={testId} aria-label={ariaLabel} value={value} onChange={(e) => onValueChange(e.target.value)} />) }));
jest.mock("@/components/shared/ItemAutocomplete", () => ({ __esModule: true, default: ({ onSelect, dataTestId }) => (
  <button type="button" data-testid={dataTestId} onClick={() => onSelect({ id: "susu", name: "Susu UHT", unit: "kg" })}>pilih</button>) }));

beforeEach(() => {
  mockRows = [];
  toast.error.mockReset(); toast.success.mockReset();
  mockPost.mockReset().mockResolvedValue({ data: { data: {} } });
  mockGet.mockReset().mockResolvedValue({ data: { data: [{ item_id: "susu", outlet_id: "o1", qty: 12, unit: "kg" }] } });
});

async function buka({ jenis, qty }) {
  render(<AdjustmentList embedded />);
  fireEvent.click(screen.getByTestId("adj-new"));
  if (jenis) fireEvent.change(screen.getByTestId("adj-reason"), { target: { value: jenis } });
  await act(async () => { fireEvent.click(screen.getByTestId("adj-line-item-0")); });
  if (qty != null) fireEvent.change(screen.getByTestId("adj-line-qty-0"), { target: { value: qty } });
}
const simpan = () => act(async () => { fireEvent.click(screen.getByTestId("adj-save")); });

test("terbuang 3 kg: layar menulis 12 kg menjadi 9 kg, server menerima -3 dan arah keluar", async () => {
  await buka({ jenis: "waste", qty: "3" });
  expect(mockGet).toHaveBeenCalledWith("/inventory/balance", { params: { outlet_id: "o1", item_id: "susu" } });
  await waitFor(() => expect(screen.getByTestId("adj-line-effect-0")).toHaveTextContent("Stok 12 kg menjadi 9 kg"));
  await simpan();
  const [url, body] = mockPost.mock.calls[0];
  expect(url).toBe("/inventory/adjustments");
  expect(body).toMatchObject({ reason: "waste", direction: "out", lines: [{ item_id: "susu", qty_delta: -3 }] });
});

test("koreksi tambah: stok bertambah, tanda plus", async () => {
  await buka({ jenis: "correction_in", qty: "1,5" });
  await waitFor(() => expect(screen.getByTestId("adj-line-effect-0")).toHaveTextContent("Stok 12 kg menjadi 13,5 kg"));
  await simpan();
  expect(mockPost.mock.calls[0][1]).toMatchObject({ reason: "correction", direction: "in", lines: [{ qty_delta: 1.5 }] });
});

test("jenis belum dipilih atau jumlah kosong/minus/meragukan → tidak dikirim, sebabnya disebut", async () => {
  await buka({ qty: "3" });
  await simpan();
  expect(toast.error).toHaveBeenLastCalledWith(expect.stringMatching(/jenis/i));
  fireEvent.change(screen.getByTestId("adj-reason"), { target: { value: "damage" } });
  for (const v of ["", "0", "-3", "1.250"]) {
    fireEvent.change(screen.getByTestId("adj-line-qty-0"), { target: { value: v } });
    await simpan();
    expect(toast.error).toHaveBeenLastCalledWith(expect.stringMatching(/Baris 1/));
  }
  expect(mockPost).not.toHaveBeenCalled();
});

test("mengurangi lebih dari stok yang ada → diperingatkan sebelum disimpan", async () => {
  await buka({ jenis: "expired", qty: "15" });
  await waitFor(() => expect(screen.getByTestId("adj-line-effect-0")).toHaveTextContent("Stok hanya 12 kg"));
});

test("satuan berbeda dari satuan stok → tidak menampilkan hasil hitungan yang salah", async () => {
  await buka({ jenis: "waste", qty: "500" });
  await waitFor(() => expect(screen.getByTestId("adj-line-effect-0")).toHaveTextContent("Stok"));
  fireEvent.change(screen.getByLabelText("Satuan baris 1"), { target: { value: "gram" } });
  expect(screen.getByTestId("adj-line-effect-0")).toHaveTextContent("Stok saat ini 12 kg");
  expect(screen.getByTestId("adj-line-effect-0")).not.toHaveTextContent("menjadi");
});

test("konfirmasi setuju menyebut barang dan arahnya", async () => {
  mockRows = [{ id: "a1", doc_no: "ADJ-1", status: "submitted", viewer: { can_approve: true, can_reject: true }, reason: "waste", outlet_id: "o1", adjustment_date: "2026-12-20", net_value: -50000,
    lines: [{ item_id: "susu", item_name: "Susu UHT", qty_delta: -2.5, unit: "kg", unit_cost: 20000 }] }];
  render(<><AdjustmentList embedded /><ConfirmDialogHost /></>);
  fireEvent.click(screen.getAllByTestId("adj-approve-a1")[0]);
  expect(await screen.findByRole("dialog")).toHaveTextContent("Terbuang: Susu UHT −2,5 kg");
});
