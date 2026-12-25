/** Layar Finance yang dulu membaca bentuk data yang salah atau tidak menanyakan isian penting:
 * AP Aging (rincian vendor crash), pembayaran AR (rekening penerima), Buat Budget (pencarian akun), Budget vs Actual. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import APAging from "../APAging";
import PaymentForm from "../PaymentForm";
import { InvoiceCreateDialog, InvoiceEditDialog, ReceiptDialog } from "../ARInvoiceDialogs";
import BudgetManagement from "../BudgetMgmtPkg";
import BudgetVsActual from "../BudgetVsActual";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
let mockSearch = "";
let mockUser;
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) },
  unwrap: (res) => res?.data?.data ?? null, unwrapError: (e) => e?.response?.data?.errors?.[0] ?? null,
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useParams: () => ({}), useLocation: () => ({ pathname: "/", search: mockSearch }),
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
}), { virtual: true });
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockStores = [{ id: "o-1", name: "Toko Satu" }, { id: "o-2", name: "Toko Dua" }];
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({
  outletId: "", setOutletId: jest.fn(), scopedOutlets: mockStores, loaded: true, storeFilter: { options: [] } }) }));
jest.mock("@/contexts/ScopeContext", () => ({
  useScope: () => ({ scope: { level: "group" }, isFullAccess: true, contextOutlets: mockStores }) }));
const mockToastError = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToastError(...a), success: jest.fn(), warning: jest.fn() } }));
// Select Radix tidak bisa dibuka di jsdom → elemen select asli dengan kontrak yang sama
jest.mock("@/components/ui/select", () => {
  const React = require("react");
  const walk = (nodes, out) => {
    React.Children.forEach(nodes, (n) => {
      if (!n?.props) return;
      if (n.type === "mock-item") out.items.push(n.props);
      else if (n.type === "mock-trigger") out.trigger = n.props;
      else walk(n.props.children, out);
    });
    return out;
  };
  const text = (n) => (Array.isArray(n) ? n.map(text).join("") : n?.props ? text(n.props.children) : n ?? "");
  const Select = ({ value, onValueChange, disabled, children }) => {
    const { items, trigger } = walk(children, { items: [], trigger: {} });
    return React.createElement("select",
      { value, disabled, "data-testid": trigger["data-testid"], onChange: (e) => onValueChange(e.target.value) },
      <option value="" />, items.map((i) => <option key={i.value} value={i.value}>{text(i.children)}</option>));
  };
  const Pass = ({ children }) => <>{children}</>;
  return { Select, SelectContent: Pass, SelectValue: () => null, SelectItem: "mock-item", SelectTrigger: "mock-trigger" };
});

const ok = (data) => Promise.resolve({ data: { success: true, data } });
let routes;
beforeEach(() => {
  jest.clearAllMocks();
  mockSearch = "";
  mockUser = { id: "u1", permissions: ["*"] };
  routes = {};
  mockPost.mockImplementation(() => ok({ id: "x" }));
  mockPut.mockImplementation(() => ok({ id: "x" }));
  mockGet.mockImplementation((url) => {
    const k = Object.keys(routes).find((p) => url.startsWith(p));
    return k ? ok(routes[k]) : ok([]);
  });
});
// Tabel bersama merender dua tata letak (tabel & kartu HP) → ambil yang pertama
const first = (testId) => screen.getAllByTestId(testId)[0];
const firstLater = async (testId) => (await screen.findAllByTestId(testId))[0];
const set = (testId, value) => fireEvent.change(first(testId), { target: { value } });
const labels = (testId) => within(screen.getByTestId(testId)).getAllByRole("option").map((o) => o.textContent).filter(Boolean);

// ── AP Aging ──
const AGING = { as_of: "2026-12-24", grand_total: 700, buckets: { current: 0, d_30: 700, d_60: 0, d_90: 0, d_90p: 0 },
  rows: [{ vendor_id: "v1", vendor_name: "PT Sayur", current: 0, d_30: 700, d_60: 0, d_90: 0, d_90p: 0, total: 700, items: [
    { ap_id: "ap1", gr_id: "gr1", invoice_no: "INV-7", invoice_date: "2026-11-01", due_date: "2026-12-01", outstanding: 500, days_overdue: 23, bucket: "d_30", description: null },
    { ap_id: "ap2", gr_id: null, invoice_no: null, invoice_date: "2026-11-02", due_date: null, outstanding: 200, days_overdue: 0, bucket: "current", description: "Saldo awal (impor)" }] }] };

test("AP Aging: klik vendor menampilkan tagihan, jatuh tempo, sisa, dan tombol Bayar per tagihan", async () => {
  routes = { "/finance/ap-aging": AGING };
  render(<APAging />);
  fireEvent.click(await firstLater("ap-vendor-name-v1"));
  const row = await firstLater("ap-item-ap1");
  expect(row).toHaveTextContent("INV-7");
  expect(row).toHaveTextContent("Rp 500");
  expect(row).toHaveTextContent("+23 hari");
  expect(first("ap-item-ap2")).toHaveTextContent("Saldo awal (impor)");
  expect(first("ap-pay-ap1")).toHaveAttribute("href", "/finance/payments/new?gr=gr1");
  expect(first("ap-pay-ap2")).toHaveAttribute("href", "/finance/payments/new?ap=ap2");
});

test("AP Aging: tanpa izin membuat Payment tidak ada tombol Bayar", async () => {
  mockUser = { id: "u1", permissions: ["finance.ap.read"] };
  routes = { "/finance/ap-aging": AGING };
  render(<APAging />);
  fireEvent.click(await firstLater("ap-vendor-name-v1"));
  await firstLater("ap-item-ap1");
  expect(screen.queryByTestId("ap-pay-ap1")).toBeNull();
});

test("form Payment dari tombol Bayar: tagihannya langsung terpilih dengan sisa tagihannya", async () => {
  mockSearch = "?gr=gr1";
  routes = { "/finance/payments/unpaid-grs": [{ gr_id: "gr1", doc_no: "GR-1", vendor_id: "v1", vendor_name: "PT Sayur", outstanding: 500, receive_date: "2026-11-01", invoice_no: "INV-7" }],
    "/master/vendors": [{ id: "v1", name: "PT Sayur" }] };
  render(<PaymentForm />);
  await waitFor(() => expect(screen.getByTestId("pay-gr-select")).toHaveValue("gr1"));
  expect(screen.getByTestId("pay-amount")).toHaveValue("500");
});

// ── Pembayaran AR ──
const INV = { id: "i1", invoice_no: "INV-1", customer_name: "PT A", total_amount: 1000, paid_amount: 0, outstanding: 1000 };
const ACCS = [{ id: "bca", name: "BCA", type: "bank", type_label: "Bank" }, { id: "mdr", name: "Mandiri", type: "bank", type_label: "Bank" },
  { id: "kas", name: "Kas Toko", type: "cash", type_label: "Kas" }];

test("pembayaran AR: rekening penerima wajib dipilih dan dikirim", async () => {
  routes = { "/ar/receipt-accounts": ACCS };
  render(<ReceiptDialog invoice={INV} onClose={jest.fn()} onRecorded={jest.fn()} />);
  await waitFor(() => expect(labels("receipt-account")).toEqual(["Pilih rekening...", "BCA (Bank)", "Mandiri (Bank)"]));
  fireEvent.click(screen.getByTestId("confirm-receipt"));
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToastError).toHaveBeenCalledWith(expect.stringMatching(/rekening/i));
  set("receipt-account", "mdr");
  fireEvent.click(screen.getByTestId("confirm-receipt"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ bank_account_id: "mdr", payment_method: "bank_transfer", amount: 1000 });
});

test("pembayaran AR tunai: pilihan kas saja, boleh memakai Kas di Tangan bawaan", async () => {
  routes = { "/ar/receipt-accounts": ACCS };
  render(<ReceiptDialog invoice={INV} onClose={jest.fn()} onRecorded={jest.fn()} />);
  await waitFor(() => expect(labels("receipt-account")).toContain("BCA (Bank)"));
  set("receipt-account", "bca");
  set("receipt-method", "cash");
  expect(labels("receipt-account")).toEqual(["Kas di Tangan", "Kas Toko (Kas)"]);
  fireEvent.click(screen.getByTestId("confirm-receipt"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1].bank_account_id).toBeUndefined();        // bukan BCA pilihan metode sebelumnya
});

test("invoice AR: pilihan toko dari Master Data, bukan toko situs publik; draft bertoko tak dikenal diberi tahu", async () => {
  render(<InvoiceCreateDialog open onOpenChange={jest.fn()} onCreated={jest.fn()} />);
  expect(labels("invoice-outlet")).toEqual(["— Pusat (tanpa toko) —", "Toko Satu", "Toko Dua"]);
  await waitFor(() => expect(mockGet).toHaveBeenCalled());
  expect(mockGet.mock.calls.some(([u]) => u.startsWith("/public/"))).toBe(false);
});

test("edit draft: toko tak dikenal diberi peringatan", async () => {
  render(<InvoiceEditDialog invoice={{ ...INV, outlet_id: "situs-1", lines: [] }} onClose={jest.fn()} onSaved={jest.fn()} />);
  expect(await screen.findByTestId("invoice-edit-outlet-unknown")).toHaveTextContent("tidak ada di Master Data");
});

// ── Budget ──
const COA = [{ id: "c4", code: "4001", name: "Penjualan Makanan", type: "revenue", is_postable: true },
  { id: "c5", code: "5410", name: "Beban Gaji", type: "expense", is_postable: true },
  { id: "c1", code: "1101", name: "Kas Gaji", type: "asset", is_postable: true },
  { id: "c0", code: "5400", name: "Marketing & SDM", type: "expense", is_postable: false }];

test("Buat Budget: pencarian akun menampilkan hasil, total dipisah pendapatan/biaya/laba, toko wajib", async () => {
  routes = { "/master/chart-of-accounts": COA, "/budget/budgets": { items: [] } };
  render(<BudgetManagement />);
  fireEvent.click(screen.getByTestId("create-budget-btn"));
  set("coa-search-input", "gaji");
  fireEvent.click(await screen.findByTestId("coa-result-5410"));
  expect(screen.queryByTestId("coa-result-1101")).toBeNull();
  set("coa-search-input", "penjualan");
  expect(await screen.findByTestId("coa-result-4001")).toBeInTheDocument();
  expect(screen.queryByTestId("coa-result-5400")).toBeNull();               // akun header tidak bisa dianggarkan
  fireEvent.click(screen.getByTestId("coa-result-4001"));
  set("line-amount-0", "60");
  set("line-amount-1", "300");
  const dialog = screen.getByTestId("budget-form-dialog");
  expect(within(dialog).getAllByText("Laba")[0].closest("tr")).toHaveTextContent("Rp 240");
  fireEvent.click(screen.getByTestId("confirm-save-budget"));
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToastError).toHaveBeenCalledWith("Pilih toko untuk budget ini");
  set("budget-outlet-select", "o-2");
  fireEvent.click(screen.getByTestId("confirm-save-budget"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ outlet_id: "o-2", lines: [
    { coa_id: "c5", category: "", amount: 60 }, { coa_id: "c4", category: "REV", amount: 300 }] });
});

test("Buat Budget: pencarian tanpa hasil memberi tahu, bukan diam", async () => {
  routes = { "/budget/budgets": { items: [] } };
  render(<BudgetManagement />);
  fireEvent.click(screen.getByTestId("create-budget-btn"));
  set("coa-search-input", "zzz");
  expect(await screen.findByTestId("coa-search-empty")).toHaveTextContent("zzz");
});

const SUM = { revenue: { budget: 300, actual: 280, variance: -20, flag: "warn" }, expense: { budget: 65, actual: 66, variance: 1, flag: "warn" },
  net: { budget: 235, actual: 214, variance: -21, flag: "warn" } };
test("Budget vs Actual: pendapatan, biaya, laba tampil terpisah (total & per toko)", async () => {
  routes = { "/budget/vs-actual-multi-outlet": { outlets: [
    { outlet_id: "o-1", outlet_name: "Toko Satu", has_budget: true, summary: SUM },
    { outlet_id: "o-2", outlet_name: "Toko Dua", has_budget: false, summary: SUM }] },
    "/budget/vs-actual": { summary: SUM, category_rollup: [{ category: "REV", name: "Revenue", ...SUM.revenue }], coa_level: [], has_budget: true } };
  render(<BudgetVsActual />);
  expect(await screen.findByTestId("bva-total-revenue")).toHaveTextContent("Rp 280");
  expect(screen.getByTestId("bva-total-expense")).toHaveTextContent("Rp 66");
  expect(screen.getByTestId("bva-total-net")).toHaveTextContent("Rp 214");
  fireEvent.mouseDown(screen.getByTestId("bva-view-outlet"), { button: 0 });
  const table = await screen.findByTestId("bva-per-store");
  expect(within(table).getAllByText("Laba bersih (Actual)").length).toBeGreaterThan(0);
  expect(within(table).getAllByText("Belum ada budget").length).toBeGreaterThan(0);
});
