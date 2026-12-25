/** Tutup harian: draf pesanan bisa dibereskan dari checklist (M-127/M-217); hari tanpa penjualan tidak butuh slip setoran. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import DailyClose from "../DailyClose";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockPerms = [];
jest.mock("@/lib/api", () => ({
  __esModule: true, API_BASE: "/api", unwrap: (r) => r?.data?.data ?? null, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p) }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn(), warning: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Link: ({ to, children }) => <a href={to}>{children}</a>, useLocation: () => ({}), useNavigate: () => () => {} }), { virtual: true });
jest.mock("@/components/shared/FileDropZone", () => ({ __esModule: true, default: ({ onUploaded }) => (
  <button type="button" data-testid="unggah" onClick={() => onUploaded({ id: "slip1" })}>unggah</button>) }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({ outletId: "o1", scopedOutlets: [{ id: "o1", name: "Toko 1" }], currentOutlet: { id: "o1", name: "Toko 1" } }),
}));

const DRAFTS = [{ id: "d1", doc_no: "PR-7", kind: "kdo", items_count: 3 }, { id: "d2", doc_no: "PR-8", kind: "bdo", items_count: 1 }];
let mockStatus;
const status = ({ drafts = [], required = true, slip = false } = {}) => {
  const items = [
    { key: "sales", title: "Daily Sales tervalidasi", ok: true, label: "Tervalidasi" },
    { key: "kdo_bdo", title: "Pesanan beres", ok: !drafts.length, label: "pesanan", drafts },
    { key: "deposit_slip", title: "Slip setoran", ok: slip || !required, label: "slip", required },
  ];
  return { closed: false, record: null, items, can_close: items.every((i) => i.ok) };
};
beforeEach(() => {
  mockPerms = ["outlet.kdo.create"];
  mockPost.mockReset().mockResolvedValue({ data: { data: {} } });
  mockGet.mockReset().mockImplementation((url, cfg) => Promise.resolve({ data: { data:
    url === "/outlet/daily-close/status" ? (cfg.params.deposit_slip_attachment_id ? status({ slip: true }) : mockStatus)
      : url === "/outlet/daily-orders/d1" ? { id: "d1", doc_no: "PR-7", kind: "kdo", status: "draft", lines: [{ item_name: "Beras", qty: 5, unit: "kg" }] } : [] } }));
});
const buka = async (onOrdersChanged) => { render(<DailyClose embedded date="2026-12-20" onOrdersChanged={onOrdersChanged} />); await act(async () => {}); };
const klik = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };

test("draf pesanan disebut satu per satu dan bisa diajukan dari checklist; checklist dimuat ulang", async () => {
  mockStatus = status({ drafts: DRAFTS });
  const berubah = jest.fn();
  await buka(berubah);
  expect(screen.getByTestId("dc-order-drafts")).toHaveTextContent("PR-7 · Kitchen · 3 barang");
  expect(screen.queryByTestId("dc-open-draft-d2")).toBeNull(); // bukan bagiannya → disebut siapa yang menyelesaikan
  expect(screen.getByTestId("dc-order-drafts")).toHaveTextContent("Minta staf Bar");
  await klik("dc-open-draft-d1");
  expect(screen.getByTestId("daily-order-lines")).toHaveTextContent("Beras");
  expect(screen.getByTestId("daily-order-cancel")).toBeInTheDocument();
  await klik("daily-order-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-orders/d1/submit", undefined);
  expect(berubah).toHaveBeenCalled();
});

test("hari tanpa penjualan: ditutup tanpa slip, dengan penjelasan", async () => {
  mockStatus = status({ required: false });
  await buka();
  expect(screen.getByTestId("dc-no-sales-slip")).toHaveTextContent("Tidak ada penjualan, slip setoran tidak diperlukan");
  await klik("dc-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-close/submit", expect.objectContaining({ outlet_id: "o1", deposit_slip_attachment_id: null }));
});

test("hari dengan penjualan tetap wajib slip", async () => {
  mockStatus = status();
  await buka();
  expect(screen.queryByTestId("dc-no-sales-slip")).toBeNull();
  expect(screen.getByTestId("dc-submit")).toBeDisabled();
  await klik("unggah");
  await klik("dc-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-close/submit", expect.objectContaining({ deposit_slip_attachment_id: "slip1" }));
});

/* ── M-228: hitung uang tunai di laci ── */
const laci = (over) => ({ key: "cash_count", title: "Uang tunai di laci dihitung", ok: false, required: true, status: "not_counted", label: "Belum dihitung", count: null, ...over });
const hitungan = (over) => ({ counted: 90000, expected: 100000, difference: -10000, reason: null, counted_by_name: "Manajer Toko", times: 1, history: [],
  counts: [{ counted_cash: 90000, opening_float: 0, label: null, shift_id: null, terminal_id: null }],
  breakdown: [{ key: "sales", label: "Penjualan tunai", amount: 120000 }, { key: "urgent", label: "Urgent Purchase dibayar tunai", amount: -20000 }], ...over });
const denganLaci = (item) => { const s = status({ slip: true }); s.items.push(item); return { ...s, can_close: s.items.every((i) => i.ok) }; };

