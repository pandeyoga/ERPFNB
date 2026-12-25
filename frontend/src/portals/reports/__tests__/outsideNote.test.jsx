/** M-042: laporan per toko menjelaskan pendapatan tanpa toko yang tidak termasuk, supaya tidak tampak beda dari Laba Rugi. */
import { render, screen } from "@testing-library/react";
import DailySalesReport from "../DailySalesReport";
import OutletPerformanceReport from "../OutletPerformanceReport";

const mockNote = "Revenue di Laba Rugi Rp 1.300.000. Tidak termasuk di laporan ini: Rp 300.000 pendapatan tanpa toko (Pusat).";
let mockMeta;
jest.mock("@/lib/api", () => ({ __esModule: true, unwrap: (r) => r.data.data, fetchAll: () => Promise.resolve({ data: { data: [] } }),
  default: { get: () => Promise.resolve({ data: { data: [], meta: mockMeta } }) } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: {} }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => ({ scope: { level: "group" } }), useScopeTag: () => "", withScopeTag: (f) => f }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: () => null }));
jest.mock("react-router-dom", () => ({ Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

test("Daily Sales Report menampilkan kalimat dari server, dan tidak ada bila tanpa selisih", async () => {
  mockMeta = { total: 0, net_sales: 1000000, outside_note: mockNote };
  const { unmount } = render(<DailySalesReport />);
  expect(await screen.findByTestId("daily-sales-outside-note")).toHaveTextContent(mockNote);
  unmount();
  mockMeta = { total: 0, net_sales: 1000000, outside_note: null };
  render(<DailySalesReport />);
  await screen.findByTestId("daily-sales-preview-totals");
  expect(screen.queryByTestId("daily-sales-outside-note")).toBeNull();
});

test("Outlet Performance menjelaskan pendapatan tanpa toko sebelum diekspor", () => {
  render(<OutletPerformanceReport />);
  expect(screen.getByTestId("outlet-perf-outside-note")).toHaveTextContent("tanpa toko (Pusat) tidak termasuk");
});
