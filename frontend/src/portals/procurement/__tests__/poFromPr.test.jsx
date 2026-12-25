/** PR → PO: satu PO per toko (M-133), barang yang dicoret tetap terbuka di PR (M-135), vendor alternatif = PO terpisah. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import PRConsolidation from "../PRConsolidation";
import POForm from "../POFormPkg/index";
import { consolidateByOutlet, groupByVendor, leftOpen, openPrLines } from "../poDraft";
import { decodePrefill, encodePrefill } from "@/lib/prefill";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockNavigate = jest.fn();
const mockToastError = jest.fn();
let mockSearch = "";
let mockPrs = [];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null,
  fetchAll: (url) => Promise.resolve({ data: { data: url === "/procurement/prs" ? mockPrs : [] } }),
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => mockNavigate, useSearchParams: () => [new URLSearchParams(mockSearch)],
  useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children }) => <a href="/">{children}</a>,
}), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToastError(...a), success: jest.fn(), info: jest.fn(), warning: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => false, user: {} }) }));
const TOKO = [{ id: "o1", name: "Toko Satu" }, { id: "o2", name: "Toko Dua" }];
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: TOKO, allOutlets: TOKO, outletId: "", setOutletId: () => {}, allLabel: "Semua toko", loaded: true }) }));
jest.mock("@/hooks/useOutletScopeGuard", () => ({ __esModule: true, default: () => {} }));
jest.mock("@/components/shared/VendorComparisonPanel", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/OutletScopePicker", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("@/components/shared/VendorAutocomplete", () => ({ __esModule: true, default: ({ onSelect }) => (
  <button type="button" data-testid="pilih-vendor" onClick={() => onSelect({ id: "v1", name: "Vendor Satu" })} />) }));
jest.mock("../priceCheck", () => ({ usePriceCheck: () => ({ checks: [], alertPct: 10 }), PriceCheckNote: () => null, priceCheckSummary: () => ({ above: 0, overOffer: 0 }) }));

const ln = (item, qty, unit, left = qty) => ({ item_id: item, item_name: item, qty, unit, est_cost: 1000, qty_ordered: qty - left, qty_remaining: left });
const PR1 = { id: "p1", doc_no: "PR-1", outlet_id: "o1", status: "approved", order_progress: "partial",
  lines: [ln("susu", 10, "l"), ln("telur", 30, "butir"), ln("kopi", 5, "kg", 0)] };
const PR2 = { id: "p2", doc_no: "PR-2", outlet_id: "o2", status: "approved", order_progress: "none", lines: [ln("susu", 15, "l")] };
const PR3 = { id: "p3", doc_no: "PR-3", outlet_id: "o1", status: "submitted", order_progress: "none", lines: [ln("susu", 1, "l")] };

beforeEach(() => {
  jest.clearAllMocks();
  mockSearch = "";
  mockPrs = [PR1, PR2, PR3];
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.startsWith("/procurement/prs/") ? { p1: PR1, p2: PR2 }[url.split("/").pop()] : [] } }));
  let n = 0;
  mockPost.mockImplementation(() => { n += 1; return Promise.resolve({ data: { data: { id: `po${n}`, doc_no: `PO-${n}` } } }); });
});

test("konsolidasi PR dua toko → satu PO per toko dengan barang & rujukan PR masing-masing", async () => {
  render(<PRConsolidation />);
  await screen.findByTestId("cons-pr-row-p1");
  expect(screen.getByTestId("cons-pr-row-p3")).toBeDisabled();          // belum disetujui
  fireEvent.click(screen.getByTestId("cons-toggle-all"));
  expect(screen.getByTestId("cons-multi-outlet-note")).toHaveTextContent("2 toko");
  expect(screen.queryByTestId("cons-generate-po")).toBeNull();
  fireEvent.click(screen.getByTestId("cons-generate-po-o2"));
  const url = mockNavigate.mock.calls[0][0];
  const data = decodePrefill(new URLSearchParams(url.split("?")[1]).get("prefill"));
  expect(data).toMatchObject({ outlet_id: "o2", pr_ids: ["p2"], lines: [{ item_id: "susu", qty: 15, pr_refs: [{ pr_id: "p2", line_index: 0 }] }] });
  fireEvent.click(screen.getByTestId("cons-pr-row-p2"));                 // tinggal satu toko → tombol biasa
  expect(screen.getByTestId("cons-generate-po")).toHaveTextContent("1 PR");
});

async function bukaForm() {
  mockSearch = "pr=p1";
  render(<POForm />);
  await screen.findAllByTestId("po-line-qty-1");
  await act(async () => { fireEvent.click(screen.getByTestId("pilih-vendor")); });
  await screen.findAllByTestId("po-line-qty-1");
}

test("form PO dari PR hanya memuat sisa; barang yang dicoret disebut tetap terbuka dan rujukan PR terkirim", async () => {
  await bukaForm();
  expect(screen.queryAllByTestId("po-line-qty-2")).toHaveLength(0);     // kopi sudah dipesan
  expect(screen.getByTestId("po-outlet-locked")).toHaveTextContent("Toko Satu");
  fireEvent.click(screen.getAllByTestId("po-line-remove-1")[0]);
  expect(screen.getByTestId("po-pr-left-open")).toHaveTextContent("telur 30 butir");
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(mockPost.mock.calls[0][1]).toMatchObject({ outlet_id: "o1", pr_ids: ["p1"], lines: [{ item_id: "susu", pr_refs: [{ pr_id: "p1", line_index: 0 }] }] });
  expect(mockNavigate).toHaveBeenCalledWith("/procurement/po/po1");
});

test("vendor alternatif: benar-benar dibuatkan PO terpisah; PO yang sudah tersimpan tidak terkirim ulang", async () => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.startsWith("/procurement/prs/") ? PR1
    : url.startsWith("/vendor-items/vendor/v1") ? [{ item_id: "telur", availability_status: "unavailable" }]
      : url.startsWith("/market-list/items/telur") ? [{ vendor_id: "v2", vendor_name: "Vendor Dua", current_price: 2000, availability_status: "available" }] : [] } }));
  await bukaForm();
  fireEvent.click((await screen.findAllByTestId("po-line-alt-link-1"))[0]);
  fireEvent.click(await screen.findByTestId("po-alt-vendor-v2"));
  expect(screen.getByTestId("po-save")).toHaveTextContent("Simpan 2 PO");
  mockPost.mockImplementationOnce(() => Promise.resolve({ data: { data: { id: "po1", doc_no: "PO-1" } } }))
    .mockImplementationOnce(() => Promise.reject({ response: { data: { errors: [{ message: "Vendor nonaktif" }] } } }));
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost.mock.calls.map((c) => [c[1].vendor_id, c[1].lines.map((l) => l.item_id)])).toEqual([["v1", ["susu"]], ["v2", ["telur"]]]);
  expect(mockToastError).toHaveBeenCalledWith(expect.stringMatching(/PO-1 sudah dibuat.*Vendor nonaktif/));
  await waitFor(() => expect(screen.queryAllByTestId("po-line-qty-1")).toHaveLength(0));
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost).toHaveBeenCalledTimes(3);
  expect(mockPost.mock.calls[2][1].lines.map((l) => l.item_id)).toEqual(["telur"]);
});

test("poDraft: sisa, qty dikurangi, dan prefill bertanda + aman di URL", () => {
  const seed = openPrLines(PR1);
  expect(seed.map((l) => l.item_id)).toEqual(["susu", "telur"]);
  expect(leftOpen([{ ...seed[0], qty: 7 }, seed[1]], seed).map((l) => [l.item_id, l.left])).toEqual([["susu", 3]]);
  // baris dihapus lalu ditambah lagi manual = barang PR yang sama
  expect(leftOpen([seed[0], { item_id: "telur", item_name: "telur", qty: 30, unit: "butir" }], seed)).toEqual([]);
  expect(groupByVendor({ vendor_id: "v1", vendor_name: "A", lines: [{ _alt_vendor_id: "v2", _alt_vendor_name: "B" }, {}] }).map((g) => [g.vendor_id, g.idx])).toEqual([["v1", [1]], ["v2", [0]]]);
  const data = { note: "Ikan kakap >>> 2 kg ~~ ûûû ???" };
  const p = new URLSearchParams(`prefill=${encodePrefill(data)}`).get("prefill");
  expect(decodePrefill(p)).toEqual(data);
});

test("konsolidasi menyamakan satuan yang punya konversi; tanpa konversi tetap baris terpisah", () => {
  const pr = (id, qty, unit, cost) => ({ id, doc_no: id, outlet_id: "o1", lines: [{ ...ln("bawang", qty, unit), est_cost: cost }] });
  const units = { bawang: [{ unit: "kg", factor: 1 }, { unit: "gram", factor: 0.001 }] };
  const gabung = (prs) => consolidateByOutlet(prs, units)[0];
  const g = gabung([pr("a", 500, "gram", 30), pr("b", 19, "kg", 28000)]);
  expect(g.lines).toHaveLength(1);
  expect(g.lines[0]).toMatchObject({ qty: 19.5, unit: "kg", sources: ["a", "b"] });
  expect(g.lines[0].unit_cost).toBe(28051.28);              // rata-rata dibulatkan ke sen, bukan 28051.282051282051
  expect(g.total).toBeCloseTo(19.5 * 28051.28);
  expect(gabung([pr("a", 2, "dus", 9000), pr("b", 19, "kg", 28000)]).lines).toHaveLength(2);
});

test("harga vendor lain dikonversi ke satuan baris; satuan yang tidak sebanding tidak dipakai", async () => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.startsWith("/procurement/prs/") ? PR1
    : url === "/procurement/item-units" ? { telur: [{ unit: "butir", factor: 1 }, { unit: "peti", factor: 180 }] }
      : url.startsWith("/market-list/items/telur") ? [{ vendor_id: "v2", vendor_name: "Vendor Dua", current_price: 360000, unit: "peti", availability_status: "available" },
        { vendor_id: "v3", vendor_name: "Vendor Tiga", current_price: 50000, unit: "keranjang", availability_status: "available" }]
        : url.startsWith("/vendor-items/vendor/v1") ? [{ item_id: "telur", availability_status: "unavailable" }] : [] } }));
  await bukaForm();
  const pilih = async (v) => {
    fireEvent.click((await screen.findAllByTestId("po-line-alt-link-1"))[0]);
    fireEvent.click(await screen.findByTestId(`po-alt-vendor-${v}`));
  };
  await pilih("v2");
  expect(screen.getAllByTestId("po-line-unit-cost-1")[0]).toHaveValue("2.000");   // Rp360.000/peti isi 180 = Rp2.000/butir
});

test("jumlah 0 ditolak dengan nama barang & nomor baris; pajak 11 = 11% di layar dan di kiriman", async () => {
  await bukaForm();
  fireEvent.change(screen.getAllByTestId("po-line-qty-1")[0], { target: { value: "0" } });
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToastError).toHaveBeenCalledWith("Isi jumlah lebih dari 0 untuk telur (baris 2), atau hapus barisnya");
  fireEvent.click(screen.getAllByTestId("po-line-remove-1")[0]);
  fireEvent.change(screen.getAllByTestId("po-line-tax-0")[0], { target: { value: "11" } });
  expect(screen.getByTestId("po-tax")).toHaveTextContent("Rp 1.100");   // 10 × 1.000 × 11%
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost.mock.calls[0][1].lines[0].tax_rate).toBe(0.11);
});

test("barang PR yang harganya belum diketahui: ditandai di PO dan menahan simpan, tidak menjadi Rp 0", async () => {
  mockPrs = [{ ...mockPrs[0], id: "p9", lines: [{ item_name: "truffle", qty: 2, unit: "kg", est_cost: 0, price_source: "unknown" }] }];
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url === "/procurement/prs/p9" ? mockPrs[0] : [] } }));
  mockSearch = "pr=p9";
  render(<POForm />);
  await screen.findAllByTestId("po-line-price-missing-0");
  await act(async () => { fireEvent.click(screen.getByTestId("pilih-vendor")); });
  expect((await screen.findAllByTestId("po-line-price-missing-0"))[0]).toHaveTextContent("Harga belum diisi");
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost.mock.calls.filter(([u]) => u === "/procurement/pos")).toHaveLength(0);
  expect(mockToastError).toHaveBeenLastCalledWith(expect.stringMatching(/Harga truffle belum diisi/));
  fireEvent.change(screen.getAllByTestId("po-line-unit-cost-0")[0], { target: { value: "5000000" } });
  expect(screen.queryAllByTestId("po-line-price-missing-0")).toHaveLength(0);
  await act(async () => { fireEvent.click(screen.getByTestId("po-save")); });
  expect(mockPost.mock.calls.filter(([u]) => u === "/procurement/pos")).toHaveLength(1);
});

test("PR berharga + PR yang harganya belum diketahui: rata-rata hanya dari yang berharga", () => {
  const pr = (id, est_cost) => ({ id, doc_no: id, outlet_id: "o1", lines: [{ item_id: "i1", item_name: "kopi", qty: 10, unit: "kg", est_cost }] });
  expect(consolidateByOutlet([pr("a", 10000), pr("b", 0)])[0].lines[0]).toMatchObject({ qty: 20, unit_cost: 10000, total_cost: 200000 });
});
