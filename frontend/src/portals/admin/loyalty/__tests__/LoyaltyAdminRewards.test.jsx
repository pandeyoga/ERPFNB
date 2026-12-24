/** Reward: poin minimal 1 dicek sebelum dikirim, reward lama yang poinnya salah ditandai, tombol ubah hanya untuk
 * pemegang `admin.loyalty.manage_rewards` (SEC-6). */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import LoyaltyAdminRewards from "../LoyaltyAdminRewards";

const mockApi = { get: jest.fn(), put: jest.fn() };
let mockPerms = ["*"];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockApi.get(...a), put: (...a) => mockApi.put(...a) },
  unwrapError: (e) => e.message,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Navigate: () => null, useNavigate: () => jest.fn() }), { virtual: true });

const reward = (id, points_required) => ({
  id, name: `Reward ${id}`, description: "Uji", points_required, category: "voucher", stock: null, is_active: true,
  discount_type: "item", discount_value: null, benefit_label: "Gratis barang atau menu",
});

beforeEach(() => {
  mockApi.get.mockReset().mockResolvedValue({ data: [reward("lama", -50), reward("baik", 100)] });
  mockApi.put.mockReset().mockResolvedValue({ data: {} });
  toast.error.mockReset();
});

test("reward lama berpoin di bawah 1 ditandai dan hanya bisa disimpan sesudah diperbaiki", async () => {
  mockPerms = ["*"];
  render(<LoyaltyAdminRewards />);
  expect(await screen.findByTestId("reward-invalid-points-lama")).toBeInTheDocument();
  expect(screen.queryByTestId("reward-invalid-points-baik")).toBeNull();
  fireEvent.click(screen.getByTestId("edit-reward-lama"));
  const points = await screen.findByTestId("reward-form-points");
  for (const bad of ["-50", "0", "", "1.5"]) {
    fireEvent.change(points, { target: { value: bad } });
    fireEvent.click(screen.getByTestId("save-reward"));
    expect(toast.error).toHaveBeenLastCalledWith(expect.stringMatching(/minimal 1/));
  }
  expect(mockApi.put).not.toHaveBeenCalled();
  fireEvent.change(points, { target: { value: "50" } });
  fireEvent.click(screen.getByTestId("save-reward"));
  await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/admin/loyalty/rewards/lama",
    expect.objectContaining({ points_required: 50 })));
});

test("voucher lama tanpa isi ditandai dan harus diisi saat disunting; stok & masa berlaku kosong dikirim null", async () => {
  mockPerms = ["*"];
  mockApi.get.mockResolvedValue({ data: [
    { ...reward("kosong", 100), discount_type: null, benefit_label: "Nilai potongan belum diatur" },
    { ...reward("persen", 100), discount_type: "percentage", discount_value: 20, benefit_label: "Potongan 20%", stock: 5 },
  ] });
  render(<LoyaltyAdminRewards />);
  expect(await screen.findByTestId("reward-unset-benefit-kosong")).toBeInTheDocument();
  expect(screen.queryByTestId("reward-unset-benefit-persen")).toBeNull();
  expect(screen.getByText("Potongan 20%")).toBeInTheDocument();

  fireEvent.click(screen.getByTestId("edit-reward-kosong"));
  fireEvent.click(await screen.findByTestId("save-reward"));
  expect(toast.error).toHaveBeenLastCalledWith(expect.stringMatching(/Isi Voucher/));
  expect(mockApi.put).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Batal" }));

  fireEvent.click(screen.getByTestId("edit-reward-persen"));
  const value = await screen.findByLabelText("Nilai Potongan (%) *");
  fireEvent.change(value, { target: { value: "120" } });
  fireEvent.click(screen.getByTestId("save-reward"));
  expect(mockApi.put).not.toHaveBeenCalled();
  fireEvent.change(value, { target: { value: "25" } });
  fireEvent.change(screen.getByTestId("reward-form-stock"), { target: { value: "" } });
  fireEvent.click(screen.getByTestId("save-reward"));
  await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/admin/loyalty/rewards/persen", expect.objectContaining({
    discount_type: "percentage", discount_value: 25, stock: null, validity_days: null })));
});

test("tanpa izin kelola reward: hanya melihat", async () => {
  mockPerms = ["admin.loyalty.read"];
  render(<LoyaltyAdminRewards />);
  expect(await screen.findByTestId("reward-card-baik")).toBeInTheDocument();
  for (const id of ["rewards-new", "edit-reward-baik", "toggle-reward-baik"]) expect(screen.queryByTestId(id)).toBeNull();
});
