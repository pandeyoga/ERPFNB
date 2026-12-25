/** Reservasi staf (uji lapangan IJ no. 9 dan 10): Tidak Hadir bertanya dulu dan baru bisa pada harinya; pembatalan
 * menyebut nasib DP apa adanya. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import ReservationList from "../ReservationListPkg";

const mockPost = jest.fn();
const mockDelete = jest.fn();
let mockRow;
let mockWaActive;
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { success: true, data: url === "/reservations"
      ? { items: [mockRow], meta: { total: 1, status_counts: {}, whatsapp_active: mockWaActive } } : mockRow } }),
    post: (...a) => mockPost(...a), delete: (...a) => mockDelete(...a),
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
  mockWaActive = true;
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

test("kabar WhatsApp ke tamu (M-258): sebab gagal terlihat, bisa dikirim ulang, dan alasan batal wajib", async () => {
  mockUser.permissions = ["outlet.daily_orders", "reservations.manage"];
  mockRow.guest_message = { id: "m-1", event: "confirmed", status: "failed", error: "Kuota pesan WhatsApp habis.", at: "2026-12-25T03:00:00+00:00" };
  mockPost.mockResolvedValue({ data: { success: true, data: { success: true, message: "Pesan sudah dikirim ke WhatsApp tamu.",
    guest_message: { id: "m-2", event: "confirmed", status: "sent", error: null, at: "2026-12-25T03:05:00+00:00" } } } });
  render(<ReservationList />);
  const line = await screen.findByTestId("guest-message");
  expect(line).toHaveTextContent("Kabar konfirmasi gagal terkirim. Kuota pesan WhatsApp habis. Hubungi tamunya langsung.");
  fireEvent.click(screen.getByTestId("btn-resend-guest-message"));
  await waitFor(() => expect(screen.getByTestId("guest-message")).toHaveTextContent("terkirim lewat WhatsApp, 25 Des 2026 10:05"));
  expect(mockPost).toHaveBeenCalledWith("/reservations/r-1/notify");
  fireEvent.click(screen.getByRole("button", { name: "Batalkan" }));
  await waitFor(() => expect(mockPrompt).toHaveBeenCalled());
  expect(mockPrompt.mock.calls[0][0].required).not.toBe(false);
});

test("WhatsApp belum aktif: dikatakan apa adanya; tanpa izin kelola tidak ada tombol kirim", async () => {
  mockUser.permissions = ["outlet.daily_orders", "reservations.read"];
  mockWaActive = false;
  mockRow.guest_message = { id: "m-1", event: "received", status: "not_configured", at: "2026-12-25T03:00:00+00:00" };
  render(<ReservationList />);
  expect(await screen.findByTestId("reservation-wa-off")).toHaveTextContent("WhatsApp belum aktif");
  expect(await screen.findByTestId("guest-message")).toHaveTextContent("tamu belum dikabari");
  expect(screen.queryByTestId("btn-resend-guest-message")).toBeNull();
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

test("daftar memberi tanda bila tamu belum dikabari (S2); reservasi yang sudah lewat tidak", async () => {
  const failed = { id: "m-1", event: "changed", status: "failed", error: "Kuota pesan WhatsApp habis.", at: "2026-12-25T03:00:00+00:00" };
  mockRow.guest_message = failed;
  const { unmount } = render(<ReservationList />);
  expect((await screen.findAllByTestId("guest-message-flag-r-1"))[0]).toHaveTextContent("Tamu belum dikabari");
  unmount();
  mockRow.reservation_date = "2026-12-24";
  render(<ReservationList />);
  await screen.findByTestId("detail-no-show");
  expect(screen.queryAllByTestId("guest-message-flag-r-1")).toHaveLength(0);
});

test("hapus reservasi: dialog menyebut tamunya dikabari, dan kabar yang gagal menjadi peringatan (R3)", async () => {
  const warn = jest.spyOn(toast, "warning").mockImplementation(() => {});
  mockConfirm.mockResolvedValue(true);
  mockDelete.mockResolvedValue({ data: { success: true, data: { guest_message: {
    id: "m-9", event: "cancelled", status: "failed", error: "Kuota pesan WhatsApp habis." } } } });
  render(<ReservationList />);
  fireEvent.click(await screen.findByTestId("btn-delete-reservation"));
  await waitFor(() => expect(warn).toHaveBeenCalled());
  expect(mockConfirm.mock.calls[0][0].description).toMatch(/Sari akan dikabari lewat WhatsApp bahwa reservasinya dibatalkan/);
  expect(mockDelete).toHaveBeenCalledWith("/reservations/r-1");
  expect(warn.mock.calls[0]).toEqual(["Reservasi dihapus", expect.objectContaining({
    description: "Kabar pembatalan gagal terkirim. Kuota pesan WhatsApp habis. Hubungi tamunya langsung. Nomornya 0812." })]);
  warn.mockRestore();
});
