/** Hari kerja toko (M-362): kosong ≠ 0, batas hari tiap orang, kirim ke HR sekali, sesudah itu hanya HR yang membetulkan. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { periodJakarta } from "@/lib/format";
import WorkdaysSheet from "../WorkdaysSheet";

const mockGet = jest.fn();
const mockPut = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), put: (...a) => mockPut(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data.data, unwrapError: (e) => e?.message || "galat",
}));
jest.mock("react-router-dom", () => ({ useLocation: () => ({}), useNavigate: () => () => {} }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const SHEET = {
  status: "draft", outlet_name: "Toko Satu", booked: false, changes: [], gone: [],
  rows: [{ employee_id: "e1", employee_name: "Satu", days: 22, max_days: 30, note: null },
    { employee_id: "e4", employee_name: "Empat", days: null, max_days: 14, note: "masuk 17 Nov 2026" }],
};
const show = async (sheet, props = {}) => {
  mockGet.mockResolvedValue({ data: { data: sheet } });
  render(<><WorkdaysSheet period="2026-11" outletId="o1" {...props} /><ConfirmDialogHost /></>);
  await screen.findByTestId("workdays-sheet");
};
const type = (id, value) => fireEvent.change(screen.getByTestId(`workdays-${id}`), { target: { value } });
beforeEach(() => { mockGet.mockReset(); mockPut.mockReset().mockResolvedValue({ data: { data: { ...SHEET, status: "submitted" } } }); });

test("yang kosong menahan pengiriman; melewati batas hari ditolak di layar; hanya yang berubah dikirim", async () => {
  await show(SHEET);
  expect(screen.getByTestId("workdays-hint")).toHaveTextContent("1 orang belum diisi");
  expect(screen.getByTestId("workdays-e4")).toHaveValue("");
  expect(screen.getByTestId("workdays-send")).toBeDisabled();
  type("e4", "15");
  expect(screen.getByTestId("workdays-problem-e4")).toHaveTextContent("Paling banyak 14 hari");
  expect(screen.getByTestId("workdays-send")).toBeDisabled();
  type("e4", "3,2");
  expect(screen.getByTestId("workdays-problem-e4")).toHaveTextContent("setengah hari");
  type("e4", "12,5");
  fireEvent.click(screen.getByTestId("workdays-send"));
  fireEvent.click(await screen.findByTestId("workdays-send-confirm-confirm"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledWith("/hr/workdays",
    { period: "2026-11", outlet_id: "o1", submit: true, rows: [{ employee_id: "e4", days: 12.5 }] }));
});

test("sesudah dikirim toko hanya melihat, HR membetulkan dan jejaknya tampil", async () => {
  const sent = { ...SHEET, status: "submitted", rows: SHEET.rows.map((r) => ({ ...r, days: 12 })),
    changes: [{ at: "2026-12-02T03:00:00+00:00", by_name: "Orang HR", employee_name: "Satu", from: 22, to: 12 }] };
  await show(sent);
  expect(screen.queryByTestId("workdays-e1")).toBeNull();
  expect(screen.queryByTestId("workdays-actions")).toBeNull();
  expect(screen.getByTestId("workdays-changes")).toHaveTextContent("Orang HR: Satu 22 menjadi 12 hari");
});

test("HR membuka lembar terkirim: bisa membetulkan, tidak bisa mengosongkan; yang sudah dibukukan terkunci", async () => {
  const sent = { ...SHEET, status: "submitted", rows: SHEET.rows.map((r) => ({ ...r, days: 12 })) };
  await show(sent, { review: true });
  expect(screen.queryByTestId("workdays-send")).toBeNull();
  type("e1", "");
  expect(screen.getByTestId("workdays-save")).toBeDisabled();
  type("e1", "11");
  fireEvent.click(screen.getByTestId("workdays-save"));
  await waitFor(() => expect(mockPut.mock.calls[0][1]).toMatchObject({ submit: false, rows: [{ employee_id: "e1", days: 11 }] }));
});

test("HR mengembalikan lembar ke toko dengan alasan; toko melihat alasannya dan bisa mengirim lagi", async () => {
  const filled = { ...SHEET, rows: SHEET.rows.map((r) => ({ ...r, days: 12 })) };
  const back = { ...filled, status: "draft", return_reason: "Hari Satu keliru", returned_by_name: "Orang HR", returned_at: "2026-12-02T03:00:00+00:00" };
  mockPost.mockResolvedValue({ data: { data: back } });
  await show({ ...filled, status: "submitted" }, { review: true });
  fireEvent.click(screen.getByTestId("workdays-return"));
  fireEvent.change(await screen.findByTestId("workdays-return-dialog-input"), { target: { value: "Hari Satu keliru" } });
  fireEvent.click(screen.getByTestId("workdays-return-dialog-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/hr/workdays/return", { period: "2026-11", outlet_id: "o1", reason: "Hari Satu keliru" }));
  expect(await screen.findByText("Dikembalikan ke toko")).toBeInTheDocument();
  expect(screen.queryByTestId("workdays-return")).toBeNull();
});

test("lembar yang dikembalikan: alasannya tampil di toko dan bisa dikirim lagi", async () => {
  await show({ ...SHEET, rows: SHEET.rows.map((r) => ({ ...r, days: 12 })), return_reason: "Hari Satu keliru", returned_by_name: "Orang HR" });
  expect(screen.getByTestId("workdays-returned")).toHaveTextContent("Hari Satu keliru");
  expect(screen.getByTestId("workdays-send")).toBeEnabled();
  expect(screen.queryByTestId("workdays-return")).toBeNull();
});

test("bulan yang belum selesai: ditanya dulu sebelum dikirim", async () => {
  const month = periodJakarta();
  await show({ ...SHEET, rows: SHEET.rows.map((r) => ({ ...r, days: 12 })) }, { period: month });
  fireEvent.click(screen.getByTestId("workdays-send"));
  expect(await screen.findByTestId("workdays-send-confirm")).toHaveTextContent("belum selesai");
});

test("toko tanpa karyawan menjelaskan apa yang harus dilakukan", async () => {
  mockGet.mockResolvedValue({ data: { data: { ...SHEET, status: "no_staff", rows: [] } } });
  render(<WorkdaysSheet period="2026-11" outletId="o1" />);
  expect(await screen.findByText(/belum punya karyawan/)).toBeInTheDocument();
  expect(screen.getByText(/ditahan/)).toBeInTheDocument();
});
