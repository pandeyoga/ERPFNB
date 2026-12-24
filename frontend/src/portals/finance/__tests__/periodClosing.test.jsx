/** Tutup buku: tahun dipilih (bukan diketik), dan wizard/kartu Kesiapan memakai daftar cek server yang sama. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import PeriodList from "../PeriodList";
import PeriodClosingWizard from "../PeriodClosingWizard";
import PeriodClosingHub from "../PeriodClosingHub";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPrompt = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (res) => res?.data?.data ?? null, unwrapError: () => "gagal",
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useParams: () => ({ period: "2026-12" }), useSearchParams: () => [new URLSearchParams(), jest.fn()],
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
}), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1", permissions: ["*"] }, can: () => true }) }));
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("@/components/shared/ScopeControls", () => ({ GroupLevelBadge: () => null }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: jest.fn(), promptDialog: (...a) => mockPrompt(...a) }));
jest.mock("../AnomalyFeed", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/ai/Markdown", () => ({ __esModule: true, default: () => null }));

const chk = (id, label, status, extra = {}) => ({ id, label, status, count: 1, amount: null, detail: `rincian ${id}`, fix_link: null, blocker: false, ...extra });
const CHECKS = {
  period: "2026-12", current_status: "open",
  checks: [chk("tb_balanced", "Trial Balance", "ok"), chk("bank_recon", "Rekonsiliasi bank", "warn"),
    chk("payroll", "Payroll diposting", "warn"), chk("pending_approvals", "Persetujuan PR/PO", "info")],
  summary: { ok: 1, infos: 1, blockers: 0, warnings: 2, open_items: 2, ready_to_close: false, ready_to_lock: false, can_close: true, can_lock: true },
};
let checks;
beforeEach(() => {
  jest.clearAllMocks();
  checks = CHECKS;
  mockPost.mockResolvedValue({ data: { data: {} } });
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.includes("closing-checks") ? checks
    : url.endsWith("/accruals") ? { usulan: [] }
      : url.startsWith("/ai/finance/close/") ? { status_periode: "closed", belum_beres: 2, perlu_dilihat: 1, siap_tutup: false, fluktuasi: [], checklist: [] }
        : url.includes("tax-settlement") ? null : [] } }));
});

test("daftar periode: tahun berupa pilihan, tidak ada kotak ketik", async () => {
  render(<PeriodList embedded />);
  await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("period-year").tagName).toBe("BUTTON");
  expect(screen.getByTestId("period-year")).toHaveTextContent(String(new Date().getFullYear()));
  expect(screen.queryByRole("spinbutton")).toBeNull();
});

test("wizard: info bukan OK, dan tidak menulis siap dikunci bila bank/payroll belum beres", async () => {
  render(<PeriodClosingWizard />);
  expect(await screen.findByTestId("wiz-stat-ok")).toHaveTextContent("25%");
  await waitFor(() => expect(screen.getByTestId("wiz-stat-ok")).toHaveTextContent("1/4 cek · 1 perlu dilihat"));
  expect(screen.getByTestId("wiz-stat-status")).toHaveTextContent("belum siap: 2 hal");
  const todo = screen.getByTestId("wiz-open-items");
  expect(todo).toHaveTextContent("Rekonsiliasi bank");
  expect(todo).toHaveTextContent("Payroll diposting");
  expect(todo).not.toHaveTextContent("Persetujuan PR/PO");
  // tetap boleh ditutup, tetapi yang belum beres disebut saat konfirmasi
  mockPrompt.mockResolvedValue("");
  fireEvent.click(screen.getByTestId("wiz-lock"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/periods/2026-12/lock", expect.anything()));
  expect(mockPrompt.mock.calls[0][0]).toMatchObject({ confirmText: "Tetap kunci periode",
    description: expect.stringContaining("Masih ada 2 hal belum beres: Rekonsiliasi bank, Payroll diposting") });
});

test("wizard: semua beres → siap dikunci", async () => {
  checks = { ...CHECKS, checks: [chk("tb_balanced", "Trial Balance", "ok")],
    summary: { ok: 1, infos: 0, blockers: 0, warnings: 0, open_items: 0, ready_to_close: true, ready_to_lock: true, can_close: true, can_lock: true } };
  render(<PeriodClosingWizard />);
  await waitFor(() => expect(screen.getByTestId("wiz-stat-status")).toHaveTextContent("siap dikunci"));
  expect(screen.queryByTestId("wiz-open-items")).toBeNull();
});

test("Period Closing: tidak ada Tandai Selesai manual; kartu memakai angka server", async () => {
  render(<PeriodClosingHub />);
  const card = screen.getByTestId("close-assistant");
  await waitFor(() => expect(card).toHaveTextContent("2 hal belum beres · 1 perlu dilihat"));
  expect(within(card).getByText("ditutup")).toBeInTheDocument();
  expect(screen.queryByText("Tandai Selesai")).toBeNull();
  expect(screen.queryByTestId("pc-progress")).toBeNull();
});
