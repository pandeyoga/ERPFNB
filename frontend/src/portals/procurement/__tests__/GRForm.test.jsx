/** M-161: barang PO yang belum datang boleh diisi 0 — tidak dikirim, tidak dicatat "ditolak". */
import { act, createEvent, fireEvent, render, screen } from "@testing-library/react";
import GRForm from "../GRForm";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockToastError = jest.fn();
const mockNavigate = jest.fn();
let mockSearch = "po=po1";
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) }, unwrap: (r) => r?.data?.data ?? null }));
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate, useSearchParams: () => [new URLSearchParams(mockSearch)], useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToastError(...a), success: jest.fn(), info: jest.fn(), warning: jest.fn() } }));
const SCOPE = { scopedOutlets: [], outletId: "", setOutletId: () => {}, loaded: true };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => SCOPE }));
jest.mock("@/hooks/useOutletScopeGuard", () => ({ __esModule: true, default: () => {} }));
jest.mock("@/components/shared/OutletScopePicker", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/PeriodLockBanner", () => ({ __esModule: true, default: () => null }));

/** Bentuk jawaban GET /procurement/receivable-pos/{id} (services/_procurement/receiving.receivable_detail). */
const line = (i, over) => ({ po_line_index: i, unit: "l", qty: 1, qty_remaining: over.qty, unit_cost: 1, discount: 0, tax_rate: 0,
  track_batch: false, track_expiry: false, ...over });
const PO = { id: "po1", doc_no: "PO-1", vendor_id: "v1", vendor_name: "Vendor", outlet_id: "o1", outlet_name: "Toko Uji", payment_terms_days: 14,
  lines: [line(0, { item_id: "susu", item_name: "Susu", qty: 20 }), line(1, { item_id: "keju", item_name: "Keju", qty: 10, unit: "kg" })] };
const poGet = (po) => (url) => Promise.resolve({ data: { data: url === "/procurement/receivable-pos/po1" ? po : [] } });

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockImplementation(poGet(PO));
  mockPost.mockResolvedValue({ data: { data: { id: "gr1", doc_no: "GR-1", status: "posted" } } });
});

test("qty 0 = belum datang: baris tidak dikirim; semua 0 ditolak dengan petunjuk", async () => {
  render(<GRForm />);
  const keju = (await screen.findAllByTestId("gr-line-qty-1"))[0];
  fireEvent.change(keju, { target: { value: "0" } });
  expect(screen.getAllByTestId("gr-line-not-arrived-1")[0]).toHaveTextContent("Belum datang");
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  expect(mockPost.mock.calls[0][1].lines.map((l) => [l.po_line_index, l.qty_received, l.qty_rejected])).toEqual([[0, 20, 0]]);
  fireEvent.change(screen.getAllByTestId("gr-line-qty-0")[0], { target: { value: "" } });
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(mockToastError).toHaveBeenCalledWith(expect.stringContaining("minimal untuk satu barang"));
});

/** Ketik huruf demi huruf seperti papan ketik HP (peristiwa `input` peramban). */
function ketik(id, teks) {
  const el = screen.getAllByTestId(id)[0];
  act(() => el.focus());
  el.setSelectionRange(0, el.value.length);
  for (const h of teks) {
    const at = el.selectionStart;
    const ev = createEvent.input(el, { target: { value: el.value.slice(0, at) + h + el.value.slice(el.selectionEnd) }, inputType: "insertText", data: h });
    el.setSelectionRange(at + 1, at + 1);
    fireEvent(el, ev);
  }
}

test("jumlah 1.500 yang belum dijawab tidak hilang dari penerimaan, dan panel kondisi tetap terbuka", async () => {
  render(<GRForm />);
  await screen.findAllByTestId("gr-line-qty-0");
  ketik("gr-line-qty-0", "1.500");
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  expect(mockPost).not.toHaveBeenCalled();                 // dulu: baris susu dianggap belum datang, keju saja yang tercatat
  expect(mockToastError).toHaveBeenLastCalledWith(expect.stringContaining("1.500"), expect.anything());
  fireEvent.click(screen.getByTestId("qty-read-decimal"));
  fireEvent.click(screen.getAllByTestId("gr-line-condition-0")[0]);
  ketik("gr-line-rejected-0", "1.500");
  fireEvent.keyDown(screen.getByTestId("gr-line-condition-panel-0"), { key: "Escape" });
  expect(screen.getByTestId("gr-line-rejected-0")).toHaveValue("1.500");
  fireEvent.click(screen.getByTestId("qty-read-decimal"));
  expect(screen.getByTestId("gr-line-delivered-0")).toHaveTextContent("diterima 1,5 + ditolak 1,5");
});

test.each(["2,5", "2.5"])("jumlah %s terkirim 2,5 (bukan 25), harga 64.000 terkirim 64000", async (teks) => {
  render(<GRForm />);
  await screen.findAllByTestId("gr-line-qty-0");
  ketik("gr-line-qty-0", teks);
  ketik("gr-line-cost-0", "64.000");
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  expect(mockPost.mock.calls[0][1].lines[0]).toMatchObject({ item_id: "susu", qty_received: 2.5, unit_cost: 64000 });
});

