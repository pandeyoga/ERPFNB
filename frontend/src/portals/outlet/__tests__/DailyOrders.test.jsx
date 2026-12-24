/** Pesanan harian dapur/bar/floor: buka isi & status (M-127/M-217), baris salah ditandai (M-216), form tertutup ditanya dulu
 *  (M-190), tab sesuai izin (M-214), satuan barang terdaftar dipilih (M-162). */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import DailyOrdersHub from "../DailyOrdersHub";
import { dailyOrderHint, dailyOrderLabel } from "../dailyOrderKinds";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { toast } from "sonner";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockSetParams = jest.fn();
let mockPerms = [];
let mockQuery = "";
let mockOutlets = [{ id: "o1", name: "Toko 1" }];
jest.mock("@/lib/api", () => ({
  __esModule: true, API_BASE: "/api", unwrap: (r) => r?.data?.data ?? null,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) },
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p) }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock("react-router-dom", () => ({
  useSearchParams: () => [new URLSearchParams(mockQuery), (...a) => mockSetParams(...a)], useLocation: () => ({}), useNavigate: () => () => {},
}), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("@/components/shared/SimpleSelect", () => ({ __esModule: true, default: ({ value, onValueChange, options, testId }) => (
  <input data-testid={testId} data-options={options.map((o) => o.label).join("|")} value={value || ""} onChange={(e) => onValueChange(e.target.value)} />
) }));
jest.mock("@/components/shared/ItemAutocomplete", () => ({ __esModule: true, default: ({ value, onSelect, onChange, dataTestId }) => (
  <>
    <input data-testid={dataTestId} value={value} onChange={(e) => onChange(e.target.value)} />
    <button type="button" data-testid={`${dataTestId}-pilih`} onClick={() => onSelect({ id: "gula", name: "Gula Pasir", unit: "kg" })}>pilih</button>
  </>
) }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({ scopedOutlets: mockOutlets, outletId: mockOutlets.length === 1 ? mockOutlets[0].id : "", loaded: true }),
}));

const DRAFT = {
  id: "d1", doc_no: "PR-2612-0007", kind: "kdo", source: "kdo", status: "draft", outlet_id: "o1", outlet_name: "Toko 1",
  request_date: "2026-12-20", requester_name: "Staf Dapur", est_total: 150000, created_at: "2026-12-20T02:00:00+00:00", notes: "pagi",
  lines: [{ item_id: "gula", item_name: "Gula Pasir", name: "Gula Pasir", qty: 2.5, unit: "kg", est_cost: 15000 }],
};
const REJECTED = { ...DRAFT, id: "r1", status: "rejected", rejected_reason: "Stok masih banyak", submitted_at: "2026-12-20T03:00:00+00:00",
  approval_chain: [{ action: "rejected", approver_name: "Kepala Toko", at: "2026-12-20T04:00:00+00:00", note: "Stok masih banyak" }] };
let mockDocs = {};

beforeEach(() => {
  mockPerms = ["outlet.kdo.create"]; mockQuery = ""; mockOutlets = [{ id: "o1", name: "Toko 1" }];
  mockDocs = { d1: DRAFT, r1: REJECTED };
  [mockPost, mockPut].forEach((m) => m.mockReset().mockResolvedValue({ data: { data: {} } }));
  toast.error.mockClear(); toast.success.mockClear(); mockSetParams.mockClear();
  mockGet.mockReset().mockImplementation((url) => {
    const id = /daily-orders\/(.+)$/.exec(url)?.[1];
    if (id) return Promise.resolve({ data: { data: mockDocs[id] } });
    if (url === "/procurement/item-units") return Promise.resolve({ data: { data: { gula: [{ unit: "kg", factor: 1 }, { unit: "karung", factor: 25 }] } } });
    if (/favorites$/.test(url)) return Promise.resolve({ data: { data: [] } });
    return Promise.resolve({ data: { data: Object.values(mockDocs), meta: { total: 2, per_page: 20 } } });
  });
});
const buka = async () => { render(<><DailyOrdersHub /><ConfirmDialogHost /></>); await act(async () => {}); };
const klik = async (id) => { await act(async () => { fireEvent.click(screen.getAllByTestId(id)[0]); }); };
const isi = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

