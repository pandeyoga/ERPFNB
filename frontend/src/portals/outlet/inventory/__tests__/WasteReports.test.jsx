/** Bahan terbuang (M-194): staf mencatat tanpa melihat nilai; manajer mengesahkan; `?new=1` langsung membuka isian. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import WasteReports from "../WasteReports";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockSetParams = jest.fn();
let mockQuery = "";
let mockPerms = [];
jest.mock("@/lib/api", () => ({ __esModule: true, API_BASE: "/api", default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null, unwrapError: (e) => e?.response?.data?.errors?.[0]?.message || String(e) }));
jest.mock("react-router-dom", () => ({ useSearchParams: () => [new URLSearchParams(mockQuery), mockSetParams], useLocation: () => ({ pathname: "/", search: "" }),
  Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p), user: { id: "u1" } }) }));
const mockScope = { allOutlets: [{ id: "o1", name: "Toko A" }], scopedOutlets: [{ id: "o1", name: "Toko A" }], outletId: "o1", currentOutlet: { id: "o1", name: "Toko A" } };
jest.mock("../../OutletScopeContext", () => ({ useOutletScopeCtx: () => mockScope }));

const ROW = { id: "w1", doc_no: "ADJ-1", outlet_id: "o1", status: "submitted", cause_label: "Tumpah", created_by_name: "Dewi", created_at: "2026-12-24T03:00:00+00:00",
  lines: [{ item_id: "i1", item_name: "Susu", unit: "ml", qty: 500 }], viewer: { can_approve: false, can_reject: false } };
let detail;
const bungkus = (d, meta) => ({ data: { data: d, meta } });
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });

beforeEach(() => {
  mockQuery = ""; mockPerms = ["outlet.waste.create"]; detail = ROW;
  mockSetParams.mockReset();
  mockPost.mockReset().mockResolvedValue(bungkus({}));
  mockGet.mockReset().mockImplementation((url) => Promise.resolve(url === "/ai/items/suggest" ? bungkus([{ id: "i1", name: "Susu", unit: "liter", units: ["liter", "ml"] }])
    : url === "/inventory/waste/w1" ? bungkus(detail) : bungkus([ROW], { total: 1 })));
});
const buka = async () => { render(<><WasteReports /><ConfirmDialogHost /></>); await screen.findAllByText("Susu 500 ml"); };

test("staf mencatat: barang, jumlah, satuan, sebab", async () => {
  mockQuery = "new=1";
  await buka();
  expect(screen.getByTestId("waste-save")).toBeDisabled();
  const item = screen.getByTestId("waste-item-0");
  await act(async () => { fireEvent.focus(item); fireEvent.change(item, { target: { value: "sus" } }); });
  const pilihan = await screen.findByText("Susu");
  await act(async () => { fireEvent.click(pilihan); });
  fireEvent.change(screen.getByTestId("waste-qty-0"), { target: { value: "1,5" } });
  expect(screen.getByTestId("waste-problem")).toHaveTextContent("Pilih sebabnya");
  await klik("waste-cause-lainnya");
  expect(screen.getByTestId("waste-problem")).toHaveTextContent("Tulis keterangannya");
  fireEvent.change(screen.getByTestId("waste-notes"), { target: { value: "kena hujan" } });
  await klik("waste-save");
  expect(mockPost).toHaveBeenCalledWith("/inventory/waste", { outlet_id: "o1", cause: "lainnya", notes: "kena hujan", photo_id: null,
    lines: [{ item_id: "i1", qty: 1.5, unit: "liter" }] });
});

test("staf tidak melihat nilai dan tidak punya tombol mengesahkan", async () => {
  mockQuery = "id=w1";
  await buka();
  const dlg = await screen.findByTestId("waste-detail");
  expect(dlg).toHaveTextContent("Stok belum berubah");
  expect(dlg).not.toHaveTextContent("Rp");
  expect(screen.queryByTestId("waste-approve")).toBeNull();
});

test("manajer toko mengesahkan", async () => {
  mockQuery = "id=w1"; mockPerms = ["outlet.waste.create", "outlet.waste.approve"];
  detail = { ...ROW, value: 12000, viewer: { can_approve: true, can_reject: true } };
  await buka();
  expect(await screen.findByTestId("waste-detail")).toHaveTextContent("12.000");
  await klik("waste-approve");
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Setujui" }).pop()); });
  expect(mockPost).toHaveBeenCalledWith("/inventory/waste/w1/approve", {});
});

test("tanpa izin mencatat: tombolnya tidak ada walau alamatnya dibuka langsung", async () => {
  mockQuery = "new=1"; mockPerms = ["outlet.waste.approve"];
  await buka();
  expect(screen.queryByTestId("waste-new")).toBeNull();
  expect(screen.queryByTestId("waste-form")).toBeNull();
});

test("jumlah melebihi stok: diperingatkan dulu, lalu tetap bisa dicatat", async () => {
  mockQuery = "new=1";
  mockPost.mockRejectedValue({ response: { data: { errors: [{ code: "WASTE_OVER_STOCK", message: "Susu 999 liter: lebih banyak daripada stok yang tercatat di toko ini." }] } } });
  await buka();
  const item = screen.getByTestId("waste-item-0");
  await act(async () => { fireEvent.focus(item); fireEvent.change(item, { target: { value: "sus" } }); });
  const pilihan = await screen.findByText("Susu");
  await act(async () => { fireEvent.click(pilihan); });
  fireEvent.change(screen.getByTestId("waste-qty-0"), { target: { value: "999" } });
  await klik("waste-cause-tumpah");
  await klik("waste-save");
  expect(await screen.findByTestId("waste-over-stock")).toHaveTextContent("lebih banyak daripada stok");
  await klik("waste-over-stock-cancel");                                       // Periksa lagi: tidak ada yang tersimpan, isian tetap ada
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("waste-qty-0")).toHaveValue("999");
  await klik("waste-save");
  mockPost.mockResolvedValue(bungkus({}));
  await act(async () => { fireEvent.click(await screen.findByTestId("waste-over-stock-confirm")); });
  expect(mockPost).toHaveBeenLastCalledWith("/inventory/waste", expect.objectContaining({ confirmed_item_ids: ["i1"] }));
});
