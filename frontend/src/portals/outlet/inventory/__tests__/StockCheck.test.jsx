/** Cek stok toko (M-173, M-174, M-175): status & batas minimum dari server (bukan batas 10 untuk semua barang), jumlah
 *  kartu dari semua baris, barang habis tetap tampil, desimal utuh. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import StockCheck from "../StockCheck";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) },
  unwrap: (r) => r?.data?.data ?? null, unwrapError: (e) => String(e?.message || e),
}));
jest.mock("react-router-dom", () => ({ Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
let mockUser;
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockScope = { scopedOutlets: [{ id: "o1", name: "Toko A" }], outletId: "o1", currentOutlet: { id: "o1", name: "Toko A" } };
jest.mock("../../OutletScopeContext", () => ({ useOutletScopeCtx: () => mockScope }));

const row = (id, qty, par, status, unit = "kg") => ({
  item_id: id, item_name: id, outlet_id: "o1", outlet_name: "Toko A", unit, qty, par_level: par, status, last_unit_cost: 1000, total_value: qty * 1000,
});
const ROWS = [row("Susu", 0, 20, "critical", "liter"), row("Tepung", 12.5, 50, "low"), row("Vanili", 0.25, 0.1, "ok")];

beforeEach(() => {
  mockUser = { permissions: ["inventory.balance.read", "outlet.opname.execute"] };
  mockGet.mockReset().mockImplementation(() => Promise.resolve({ data: {
    data: ROWS, meta: { total: 230, page: 1, per_page: 100, summary: { items: 230, critical: 9, low: 31, total_value: 5000 } } } }));
});

const baris = (id) => within(screen.getByTestId(`stock-check-row-${id}-o1`));

test("status mengikuti batas minimum tiap barang; jumlah desimal tidak dibulatkan", async () => {
  render(<StockCheck />);
  await screen.findByTestId("stock-check-row-Tepung-o1");
  expect(baris("Susu").getByText("Habis")).toBeTruthy();
  expect(baris("Tepung").getByText("Rendah")).toBeTruthy();      // 12,5 kg > 10, tetapi batasnya 50
  expect(baris("Tepung").getByText("12,5")).toBeTruthy();
  expect(baris("Tepung").getByText("50")).toBeTruthy();
  expect(baris("Vanili").getByText("Cukup")).toBeTruthy();       // 0,25 kg < 10, tetapi batasnya 0,1
  expect(baris("Vanili").getByText("0,25")).toBeTruthy();
});

test("kartu memakai hitungan server atas semua baris, bukan hanya halaman ini", async () => {
  render(<StockCheck />);
  await screen.findByTestId("stock-check-row-Tepung-o1");
  expect(screen.getByTestId("stock-kpi-total")).toHaveTextContent("230");
  expect(screen.getByTestId("stock-kpi-low")).toHaveTextContent("40");
  expect(screen.getByTestId("stock-kpi-low")).toHaveTextContent("9 habis");
  expect(screen.getByTestId("stock-check-pager")).toHaveTextContent("Menampilkan 1–3 dari 230");
});

test("ketuk kartu perlu dibeli → hanya barang di bawah batas; pencarian & halaman diminta ke server", async () => {
  render(<StockCheck />);
  await screen.findByTestId("stock-check-row-Tepung-o1");
  await act(async () => { fireEvent.click(screen.getByTestId("stock-check-pager-next")); });
  await waitFor(() => expect(mockGet.mock.calls.at(-1)[1].params).toMatchObject({ outlet_id: "o1", page: 2 }));
  await act(async () => { fireEvent.click(screen.getByTestId("stock-kpi-low")); });
  await waitFor(() => expect(mockGet.mock.calls.at(-1)[1].params).toMatchObject({ status: "below", page: 1 }));
  fireEvent.change(screen.getByTestId("stock-check-search"), { target: { value: "tepung" } });
  await waitFor(() => expect(mockGet.mock.calls.at(-1)[1].params).toMatchObject({ search: "tepung", status: "below", page: 1 }));
  expect(mockGet.mock.calls.every(([url]) => url === "/inventory/stock-check")).toBe(true);
});

test("gagal memuat → pesan dan tombol coba lagi, bukan 'belum ada data stok'", async () => {
  mockGet.mockRejectedValueOnce(new Error("Jaringan putus"));
  render(<StockCheck />);
  expect(await screen.findByText(/Jaringan putus/)).toBeTruthy();
  expect(screen.queryByText("Belum ada data stok")).toBeNull();
});

test("tombol Mulai Opname hanya untuk yang boleh menghitung: tim toko ya, dapur tidak (M-188)", async () => {
  const { unmount } = render(<StockCheck />);
  expect(await screen.findByTestId("stock-check-opname")).toBeInTheDocument();
  unmount();
  mockUser = { permissions: ["inventory.view"] };
  render(<StockCheck />);
  await screen.findByTestId("stock-check-refresh");
  expect(screen.queryByTestId("stock-check-opname")).toBeNull();
});
