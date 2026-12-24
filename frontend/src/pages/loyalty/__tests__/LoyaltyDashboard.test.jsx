/** GKM-10: batas tier di aplikasi member dari server (poin seumur hidup), bukan angka yang ditulis di layar. */
import { render, screen } from "@testing-library/react";
import axios from "axios";
import LoyaltyDashboard from "../LoyaltyDashboard";

jest.mock("axios", () => ({ __esModule: true, default: { get: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Link: ({ children, to }) => <a href={to}>{children}</a> }), { virtual: true });
const mockAuth = { customer: { full_name: "Uji", total_points: 25, loyalty_tier: "bronze" }, token: "t" };
jest.mock("@/contexts/LoyaltyAuthContext", () => ({ useLoyaltyAuth: () => mockAuth }));
jest.mock("@/components/loyalty/LoyaltyUserDropdown", () => ({ __esModule: true, default: () => null }));

const buka = (stats) => {
  axios.get.mockImplementation((url) => Promise.resolve({ data: url.includes("me/stats") ? stats : [] }));
  render(<LoyaltyDashboard />);
};

test("sisa poin 25 dari 725 yang pernah didapat → 275 lagi menuju Silver", async () => {
  buka({ next_tier: "silver", next_tier_threshold: 1000, points_to_next_tier: 275, lifetime_points: 725, tier_progress_pct: 72 });
  expect(await screen.findByTestId("loyalty-dashboard-next-tier")).toHaveTextContent("Butuh 275 poin lagi untuk Silver");
  expect(screen.getByText("725 / 1.000 poin")).toBeInTheDocument();
  expect(screen.getByTestId("loyalty-dashboard-points-value")).toHaveTextContent("25");
});

test("tier tertinggi", async () => {
  buka({ next_tier: null, next_tier_threshold: null, points_to_next_tier: 0, lifetime_points: 5000, tier_progress_pct: 0 });
  expect(await screen.findByText("Anda adalah member tertinggi kami!")).toBeInTheDocument();
  expect(screen.queryByTestId("loyalty-dashboard-next-tier")).toBeNull();
});
