/** Data induk karyawan & toko: tautan akun login (M-339), karyawan berkasbon (M-341), brand toko (M-387). */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import MasterData from "../MasterData";
import UserDialog from "../UsersAdmin/UserDialog";

const mockPatch = jest.fn();
const mockPost = jest.fn();
const mockConfirm = jest.fn();
const mockReload = jest.fn();
const EMP = { id: "e1", code: "E1", full_name: "Budi", outlet_id: "o1", status: "active", nik: "3171****", account_summary: null };
const mockRows = {
  "/master/employees": [EMP, { ...EMP, id: "e2", code: "E2", full_name: "Sari", user_id: "u2",
    account_summary: { user_id: "u2", email: "sari@contoh.com", active: true, via: "akun" } }],
  "/master/outlets": [{ id: "o1", code: "T1", name: "Toko Satu", brand_id: "b1", active: true },
    { id: "o9", code: "T9", name: "Toko Baru", active: true }],
  "/master/chart-of-accounts": [{ id: "c1", code: "5301", name: "Beban Umum", type: "expense", normal_balance: "Dr", active: true, is_postable: true }],
  "/master/brands": [{ id: "b1", code: "B1", name: "Brand Satu", active: true }],
  "/hr/employee-accounts": [{ id: "u1", name: "Budi", email: "budi@contoh.com", employee: null },
    { id: "u2", name: "Sari", email: "sari@contoh.com", employee: { id: "e2", code: "E2", full_name: "Sari" } }],
};
const MockSelect = "select";   // tiruan Radix Select
jest.mock("@/lib/api", () => {
  const res = (url) => Promise.resolve({ data: { data: mockRows[url] || [], meta: { total: 2, per_page: 20 } } });
  return {
    __esModule: true,
    default: { get: (u) => res(u), patch: (...a) => mockPatch(...a), post: (...a) => mockPost(...a), delete: jest.fn() },
    fetchAll: (u) => res(u), unwrap: (r) => r.data.data,
  };
});
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: ["*"] } }) }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => ({ reloadMaster: mockReload }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>, useParams: () => ({}), useNavigate: () => () => {},
}), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: (...a) => mockConfirm(...a) }));
jest.mock("@/components/shared/SimpleSelect", () => ({
  __esModule: true,
  default: ({ value, onValueChange, options, testId, "data-testid": t }) => (
    <MockSelect value={value} onChange={(e) => onValueChange(e.target.value)} data-testid={testId || t}>
      {options.map((o) => <option key={o.value} value={o.value} disabled={o.disabled}>{o.label}</option>)}
    </MockSelect>
  ),
}));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const buka = async (entity, rowId) => {
  render(<QueryClientProvider client={new QueryClient()}><MasterData entity={entity} /></QueryClientProvider>);
  if (rowId) fireEvent.click((await screen.findAllByTestId(`master-edit-${rowId}`))[0]);
};
const simpan = () => act(async () => { fireEvent.click(screen.getByTestId("master-form-save")); });
beforeEach(() => { [mockPatch, mockPost, mockConfirm, mockReload].forEach((m) => m.mockReset()); mockPatch.mockResolvedValue({}); });

test("HR menautkan akun yang bebas; akun milik karyawan lain tidak bisa dipilih; hanya field berubah yang dikirim", async () => {
  await buka("employees", "e1");
  expect(screen.getAllByText("Belum tertaut").length).toBeGreaterThan(0);
  expect(screen.getAllByText("sari@contoh.com").length).toBeGreaterThan(0);
  const sel = screen.getByTestId("master-field-user_id");
  await within(sel).findByText("Budi · budi@contoh.com");
  expect(within(sel).getByText(/Sari · sari@contoh.com — dipakai E2 Sari/)).toBeDisabled();
  fireEvent.change(sel, { target: { value: "u1" } });
  await simpan();
  expect(mockPatch).toHaveBeenCalledWith("/master/employees/e1", { user_id: "u1" });
});

test("karyawan berkasbon: 409 → konfirmasi berisi sisa kasbon, baru dikirim ulang dengan tanda sadar", async () => {
  const err = { response: { data: { errors: [{ code: "EMPLOYEE_HAS_ADVANCE", message: "sisa Rp1.500.000" }] } } };
  mockPatch.mockRejectedValueOnce(err).mockRejectedValueOnce(err);
  mockConfirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  await buka("employees", "e1");
  fireEvent.change(screen.getByTestId("master-field-status"), { target: { value: "terminated" } });
  await simpan();
  expect(mockConfirm.mock.calls[0][0].description).toContain("Rp1.500.000");
  expect(mockPatch).toHaveBeenCalledTimes(1);                                    // batal → tidak ada yang dikirim lagi
  await simpan();
  expect(mockPatch).toHaveBeenLastCalledWith("/master/employees/e1", { status: "terminated", confirm_open_advance: true });
});

test("akun yang masih dipakai: pemakainya disebut dulu, baru dinonaktifkan (M-240)", async () => {
  mockPatch.mockRejectedValueOnce({ response: { data: { errors: [{ code: "ACCOUNT_IN_USE", message: "dipakai: kategori kas kecil (ATK)" }] } } });
  mockConfirm.mockResolvedValueOnce(true);
  await buka("chart-of-accounts", "c1");
  fireEvent.click(screen.getByTestId("master-field-active"));
  await simpan();
  expect(mockConfirm.mock.calls[0][0]).toMatchObject({ title: "Akun masih dipakai", description: "dipakai: kategori kas kecil (ATK)" });
  expect(mockPatch).toHaveBeenLastCalledWith("/master/chart-of-accounts/c1", expect.objectContaining({ active: false, confirm_in_use: true }));
});

test("toko: tanpa brand ditandai, brand wajib dipilih, pemilih toko dimuat ulang sesudah simpan", async () => {
  await buka("outlets", "o9");
  expect(screen.getAllByText("Belum ada brand").length).toBeGreaterThan(0);
  expect((await screen.findAllByText("Brand Satu")).length).toBeGreaterThan(0);
  await simpan();
  expect(mockPatch).not.toHaveBeenCalled();
  fireEvent.change(await screen.findByTestId("master-field-brand_id-select"), { target: { value: "b1" } });
  await simpan();
  await waitFor(() => expect(mockReload).toHaveBeenCalled());
  expect(mockPatch.mock.calls[0][1]).toMatchObject({ brand_id: "b1" });
});

test("formulir pengguna: toko tanpa brand bisa dipilih; centang brand memilih semua tokonya", async () => {
  const outlets = [...mockRows["/master/outlets"], { id: "o2", name: "Toko Dua", brand_id: "b1" }];
  mockPost.mockResolvedValue({});
  render(<UserDialog editing={{}} roles={[]} outlets={outlets} brands={mockRows["/master/brands"]} onClose={() => {}} onSaved={() => {}} />);
  fireEvent.change(screen.getByTestId("user-form-password"), { target: { value: "x".repeat(10) } });
  fireEvent.click(screen.getByTestId("user-brand-outlets-b1"));
  fireEvent.click(screen.getByTestId("user-outlet-o9"));
  await act(async () => { fireEvent.click(screen.getByTestId("user-form-save")); });
  const body = mockPost.mock.calls[0][1];
  expect(body.outlet_ids.sort()).toEqual(["o1", "o2", "o9"]);
  expect(body.brand_ids).toEqual(["b1"]);
});
