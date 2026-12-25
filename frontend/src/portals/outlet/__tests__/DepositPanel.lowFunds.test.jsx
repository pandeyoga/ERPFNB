/** M-019: mengembalikan DP melebihi saldo kas/bank → alasan ditanyakan, dikirim ulang, dan terbaca di kartu DP. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import DepositPanel from "../ReservationListPkg/DepositPanel";

const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { patch: (...a) => mockPatch(...a) } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/ui/select", () => {
  const React = require("react");
  const Pass = ({ children }) => <>{children}</>;
  return { Select: ({ value, onValueChange, children }) => React.createElement("select", { value, onChange: (e) => onValueChange(e.target.value) }, children),
    SelectTrigger: () => null, SelectValue: () => null, SelectContent: Pass, SelectItem: ({ value, children }) => <option value={value}>{children}</option> };
});

const DP = { id: "r1", customer_name: "Tamu", status: "cancelled", deposit_status: "refund_pending", deposit_amount: 100000,
  dp_payment_method: "cash", dp_journal_entry_id: "je1" };

test("alasan ditanyakan lalu dikirim bersama pengembaliannya", async () => {
  mockPatch.mockRejectedValueOnce({ response: { status: 409, data: { errors: [{ code: "INSUFFICIENT_FUNDS", message: "Saldo kurang Rp 1." }] } } })
    .mockResolvedValueOnce({ data: { data: {} } });
  render(<><DepositPanel reservation={DP} onUpdated={() => {}} /><ConfirmDialogHost /></>);
  fireEvent.click(screen.getByTestId("btn-update-dp"));
  fireEvent.change((await screen.findAllByRole("combobox"))[0], { target: { value: "refunded" } });
  await act(async () => { fireEvent.click(screen.getByTestId("btn-save-dp")); });
  fireEvent.change(await screen.findByTestId("low-funds-dialog-input"), { target: { value: "Setoran menyusul" } });
  await act(async () => { fireEvent.click(screen.getByTestId("low-funds-dialog-confirm")); });
  await waitFor(() => expect(mockPatch).toHaveBeenLastCalledWith("/reservations/r1/deposit",
    expect.objectContaining({ deposit_status: "refunded", refund_amount: 100000, low_funds_reason: "Setoran menyusul" })));
});

test("alasannya tampil di kartu DP", () => {
  render(<DepositPanel reservation={{ ...DP, deposit_status: "refunded", low_funds_notes: [{ at: "x", by_name: "Kasir Uji", reason: "Setoran menyusul" }] }} onUpdated={() => {}} />);
  expect(screen.getByTestId("dp-low-funds")).toHaveTextContent("dilanjutkan Kasir UjiSetoran menyusul");
});
