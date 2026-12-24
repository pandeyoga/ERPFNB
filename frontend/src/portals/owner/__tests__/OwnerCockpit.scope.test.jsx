/** M-063: Owner Cockpit = tingkat Group; diberi lencana, dan kartu Cash Position memakai cakupan yang sama dengan KPI-nya
 * (dulu Rp 728 jt di atas, Rp 716 jt di bawah saat satu brand dipilih). */
import { render, screen, waitFor } from "@testing-library/react";
import OwnerCockpit from "../OwnerCockpit";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r?.data?.data,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { full_name: "Pemilik Uji", permissions: ["*"] }, can: () => true }) }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
jest.mock("react-router-dom", () => ({
  useNavigate: () => () => {}, useLocation: () => ({ pathname: "/owner" }),
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
}), { virtual: true });

test("lencana Tingkat Group + kas dibaca tanpa konteks brand/toko", async () => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: {
    "/owner/cockpit": { digest: { date: "2026-12-24" }, cash_position: { net_liquid_cash: 728185000, health: "green" } },
    "/finance/cash/position": { net_liquid_cash: 728185000, by_type: {}, account_count: 9, health: "green" },
    "/approvals/queue": [],
  }[url] || {} } }));
  render(<OwnerCockpit />);
  expect(await screen.findByTestId("group-level-badge")).toHaveTextContent("Tingkat Group");
  await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/finance/cash/position", expect.objectContaining({ scope: false })));
});
