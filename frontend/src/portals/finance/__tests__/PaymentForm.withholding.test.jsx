/** PPh di form Payment & template: daftar jenis/tarif gagal atau belum dimuat → galat terlihat dan tidak bisa disimpan
 * (dulu tersimpan "ber-PPh 23" dengan tarif 0% dan vendor dibayar penuh). */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import PaymentForm from "../PaymentForm";
import PaymentRunTemplateDetail from "../PaymentRunTemplateDetail";
import { arOutstanding } from "../ARInvoiceList/outstanding";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), patch: (...a) => mockPatch(...a) },
  unwrap: (res) => res?.data?.data ?? null,
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useParams: () => ({ id: "t1" }), useLocation: () => ({ pathname: "/", search: "" }),
}), { virtual: true });
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true,
  default: () => ({ scopedOutlets: [{ id: "o1", name: "Toko Satu" }], allOutlets: [], outletId: "", isFullAccess: true }) }));
const mockToastError = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToastError(...a), success: jest.fn() } }));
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

const T = (code, rate_pct) => ({ code, label: `Label ${code}`, rate_pct, catatan: "" });
const TYPES = { pph23_service_types: [T("jasa", 2), T("sewa", 2)], pph42_service_types: [T("konstruksi_sbu_kecil", 1.75)] };
const TYPES_2021 = { pph23_service_types: [T("jasa", 2)], pph42_service_types: [T("konstruksi_kecil", 2)] };
const ok = (data) => Promise.resolve({ data: { success: true, data } });

let taxTypes;      // (url) => Promise
beforeEach(() => {
  jest.clearAllMocks();
  taxTypes = () => ok(TYPES);
  mockPost.mockImplementation(() => ok({ id: "pay-1", doc_no: "PAY-1" }));
  mockGet.mockImplementation((url) => {
    if (url.startsWith("/tax/types")) return taxTypes(url);
    if (url.startsWith("/master/vendors")) return ok([{ id: "v1", name: "CV Bangun" }]);
    if (url.startsWith("/master/chart-of-accounts")) return ok([{ id: "c1", code: "5304", name: "Sewa", type: "expense", is_postable: true, active: true }]);
    if (url.startsWith("/master/bank-accounts")) return ok([{ id: "b1", bank: "BCA", account_number: "1", name: "Ops" }]);
    return ok([]);
  });
});

const set = (testId, value) => fireEvent.change(screen.getByTestId(testId), { target: { value } });

async function openForm() {
  render(<PaymentForm />);
  await screen.findByTestId("payment-form-page");
  set("pay-vendor", "v1"); set("pay-amount", "10000000"); set("pay-bank", "b1"); set("pay-gldebit", "c1"); set("pay-desc", "Renovasi"); set("pay-outlet", "o1");
  fireEvent.click(screen.getByTestId("pay-wh-toggle"));
}

test("daftar jenis gagal dimuat: galat terlihat, ber-PPh tidak bisa disimpan; muat lagi → tersimpan dengan tarif benar", async () => {
  taxTypes = () => Promise.reject(new Error("500"));
  await openForm();
  expect(await screen.findByTestId("pay-wh-notice")).toHaveTextContent("gagal dimuat");
  expect(screen.getByTestId("pay-save-draft")).toBeEnabled();            // Payment tanpa PPh tidak tertahan
  set("pay-wh-type", "pph23");
  expect(screen.getByTestId("pay-save-draft")).toBeDisabled();
  expect(screen.getByTestId("pay-save-submit")).toBeDisabled();
  expect(screen.getByTestId("pay-wh-notice")).toHaveAttribute("role", "alert");
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  expect(mockPost).not.toHaveBeenCalled();

  taxTypes = () => ok(TYPES);
  fireEvent.click(screen.getByTestId("pay-wh-notice-reload"));
  await waitFor(() => expect(screen.getByTestId("pay-wh-notice")).toHaveTextContent("Pilih Jenis Transaksi"));
  expect(screen.getByTestId("pay-save-draft")).toBeDisabled();           // jenis tidak ditebakkan
  set("pay-wh-subtype", "jasa");
  expect(screen.queryByTestId("pay-wh-notice")).toBeNull();
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ wh_type: "pph23", wh_subtype: "jasa", wh_rate: 2, wh_amount: 200000 });
});