test("tab hanya bagian yang boleh dibuat; tanpa ?type = bagian pertama miliknya", async () => {
  mockPerms = ["outlet.bdo.create"];
  await buka();
  expect(screen.getByTestId("tab-bdo")).toBeInTheDocument();
  expect(screen.queryByTestId("tab-kdo")).toBeNull();
  expect(screen.getByTestId("daily-orders-content-bdo")).toBeInTheDocument();
  expect(mockGet).toHaveBeenCalledWith("/outlet/bdo", expect.anything());
  expect(mockGet).not.toHaveBeenCalledWith("/outlet/kdo", expect.anything());
});

test("ketuk pesanan ditolak → isi, pemohon, nominal, alasan, riwayat; pesan lagi menyalin isinya sebagai pesanan baru", async () => {
  await buka();
  expect(screen.getAllByText("Gula Pasir").length).toBeGreaterThan(0); // nama barang terlihat sejak di daftar
  await klik("kdo-open-r1");
  expect(screen.getByTestId("daily-order-rejected")).toHaveTextContent("Stok masih banyak");
  expect(screen.getByTestId("daily-order-lines")).toHaveTextContent("Gula Pasir2,5 kg");
  expect(screen.getByTestId("daily-order-facts")).toHaveTextContent("Staf Dapur");
  expect(screen.getByTestId("daily-order-facts")).toHaveTextContent("150.000");
  expect(screen.getByTestId("daily-order-history")).toHaveTextContent("Ditolak oleh Kepala Toko");
  expect(screen.queryByTestId("daily-order-cancel")).toBeNull();
  await klik("daily-order-reorder");
  expect(screen.getByTestId("kdo-line-qty-0")).toHaveValue("2,5");
  await klik("kdo-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/kdo", expect.objectContaining({
    outlet_id: "o1", status: "submitted", lines: [expect.objectContaining({ item_id: "gula", qty: 2.5, unit: "kg" })] }));
  expect(mockPut).not.toHaveBeenCalled();
});

test("draf: diajukan langsung, atau dibatalkan sesudah konfirmasi", async () => {
  await buka();
  await klik("kdo-open-d1");
  await klik("daily-order-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-orders/d1/submit", undefined);
  await klik("daily-order-cancel");
  expect(mockPost).toHaveBeenCalledTimes(1);
  await klik("daily-order-cancel-dialog-confirm"); // alasan opsional
  expect(mockPost).toHaveBeenLastCalledWith("/outlet/daily-orders/d1/cancel", { reason: null });
});

test("draf diubah lalu disimpan ke dokumen yang sama; satuan barang terdaftar dipilih, bukan diketik", async () => {
  await buka();
  await klik("kdo-open-d1");
  await klik("daily-order-edit");
  expect(screen.getByTestId("kdo-line-unit-0")).toHaveAttribute("data-options", "kg|karung (25 kg)");
  isi("kdo-line-qty-0", "4");
  isi("kdo-line-unit-0", "karung");
  await klik("kdo-save-draft");
  expect(mockPut).toHaveBeenCalledWith("/outlet/daily-orders/d1", expect.objectContaining({
    status: "draft", request_date: "2026-12-20", notes: "pagi", lines: [expect.objectContaining({ item_id: "gula", qty: 4, unit: "karung" })] }));
  expect(mockPost).not.toHaveBeenCalled();
});

