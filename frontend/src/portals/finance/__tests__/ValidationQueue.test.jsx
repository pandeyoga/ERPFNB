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
let mockPerms = ["finance.sales.validate"];
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms }, can: (p) => mockPerms.includes(p) }) }));
jest.mock("@/lib/unifiedNav", () => ({ canOpenPath: () => false }));
let mockQuery = "";
const mockSetParams = jest.fn();
jest.mock("react-router-dom", () => ({ useSearchParams: () => [new URLSearchParams(mockQuery), (...a) => mockSetParams(...a)], Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a> }), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
const mockSetOutlet = jest.fn();
let mockOutlet = "";
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ outletId: mockOutlet, setOutletId: mockSetOutlet,
  storeFilter: { storeId: mockOutlet, setStoreId: mockSetOutlet, options: [{ id: "o1", name: "Toko 1" }, { id: "o2", name: "Toko 2" }], allLabel: "Semua toko (2)" } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const buka = async (row = ROW) => {
  mockRow = row;
  render(<><ValidationQueue /><ConfirmDialogHost /></>);
  await screen.findAllByTestId("fin-vq-view-d1");
};
const klik = async (testId) => { await act(async () => { fireEvent.click(screen.getAllByTestId(testId)[0]); }); };

beforeEach(() => { mockQuery = ""; mockOutlet = ""; mockPerms = ["finance.sales.validate"]; mockGet.mockReset().mockImplementation(jawab); mockPost.mockReset(); toast.success.mockClear(); });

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

test("filter tanggal dan toko diteruskan ke server, kembali ke halaman pertama, dan bisa dihapus", async () => {
  const terakhir = () => mockGet.mock.calls.filter(([u]) => u === "/finance/validation-queue").at(-1)[1].params;
  mockGet.mockImplementation((url) => jawab(url).then((r) => { r.data.meta.total = 420; return r; }));
  mockQuery = "status=validated";
  mockOutlet = "o2";
  await buka({ ...ROW, status: "validated" });
  await klik("vq-page-next");
  expect(terakhir()).toEqual({ page: 2, per_page: 50, status: "validated", outlet_id: "o2" });
  await act(async () => { fireEvent.change(screen.getByTestId("vq-date-from"), { target: { value: "2026-12-24" } }); });
  await act(async () => { fireEvent.change(screen.getByTestId("vq-date-to"), { target: { value: "2026-12-25" } }); });
  expect(terakhir()).toEqual({ page: 1, per_page: 50, status: "validated", outlet_id: "o2", date_from: "2026-12-24", date_to: "2026-12-25" });
  await klik("vq-filter-clear");
  expect(terakhir()).toEqual({ page: 1, per_page: 50, status: "validated", outlet_id: "o2" });
  expect(mockSetOutlet).toHaveBeenCalledWith("");
});

test("klik judul kolom mengurutkan seluruh daftar lewat server, dari halaman pertama (uji C R12)", async () => {
  const terakhir = () => mockGet.mock.calls.filter(([u]) => u === "/finance/validation-queue").at(-1)[1].params;
  mockGet.mockImplementation((url) => jawab(url).then((r) => { r.data.meta.total = 420; return r; }));
  mockQuery = "status=validated";
  await buka({ ...ROW, status: "validated" });
  await klik("vq-page-next");
  await klik("vq-row-sort-grand_total");
  expect(terakhir()).toEqual({ page: 1, per_page: 50, status: "validated", sort_by: "grand_total", sort_dir: "asc" });
  await klik("vq-row-sort-grand_total");
  expect(terakhir()).toEqual({ page: 1, per_page: 50, status: "validated", sort_by: "grand_total", sort_dir: "desc" });
  await klik("vq-row-sort-grand_total");
  expect(terakhir()).toEqual({ page: 1, per_page: 50, status: "validated" });
});

describe("M-462 buka kembali penjualan", () => {
  const SAH = { ...ROW, status: "validated", journal_entry_id: "je-1", reopen_history: [
    { at: "2026-12-20T03:00:00+00:00", by_name: "Manajer Keuangan", reason: "Total kartu salah", grand_total: 8000000 }] };

  test("staf keuangan tidak melihat tombolnya, tetapi melihat riwayatnya", async () => {
    await buka(SAH);
    await klik("fin-vq-view-d1");
    expect(await screen.findByTestId("ds-reopen-history")).toHaveTextContent("Manajer Keuangan: Total kartu salah. Nominal sebelumnya Rp 8.000.000");
    expect(screen.queryByTestId("vq-detail-reopen")).toBeNull();
  });

  test("manajer keuangan membuka kembali dengan alasan", async () => {
    mockPerms = ["finance.sales.validate", "finance.sales.reopen"];
    mockPost.mockResolvedValue({ data: { data: { ...SAH, status: "rejected" } } });
    await buka(SAH);
    await klik("fin-vq-view-d1");
    await klik("vq-detail-reopen");
    expect(await screen.findByTestId("ds-reopen-dialog")).toHaveTextContent("Jurnalnya dibalik otomatis");
    expect(screen.getByTestId("ds-reopen-dialog-confirm")).toBeDisabled();
    fireEvent.change(screen.getByTestId("ds-reopen-dialog-input"), { target: { value: "Salah ketik" } });
    await klik("ds-reopen-dialog-confirm");
    expect(mockPost).toHaveBeenCalledWith("/outlet/daily-sales/d1/reopen", { reason: "Salah ketik" });
    await waitFor(() => expect(screen.queryByTestId("vq-detail-dialog")).toBeNull());
  });

  test("ditolak server: sebabnya tampil dan rinciannya tetap terbuka", async () => {
    mockPerms = ["finance.sales.validate", "finance.sales.reopen"];
    mockPost.mockRejectedValue({ response: { data: { errors: [{ message: "Service charge Desember sudah diposting" }] } } });
    await buka(SAH);
    await klik("fin-vq-view-d1");
    await klik("vq-detail-reopen");
    fireEvent.change(screen.getByTestId("ds-reopen-dialog-input"), { target: { value: "x" } });
    await klik("ds-reopen-dialog-confirm");
    expect(toast.error).toHaveBeenCalledWith("Service charge Desember sudah diposting", expect.anything());
    expect(screen.getByTestId("vq-detail-dialog")).toBeInTheDocument();
  });

  test("laporan yang sedang diperbaiki toko tampil sebagai dibuka kembali, bukan ditolak", async () => {
    await buka({ ...ROW, status: "rejected", rejected_reason: "Total kartu salah", reopened_reason: "Total kartu salah" });
    expect(screen.getAllByTestId("vq-reason-d1")[0]).toHaveTextContent("Dibuka kembali: Total kartu salah");
    expect(screen.getByTestId("vq-table-card")).toHaveTextContent("Dibuka Ulang");
  });
});

describe("M-228 uang tunai di laci", () => {
  const laci = { counted: 7890000, expected: 7900000, difference: -10000, reason: "Salah kembalian", counted_by_name: "Manajer Toko", counted_at: null,
    breakdown: [{ key: "sales", label: "Penjualan tunai", amount: 7900000 }], history: [] };

  test("selisihnya terlihat di daftar, di rincian, dan di dialog validasi", async () => {
    await buka({ ...ROW, cash_count: laci });
    expect(screen.getAllByTestId("vq-cash-d1")[0]).toHaveTextContent("Uang laci kurang Rp 10.000: Salah kembalian");
    await klik("fin-vq-view-d1");
    expect(await screen.findByTestId("cash-count-summary")).toHaveTextContent("Alasan: Salah kembalian");
    await klik("vq-detail-validate");
    expect(await screen.findByTestId("ds-validate-dialog")).toHaveTextContent("Uang laci kurang Rp 10.000");
  });

  test("daftar dan dialog memakai selisih terbaru dari server, bukan angka saat menghitung", async () => {
    await buka({ ...ROW, cash_difference: -10000, cash_difference_reason: "Salah kembalian", cash_count: { ...laci, difference: -150000, reason: null } });
    expect(screen.getAllByTestId("vq-cash-d1")[0]).toHaveTextContent("Uang laci kurang Rp 150.000, belum ada alasannya");
    await klik("fin-vq-validate-d1");
    expect(await screen.findByTestId("ds-validate-dialog")).toHaveTextContent("Uang laci kurang Rp 150.000, belum ada alasannya");
    expect(document.body).not.toHaveTextContent("Salah kembalian");
  });

  test("belum dihitung: dikatakan apa adanya, tanpa angka", async () => {
    await buka();
    expect(screen.queryByTestId("vq-cash-d1")).toBeNull();
    await klik("fin-vq-view-d1");
    expect(await screen.findByTestId("ds-cash-count")).toHaveTextContent("Belum dihitung toko");
  });
});
