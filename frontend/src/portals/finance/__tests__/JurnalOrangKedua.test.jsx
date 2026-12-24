/** Orang kedua pada jurnal: akun debit/kredit terlihat sebelum Posting (M-480), jurnal berulang disetujui orang lain
 * (SEC-1), dan jurnal rekonsiliasi AI di atas batas kecil diajukan, bukan dibukukan sendiri (SEC-2). */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import JournalList from "../JournalList";
import RecurringJournals from "../RecurringJournals";
import AIReconPanel from "../AIReconPanel";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockUser = { id: "u-manajer", permissions: ["finance.journal_entry.read", "finance.journal_entry.create", "finance.journal_entry.post"] };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  fetchAll: () => Promise.resolve({ data: { data: [] } }),
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e?.message || e),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser, can: (p) => mockUser.permissions.includes(p) }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>, useNavigate: () => () => {},
}), { virtual: true });
jest.mock("@tanstack/react-query", () => ({ useQueryClient: () => ({ invalidateQueries: () => {} }) }), { virtual: true });
jest.mock("@/hooks/useListQuery", () => ({ usePaginatedList: () => ({ data: { data: [], meta: { total: 0 } }, isLoading: false }) }));
jest.mock("@/hooks/useExcelExport", () => ({ __esModule: true, default: () => ({ downloading: false, exportXlsx: () => {} }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ outletId: "", setOutletId: () => {}, scopedOutlets: [], params: {}, isFullAccess: true, allLabel: "Semua toko" }) }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => ({ scope: { level: "group" } }) }));
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("../ReceiptJournalDialog", () => ({ __esModule: true, default: () => null }));
const mockToast = { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() };
jest.mock("sonner", () => ({ toast: { success: (...a) => mockToast.success(...a), error: (...a) => mockToast.error(...a), info: (...a) => mockToast.info(...a), warning: (...a) => mockToast.warning(...a) } }));

const LINES = [
  { coa_id: "a", coa_code: "5304", coa_name: "Biaya Lain", dr: 900000, cr: 0, memo: "potongan" },
  { coa_id: "b", coa_code: "1110", coa_name: "Bank BCA", dr: 0, cr: 900000, memo: "" },
];
// DataTable merender tabel (desktop) dan kartu (HP) sekaligus → ambil yang pertama.
const first = async (id) => (await screen.findAllByTestId(id))[0];
const ok = (data) => Promise.resolve({ data: { data } });
beforeEach(() => {
  mockGet.mockReset(); mockPost.mockReset(); Object.values(mockToast).forEach((f) => f.mockReset());
  mockUser = { id: "u-manajer", permissions: ["finance.journal_entry.read", "finance.journal_entry.create", "finance.journal_entry.post"] };
});

test("M-480: pengajuan jurnal memperlihatkan akun debit/kredit di baris dan di dialog Posting", async () => {
  mockGet.mockImplementation(() => ok([{ id: "r1", status: "submitted", entry_date: "2026-12-20", description: "Koreksi bank", total: 900000,
    created_by: "u-staf", created_by_name: "Staf Finance", lines: LINES }]));
  mockPost.mockImplementation(() => ok({ journal: { doc_no: "JE-1" }, peringatan: "Baris mutasi belum bisa dicocokkan" }));
  render(<><JournalList /><ConfirmDialogHost /></>);
  const btn = await first("je-req-post-r1");
  fireEvent.click(screen.getAllByText("Koreksi bank")[0]);
  const lines = await first("je-req-lines-r1");
  expect(lines).toHaveTextContent("5304");
  expect(lines).toHaveTextContent("Bank BCA");
  await act(async () => { fireEvent.click(btn); });
  const dlg = await screen.findByTestId("je-req-post-confirm");
  expect(dlg).toHaveTextContent(/Dr 5304 Biaya Lain — Rp\s*900\.000/);
  expect(dlg).toHaveTextContent(/Cr 1110 Bank BCA — Rp\s*900\.000/);
  expect(mockPost).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByTestId("je-req-post-confirm-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/journals/requests/r1/post", {}));
  expect(mockToast.warning).toHaveBeenCalled();
});

test("jurnal rekonsiliasi & aset yang ditolak diulang dari layar asalnya", async () => {
  const tolak = { status: "rejected", entry_date: "2026-12-20", description: "x", total: 1, created_by: "u-staf", rejected_by: "u-manajer",
    rejected_reason: "salah", rejected_at: new Date().toISOString(), lines: LINES };
  mockGet.mockImplementation((_url, cfg) => ok(cfg?.params?.status === "rejected" ? [
    { ...tolak, id: "r1", link: { type: "bank_recon_row", session_id: "s", row_id: "b" } },
    { ...tolak, id: "r2", link: { type: "fixed_asset", asset_id: "fa-9" } }] : []));
  render(<JournalList />);
  const card = await screen.findByTestId("je-rejected-card");
  expect(within(card).getAllByRole("link", { name: "Rekonsiliasi Bank" })[0]).toHaveAttribute("href", "/finance/cash-bank?tab=bank-recon");
  expect(within(card).getAllByRole("link", { name: "Detail aset" })[0]).toHaveAttribute("href", "/finance/assets/fa-9");
});

