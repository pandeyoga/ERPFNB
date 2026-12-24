/** Commit rekonsiliasi bank (UAT M-486): sisa mutasi yang belum cocok wajib beralasan; alasannya terkirim & terlihat. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import BankRecon from "../BankRecon";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null, errMsg: (e, f) => e?.response?.data?.errors?.[0]?.message || f,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => false }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: () => null }));
jest.mock("@/portals/finance/AIReconPanel", () => ({ __esModule: true, default: () => null }));
jest.mock("@/portals/finance/BankReconRules", () => ({ __esModule: true, default: () => null }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
const mockPrompt = jest.fn();
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: jest.fn(), promptDialog: (...a) => mockPrompt(...a) }));

const ok = (data) => Promise.resolve({ data: { data } });
const row = (id, over = {}) => ({ id, date: "2026-12-01", description: id, amount: 1000, matched: false, ...over });
let session;

const open = async () => {
  mockGet.mockImplementation((url) => ok(url.endsWith("/sessions") ? [{ ...session, total_rows: session.rows.length }]
    : url.endsWith("/s1") ? session : url.endsWith("/history") ? [] : null));
  render(<BankRecon />);
  fireEvent.click(await screen.findByTestId("br-row-s1"));
  await screen.findByTestId("br-detail");
};

beforeEach(() => {
  jest.clearAllMocks();
  mockPost.mockResolvedValue({ data: {} });
  session = { id: "s1", status: "pending", filename: "mutasi.csv", rows: [row("r1", { matched: true }), row("r2", { amount: -15000000 })] };
});

test("sisa belum cocok: dibatalkan = tidak di-commit; diberi alasan = terkirim", async () => {
  await open();
  mockPrompt.mockResolvedValueOnce(null);
  fireEvent.click(screen.getByTestId("br-commit"));
  await waitFor(() => expect(mockPrompt).toHaveBeenCalledWith(expect.objectContaining({ title: "1 mutasi belum cocok", required: true })));
  expect(mockPrompt.mock.calls[0][0].description).toContain("15.000.000");
  expect(mockPost).not.toHaveBeenCalled();
  mockPrompt.mockResolvedValueOnce("Menunggu slip");
  fireEvent.click(screen.getByTestId("br-commit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/bank-recon/sessions/s1/commit", { reason: "Menunggu slip" }));
});

test("semua baris cocok atau beralasan: langsung commit; sesi selesai menampilkan alasan sisa", async () => {
  session.rows[1] = row("r2", { exception: true, exception_note: "Salah kirim" });
  await open();
  fireEvent.click(screen.getByTestId("br-commit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPrompt).not.toHaveBeenCalled();
});

test("sesi lama selesai dengan sisa tanpa alasan diberi tahu", async () => {
  session.status = "committed";
  await open();
  expect(screen.getByTestId("br-leftover")).toHaveTextContent("1 mutasi tidak dicocokkan tanpa alasan");
});
