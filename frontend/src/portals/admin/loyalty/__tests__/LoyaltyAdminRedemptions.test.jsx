/** Redemptions — paginasi server konsisten: satu GET per perubahan, tanpa reset halaman palsu, respons lama tidak
 * menimpa halaman baru, sort hanya bila semua hasil di satu halaman, ekspor = semua hasil filter. */
import { act, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import LoyaltyAdminRedemptions from "../LoyaltyAdminRedemptions";

// Tiap tes menggambar 50–120 baris: batas bawaan (1 dtk menunggu elemen, 5 dtk per tes) terlampaui saat mesin sibuk.
configure({ asyncUtilTimeout: 10000 });
jest.setTimeout(30000);

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), patch: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
const mockDownload = jest.fn();
jest.mock("@/lib/csv", () => ({ downloadCsv: (...a) => mockDownload(...a) }));

const item = (i) => ({
  id: `r${i}`, customer_name: `Customer ${i}`, customer_email: `c${i}@contoh.test`, reward_name: `Reward ${i}`,
  points_used: 100, voucher_code: `V${i}`, status: i % 2 ? "claimed" : "pending",
  created_at: "2026-12-01T03:00:00Z", expires_at: null,
});
const pageOf = (total, { skip = 0, limit = 50 } = {}) => ({
  data: { items: Array.from({ length: Math.max(0, Math.min(limit, total - skip)) }, (_, k) => item(skip + k)), total, limit, skip },
});
const calls = () => mockGet.mock.calls.filter(([url]) => url === "/admin/loyalty/redemptions").map(([, cfg]) => cfg.params);
const sleep = (ms) => act(() => new Promise((r) => setTimeout(r, ms)));

beforeEach(() => {
  mockGet.mockReset();
  mockDownload.mockReset();
});

test("mount → tepat satu GET (limit 50, skip 0); debounce pencarian tidak memuat ulang/mereset halaman", async () => {
  mockGet.mockImplementation((_u, { params }) => Promise.resolve(pageOf(120, params)));
  render(<LoyaltyAdminRedemptions />);
  expect(await screen.findByTestId("redemption-row-r0")).toBeInTheDocument();
  await sleep(600);
  expect(calls()).toEqual([{ limit: 50, skip: 0 }]);
  expect(screen.getByTestId("redemptions-page")).toHaveTextContent("1/3");
  // status lewat kamus StatusPill (bukan badge -700 di atas tint)
  expect(screen.getAllByText("Menunggu")[0]).toHaveAttribute("data-status", "pending");
});

test("Berikutnya → satu GET skip 50; pencarian (debounce) → kembali ke halaman 1 dengan satu GET", async () => {
  mockGet.mockImplementation((_u, { params }) => Promise.resolve(pageOf(120, params)));
  render(<LoyaltyAdminRedemptions />);
  await screen.findByTestId("redemption-row-r0");
  fireEvent.click(screen.getByTestId("redemptions-next"));
  expect(await screen.findByTestId("redemption-row-r50")).toBeInTheDocument();
  expect(screen.getByTestId("redemptions-page")).toHaveTextContent("2/3");
  expect(calls()).toEqual([{ limit: 50, skip: 0 }, { limit: 50, skip: 50 }]);

  fireEvent.change(screen.getByTestId("redemptions-search"), { target: { value: "budi" } });
  await waitFor(() => expect(calls()).toHaveLength(3));
  expect(calls()[2]).toEqual({ limit: 50, skip: 0, search: "budi" });
  await waitFor(() => expect(screen.getByTestId("redemptions-page")).toHaveTextContent("1/3"));
  await sleep(600);
  expect(calls()).toHaveLength(3);
});

test("respons lama (halaman 2) yang datang belakangan tidak menimpa halaman 3", async () => {
  const pending = {};
  mockGet.mockImplementation((_u, { params }) => {
    if (params.skip === 50) return new Promise((resolve) => { pending.p2 = () => resolve(pageOf(150, params)); });
    return Promise.resolve(pageOf(150, params));
  });
  render(<LoyaltyAdminRedemptions />);
  await screen.findByTestId("redemption-row-r0");
  fireEvent.click(screen.getByTestId("redemptions-next"));          // halaman 2 menggantung
  await waitFor(() => expect(calls()).toHaveLength(2));
  fireEvent.click(screen.getByTestId("redemptions-next"));          // tombol nonaktif selama memuat → tetap 2
  expect(calls()).toHaveLength(2);
  await act(async () => { pending.p2(); });
  expect(await screen.findByTestId("redemption-row-r50")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("redemptions-next"));
  expect(await screen.findByTestId("redemption-row-r100")).toBeInTheDocument();
  expect(screen.getByTestId("redemptions-page")).toHaveTextContent("3/3");
});

test("sort kolom hanya bila semua hasil muat di satu halaman", async () => {
  mockGet.mockImplementation((_u, { params }) => Promise.resolve(pageOf(120, params)));
  const { unmount } = render(<LoyaltyAdminRedemptions />);
  await screen.findByTestId("redemption-row-r0");
  expect(screen.queryByTestId("redemption-row-sort-customer_name")).toBeNull();
  unmount();

  mockGet.mockImplementation((_u, { params }) => Promise.resolve(pageOf(30, params)));
  render(<LoyaltyAdminRedemptions />);
  await screen.findByTestId("redemption-row-r0");
  expect(screen.getByTestId("redemption-row-sort-customer_name")).toBeInTheDocument();
  expect(screen.queryByTestId("redemptions-pagination")).toBeNull();
});

test("Ekspor CSV mengambil semua hasil filter, bukan hanya halaman yang tampil", async () => {
  mockGet.mockImplementation((_u, { params }) => Promise.resolve(pageOf(120, params)));
  render(<LoyaltyAdminRedemptions />);
  await screen.findByTestId("redemption-row-r0");
  fireEvent.click(screen.getByTestId("export-csv"));
  await waitFor(() => expect(mockDownload).toHaveBeenCalledTimes(1));
  const [filename, headers, rows] = mockDownload.mock.calls[0];
  expect(filename).toMatch(/^redemptions_\d{4}-\d{2}-\d{2}\.csv$/);
  expect(headers[0]).toBe("ID");
  expect(rows).toHaveLength(120);
  expect(calls()[1]).toEqual({ limit: 120, skip: 0 });
});

test("data kosong → EmptyState, Ekspor nonaktif", async () => {
  mockGet.mockResolvedValue({ data: { success: true, data: [], meta: {} } });   // bentuk asing → kosong, tanpa crash
  render(<LoyaltyAdminRedemptions />);
  expect(await screen.findByTestId("redemptions-empty")).toHaveTextContent("Belum ada redemption");
  expect(screen.getByTestId("export-csv")).toBeDisabled();
});
