/** Pencocokan manual: payment run sebagai satu transfer, dan nominal yang berbeda hanya lewat konfirmasi beralasan. */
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
const URL = "/finance/bank-recon/sessions/s1/rows/r1/match";
const session = { id: "s1", status: "committed", filename: "mutasi.csv",
  rows: [{ id: "r1", date: "2026-12-01", description: "TRF", amount: -6200000, matched: false }] };
const cands = [
  { target_type: "payment_run", target_id: "run-1", doc_no: "PRN-2612-0001", amount: -6200000, score: 0.95, date: "2026-12-01",
    description: "2 pembayaran dalam satu transfer: PAY-1, PAY-2" },
  { target_type: "payment_request", target_id: "pay-1", doc_no: "PAY-1", amount: -6000000, score: null, loose: true, date: "2026-12-01" }];
const history = [{ id: "h1", action: "manual_match", user_name: "Sari", timestamp: "2026-12-01T01:00:00Z",
  after: { doc_no: "PAY-1", difference: 200000, reason: "Biaya bank" } }];

const open = async (status) => {
  mockGet.mockImplementation((url) => ok(url.endsWith("/sessions") ? [{ ...session, status, total_rows: 1 }] : url.endsWith("/candidates") ? cands
    : url.endsWith("/s1") ? { ...session, status } : url.endsWith("/history") ? history : null));
  render(<BankRecon />);
  const row = await screen.findByTestId("br-row-s1");
  const pill = row.querySelector("[data-status]").textContent;
  fireEvent.click(row);
  await screen.findByTestId("br-detail");
  return pill;
};

beforeEach(() => { jest.clearAllMocks(); mockPost.mockResolvedValue({ data: {} }); });

test("sesi yang sudah di-commit bertulis Selesai (bukan Diimpor); riwayat pencocokan manual terbaca", async () => {
  expect(await open("committed")).toBe("Selesai");
  expect(await screen.findByText("Dicocokkan manual")).toBeInTheDocument();
  expect(screen.getByTestId("history-timeline")).toHaveTextContent("PAY-1 · selisih Rp 200.000: Biaya bank");
});

test("payment run ditawarkan sebagai satu transfer", async () => {
  await open("pending");
  fireEvent.click(screen.getAllByTestId("br-match-r1")[0]);
  const [run] = await screen.findAllByTestId("br-candidate");
  expect(run).toHaveTextContent("PRN-2612-0001");
  expect(run).toHaveTextContent("2 pembayaran dalam satu transfer");
  expect(screen.getByTestId("filter-payment_run")).toHaveTextContent("(1)");
  fireEvent.click(run);
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith(URL, { target_type: "payment_run", target_id: "run-1" }));
  expect(mockPrompt).not.toHaveBeenCalled();
});

test("nominal berbeda: dibatalkan = tidak dicocokkan; diberi alasan = dikirim ulang dengan alasannya", async () => {
  await open("pending");
  fireEvent.click(screen.getAllByTestId("br-match-r1")[0]);
  const pay = (await screen.findAllByTestId("br-candidate"))[1];
  const differs = { response: { data: { errors: [{ code: "RECON_AMOUNT_DIFFERS", message: "Nominal berbeda: selisih Rp 200.000" }] } } };
  mockPost.mockRejectedValueOnce(differs);
  mockPrompt.mockResolvedValueOnce(null);
  fireEvent.click(pay);
  await waitFor(() => expect(mockPrompt).toHaveBeenCalledWith(expect.objectContaining({
    description: "Nominal berbeda: selisih Rp 200.000", required: true })));
  expect(mockPost).toHaveBeenCalledTimes(1);
  mockPost.mockRejectedValueOnce(differs);
  mockPrompt.mockResolvedValueOnce("Biaya bank");
  fireEvent.click(pay);
  await waitFor(() => expect(mockPost).toHaveBeenLastCalledWith(URL, {
    target_type: "payment_request", target_id: "pay-1", difference_reason: "Biaya bank" }));
  await waitFor(() => expect(screen.queryByTestId("br-candidate-dialog")).not.toBeInTheDocument());
});
