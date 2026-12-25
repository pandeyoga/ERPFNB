/** Urgent Purchase — penyetuju bisa menolak (alasan wajib); tombol buat hanya untuk pemegang izin membuat.
 *  M-247: barang dikirim dengan item_id, penyetuju mengisi akun GL yang kosong. M-242: struk terlihat & bisa diperbesar. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import UrgentPurchaseList from "../UrgentPurchaseList";
import { toast } from "sonner";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
let mockPerms = [];
let mockViewer = null;      // keputusan server untuk baris yang menunggu
const BISA = { can_approve: true, can_reject: true };
const BUKAN = { can_approve: false, can_reject: false, code: "APPROVAL_PERM_MISSING" };
const SENDIRI = { can_approve: false, can_reject: true, code: "APPROVAL_SOD_VIOLATION", reason: "Pembuat tidak boleh menyetujui dokumennya sendiri" };
const ROWS = [
  { id: "u1", outlet_id: "o1", purchase_date: "2026-12-14", total: 120000, status: "submitted", vendor_text: "Warung",
    receipt_url: "https://erp.contoh.id/api/uploads/11111111-1111-1111-1111-111111111111" },
  { id: "u2", outlet_id: "o1", purchase_date: "2026-12-13", total: 45000, status: "rejected", rejected_reason: "Struk tidak sesuai" },
];
const mockDetail = { ...ROWS[0], doc_no: "UP-1", items: [
  { name: "Telur", qty: 2, unit: "kg", total: 62000, account: { id: "a1", code: "5101", name: "Beban Bahan", source: "category" } },
  { name: "Tali Rafia", qty: 1, unit: "pcs", total: 58000, account: null },
] };
const mockAkun = [{ id: "a1", code: "5101", name: "Beban Bahan" }, { id: "a2", code: "6109", name: "Beban Lain" }];
jest.mock("@/components/shared/SimpleSelect", () => ({ __esModule: true, default: ({ value, onValueChange, options, testId }) => (
  <input data-testid={testId} data-options={(options || []).map((o) => o.label).join("|")} value={value || ""} onChange={(e) => onValueChange(e.target.value)} />
) }));
jest.mock("@/components/shared/ItemAutocomplete", () => ({ __esModule: true, default: ({ onSelect, onChange, dataTestId }) => (
  <>
    <button type="button" data-testid={`${dataTestId}-pilih`} onClick={() => onSelect({ id: "i1", name: "Telur Ayam", unit: "kg", last_price: 31000 })}>pilih</button>
    <button type="button" data-testid={`${dataTestId}-ketik`} onClick={() => onChange("Telur bebek")}>ketik</button>
  </>
) }));
jest.mock("@/components/shared/VendorAutocomplete", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/ForecastGuardBanner", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/ReceiptCapture", () => ({ __esModule: true, default: () => null }));
jest.mock("@/lib/api", () => ({
  __esModule: true,
  API_BASE: "/api",
  default: {
    get: (url) => Promise.resolve({ data: url.endsWith("/u1") ? { data: { ...mockDetail, viewer: mockViewer, ...(mockViewer?.can_approve ? { account_options: mockAkun } : {}) } }
      : { data: ROWS.map((r) => (r.id === "u1" ? { ...r, viewer: mockViewer } : r)), meta: { total: 2, per_page: 20 } } }),
    post: (...a) => mockPost(...a),
  },
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e),
  fetchAll: (url) => Promise.resolve({ data: { data: url.endsWith("chart-of-accounts") ? [{ id: "bank", code: "1110", name: "Bank BCA", is_postable: true, active: true }] : [] } }),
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

test("setujui: akun dari kategori terisi, yang kosong wajib dipilih → dikirim per barang", async () => {
  mockPerms = ["finance.payment.approve"];
  mockViewer = BISA;
  await buka();
  fireEvent.click(screen.getAllByTestId("up-approve-u1")[0]);
  expect(await screen.findByTestId("up-review-missing")).toHaveTextContent("1 barang");
  expect(screen.getByTestId("up-review-approve")).toBeDisabled();
  await waitFor(() => expect(screen.getByTestId("up-review-gl-0")).toHaveValue("a1"));
  // S6: pilihannya dari server, tanpa akun kas/bank/piutang
  expect(screen.getByTestId("up-review-gl-1").dataset.options).toBe("-- pilih akun GL --|5101 — Beban Bahan|6109 — Beban Lain");
  fireEvent.change(screen.getByTestId("up-review-gl-1"), { target: { value: "a2" } });
  await act(async () => { fireEvent.click(screen.getByTestId("up-review-approve")); });
  expect(mockPost).toHaveBeenCalledWith("/outlet/urgent-purchases/u1/approve", { item_accounts: [{ index: 1, gl_account_id: "a2" }] });
});

test("pembuatnya sendiri tidak diberi tombol setujui: di baris dan di rincian ada alasannya", async () => {
  mockPerms = ["finance.payment.approve"];
  mockViewer = SENDIRI;
  await buka();
  expect(screen.queryByTestId("up-approve-u1")).toBeNull();
  expect(screen.getAllByTestId("up-approve-blocked-u1")[0]).toHaveAttribute("title", SENDIRI.reason);
  fireEvent.click(screen.getAllByText("Warung")[0]);
  expect(await screen.findByTestId("up-review-blocked")).toHaveTextContent(SENDIRI.reason);
  expect(screen.queryByTestId("up-review-approve")).toBeNull();
  expect(screen.getByTestId("up-review-reject")).toBeInTheDocument();
});

test("struk: gambar kecil di daftar, ketuk → diperbesar tanpa membuka rincian", async () => {
  mockPerms = ["outlet.daily_sales.read"];
  mockViewer = BUKAN;
  await buka();
  const thumb = screen.getAllByTestId("up-receipt-u1")[0];
  expect(thumb.querySelector("img")).toHaveAttribute("src", "/api/uploads/11111111-1111-1111-1111-111111111111?thumb=true");
  fireEvent.click(thumb);
  const dialog = await screen.findByTestId("up-receipt-u1-dialog");
  expect(dialog.querySelector("img")).toHaveAttribute("src", "/api/uploads/11111111-1111-1111-1111-111111111111");
  expect(screen.queryByTestId("up-review-dialog")).toBeNull();
  expect(screen.getAllByTestId("up-receipt-u2-empty").length).toBeGreaterThan(0);
});

test("form: barang yang dipilih dari master dikirim dengan item_id; diketik ulang → tanpa item_id", async () => {
  mockPerms = ["outlet.urgent_purchase.create", "outlet.daily_sales.read"];
  mockViewer = BUKAN;
  await buka();
  fireEvent.click(screen.getByTestId("up-new"));
  fireEvent.click(await screen.findByTestId("up-line-name-0-pilih"));
  // M-230: jumlah mulai kosong (dulu 1, lupa diubah = belanja 1 butir) dan harga terbaca dengan titik ribuan
  expect(screen.getByTestId("up-line-qty-0")).toHaveValue("");
  expect(screen.getByTestId("up-line-cost-0")).toHaveValue("31.000");
  await act(async () => { fireEvent.click(screen.getByTestId("up-save")); });
  expect(mockPost).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Baris 1 (Telur Ayam): jumlah harus lebih dari 0"));
  fireEvent.change(screen.getByTestId("up-line-qty-0"), { target: { value: "2" } });
  await act(async () => { fireEvent.click(screen.getByTestId("up-save")); });
  expect(mockPost.mock.calls[0][1].items[0]).toMatchObject({ item_id: "i1", name: "Telur Ayam", qty: 2, cost: 31000, total: 62000 });
  fireEvent.click(screen.getByTestId("up-new"));
  fireEvent.click(await screen.findByTestId("up-line-name-0-pilih"));
  fireEvent.click(screen.getByTestId("up-line-name-0-ketik"));
  fireEvent.change(screen.getByTestId("up-line-qty-0"), { target: { value: "1" } });
  await act(async () => { fireEvent.click(screen.getByTestId("up-save")); });
  expect(mockPost.mock.calls[1][1].items[0]).toMatchObject({ item_id: null, name: "Telur bebek" });
});
