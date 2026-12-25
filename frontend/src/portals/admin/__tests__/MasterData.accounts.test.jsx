/** Master Data — rekening bank wajib berakun buku besar (UAT M-390); vendor punya isian rekening (M-389). */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import MasterData from "../MasterData";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => {
  const api = { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), patch: (...a) => mockPatch(...a) };
  return { __esModule: true, default: api, unwrap: (r) => r?.data?.data ?? null, fetchAll: (url) => api.get(url) };
});
jest.mock("react-router-dom", () => ({
  Link: ({ children }) => <a href="/">{children}</a>, useParams: () => ({}), useNavigate: () => jest.fn(),
}), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u-saya", permissions: ["*"] } }) }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => ({ reloadMaster: jest.fn() }) }));
jest.mock("@/lib/portalGate", () => ({ permitted: () => true }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: jest.fn() }));
jest.mock("@/components/shared/SimpleSelect", () => ({
  __esModule: true,
  default: ({ value, onValueChange, options, testId, ariaLabel }) => require("react").createElement("select",
    { value, onChange: (e) => onValueChange(e.target.value), "data-testid": testId, "aria-label": ariaLabel },
    options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)),
}));
const mockToastError = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToastError(...a), success: jest.fn() } }));

const ok = (data) => Promise.resolve({ data: { success: true, data, meta: { total: data.length, per_page: 20 } } });
const COA = [
  { id: "kas", code: "1110", name: "Bank BCA", type: "asset", is_postable: true },
  { id: "beban", code: "5304", name: "Sewa", type: "expense", is_postable: true },
  { id: "jual", code: "4001", name: "Penjualan", type: "revenue", is_postable: true },
  { id: "hutang", code: "2101", name: "Hutang Dagang", type: "liability", is_postable: true },
];

const show = (entity, rows = []) => {
  mockGet.mockImplementation((url) => ok(url === `/master/${entity}` ? rows : url === "/master/chart-of-accounts" ? COA : []));
  render(<QueryClientProvider client={new QueryClient()}><MasterData entity={entity} hideEntityTabs /></QueryClientProvider>);
};
const set = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

beforeEach(() => { jest.clearAllMocks(); mockPost.mockResolvedValue({}); mockPatch.mockResolvedValue({}); });

test("Bank accounts: akun buku besar wajib, hanya akun aset yang ditawarkan", async () => {
  show("bank-accounts");
  fireEvent.click(screen.getByTestId("master-new"));
  set("master-field-code", "B2"); set("master-field-name", "Bank Kedua"); set("master-field-bank", "MANDIRI");
  set("master-field-account_number", "777");
  fireEvent.click(screen.getByTestId("master-form-save"));
  expect(mockToastError).toHaveBeenCalledWith(expect.stringContaining("Akun GL"));
  expect(mockPost).not.toHaveBeenCalled();
  const gl = screen.getByTestId("master-field-gl_account_id-select");
  await waitFor(() => expect(gl).toHaveTextContent("1110 · Bank BCA"));
  expect(gl).not.toHaveTextContent("Sewa");
  set("master-field-gl_account_id-select", "kas");
  fireEvent.click(screen.getByTestId("master-form-save"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/master/bank-accounts", expect.objectContaining({ gl_account_id: "kas" })));
});

test("Bank accounts: rekening lama tanpa akun tetap bisa dinonaktifkan", async () => {
  show("bank-accounts", [{ id: "x", code: "OLD", name: "Lama", bank: "BCA", account_number: "1", active: true }]);
  fireEvent.click((await screen.findAllByTestId(/^master-edit/))[0]);
  fireEvent.click(screen.getByTestId("master-form-save"));
  expect(mockPatch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("master-field-active"));
  fireEvent.click(screen.getByTestId("master-form-save"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/master/bank-accounts/x", expect.objectContaining({ active: false })));
});

test("Categories: akun pendapatan dan hutang tidak ditawarkan untuk kategori belanja (GKM-15)", async () => {
  show("categories", [{ id: "k", code: "ALAT", name: "Alat", type: "item", active: true }]);
  fireEvent.click((await screen.findAllByTestId("master-edit-k"))[0]);
  const gl = screen.getByTestId("master-field-gl_account_id-select");
  await waitFor(() => expect(gl).toHaveTextContent("5304 · Sewa"));
  expect(gl).toHaveTextContent("1110 · Bank BCA");
  expect(gl).not.toHaveTextContent(/4001|2101/);
});

test("Vendors: rekening bank bisa dilihat dan diubah", async () => {
  show("vendors", [{ id: "v", code: "V1", name: "CV Tani", bank_name: "BCA", bank_account_no: "527001", active: true }]);
  fireEvent.click((await screen.findAllByTestId("master-edit-v"))[0]);
  expect(screen.getByTestId("master-field-bank_name")).toHaveValue("BCA");
  expect(screen.getByTestId("master-field-bank_account_no")).toHaveValue("527001");
  set("master-field-bank_account_name", "CV Tani Makmur");
  fireEvent.click(screen.getByTestId("master-form-save"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/master/vendors/v",
    expect.objectContaining({ bank_account_no: "527001", bank_account_name: "CV Tani Makmur" })));
});

test("Karyawan: gaji, rekening, dan akun login milik sendiri terkunci dan tidak bisa dihapus; milik orang lain bisa", async () => {
  show("employees", [
    { id: "a", code: "E1", full_name: "Saya", bank_account_no: "111", account_summary: { user_id: "u-saya", via: "akun", active: true } },
    { id: "b", code: "E2", full_name: "Lain", bank_account_no: "222", account_summary: { user_id: "u-lain", via: "akun", active: true } },
  ]);
  fireEvent.click((await screen.findAllByTestId("master-edit-a"))[0]);
  ["bank_account_no", "npwp", "join_date", "end_date"].forEach((k) => expect(screen.getByTestId(`master-field-${k}`)).toBeDisabled());
  expect(screen.getByTestId("master-field-phone")).toBeEnabled();
  expect(screen.getByTestId("master-dialog")).toHaveTextContent("diubah manajer HR lain atau admin");
  expect(screen.queryByTestId("master-delete-a")).toBeNull();
  fireEvent.click(screen.getByTestId("master-form-cancel"));
  fireEvent.click(screen.getAllByTestId("master-edit-b")[0]);
  expect(screen.getByTestId("master-field-bank_account_no")).toBeEnabled();
  expect(screen.getAllByTestId("master-delete-b").length).toBeGreaterThan(0);
});
