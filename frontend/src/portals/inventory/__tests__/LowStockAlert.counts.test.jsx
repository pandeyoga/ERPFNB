/** M-172: kartu Critical/Low memakai hitungan server atas semua baris; semua baris bisa dibuka lewat halaman; saringan
 *  sesuai kartu. M-175: jumlah tanpa pembulatan. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import LowStockAlert from "../LowStockAlert";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() }, unwrap: (r) => r?.data?.data ?? null }));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), warning: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true, user: {} }) }));
const mockScope = { scopedOutlets: [], outletId: "", setOutletId: () => {}, allLabel: "Semua toko" };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => mockScope }));

jest.setTimeout(20000);                         // 268 baris, mesin CI lambat
const N = 268;
const items = Array.from({ length: N }, (_, i) => {
  const low = i >= 200;                          // 200 habis, 68 rendah
  return { item_id: `b${i}`, item_name: `Barang ${i}`, item_code: `B${i}`, outlet_id: "o1", outlet_name: "Toko A", unit: "kg",
    qty: low ? 2.125 : 0, par_level: 5.5, par_source: "auto", deficit: low ? 3.375 : 5.5, suggested_reorder: 6, severity: low ? "low" : "critical" };
});
beforeEach(() => mockGet.mockReset().mockResolvedValue({ data: { data: { outlets: [], items, total_below: N, critical: 200, low: 68 } } }));

const barisTampil = () => document.querySelectorAll("tbody tr[data-testid^='low-row-']").length;

test("kartu sesuai server dan setiap baris bisa dibuka", async () => {
  render(<LowStockAlert />);
  await screen.findByTestId("low-row-pager");
  expect(screen.getByTestId("low-tile-total")).toHaveTextContent("268");
  expect(screen.getByTestId("low-tile-critical")).toHaveTextContent("200");
  expect(screen.getByTestId("low-tile-low")).toHaveTextContent("68");
  expect(screen.getByTestId("low-row-pager")).toHaveTextContent("Menampilkan 1–50 dari 268");
  expect(barisTampil()).toBe(50);
  for (let i = 0; i < 5; i += 1) fireEvent.click(screen.getByTestId("low-row-pager-next"));
  expect(screen.getByTestId("low-row-pager")).toHaveTextContent("Menampilkan 251–268 dari 268");
  expect(barisTampil()).toBe(18);
  expect(screen.getByTestId("low-row-pager-next")).toBeDisabled();
});

test("saringan Low menampilkan baris yang dihitung kartu, dengan desimal utuh", async () => {
  render(<LowStockAlert />);
  await screen.findByTestId("low-row-pager");
  fireEvent.click(screen.getByTestId("low-row-pager-next"));
  fireEvent.click(screen.getByTestId("low-sev-low"));
  expect(screen.getByTestId("low-row-pager")).toHaveTextContent("Menampilkan 1–50 dari 68");
  const r = within(screen.getByTestId("low-row-b200-o1"));
  expect(r.getByText("2,125")).toBeTruthy();
  expect(r.getByText("3,375")).toBeTruthy();
});

test("mengurutkan kolom berlaku untuk semua baris, bukan hanya halaman yang terbuka", async () => {
  render(<LowStockAlert />);
  await screen.findByTestId("low-row-pager");
  fireEvent.click(screen.getByTestId("low-row-sort-qty"));
  fireEvent.click(screen.getByTestId("low-row-sort-qty"));       // terbesar dulu
  expect(screen.getByTestId("low-row-b200-o1")).toBeTruthy();
});

test("pilih semua mencakup semua halaman", async () => {
  render(<LowStockAlert />);
  await screen.findByTestId("low-row-pager");
  fireEvent.click(screen.getAllByTestId("low-select-all")[0]);
  expect(screen.getByTestId("low-tile-selected")).toHaveTextContent("268");
});