test("pembuat melihat pengajuannya yang ditolak beserta alasannya; yang ditariknya sendiri tidak ikut", async () => {
  const baru = new Date().toISOString();
  const tolak = { id: "x1", status: "rejected", entry_date: "2026-12-20", description: "Biaya parkir", total: 900000, created_by: "u-staf",
    rejected_by: "u-manajer", rejected_by_name: "Manajer", rejected_reason: "akunnya salah", rejected_at: baru, lines: LINES };
  mockGet.mockImplementation((_url, cfg) => ok(cfg?.params?.status === "rejected"
    ? [tolak, { ...tolak, id: "x2", rejected_by: "u-staf" }, { ...tolak, id: "x3", rejected_at: "2026-01-01T00:00:00Z" }] : []));
  render(<JournalList />);
  const card = await screen.findByTestId("je-rejected-card");
  expect(card).toHaveTextContent("akunnya salah");
  expect(within(card).getAllByRole("link", { name: "Buat Jurnal" }).length).toBeGreaterThan(0);
  expect(screen.queryAllByTestId("je-rejected-x2")).toHaveLength(0);
  expect(screen.queryAllByTestId("je-rejected-x3")).toHaveLength(0);
  expect(screen.queryByTestId("je-requests-card")).toBeNull();
  expect(mockGet).toHaveBeenCalledWith("/finance/journals/requests", { scope: false, params: { status: "rejected", mine: true } });
});

const TPL = { id: "t1", name: "Sewa", amount: 900000, status: "active", approval_status: "pending", content_rev: 3, held: true, frequency_label: "Bulanan",
  day: 1, next_run_date: "2026-12-01", start_date: "2026-12-01", created_by: "u-staf", created_by_name: "Staf Finance", edited_by: ["u-staf"], lines: LINES };

test("SEC-1: orang kedua menyetujui jurnal berulang dengan versi yang dilihatnya; sebelum itu tidak bisa diposting", async () => {
  mockGet.mockImplementation(() => ok({ items: [TPL] }));
  mockPost.mockImplementation(() => ok({}));
  render(<><RecurringJournals /><ConfirmDialogHost /></>);
  expect(await first("rj-approval-t1")).toHaveTextContent("Menunggu persetujuan");
  expect(screen.getByTestId("rj-waiting-note")).toHaveTextContent("1 sudah lewat jadwal dan tertahan");
  expect(screen.queryByTestId("rj-run-t1")).toBeNull();
  await act(async () => { fireEvent.click(screen.getAllByTestId("rj-approve-t1")[0]); });
  expect(await screen.findByTestId("rj-approve-dialog")).toHaveTextContent("Dr 5304 Biaya Lain");
  await act(async () => { fireEvent.click(screen.getByTestId("rj-approve-dialog-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/recurring-journals/t1/approve", { rev: 3 }));
});

test("SEC-1: penyusun tidak ditawari Setujui; template lama ditandai dan tetap bisa diposting", async () => {
  mockUser = { ...mockUser, id: "u-staf" };
  mockGet.mockImplementation(() => ok({ items: [TPL, { ...TPL, id: "t2", name: "Lama", approval_status: "legacy", held: false, edited_by: [] }] }));
  render(<RecurringJournals />);
  expect(await first("rj-approval-t2")).toHaveTextContent("Belum diperiksa orang kedua");
  expect(screen.queryByTestId("rj-approve-t1")).toBeNull();
  expect(screen.queryByTestId("rj-approve-t2")).toBeNull();
  expect(screen.getAllByTestId("rj-run-t2").length).toBeGreaterThan(0);
});

test("SEC-2: hasil Bukukan membedakan yang dibukukan dan yang diajukan", async () => {
  const row = (id, rp, st = "usulan") => ({ row_id: id, date: "2026-12-20", description: `Mutasi ${id}`, amount: -rp, status: st, confidence: 0.9,
    lines: [{ coa_id: "a", dr: rp }, { coa_id: "b", cr: rp }] });
  mockPost.mockImplementation((url) => (url.endsWith("/analyze")
    ? ok({ analysis_id: "an1", rows: [row("besar", 900000), row("kecil", 6500), row("lama", 500000, "diajukan")],
      ringkasan: { baris: 3, sudah_cocok: 0, usulan: 2, diajukan: 1, belum: 0, persen_tertangani: 100 } })
    : ok({ posted: [{ row_id: "kecil", journal: "JE-2" }], submitted: [{ row_id: "besar", request_id: "q1", total: 900000 }], failed: [] })));
  render(<><AIReconPanel sessionId="s1" open onOpenChange={() => {}} /><ConfirmDialogHost /></>);
  await waitFor(() => expect(screen.getByTestId("br-ai-apply")).toBeEnabled());
  await act(async () => { fireEvent.click(screen.getByTestId("br-ai-apply")); });
  const dlg = await screen.findByTestId("br-ai-apply-dialog");
  expect(dlg).toHaveTextContent(/1 jurnal diajukan dulu .*di atas Rp\s*100\.000/);
  await act(async () => { fireEvent.click(within(dlg).getByTestId("br-ai-apply-dialog-confirm")); });
  await waitFor(() => expect(mockToast.info).toHaveBeenCalled());
  expect(mockToast.info.mock.calls[0][0]).toContain("1 jurnal diajukan");
  expect(await screen.findByText("Menunggu posting (2)")).toBeInTheDocument();
});