test("simpan tertahan selama daftar masih dimuat", async () => {
  let release;
  taxTypes = () => new Promise((res) => { release = res; });
  await openForm();
  set("pay-wh-type", "pph23");
  expect(screen.getByTestId("pay-wh-notice")).toHaveTextContent("Memuat jenis");
  expect(screen.getByTestId("pay-save-submit")).toBeDisabled();
  await act(async () => { release({ data: { success: true, data: TYPES } }); });
  set("pay-wh-subtype", "sewa");
  expect(screen.getByTestId("pay-save-submit")).toBeEnabled();
});

test("tanggal digeser sehingga jenis tidak berlaku lagi: harus pilih ulang, tidak terkirim dengan kode/tarif lama", async () => {
  taxTypes = (url) => ok(url.includes("2021") ? TYPES_2021 : TYPES);
  await openForm();
  await waitFor(() => { set("pay-wh-type", "pph42"); expect(screen.getByTestId("pay-wh-subtype")).toHaveValue("konstruksi_sbu_kecil"); });
  expect(screen.getByTestId("pay-save-draft")).toBeEnabled();
  set("pay-date", "2021-06-01");
  await waitFor(() => expect(screen.getByTestId("pay-wh-notice")).toHaveTextContent("Pilih Jenis Transaksi"));
  expect(screen.getByTestId("pay-save-draft")).toBeDisabled();
  set("pay-wh-subtype", "konstruksi_kecil");
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ wh_subtype: "konstruksi_kecil", wh_rate: 2, request_date: "2021-06-01" });
});

test("PPh yang dipilih untuk vendor tidak ikut terkirim setelah payee diganti", async () => {
  await openForm();
  await waitFor(() => { set("pay-wh-type", "pph23"); expect(screen.getByTestId("pay-wh-subtype")).toHaveValue("jasa"); });
  set("pay-payee-type", "other");
  set("pay-payee-text", "PLN");
  fireEvent.click(screen.getByTestId("pay-save-draft"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).not.toHaveProperty("wh_type");
});

test("template berkode lama: peringatan tampil; item diperbaiki dengan memilih jenis baru, tarif ikut", async () => {
  const item = { id: "i1", payee_type: "vendor", payee_id: "v1", payee_name: "CV Bangun", amount: 1000000, description: "Tukang",
    gl_debit_id: "c1", wh_type: "pph42", wh_subtype: "konstruksi_kecil", wh_rate: 2 };
  const tmpl = { id: "t1", name: "Renovasi", schedule_day: 5, items: [item], item_count: 1,
    wh_warnings: [{ item_id: "i1", item_no: 1, description: "Tukang", message: "gunakan 'konstruksi_sbu_kecil'" }] };
  const base = mockGet.getMockImplementation();
  mockGet.mockImplementation((url) => (url.includes("payment-run-templates") ? ok(tmpl) : base(url)));
  mockPatch.mockImplementation((_u, body) => ok({ ...tmpl, ...body, wh_warnings: [] }));
  render(<PaymentRunTemplateDetail />);
  expect(await screen.findByTestId("tmpl-wh-warnings")).toHaveTextContent("Item 1 (Tukang): gunakan 'konstruksi_sbu_kecil'");

  fireEvent.click(within(screen.getByTestId("tmpl-item-row-i1")).getByTestId("tmpl-edit-item-i1"));
  expect(await screen.findByTestId("item-form-wh-subtype-old")).toHaveTextContent("konstruksi_kecil");
  expect(screen.getByTestId("item-form-save")).toBeDisabled();
  set("item-form-wh-subtype", "konstruksi_sbu_kecil");
  expect(screen.getByTestId("item-form-wh-rate")).toHaveValue("1,75");
  set("item-form-outlet", "o1");                                         // item lama belum bertoko → ditanyakan (M-018)
  fireEvent.click(screen.getByTestId("item-form-save"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledTimes(1));
  expect(mockPatch.mock.calls[0][1].items[0]).toMatchObject({ id: "i1", outlet_id: "o1", wh_subtype: "konstruksi_sbu_kecil", wh_rate: 1.75 });
  await waitFor(() => expect(screen.queryByTestId("tmpl-wh-warnings")).toBeNull());
});

test("KPI Outstanding AR tidak menghitung draft & batal", () => {
  expect(arOutstanding([{ status: "sent", outstanding: 100 }, { status: "overdue", outstanding: 50 },
    { status: "draft", outstanding: 999 }, { status: "cancelled", outstanding: 999 }, { status: "partial" }])).toBe(150);
});
