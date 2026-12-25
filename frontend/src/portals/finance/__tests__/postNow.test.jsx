/** "Simpan & Posting" hanya untuk yang boleh membuat, menyetujui, dan dikecualikan dari aturan dua orang; yang lain mengajukan. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import CashVouchers from "../CashVouchers";
import CreditNotes from "../CreditNotes";
import EBupotExport from "../EBupotExport";
import FundTransfers from "../FundTransfers";

let mockUser;
const mockSources = [{ id: "s1", doc_no: "GR-1", party: "Pemasok", total: 2583200, outstanding: 1083200, creditable: 2583200 }];
jest.mock("@/lib/api", () => ({ __esModule: true, unwrap: (r) => r.data.data, fetchAll: () => Promise.resolve({ data: { data: [] } }),
  default: { get: (url) => Promise.resolve({ data: { data: /sources/.test(url) ? mockSources : /settings|meta/.test(url) ? {}
    : /accounts/.test(url) ? [{ id: "b1", name: "BCA", type: "bank", type_label: "Bank" }, { id: "b2", name: "Kas", type: "cash", type_label: "Kas" }]
    : /ebupot/.test(url) ? [{ id: "e1", period: "2026-12", row_count: 1, total_pph: 1000, created_by: "u-9", created_by_name: "Rina" }] : [] } }) } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("react-router-dom", () => ({ Navigate: () => null, useNavigate: () => () => {}, useSearchParams: () => [new URLSearchParams(), () => {}],
  Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/SimpleSelect", () => {
  const React = require("react");
  return { __esModule: true, default: ({ value, onValueChange, options, testId }) => React.createElement("select",
    { "data-testid": testId, value, onChange: (e) => onValueChange(e.target.value) },
    options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)) };
});

const STAFF = { id: "u1", permissions: ["finance.voucher.create", "finance.refund.create", "tax.ebupot.read"] };
const ALL = { id: "u2", permissions: [...STAFF.permissions, "finance.voucher.approve_high", "finance.sod.override", "tax.ebupot.export"] };
const click = async (id) => { const el = await screen.findByTestId(id); await waitFor(() => expect(el).toBeEnabled()); await act(async () => { fireEvent.click(el); }); };

const FORMS = [["voucher", () => <CashVouchers />, "cb-voucher-new", "cb-voucher"],
  ["pemindahan dana", () => <FundTransfers />, "cb-transfer-new", "cb-transfer"],
  ["refund", () => <CreditNotes kind="sales_refund" />, "cn-sales-new", "cn-sales"]];

test.each(FORMS)("%s: staf hanya melihat satu tombol, dengan keterangan siapa yang ditunggu", async (_, view, open, tid) => {
  mockUser = STAFF;
  render(view());
  await click(open);
  expect(screen.queryByTestId(`${tid}-post`)).toBeNull();
  expect(screen.getByTestId(`${tid}-submit`)).toHaveTextContent("Ajukan untuk disetujui");
  expect(screen.getByTestId(`${tid}-submit-note`)).toHaveTextContent("disetujui orang lain");
});

test.each(FORMS)("%s: yang dikecualikan dari aturan dua orang bisa langsung memposting", async (_, view, open, tid) => {
  mockUser = ALL;
  render(view());
  await click(open);
  expect(screen.getByTestId(`${tid}-post`)).toHaveTextContent("Simpan & Posting");
  expect(screen.queryByTestId(`${tid}-submit-note`)).toBeNull();
});

test("Debit note: pilihan tagihan menyebut angkanya batas debit, bukan sisa tagihan", async () => {
  mockUser = STAFF;
  render(<CreditNotes kind="ap_debit_note" />);
  await click("cn-ap-new");
  expect(await screen.findByText(/GR-1 · Pemasok · bisa di-debit Rp\s?2\.583\.200/)).toBeInTheDocument();
});

test("e-Bupot: Unduh CSV hanya untuk yang berizin; riwayat menyebut nama", async () => {
  mockUser = STAFF;
  const { unmount } = render(<EBupotExport />);
  expect((await screen.findAllByText("Rina")).length).toBeGreaterThan(0);
  expect(screen.queryByText("u-9")).toBeNull();
  expect(screen.queryByTestId("ebupot-export-btn")).toBeNull();
  unmount();
  mockUser = ALL;
  render(<EBupotExport />);
  expect(await screen.findByTestId("ebupot-export-btn")).toBeInTheDocument();
});
