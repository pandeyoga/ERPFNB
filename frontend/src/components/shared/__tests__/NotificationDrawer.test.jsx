/** Laci notifikasi digambar di <body>, bukan di dalam header. Header memakai backdrop-filter, sehingga elemen `fixed` di
 * dalamnya diukur terhadap header (tinggi 54px) dan isi laci terpotong. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import NotificationDrawer from "../NotificationDrawer";

// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn() }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: ["*"] } }) }));
jest.mock("@/lib/unifiedNav", () => ({ approvalDocPath: () => null }));
const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a) },
  unwrap: (r) => r?.data?.data,
}));

const notif = { id: "n1", type: "info", title: "Reservasi baru dari situs", body: "Tamu, 2 orang", read_at: null,
  created_at: "2026-12-24T03:00:00+00:00", link: null };

const open = (onClose = jest.fn()) => render(
  <header data-testid="header" style={{ height: 54 }}><NotificationDrawer open onClose={onClose} /></header>,
);

beforeEach(() => { mockApi.get.mockReset(); mockApi.post.mockReset(); });

test("laci & latarnya berada langsung di body, di luar header", async () => {
  mockApi.get.mockResolvedValue({ data: { data: [notif] } });
  const onClose = jest.fn();
  open(onClose);
  await screen.findByText("Reservasi baru dari situs");
  const drawer = screen.getByRole("dialog", { name: "Notifikasi" });
  expect(drawer.parentElement).toBe(document.body);
  expect(screen.getByTestId("header")).toBeEmptyDOMElement();
  fireEvent.keyDown(window, { key: "Escape" });
  expect(onClose).toHaveBeenCalled();
});

test("gagal memuat → pesan & Coba lagi, bukan 'Belum ada notifikasi'", async () => {
  mockApi.get.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ data: { data: [notif] } });
  open();
  await screen.findByText(/Notifikasi gagal dimuat/);
  expect(screen.queryByText("Belum ada notifikasi")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Coba lagi" }));
  await waitFor(() => expect(screen.getByText("Reservasi baru dari situs")).toBeInTheDocument());
});
