/** M-473: staf keuangan membuat & mengubah draf tagihan pelanggan, manajer keuangan (orang lain) yang mengirim. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { toast } from "sonner";
import ARInvoiceList from "../ARInvoiceList";

jest.setTimeout(20000);                          // formulir panjang; lewat 5 detik saat mesin CI sibuk

const STAFF = { id: "u-staf", permissions: ["finance.ar.read", "finance.ar.create", "finance.ar.update"] };
const MANAGER = { id: "u-manajer", permissions: ["finance.ar.read", "finance.ar.create", "finance.ar.update", "finance.ar.send", "finance.ar.receive"] };
const DRAFT = { id: "i1", invoice_no: "INV-1", status: "draft", customer_name: "PT Katering Uji", total_amount: 2500000, outstanding: 2500000, draft_version: 3,
  invoice_date: "2026-12-20", due_date: "2027-01-19", created_by: "u-staf", lines: [] };
let mockUser;
let mockInvoices;
const mockPost = jest.fn();
const mockSetParams = jest.fn();
let mockQuery = "";
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (url) => Promise.resolve({ data: { data: url.startsWith("/ar/invoices/") ? mockInvoices[0] : {} } }), post: (...a) => mockPost(...a) }, unwrap: (r) => r.data.data }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("react-router-dom", () => ({ Navigate: () => null, useSearchParams: () => [new URLSearchParams(mockQuery), mockSetParams], Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("@tanstack/react-query", () => ({ useQuery: ({ queryKey }) => ({ data: queryKey[1] === "invoices" ? mockInvoices : null, isLoading: false, refetch: () => {} }) }), { virtual: true });
jest.mock("@/hooks/useExcelExport", () => ({ __esModule: true, default: () => ({ downloading: false, exportXlsx: () => {} }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => ({ scope: { level: "group" } }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title, actions }) => <div>{title}{actions}</div> }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

// DataTable merender tabel (desktop) dan kartu (HP) sekaligus → ambil yang pertama.
const first = async (id) => (await screen.findAllByTestId(id))[0];
const show = (user, invoice = DRAFT) => {
  mockUser = user; mockInvoices = [invoice];
  render(<><ARInvoiceList /><ConfirmDialogHost /></>);
};
const openMenu = async () => { await act(async () => { fireEvent.keyDown(await first("invoice-actions-INV-1-more"), { key: "Enter" }); }); };
const giveReason = async (dialog, text) => {
  fireEvent.change(await screen.findByTestId(`${dialog}-input`), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByTestId(`${dialog}-confirm`)); });
};
beforeEach(() => { mockQuery = ""; });
beforeEach(() => mockPost.mockReset().mockResolvedValue({ data: { data: {} } }));

test("staf pembuat: melihat draf menunggu manajer keuangan, tanpa tombol kirim", async () => {
  show(STAFF);
  expect(await first("draft-wait-INV-1")).toHaveTextContent("Menunggu dikirim manajer keuangan");
  expect(screen.queryAllByTestId("send-invoice-INV-1")).toHaveLength(0);
  expect(screen.getByTestId("create-invoice-btn")).toBeInTheDocument();
  await act(async () => { fireEvent.click(await first("view-invoice-INV-1")); });
  expect(await screen.findByTestId("invoice-detail-dialog")).toHaveTextContent("Menunggu dikirim manajer keuangan");
  expect(screen.queryByTestId("invoice-detail-send")).toBeNull();
  expect(screen.queryByTestId("detail-record-payment")).toBeNull();          // draf belum menjadi piutang
});

test("manajer mengirim draf buatan staf sesudah membaca akibatnya", async () => {
  show(MANAGER);
  expect(screen.queryAllByTestId("draft-wait-INV-1")).toHaveLength(0);
  await act(async () => { fireEvent.click(await first("send-invoice-INV-1")); });
  expect(await screen.findByTestId("ar-send-confirm")).toHaveTextContent("Jurnal piutang dibuat");
  await act(async () => { fireEvent.click(screen.getByTestId("ar-send-confirm-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/ar/invoices/i1/send", { version: 3, total_amount: 2500000 }));   // yang dilihat
});

test("manajer tidak mengirim draf buatannya sendiri", async () => {
  show(MANAGER, { ...DRAFT, created_by: MANAGER.id });
  expect(await first("draft-wait-INV-1")).toHaveTextContent("manajer keuangan lain");
  expect(screen.queryAllByTestId("send-invoice-INV-1")).toHaveLength(0);
});

test("manajer yang mengubah draf staf juga tidak mengirimnya", async () => {
  show(MANAGER, { ...DRAFT, sod_user_ids: [MANAGER.id] });
  expect(await first("draft-wait-INV-1")).toHaveTextContent("membuat atau mengubah draf ini");
  expect(screen.queryAllByTestId("send-invoice-INV-1")).toHaveLength(0);
});

test("notifikasi membuka invoice-nya; manajer mengembalikan draf ke pembuatnya dengan alasan", async () => {
  mockQuery = "tab=ar-invoices&invoice=i1";
  show(MANAGER);
  const back = await screen.findByTestId("invoice-detail-return");       // rinciannya terbuka sendiri
  await act(async () => { fireEvent.click(back); });
  await giveReason("ar-return-dialog", "Harga salah");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/ar/invoices/i1/return", { reason: "Harga salah" }));
});

test("pembuat: melihat alasan pengembalian, mengajukan lagi, atau membatalkan drafnya", async () => {
  show(STAFF, { ...DRAFT, returned_at: "2026-12-25T03:00:00+00:00", return_reason: "Harga salah" });
  expect(await first("draft-returned-INV-1")).toHaveTextContent("Harga salah");
  await act(async () => { fireEvent.click(await first("resubmit-invoice-INV-1")); });
  expect(mockPost).toHaveBeenCalledWith("/ar/invoices/i1/resubmit", {});
  await openMenu();
  expect(screen.queryByTestId("return-invoice-INV-1")).toBeNull();
  await act(async () => { fireEvent.click(await screen.findByTestId("cancel-invoice-INV-1")); });
  await giveReason("ar-cancel-dialog", "Ganda");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/ar/invoices/i1/cancel", { reason: "Ganda" }));
});

test("draf yang dikembalikan: manajer yang bukan penyusunnya tidak ditawari Ajukan lagi", async () => {
  show(MANAGER, { ...DRAFT, returned_at: "2026-12-25T03:00:00+00:00", return_reason: "Harga salah" });
  await first("draft-returned-INV-1");
  expect(screen.queryAllByTestId("resubmit-invoice-INV-1")).toHaveLength(0);
});

test("draf yang dibatalkan: alasannya terbaca di rincian dan tidak ikut dihitung di kartu jumlah", async () => {
  show(STAFF, { ...DRAFT, status: "cancelled", cancelled_reason: "Pelanggan batal", outstanding: 0 });
  expect(screen.getByTestId("ar-kpi-count")).toHaveTextContent(/0$/);
  await act(async () => { fireEvent.click(await first("view-invoice-INV-1")); });
  expect(await screen.findByTestId("invoice-detail-cancelled")).toHaveTextContent("Dibatalkan: Pelanggan batal");
});

test("buat invoice: Rp 0 atau tanpa deskripsi tidak terkirim; sesudah tersimpan formulirnya kosong lagi", async () => {
  show(STAFF);
  const open = async () => { await act(async () => { fireEvent.click(await first("create-invoice-btn")); }); };
  const save = async () => { await act(async () => { fireEvent.click(screen.getByTestId("confirm-create-invoice")); }); };
  const fill = (id, value) => fireEvent.change(screen.getAllByTestId(id)[0], { target: { value } });
  await open();
  fill("invoice-customer-name", "PT Uji");
  await save();
  fill("line-desc-0", "Katering");
  await save();
  expect(mockPost).not.toHaveBeenCalled();
  expect(toast.error.mock.calls.flat()).toEqual(["Baris 1: deskripsi wajib diisi", expect.stringContaining("Rp 0")]);
  fill("line-price-0", "100000");
  await save();
  expect(mockPost).toHaveBeenCalledTimes(1);
  await open();
  expect(screen.getByTestId("invoice-customer-name")).toHaveValue("");
  expect(screen.getAllByTestId("line-desc-0")[0]).toHaveValue("");
});

test("yang hanya boleh melihat: tanpa tombol buat, kirim, atau catat piutang di draf", async () => {
  show({ id: "u-lihat", permissions: ["finance.ar.read"] });
  await first("draft-wait-INV-1");
  for (const id of ["create-invoice-btn", "add-customer-btn", "send-invoice-INV-1"]) expect(screen.queryAllByTestId(id)).toHaveLength(0);
});
