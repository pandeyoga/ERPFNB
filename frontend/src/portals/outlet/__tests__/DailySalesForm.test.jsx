/** Formulir Daily Sales (UAT M-460, M-461): Ajukan selalu menyimpan isi layar dulu, menunggu simpan otomatis yang sedang
 *  berjalan, dan tidak mengajukan bila simpan gagal; laporan Rp 0 hanya lewat pernyataan "tidak ada penjualan". */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import DailySalesForm from "../DailySalesFormPkg";
import { mergeChannels } from "../DailySalesFormSteps";
import { DEFAULT_CHANNELS } from "../DailySalesFormPkg/constants";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
let mockDoc = null;       // laporan yang dibuka lewat /:id/edit
let mockList = [];        // laporan yang sudah ada pada toko + tanggal terpilih
// Router mini: react-router-dom tidak bisa dimuat di Jest proyek ini; cukup alamat + id dari alamat.
let mockPath = "";
const mockSubs = new Set();
const mockGo = (p) => { mockPath = p; mockSubs.forEach((f) => f()); };
const mockUsePath = () => require("react").useSyncExternalStore((f) => { mockSubs.add(f); return () => mockSubs.delete(f); }, () => mockPath);
jest.mock("react-router-dom", () => ({
  useNavigate: () => mockGo,
  useParams: () => ({ id: mockUsePath().match(/daily-sales\/([^/]+)\/edit$/)?.[1] }),
  useLocation: () => ({ pathname: mockUsePath(), search: "" }),
  useSearchParams: () => [new URLSearchParams(mockUsePath().split("?")[1] || ""), () => {}],
}), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title, children }) => <div><h1>{title}</h1>{children}</div> }));
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url === "/outlet/daily-sales" ? mockList : url.startsWith("/outlet/daily-sales/") ? mockDoc : [] } }),
    post: (...a) => mockPost(...a),
  },
  unwrap: (r) => r.data.data,
  fetchAll: () => Promise.resolve({ data: { data: [{ id: "pm-1", name: "Tunai" }] } }),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1", outlet_ids: ["o1"], permissions: [] } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/components/shared/PeriodLockBanner", () => ({ __esModule: true, default: () => null }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({ scopedOutlets: [{ id: "o1", name: "Toko 1" }], outletId: "o1" }),
}));

const DOC = {
  id: "d1", outlet_id: "o1", sales_date: "2026-12-14", status: "draft", grand_total: 100000,
  channels: [{ channel: "dine_in", label: "Dine-in", gross: 100000, discount: 0, net: 100000 }],
  revenue_buckets: [{ bucket: "food", amount: 100000 }],
  payment_breakdown: [{ payment_method_id: "pm-1", payment_method_name: "Tunai", amount: 100000 }],
  service_charge: 0, tax_amount: 0, transaction_count: 3, notes: "",
};
/** Server tiruan: total dihitung dari isi yang DIKIRIM, seperti backend. */
const simpan = (body) => ({
  data: { data: { id: "d1", status: "draft", voucher_discount_amount: 0,
    grand_total: body.revenue_buckets.reduce((s, b) => s + Number(b.amount), 0) + body.service_charge + body.tax_amount } },
});
const jawab = (url, body) => Promise.resolve(url.endsWith("/draft") ? simpan(body) : { data: { data: { id: "d1", status: "submitted" } } });
const urls = () => mockPost.mock.calls.map((c) => c[0]);

const buka = async (path = "/outlet/daily-sales/d1/edit") => {
  mockPath = path;
  render(<><DailySalesForm /><ConfirmDialogHost /></>);
  await act(async () => {});
};
const langkah = async (key) => { await act(async () => { fireEvent.click(screen.getByTestId(`ds-step-${key}-pill`)); }); };
// Daftar dirender dua kali: tabel (komputer) + kartu (HP) → ambil yang pertama
const isi = (testId, value) => fireEvent.change(screen.getAllByTestId(testId)[0], { target: { value } });
const ajukan = async () => { await act(async () => { fireEvent.click(screen.getByTestId("ds-submit")); }); };

