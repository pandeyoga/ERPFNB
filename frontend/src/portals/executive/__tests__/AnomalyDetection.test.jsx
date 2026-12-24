/** M-066: halaman Temuan memakai jumlah dari server dan bisa dibuka sampai habis (dulu berhenti diam-diam di 50). */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import AnomalyDetection from "../AnomalyDetection";
import AnomalyFeed from "@/portals/finance/AnomalyFeed";

const mockGet = jest.fn();
const mockParams = [new URLSearchParams(), jest.fn()];
jest.mock("react-router-dom", () => ({
  Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a>, useSearchParams: () => mockParams,
}), { virtual: true });
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() }, unwrap: (r) => r.data.data }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [], allLabel: "Semua toko" }) }));
jest.mock("@/hooks/useExcelExport", () => ({ __esModule: true, default: () => ({ downloading: false, exportXlsx: jest.fn() }) }));
jest.mock("@/components/shared/AnomalyAnalyticsDashboard", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));

const finding = (i) => ({ id: `a-${i}`, title: `Temuan ${i}`, severity: i < 19 ? "severe" : "mild", status: "open", created_at: "2026-12-20T03:00:00+00:00" });
const all = Array.from({ length: 85 }, (_, i) => finding(i));

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockImplementation(async (url, { params = {} } = {}) => {
    if (url !== "/anomalies") return { data: { data: [] } };
    const start = (params.page - 1) * params.per_page;
    return { data: { data: all.slice(start, start + params.per_page), meta: {
      page: params.page, per_page: params.per_page, total: 85, total_pages: 2, severity_counts: { severe: 19, mild: 66 }, unresolved: 85 } } };
  });
});
const lastList = () => mockGet.mock.calls.filter(([u]) => u === "/anomalies").at(-1)[1].params;

test("Anomaly Detection: kartu = jumlah server, Muat lagi menampilkan sisanya", async () => {
  render(<AnomalyDetection />);
  expect(await screen.findByTestId("anomaly-shown-count")).toHaveTextContent("Menampilkan 50 dari 85 temuan");
  expect(screen.getByTestId("anomaly-count-total")).toHaveTextContent("85");
  expect(screen.getByTestId("anomaly-count-severe")).toHaveTextContent("19");
  expect(lastList()).toMatchObject({ status: "unresolved", page: 1 });
  expect(lastList().days).toBeUndefined();
  fireEvent.click(screen.getByTestId("anomaly-load-more"));
  await waitFor(() => expect(screen.getByTestId("anomaly-shown-count")).toHaveTextContent("Menampilkan 85 dari 85 temuan"));
  expect(screen.getByTestId("anomaly-row-a-84")).toBeInTheDocument();
  expect(screen.queryByTestId("anomaly-load-more")).toBeNull();
});

test("Anomaly Feed: kartu dari server, pencarian dan halaman dikirim ke server", async () => {
  render(<AnomalyFeed />);
  await screen.findByTestId("anomaly-row-a-0");
  expect(screen.getByTestId("sum-total")).toHaveTextContent("85");
  expect(screen.getByTestId("sum-severe")).toHaveTextContent("19");
  expect(lastList()).toMatchObject({ status: "unresolved", sort: "severity", page: 1 });
  fireEvent.click(screen.getByTestId("anomaly-next-page"));
  await screen.findByTestId("anomaly-row-a-84");
  fireEvent.change(screen.getByTestId("anomaly-filter-query"), { target: { value: "harga" } });
  await waitFor(() => expect(lastList()).toMatchObject({ q: "harga", page: 1 }));
});
