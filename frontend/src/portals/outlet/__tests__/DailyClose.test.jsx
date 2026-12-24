/** Tutup harian: draf pesanan bisa dibereskan dari checklist (M-127/M-217); hari tanpa penjualan tidak butuh slip setoran. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import DailyClose from "../DailyClose";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockPerms = [];
jest.mock("@/lib/api", () => ({
  __esModule: true, API_BASE: "/api", unwrap: (r) => r?.data?.data ?? null, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: (p) => mockPerms.includes(p) }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Link: ({ to, children }) => <a href={to}>{children}</a>, useLocation: () => ({}), useNavigate: () => () => {} }), { virtual: true });
jest.mock("@/components/shared/FileDropZone", () => ({ __esModule: true, default: ({ onUploaded }) => (
  <button type="button" data-testid="unggah" onClick={() => onUploaded({ id: "slip1" })}>unggah</button>) }));
jest.mock("../OutletScopeContext", () => ({
  useOutletScopeCtx: () => ({ outletId: "o1", scopedOutlets: [{ id: "o1", name: "Toko 1" }], currentOutlet: { id: "o1", name: "Toko 1" } }),
}));

const DRAFTS = [{ id: "d1", doc_no: "PR-7", kind: "kdo", items_count: 3 }, { id: "d2", doc_no: "PR-8", kind: "bdo", items_count: 1 }];
let mockStatus;
const status = ({ drafts = [], required = true, slip = false } = {}) => {
  const items = [
    { key: "sales", title: "Daily Sales tervalidasi", ok: true, label: "Tervalidasi" },
    { key: "kdo_bdo", title: "Pesanan beres", ok: !drafts.length, label: "pesanan", drafts },
    { key: "deposit_slip", title: "Slip setoran", ok: slip || !required, label: "slip", required },
  ];
  return { closed: false, record: null, items, can_close: items.every((i) => i.ok) };
};
beforeEach(() => {
  mockPerms = ["outlet.kdo.create"];
  mockPost.mockReset().mockResolvedValue({ data: { data: {} } });
  mockGet.mockReset().mockImplementation((url, cfg) => Promise.resolve({ data: { data:
    url === "/outlet/daily-close/status" ? (cfg.params.deposit_slip_attachment_id ? status({ slip: true }) : mockStatus)
      : url === "/outlet/daily-orders/d1" ? { id: "d1", doc_no: "PR-7", kind: "kdo", status: "draft", lines: [{ item_name: "Beras", qty: 5, unit: "kg" }] } : [] } }));
});
const buka = async (onOrdersChanged) => { render(<DailyClose embedded date="2026-12-20" onOrdersChanged={onOrdersChanged} />); await act(async () => {}); };
const klik = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };

test("draf pesanan disebut satu per satu dan bisa diajukan dari checklist; checklist dimuat ulang", async () => {
  mockStatus = status({ drafts: DRAFTS });
  const berubah = jest.fn();
  await buka(berubah);
  expect(screen.getByTestId("dc-order-drafts")).toHaveTextContent("PR-7 · Kitchen · 3 barang");
  expect(screen.queryByTestId("dc-open-draft-d2")).toBeNull(); // bukan bagiannya → disebut siapa yang menyelesaikan
  expect(screen.getByTestId("dc-order-drafts")).toHaveTextContent("Minta staf Bar");
  await klik("dc-open-draft-d1");
  expect(screen.getByTestId("daily-order-lines")).toHaveTextContent("Beras");
  expect(screen.getByTestId("daily-order-cancel")).toBeInTheDocument();
  await klik("daily-order-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-orders/d1/submit", undefined);
  expect(berubah).toHaveBeenCalled();
});

test("hari tanpa penjualan: ditutup tanpa slip, dengan penjelasan", async () => {
  mockStatus = status({ required: false });
  await buka();
  expect(screen.getByTestId("dc-no-sales-slip")).toHaveTextContent("Tidak ada penjualan, slip setoran tidak diperlukan");
  await klik("dc-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-close/submit", expect.objectContaining({ outlet_id: "o1", deposit_slip_attachment_id: null }));
});

test("hari dengan penjualan tetap wajib slip", async () => {
  mockStatus = status();
  await buka();
  expect(screen.queryByTestId("dc-no-sales-slip")).toBeNull();
  expect(screen.getByTestId("dc-submit")).toBeDisabled();
  await klik("unggah");
  await klik("dc-submit");
  expect(mockPost).toHaveBeenCalledWith("/outlet/daily-close/submit", expect.objectContaining({ deposit_slip_attachment_id: "slip1" }));
});
