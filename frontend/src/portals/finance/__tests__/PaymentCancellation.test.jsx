/** M-467 / M-019 di halaman Payment: ajukan batal, orang kedua mengesahkan, peringatan saldo kurang sebelum menyetujui. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import PaymentDetail from "../PaymentDetail";

let mockUser;
let mockDoc;
const mockPost = jest.fn();
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useParams: () => ({ id: "p1" }), Navigate: () => null,
  Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("@/lib/unifiedNav", () => ({ canOpenPath: () => true }));
jest.mock("@/components/shared/PeriodLockBanner", () => () => null);
jest.mock("@/components/shared/PageHeader", () => ({ title, actions, children }) => <div>{title}{actions}{children}</div>);
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: () => Promise.resolve({ data: mockDoc }), post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data,
}));

const PAID = { id: "p1", doc_no: "PAY-1", status: "paid", amount: 500000, payee_type: "other", payee_text: "PLN", approval_state: {} };
const STAFF = { id: "u1", permissions: ["finance.payment.create"] };
const click = (id) => act(async () => { fireEvent.click(await screen.findByTestId(id)); });
const show = async (doc, user) => {
  mockDoc = doc; mockUser = user;
  render(<><PaymentDetail /><ConfirmDialogHost /></>);
  await screen.findByTestId("payment-detail-page");
};
beforeEach(() => { mockPost.mockReset(); mockPost.mockResolvedValue({ data: {} }); });

test("staf mengajukan pembatalan Payment yang sudah dibayar dengan alasan", async () => {
  await show(PAID, STAFF);
  expect(screen.queryByTestId("pay-cancel")).toBeNull();                 // batal langsung hanya sebelum dibayar
  await click("pay-cancellation-ask");
  expect(await screen.findByTestId("pay-cancellation-ask-dialog-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("pay-cancellation-ask-dialog-input"), { target: { value: "Transfer gagal" } });
  await click("pay-cancellation-ask-dialog-confirm");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/payments/p1/cancellation", { reason: "Transfer gagal" }));
});

const ASKED = { ...PAID, cancellation_status: "submitted", cancellation_reason: "Transfer gagal", cancellation_requested_by: "u1",
  cancellation_requested_by_name: "Rina" };

test("pengaju hanya bisa menarik; tidak ada tombol mengesahkan", async () => {
  await show({ ...ASKED, cancellation_viewer: { can_approve: false, can_reject: false } }, STAFF);
  expect(screen.getByTestId("pay-cancellation-pending")).toHaveTextContent("Menunggu orang lain");
  expect(screen.queryByTestId("pay-cancellation-approve")).toBeNull();
  expect(screen.queryByTestId("pay-cancellation-ask")).toBeNull();
  await click("pay-cancellation-withdraw");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/payments/p1/cancellation/withdraw", {}));
});

test("orang kedua mengesahkan sesudah membaca akibatnya", async () => {
  await show({ ...ASKED, cancellation_viewer: { can_approve: true, can_reject: true } }, { id: "u2", permissions: ["finance.payment.approve"] });
  await click("pay-cancellation-approve");
  const dialog = await screen.findByTestId("approve-confirm-dialog");
  expect(dialog).toHaveTextContent("Sahkan pembatalan?");
  expect(dialog).toHaveTextContent("Jurnal pembayaran dibalik");
  await click("approve-confirm-dialog-confirm");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/payments/p1/cancellation/approve", {}));
});

test("saldo kurang terlihat sebelum menyetujui dan alasannya ikut terkirim", async () => {
  await show({ ...PAID, status: "submitted", approval_state: { viewer: { can_approve: true, can_reject: true } },
    funds: { short: true, message: "Saldo buku BCA kurang Rp 5." } }, { id: "u2", permissions: [] });
  expect(screen.getByTestId("pay-low-funds")).toHaveTextContent("kurang Rp 5.");
  await click("pay-approve");
  fireEvent.change(await screen.findByTestId("approve-confirm-dialog-input"), { target: { value: "Setoran sore" } });
  await click("approve-confirm-dialog-confirm");
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/finance/payments/p1/approve", { note: "", low_funds_reason: "Setoran sore" }));
});

const APPROVED = { ...PAID, status: "approved", bank_account_id: "b1" };
const refuse = (status, code, message) => Promise.reject({ response: { status, data: { errors: [{ code, message }] } } });

test("batal menulis alasan saldo kurang: formulir Tandai dibayar tetap terbuka dengan isinya", async () => {
  await show(APPROVED, { id: "u1", permissions: ["finance.payment.mark_paid"] });
  await click("pay-markpaid");
  fireEvent.change(await screen.findByTestId("pay-payref"), { target: { value: "TRF-9" } });
  mockPost.mockImplementationOnce(() => refuse(409, "INSUFFICIENT_FUNDS", "Saldo kurang Rp 5."));
  await click("pay-paid-confirm");
  await click("low-funds-dialog-cancel");
  expect(screen.getByTestId("pay-payref")).toHaveValue("TRF-9");
});

test("keduluan orang lain: halaman dimuat ulang dan tombolnya hilang", async () => {
  await show({ ...ASKED, cancellation_viewer: { can_approve: true, can_reject: true } }, { id: "u2", permissions: ["finance.payment.approve"] });
  await click("pay-cancellation-approve");
  mockDoc = { ...PAID, status: "cancelled", cancellation_status: "approved" };
  mockPost.mockImplementationOnce(() => refuse(409, "CONFLICT", "Sudah diputus"));
  await click("approve-confirm-dialog-confirm");
  await waitFor(() => expect(screen.queryByTestId("pay-cancellation-approve")).toBeNull());
});
