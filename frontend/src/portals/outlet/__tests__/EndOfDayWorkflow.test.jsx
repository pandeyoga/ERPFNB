/** End of Day (UAT M-224): tanda Selesai dari data server per toko + tanggal; "Lanjut" tidak menandai apa pun; satu toko
 *  wajib dipilih; tidak ada yang disimpan di browser. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import EndOfDayWorkflow, { stepStates } from "../EndOfDayWorkflow";

const mockGet = jest.fn();
let mockOutlet = "o1";
let mockQuery = "";
const mockSetOutlet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r.data.data, unwrapError: (e) => String(e?.message || e),
}));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  useSearchParams: () => [new URLSearchParams(mockQuery), () => {}],
}), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title, subtitle, children, actions }) => <div><h1>{title}</h1><p>{subtitle}</p>{actions}{children}</div> }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
jest.mock("../DailySalesList", () => ({ __esModule: true, default: () => <div>daftar penjualan</div> }));
jest.mock("../KdoBdoList", () => ({ __esModule: true, default: () => null }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true }) }));
jest.mock("../PettyCashList", () => ({ __esModule: true, default: ({ onChanged }) => <button data-testid="kas-baru" onClick={() => onChanged()} /> }));
jest.mock("../DailyClose", () => ({ __esModule: true, default: ({ date, onClosed }) => <button data-testid="tutup" onClick={() => onClosed({})}>{date}</button> }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({
    outletId: mockOutlet, loaded: true, setOutletId: mockSetOutlet, currentOutlet: mockOutlet ? { id: mockOutlet, name: `Toko ${mockOutlet}` } : null,
    scopedOutlets: [{ id: "o1", name: "Toko o1" }, { id: "o2", name: "Toko o2" }],
  }),
}));

window.scrollTo = () => {};       // framer-motion memanggilnya; jsdom tidak punya
const status = (over = {}) => ({
  closed: false, record: null, items: [
    { key: "sales", ok: false, status: "missing", label: "Daily sales belum dibuat" },
    { key: "petty_cash", ok: true, label: "0 transaksi" }, { key: "kdo_bdo", ok: true, label: "0 request" },
    { key: "deposit_slip", ok: false, label: "Belum upload slip" },
  ], ...over,
});
const buka = async () => { render(<EndOfDayWorkflow />); await act(async () => {}); };
const progres = () => screen.getByTestId("eod-progress").textContent;

beforeEach(() => {
  mockOutlet = "o1"; mockQuery = ""; localStorage.clear(); mockSetOutlet.mockReset();
  mockGet.mockReset().mockResolvedValue({ data: { data: status() } });
});

test("langkah selesai mengikuti data server; menekan Lanjut sampai akhir tidak menandai apa pun", async () => {
  await buka();
  expect(mockGet).toHaveBeenCalledWith("/outlet/daily-close/status", { params: expect.objectContaining({ outlet_id: "o1" }) });
  expect(progres()).toContain("2 / 4");
  for (const id of ["sales", "orders", "cash"]) await act(async () => { fireEvent.click(screen.getByTestId(`eod-next-${id}`)); });
  expect(progres()).toContain("2 / 4");
  expect(screen.queryByTestId("eod-mark-done-close")).toBeNull();
  expect(screen.getByTestId("eod-state-sales")).toHaveTextContent("Daily sales belum dibuat");
  expect(screen.queryByText("Semua langkah selesai")).toBeNull();
  expect(Object.keys(localStorage)).toEqual([]);
});

test("sudah diajukan + hari ditutup → semua langkah selesai; setelah menutup, status dimuat ulang", async () => {
  mockQuery = "step=3&date=2026-12-14";
  await buka();
  expect(screen.getByTestId("tutup")).toHaveTextContent("2026-12-14");
  const items = status().items.map((i) => (i.key === "sales" ? { ...i, status: "validated", ok: true, label: "Tervalidasi" } : i));
  mockGet.mockResolvedValue({ data: { data: status({ closed: true, items, record: { closed_by_name: "Manajer" } }) } });
  await act(async () => { fireEvent.click(screen.getByTestId("tutup")); });
  await waitFor(() => expect(progres()).toContain("4 / 4"));
  expect(screen.getByText("Semua langkah selesai")).toBeInTheDocument();
});

test("transaksi kas kecil baru → saldo di langkah 3 langsung baru (GKM-21)", async () => {
  mockQuery = "step=2";
  await buka();
  expect(screen.getByTestId("eod-state-cash")).toHaveTextContent("0 transaksi");
  const items = status().items.map((i) => (i.key === "petty_cash" ? { ...i, label: "1 transaksi tanggal ini, saldo Rp 950.000" } : i));
  mockGet.mockResolvedValue({ data: { data: status({ items }) } });
  await act(async () => { fireEvent.click(screen.getByTestId("kas-baru")); });
  expect(screen.getByTestId("eod-state-cash")).toHaveTextContent("saldo Rp 950.000");
});

test("belum memilih toko → diminta memilih, tanpa langkah terbuka & tanpa memanggil status", async () => {
  mockOutlet = "";
  await buka();
  expect(screen.getByTestId("eod-pick-outlet")).toBeInTheDocument();
  expect(mockGet).not.toHaveBeenCalled();
  expect(screen.queryByText("daftar penjualan")).toBeNull();
  expect(progres()).toContain("Pilih toko dulu");
});

test("tautan notifikasi memilih tokonya", async () => {
  mockQuery = "step=3&outlet_id=o2&date=2026-12-14";
  await buka();
  expect(mockSetOutlet).toHaveBeenCalledWith("o2");
});

test("uang laci yang belum dihitung disebut di langkah tutup hari; sebelum penjualan diajukan tidak", () => {
  const laci = (over) => ({ closed: false, items: [{ key: "cash_count", ok: false, required: true, status: "not_counted", label: "Belum dihitung.", ...over }] });
  expect(stepStates(laci()).close).toEqual({ done: false, label: "Uang laci: Belum dihitung." });
  for (const over of [{ status: "not_ready" }, { ok: true }, { required: false }]) expect(stepStates(laci(over)).close.label).toBe("Hari belum ditutup");
});
