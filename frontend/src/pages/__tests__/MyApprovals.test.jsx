/** Pusat Persetujuan — baris selalu bisa diputuskan; tautan ke dokumen hanya bila halamannya memang bisa dibuka.
 *  M-100: tombol & geser menampilkan ringkasan dulu; dokumen baru disetujui sesudah tombol di dialog ditekan. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import MyApprovals from "../MyApprovals";

const mockPost = jest.fn();
let mockPerms = [];
let mockItem = null;
let mockDrag = null;
const ITEM = {
  entity_type: "urgent_purchase", entity_id: "u1", label: "Urgent Purchase", title: "Gas 3 kg · Warung Bu Sri", status: "submitted",
  amount: 120000, link: "/outlet/urgent-purchase", outlet_name: "Toko Kemang", created_at: "2026-12-14T03:00:00+00:00",
};
// isi yang dilihat penyetuju: struk + akun GL dari kategori barang (M-242, M-247)
const DOKUMEN = {
  id: "u1", doc_no: "UP-1", status: "submitted", viewer: { can_approve: true, can_reject: true }, total: 120000, receipt_url: "/api/uploads/11111111-1111-1111-1111-111111111111",
  items: [{ name: "Gas 3 kg", qty: 1, total: 120000, account: { id: "a1", code: "6101", name: "Beban Gas" } }],
};
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url.startsWith("/outlet/urgent-purchases/") ? DOKUMEN : url.endsWith("/queue") ? [mockItem] : url.endsWith("/counts") ? { by_entity: { urgent_purchase: 1 } } : [] } }),
    post: (...a) => mockPost(...a),
  },
  API_BASE: "/api",
  fetchAll: () => Promise.resolve({ data: { data: [{ id: "a1", code: "6101", name: "Beban Gas", is_postable: true, active: true }] } }),
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: mockPerms }, can: (p) => mockPerms.includes(p) }) }));
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27 → Link cukup <a>
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useSearchParams: () => [new URLSearchParams(), () => {}],
}), { virtual: true });
// Geser: simpan onDragEnd baris agar tes bisa melepaskannya sejauh yang diinginkan
jest.mock("framer-motion", () => {
  const React = require("react");
  const Row = React.forwardRef(({ onDragEnd, children, className }, ref) => { mockDrag = onDragEnd; return <div ref={ref} className={className}>{children}</div>; });
  return { motion: { div: Row }, AnimatePresence: ({ children }) => <>{children}</> };
});
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const buka = async () => {
  render(<><MyApprovals /><ConfirmDialogHost /></>);
  return screen.findByTestId("queue-row-u1");
};
beforeEach(() => { mockItem = ITEM; mockPost.mockReset().mockResolvedValue({ data: { data: {} } }); });

test("tanpa akses portal Outlet → tanpa tautan, isi & toko tetap terlihat, bisa disetujui", async () => {
  mockPerms = ["finance.payment.approve"];
  const row = await buka();
  expect(row.tagName).toBe("SPAN");
  expect(screen.queryByTestId("detail-u1")).toBeNull();
  expect(row).toHaveTextContent("Gas 3 kg · Warung Bu Sri");
  expect(screen.getByText("Toko Kemang")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("quick-approve-u1")); });
  expect(mockPost).not.toHaveBeenCalled();                                  // struk & akun diperiksa dulu
  expect(await screen.findByTestId("up-review-receipt")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("up-review-approve")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/outlet/urgent-purchases/u1/approve", {}));
  await waitFor(() => expect(screen.queryByTestId("queue-row-u1")).toBeNull());
});

test("halaman bisa dibuka → tautan ke dokumennya", async () => {
  mockPerms = ["finance.payment.approve", "outlet.daily_sales.validate"];
  const row = await buka();
  expect(row).toHaveAttribute("href", "/outlet/urgent-purchase");
  expect(screen.getByTestId("detail-u1")).toBeInTheDocument();
});

const PO = {
  entity_type: "purchase_order", entity_id: "po1", label: "Purchase Order", title: "PO-2612-0007", status: "awaiting_approval",
  amount: 9000000, link: "/procurement/po/po1", outlet_name: "Toko Kemang", party: "Pemasok Uji", requested_by_name: "Staf Pembelian",
  current_step_label: "Procurement Manager", next_step_label: "Finance Manager", created_at: "2026-12-14T03:00:00+00:00",
  approve_warning: "Bila Anda menyetujui tahap Procurement Manager, tahap Finance Manager harus disetujui orang lain (satu orang satu tahap).",
};

test("geser kanan tidak menyetujui: hanya membuka ringkasan nominal, pihak, jenis dokumen & akibatnya", async () => {
  mockItem = PO;
  mockPerms = ["finance.payment.approve"];
  render(<><MyApprovals /><ConfirmDialogHost /></>);
  await screen.findByTestId("queue-row-po1");
  await act(async () => { mockDrag(null, { offset: { x: 110 } }); });
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  for (const teks of ["Setujui Purchase Order?", "PO-2612-0007", "Pemasok Uji", "Staf Pembelian", "Toko Kemang", "9.000.000",
    "Procurement Manager (sesudah ini: Finance Manager)", "harus disetujui orang lain"]) expect(dialog).toHaveTextContent(teks);
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-cancel")); });
  expect(mockPost).not.toHaveBeenCalled();
  expect(screen.getByTestId("queue-row-po1")).toBeInTheDocument();
});

test("draf invoice pelanggan (M-473): tombolnya Kirim invoice, tanpa Tolak, geser kiri tidak membuka penolakan", async () => {
  mockItem = { entity_type: "ar_invoice_send", entity_id: "inv1", label: "Kirim AR Invoice", title: "INV-2026-00001 · PT Katering Uji",
    status: "submitted", amount: 2500000, approve_label: "Kirim invoice", can_reject: false, created_at: "2026-12-14T03:00:00+00:00" };
  mockPerms = ["finance.ar.send"];
  render(<><MyApprovals /><ConfirmDialogHost /></>);
  expect(await screen.findByTestId("quick-approve-inv1")).toHaveTextContent("Kirim invoice");
  expect(screen.queryByTestId("quick-reject-inv1")).toBeNull();
  await act(async () => { mockDrag(null, { offset: { x: -110 } }); });
  expect(screen.queryByTestId("reject-reason-input")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByTestId("quick-approve-inv1")); });
  expect(await screen.findByTestId("approve-confirm-dialog")).toHaveTextContent("Kirim invoice?");
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-confirm")); });
  expect(mockPost).toHaveBeenCalledWith("/approvals/quick-action", expect.objectContaining({ entity_type: "ar_invoice_send", action: "approve" }));
});

test("penyetuju tanpa akses modul membuka dokumennya lewat Pusat Persetujuan; tombol HP punya nama", async () => {
  mockItem = PO;
  mockPerms = ["finance.payment.approve"];
  render(<><MyApprovals /><ConfirmDialogHost /></>);
  expect(await screen.findByTestId("queue-row-po1")).toHaveAttribute("href", "/my-approvals/po/po1");
  expect(screen.getByTestId("quick-approve-po1")).toHaveAccessibleName("Setujui PO-2612-0007");
  expect(screen.getByTestId("quick-reject-po1")).toHaveAccessibleName("Tolak PO-2612-0007");
});

test("selisih harga barang datang (M-160): catatan wajib, terkirim sebagai note, tanpa tombol Tolak", async () => {
  mockItem = { entity_type: "gr_price_variance", entity_id: "gr1", label: "Selisih Harga Barang Datang", title: "GR-2612-0004", status: "variance",
    amount: 30000, amount_label: "Selisih", link: "/procurement/gr/gr1", party: "Pemasok Uji", approve_label: "Setujui selisih", can_reject: false,
    note_label: "Catatan persetujuan", summary: "Beras 10 kg: harga PO Rp 12.000, harga invoice Rp 15.000. Invoice INV-7", created_at: "2026-12-14T03:00:00+00:00" };
  mockPerms = ["procurement.gr.match_approve"];
  render(<><MyApprovals /><ConfirmDialogHost /></>);
  expect(await screen.findByTestId("queue-summary-gr1")).toHaveTextContent("harga PO Rp 12.000, harga invoice Rp 15.000");
  expect(screen.queryByTestId("quick-reject-gr1")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByTestId("quick-approve-gr1")); });
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  expect(dialog).toHaveTextContent("tetap sebesar harga PO");
  expect(screen.getByTestId("approve-confirm-dialog-confirm")).toBeDisabled();
  await act(async () => { fireEvent.change(dialog.querySelector("textarea"), { target: { value: "Harga pasar naik" } }); });
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-confirm")); });
  expect(mockPost).toHaveBeenCalledWith("/approvals/quick-action",
    { entity_type: "gr_price_variance", entity_id: "gr1", action: "approve", note: "Harga pasar naik" });
});

test("klik ganda Konfirmasi Tolak: ditolak sekali, tanpa galat; status memakai sebutan layar modulnya", async () => {
  mockItem = { ...PO, entity_type: "stock_waste", entity_id: "w1", label: "Bahan Terbuang", title: "ADJ-1", status: "submitted", status_label: "Menunggu disahkan" };
  mockPerms = ["outlet.waste.approve"];
  render(<><MyApprovals /><ConfirmDialogHost /></>);
  await screen.findByTestId("queue-row-w1");
  expect(screen.getByText("Menunggu disahkan")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("quick-reject-w1")); });
  fireEvent.change(screen.getByTestId("reject-reason-input"), { target: { value: "salah jumlah" } });
  const tombol = screen.getByTestId("reject-confirm-btn");
  await act(async () => { fireEvent.click(tombol); });
  await act(async () => { fireEvent.click(tombol); });                       // dialognya sudah menutup
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(mockPost).toHaveBeenCalledWith("/approvals/quick-action", expect.objectContaining({ entity_id: "w1", action: "reject", reason: "salah jumlah" }));
});
