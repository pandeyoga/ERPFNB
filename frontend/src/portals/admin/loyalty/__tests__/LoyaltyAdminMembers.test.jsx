/** Member loyalty (admin): identitas & status aktif hanya untuk pemegang `admin.loyalty.edit_identity` (SEC-5),
 * nonaktif lewat konfirmasi, penyesuaian poin beralasan dan dibatasi (SEC-7). */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import LoyaltyAdminCustomerDetail from "../LoyaltyAdminCustomerDetail";
import LoyaltyAdminCustomers from "../LoyaltyAdminCustomers";

const mockApi = { get: jest.fn(), post: jest.fn(), put: jest.fn() };
let mockPerms = [];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), put: (...a) => mockApi.put(...a) },
  unwrapError: (e) => e.message,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  Navigate: () => null,
  useNavigate: () => jest.fn(),
  useParams: () => ({ customerId: "m1" }),
}), { virtual: true });

const STORE_MANAGER = ["admin.loyalty.read", "admin.loyalty.manage_customers"];
const member = {
  id: "m1", full_name: "Budi Contoh", email: "budi@contoh.com", phone: "+6281234567890", loyalty_tier: "bronze",
  total_points: 50, lifetime_points: 50, is_active: true, created_at: "2026-12-01T03:00:00Z", date_of_birth: "", gender: "",
};

beforeEach(() => {
  Object.values(mockApi).forEach((f) => f.mockReset());
  mockApi.get.mockImplementation(async (url) => {
    if (url === "/admin/loyalty/customers") return { data: { items: [member], total: 1 } };
    if (url === "/admin/loyalty/customers/m1") {
      return { data: { customer: member, transaction_count: 0, redemption_count: 0, is_active: true, consents: {} } };
    }
    return { data: [] };
  });
  mockApi.post.mockResolvedValue({ data: {} });
  mockApi.put.mockResolvedValue({ data: {} });
  toast.error.mockReset();
});

test("tanpa izin identitas: tombol nonaktifkan tersembunyi, daftar tetap terlihat", async () => {
  mockPerms = STORE_MANAGER;
  render(<LoyaltyAdminCustomers />);
  expect((await screen.findAllByTestId("view-customer-m1")).length).toBeGreaterThan(0);
  expect(screen.queryAllByTestId("toggle-active-m1")).toHaveLength(0);
});

test("nonaktifkan member hanya sesudah dikonfirmasi", async () => {
  mockPerms = [...STORE_MANAGER, "admin.loyalty.edit_identity"];
  render(<><LoyaltyAdminCustomers /><ConfirmDialogHost /></>);
  const toggle = async () => fireEvent.click((await screen.findAllByTestId("toggle-active-m1"))[0]);
  await toggle();
  fireEvent.click(await screen.findByTestId("disable-member-cancel"));
  await waitFor(() => expect(screen.queryByTestId("disable-member")).toBeNull());
  expect(mockApi.post).not.toHaveBeenCalled();
  await toggle();
  fireEvent.click(await screen.findByTestId("disable-member-confirm"));
  await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith("/admin/loyalty/customers/m1/disable"));
});

test("detail tanpa izin identitas: nama & HP terkunci dan tidak ikut dikirim, poin tidak bisa disesuaikan", async () => {
  mockPerms = STORE_MANAGER;
  render(<LoyaltyAdminCustomerDetail />);
  expect(await screen.findByTestId("profile-full-name")).toBeDisabled();
  expect(screen.getByTestId("profile-phone")).toBeDisabled();
  expect(screen.getByTestId("profile-identity-locked")).toBeInTheDocument();
  expect(screen.queryByTestId("open-adjust-points")).toBeNull();
  fireEvent.change(screen.getByTestId("profile-dob"), { target: { value: "1990-05-01" } });
  fireEvent.click(screen.getByTestId("save-customer-profile"));
  await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/admin/loyalty/customers/m1",
    { date_of_birth: "1990-05-01", gender: "" }));
});

test("penyesuaian poin: alasan wajib dan jumlah dibatasi sebelum dikirim", async () => {
  mockPerms = ["*"];
  render(<LoyaltyAdminCustomerDetail />);
  expect(await screen.findByTestId("profile-full-name")).toBeEnabled();
  fireEvent.click(screen.getByTestId("open-adjust-points"));
  const amount = await screen.findByTestId("adjust-points-amount");
  const submit = () => fireEvent.click(screen.getByTestId("submit-adjust-points"));
  submit();
  expect(toast.error).toHaveBeenLastCalledWith(expect.stringMatching(/Alasan wajib/));
  fireEvent.change(screen.getByTestId("adjust-points-description"), { target: { value: "Salah input kasir" } });
  for (const bad of ["10001", "0", "1.5"]) {
    fireEvent.change(amount, { target: { value: bad } });
    submit();
    expect(toast.error).toHaveBeenLastCalledWith(expect.stringMatching(/1 sampai 10\.000/));
  }
  expect(mockApi.post).not.toHaveBeenCalled();
  fireEvent.change(amount, { target: { value: "10000" } });
  submit();
  await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith("/admin/loyalty/customers/m1/adjust-points",
    { points: 10000, description: "Salah input kasir" }));
});

test("nomor dibetulkan: hasil kirim tautan sandi ke nomor baru diberitahukan", async () => {
  mockPerms = ["*"];
  toast.success.mockReset();
  mockApi.put.mockResolvedValue({ data: { ...member, password_link: { status: "failed", message: "Tautan sandi gagal dikirim." } } });
  render(<LoyaltyAdminCustomerDetail />);
  fireEvent.change(await screen.findByTestId("profile-phone"), { target: { value: "0813 9876 5432" } });
  fireEvent.click(screen.getByTestId("save-customer-profile"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Tautan sandi gagal dikirim."));
  mockApi.put.mockResolvedValue({ data: { ...member, password_link: { status: "sent", message: "Tautan dikirim." } } });
  fireEvent.click(screen.getByTestId("save-customer-profile"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Tautan dikirim."));
});
