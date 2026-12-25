/** Kas Kecil — transaksi menunggu: Setujui/Tolak hanya untuk pemegang izin; tolak wajib alasan dan mengirimnya ke server. */
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import PettyCashList from "../PettyCashList";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
let mockInfo = null;        // GET /outlet/petty-cash/form-info
let mockPerms = [];
let mockViewer = null;      // keputusan server untuk baris yang menunggu
const BISA = { can_approve: true, can_reject: true };
const BUKAN = { can_approve: false, can_reject: false, code: "APPROVAL_PERM_MISSING" };
const SENDIRI = { can_approve: false, can_reject: true, code: "APPROVAL_SOD_VIOLATION", reason: "Pembuat tidak boleh menyetujui dokumennya sendiri" };
const ROWS = [
  { id: "t1", outlet_id: "o1", txn_date: "2026-12-14", type: "replenish", amount: 500000, status: "pending_approval", description: "Isi ulang" },
  { id: "t2", outlet_id: "o1", txn_date: "2026-12-13", type: "replenish", amount: 70000, status: "rejected", rejected_reason: "Nominal salah" },
];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url.endsWith("/form-info") ? mockInfo : url.endsWith("/balance") ? { balance: 0 } : ROWS.map((r) => (r.id === "t1" ? { ...r, viewer: mockViewer } : r)), meta: { total: 2, per_page: 20 } } }),
    post: (...a) => mockPost(...a),
  },
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e),
  fetchAll: () => Promise.resolve({ data: { data: [] } }),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p) }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({ scopedOutlets: [{ id: "o1", name: "Toko 1" }], outletId: "o1", currentOutlet: { id: "o1", name: "Toko 1" }, setOutletId: () => {} }),
}));

const buka = async () => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <PettyCashList embedded /><ConfirmDialogHost />
    </QueryClientProvider>,
  );
  await screen.findAllByText("Nominal salah");
};

const ATURAN = { approval_threshold: 100000, max_per_txn: 300000, monthly_limit: 500000, require_receipt: false };
window.HTMLElement.prototype.scrollIntoView = () => {};     // Radix Select di jsdom

const isiBelanja = async (nominal, info = {}) => {
  mockInfo = { categories: [{ id: "bahan", name: "Bahan" }, { id: "atk", name: "ATK" }], policy: ATURAN, month_spent: 0, ...info };
  await buka();
  fireEvent.click(screen.getAllByTestId("pc-new")[0]);
  fireEvent.change(await screen.findByTestId("pc-desc"), { target: { value: "Es batu" } });
  fireEvent.change(screen.getByTestId("pc-amount"), { target: { value: nominal } });
};
const pilihKategori = async (nama) => {
  await waitFor(() => expect(screen.getByTestId("pc-category")).toBeEnabled());
  fireEvent.keyDown(screen.getByTestId("pc-category"), { key: "Enter" });
  fireEvent.click(await screen.findByRole("option", { name: nama }));
};

beforeEach(() => { mockPost.mockReset().mockResolvedValue({ data: { data: {} } }); });

test("tanpa izin keputusan → status terlihat, tanpa tombol", async () => {
  mockViewer = BUKAN;
  mockPerms = ["outlet.petty_cash.read", "finance.payment.approve"];   // backend mensyaratkan KEDUA izin
  await buka();
  expect(screen.getAllByText("Menunggu Approval").length).toBeGreaterThan(0);
  expect(screen.queryByTestId("pc-approve-t1")).toBeNull();
});

test("tolak → alasan wajib → POST reject dengan alasan; baris yang sudah diputuskan tanpa aksi", async () => {
  mockViewer = BISA;
  mockPerms = ["finance.payment.approve", "outlet.daily_sales.validate"];
  await buka();
  expect(screen.getAllByTestId("pc-approve-t1").length).toBeGreaterThan(0);
  expect(screen.queryByTestId("pc-approve-t2")).toBeNull();
  const more = screen.getAllByTestId("pc-actions-t1-more")[0];
  await act(async () => { more.focus(); fireEvent.keyDown(more, { key: "Enter" }); });
  fireEvent.click(await screen.findByTestId("pc-reject-t1"));
  expect(await screen.findByTestId("pc-reject-dialog-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("pc-reject-dialog-input"), { target: { value: "Salah nominal" } });
  await act(async () => { fireEvent.click(screen.getByTestId("pc-reject-dialog-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/outlet/petty-cash/t1/reject", { reason: "Salah nominal" }));
});

test("setujui → ringkasan nominal & toko dulu, baru dikirim; pembuatnya sendiri tidak diberi tombol", async () => {
  mockPerms = ["finance.payment.approve", "outlet.daily_sales.validate"];
  mockViewer = SENDIRI;
  await buka();
  expect(screen.queryByTestId("pc-approve-t1")).toBeNull();
  expect(screen.getAllByTestId("pc-approve-blocked-t1")[0]).toHaveAttribute("title", SENDIRI.reason);
  cleanup();
  mockViewer = BISA;
  await buka();
  await act(async () => { fireEvent.click(screen.getAllByTestId("pc-approve-t1")[0]); });
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  for (const teks of ["Setujui Kas Kecil?", "500.000", "Toko 1"]) expect(dialog).toHaveTextContent(teks);
  expect(mockPost).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-confirm")); });
  await waitFor(() => expect(mockPost.mock.calls[0]?.[0]).toBe("/outlet/petty-cash/t1/approve"));
});

test("M-240: staf memilih kategori, tanpa akun GL; belum memilih → tidak terkirim", async () => {
  await isiBelanja("100000");
  expect(screen.queryByText(/Akun GL/)).toBeNull();
  fireEvent.click(screen.getByTestId("pc-save"));
  expect(mockPost).not.toHaveBeenCalled();
  await pilihKategori("ATK");
  expect(screen.queryByTestId("pc-needs-approval")).toBeNull();          // tepat di batas = boleh
  expect(screen.getByTestId("pc-save")).toHaveTextContent("Simpan");
  await act(async () => { fireEvent.click(screen.getByTestId("pc-save")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const body = mockPost.mock.calls[0][1];
  expect(body).toMatchObject({ category_id: "atk", amount: 100000, type: "purchase" });
  expect(body).not.toHaveProperty("gl_account_id");
});

test("M-382: di atas batas → sebabnya disebut sebelum disimpan dan tombolnya Ajukan", async () => {
  await isiBelanja("150000", { month_spent: 400000 });
  const pesan = await screen.findByTestId("pc-needs-approval");
  expect(pesan).toHaveTextContent(/di atas batas tanpa persetujuan/);
  expect(pesan).toHaveTextContent(/550\.000, di atas batas sebulan/);
  expect(screen.getByTestId("pc-save")).toHaveTextContent("Ajukan");
});

test("M-382: foto struk wajib → belum dilampirkan tidak terkirim; tanpa aturan → tidak diminta", async () => {
  await isiBelanja("50000", { policy: { ...ATURAN, require_receipt: true } });
  await screen.findByTestId("pc-receipt-required");
  await pilihKategori("Bahan");
  fireEvent.click(screen.getByTestId("pc-save"));
  expect(mockPost).not.toHaveBeenCalled();
  cleanup();
  await isiBelanja("9000000", { policy: null });
  await pilihKategori("Bahan");
  expect(screen.queryByTestId("pc-receipt-required")).toBeNull();
  expect(screen.queryByTestId("pc-needs-approval")).toBeNull();
});
