/** Pencairan kasbon oleh keuangan (M-357): rekening wajib dipilih; yang menyetujui hanya melihat "Perlu orang lain". */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import AdvancePayouts from "../AdvancePayouts";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { toast } from "sonner";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null, errMsg: (e) => e?.response?.data?.errors?.[0]?.message || "gagal",
  fetchAll: () => Promise.resolve({ data: { data: [
    { id: "b1", name: "BCA Operasional", gl_account_id: "c1" }, { id: "b2", name: "Lama", gl_account_id: "c2", active: false },
    { id: "b3", name: "Tanpa akun" }] } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: ["finance.advance.disburse"] } }) }));
jest.mock("react-router-dom", () => ({ Navigate: () => null }), { virtual: true });   // dibawa portalGate
jest.mock("@/components/shared/SimpleSelect", () => {
  const React = require("react");
  return { __esModule: true, default: ({ value, onValueChange, options, testId }) => React.createElement("select",
    { "data-testid": testId, value, onChange: (e) => onValueChange(e.target.value) },
    options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)) };
});

const row = { id: "a1", doc_no: "EA-1", employee_name: "Budi", principal: 1500000, terms_months: 2, can_pay: true,
  approved_at: "2026-12-20T17:30:00+00:00" };          // 21 Des pukul 00:30 WIB
const refused = (error) => Promise.reject({ response: { data: { errors: [error] } } });

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockResolvedValue({ data: { data: [row, { ...row, id: "a2", doc_no: "EA-2", can_pay: false, pay_blocked: "Anda yang menyetujui kasbon ini" }] } });
});

test("rekening dipilih dulu, lalu kasbon ditandai dibayar", async () => {
  mockPost.mockResolvedValue({ data: { data: {} } });
  render(<AdvancePayouts />);
  expect((await screen.findAllByTestId("advance-pay-blocked-a2"))[0]).toHaveTextContent("Perlu orang lain");
  expect(screen.queryByTestId("advance-pay-a2")).toBeNull();
  fireEvent.click(screen.getAllByTestId("advance-pay-a1")[0]);
  const pick = await screen.findByTestId("advance-pay-account");
  await waitFor(() => expect(pick).toHaveTextContent("BCA Operasional"));
  expect(pick).not.toHaveTextContent("Lama");
  expect(pick).not.toHaveTextContent("Tanpa akun");
  fireEvent.click(screen.getByTestId("advance-pay-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Pilih rekening yang dipakai membayar"));
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(pick, { target: { value: "b1" } });
  // tanggal bayar tidak boleh sebelum tanggal persetujuan (WIB)
  const date = screen.getByTestId("advance-pay-date");
  expect(date).toHaveAttribute("min", "2026-12-21");
  fireEvent.change(date, { target: { value: "2026-12-20" } });
  fireEvent.click(screen.getByTestId("advance-pay-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenLastCalledWith(expect.stringContaining("baru disetujui")));
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(date, { target: { value: "2026-12-21" } });
  fireEvent.click(screen.getByTestId("advance-pay-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/hr/advances/a1/disburse",
    expect.objectContaining({ bank_account_id: "b1" }), expect.objectContaining({ headers: expect.anything() })));
  await waitFor(() => expect(screen.queryByTestId("advance-pay-dialog")).toBeNull());
});

test("saldo rekening kurang → alasan ditanyakan dan ikut terkirim", async () => {
  mockPost.mockImplementationOnce(() => refused({ code: "INSUFFICIENT_FUNDS", field: "low_funds_reason", message: "Saldo kurang" }))
    .mockResolvedValue({ data: { data: {} } });
  render(<><AdvancePayouts /><ConfirmDialogHost /></>);
  fireEvent.click((await screen.findAllByTestId("advance-pay-a1"))[0]);
  await waitFor(() => expect(screen.getByTestId("advance-pay-account")).toHaveTextContent("BCA Operasional"));
  fireEvent.change(screen.getByTestId("advance-pay-account"), { target: { value: "b1" } });
  fireEvent.click(screen.getByTestId("advance-pay-submit"));
  fireEvent.change(await screen.findByTestId("low-funds-dialog-input"), { target: { value: "Dana masuk sore ini" } });
  fireEvent.click(screen.getByTestId("low-funds-dialog-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenLastCalledWith("/hr/advances/a1/disburse",
    expect.objectContaining({ low_funds_reason: "Dana masuk sore ini" }), expect.anything()));
});

test("membatalkan kasbon yang belum dicairkan wajib beralasan", async () => {
  mockPost.mockResolvedValue({ data: { data: {} } });
  render(<><AdvancePayouts /><ConfirmDialogHost /></>);
  fireEvent.keyDown((await screen.findAllByTestId("advance-pay-actions-a1-more"))[0], { key: "Enter" });
  fireEvent.click((await screen.findAllByTestId("advance-cancel-a1"))[0]);
  expect(await screen.findByTestId("advance-cancel-dialog-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("advance-cancel-dialog-input"), { target: { value: "Karyawan batal" } });
  fireEvent.click(screen.getByTestId("advance-cancel-dialog-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/hr/advances/a1/cancel", { reason: "Karyawan batal" }));
});

test("sudah dicairkan: alasan saldo kurang terbaca di barisnya", async () => {
  mockGet.mockResolvedValue({ data: { data: [{ ...row, payment_date: "2026-12-22", low_funds_notes: [
    { at: "2026-12-22T03:00:00+00:00", by_name: "Manajer Uji", reason: "Setoran masuk sore ini" }] }] } });
  render(<AdvancePayouts />);
  fireEvent.click(await screen.findByTestId("advance-payouts-tab-paid"));
  expect((await screen.findAllByText(/Saldo kurang, dilanjutkan Manajer Uji: Setoran masuk sore ini/)).length).toBeGreaterThan(0);
});
