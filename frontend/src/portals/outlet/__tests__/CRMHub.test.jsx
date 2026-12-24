/** Kasir tanpa izin membaca data member/reservasi: bagiannya tidak tampil (dulu tertulis "Total Member 0", "0 reservasi"). */
import { render, screen, waitFor } from "@testing-library/react";
import CRMHub from "../CRMHub";

const mockGet = jest.fn();
let mockPerms;
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("react-router-dom", () => ({ Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockImplementation((url) => (url === "/reservations"
    ? Promise.resolve({ data: { data: { items: [], meta: { total: 0 } } } }) : Promise.reject(new Error("gagal"))));
});

test("tanpa izin: panel & permintaannya tidak ada", async () => {
  mockPerms = ["outlet.daily_sales.read", "crm.view", "loyalty.read", "reservations.read"];
  render(<CRMHub />);
  await waitFor(() => expect(screen.getByTestId("kpi-reservasi-total")).toHaveTextContent("0"));
  expect(screen.queryByTestId("crm-loyalty-panel")).toBeNull();
  expect(screen.queryByTestId("kpi-loyalty-total")).toBeNull();
  expect(mockGet.mock.calls.every(([url]) => url === "/reservations")).toBe(true);
});

test("berizin tetapi gagal dimuat: strip, bukan 0", async () => {
  mockPerms = ["*"];
  render(<CRMHub />);
  await waitFor(() => expect(screen.getByTestId("crm-loyalty-panel")).toHaveTextContent("Total Member—"));
  expect(document.body).not.toHaveTextContent("Belum ada member terdaftar");
  expect(document.body).toHaveTextContent("Data member belum bisa dimuat");
});

test("kasir poin & voucher saja: hanya aksinya, tanpa permintaan yang pasti ditolak", async () => {
  mockPerms = ["outlet.daily_sales.read", "crm.view", "loyalty.read", "loyalty.transaction.create", "loyalty.redemption.create"];
  render(<CRMHub />);
  expect(await screen.findByTestId("qa-input-poin")).toBeInTheDocument();
  expect(screen.getByTestId("qa-voucher-redeem")).toBeInTheDocument();
  for (const id of ["crm-kpi-strip", "crm-reservation-panel", "crm-loyalty-panel", "qa-all-reservations"]) expect(screen.queryByTestId(id)).toBeNull();
  expect(mockGet).not.toHaveBeenCalled();
});
