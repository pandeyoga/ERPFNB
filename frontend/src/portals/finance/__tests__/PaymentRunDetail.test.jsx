/** Halaman Payment Run: keduluan orang lain → dimuat ulang dan dialognya tertutup; anggota yang dibatalkan disebutkan. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import PaymentRunDetail from "../PaymentRunDetail";

let mockRun;
const mockPost = jest.fn();
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useParams: () => ({ id: "r1" }), Navigate: () => null,
  Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u2", permissions: [] } }) }));
jest.mock("@/components/shared/PageHeader", () => ({ title, actions, children }) => <div>{title}{actions}{children}</div>);
jest.mock("@/lib/api", () => ({ __esModule: true, unwrap: (r) => r.data,
  default: { get: () => Promise.resolve({ data: mockRun }), post: (...a) => mockPost(...a) } }));

const pay = (id, amount, status) => ({ id, doc_no: `PAY-${id}`, amount, status, payee_name: "PLN" });
const RUN = { id: "r1", doc_no: "PRN-1", status: "confirmed", created_by: "u1", total_amount: 2500000,
  payments: [pay("a", 2000000, "approved"), pay("b", 500000, "approved")] };
const POSTED = { ...RUN, status: "posted", payments: [pay("a", 2000000, "paid"), pay("b", 500000, "cancelled")] };
const click = async (id) => { const el = await screen.findByTestId(id); await act(async () => { fireEvent.click(el); }); };

test("dieksekusi orang lain lebih dulu: dialog tertutup, tombol Eksekusi hilang", async () => {
  mockRun = RUN;
  render(<PaymentRunDetail />);
  await click("prn-post-btn");
  mockRun = { ...POSTED, payments: [pay("a", 2000000, "paid")] };
  mockPost.mockRejectedValueOnce({ response: { status: 409, data: { errors: [{ code: "CONFLICT", message: "PRN-1 sudah dieksekusi" }] } } });
  await click("prn-post-ok");
  await waitFor(() => expect(screen.queryByTestId("prn-post-btn")).toBeNull());
  expect(screen.queryByTestId("prn-post-dialog")).toBeNull();
  expect(screen.queryByTestId("prn-cancelled-members")).toBeNull();
});

test("satu Payment di run dibatalkan: jumlah, nilai, dan yang masih berlaku disebutkan", async () => {
  mockRun = POSTED;
  render(<PaymentRunDetail />);
  const note = await screen.findByTestId("prn-cancelled-members");
  expect(note).toHaveTextContent("1 dari 2 Payment");
  expect(note).toHaveTextContent(/500\.000.*masih berlaku.*2\.000\.000/);
});
