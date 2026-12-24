/** GKM-17: bulan yang dipilih ada di alamat, dipakai rincian brand, dan terbawa ke rincian toko. */
import { fireEvent, render, screen } from "@testing-library/react";
import BrandDrilldown from "../BrandDrilldown";
import { periodJakarta } from "@/lib/format";

let mockQuery = "";
const mockNavigate = jest.fn();
const mockSetParams = jest.fn();
jest.mock("react-router-dom", () => ({
  useNavigate: () => mockNavigate, useParams: () => ({ brandId: "b-1" }),
  useSearchParams: () => [new URLSearchParams(mockQuery), mockSetParams],
  Link: ({ children, to }) => <a href={to}>{children}</a>,
}), { virtual: true });
const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r }));
jest.mock("@/hooks/useExecutiveDashboard", () => ({ useSalesTrend: () => ({}) }));
jest.mock("@/components/shared/SalesTrendChart", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/SimpleSelect", () => ({
  __esModule: true,
  default: ({ value, onValueChange, testId }) => <button data-testid={testId} data-value={value} onClick={() => onValueChange("2026-10")} />,
}));

const data = {
  brand: { name: "Coffeeshop" }, period: "2026-11", kpis: { revenue_mtd: 1, gross_sales: 1, trx: 1, cogs: 0, net: 1, active_outlets: 1, outlet_count: 1 },
  cost_structure: {}, trends: {}, outlets: [{ outlet_id: "o-1", outlet_name: "Toko Satu", revenue: 1 }],
};

beforeEach(() => { jest.clearAllMocks(); mockGet.mockResolvedValue(data); });

test("bulan lampau: data, pemilih, label, dan tautan toko memakai bulan itu", async () => {
  mockQuery = "period=2025-11";
  render(<BrandDrilldown />);
  fireEvent.click(await screen.findByTestId("brand-outlet-o-1"));
  expect(mockGet).toHaveBeenCalledWith("/executive/brand/b-1/drilldown", { params: { period: "2025-11" } });
  expect(screen.getByTestId("period-picker")).toHaveAttribute("data-value", "2025-11");
  expect(mockNavigate).toHaveBeenCalledWith("/executive/outlet/o-1?period=2025-11");
  expect(screen.queryByText("Net (MTD)")).toBeNull();
  fireEvent.click(screen.getByTestId("period-picker"));
  const [update, opts] = mockSetParams.mock.calls[0];
  expect(update(new URLSearchParams("tab=brand")).toString()).toBe("tab=brand&period=2026-10");
  expect(opts).toEqual({ replace: true });
});

test("tanpa bulan di alamat = bulan ini, berlabel MTD", async () => {
  mockQuery = "period=salah";
  render(<BrandDrilldown />);
  expect(await screen.findByText("Net (MTD)")).toBeInTheDocument();
  expect(mockGet).toHaveBeenCalledWith("/executive/brand/b-1/drilldown", { params: { period: periodJakarta() } });
});
