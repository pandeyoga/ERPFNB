/** Draf PR (UAT M-127, M-216): bisa dibuka, diubah, diajukan, dibatalkan; jumlah kosong/0 ditandai di barisnya. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import PrDraftActions from "../PrDraftActions";
import PRForm from "../PRForm";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockNavigate = jest.fn();
let mockPerms = [];
let mockId;
jest.mock("react-router-dom", () => {
  const params = new URLSearchParams();
  return {
    useNavigate: () => mockNavigate, useParams: () => ({ id: mockId }), useSearchParams: () => [params], useLocation: () => ({}),
    Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  };
}, { virtual: true });
jest.mock("@/lib/api", () => ({ __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) },
  unwrap: (r) => r?.data?.data, fetchAll: () => Promise.resolve({ data: { data: [] } }) }));
jest.mock("@/lib/auth", () => { const user = { permissions: ["*"], outlet_ids: [] }; return { useAuth: () => ({ user, can: (p) => mockPerms.includes(p) }) }; });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock("@/hooks/useOutletScope", () => { const v = { allOutlets: [{ id: "o1", name: "Toko A" }], loaded: true, outletId: "o1" }; return { __esModule: true, default: () => v }; });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("@/components/shared/AIVendorRecommendation", () => ({ AIVendorRecommendationModal: () => null }));
jest.mock("@/components/shared/ItemAutocomplete", () => ({ __esModule: true,
  default: ({ value, onChange, onSelect, outletId, dataTestId }) => (<>
    <input aria-label="barang" value={value} onChange={(e) => onChange(e.target.value)} data-testid={dataTestId} data-outlet={outletId} />
    <button type="button" data-testid={`${dataTestId}-pilih`} onClick={() => onSelect({ id: "i1", name: "Tisu", unit: "pak", last_price: 60800 })} />
  </>) }));

const DRAF = { id: "pr1", status: "draft", source: "manual", outlet_id: "o1", request_date: "2026-12-20",
  lines: [{ item_id: "i1", item_name: "Tisu", qty: 2, unit: "pak", est_cost: 12000 }] };
const satu = (id) => screen.getAllByTestId(id)[0];
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });
beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockReset().mockResolvedValue({ data: { data: null } });
  mockPerms = ["procurement.pr.create"]; mockId = undefined;
  mockPost.mockResolvedValue({ data: { data: { id: "pr1" } } });
  mockPut.mockResolvedValue({ data: { data: { id: "pr1" } } });
});

const aksi = (pr, onDone = jest.fn()) => { render(<><PrDraftActions pr={{ ...DRAF, ...pr }} onDone={onDone} /><ConfirmDialogHost /></>); return onDone; };

test("draf manual: Ubah, Ajukan, dan Batalkan (alasan boleh kosong)", async () => {
  const onDone = aksi({});
  expect(screen.getByTestId("pr-edit")).toHaveAttribute("href", "/procurement/pr/pr1/edit");
  await klik("pr-submit-draft");
  expect(mockPost).toHaveBeenLastCalledWith("/procurement/prs/pr1/submit", undefined);
  await klik("pr-cancel");
  await klik("pr-cancel-dialog-confirm");
  expect(mockPost).toHaveBeenLastCalledWith("/procurement/prs/pr1/cancel", { reason: null });
  expect(onDone).toHaveBeenCalledTimes(2);
});

test("pesanan dapur diubah di Daily Orders bila punya izinnya; sudah disetujui atau tanpa izin → tidak ada aksi", () => {
  aksi({ source: "kdo" });
  expect(screen.queryByTestId("pr-edit")).toBeNull();
  expect(screen.getByTestId("pr-submit-draft")).toBeInTheDocument();
});

test("punya izin pesanan dapur → Ubah menuju Daily Orders", () => {
  mockPerms = ["procurement.pr.create", "outlet.kdo.create"];
  aksi({ source: "kdo" });
  expect(screen.getByTestId("pr-edit")).toHaveAttribute("href", "/outlet/daily-orders?type=kdo&id=pr1");
});

test.each([["approved", ["procurement.pr.create"]], ["awaiting_approval", ["procurement.pr.create"]], ["draft", ["procurement.pr.read"]]])(
  "%s dengan izin %j → tidak ada aksi", (status, perms) => {
    mockPerms = perms;
    aksi({ status });
    expect(screen.queryByTestId("pr-cancel")).toBeNull();
    expect(screen.queryByTestId("pr-submit-draft")).toBeNull();
  });

test("mode ubah: isi draf dimuat dan disimpan ke PR yang sama", async () => {
  mockId = "pr1";
  mockGet.mockResolvedValue({ data: { data: DRAF } });
  render(<PRForm />);
  await waitFor(() => expect(satu("pr-line-qty-0")).toHaveValue("2"));
  expect(satu("pr-line-est-cost-0")).toHaveValue("12.000");
  fireEvent.change(satu("pr-line-qty-0"), { target: { value: "5" } });
  await klik("pr-submit");
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockPut).toHaveBeenCalledWith("/procurement/prs/pr1", expect.objectContaining({ status: "submitted",
    lines: [expect.objectContaining({ item_id: "i1", item_name: "Tisu", qty: 5, est_cost: 12000 })] }));
  expect(mockNavigate).toHaveBeenCalledWith("/procurement/pr/pr1");
});

test("draf yang ternyata sudah diajukan → kembali ke rinciannya dengan penjelasan", async () => {
  mockId = "pr1";
  mockGet.mockResolvedValue({ data: { data: { ...DRAF, status: "submitted" } } });
  render(<PRForm />);
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/procurement/pr/pr1", { replace: true }));
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("sudah diajukan"));
});

test("PR baru: jumlah mulai kosong dan baris bermasalah ditandai, tidak dikirim", async () => {
  render(<PRForm />);
  await screen.findAllByTestId("pr-line-qty-0");
  expect(satu("pr-line-qty-0")).toHaveValue("");
  fireEvent.change(satu("pr-line-item-0"), { target: { value: "Beras" } });
  await klik("pr-submit");
  expect(satu("pr-line-problem-0")).toHaveTextContent("Jumlahnya belum diisi");
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Baris 1 (Beras)"));
  fireEvent.change(satu("pr-line-qty-0"), { target: { value: "0" } });
  expect(satu("pr-line-problem-0")).toHaveTextContent("lebih dari 0");
  await klik("pr-submit");
  expect(mockPost).not.toHaveBeenCalled();
});

test("PR dengan barang yang belum pernah dibeli: ditanya dulu, dengan akibatnya (naik ke penyetuju tertinggi)", async () => {
  const kosong = [{ ...DRAF.lines[0], est_cost: 0, price_source: "unknown" }];
  aksi({ lines: kosong });
  await klik("pr-submit-draft");
  expect(screen.getByTestId("pr-zero-price")).toHaveTextContent(/Tisu belum punya riwayat harga.*penyetuju tertinggi/);
  await klik("pr-zero-price-cancel");
  expect(mockPost).not.toHaveBeenCalled();
  await klik("pr-submit-draft");
  await klik("pr-zero-price-confirm");
  expect(mockPost).toHaveBeenLastCalledWith("/procurement/prs/pr1/submit", undefined);
});

test("pesanan harian toko diajukan tanpa pertanyaan harga", async () => {
  aksi({ source: "kdo", lines: [{ ...DRAF.lines[0], est_cost: 0 }] });
  await klik("pr-submit-draft");
  expect(mockPost).toHaveBeenCalledTimes(1);
});

test("harga barang terdaftar boleh kosong: diisi server, tidak ditanyakan; harga perkiraan menyebut asalnya", async () => {
  mockId = "pr1";
  mockGet.mockResolvedValue({ data: { data: { ...DRAF, lines: [
    { ...DRAF.lines[0], price_source: "last_purchase" }, { item_id: "i2", item_name: "Gula", qty: 1, unit: "kg", est_cost: 0 }] } } });
  render(<><PRForm /><ConfirmDialogHost /></>);
  await waitFor(() => expect(satu("pr-line-price-source-0")).toHaveTextContent("harga pembelian terakhir"));
  expect(satu("pr-line-est-cost-1")).toHaveValue("");
  await klik("pr-submit");
  expect(screen.queryByTestId("pr-zero-price")).toBeNull();
  expect(mockPut.mock.calls[0][1].lines).toEqual([expect.objectContaining({ est_cost: 12000, price_source: "last_purchase" }),
    expect.objectContaining({ est_cost: 0, price_source: null })]);
  // nama diketik ulang = barang lain: perkiraan harga Tisu tidak ikut, harga yang diketik sendiri ikut
  fireEvent.change(satu("pr-line-item-0"), { target: { value: "Kopi langka" } });
  expect(satu("pr-line-est-cost-0")).toHaveValue("");
  fireEvent.change(satu("pr-line-est-cost-0"), { target: { value: "15000" } });
  expect(screen.queryByTestId("pr-line-price-source-0")).toBeNull();
  fireEvent.change(satu("pr-line-item-0"), { target: { value: "Kopi robusta" } });
  expect(satu("pr-line-est-cost-0")).toHaveValue("15.000");
});

test.each([[["outlet_budget.request_increase"], true], [[], false]])("PR melebihi budget toko (izin %j) → sisa budget tampil, minta tambahan: %s", async (perms, boleh) => {
  mockPerms = ["procurement.pr.create", ...perms];
  mockPost.mockImplementation((url) => (url === "/outlet-budget/precheck-pr"
    ? Promise.resolve({ data: { data: { block: true, bucket: "other", effective_bucket: "other", mode: "per_bucket", pr_total: 24000, remaining: 10000, shortfall: 14000,
      budget: { period_key: "2026-12" }, budget_id: "b1", reason: "OVER_BUDGET" } } })
    : Promise.reject({ response: { status: 422, data: { errors: [{ code: "OUTLET_BUDGET_BLOCK", message: "Melebihi sisa budget toko" }] } } })));
  aksi({});
  await klik("pr-submit-draft");
  expect(screen.getByTestId("block-bucket")).toHaveTextContent("TOKO (UMUM)");
  expect(screen.getByTestId("block-period")).toHaveTextContent("2026-12");
  expect(toast.error).not.toHaveBeenCalled();
  expect(screen.queryByTestId("block-btn-submit") !== null).toBe(boleh);
  expect(screen.queryByTestId("block-no-permission") !== null).toBe(!boleh);
});

test("rincian sisa budget tidak terbaca → pesan server tetap tampil, bukan dialog tanpa angka", async () => {
  mockPost.mockImplementation((url) => Promise.reject({ response: { status: url === "/outlet-budget/precheck-pr" ? 500 : 422,
    data: { errors: [{ code: "OUTLET_BUDGET_BLOCK", message: "Pesanan ini melebihi sisa budget toko" }] } } }));
  aksi({});
  await klik("pr-submit-draft");
  expect(toast.error).toHaveBeenCalledWith("Pesanan ini melebihi sisa budget toko");
  expect(screen.queryByTestId("block-bucket")).toBeNull();
});

test("harga di form = harga server untuk toko & satuan itu; dikosongkan lagi kembali ke perkiraan, ketikan sendiri tidak diganti", async () => {
  mockGet.mockImplementation((url, cfg) => Promise.resolve({ data: { data: url === "/procurement/line-prices"
    ? cfg.params.item_ids.split(",").map((id, i) => ({ item_id: id, unit: cfg.params.units.split(",")[i], unit_cost: 60900, price_source: "last_purchase" })) : null } }));
  render(<><PRForm /><ConfirmDialogHost /></>);
  await screen.findAllByTestId("pr-line-qty-0");
  expect(satu("pr-line-item-0")).toHaveAttribute("data-outlet", "o1");
  await act(async () => { fireEvent.click(satu("pr-line-item-0-pilih")); });
  expect(mockGet).toHaveBeenCalledWith("/procurement/line-prices", { scope: false, params: { outlet_id: "o1", item_ids: "i1", units: "pak" } });
  expect(satu("pr-line-est-cost-0")).toHaveValue("60.900");                // bukan 60.800 (pembelian toko lain)
  const harga = satu("pr-line-est-cost-0");
  fireEvent.change(harga, { target: { value: "50000" } });
  fireEvent.change(satu("pr-line-qty-0"), { target: { value: "2" } });
  expect(screen.getByTestId("pr-total-est")).toHaveTextContent("100.000");
  fireEvent.change(harga, { target: { value: "" } });
  await act(async () => { fireEvent.blur(harga); });
  expect(satu("pr-line-est-cost-0")).toHaveValue("60.900");
  await klik("pr-submit");
  expect(mockPost).toHaveBeenCalledWith("/procurement/prs", expect.objectContaining({ lines: [expect.objectContaining({ est_cost: 60900, price_source: "last_purchase" })] }));
});

test("barang yang belum pernah dibeli: total form 'Belum diketahui', bukan Rp 0", async () => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url === "/procurement/line-prices" ? [{ item_id: "i1", unit: "pak", unit_cost: 0, price_source: "unknown" }] : null } }));
  render(<PRForm />);
  await screen.findAllByTestId("pr-line-qty-0");
  await act(async () => { fireEvent.click(satu("pr-line-item-0-pilih")); });
  expect(screen.getAllByTestId("pr-line-price-unknown-0")[0]).toHaveTextContent("Belum pernah dibeli");
  expect(screen.getByTestId("pr-total-est")).toHaveTextContent("Belum diketahui");
  const { estimateTotal } = jest.requireActual("../zeroPrice");
  expect(estimateTotal([{ qty: 2, est_cost: 5000 }, { qty: 9 }])).toEqual({ text: expect.stringMatching(/^Rp\s10\.000$/), note: "belum termasuk 1 barang tanpa harga" });
});
