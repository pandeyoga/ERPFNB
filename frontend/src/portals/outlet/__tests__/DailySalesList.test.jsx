/** Daily Sales list (UAT M-236): tautan Beranda membuka tab Ditolak tanpa batas tanggal; alasan penolakan terlihat. */
import { act, render, screen } from "@testing-library/react";
import DailySalesList from "../DailySalesList";

const mockGet = jest.fn();
let mockQuery = "";
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r.data.data }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  useNavigate: () => () => {}, useSearchParams: () => [new URLSearchParams(mockQuery), () => {}],
}), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("../OutletScopeContext", () => ({ useOutletScopeCtx: () => ({ outletId: "", scopedOutlets: [{ id: "o1", name: "Toko o1" }] }) }));

beforeEach(() => {
  mockQuery = "";
  mockGet.mockReset().mockResolvedValue({ data: { data: [
    { id: "d1", outlet_id: "o1", sales_date: "2026-11-01", grand_total: 100000, status: "rejected", rejected_reason: "Setoran kurang" },
  ], meta: { total: 1, per_page: 20 } } });
});

test("?status=rejected → tab Ditolak semua tanggal, alasan tampil di baris", async () => {
  mockQuery = "status=rejected";
  await act(async () => { render(<DailySalesList />); });
  const params = mockGet.mock.calls.at(-1)[1].params;
  expect(params).toEqual({ page: 1, per_page: 20, status: "rejected" });
  expect(screen.getAllByTestId("ds-reason-d1")[0]).toHaveTextContent("Alasan: Setoran kurang");
});

test("tanpa tautan → 14 hari terakhir, semua status", async () => {
  await act(async () => { render(<DailySalesList />); });
  const params = mockGet.mock.calls.at(-1)[1].params;
  expect(params.status).toBeUndefined();
  expect(params.date_from).toBeTruthy();
});
