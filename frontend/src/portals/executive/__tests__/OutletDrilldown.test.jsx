/** M-040: baris laba rugi toko menjumlah sampai Net (semua akun beban tampil; petty cash hanya keterangan). */
import { render, screen } from "@testing-library/react";
import { PLBreakdown } from "../OutletDrilldown";

jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useParams: () => ({ outletId: "o-1" }), Link: ({ children }) => <span>{children}</span>,
}), { virtual: true });
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn() }, unwrap: (r) => r }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: ["*"] } }) }));
jest.mock("@/lib/unifiedNav", () => ({ canOpenPath: () => true }));
jest.mock("@/components/shared/SalesTrendChart", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/PeriodPicker", () => ({ __esModule: true, default: () => null }));

const rp = (el) => Number(el.textContent.replace(/[^\d-]/g, ""));

test("Revenue − COGS − semua baris beban = Net", () => {
  const pl = {
    revenue: 200000000, cogs: 12013395, gross_profit: 187986605, gp_pct: 94, net: 118115605, net_margin_pct: 59, service: 0, tax: 0,
    opex: 69871000, petty_cash_expense: 471000, urgent_purchase_expense: 0,
    opex_lines: [{ code: "5201", name: "Gaji", amount: 60000000 }, { code: "5302", name: "Listrik & Air", amount: 9871000 }],
  };
  render(<PLBreakdown pl={pl} />);
  const lines = [...screen.getByTestId("outlet-pl").querySelectorAll("[data-testid^='outlet-pl-opex-'] span:last-child")].map(rp);
  expect(lines).toEqual([-60000000, -9871000]);
  expect(pl.gross_profit + lines.reduce((s, v) => s + v, 0)).toBe(pl.net);
  expect(screen.getByText("Gaji")).toBeInTheDocument();
  expect(screen.getByText("COGS (HPP)")).toBeInTheDocument();
  expect(screen.queryByText(/OpEx — Petty Cash/)).toBeNull();
  expect(screen.getByTestId("outlet-pl-note")).toHaveTextContent("471.000");
});
