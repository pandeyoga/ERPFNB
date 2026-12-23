/** Kas Kecil — transaksi menunggu: Setujui/Tolak hanya untuk pemegang izin; tolak wajib alasan dan mengirimnya ke server. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import PettyCashList from "../PettyCashList";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
let mockPerms = [];
const ROWS = [
  { id: "t1", outlet_id: "o1", txn_date: "2026-12-14", type: "replenish", amount: 500000, status: "pending_approval", description: "Isi ulang" },
  { id: "t2", outlet_id: "o1", txn_date: "2026-12-13", type: "replenish", amount: 70000, status: "rejected", rejected_reason: "Nominal salah" },
];
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url.endsWith("/balance") ? { balance: 0 } : ROWS, meta: { total: 2, per_page: 20 } } }),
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

beforeEach(() => { mockPost.mockReset().mockResolvedValue({ data: { data: {} } }); });

test("tanpa izin keputusan → status terlihat, tanpa tombol", async () => {
  mockPerms = ["outlet.petty_cash.read", "finance.payment.approve"];   // backend mensyaratkan KEDUA izin
  await buka();
  expect(screen.getAllByText("Menunggu Approval").length).toBeGreaterThan(0);
  expect(screen.queryByTestId("pc-approve-t1")).toBeNull();
});

test("tolak → alasan wajib → POST reject dengan alasan; baris yang sudah diputuskan tanpa aksi", async () => {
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
