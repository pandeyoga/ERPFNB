/** Toko penanggung biaya di Payment & Voucher (UAT M-018): wajib dipilih sadar, "Pusat" dikirim null, hutang ikut dokumennya. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import PaymentForm from "../PaymentForm";
import CashVouchers from "../CashVouchers";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null, errMsg: (e, f) => f, fetchAll: (url) => mockGet(url) }));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useLocation: () => ({ pathname: "/", search: "" }), Link: () => null }),
  { virtual: true });
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ outletId: "", isFullAccess: true, allOutlets: [],
  scopedOutlets: [{ id: "o1", name: "Toko Satu" }, { id: "o2", name: "Toko Kemang" }] }) }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1", permissions: ["*"] } }) }));
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("@/pages/MyRequests", () => ({ categoryLabel: (c) => c }));
const mockError = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a) => mockError(...a), success: jest.fn() } }));
// Select Radix tidak bisa dibuka di jsdom → elemen select asli (testId di trigger)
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
const set = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const GR = { gr_id: "g1", doc_no: "GR-1", vendor_id: "v1", vendor_name: "CV Bangun", outstanding: 500000, receive_date: "2026-12-01",
  outlet_id: "o2", outlet_name: "Toko Kemang" };

beforeEach(() => {
  jest.clearAllMocks();
  mockPost.mockImplementation(() => ok({ id: "x1", doc_no: "X-1" }));
  mockGet.mockImplementation((url) => {
    if (url.startsWith("/master/vendors")) {
      return ok([{ id: "v1", name: "CV Bangun", bank_name: "BCA", bank_account_no: "527001", bank_account_name: "Budi" }, { id: "v2", name: "UD Baru" }]);
    }
    if (url.includes("chart-of-accounts") || url.includes("coa")) {
      return ok([{ id: "c1", code: "5304", name: "Perbaikan", type: "expense", is_postable: true, active: true }]);
    }
    if (url.startsWith("/master/bank-accounts")) return ok([{ id: "b1", bank: "BCA", account_number: "1", name: "Ops" }]);
    if (url.endsWith("/unpaid-grs")) return ok([GR]);
    if (url.includes("/cash-bank/accounts")) return ok([{ id: "k1", name: "Kas Toko Satu", type: "cash", outlet_id: "o1", active: true, gl_account_id: "c9" }]);
    if (url.includes("/settings")) return ok({ approval_threshold: 5000000 });
    return ok([]);
  });
});

test("Payment: tanpa Toko ditolak; Pusat terkirim null", async () => {
  render(<PaymentForm />);
  await screen.findByTestId("payment-form-page");
  set("pay-vendor", "v1"); set("pay-amount", "12000000"); set("pay-bank", "b1"); set("pay-gldebit", "c1"); set("pay-desc", "Renovasi");
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  expect(mockError).toHaveBeenCalledWith(expect.stringContaining("Pilih Toko"));
  expect(mockPost).not.toHaveBeenCalled();
  set("pay-outlet", "pusat");
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1].outlet_id).toBeNull();
});

test("Payment dari GR: toko mengikuti penerimaan barang dan terkunci", async () => {
  render(<PaymentForm />);
  await screen.findByTestId("payment-form-page");
  set("pay-gr-select", "g1");
  expect(screen.getByTestId("pay-outlet")).toBeDisabled();
  expect(screen.getByTestId("pay-outlet")).toHaveValue("o2");
  expect(screen.getByText("Mengikuti toko di GR-1.")).toBeInTheDocument();
  set("pay-bank", "b1"); set("pay-gldebit", "c1");
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  // toko diambil server dari dokumennya: hutang toko yang sudah tutup tetap bisa dibayar
  expect(mockPost.mock.calls[0][1]).toMatchObject({ gr_id: "g1" });
  expect(mockPost.mock.calls[0][1].outlet_id).toBeUndefined();
});

test("Voucher: toko rekening kas terisi dulu, bisa diganti ke Pusat", async () => {
  render(<CashVouchers />);
  await waitFor(() => expect(screen.getByTestId("cb-voucher-new")).toBeEnabled());
  fireEvent.click(screen.getByTestId("cb-voucher-new"));
  expect(await screen.findByTestId("cb-voucher-outlet")).toHaveValue("o1");
  set("cb-voucher-outlet", "pusat");
  await screen.findByRole("option", { name: /5304/ });      // daftar akun termuat
  set("cb-voucher-line-coa-0", "c1");
  set("cb-voucher-line-amount-0", "6000000");
  fireEvent.click(screen.getByTestId("cb-voucher-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ outlet_id: null, account_id: "k1" });
});

test("Payment menampilkan rekening tujuan vendor (M-389)", async () => {
  render(<PaymentForm />);
  await screen.findByTestId("payment-form-page");
  set("pay-vendor", "v1");
  expect(screen.getByTestId("pay-vendor-bank")).toHaveTextContent("Rekening tujuan: BCA 527001 a.n. Budi");
  set("pay-vendor", "v2");
  expect(screen.getByTestId("pay-vendor-bank")).toHaveTextContent("belum diisi");
});
