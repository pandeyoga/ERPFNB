/** Sales Validation (UAT M-235, M-461): rincian dibuka di layar ini (bukan tautan ke menu Outlet yang berakhir /no-access);
 *  dialog validasi menyebut nominal; pesan sukses jujur bila tidak ada jurnal. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import ValidationQueue from "../ValidationQueue";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
const ROW = { id: "d1", outlet_id: "o1", outlet_name: "Toko 1", sales_date: "2026-12-14", status: "submitted", grand_total: 7900000, transaction_count: 40 };
const FULL = {
  ...ROW, channels: [{ channel: "dine_in", gross: 7900000, discount: 0, net: 7900000 }], tax_amount: 0, service_charge: 0,
  revenue_buckets: [{ bucket: "food", amount: 7900000 }], payment_breakdown: [{ payment_method_id: "pm-1", payment_method_name: "QRIS", amount: 7900000 }],
};
let mockRow = ROW;
const mockGet = jest.fn();
const jawab = (url) => Promise.resolve({ data: { data: url === "/finance/validation-queue" ? [mockRow] : { ...FULL, ...mockRow }, meta: { total: 1, per_page: 50 } } });
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data.data,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: ["finance.sales.validate"] } }) }));
jest.mock("@/lib/unifiedNav", () => ({ canOpenPath: () => false }));
let mockQuery = "";
const mockSetParams = jest.fn();
jest.mock("react-router-dom", () => ({ useSearchParams: () => [new URLSearchParams(mockQuery), (...a) => mockSetParams(...a)], Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a> }), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const buka = async (row = ROW) => {
  mockRow = row;
  render(<><ValidationQueue /><ConfirmDialogHost /></>);
  await screen.findAllByTestId("fin-vq-view-d1");
};
const klik = async (testId) => { await act(async () => { fireEvent.click(screen.getAllByTestId(testId)[0]); }); };

beforeEach(() => { mockQuery = ""; mockGet.mockReset().mockImplementation(jawab); mockPost.mockReset(); toast.success.mockClear(); });

test("Detail membuka rincian channel & pembayaran di layar yang sama", async () => {
  await buka();
  expect(screen.getAllByTestId("fin-vq-view-d1")[0].tagName).toBe("BUTTON");
  await klik("fin-vq-view-d1");
  const dialog = await screen.findByTestId("vq-detail-dialog");
  expect(mockGet).toHaveBeenCalledWith("/outlet/daily-sales/d1", expect.anything());
  await waitFor(() => expect(dialog).toHaveTextContent("QRIS"));
  expect(dialog).toHaveTextContent("dine in");
  expect(screen.getByTestId("vq-detail-validate")).toBeInTheDocument();
  expect(screen.getByTestId("vq-detail-reject")).toBeInTheDocument();
});

test("dialog validasi menyebut nominal; sukses dengan jurnal", async () => {
  mockPost.mockResolvedValue({ data: { data: { ...ROW, status: "validated", journal_entry_id: "je-1" } } });
  await buka();
  await klik("fin-vq-validate-d1");
  expect(await screen.findByTestId("ds-validate-dialog")).toHaveTextContent("7.900.000");
  await klik("ds-validate-dialog-confirm");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-sales/d1/validate");
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("Jurnal dibuat"));
});

test("laporan tanpa penjualan: dialog & pesan tidak mengaku membuat jurnal", async () => {
  mockPost.mockResolvedValue({ data: { data: { ...ROW, grand_total: 0, status: "validated", journal_entry_id: null } } });
  await buka({ ...ROW, grand_total: 0, no_sales: true, no_sales_reason: "Listrik padam" });
  expect(screen.getAllByTestId("vq-no-sales-d1")[0]).toHaveTextContent("Listrik padam");
  await klik("fin-vq-validate-d1");
  expect(await screen.findByTestId("ds-validate-dialog")).toHaveTextContent("Tidak ada jurnal");
  await klik("ds-validate-dialog-confirm");
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("tanpa jurnal"));
});

test("tab Ditolak menampilkan alasannya", async () => {
  await buka({ ...ROW, status: "rejected", rejected_reason: "Setoran kurang" });
  expect(screen.getAllByTestId("vq-reason-d1")[0]).toHaveTextContent("Setoran kurang");
});

test("tautan notifikasi tutup harian: tab Tervalidasi, rincian terbuka, slip setoran bisa dilihat", async () => {
  mockQuery = "status=validated&id=d1";
  await buka({ ...ROW, status: "validated", daily_close: { status: "closed", closed_by_name: "Manajer", deposit_slip_url: "/api/uploads/s1" } });
  expect(mockGet).toHaveBeenCalledWith("/finance/validation-queue", { params: expect.objectContaining({ status: "validated" }) });
  expect(await screen.findByTestId("vq-daily-close-slip")).toHaveAttribute("href", expect.stringContaining("/api/uploads/s1"));
  expect(screen.getByTestId("vq-detail-dialog")).toHaveTextContent("Toko 1");
  expect(mockSetParams).toHaveBeenCalled();
});
