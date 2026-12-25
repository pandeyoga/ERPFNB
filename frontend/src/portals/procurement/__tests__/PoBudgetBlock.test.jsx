/** PO draf ditahan anggaran toko (M-082): dialog sisa budget, minta tambahan bagi yang berizin, dan kabar ke toko. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { toast } from "sonner";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import PODetail from "../PODetail";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockPerms = [];
const PO = { id: "po1", doc_no: "PO-1", status: "draft", vendor_id: "v1", outlet_id: "o1", grand_total: 1200000, order_date: "2026-12-14", lines: [], approval_chain: [] };
const VONIS = { block: true, reason: "OVER_BUDGET", bucket: "other", effective_bucket: "other", mode: "per_bucket", pr_total: 1200000, remaining: 1000000,
  shortfall: 200000, budget_id: "b1", budget: { period_key: "2026-12" } };
const ditahan = { response: { status: 422, data: { errors: [{ code: "OUTLET_BUDGET_BLOCK", message: "Pesanan ini melebihi sisa budget toko" }] } } };

jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) }, API_BASE: "", authFetch: jest.fn(),
  fetchAll: () => Promise.resolve({ data: { data: [] } }), unwrap: (r) => r.data.data,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u1" }, can: (p) => mockPerms.includes(p) }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>, useNavigate: () => () => {}, useParams: () => ({ id: "po1" }),
}), { virtual: true });
jest.mock("../priceCheck", () => ({ usePriceCheck: () => ({ checks: [], alertPct: 10 }), PriceCheckNote: () => null, priceCheckSummary: () => ({}) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));

const ajukan = async (perms, vonis = VONIS) => {
  mockPerms = ["procurement.po.create", ...perms];
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/budget-check") ? vonis
    : url.endsWith("/approval-state") ? { has_workflow: true, steps: [], executed_steps: [] } : PO } }));
  mockPost.mockImplementation((url) => (url.endsWith("/submit") ? Promise.reject(ditahan) : Promise.resolve({ data: { data: {} } })));
  render(<><PODetail /><ConfirmDialogHost /></>);
  const tombol = await screen.findByTestId("po-submit");
  await act(async () => { fireEvent.click(tombol); });
  await act(async () => { fireEvent.click(screen.getByTestId("confirm-ok")); });
};
beforeEach(() => { jest.clearAllMocks(); });

test("pemegang izin meminta tambahan langsung dari PO, terisi sebesar kekurangannya", async () => {
  await ajukan(["outlet_budget.request_increase"]);
  expect(await screen.findByTestId("block-period")).toHaveTextContent("2026-12");
  fireEvent.change(screen.getByTestId("block-input-reason"), { target: { value: "Beras untuk pesanan katering" } });
  await act(async () => { fireEvent.click(screen.getByTestId("block-btn-submit")); });
  expect(mockPost).toHaveBeenLastCalledWith("/outlet-budget/increase-requests",
    expect.objectContaining({ outlet_id: "o1", budget_id: "b1", bucket: "other", requested_amount: 200000, related_pr_id: null }));
});

test("bagian pembelian tanpa izin itu: tahu bahwa manajer toko sudah dikabari dan PO tetap draf", async () => {
  await ajukan([], { ...VONIS, excess: true });
  expect(await screen.findByTestId("block-no-permission")).toHaveTextContent(/Manajer toko sudah diberi tahu.*tetap draf/);
  expect(screen.getByRole("dialog")).toHaveTextContent("Kelebihan PO ini dari perkiraan PR-nya");
  expect(screen.queryByTestId("block-btn-submit")).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
});