test("uang laci: pembanding tidak tampil sebelum dihitung; selisih minta alasan; sesudah itu hari siap ditutup", async () => {
  mockStatus = denganLaci(laci());
  const berubah = jest.fn();
  await buka(berubah);
  expect(screen.getByTestId("dc-cash-count")).toHaveTextContent("Jangan masukkan uang modal laci dan kas kecil");
  expect(screen.queryByTestId("cash-count-summary")).toBeNull();
  expect(screen.getByTestId("dc-cash-save")).toBeDisabled();
  const selisih = laci({ status: "needs_reason", label: "Terhitung Rp 90.000, kurang Rp 10.000", count: hitungan() });
  mockPost.mockResolvedValueOnce({ data: { data: selisih } });
  fireEvent.change(screen.getByTestId("dc-cash-input"), { target: { value: "90000" } });
  await klik("dc-cash-save");
  expect(mockPost).toHaveBeenLastCalledWith("/outlet/daily-close/cash-count", {
    outlet_id: "o1", date: "2026-12-20", cash_counts: [{ counted_cash: 90000 }], reason: null });
  const ringkas = screen.getByTestId("cash-count-summary");
  expect(ringkas).toHaveTextContent("Urgent Purchase dibayar tunai");
  expect(ringkas.textContent.replace(/\u00A0/g, " ")).toContain("kurang Rp 10.000");
  expect(screen.getByTestId("dc-cash-reason-save")).toBeDisabled();
  mockPost.mockResolvedValueOnce({ data: { data: { ...selisih, ok: true, status: "counted", count: hitungan({ reason: "Salah kembalian" }) } } });
  fireEvent.change(screen.getByTestId("dc-cash-reason"), { target: { value: "Salah kembalian" } });
  await klik("dc-cash-reason-save");
  expect(mockPost.mock.calls[1][1]).toMatchObject({ reason: "Salah kembalian", cash_counts: [{ counted_cash: 90000 }] });
  expect(screen.queryByTestId("dc-cash-reason")).toBeNull();
  expect(screen.getByTestId("cash-count-summary")).toHaveTextContent("Alasan: Salah kembalian");
  expect(screen.getByTestId("dc-status-banner")).toHaveTextContent("Siap ditutup");
  expect(berubah).toHaveBeenCalledTimes(2);
});

test("uang laci: nol adalah hitungan yang sah, dan hitungan bisa diulang", async () => {
  mockStatus = denganLaci(laci({ status: "needs_reason", count: hitungan({ history: [{ at: null, counted: 80000, by_name: "Kasir Pagi", difference: -20000, reason: null }] }) }));
  await buka();
  expect(screen.getByTestId("cash-count-history").textContent.replace(/\u00A0/g, " ")).toMatch(/Hitungan sebelumnya: Rp 80\.000.*oleh Kasir Pagi/);
  await klik("dc-cash-recount");
  fireEvent.change(screen.getByTestId("dc-cash-input"), { target: { value: "0" } });
  expect(screen.getByTestId("dc-cash-count").textContent.replace(/\u00A0/g, " ")).toContain("Rp 0");
  mockPost.mockResolvedValueOnce({ data: { data: laci({ ok: true, status: "counted", count: hitungan({ counted: 0, expected: 0, difference: 0 }) }) } });
  await klik("dc-cash-save");
  expect(mockPost.mock.calls[0][1].cash_counts).toEqual([{ counted_cash: 0 }]);
  expect(screen.getByTestId("cash-count-summary")).toHaveTextContent("Cocok");
});

test("uang laci: orang lain lebih dulu menyimpan → checklist dimuat ulang; hari tanpa penjualan tidak meminta hitungan", async () => {
  mockStatus = denganLaci(laci());
  await buka();
  const awal = mockGet.mock.calls.length;
  mockPost.mockRejectedValueOnce({ response: { status: 409, data: { errors: [{ message: "Hitungan baru saja disimpan orang lain" }] } } });
  fireEvent.change(screen.getByTestId("dc-cash-input"), { target: { value: "5" } });
  await klik("dc-cash-save");
  expect(mockGet.mock.calls.length).toBe(awal + 1);
  mockStatus = denganLaci(laci({ ok: true, required: false, status: "not_required" }));
  await klik("dc-refresh");
  expect(screen.queryByTestId("dc-cash-count")).toBeNull();
});

test("riwayat: hari yang dibuka lagi ditandai dengan alasannya", async () => {
  mockStatus = status({ slip: true });
  const umum = mockGet.getMockImplementation();
  mockGet.mockImplementation((url, cfg) => (url === "/outlet/daily-close" ? Promise.resolve({ data: { data: [
    { id: "r1", close_date: "2026-12-19", outlet_id: "o1", status: "closed" },
    { id: "r2", close_date: "2026-12-18", outlet_id: "o1", status: "reopened", reopened_reason: "Salah setoran", reopened_at: "2026-12-19T03:00:00+00:00" }] } }) : umum(url, cfg)));
  await buka();
  expect(screen.getAllByTestId("dc-history-reopened-r2")[0]).toHaveTextContent("Dibuka UlangSalah setoran, 19 Des 2026 10:00");
  expect(screen.queryByTestId("dc-history-reopened-r1")).toBeNull();
});
