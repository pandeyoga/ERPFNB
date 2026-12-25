/** Paket F: Cash Position = pembukuan, saldo bank hanya pembanding (M-005); ramalan bertanda perkiraan (M-002); uang tertahan
 *  (M-006); Laba Rugi bulan tanpa opname tidak menampilkan margin 100% (M-030). */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import CashPositionWidget from "@/components/shared/CashPositionWidget";
import CashPosition from "../CashPosition";
import ProfitLoss from "../ProfitLoss";

const mockGet = jest.fn();
const mockPatch = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, unwrap: (r) => r?.data?.data ?? null,
  default: { get: (...a) => mockGet(...a), patch: (...a) => mockPatch(...a), post: (...a) => mockPost(...a) } }));
let mockPerms;
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: {}, can: (p) => mockPerms.includes(p) }) }));
jest.mock("react-router-dom", () => ({ Link: ({ children, to }) => <a href={to}>{children}</a>, useSearchParams: () => [new URLSearchParams()] }),
  { virtual: true });
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ belowGroup: false, outletId: "", params: {}, storeFilter: {} }) }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => ({ contextOutlets: [] }), useScopeTag: () => "", withScopeTag: (f) => f }));
jest.mock("@/components/shared/ScopeControls", () => ({ ScopeNote: () => null, StoreFilter: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/SimpleSelect", () => {
  const Native = "select";
  return { __esModule: true, default: ({ value, onValueChange, options, testId }) => (
    <Native data-testid={testId} value={value} onChange={(e) => onValueChange(e.target.value)}>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </Native>) };
});
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const bank = { key: "c1:pusat", coa_id: "c1", gl_code: "1110", name: "BCA", type: "bank", outlet_id: null, balance: 700000,
  bank_compare: { balance: 650000, date: "2026-12-22", source: "statement", gl_balance: 700000, difference: 50000 }, manual_account_id: null };
const mandiri = { ...bank, key: "c2:pusat", coa_id: "c2", gl_code: "1111", name: "Mandiri", balance: 0, bank_compare: null };
const laci = { ...bank, key: "c4:o1", coa_id: "c4", gl_code: "1102", name: "Kas Kecil", type: "petty_cash", outlet_id: "o1", balance: 100000,
  bank_compare: { balance: 90000, date: "2026-12-22", source: "manual", gl_balance: 100000, difference: 10000 } };
const kas = { ...bank, key: "c3:o1", coa_id: "c3", gl_code: "1101", name: "Kas Toko", type: "cash", outlet_id: "o1", outlet_name: "Toko Satu",
  balance: 300000, bank_compare: null };
const POSITION = {
  net_liquid_cash: 1000000, account_count: 3, ap_exposure: 0, net_after_ap: 1000000, daily_burn: 0, days_runway: null, health: "green",
  by_type: { bank: { total: 700000, count: 2, accounts: [bank, mandiri] }, cash: { total: 300000, count: 1, accounts: [kas] },
    petty_cash: { total: 100000, count: 1, accounts: [laci] }, ewallet: { total: 0, count: 0, accounts: [] } },
  bank_summary: { balance: 650000, date: "2026-12-22", differs: 1, missing: 1, text: "Menurut bank Rp 650.000 per 22 Des 2026. Selisih dengan pembukuan: Rp 50.000 di BCA." },
  unlinked: [{ id: "u1", code: "LAMA", name: "Rekening Lama", current_balance: 9999999, last_updated_at: "2026-12-01T00:00:00Z" }],
  held_money: { late_count: 1, rows: [
    { outlet_id: "o1", outlet_name: "Toko Satu", kind: "cash", label: "Uang tunai belum disetor", late: true, late_amount: 300000, message: "Batasnya 2 hari. Setor ke bank." },
    { outlet_id: "o1", outlet_name: "Toko Satu", kind: "card", late: false, late_amount: 0 }] },
};
const EST = { available: true, daily: 100000, days: 30, reported_days: 28, min_days: 7, date_from: "2026-11-24", date_to: "2026-12-23" };
const projection = (sales_estimate) => ({ start_balance: 1000000, end_balance: 4000000, end_balance_no_sales: 1000000, end_change: 3000000, ap_total: 0,
  sales_estimate, series: [{ date: "2026-12-24", balance: 1000000, balance_no_sales: 1000000 }] });
let mockEst;

beforeEach(() => {
  jest.clearAllMocks();
  mockPerms = ["finance.cash.read", "finance.cash.update"];
  mockEst = EST;
  mockPatch.mockResolvedValue({ data: {} });
  mockPost.mockResolvedValue({ data: {} });
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/projection") ? projection(mockEst) : POSITION } }));
});

test("saldo = pembukuan; saldo bank & selisih di sampingnya; akun yang belum dihubungkan tidak dijumlahkan", async () => {
  render(<CashPosition />);
  await waitFor(() => expect(screen.getByTestId("cash-kpi-net")).toHaveTextContent("Rp 1.000.000"));
  expect(screen.getByTestId("cash-type-total-bank")).toHaveTextContent("Rp 700.000");
  expect(screen.getByTestId("cash-bank-c4:o1")).toHaveTextContent(/^Menurut catatan rekening Rp\s90\.000 per 22 Des 2026 \(diketik\)/);   // kas kecil tidak punya bank
  expect(screen.getByTestId("cash-bank-c1:pusat")).toHaveTextContent(/Menurut bank Rp\s650\.000 per 22 Des 2026 \(mutasi bank\)Selisih Rp\s50\.000/);
  expect(screen.queryByTestId("cash-update-c1:pusat")).toBeNull();              // sudah ada mutasi bank → tidak diketik
  expect(screen.getByTestId("cash-unlinked-LAMA")).toHaveTextContent("Rp 9.999.999");
  expect(within(screen.getByTestId("held-money-alert")).getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getByTestId("held-money-o1-cash")).toHaveTextContent("Batasnya 2 hari");
});

test("kartu kas di beranda pemilik & eksekutif menyebut saldo bank dan selisihnya", async () => {
  render(<CashPositionWidget />);
  const line = await screen.findByTestId("bank-summary");
  expect(line).toHaveTextContent("Menurut bank Rp 650.000 per 22 Des 2026. Selisih dengan pembukuan: Rp 50.000 di BCA.");
  expect(line.className).toMatch(/amber/);
});

test("mengisi saldo menurut bank menyimpan akun pembukuannya; saldo lama bisa dihubungkan", async () => {
  render(<CashPosition />);
  fireEvent.click(await screen.findByTestId("cash-update-c2:pusat"));
  fireEvent.change(screen.getByTestId("cash-modal-current-balance"), { target: { value: "125000" } });
  fireEvent.click(screen.getByTestId("cash-modal-save"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/cash/accounts",
    expect.objectContaining({ linked_coa_id: "c2", current_balance: 125000, type: "bank", name: "Mandiri" })));
  fireEvent.click(await screen.findByTestId("cash-link-LAMA"));
  fireEvent.change(screen.getByTestId("cash-link-account"), { target: { value: "c3:o1" } });
  fireEvent.click(screen.getByTestId("cash-link-save"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/finance/cash/accounts/u1", { linked_coa_id: "c3", outlet_id: "o1" }));
});

test("pembaca tanpa izin ubah tidak melihat tombol isi/hubungkan", async () => {
  mockPerms = ["finance.cash.read"];
  render(<CashPosition />);
  await screen.findByTestId("cash-unlinked-LAMA");
  for (const id of ["cash-update-c2:pusat", "cash-link-LAMA", "cash-create-btn", "cash-csv-btn"]) expect(screen.queryByTestId(id)).toBeNull();
});

test("ramalan menyebut perkiraan penjualan dan angka tanpa penjualan; data kurang dari 7 hari dijelaskan", async () => {
  const { unmount } = render(<CashPosition />);
  await waitFor(() => expect(screen.getByTestId("cash-projection-note")).toHaveTextContent(/Perkiraan penjualan Rp\s100\.000\/hari = rata-rata 24 Nov 2026/));
  expect(screen.getByTestId("cash-projection-note")).toHaveTextContent("tanpa service charge & pajak");
  expect(screen.getByTestId("cash-proj-end-no-sales")).toHaveTextContent("tanpa penjualan Rp 1.000.000");
  unmount();
  mockEst = { ...EST, available: false, daily: 0, reported_days: 4 };
  render(<CashPosition />);
  await waitFor(() => expect(screen.getByTestId("cash-projection-note")).toHaveTextContent("baru 4 hari yang laporannya lengkap, minimal 7 hari"));
  expect(screen.queryByTestId("cash-proj-end-no-sales")).toBeNull();
});

test("Laba Rugi bulan yang belum opname: tanda belum final + nama toko, bukan margin 100%", async () => {
  const opname = { final: false, badge: "Belum opname: laba belum final", note: "Stok opname Desember 2026 belum dibukukan untuk Toko Satu.", outlets: [] };
  const pl = { revenue: { rows: [{ code: "4100", name: "Penjualan", amount: 1000000 }], total: 1000000 }, cogs: { rows: [], total: 0 },
    expense: { rows: [], total: 0 }, net_income: 1000000 };
  mockGet.mockResolvedValue({ data: { data: { ...pl, opname } } });
  const { unmount } = render(<ProfitLoss />);
  expect(await screen.findByTestId("opname-pending")).toHaveTextContent("Toko Satu");
  expect(screen.getByTestId("pl-kpi-gross-profit")).toHaveTextContent("Belum opname: laba belum final");
  expect(screen.getByTestId("pl-summary-cards")).not.toHaveTextContent("100%");
  unmount();
  mockGet.mockResolvedValue({ data: { data: { ...pl, opname: { final: true } } } });
  render(<ProfitLoss />);
  await screen.findByTestId("pl-summary-cards");
  expect(screen.queryByTestId("opname-pending")).toBeNull();
});
