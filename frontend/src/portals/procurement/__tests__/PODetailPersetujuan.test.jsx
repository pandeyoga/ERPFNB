/** Halaman PO: tombol & kalimat wewenang mengikuti keputusan server (`approval_state.viewer`), bukan tebakan dari izin. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import PODetail from "../PODetail";

const mockPost = jest.fn();
let mockViewer = null;
const PO = { id: "po1", doc_no: "PO-1", status: "awaiting_approval", vendor_id: "v1", outlet_id: "o1", grand_total: 9000000,
  payment_terms_days: 30, order_date: "2026-12-14", lines: [], approval_chain: [] };
const STEPS = [{ label: "Procurement Manager", any_of_perms: ["procurement.po.approve"] }, { label: "Finance Manager", any_of_perms: ["finance.payment.approve"] }];

jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url.endsWith("/approval-state")
      ? { has_workflow: true, steps: STEPS, current_step_idx: 0, is_complete: false, amount: 9000000, executed_steps: [], viewer: mockViewer, highest_reason: mockViewer?.highest_reason } : PO } }),
    post: (...a) => mockPost(...a),
  },
  API_BASE: "", authFetch: jest.fn(),
  fetchAll: (url) => Promise.resolve({ data: { data: url.includes("vendors") ? [{ id: "v1", name: "Pemasok Uji" }] : [{ id: "o1", name: "Toko Uji" }] } }),
  unwrap: (r) => r.data.data,
}));
// Memegang izin approve: dulu cukup untuk "Anda berwenang", padahal server menolak
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1", permissions: ["procurement.po.approve"] }, can: (p) => p === "procurement.po.approve" }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useNavigate: () => () => {}, useParams: () => ({ id: "po1" }),
}), { virtual: true });
jest.mock("../priceCheck", () => ({ usePriceCheck: () => ({ checks: [], alertPct: 10 }), PriceCheckNote: () => null, priceCheckSummary: () => ({}) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const buka = async (viewer) => {
  mockViewer = { step_idx: 0, step_label: "Procurement Manager", next_step_label: "Finance Manager", ...viewer };
  render(<><PODetail /><ConfirmDialogHost /></>);
  return screen.findByTestId("po-approval-step-info");
};
beforeEach(() => { mockPost.mockReset().mockResolvedValue({ data: { data: {} } }); });

test("dokumen buatan sendiri: Setujui mati dengan alasan, bukan 'Anda berwenang'", async () => {
  const note = await buka({ can_approve: false, can_reject: true, code: "APPROVAL_SOD_VIOLATION", reason: "Pembuat dokumen tidak boleh menyetujui dokumennya sendiri" });
  expect(screen.getByTestId("po-approve")).toBeDisabled();
  expect(note).toHaveTextContent("Pembuat dokumen tidak boleh menyetujui");
  expect(note).not.toHaveTextContent("Anda berwenang");
  expect(screen.getByTestId("po-reject")).toBeEnabled();
});

test("PO Rp 0: kartu persetujuan menyebut mengapa memakai jenjang tertinggi", async () => {
  await buka({ can_approve: true, highest_reason: "Totalnya Rp 0, jadi memakai jenjang persetujuan tertinggi." });
  expect(screen.getByTestId("approval-highest-reason")).toHaveTextContent("Totalnya Rp 0");
});

test("bukan penyetuju tahap ini: tanpa tombol", async () => {
  const note = await buka({ can_approve: false, can_reject: false, code: "APPROVAL_PERM_MISSING", reason: "x" });
  expect(screen.queryByTestId("po-approve")).toBeNull();
  expect(screen.queryByTestId("po-reject")).toBeNull();
  expect(note).toHaveTextContent("Menunggu penyetuju tahap ini");
});

test("berwenang: peringatan tahap berikutnya terlihat & dialog meringkas dokumen sebelum disetujui", async () => {
  const note = await buka({ can_approve: true, can_reject: true, warning: "Tahap Finance Manager harus disetujui orang lain." });
  expect(note).toHaveTextContent("Anda berwenang menyetujui di tahap ini");
  expect(note).toHaveTextContent("harus disetujui orang lain");
  await act(async () => { fireEvent.click(screen.getByTestId("po-approve")); });
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  for (const teks of ["Purchase Order", "PO-1", "Pemasok Uji", "Toko Uji", "9.000.000", "harus disetujui orang lain"]) expect(dialog).toHaveTextContent(teks);
  expect(mockPost).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-confirm")); });
  await waitFor(() => expect(mockPost.mock.calls[0][0]).toBe("/procurement/pos/po1/approve"));
});
