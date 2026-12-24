/** GKM-24: laporan yang tidak boleh atau gagal dibuka menjelaskan alasannya di layar, bukan layar kosong. */
import { fireEvent, render, screen } from "@testing-library/react";
import DailySalesDetail from "../DailySalesDetail";

const mockGet = jest.fn();
const mockNavigate = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r, unwrapError: (e) => e.message, fetchAll: () => Promise.resolve([]),
}));
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate, useParams: () => ({ id: "x" }), Link: ({ children }) => <span>{children}</span> }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => false }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("@/components/shared/DailySalesBreakdown", () => ({ __esModule: true, default: () => null }));

test.each([403, 404])("ditolak server (%s) → penjelasan dan tombol kembali", async (status) => {
  mockGet.mockRejectedValue(Object.assign(new Error("Not found"), { response: { status } }));
  render(<DailySalesDetail />);
  expect(await screen.findByTestId("ds-detail-failed")).toHaveTextContent("tidak ada atau milik toko lain");
  expect(screen.queryByText("Coba lagi")).toBeNull();
  fireEvent.click(screen.getByTestId("ds-back"));
  expect(mockNavigate).toHaveBeenCalledWith("/outlet/daily-sales");
});

test("gangguan jaringan → bisa dicoba lagi", async () => {
  mockGet.mockRejectedValueOnce(new Error("Koneksi terputus"));
  render(<DailySalesDetail />);
  expect(await screen.findByTestId("ds-detail-failed")).toHaveTextContent("Koneksi terputus");
  mockGet.mockResolvedValue({ id: "x", outlet_name: "Toko Satu", sales_date: "2026-12-24", status: "validated" });
  fireEvent.click(screen.getByText("Coba lagi"));
  expect(await screen.findByTestId("daily-sales-detail-page")).toBeInTheDocument();
});
