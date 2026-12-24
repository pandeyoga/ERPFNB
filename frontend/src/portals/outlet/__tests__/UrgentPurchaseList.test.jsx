/** Urgent Purchase — penyetuju bisa menolak (alasan wajib); tombol buat hanya untuk pemegang izin membuat. */
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import UrgentPurchaseList from "../UrgentPurchaseList";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
let mockPerms = [];
let mockViewer = null;      // keputusan server untuk baris yang menunggu
const BISA = { can_approve: true, can_reject: true };
const BUKAN = { can_approve: false, can_reject: false, code: "APPROVAL_PERM_MISSING" };
const SENDIRI = { can_approve: false, can_reject: true, code: "APPROVAL_SOD_VIOLATION", reason: "Pembuat tidak boleh menyetujui dokumennya sendiri" };
const ROWS = [
  { id: "u1", outlet_id: "o1", purchase_date: "2026-12-14", total: 120000, status: "submitted", vendor_text: "Warung" },
  { id: "u2", outlet_id: "o1", purchase_date: "2026-12-13", total: 45000, status: "rejected", rejected_reason: "Struk tidak sesuai" },
];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: () => Promise.resolve({ data: { data: ROWS.map((r) => (r.id === "u1" ? { ...r, viewer: mockViewer } : r)), meta: { total: 2, per_page: 20 } } }), post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e),
  fetchAll: () => Promise.resolve({ data: { data: [] } }),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p) }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({ scopedOutlets: [{ id: "o1", name: "Toko 1" }], outletId: "o1" }),
}));

const buka = async () => {
  render(<><UrgentPurchaseList /><ConfirmDialogHost /></>);
  await screen.findAllByText("Struk tidak sesuai");
};
beforeEach(() => { mockPost.mockReset().mockResolvedValue({ data: { data: {} } }); });

test("toko: bisa membuat, tanpa tombol keputusan", async () => {
  mockViewer = BUKAN;
  mockPerms = ["outlet.urgent_purchase.create", "outlet.daily_sales.read"];
  await buka();
  expect(screen.getByTestId("up-new")).toBeInTheDocument();
  expect(screen.queryByTestId("up-approve-u1")).toBeNull();
});

test("penyetuju: tanpa tombol buat; tolak → alasan wajib → POST reject", async () => {
  mockViewer = BISA;
  mockPerms = ["finance.payment.approve"];
  await buka();
  expect(screen.queryByTestId("up-new")).toBeNull();
  expect(screen.getAllByTestId("up-approve-u1").length).toBeGreaterThan(0);
  expect(screen.queryByTestId("up-approve-u2")).toBeNull();
  const more = screen.getAllByTestId("up-actions-u1-more")[0];
  await act(async () => { more.focus(); fireEvent.keyDown(more, { key: "Enter" }); });
  fireEvent.click(await screen.findByTestId("up-reject-u1"));
  expect(await screen.findByTestId("up-reject-dialog-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("up-reject-dialog-input"), { target: { value: "Struk salah" } });
  await act(async () => { fireEvent.click(screen.getByTestId("up-reject-dialog-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/outlet/urgent-purchases/u1/reject", { reason: "Struk salah" }));
});

test("setujui → ringkasan nominal & toko dulu, baru dikirim; pembuatnya sendiri tidak diberi tombol", async () => {
  mockPerms = ["finance.payment.approve"];
  mockViewer = SENDIRI;
  await buka();
  expect(screen.queryByTestId("up-approve-u1")).toBeNull();
  expect(screen.getAllByTestId("up-approve-blocked-u1")[0]).toHaveAttribute("title", SENDIRI.reason);
  cleanup();
  mockViewer = BISA;
  await buka();
  await act(async () => { fireEvent.click(screen.getAllByTestId("up-approve-u1")[0]); });
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  for (const teks of ["Setujui Urgent Purchase?", "120.000", "Toko 1"]) expect(dialog).toHaveTextContent(teks);
  expect(mockPost).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-confirm")); });
  await waitFor(() => expect(mockPost.mock.calls[0]?.[0]).toBe("/outlet/urgent-purchases/u1/approve"));
});
