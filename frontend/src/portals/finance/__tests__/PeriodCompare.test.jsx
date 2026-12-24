/** M-023: bulan berjalan dibandingkan dengan rentang hari yang sama, dan layar menyebut rentangnya. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import Comparatives from "../Comparatives";
import ProfitLoss from "../ProfitLoss";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (res) => res?.data?.data ?? null,
}));
jest.mock("react-router-dom", () => ({
  Link: ({ children }) => <span>{children}</span>, useSearchParams: () => [new URLSearchParams(mockSearch)],
}), { virtual: true });
let mockSearch = "";
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ outletId: "", params: {}, storeFilter: {}, belowGroup: false }) }));
jest.mock("@/components/shared/ScopeControls", () => ({ StoreFilter: () => null, ScopeNote: () => null }));
jest.mock("@/contexts/ScopeContext", () => ({
  useScope: () => ({ contextOutlets: [] }), useScopeTag: () => "", withScopeTag: (n) => n,
}));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title, actions }) => <><h1>{title}</h1>{actions}</> }));
const mockDownload = jest.fn();
jest.mock("@/lib/csv", () => ({ downloadCsv: (...a) => mockDownload(...a) }));
jest.mock("../PlBreakdown", () => ({ __esModule: true, default: () => null }));

const ok = (data) => Promise.resolve({ data: { success: true, data } });
const RANGE = { label: "1–23 Des vs 1–23 Nov", current_label: "1–23 Des 2026", previous_label: "1–23 Nov 2026",
  partial: true, comparable: true, note: null };

function mockApi(map) {
  mockGet.mockImplementation((url) => ok(url === "/reports/catalog" ? { metrics: [{ key: "sales", label: "Sales" }] } : map[url]));
}

test("Perbandingan: kartu & selisih menyebut rentang hari yang sama", async () => {
  mockApi({ "/reports/comparatives": { metric: "sales", period: "2026-12", previous_period: "2026-11", compare_to: "mom",
    current: 2200000, previous: 2000000, delta: 200000, delta_pct: 10, rolling_12m: [], ...RANGE } });
  render(<Comparatives />);
  expect(await screen.findByTestId("comp-current")).toHaveTextContent("1–23 Des 2026");
  expect(screen.getByTestId("comp-previous")).toHaveTextContent("1–23 Nov 2026");
  expect(screen.getByTestId("comp-delta")).toHaveTextContent("+10%");
  expect(screen.getByTestId("comp-partial-note")).toHaveTextContent("1–23 Des vs 1–23 Nov");
});

test("Perbandingan: belum ada penjualan bulan ini → tanpa persentase, alasannya tampil", async () => {
  mockApi({ "/reports/comparatives": { metric: "sales", period: "2026-12", previous_period: "2026-11", compare_to: "mom",
    current: 0, previous: 1000000, delta: null, delta_pct: null, rolling_12m: [], ...RANGE, comparable: false,
    note: "Belum ada penjualan tervalidasi di Des 2026, jadi belum bisa dibandingkan." } });
  render(<Comparatives />);
  const card = await screen.findByTestId("comp-delta");
  expect(within(card).getByTestId("kpi-card-value")).toHaveTextContent("—");
  expect(card).toHaveTextContent("Belum ada penjualan tervalidasi");
  expect(screen.queryByTestId("comp-partial-note")).toBeNull();
});

test("Profit & Loss: total = seluruh bulan, persentase = rentang hari yang sama", async () => {
  mockApi({ "/finance/profit-loss": {
    period: "2026-12",
    revenue: { rows: [{ code: "4001", name: "Food", amount: 4400000 }], total: 4400000, prev_total: 4000000 },
    cogs: { rows: [], total: 0, prev_total: 0 },
    expense: { rows: [{ code: "5301", name: "Beban", amount: 10000000 }], total: 10000000, prev_total: 2000000 },
    net_income: -5600000, net_income_prev: 2000000,
    compare: { ...RANGE,
      current: { revenue: 4400000, cogs: 0, gross_profit: 4400000, expense: 3000000, net_income: 1400000 },
      previous: { revenue: 4000000, cogs: 0, gross_profit: 4000000, expense: 2000000, net_income: 2000000 } } } });
  render(<ProfitLoss />);
  const exp = await screen.findByTestId("pl-kpi-expense");
  expect(exp).toHaveTextContent("Rp 10.000.000");
  expect(exp).toHaveTextContent("+50,0%");                        // 3 jt vs 2 jt, bukan 10 jt vs 2 jt
  expect(exp).toHaveTextContent("1–23 Des vs 1–23 Nov");
  expect(screen.getByTestId("pl-kpi-revenue")).toHaveTextContent("+10,0%");
  expect(screen.getByTestId("pl-compare-note")).toHaveTextContent("masih berjalan");
});

test("Profit & Loss: HPP di luar rentang → laba kotor/bersih tanpa persentase; CSV tanpa ekor pecahan", async () => {
  mockApi({ "/finance/profit-loss": {
    period: "2026-12",
    revenue: { rows: [{ code: "4001", name: "Food", amount: 1881734000 }], total: 1881734000 },
    cogs: { rows: [{ code: "5001", name: "COGS", amount: 224699685.89 }], total: 224699685.89 },
    expense: { rows: [], total: 0 }, net_income: 1657034314.11,
    compare: { ...RANGE, cogs_comparable: false, cogs_note: "HPP Des 2026 dicatat sesudah rentang 1–23 Des 2026.",
      current: { revenue: 1873034000, cogs: 0, gross_profit: 1873034000, expense: 0, net_income: 1873034000 },
      previous: { revenue: 1754386000, cogs: 0, gross_profit: 1754386000, expense: 0, net_income: 1754386000 } } } });
  render(<ProfitLoss />);
  expect(await screen.findByTestId("pl-kpi-revenue")).toHaveTextContent("+6,8%");
  expect(screen.getByTestId("pl-kpi-gross-profit")).not.toHaveTextContent("+6,8%");
  expect(screen.getByTestId("pl-kpi-net-income")).not.toHaveTextContent("+6,8%");
  expect(screen.getByTestId("pl-cogs-note")).toHaveTextContent("dicatat sesudah rentang");
  fireEvent.click(screen.getByTestId("pl-export"));
  const [, , rows] = mockDownload.mock.calls[0];
  expect(rows).toContainEqual(["", "", "Gross Profit", 1657034314.11]);
});

test("Profit & Loss dibuka dari kartu Beranda → bulan di tautan, bukan bulan berjalan", async () => {
  mockSearch = "period=2026-10";
  mockApi({ "/finance/profit-loss": { period: "2026-10", revenue: { rows: [], total: 0 }, cogs: { rows: [], total: 0 },
    expense: { rows: [], total: 0 }, net_income: 0 } });
  render(<ProfitLoss />);
  await screen.findByTestId("pl-kpi-revenue");
  expect(mockGet).toHaveBeenCalledWith("/finance/profit-loss", expect.objectContaining({ params: expect.objectContaining({ period: "2026-10" }) }));
  mockSearch = "";
});
