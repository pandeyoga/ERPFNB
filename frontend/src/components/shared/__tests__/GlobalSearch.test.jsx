/** Pencarian menu (M-214): staf dapur menemukan Daily Orders lewat "order", "bahan", atau "pesan". */
import { act, fireEvent, render, screen } from "@testing-library/react";
import GlobalSearch from "../GlobalSearch";

let mockPerms = [];
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r.data.data }));
const mockNavigate = jest.fn();
const mockGet = jest.fn(() => new Promise(() => {}));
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

test("hasil data hanya ditawarkan bila halamannya bisa dibuka", async () => {
  jest.useFakeTimers();
  mockGet.mockResolvedValue({ data: { data: { items: [{ id: "i1", name: "Gula Aren" }], vendors: [{ id: "v1", name: "Gula Jaya" }] } } });
  const hasil = async (perms) => {
    mockPerms = perms;
    const { unmount } = render(<GlobalSearch open onClose={() => {}} />);
    cari("gula");
    await act(async () => { jest.advanceTimersByTime(600); });
    const ada = !!screen.queryByText("Gula Aren") && !!screen.queryByText("Gula Jaya");
    unmount();
    return ada;
  };
  expect(await hasil(["outlet.kdo.create", "search.global.use"])).toBe(false);
  expect(await hasil(["*"])).toBe(true);
  jest.useRealTimers();
});
