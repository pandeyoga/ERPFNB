/** Payroll: setujui & posting selalu ditanya dulu; service charge yang tertinggal ditanya lagi (uji lapangan IJ 1 & 3). */
import { act, fireEvent, render, screen } from "@testing-library/react";
import PayrollDetailDialog from "../PayrollListPkg/PayrollDetailDialog";
import { runPayrollAction } from "../PayrollListPkg/payrollActions";

const mockPost = jest.fn();
const mockConfirm = jest.fn();
const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data.data, unwrapError: () => "galat" }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: (...a) => mockConfirm(...a) }));
jest.mock("@/components/ui/dialog", () => {
  const P = ({ children }) => <div>{children}</div>;
  return { Dialog: P, DialogContent: P, DialogFooter: P, DialogHeader: P, DialogTitle: P, DialogDescription: P };
});
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const CYCLE = { id: "p1", doc_no: "PAYR-1", period: "2026-12", status: "draft", outlet_id: "o1", total_gross: 5_000_000,
  total_take_home: 4_500_000, employees: [{ employee_id: "e1", name: "Uji" }, { employee_id: "e2", name: "Uji 2" }],
  unposted_variable: [{ message: "Service charge Toko Satu belum diposting, jadi tidak ikut payroll ini." }] };
const PENDING = { response: { data: { errors: [{ code: "VARIABLE_PAY_NOT_POSTED", message: "Rp 95.000 tertinggal" }] } } };
beforeEach(() => { [mockPost, mockConfirm, mockGet].forEach((m) => m.mockReset()); mockPost.mockResolvedValue({ data: { data: CYCLE } }); });

test("batal di pertanyaan pertama → tidak ada yang dikirim; isinya toko, periode, jumlah orang, nominal", async () => {
  mockConfirm.mockResolvedValue(false);
  expect(await runPayrollAction(CYCLE, "post", "Toko Satu")).toBeNull();
  expect(mockPost).not.toHaveBeenCalled();
  const text = mockConfirm.mock.calls[0][0].description.replace(/\u00a0/g, " ");
  ["Toko: Toko Satu", "Periode: Desember 2026", "Karyawan: 2 orang", "Rp 5.000.000", "Rp 4.500.000", "tidak bisa dibatalkan"]
    .forEach((t) => expect(text).toContain(t));
});

test("server menolak karena service charge tertinggal → ditanya lagi, baru dikirim dengan tanda sadar", async () => {
  mockConfirm.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
  mockPost.mockRejectedValueOnce(PENDING);
  expect(await runPayrollAction(CYCLE, "approve", "Toko Satu")).toBeNull();
  expect(mockConfirm.mock.calls[1][0].description).toBe("Rp 95.000 tertinggal");
  expect(mockPost).toHaveBeenCalledTimes(1);
  mockConfirm.mockResolvedValue(true);
  mockPost.mockRejectedValueOnce(PENDING);
  expect(await runPayrollAction(CYCLE, "approve", "Toko Satu")).toEqual(CYCLE);
  expect(mockPost).toHaveBeenLastCalledWith("/hr/payroll/p1/approve", { confirm_unposted_variable: true });
});

test("dialog detail menampilkan nilai yang tertinggal dan memakai pertanyaan yang sama", async () => {
  mockGet.mockResolvedValue({ data: { data: CYCLE } });
  mockConfirm.mockResolvedValue(false);
  await act(async () => { render(<PayrollDetailDialog pid="p1" open onOpenChange={() => {}} outlets={[{ id: "o1", name: "Toko Satu" }]} canApprove />); });
  expect(screen.getByTestId("hr-payroll-unposted")).toHaveTextContent("Service charge Toko Satu belum diposting");
  await act(async () => { fireEvent.click(screen.getByTestId("hr-payroll-detail-approve")); });
  expect(mockConfirm.mock.calls[0][0].title).toBe("Setujui payroll ini?");
  expect(mockPost).not.toHaveBeenCalled();
});

test("yang hanya boleh membuat payroll: bisa membatalkan, tombol Setujui tidak tampil", async () => {
  mockGet.mockResolvedValue({ data: { data: CYCLE } });
  await act(async () => { render(<PayrollDetailDialog pid="p1" open onOpenChange={() => {}} outlets={[]} canApprove={false} canManage />); });
  expect(screen.queryByTestId("hr-payroll-detail-approve")).toBeNull();
  expect(screen.getByTestId("hr-payroll-detail-cancel")).toBeInTheDocument();
});
