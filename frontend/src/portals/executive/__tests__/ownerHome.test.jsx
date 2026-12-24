/** M-061: "belum ada laporan" ≠ Rp 0 di beranda pemilik; M-063: beranda memakai konteks TopNav. */
import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import OwnerHome from "../OwnerHome";
import { todaySales, weekSales } from "../salesReport";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r?.data?.data,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { full_name: "Pemilik Uji", permissions: ["*"] }, can: () => true }) }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
jest.mock("react-router-dom", () => ({
  useNavigate: () => () => {},
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
}), { virtual: true });

const KPI = {
  sales_today: null, today_reported_outlets: 0, outlets_expected: 7, today_awaiting_validation: 0,
  sales_yesterday: 78902200, yesterday_reported_outlets: 7, sales_wtd: 0, wtd_reported_days: 0, week_start: "2026-12-21",
};

function renderHome(summary) {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url === "/executive/home" ? { summary } : url === "/notifications" ? [] : {} } }));
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><OwnerHome /></QueryClientProvider>,
  );
}

test("pagi hari sebelum toko melapor: Belum ada laporan + penjualan kemarin", async () => {
  renderHome(KPI);
  const card = await screen.findByTestId("owner-kpi-revenue-hari-ini");
  expect(await within(card).findByText("Belum ada laporan")).toBeInTheDocument();
  expect(card).toHaveTextContent("0 dari 7 toko");
  expect(card.textContent.replace(/\u00a0/g, " ")).toContain("Kemarin Rp 78.902.200");
});

test("sebagian toko sudah melapor", () => {
  const c = todaySales({ ...KPI, sales_today: 12000, today_reported_outlets: 3, today_awaiting_validation: 2 });
  expect(c.value.replace(/\u00a0/g, " ")).toBe("Rp 12.000");
  expect(c.sub).toBe("3 dari 7 toko sudah melapor · 2 menunggu validasi");
  expect(todaySales({ ...KPI, sales_today: 0, today_reported_outlets: 7 }).value.replace(/\u00a0/g, " ")).toBe("Rp 0");
});

test("minggu berjalan tanpa laporan & server lama tanpa hitungan toko", () => {
  expect(weekSales(KPI).value).toBe("Belum ada laporan");
  expect(weekSales({ sales_wtd: 5000 }).value.replace(/\u00a0/g, " ")).toBe("Rp 5.000");
  expect(todaySales({ sales_today: 5000 }).value.replace(/\u00a0/g, " ")).toBe("Rp 5.000");
});