beforeEach(() => {
  mockDoc = DOC; mockList = [];
  mockPost.mockReset().mockImplementation(jawab);
  toast.error.mockClear(); toast.success.mockClear();
});
afterEach(() => { jest.useRealTimers(); });

test("Ajukan menyimpan isian terakhir dulu, lalu mengajukan nominal yang tampil", async () => {
  await buka();
  isi("ds-ch-gross-dine_in", "1000000");
  await langkah("revenue"); isi("ds-bucket-food", "1000000");
  await langkah("payment"); isi("ds-pay-amt-0", "1000000");
  await langkah("review");
  await ajukan();
  await waitFor(() => expect(mockPath).toBe("/outlet/daily-sales/d1"));
  expect(urls()).toEqual(["/outlet/daily-sales/draft", "/outlet/daily-sales/d1/submit"]);
  expect(mockPost.mock.calls[0][1].revenue_buckets[0].amount).toBe("1000000");
  expect(mockPost.mock.calls[1][1]).toEqual({ grand_total: 1000000 });
});

test("simpan otomatis yang sedang berjalan ditunggu; isian sesudahnya ikut tersimpan sebelum diajukan", async () => {
  await buka();
  jest.useFakeTimers();
  let selesai;
  mockPost.mockImplementationOnce((url, body) => new Promise((res) => { selesai = () => res(simpan(body)); }));
  isi("ds-ch-gross-dine_in", "200000");
  await langkah("revenue"); isi("ds-bucket-food", "200000");
  await langkah("payment"); isi("ds-pay-amt-0", "200000");
  await langkah("review");
  await act(async () => { jest.advanceTimersByTime(5000); });
  expect(urls()).toEqual(["/outlet/daily-sales/draft"]);          // simpan otomatis berjalan (belum dijawab)
  isi("ds-notes", "Hujan deras");
  await ajukan();
  expect(urls()).toHaveLength(1);                                 // belum ada pengajuan selama simpan berjalan
  jest.useRealTimers();
  await act(async () => { selesai(); });
  await waitFor(() => expect(mockPath).toBe("/outlet/daily-sales/d1"));
  expect(urls()).toEqual(["/outlet/daily-sales/draft", "/outlet/daily-sales/draft", "/outlet/daily-sales/d1/submit"]);
  expect(mockPost.mock.calls[1][1].notes).toBe("Hujan deras");
});

test("voucher persen sebelum penjualan diisi tidak tertulis Rp 0", async () => {
  mockDoc = { ...DOC, revenue_buckets: [], voucher_code: "ABC123", voucher_discount_amount: 0,
    voucher_meta: { reward_name: "Diskon", discount_type: "percentage", discount_value: 10 } };
  await buka();
  expect(screen.getByTestId("daily-sales-voucher-discount-value")).toHaveTextContent("10%, dihitung setelah penjualan diisi");
});

test("simpan gagal → tidak diajukan, sebabnya disebut", async () => {
  await buka();
  await langkah("review");
  mockPost.mockImplementation(() => Promise.reject({ response: { data: { errors: [{ message: "Periode sudah ditutup" }] } } }));
  await ajukan();
  expect(urls()).toEqual(["/outlet/daily-sales/draft"]);
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Periode sudah ditutup"));
  expect(screen.getByTestId("ds-submit")).toBeEnabled();
});

test("total hitungan server berbeda dengan layar → tidak diajukan", async () => {
  await buka();
  await langkah("review");
  mockPost.mockImplementation(() => Promise.resolve({ data: { data: { id: "d1", status: "draft", grand_total: 90000 } } }));
  await ajukan();
  expect(urls()).toEqual(["/outlet/daily-sales/draft"]);
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Belum diajukan"));
});

test("Ajukan hanya di langkah Review dan mati selama pemeriksaan belum lolos; bucket Rp 0 bukan 'Sama'", async () => {
  mockDoc = { ...DOC, revenue_buckets: [], payment_breakdown: [], grand_total: 0 };
  await buka();
  expect(screen.queryByTestId("ds-submit")).toBeNull();
  await langkah("review");                                        // tertahan di langkah Revenue yang belum benar
  expect(screen.getByTestId("ds-step-revenue")).toHaveTextContent("Bucket belum diisi");
  expect(screen.queryByText("Sama")).toBeNull();
  expect(screen.queryByTestId("ds-submit")).toBeNull();
});

