/** Budget Toko (M-082): rincian semua pembelian berjumlah Terpakai; minta tambahan hanya untuk pemegang izinnya. */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { todayJakartaISO } from "@/lib/format";
import OutletBudgetTracker from "../OutletBudgetTracker";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockPerms = [];
let toko;
let permintaan;
jest.mock("@/lib/api", () => ({ __esModule: true, unwrap: (r) => r?.data?.data ?? null,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p) }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("../OutletScopeContext", () => ({ useOutletScopeCtx: () => ({ outletId: "o1" }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));

const sel = (budget, actual) => ({ budget, actual, remaining: budget - actual, pct_used: (actual / budget) * 100 || 0, status: "green", projected_eop: actual });
const ACTUALS = { kdo: 1000000, bdo: 200000, fdo: 0, other: 1500000, urgent: 300000, total: 3000000 };
const BULAN = { id: "b1", outlet_id: "o1", budget_mode: "per_bucket", period_start: "2026-12-01", period_end: "2026-12-31", actuals: ACTUALS,
  pace: { kdo: sel(5000000, 1000000), bdo: sel(1000000, 200000), fdo: sel(1000000, 0), combined: sel(10000000, 3000000),
    summary: { total_budget: 10000000, total_actual: 3000000, days_elapsed: 5, days_total: 31, days_remaining: 26 } } };
const PRS = [{ id: "p1", doc_no: "PR-1", source: "manual", status: "submitted", request_date: "2026-12-02", lines: [{ item_name: "Kopi", qty: 5, est_cost: 0 }] }];

beforeEach(() => {
  toko = { outlet_id: "o1", outlet_name: "Toko 1", weekly: null, monthly: BULAN };
  permintaan = [];
  mockPost.mockReset().mockResolvedValue({ data: { data: {} } });
  mockGet.mockReset().mockImplementation((url) => Promise.resolve({ data: { data: url === "/outlet-budget/my-current"
    ? { items: [toko] } : url === "/procurement/prs" ? PRS : { items: permintaan } } }));
});
const buka = async () => { render(<OutletBudgetTracker />); await act(async () => {}); };
const angka = (id) => Number(screen.getByTestId(id).textContent.replace(/\D/g, ""));

test("lima bagian tampil dan jumlahnya sama dengan Terpakai; PR biasa ikut di daftar, tanpa harga bukan Rp 0", async () => {
  mockPerms = ["outlet_budget.request_increase"];
  await buka();
  expect(["kdo", "bdo", "fdo", "other", "urgent"].reduce((s, k) => s + angka(`obt-spend-${k}`), 0)).toBe(3000000);
  expect(screen.getByTestId("obt-breakdown")).toHaveTextContent(/Dapur.*Bar.*Floor.*Permintaan lain.*Belanja mendadak/);
  expect(screen.getAllByText("Harga belum diketahui").length).toBeGreaterThan(0);
  // tambahan budget total toko
  fireEvent.click(screen.getByTestId("btn-request-increase-other"));
  fireEvent.change(screen.getByTestId("input-req-amount"), { target: { value: "500000" } });
  fireEvent.change(screen.getByTestId("input-req-reason"), { target: { value: "Belanja kebersihan bulan ini" } });
  await act(async () => { fireEvent.click(screen.getByTestId("btn-submit-request")); });
  expect(mockPost).toHaveBeenCalledWith("/outlet-budget/increase-requests", expect.objectContaining({ bucket: "other", budget_id: "b1", requested_amount: 500000 }));
});

test("tanpa izin meminta tambahan → tombolnya tidak ada", async () => {
  mockPerms = [];
  await buka();
  expect(screen.getByTestId("obt-breakdown")).toBeInTheDocument();
  ["other", "kdo", "bdo", "fdo"].forEach((k) => expect(screen.queryByTestId(`btn-request-increase-${k}`)).toBeNull());
});

test("sisa kartu tidak pernah lebih besar dari sisa total toko", async () => {
  mockPerms = [];
  await buka();
  expect([angka("hero-total-remaining"), angka("bucket-remaining-kdo"), angka("bucket-remaining-bdo")]).toEqual([7000000, 4000000, 800000]);
  cleanup();
  toko = { ...toko, monthly: { ...BULAN, pace: { ...BULAN.pace, combined: { ...sel(10000000, 10500000), remaining: 0, status: "red" } } } };   // penguji: KDO masih "sisa", toko habis
  await buka();
  expect([angka("hero-total-remaining"), angka("bucket-remaining-kdo"), angka("bucket-remaining-fdo")]).toEqual([0, 0, 0]);
  expect(screen.getByTestId("bucket-card-kdo")).toHaveTextContent("dibatasi sisa total toko");
});

test("toko tanpa budget bulan ini: manajer bisa memintanya, lalu melihat bahwa permintaannya menunggu", async () => {
  mockPerms = ["outlet_budget.request_increase"];
  toko = { ...toko, monthly: null };
  await buka();
  expect(screen.getByTestId("no-budget-card")).toHaveTextContent(/Budget \S+ \d{4} belum ditetapkan/);
  fireEvent.click(screen.getByTestId("btn-request-first-budget"));
  fireEvent.change(screen.getByTestId("input-req-amount"), { target: { value: "20000000" } });
  fireEvent.change(screen.getByTestId("input-req-reason"), { target: { value: "Belanja toko sebulan penuh" } });
  const bulan = todayJakartaISO().slice(0, 7);
  permintaan = [{ id: "r1", outlet_id: "o1", new_budget: true, status: "pending", period_key: bulan, requested_amount: 20000000 }];
  await act(async () => { fireEvent.click(screen.getByTestId("btn-submit-request")); });
  expect(mockPost).toHaveBeenCalledWith("/outlet-budget/increase-requests",
    expect.objectContaining({ outlet_id: "o1", budget_id: null, period_key: bulan, bucket: "combined", requested_amount: 20000000 }));
  expect(screen.getByTestId("no-budget-waiting")).toHaveTextContent("20.000.000 sudah dikirim");
  expect(screen.queryByTestId("btn-request-first-budget")).toBeNull();
});

test("tanpa budget: yang tidak berizin diarahkan ke manajer toko; tab mingguan menunjuk budget bulanan", async () => {
  mockPerms = [];
  toko = { ...toko, monthly: null };
  await buka();
  expect(screen.getByTestId("no-budget-card")).toHaveTextContent("Minta manajer toko");
  expect(screen.queryByTestId("btn-request-first-budget")).toBeNull();
  cleanup();
  toko = { ...toko, monthly: BULAN };
  await buka();
  fireEvent.mouseDown(screen.getByTestId("tab-weekly"));
  expect(screen.getByTestId("no-budget-card")).toHaveTextContent("memakai budget bulanan");
});
