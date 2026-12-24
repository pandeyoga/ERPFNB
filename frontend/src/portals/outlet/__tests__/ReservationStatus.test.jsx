/** Reservasi staf (uji lapangan IJ no. 9 dan 10): Tidak Hadir bertanya dulu dan baru bisa pada harinya; pembatalan
 * menyebut nasib DP apa adanya. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import ReservationList from "../ReservationListPkg";

const mockPost = jest.fn();
let mockRow;
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { success: true, data: url === "/reservations"
      ? { items: [mockRow], meta: { total: 1, status_counts: {} } } : mockRow } }),
    post: (...a) => mockPost(...a),
  },
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => () => {},
  useLocation: () => mockLocation,
}), { virtual: true });
const mockLocation = { pathname: "/outlet/reservations", search: "?open=r-1", state: null };
jest.mock("@/lib/format", () => ({ ...jest.requireActual("@/lib/format"), todayJakartaISO: () => "2026-12-25" }));
jest.mock("../OutletScopeContext", () => ({ useOutletScopeCtx: () => mockScope }));
const mockScope = { outletId: "", scopedOutlets: [], allOutlets: [], loaded: true };
const mockUser = { permissions: [] };
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../ReservationListPkg/DepositPanel", () => ({ __esModule: true, default: () => null }));
const mockConfirm = jest.fn();
const mockPrompt = jest.fn();
jest.mock("@/components/shared/confirmDialog", () => ({
  confirmDialog: (...a) => mockConfirm(...a), promptDialog: (...a) => mockPrompt(...a),
}));

beforeEach(() => {
  mockPost.mockReset().mockResolvedValue({ data: { success: true } });
  mockConfirm.mockReset().mockResolvedValue(false);
  mockPrompt.mockReset().mockResolvedValue(null);
  mockRow = { id: "r-1", reservation_date: "2026-12-25", reservation_time: "19:00", customer_name: "Sari", customer_phone: "0812",
    pax: 2, status: "confirmed", source: "phone", deposit_status: "paid", deposit_amount: 300000 };
});

test("Tidak Hadir ditanya dulu; batal = tidak ada perubahan", async () => {
  render(<ReservationList />);
  fireEvent.click(await screen.findByTestId("detail-no-show"));
  await waitFor(() => expect(mockConfirm).toHaveBeenCalled());
  expect(mockConfirm.mock.calls[0][0].description).toMatch(/tidak bisa dikembalikan.*tidak otomatis hangus/);
  expect(mockPost).not.toHaveBeenCalled();
  mockConfirm.mockResolvedValue(true);
  fireEvent.click(screen.getByTestId("detail-no-show"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/reservations/r-1/status", { status: "no_show", reason: undefined }));
});

test("Tidak Hadir belum bisa sebelum harinya", async () => {
  mockRow.reservation_date = "2026-12-27";
  render(<ReservationList />);
  expect(await screen.findByTestId("detail-no-show")).toBeDisabled();
});

test("pembatalan tidak menjanjikan DP kembali otomatis", async () => {
  render(<ReservationList />);
  fireEvent.click(await screen.findByRole("button", { name: "Batalkan" }));
  await waitFor(() => expect(mockPrompt).toHaveBeenCalled());
  const text = mockPrompt.mock.calls[0][0].description;
  expect(text).toMatch(/Rp\s?300\.000 belum dikembalikan otomatis.*Menunggu Pengembalian/);
});

test("Buat dan Edit hanya tampil bagi yang berhak membukanya", async () => {
  mockUser.permissions = ["outlet.daily_orders", "reservations.read"];
  const { unmount } = render(<ReservationList />);
  await screen.findByTestId("detail-no-show");
  expect(screen.queryByTestId("btn-new-reservation")).toBeNull();
  expect(screen.queryByTestId("btn-edit-reservation")).toBeNull();
  unmount();
  mockUser.permissions = ["outlet.daily_orders", "reservations.manage"];
  render(<ReservationList />);
  expect(await screen.findByTestId("btn-edit-reservation")).toBeInTheDocument();
  expect(screen.getByTestId("btn-new-reservation", { hidden: true })).toBeInTheDocument();
});
