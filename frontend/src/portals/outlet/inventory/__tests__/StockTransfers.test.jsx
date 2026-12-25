/** Kiriman antar toko di layar toko (M-196): toko tujuan melihat barang dalam perjalanan dan menghitungnya; pengirim tidak bisa
 *  menerima kirimannya sendiri; toko lain bisa dipilih sebagai tujuan walau di luar lingkup manajernya. */
import { act, createEvent, fireEvent, render, screen } from "@testing-library/react";
import StockTransfers from "../StockTransfers";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockUser;
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null, unwrapError: (e) => String(e) }));
jest.mock("react-router-dom", () => ({ Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockUser.permissions.includes(p), user: mockUser }) }));
const mockScope = { allOutlets: [{ id: "o1", name: "Toko A" }, { id: "o2", name: "Toko B" }], scopedOutlets: [{ id: "o2", name: "Toko B" }], outletId: "o2" };
jest.mock("../../OutletScopeContext", () => ({ useOutletScopeCtx: () => mockScope }));

const TRF = { id: "t1", doc_no: "TRF-1", status: "in_transit", from_outlet_id: "o1", to_outlet_id: "o2", created_by: "budi", sent_by: "budi", total_value: 200000,
  lines: [{ item_id: "i1", item_name: "Kopi", unit: "kg", qty: 1, total_cost: 200000 }] };
window.HTMLElement.prototype.scrollIntoView = () => {};
jest.setTimeout(20000);                                  // membuka Select dan mengetik per huruf lambat di mesin yang sibuk
const pilih = (id, nama) => {
  fireEvent.keyDown(screen.getByTestId(id), { key: "Enter" });
  fireEvent.keyDown(screen.getByRole("option", { name: nama }), { key: "Enter" });
};
/** Ketik huruf demi huruf seperti papan ketik HP (peristiwa `input` peramban). */
function ketik(id, teks) {
  const el = screen.getByTestId(id);
  act(() => el.focus());
  el.setSelectionRange(0, el.value.length);
  for (const h of teks) {
    const at = el.selectionStart;
    const ev = createEvent.input(el, { target: { value: el.value.slice(0, at) + h + el.value.slice(el.selectionEnd) }, inputType: "insertText", data: h });
    el.setSelectionRange(at + 1, at + 1);
    fireEvent(el, ev);
  }
}
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });

beforeEach(() => {
  mockUser = { id: "sari", permissions: ["inventory.transfer.create", "inventory.transfer.send", "inventory.transfer.receive"] };
  mockPost.mockReset().mockResolvedValue({ data: { data: {} } });
  mockGet.mockReset().mockImplementation((url) => Promise.resolve({ data: { data: {
    "/inventory/transfers/t1": { ...TRF, shortage_limit_idr: 500000, viewer: { can_receive: true } },
    "/inventory/balance": [{ item_id: "i1", item_name: "Kopi", unit: "kg" }, { item_id: "i2", item_name: "Susu", unit: "l" }],
  }[url] || [TRF] } }));
});

test("toko tujuan melihat barang dalam perjalanan lalu menghitungnya", async () => {
  render(<StockTransfers />);
  expect(await screen.findByTestId("transfers-incoming")).toHaveTextContent("Toko A");
  await klik("transfers-incoming-receive-t1");
  expect(screen.getByTestId("trf-receive-dialog")).toHaveTextContent("Kopi");
});

test("pengirim tidak ditawari menerima kirimannya sendiri", async () => {
  mockUser = { ...mockUser, id: "budi" };
  render(<StockTransfers />);
  await screen.findByTestId("transfers-new");
  await screen.findAllByText("TRF-1");
  expect(screen.queryByTestId("transfers-incoming")).toBeNull();
});

test("tanpa izin membuat: tidak ada tombol Buat Transfer", async () => {
  mockUser = { ...mockUser, permissions: ["inventory.transfer.receive"] };
  render(<StockTransfers />);
  await screen.findByTestId("transfers-incoming");
  expect(screen.queryByTestId("transfers-new")).toBeNull();
});

test.each(["2,5", "2.5"])("jumlah %s terkirim 2,5 — bukan 25", async (teks) => {
  render(<StockTransfers />);
  await klik("transfers-new");
  pilih("transfer-to", "Toko A");
  pilih("transfer-item-0", "Kopi");
  ketik("transfer-qty-0", teks);
  expect(screen.getByTestId("transfer-qty-0")).toHaveValue("2,5");
  await klik("transfer-create-submit");
  expect(mockPost.mock.calls[0][1]).toEqual({ from_outlet_id: "o2", to_outlet_id: "o1", lines: [{ item_id: "i1", item_name: "Kopi", qty: 2.5, unit: "kg" }] });
});

test("baris berjumlah kosong, 0, minus, atau tanpa barang ditandai dan menahan simpan — tidak dibuang diam-diam", async () => {
  render(<StockTransfers />);
  await klik("transfers-new");
  pilih("transfer-to", "Toko A");
  pilih("transfer-item-0", "Kopi");
  await klik("transfer-add-line");
  await klik("transfer-create-submit");
  expect(screen.getByTestId("transfer-line-error-1")).toHaveTextContent("Pilih barangnya, atau hapus baris ini");
  pilih("transfer-item-1", "Susu");
  for (const isi of ["-3", "0", ""]) {
    fireEvent.change(screen.getByTestId("transfer-qty-1"), { target: { value: isi } });
    await klik("transfer-create-submit");
    expect(screen.getByTestId("transfer-line-error-1")).toHaveTextContent("Isi jumlah Susu lebih dari 0");
    expect(screen.getByTestId("transfer-qty-1")).toHaveAttribute("aria-invalid", "true");
    expect(screen.queryByTestId("transfer-line-error-0")).toBeNull();
  }
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("transfer-qty-1"), { target: { value: "3" } });
  await klik("transfer-create-submit");
  expect(mockPost.mock.calls[0][1].lines.map((l) => [l.item_name, l.qty])).toEqual([["Kopi", 1], ["Susu", 3]]);
});
