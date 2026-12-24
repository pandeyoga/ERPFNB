/** Pencarian menu (M-214): staf dapur menemukan Daily Orders lewat "order", "bahan", atau "pesan". */
import { fireEvent, render, screen } from "@testing-library/react";
import GlobalSearch from "../GlobalSearch";

let mockPerms = [];
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: () => new Promise(() => {}) }, unwrap: (r) => r.data.data }));
const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate }), { virtual: true });

const cari = (kata) => fireEvent.change(screen.getByRole("textbox"), { target: { value: kata } });

test.each(["order", "bahan", "Pesan"])("staf dapur mencari %s → Daily Orders", (kata) => {
  mockPerms = ["outlet.kdo.create", "inventory.view", "search.global.use"];
  render(<GlobalSearch open onClose={() => {}} />);
  cari(kata);
  fireEvent.click(screen.getByText("Daily Orders"));
  expect(mockNavigate).toHaveBeenCalledWith("/outlet/daily-orders");
});

test("tanpa izin pesanan → tidak ditawarkan", () => {
  mockPerms = ["finance.ap.read"];
  render(<GlobalSearch open onClose={() => {}} />);
  cari("bahan");
  expect(screen.queryByText("Daily Orders")).toBeNull();
});
