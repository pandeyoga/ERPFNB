/** Kiriman antar toko di layar toko (M-196): toko tujuan melihat barang dalam perjalanan dan menghitungnya; pengirim tidak bisa
 *  menerima kirimannya sendiri; toko lain bisa dipilih sebagai tujuan walau di luar lingkup manajernya. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import StockTransfers from "../StockTransfers";

const mockGet = jest.fn();
let mockUser;
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() },
  unwrap: (r) => r?.data?.data ?? null, unwrapError: (e) => String(e) }));
jest.mock("react-router-dom", () => ({ Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockUser.permissions.includes(p), user: mockUser }) }));
const mockScope = { allOutlets: [{ id: "o1", name: "Toko A" }, { id: "o2", name: "Toko B" }], scopedOutlets: [{ id: "o2", name: "Toko B" }], outletId: "o2" };
jest.mock("../../OutletScopeContext", () => ({ useOutletScopeCtx: () => mockScope }));

const TRF = { id: "t1", doc_no: "TRF-1", status: "in_transit", from_outlet_id: "o1", to_outlet_id: "o2", created_by: "budi", sent_by: "budi", total_value: 200000,
  lines: [{ item_id: "i1", item_name: "Kopi", unit: "kg", qty: 1, total_cost: 200000 }] };
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });

beforeEach(() => {
  mockUser = { id: "sari", permissions: ["inventory.transfer.create", "inventory.transfer.send", "inventory.transfer.receive"] };
  mockGet.mockReset().mockImplementation((url) => Promise.resolve({ data: { data: url === "/inventory/transfers/t1"
    ? { ...TRF, shortage_limit_idr: 500000, viewer: { can_receive: true } } : [TRF] } }));
});

test("toko tujuan melihat barang dalam perjalanan lalu menghitungnya", async () => {
  render(<StockTransfers />);
  expect(await screen.findByTestId("transfers-incoming")).toHaveTextContent("Toko A");
  await klik("transfers-incoming-receive-t1");
  expect(screen.getByTestId("trf-receive-dialog")).toHaveTextContent("Kopi");
});

test("pengirim tidak ditawari menerima kirimannya sendiri", async () => {
  mockUser = { ...mockUser, id: "budi" };
  render(<StockTransfers />);
  await screen.findByTestId("transfers-new");
  await screen.findAllByText("TRF-1");
  expect(screen.queryByTestId("transfers-incoming")).toBeNull();
});

test("tanpa izin membuat: tidak ada tombol Buat Transfer", async () => {
  mockUser = { ...mockUser, permissions: ["inventory.transfer.receive"] };
  render(<StockTransfers />);
  await screen.findByTestId("transfers-incoming");
  expect(screen.queryByTestId("transfers-new")).toBeNull();
});
