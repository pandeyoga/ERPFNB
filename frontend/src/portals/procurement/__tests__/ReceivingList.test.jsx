/** M-160: Barang Datang — daftar PO yang ditunggu di lokasi pengguna, menunya untuk gudang & manajer toko saja. */
import { fireEvent, render, screen } from "@testing-library/react";
import ReceivingList from "../ReceivingList";
import { flattenNavItems } from "@/lib/unifiedNav";

const mockNavigate = jest.fn();
const mockList = jest.fn();
let mockUser = { permissions: ["inventory.balance.read", "procurement.gr.receive"] };
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate, Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("@/hooks/useListQuery", () => ({ usePaginatedList: (...a) => mockList(...a) }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));

const rows = [{ id: "po1", doc_no: "PO-1", vendor_name: "Pemasok Uji", outlet_name: "Toko Uji", expected_delivery_date: "2020-01-01",
  items: [{ name: "Beras", qty: 10, unit: "kg" }], item_count: 3 }];

beforeEach(() => {
  jest.clearAllMocks();
  mockList.mockReturnValue({ data: { data: rows, meta: { total: 1 } }, isLoading: false, refetch: jest.fn() });
});

test("memilih PO membuka formulir penerimaan di portal yang sama", () => {
  render(<ReceivingList basePath="/outlet/receiving" />);
  expect(screen.getAllByText("Beras 10 kg, dan 2 barang lain").length).toBeGreaterThan(0);
  expect(screen.getAllByText(/Terlambat \d+ hari/).length).toBeGreaterThan(0);
  expect(screen.getByTestId("receiving-history")).toHaveAttribute("href", "/procurement/gr");
  fireEvent.click(screen.getAllByTestId("receiving-open-po1")[0]);
  expect(mockNavigate).toHaveBeenCalledWith("/outlet/receiving/new?po=po1");
});

test("kosong menjelaskan apa yang dilakukan bila barang datang tanpa PO; gagal memuat bisa diulang", () => {
  mockList.mockReturnValue({ data: { data: [], meta: { total: 0 } }, isLoading: false, refetch: jest.fn() });
  const { unmount } = render(<ReceivingList basePath="/inventory/receiving" />);
  expect(screen.getAllByText(/Barang tiba tanpa PO: hubungi bagian pembelian/).length).toBeGreaterThan(0);
  unmount();
  const refetch = jest.fn();
  mockList.mockReturnValue({ error: new Error("x"), isLoading: false, refetch });
  render(<ReceivingList basePath="/inventory/receiving" />);
  fireEvent.click(screen.getAllByText("Coba lagi")[0]);
  expect(refetch).toHaveBeenCalled();
});

test("menu tampil untuk gudang dan manajer toko, tidak untuk staf dapur", () => {
  const paths = (permissions) => Object.values(flattenNavItems({ permissions })).map((i) => i.path).filter((p) => p.endsWith("/receiving"));
  expect(paths(["inventory.balance.read", "procurement.gr.receive"])).toEqual(["/inventory/receiving"]);
  expect(paths(["outlet.daily_sales.read", "procurement.gr.receive"])).toEqual(["/outlet/receiving"]);
  expect(paths(["outlet.kdo.create"])).toEqual([]);
});
