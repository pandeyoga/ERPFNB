/** M-100: Setujui di Owner Cockpit menampilkan ringkasan dulu; Batal tidak mengirim apa pun. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import OwnerCockpit from "../OwnerCockpit";

const mockPost = jest.fn();
const ITEM = { entity_type: "payment_request", entity_id: "p1", label: "Payment Request", title: "PAY-9", party: "PLN", amount: 80000000,
  amount_label: "Amount", current_step_label: "Owner", outlet_name: "Toko Uji", created_at: "2026-12-14T03:00:00+00:00" };
const mockGr = { entity_type: "gr_price_variance", entity_id: "g1", label: "Selisih harga barang datang", title: "GRN-1", amount: 30000, can_reject: false };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url === "/approvals/queue" ? [ITEM, mockGr] : url === "/owner/cockpit" ? { digest: {}, cash_position: {} } : {} } }),
    post: (...a) => mockPost(...a),
  },
  unwrap: (r) => r.data.data,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "o", full_name: "Owner Uji", permissions: ["*"] }, can: () => true }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>, useNavigate: () => () => {},
}), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/components/shared/CashPositionWidget", () => ({ __esModule: true, default: () => null, BankSummary: () => null }));
jest.mock("@/components/shared/DashboardPresetSelector", () => () => null);
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));

test("Setujui → ringkasan → baru dikirim sesudah dikonfirmasi", async () => {
  mockPost.mockResolvedValue({ data: { data: {} } });
  render(<><OwnerCockpit /><ConfirmDialogHost /></>);
  const tombol = await screen.findByTestId("cockpit-approve-p1");
  expect(tombol).toHaveAccessibleName("Setujui PAY-9");
  expect(screen.getByTestId("cockpit-reject-p1")).toBeInTheDocument();
  expect(screen.getByTestId("cockpit-approve-g1")).toBeInTheDocument();
  expect(screen.queryByTestId("cockpit-reject-g1")).toBeNull();          // selisih harga GR tidak punya Tolak (M-160)
  await act(async () => { fireEvent.click(tombol); });
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  for (const teks of ["Setujui Payment Request?", "PAY-9", "PLN", "80.000.000", "Toko Uji"]) expect(dialog).toHaveTextContent(teks);
  await act(async () => { fireEvent.click(screen.getByTestId("approve-confirm-dialog-cancel")); });
  expect(mockPost).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(tombol); });
  await act(async () => { fireEvent.click(await screen.findByTestId("approve-confirm-dialog-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/approvals/quick-action", expect.objectContaining({ entity_id: "p1", action: "approve" })));
});
