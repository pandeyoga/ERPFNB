/** M-027: hari tanpa laporan memutus garis histori (bukan jatuh ke Rp 0); pertumbuhan hanya tampil bila datanya cukup. */
import { render, screen } from "@testing-library/react";
import Forecasting, { historyLine } from "../Forecasting";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (res) => res?.data?.data ?? null,
}));
jest.mock("@/hooks/useOutletScope", () => ({
  __esModule: true, default: () => ({ outletId: "", params: {}, storeFilter: {}, belowGroup: false, outletIds: [] }),
}));
jest.mock("@/components/shared/ScopeControls", () => ({ StoreFilter: () => null }));
jest.mock("@/components/shared/ListToolbar", () => ({ MoreFilters: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));

const ok = (data) => Promise.resolve({ data: { success: true, data } });
const series = (over = {}) => ({
  method: "hybrid", filters: { history_days: 90 }, confidence_band: 100, accuracy_mape: null,
  history_daily: [{ date: "2026-12-20", value: 1000000 }, { date: "2026-12-21", value: null }, { date: "2026-12-22", value: 1000000 }],
  forecast_daily: [{ date: "2026-12-23", value: 1000000 }], monthly_history: [], monthly_forecast: [], comparison_methods: {},
  totals: { history_total: 2000000, history_avg_daily: 1000000, forecast_total: 1000000, forecast_avg_daily: 1000000, growth_pct: null },
  data_quality: { reported_days: 2, missing_days: 1, sufficient: false,
    note: "Baru 2 hari data (sejak 20 Des 2026). 1 hari tanpa laporan penjualan dilewati, tidak dihitung Rp 0." },
  ...over,
});

function mockApi(data) {
  mockGet.mockImplementation((url) => ok(url === "/forecasting/methods"
    ? { methods: [{ key: "hybrid", description: "" }], targets: [{ key: "sales", label: "Sales" }] }
    : url === "/forecasting/dashboard" ? { outlets: [], consolidated: null } : data));
}

test("data tipis: catatan tampil, pertumbuhan kosong dengan alasannya", async () => {
  mockApi(series());
  render(<Forecasting />);
  expect(await screen.findByTestId("forecast-data-note")).toHaveTextContent("Baru 2 hari data");
  expect(screen.getByTestId("forecast-history-kpi")).toHaveTextContent("Histori 2 hari");
  expect(screen.getByTestId("forecast-growth-kpi")).toHaveTextContent("—");
  expect(screen.getByTestId("forecast-growth-kpi")).toHaveTextContent("Data belum cukup");
  expect(screen.getByTestId("forecast-history-line").getAttribute("d").match(/M/g)).toHaveLength(2);
});

test("data cukup: persentase tampil, tanpa catatan", async () => {
  mockApi(series({ totals: { ...series().totals, growth_pct: 4.2 },
    data_quality: { reported_days: 90, missing_days: 0, sufficient: true, note: null } }));
  render(<Forecasting />);
  expect(await screen.findByTestId("forecast-growth-kpi")).toHaveTextContent("+4.2%");
  expect(screen.queryByTestId("forecast-data-note")).toBeNull();
});

test("satu horizon: bulan sebagian disebut, histori per toko menyebut hari datanya (GKM-11, GKM-20)", async () => {
  const fc = [{ period: "2026-12", value: 7e6, days: 7 }, { period: "2027-01", value: 31e6, days: 31 }];
  mockApi(series({ monthly_history: [{ period: "2026-11", value: 30e6, days: 30 }], monthly_forecast: fc, comparison_methods: { hybrid: fc } }));
  render(<Forecasting />);
  expect(await screen.findByTestId("month-bar-forecast-2026-12")).toHaveTextContent(/Des.26ramalan · 7 hari/);
  expect(screen.getByTestId("month-bar-history-2026-11")).toHaveTextContent(/Nov.26aktual/);
  expect(screen.getByTestId("forecast-compare-hybrid")).toHaveTextContent("Rp 38.000.000");
  expect(screen.getByTestId("forecast-compare-hybrid")).toHaveTextContent(/Des.26 \(7 hari\) 7jt · Jan.27 31jt/);
});

test("garis histori putus di hari tanpa laporan", () => {
  const h = [{ value: 5 }, { value: null }, { value: 7 }, { value: 0 }];
  expect(historyLine(h, (i, v) => [i, v])).toBe("M 0 5 L 0 5 M 2 7 L 2 7 L 3 0");
});