test("jumlah kosong/0/minus ditandai dan tidak terkirim; baris kosong total diabaikan; jumlah awal kosong, bukan 1", async () => {
  await buka();
  await klik("kdo-new");
  expect(screen.getByTestId("kdo-line-qty-0")).toHaveValue("");
  await klik("kdo-line-name-0-pilih");
  for (const salah of ["", "0", "-2"]) {
    isi("kdo-line-qty-0", salah);
    await klik("kdo-submit");
    expect(screen.getByTestId("kdo-line-problem-0")).toBeInTheDocument();
  }
  expect(toast.error).toHaveBeenLastCalledWith(expect.stringContaining("Baris 1 (Gula Pasir)"));
  expect(mockPost).not.toHaveBeenCalled();
  isi("kdo-line-qty-0", "3");
  expect(screen.queryByTestId("kdo-line-problem-0")).toBeNull();
  await klik("kdo-add-line");
  await klik("kdo-submit");
  expect(mockPost.mock.calls[0][1].lines).toEqual([expect.objectContaining({ name: "Gula Pasir", item_id: "gula", qty: 3, unit: "kg" })]);
});

test("nama barang diketik ulang → id barang lama tidak ikut terkirim, satuan boleh diketik", async () => {
  await buka();
  await klik("kdo-new");
  await klik("kdo-line-name-0-pilih");
  isi("kdo-line-name-0", "Daun jeruk");
  isi("kdo-line-qty-0", "2");
  expect(screen.getByTestId("kdo-line-unit-0")).not.toHaveAttribute("data-options");
  isi("kdo-line-unit-0", "ikat");
  await klik("kdo-submit");
  expect(mockPost.mock.calls[0][1].lines).toEqual([expect.objectContaining({ name: "Daun jeruk", item_id: null, unit: "ikat" })]);
});

test("form berisi yang ditutup ditanya dulu; form yang belum diisi langsung tertutup", async () => {
  await buka();
  await klik("kdo-new");
  await klik("kdo-form-cancel");
  expect(screen.queryByTestId("kdo-form-dialog")).toBeNull();
  await klik("kdo-new");
  await klik("kdo-line-name-0-pilih");
  await act(async () => { fireEvent.keyDown(screen.getByTestId("kdo-form-dialog"), { key: "Escape" }); });
  expect(screen.getByTestId("confirm-dialog")).toBeInTheDocument();
  await klik("confirm-cancel");
  expect(screen.getByTestId("kdo-line-name-0")).toHaveValue("Gula Pasir");
  await klik("kdo-form-cancel");
  await klik("confirm-ok");
  expect(screen.queryByTestId("kdo-form-dialog")).toBeNull();
});

test("lebih dari satu toko: tokonya wajib dipilih, tidak ditebak", async () => {
  mockOutlets = [{ id: "o1", name: "Toko 1" }, { id: "o2", name: "Toko 2" }];
  mockQuery = "type=kdo&new=1"; // tombol "Pesan bahan" di Beranda
  await buka();
  await klik("kdo-line-name-0-pilih");
  isi("kdo-line-qty-0", "1");
  await klik("kdo-submit");
  expect(toast.error).toHaveBeenCalledWith("Pilih outlet dulu.");
  isi("kdo-form-outlet", "o2");
  await klik("kdo-submit");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/outlet/kdo", expect.objectContaining({ outlet_id: "o2" })));
});

test("tautan notifikasi (?id=) langsung membuka pesanan; ditutup → parameter id dilepas", async () => {
  mockQuery = "type=kdo&id=r1";
  await buka();
  expect(screen.getByTestId("daily-order-detail")).toHaveTextContent("PR-2612-0007");
  await act(async () => { fireEvent.keyDown(screen.getByTestId("daily-order-detail"), { key: "Escape" }); });
  expect(mockSetParams).toHaveBeenCalledWith({ type: "kdo" }, { replace: true });
});

test("status barang mengikuti PO-nya: belum dikirim ke supplier tidak disebut sudah dipesankan", () => {
  expect(dailyOrderHint({ status: "converted", supply_stage: "preparing" })).toMatch(/belum dikirim ke supplier/);
  expect(dailyOrderLabel({ status: "converted", supply_stage: "ordered" })).toBe("Sudah dipesan");
  expect(dailyOrderLabel({ status: "converted", supply_stage: "partly_received" })).toBe("Datang sebagian");
  expect(dailyOrderHint({ status: "approved", supply_stage: "ordered" })).toMatch(/^Sebagian pesanan sudah dibuatkan PO/);
  expect(dailyOrderLabel({ status: "approved" })).toBeUndefined();
});
