/** Aset tetap (UAT M-497 / M-498): form menanyakan toko & cara perolehan, layar mengatakan jurnal dibuat atau tidak, dan
 *  aset tersimpan bisa diperbaiki dari layar detail. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import FixedAssetList from "../FixedAssetList";
import FixedAssetDetail from "../FixedAssetDetail";

jest.setTimeout(20000); // form panjang: 2-3 detik saat mesin senggang, lewat 5 detik saat mesin CI sibuk

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
let mockUser;
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) },
  unwrap: (res) => res?.data?.data ?? null, unwrapError: (e) => e?.response?.data?.errors?.[0] ?? null,
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useParams: () => ({ id: "fa-1" }), useLocation: () => ({ pathname: "/", search: "" }),
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
}), { virtual: true });
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockStores = [{ id: "o-1", name: "Toko Satu" }, { id: "o-2", name: "Toko Dua" }];
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({
  outletId: "", scopedOutlets: mockStores, allOutlets: mockStores, isFullAccess: true, loaded: true }) }));
const mockError = jest.fn();
const mockSuccess = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a) => mockError(...a), success: (...a) => mockSuccess(...a) } }));
jest.mock("@/components/shared/SimpleSelect", () => {
  const React = require("react");
  return { __esModule: true, default: ({ value, onValueChange, options, testId }) => React.createElement("select",
    { "data-testid": testId, value, onChange: (e) => onValueChange(e.target.value) },
    options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)) };
});

const ACCOUNTS = {
  paid: [{ id: "coa-bca", bank_account_id: "ba-1", label: "BCA (Bank)" }, { id: "coa-kas", bank_account_id: "ba-2", label: "Kas (Kas)" }],
  payable: [{ id: "coa-2150", label: "2150 — Accrued Expenses" }], opening: [{ id: "coa-3001", label: "3001 — Modal" }],
};
const ASSET = { id: "fa-1", asset_code: "MACH-0021", name: "Mesin Espresso", category: "MACH", status: "active", outlet_id: null,
  purchase_date: "2026-11-10", purchase_cost: 24000000, book_value: 24000000, accumulated_dep: 0, salvage_value: 0, useful_life_years: 5,
  dep_method: "straight_line", location: "Bar" };
const ok = (data) => Promise.resolve({ data: { success: true, data } });
let asset;
beforeEach(() => {
  jest.clearAllMocks();
  asset = ASSET;
  mockUser = { permissions: ["*"] };
  mockGet.mockImplementation((url) => ok({
    "/assets": { items: [asset, { ...ASSET, id: "fa-2", asset_code: "MACH-0001", outlet_id: "o-2" }] },
    "/assets/categories": { categories: [{ code: "MACH", name: "Mesin" }] },
    "/assets/register": {}, "/assets/acquisition-accounts": ACCOUNTS,
    "/assets/fa-1": asset, "/assets/fa-1/schedule": { schedule: [] },
  }[url]));
  mockPost.mockImplementation(() => ok({ ...ASSET, acquisition_je_id: "je-1" }));
  mockPut.mockImplementation(() => ok(ASSET));
});
const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const click = (id) => fireEvent.click(screen.getByTestId(id));

describe("Penyusutan sekaligus", () => {
  test("satu tombol menjalankan penyusutan semua aset untuk satu periode", async () => {
    mockPost.mockImplementation(() => ok({ period: "2026-12", posted: 39, already_posted: 1, waiting_acquisition: 3, skipped: 2 }));
    render(<FixedAssetList />);
    await screen.findAllByTestId("asset-store-MACH-0001");
    click("depreciate-all-btn");
    type("depreciate-all-period", "2026-12");
    click("depreciate-all-confirm");
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/depreciation/post", { period: "2026-12" }));
    await waitFor(() => expect(mockSuccess).toHaveBeenCalledWith(expect.stringMatching(
      /^Penyusutan Desember\s2026: 39 aset diposting, 1 sudah diposting sebelumnya, 3 menunggu jurnal perolehannya diposting, 2 tidak perlu disusutkan$/)));
    expect(screen.queryByTestId("depreciate-all-dialog")).toBeNull();
  });

  test("tanpa izin: tombolnya tidak ada", async () => {
    mockUser = { permissions: ["finance.asset.read"] };
    render(<FixedAssetList />);
    await screen.findAllByTestId("asset-store-MACH-0001");
    expect(screen.queryByTestId("depreciate-all-btn")).toBeNull();
    expect(screen.queryByTestId("add-asset-btn")).toBeNull();
  });
});

describe("Tambah Aset", () => {
  async function openForm() {
    render(<FixedAssetList />);
    expect((await screen.findAllByTestId("asset-store-MACH-0001"))[0]).toHaveTextContent("Toko Dua");
    expect(screen.getAllByTestId("asset-store-MACH-0021")[0]).toHaveTextContent("Pusat");
    click("add-asset-btn");
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/assets/acquisition-accounts", { scope: false }));
    type("asset-name-input", "Mesin Espresso");
    type("asset-purchase-date", "2026-11-10");
    type("asset-cost-input", "24000000");
  }

  test("toko, cara perolehan, dan rekening wajib dipilih; jurnal ikut dibuat", async () => {
    await openForm();
    click("confirm-add-asset");
    expect(mockError).toHaveBeenLastCalledWith("Pilih toko pemilik aset ini");
    type("asset-store-select", "o-1");
    click("confirm-add-asset");
    expect(mockError).toHaveBeenLastCalledWith("Pilih cara perolehan aset");
    type("asset-acquisition-method", "paid");
    click("confirm-add-asset");
    expect(mockError).toHaveBeenLastCalledWith("Pilih rekening yang dipakai membayar");
    expect(mockPost).not.toHaveBeenCalled();
    type("asset-acquisition-account", "ba-2");
    click("confirm-add-asset");
    await waitFor(() => expect(mockSuccess).toHaveBeenCalledWith("Aset ditambahkan dan jurnal perolehannya sudah dibuat"));
    const [url, body] = mockPost.mock.calls[0];
    expect(url).toBe("/assets");
    expect(body).toMatchObject({ name: "Mesin Espresso", purchase_cost: 24000000, outlet_id: "o-1",
      acquisition_method: "paid", acquisition_credit_id: "coa-kas" });
    expect(body).not.toHaveProperty("store");
  });

  test("sudah dicatat di jurnal lain: layar mengatakan tidak ada jurnal yang dibuat", async () => {
    mockPost.mockImplementation(() => ok(ASSET));
    await openForm();
    type("asset-store-select", "PUSAT");
    type("asset-acquisition-method", "recorded");
    expect(screen.getByTestId("asset-acquisition-hint")).toHaveTextContent("Tidak ada jurnal yang dibuat");
    expect(screen.queryByTestId("asset-acquisition-account")).toBeNull();
    click("confirm-add-asset");
    await waitFor(() => expect(mockSuccess).toHaveBeenCalledWith(expect.stringContaining("tanpa jurnal baru")));
    const body = mockPost.mock.calls[0][1];
    expect(body).toMatchObject({ outlet_id: "", acquisition_method: "recorded" });
    expect(body).not.toHaveProperty("acquisition_credit_id");
  });
});

describe("Detail aset", () => {
  test("aset tanpa jurnal: ada keterangan dan jalan mencatatnya", async () => {
    render(<FixedAssetDetail />);
    expect(await screen.findByTestId("asset-no-journal")).toHaveTextContent("tanpa jurnal perolehan");
    expect(screen.getByTestId("asset-info-store")).toHaveTextContent("Pusat");
    click("asset-record-acquisition-btn");
    type("asset-acquisition-method", "payable"); // satu-satunya akun langsung terpilih
    await waitFor(() => expect(screen.getByTestId("asset-acquisition-account")).toHaveValue("coa-2150"));
    type("asset-acquisition-date", "2026-12-01");
    click("confirm-asset-acquisition");
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/fa-1/acquisition",
      { acquisition_method: "payable", acquisition_credit_id: "coa-2150", entry_date: "2026-12-01" }));
    expect(mockSuccess).toHaveBeenCalledWith("Jurnal perolehan aset dibuat");
  });

  test("toko bisa diubah; jurnal yang sudah ada ditautkan", async () => {
    asset = { ...ASSET, acquisition_je_id: "je-9" };
    render(<FixedAssetDetail />);
    expect(await screen.findByTestId("asset-acquisition-journal")).toHaveAttribute("href", "/finance/journals/je-9");
    expect(screen.queryByTestId("asset-no-journal")).toBeNull();
    click("asset-edit-btn");
    const dialog = within(screen.getByTestId("asset-edit-dialog"));
    fireEvent.change(dialog.getByTestId("asset-store-select"), { target: { value: "o-2" } });
    expect(dialog.getByTestId("asset-edit-store-note")).toHaveTextContent("mulai penyusutan berikutnya");
    click("confirm-asset-edit");
    await waitFor(() => expect(mockPut).toHaveBeenCalledWith("/assets/fa-1",
      { name: "Mesin Espresso", outlet_id: "o-2", location: "Bar", invoice_no: "", notes: "" }));
  });

  test("pelepasan dengan hasil penjualan menanyakan rekening penerima", async () => {
    render(<FixedAssetDetail />);
    fireEvent.click(await screen.findByTestId("dispose-btn"));
    type("disposal-date-input", "2026-12-10");
    expect(screen.queryByTestId("disposal-account")).toBeNull();
    type("disposal-proceeds-input", "15000000");
    await waitFor(() => expect(within(screen.getByTestId("disposal-account")).getAllByRole("option")).toHaveLength(3));
    click("confirm-dispose");
    expect(mockError).toHaveBeenLastCalledWith("Pilih rekening yang menerima hasil penjualan");
    type("disposal-account", "ba-1");
    click("confirm-dispose");
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/fa-1/dispose",
      { disposal_date: "2026-12-10", disposal_proceeds: 15000000, notes: "", bank_account_id: "ba-1" }));
  });

  test("tanpa izin ubah/tambah: tombolnya tidak tampil", async () => {
    mockUser = { permissions: ["finance.asset.read"] };
    render(<FixedAssetDetail />);
    await screen.findByTestId("asset-no-journal");
    expect(screen.queryByTestId("asset-edit-btn")).toBeNull();
    expect(screen.queryByTestId("asset-record-acquisition-btn")).toBeNull();
  });

  test("jurnal yang menunggu orang lain: tidak ditawari mencatat perolehan lagi", async () => {
    asset = { ...ASSET, acquisition_method: "paid", acquisition_request_id: "req-1" };
    render(<FixedAssetDetail />);
    expect(await screen.findByTestId("asset-info-acquisition")).toHaveTextContent("Menunggu diposting orang lain");
    expect(screen.getByTestId("asset-waiting-post")).toHaveTextContent("belum masuk buku besar");
    expect(screen.queryByTestId("asset-no-journal")).toBeNull();
    for (const id of ["post-dep-btn", "revalue-btn", "dispose-btn"]) expect(screen.queryByTestId(id)).toBeNull();   // server menolaknya
  });

  test("aset yang sudah direvaluasi tetap bisa disusutkan", async () => {
    asset = { ...ASSET, status: "revalued" };
    render(<FixedAssetDetail />);
    expect(await screen.findByTestId("post-dep-btn")).toBeInTheDocument();
  });
});
