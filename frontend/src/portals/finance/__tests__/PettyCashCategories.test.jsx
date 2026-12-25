/** M-240: keuangan mengatur kategori kas kecil → akun beban di layar Pemetaan Akun, disimpan lewat bar simpan yang sama. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import GLMapping from "../GLMapping";
import { categoryPayload } from "../PettyCashCategories";

const mockPut = jest.fn();
let mockPerms = [];
const KATEGORI = [
  { id: "bahan", name: "Bahan", gl_account_id: "c-5101", active: true, coa_code: "5101", coa_name: "HPP Makanan", problem: null },
  { id: "atk", name: "ATK", gl_account_id: "c-hilang", active: true, coa_code: null, coa_name: null, problem: "Akun tidak ditemukan" },
];
const COA = [{ id: "c-5101", code: "5101", name: "HPP Makanan", type: "expense" }, { id: "c-5303", code: "5303", name: "Transport", type: "expense" },
  { id: "c-1101", code: "1101", name: "Kas", type: "asset" }];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: () => Promise.resolve({ data: { data: {
      groups: ["Penjualan"], rows: [], summary: { ok: 0, total: 0, missing_required: 0, invalid: 0 }, petty_cash_categories: KATEGORI } } }),
    put: (...a) => mockPut(...a),
  },
  unwrap: (r) => r.data.data,
  errMsg: (e) => String(e),
  fetchAll: () => Promise.resolve({ data: { data: COA } }),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("@/lib/portalGate", () => ({ permitted: (u, p) => u.permissions.includes(p) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Navigate: () => null, Link: ({ children }) => <a href="#x">{children}</a> }), { virtual: true });
jest.mock("@/components/shared/ScopeControls", () => ({ GroupLevelBadge: () => null }));
jest.mock("@/components/shared/UnsavedChanges", () => ({ FormActionBar: ({ children }) => <div>{children}</div> }));
const { toast } = require("sonner");

beforeEach(() => { mockPut.mockReset().mockResolvedValue({ data: { data: KATEGORI } }); mockPerms = ["finance.coa.manage"]; toast.error.mockClear(); });

const buka = async () => { render(<GLMapping />); await screen.findByTestId("pccat-card"); };
const pertama = (id) => screen.getAllByTestId(id)[0];       // DataTable menggambar tabel & kartu HP

test("ubah nama → hanya kategori itu yang dikirim", async () => {
  await buka();
  fireEvent.change(pertama("pccat-name-bahan"), { target: { value: "Bahan dapur" } });
  await act(async () => { fireEvent.click(screen.getByTestId("glmap-save")); });
  await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
  expect(mockPut).toHaveBeenCalledWith("/finance/gl-mapping/petty-cash-categories",
    { categories: [{ id: "bahan", name: "Bahan dapur", gl_account_id: "c-5101", active: true }] });
});

test("kategori baru tanpa nama atau akun tidak terkirim", async () => {
  await buka();
  fireEvent.click(screen.getByTestId("pccat-add"));
  await act(async () => { fireEvent.click(screen.getByTestId("glmap-save")); });
  expect(toast.error).toHaveBeenCalledWith("Nama kategori kas kecil wajib diisi");
  expect(mockPut).not.toHaveBeenCalled();
  expect(categoryPayload(KATEGORI, { "new-1": { name: "Gas", gl_account_id: "", active: true } }).error).toMatch(/akun beban/);
  expect(categoryPayload(KATEGORI, { "new-1": { name: " Gas ", gl_account_id: "c-5303", active: true } }).categories)
    .toEqual([{ name: "Gas", gl_account_id: "c-5303", active: true }]);
});

test("dikembalikan seperti semula → tidak ada yang perlu disimpan", async () => {
  await buka();
  fireEvent.click(pertama("pccat-active-bahan"));
  expect(screen.getByTestId("glmap-save")).toBeEnabled();
  fireEvent.click(pertama("pccat-active-bahan"));
  expect(screen.getByTestId("glmap-save")).toBeDisabled();
});

test("akun bermasalah disebut; tanpa izin mengatur hanya bisa melihat", async () => {
  mockPerms = [];
  await buka();
  expect(screen.getAllByText(/Akun tidak ditemukan\. Staf belum bisa memilihnya/).length).toBeGreaterThan(0);
  expect(screen.getByTestId("glmap-kpi-invalid")).toHaveTextContent("1");
  expect(screen.getByTestId("glmap-kpi-invalid")).toHaveTextContent("Termasuk 1 kategori kas kecil");
  expect(screen.queryByTestId("pccat-add")).toBeNull();
  expect(screen.queryByTestId("pccat-name-bahan")).toBeNull();
});