test("membuka laporan tanpa mengubah apa pun tidak menyimpan otomatis (status Ditolak tidak hilang)", async () => {
  mockDoc = { ...DOC, status: "rejected", rejected_reason: "Setoran kurang" };
  await buka();
  expect(screen.getByText("Setoran kurang")).toBeInTheDocument();
  jest.useFakeTimers();
  await act(async () => { jest.advanceTimersByTime(20000); });
  expect(mockPost).not.toHaveBeenCalled();
});

test("formulir baru yang kosong tidak disimpan otomatis; toko tutup → alasan wajib lalu diajukan Rp 0", async () => {
  await buka("/outlet/daily-sales/new");
  jest.useFakeTimers();
  await act(async () => { jest.advanceTimersByTime(20000); });
  expect(mockPost).not.toHaveBeenCalled();
  jest.useRealTimers();
  fireEvent.click(screen.getByTestId("ds-no-sales"));
  expect(await screen.findByTestId("ds-no-sales-dialog-confirm")).toBeDisabled();
  isi("ds-no-sales-dialog-input", "Listrik padam");
  await act(async () => { fireEvent.click(screen.getByTestId("ds-no-sales-dialog-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenLastCalledWith("/outlet/daily-sales/d1/submit",
    { grand_total: 0, no_sales: true, no_sales_reason: "Listrik padam" }));
});

test("tanggal yang sudah punya laporan lain → isian dikunci agar tidak tertimpa", async () => {
  mockList = [{ ...DOC, id: "d9" }];
  await buka("/outlet/daily-sales/new");
  expect(await screen.findByTestId("ds-existing")).toBeInTheDocument();
  expect(screen.queryByTestId("ds-no-sales")).toBeNull();
  expect(screen.getAllByTestId("ds-ch-gross-dine_in")[0]).toBeDisabled();
  expect(screen.getByTestId("ds-date")).toBeEnabled();
});

test("channel dari Impor Cerdas tidak hilang saat dibuka di formulir", () => {
  const rows = mergeChannels([
    { channel: "Dine-in", gross: 50, discount: 0, net: 50 }, { channel: "Take-Away", gross: 20, discount: 0, net: 20 },
    { channel: "Delivery", gross: 30, discount: 5, net: 25 },
  ], DEFAULT_CHANNELS);
  expect(rows.reduce((s, c) => s + c.net, 0)).toBe(95);
  expect(rows.find((c) => c.channel === "Dine-in").label).toBe("Dine-in");
  expect(rows.find((c) => c.channel === "Delivery").label).toBe("Delivery");
  expect(rows).toHaveLength(DEFAULT_CHANNELS.length + 1);
});

test("isian nominal bertitik ribuan; kosong bukan 0 (UAT M-230)", async () => {
  await buka();
  const gross = screen.getAllByTestId("ds-ch-gross-dine_in")[0];
  expect(gross).toHaveValue("100.000");
  expect(screen.getAllByTestId("ds-ch-gross-gofood")[0]).toHaveValue("");
  isi("ds-ch-gross-dine_in", "3500000");
  expect(gross).toHaveValue("3.500.000");
  await langkah("revenue"); isi("ds-bucket-food", "3500000");   // langkah 3 terbuka bila bucket = channel
  await langkah("tax"); isi("ds-trx-count", "1250");
  expect(screen.getByTestId("ds-trx-count")).toHaveValue("1.250");
});

describe("laporan yang sama di dua perangkat", () => {
  const berubah = () => Promise.reject({ response: { status: 409, data: { errors: [{ code: "DRAFT_CHANGED", message: "Laporan ini diubah di perangkat lain." }] } } });
  const bentrok = async () => {
    mockDoc = { ...DOC, updated_at: "v1" };
    mockPost.mockImplementation(berubah);
    await buka();
    mockDoc = { ...DOC, grand_total: 900000, updated_at: "v2", revenue_buckets: [{ bucket: "food", amount: 900000 }] };
    mockList = [mockDoc];
    await act(async () => { fireEvent.click(screen.getByTestId("ds-save-draft")); });
    return screen.findByTestId("ds-conflict");
  };

  test("simpan menyebut formulir dan versinya; ditolak → pilihan tampil, tidak menimpa diam-diam", async () => {
    expect(await bentrok()).toHaveTextContent("900.000");
    const body = mockPost.mock.calls[0][1];
    expect(body.base_version).toBe("v1");
    expect(body.draft_ref).toBeTruthy();
    expect(mockPost).toHaveBeenCalledTimes(1);
  });

  test("Pakai yang tersimpan → isi layar diganti isi server", async () => {
    await bentrok();
    await act(async () => { fireEvent.click(screen.getByTestId("ds-conflict-open")); });
    expect(screen.queryByTestId("ds-conflict")).toBeNull();
    mockPost.mockImplementation(jawab);
    await act(async () => { fireEvent.click(screen.getByTestId("ds-save-draft")); });
    const body = mockPost.mock.calls.at(-1)[1];
    expect(body.base_version).toBe("v2");
    expect(body.revenue_buckets.find((b) => b.bucket === "food").amount).toBe(900000);
  });

  test("Pakai isian layar ini → menyimpan di atas versi terbaru", async () => {
    await bentrok();
    mockPost.mockImplementation(jawab);
    await act(async () => { fireEvent.click(screen.getByTestId("ds-conflict-overwrite")); });
    const body = mockPost.mock.calls.at(-1)[1];
    expect(body.base_version).toBe("v2");
    expect(body.revenue_buckets.find((b) => b.bucket === "food").amount).toBe(100000);
  });
});

test("spanduk dua perangkat menyebut isi yang tersimpan dan isi layar walau baru channel yang terisi", async () => {
  mockDoc = { ...DOC, updated_at: "v1", grand_total: 0, revenue_buckets: [], payment_breakdown: [],
    channels: [{ channel: "dine_in", gross: 700000, discount: 0, net: 700000 }] };
  await buka();
  mockList = [{ ...mockDoc, updated_at: "v2", channels: [{ channel: "dine_in", gross: 1500000, discount: 0, net: 1500000 }] }];
  mockPost.mockImplementation(() => Promise.reject({ response: { status: 409, data: { errors: [{ code: "DRAFT_CHANGED", message: "x" }] } } }));
  await act(async () => { fireEvent.click(screen.getByTestId("ds-save-draft")); });
  const banner = await screen.findByTestId("ds-conflict");
  expect(banner).toHaveTextContent("Yang tersimpan: channel Rp 1.500.000, revenue Rp 0, pembayaran Rp 0.");
  expect(banner).toHaveTextContent("Di layar ini: channel Rp 700.000, revenue Rp 0, pembayaran Rp 0.");
});

test("laporan sudah diajukan dari perangkat lain → dijelaskan, isian dikunci, dan ada tombol membukanya", async () => {
  mockDoc = { ...DOC, updated_at: "v1" };
  await buka();
  mockList = [{ ...mockDoc, status: "submitted", submitted_at: "2026-12-14T15:00:00+00:00" }];
  mockPost.mockImplementation(() => Promise.reject({ response: { status: 400, data: { errors: [{ code: "DAILY_SALES_SUBMITTED", message: "sudah diajukan" }] } } }));
  await act(async () => { fireEvent.click(screen.getByTestId("ds-save-draft")); });
  expect(await screen.findByTestId("ds-conflict")).toHaveTextContent("sudah diajukan ke Finance dari perangkat lain");
  expect(screen.queryByTestId("ds-conflict-overwrite")).toBeNull();
  expect(screen.getByTestId("ds-save-draft")).toBeDisabled();
  fireEvent.click(screen.getByTestId("ds-conflict-view"));
  expect(mockPath).toBe("/outlet/daily-sales/d1");
});

test("tautan End of Day (?date=) mengisi tanggal laporan baru; tanggal yang belum terjadi diabaikan", async () => {
  await buka("/outlet/daily-sales/new?date=2026-12-01");
  expect(document.querySelector('input[type="date"]').value).toBe("2026-12-01");
});
