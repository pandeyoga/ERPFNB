/** M-259 / T6-11: reservasi yang menunggu konfirmasi (termasuk untuk hari-hari berikutnya) terlihat di beranda toko dan
 * kartu CRM; tautan Beranda membawa filter, tautan notifikasi membuka detail reservasinya. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import CRMHub from "../CRMHub";
import OutletHome from "../OutletHome";
import ReservationList from "../ReservationListPkg";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() }, unwrap: (r) => r?.data?.data }));
const mockNavigate = jest.fn();
let mockLocation;
jest.mock("react-router-dom", () => ({
  Link: ({ children, to, state, ...p }) => <a href={to} {...p}>{children}</a>,
  useNavigate: () => mockNavigate,
  useLocation: () => mockLocation,
}), { virtual: true });
jest.mock("@/lib/format", () => ({ ...jest.requireActual("@/lib/format"), todayJakartaISO: () => "2026-12-24" }));
let mockPerms;
const mockAuth = { user: { full_name: "Uji", get permissions() { return ["outlet.daily_sales.read", ...mockPerms]; } },
  can: (p) => mockPerms.includes(p) };
jest.mock("@/lib/auth", () => ({ useAuth: () => mockAuth }));
const mockScope = { outletId: "", scopedOutlets: [], allOutlets: [], isFullAccess: false, loaded: true };
jest.mock("../OutletScopeContext", () => ({ useOutletScopeCtx: () => mockScope }));
const mockHome = { today: "2026-12-24", pending_reservation_count: 3 };
jest.mock("@/hooks/useOutletDashboard", () => ({ useOutletHome: () => ({ data: mockHome, isLoading: false }) }));
jest.mock("../OutletBudgetMiniWidget", () => () => null);
jest.mock("@/components/ai/OutletBriefingCard", () => () => null);

const booking = (id, day, over) => ({ id, reservation_date: day, reservation_time: "19:00", customer_name: `Tamu ${id}`,
  customer_phone: "0812", pax: 2, status: "pending", source: "website", ...over });
const listCalls = () => mockGet.mock.calls.filter(([u]) => u === "/reservations").map(([, o]) => o.params);

beforeEach(() => {
  mockNavigate.mockReset();
  mockLocation = { pathname: "/outlet/reservations", search: "", state: null };
  mockPerms = ["reservations.read"];
  mockGet.mockReset().mockImplementation((url, { params } = {}) => {
    if (url === "/reservations") {
      const items = params.date_to ? [booking("hari-ini", "2026-12-24", { status: "confirmed" })]
        : [booking("besok", "2026-12-25"), booking("lusa", "2026-12-26")];
      return Promise.resolve({ data: { success: true, data: { items, meta: { total: params.date_to ? 1 : 7, status_counts: {} } } } });
    }
    if (url === "/reservations/r-9") return Promise.resolve({ data: { success: true, data: booking("r-9", "2026-12-25") } });
    return Promise.resolve({ data: { data: null } });
  });
});

test("CRM: kartu & tab Menunggu menghitung semua yang menunggu, bukan hanya hari ini", async () => {
  render(<CRMHub />);
  expect(await screen.findByText("Tamu hari-ini")).toBeInTheDocument();
  expect(within(screen.getByTestId("kpi-reservasi-pending")).getByText("7")).toBeInTheDocument();
  expect(within(screen.getByTestId("kpi-reservasi-total")).getByText("1")).toBeInTheDocument();
  const tab = screen.getByTestId("crm-res-tab-pending");
  expect(tab).toHaveTextContent("7");
  fireEvent.mouseDown(tab, { button: 0 });
  const row = await screen.findByTestId("crm-reservation-row-besok");
  expect(row).toHaveTextContent(/25\s*Dec\s*2026|25\s*Des\s*2026/);
  expect(screen.getByTestId("crm-res-all-link")).toHaveAttribute("href", "/outlet/reservations?status=pending&date_from=2026-12-24");
});

test("beranda toko: baris reservasi menunggu menuju daftar terfilter; tanpa izin reservasi tidak tampil", () => {
  const { unmount } = render(<OutletHome />);
  const link = screen.getByTestId("outlet-pending-reservations");
  expect(link).toHaveTextContent("3 reservasi menunggu konfirmasi");
  expect(link).toHaveAttribute("href", "/outlet/reservations?status=pending&date_from=2026-12-24");
  unmount();
  mockPerms = [];
  render(<OutletHome />);
  expect(screen.queryByTestId("outlet-pending-reservations")).toBeNull();
});

test("daftar reservasi memakai filter dari tautan dan membuka detail dari notifikasi", async () => {
  mockLocation.search = "?status=pending&date_from=2026-12-24&open=r-9";
  render(<ReservationList />);
  await waitFor(() => expect(listCalls()[0]).toMatchObject({ status: "pending", date_from: "2026-12-24" }));
  expect(await screen.findByRole("dialog")).toHaveTextContent("Tamu r-9");
  expect(mockNavigate).toHaveBeenCalledWith({ pathname: "/outlet/reservations", search: "status=pending&date_from=2026-12-24" },
    { replace: true, state: null });
});
