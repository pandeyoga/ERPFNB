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

test("tanpa izin kelola reward: hanya melihat", async () => {
  mockPerms = ["admin.loyalty.read"];
  render(<LoyaltyAdminRewards />);
  expect(await screen.findByTestId("reward-card-baik")).toBeInTheDocument();
  for (const id of ["rewards-new", "edit-reward-baik", "toggle-reward-baik"]) expect(screen.queryByTestId(id)).toBeNull();
});
