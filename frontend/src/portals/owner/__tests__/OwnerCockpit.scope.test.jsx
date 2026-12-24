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

const buka = async (digest) => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: {
    "/owner/cockpit": { digest: { date: "2026-12-25", ...digest }, cash_position: {} }, "/approvals/queue": [],
  }[url] || {} } }));
  render(<OwnerCockpit />);
  return screen.findByTestId("owner-yesterday-total");
};

test("GKM-6: kemarin belum dilaporkan ≠ Rp 0", async () => {
  expect(await buka({ yesterday_total: 0, yesterday_report: { reported: 0, expected: 7, missing: ["A", "B"], awaiting_validation: 1 } }))
    .toHaveTextContent("Belum ada laporan");
  expect(screen.getByTestId("owner-yesterday-note")).toHaveTextContent("0 dari 7 toko sudah melapor. 1 laporan menunggu validasi Finance.");
});

test("GKM-6: sebagian toko sudah melapor → nominal + toko yang belum", async () => {
  expect(await buka({ yesterday_total: 8700000, yesterday_report: { reported: 5, expected: 7, missing: ["Toko BSD", "Toko Bali"], awaiting_validation: 0 } }))
    .toHaveTextContent("Rp 8.700.000");
  expect(screen.getByTestId("owner-yesterday-note")).toHaveTextContent("5 dari 7 toko sudah melapor. Belum: Toko BSD, Toko Bali.");
});