test("M-130: nama yang diketik ulang melepas item lama dan memberi tahu akibatnya ke stok", async () => {
  global.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  mockSearch = "";
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url === "/ai/items/suggest" ? [{ id: "susu", name: "Susu", code: "S", unit: "l" }] : null } }));
  render(<GRForm />);
  const input = screen.getAllByTestId("gr-line-item-0")[0];
  act(() => input.focus());
  fireEvent.change(input, { target: { value: "su" } });
  expect(screen.getAllByTestId("gr-line-unlinked-0")[0]).toHaveTextContent("tidak menambah stok");
  fireEvent.click(await screen.findByTestId("ia-result-susu"));
  expect(screen.queryAllByTestId("gr-line-unlinked-0")).toHaveLength(0);
  fireEvent.change(input, { target: { value: "Keju" } });
  expect(screen.getAllByTestId("gr-line-unlinked-0").length).toBeGreaterThan(0);
});

test("total GR = yang dibukukan server: diskon & pajak tiap baris PO, bukan pajak baris pertama untuk semua", async () => {
  mockSearch = "po=po1";
  mockGet.mockImplementation(poGet({ ...PO, lines: [line(0, { item_id: "susu", item_name: "Susu", qty: 3, unit_cost: 33333.33, discount: 10000, tax_rate: 0.11 }),
    line(1, { item_name: "Serbet", qty: 2, unit: "pcs", unit_cost: 100000 })] }));
  render(<GRForm />);
  fireEvent.change((await screen.findAllByTestId("gr-line-qty-0"))[0], { target: { value: "2" } });
  expect(screen.getByTestId("gr-subtotal")).toHaveTextContent("Rp 260.000");
  expect(screen.getByTestId("gr-tax-label")).toHaveTextContent("Pajak (11%)");
  expect(screen.getByTestId("gr-tax-amount")).toHaveTextContent("Rp 6.600");
  expect(screen.getByTestId("gr-grand-total")).toHaveTextContent("Rp 266.600");
  expect(screen.getAllByTestId("gr-line-total-0")[0]).toHaveTextContent("Diskon Rp 6.667 · Pajak 11%");
  expect(screen.queryByTestId("gr-tax-rate")).toBeNull();            // tarif ikut PO, tidak bisa diisi
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  expect(mockPost.mock.calls[0][1].tax_rate).toBeUndefined();
});

test("M-160: penerima di lokasi — sisa PO terisi, termin ikut PO, sesudah simpan kembali ke Barang Datang", async () => {
  mockGet.mockImplementation(poGet({ ...PO, lines: [line(1, { item_id: "keju", item_name: "Keju", qty: 10, qty_remaining: 6, unit: "kg", track_expiry: true })] }));
  render(<GRForm receivingPath="/inventory/receiving" />);
  expect((await screen.findAllByTestId("gr-line-qty-0"))[0]).toHaveValue("6");
  expect(screen.getAllByTestId("gr-line-ordered-0")[0]).toHaveTextContent("10 (sisa 6)");
  expect(screen.getByTestId("gr-outlet-locked")).toHaveValue("Toko Uji");
  expect(screen.queryByTestId("gr-terms-days")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  expect(mockToastError).toHaveBeenCalledWith("Isi Tanggal Kedaluwarsa untuk Keju");
  fireEvent.change(screen.getAllByTestId("gr-line-expiry-0")[0], { target: { value: "2027-06-01" } });
  await act(async () => { fireEvent.click(screen.getByTestId("gr-save")); });
  const [url, body] = mockPost.mock.calls[0];
  expect([url, body.po_id, body.payment_terms_days, body.lines[0].po_line_index, body.lines[0].qty_received]).toEqual(["/procurement/grs", "po1", undefined, 1, 6]);
  expect(mockNavigate).toHaveBeenCalledWith("/inventory/receiving");
});

test("M-160: PO yang tidak bisa diterima menampilkan alasan server dan tombol simpan mati", async () => {
  mockGet.mockImplementation((url) => (url === "/procurement/receivable-pos/po1"
    ? Promise.reject({ response: { data: { errors: [{ message: "PO-1 sudah diterima semua, ditutup, atau dibatalkan." }] } } })
    : Promise.resolve({ data: { data: [] } })));
  render(<GRForm receivingPath="/outlet/receiving" />);
  expect((await screen.findAllByText(/PO-1 sudah diterima semua/)).length).toBeGreaterThan(0);
  expect(screen.getByTestId("gr-save")).toBeDisabled();
});

window.HTMLElement.prototype.scrollIntoView = () => {};
test("GR tanpa PO: pajak dalam persen dan satuan dipilih dari satuan barangnya (harga ikut satuan)", async () => {
  mockSearch = "";
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: {
    "/ai/items/suggest": [{ id: "gula", name: "Gula", code: "G", unit: "kg", last_price: 15000 }],
    "/procurement/item-units": { gula: [{ unit: "kg", factor: 1 }, { unit: "karung", factor: 25 }] },
  }[url] ?? null } }));
  render(<GRForm />);
  const input = screen.getAllByTestId("gr-line-item-0")[0];
  act(() => input.focus());
  fireEvent.change(input, { target: { value: "gu" } });
  fireEvent.click(await screen.findByTestId("ia-result-gula"));
  const unit = (await screen.findAllByRole("combobox", { name: "Unit baris 1" }))[0];
  fireEvent.click(unit);
  fireEvent.click(await screen.findByRole("option", { name: "karung (25 kg)" }));
  expect(screen.getAllByTestId("gr-line-cost-0")[0]).toHaveValue("375.000");
  fireEvent.change(screen.getByTestId("gr-tax-rate"), { target: { value: "11" } });
  expect(screen.getByTestId("gr-tax-label")).toHaveTextContent("Pajak (11%)");
  expect(screen.getByTestId("gr-grand-total")).toHaveTextContent("Rp 416.250");
});
