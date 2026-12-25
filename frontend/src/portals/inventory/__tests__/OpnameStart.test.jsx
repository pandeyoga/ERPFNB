/** Mulai opname (M-030): hanya bulan ini dan bulan lalu yang belum ditutup yang ditawarkan, dan layarnya mengatakan per tanggal
 *  berapa selisihnya dicatat sebelum mulai. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import OpnameList from "../OpnameList";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) }, unwrap: (r) => r?.data?.data }));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true, user: {} }) }));
const mockScope = { outletId: "o1", setOutletId: jest.fn(), scopedOutlets: [{ id: "o1", name: "Toko A" }], allOutlets: [{ id: "o1", name: "Toko A" }], currentOutlet: { name: "Toko A" }, allLabel: "Semua toko" };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => mockScope }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
const MockSelect = "select";      // kotak pilih bawaan peramban, hanya untuk tes
jest.mock("@/components/shared/SimpleSelect", () => ({ __esModule: true, default: ({ value, onValueChange, options, testId, disabled }) => (
  <MockSelect data-testid={testId} value={value} disabled={disabled} onChange={(e) => onValueChange(e.target.value)}>
    {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
  </MockSelect>) }));

const DES = { period: "2026-12", book_date: "2026-12-02", current: true, closed: false };
const NOV = { period: "2026-11", book_date: "2026-11-30", current: false, closed: false };
let periods;
const rows = [
  { id: "a", doc_no: "OPN-1", outlet_id: "o1", status: "posted", period: "2026-11", opname_date: "2026-11-30", counted_on: "2026-12-02" },
  { id: "b", doc_no: "OPN-2", outlet_id: "o1", status: "posted", period: "2026-12", opname_date: "2026-12-02", counted_on: "2026-12-02" },
];

beforeEach(() => {
  periods = [DES, NOV];
  mockPost.mockReset().mockResolvedValue({ data: { data: { id: "s1" } } });
  mockGet.mockReset().mockImplementation((url) => (url.endsWith("/periods")
    ? periods ? Promise.resolve({ data: { data: periods } }) : Promise.reject(new Error("putus"))
    : Promise.resolve({ data: { data: rows, meta: { total: 2, per_page: 20 } } })));
});

const buka = async () => {
  render(<OpnameList />);
  await screen.findAllByTestId("opn-booked-a");
  await act(async () => { fireEvent.click(screen.getByTestId("opn-new")); });
};
const pilihan = () => [...screen.getByTestId("opn-start-period").options].map((o) => o.textContent);

test("bulan ini terpilih; memilih bulan lalu menyebut tanggal pembukuannya sebelum mulai", async () => {
  await buka();
  expect(pilihan()).toEqual(["Desember 2026 (bulan ini)", "November 2026 (bulan lalu)"]);
  expect(screen.getByTestId("opn-start-booking")).toHaveTextContent("dicatat pada hari opname diajukan");
  fireEvent.change(screen.getByTestId("opn-start-period"), { target: { value: "2026-11" } });
  expect(screen.getByTestId("opn-start-booking")).toHaveTextContent("Selisihnya dicatat per 30 Nov 2026, jadi masuk laba rugi November 2026");
  await act(async () => { fireEvent.click(screen.getByTestId("opn-start-confirm")); });
  expect(mockPost).toHaveBeenCalledWith("/inventory/opname/start", { outlet_id: "o1", period: "2026-11", notes: "" });
});

test("bulan lalu yang sudah ditutup tidak ditawarkan, dan sebabnya disebut", async () => {
  periods = [DES, { ...NOV, closed: true }];
  await buka();
  expect(pilihan()).toEqual(["Desember 2026 (bulan ini)"]);
  expect(screen.getByTestId("opn-start-closed")).toHaveTextContent("November 2026 tidak bisa dipilih karena bukunya sudah ditutup");
});

test("daftar periode gagal dimuat → tidak bisa mulai dengan bulan yang salah", async () => {
  periods = null;
  await buka();
  expect(screen.getByTestId("opn-start-confirm")).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("gagal dimuat");
});

test("daftar: tanggal pembukuan disebut hanya bila berbeda dari hari menghitung", async () => {
  render(<OpnameList />);
  expect((await screen.findAllByTestId("opn-booked-a"))[0]).toHaveTextContent("dicatat per 30 Nov 2026");
  expect(screen.queryByTestId("opn-booked-b")).toBeNull();
});
