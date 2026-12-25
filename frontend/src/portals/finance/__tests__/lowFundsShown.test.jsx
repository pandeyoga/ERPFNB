/** M-019: alasan "saldo kurang" yang diisi penyetuju terbaca di Pemindahan Dana dan Refund/Credit note, seperti di Voucher. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import CreditNotes from "../CreditNotes";
import FundTransfers from "../FundTransfers";

const mockNotes = [{ at: "2026-12-25T03:00:00+00:00", by_name: "Manajer Uji", reason: "Setoran masuk sore ini" }];
const mockDoc = { id: "d1", doc_no: "DOK-1", date: "2026-12-25", status: "posted", amount: 100000, total: 100000, lines: [],
  settlement: "refund", low_funds_notes: mockNotes };
jest.mock("@/lib/api", () => ({ __esModule: true, unwrap: (r) => r.data.data,
  default: { get: (url) => Promise.resolve({ data: { data: /settings|meta/.test(url) ? {} : [mockDoc] } }) } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: [] } }) }));
jest.mock("react-router-dom", () => ({ Navigate: () => null, useNavigate: () => () => {}, Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: () => null }));

const NOTE = /Saldo kurang, dilanjutkan Manajer Uji: Setoran masuk sore ini/;

test("Pemindahan Dana menampilkan alasannya di baris", async () => {
  render(<FundTransfers />);
  expect((await screen.findAllByText(NOTE)).length).toBeGreaterThan(0);
});

test("Refund menampilkannya di rincian baris", async () => {
  render(<CreditNotes kind="sales_refund" />);
  const open = (await screen.findAllByTestId(/-expand-d1$/))[0];
  await act(async () => { fireEvent.click(open); });
  expect(screen.getAllByText(NOTE).length).toBeGreaterThan(0);
});
