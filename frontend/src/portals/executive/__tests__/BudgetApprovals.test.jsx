/** Persetujuan budget: nominal = beban saja (target pendapatan tidak dijumlahkan), pengaju tampil dengan nama. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import BudgetApprovals from "../BudgetApprovals";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Link: ({ children }) => <a href="/">{children}</a>, useNavigate: () => () => {},
  useLocation: () => ({ pathname: "/", search: "" }) }), { virtual: true });
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));

test("total = beban; pendapatan disebut terpisah", async () => {
  const b = { id: "b1", name: "Budget Jan", period: "2027-01", scope: "outlet", outlet_name: "Toko Satu", submitted_by: "u-9",
    submitted_by_name: "Staf Finance", submitted_at: "2026-12-20T03:00:00Z", viewer: { can_approve: true, step_label: "GM" }, lines: [
      { coa_code: "4100", coa_name: "Penjualan", category: "REV", amount: 200000000 },
      { coa_code: "5101", coa_name: "Sewa", category: "OPEX", amount: 15000000 }] };
  mockGet.mockImplementation((_u, cfg) => Promise.resolve({ data: { success: true,
    data: { items: cfg.params.approval_status === "approved" ? [] : [b] } } }));
  render(<><BudgetApprovals /><ConfirmDialogHost /></>);
  const btn = (await screen.findAllByTestId("approve-btn-b1"))[0];
  const kartu = screen.getByTestId("budget-approval-list");
  expect(kartu.textContent).toMatch(/15\.000\.000/);
  expect(kartu.textContent).not.toMatch(/215\.000\.000/);
  expect(kartu).toHaveTextContent("Staf Finance");
  await act(async () => { fireEvent.click(btn); });
  const dlg = await screen.findByTestId("approve-confirm-dialog");
  expect(dlg.textContent).toMatch(/Total beban: Rp\s*15\.000\.000/);
});
