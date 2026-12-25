/** Payroll: setujui & posting selalu ditanya dulu; service charge yang tertinggal ditanya lagi (uji lapangan IJ 1 & 3). */
import { act, fireEvent, render, screen } from "@testing-library/react";
import PayrollDetailDialog from "../PayrollListPkg/PayrollDetailDialog";
import PayrollFormDialog from "../PayrollListPkg/PayrollFormDialog";
import { SalaryMasterDialog } from "../PayrollListPkg/SalaryDialogs";
import { runPayrollAction } from "../PayrollListPkg/payrollActions";

Element.prototype.scrollIntoView = () => {};      // Radix Select, tidak ada di jsdom
const mockPost = jest.fn();
const mockConfirm = jest.fn();
const mockGet = jest.fn();
const mockPut = jest.fn(() => Promise.resolve({ data: { data: {} } }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) },
  unwrap: (r) => r.data.data, unwrapError: (e) => e?.message || "galat" }));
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
beforeEach(() => { [mockPost, mockConfirm, mockGet].forEach((m) => m.mockReset()); mockPost.mockResolvedValue({ data: { data: CYCLE } });
  mockGet.mockResolvedValue({ data: { data: CYCLE } }); });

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

test("gaji bersih minus: sebabnya terlihat, setujui mati, dan Salary Master karyawan itu bisa dibuka lalu payroll dibuat ulang", async () => {
  const minus = { ...CYCLE, unposted_variable: [], negative_pay: [{ employee_id: "e2", name: "Uji 2", message: "Uji 2: minus Rp 38.710" }] };
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.startsWith("/hr/salary-master") ? { basic_salary: 5000000, bpjs_enrolled: true } : minus } }));
  await act(async () => { render(<PayrollDetailDialog pid="p1" open onOpenChange={() => {}} outlets={[]} canApprove canManage />); });
  expect(screen.getByTestId("hr-payroll-negative")).toHaveTextContent("minus Rp 38.710");
  expect(screen.getByTestId("hr-payroll-detail-approve")).toBeDisabled();
  await act(async () => { fireEvent.click(screen.getByTestId("hr-payroll-fix-e2")); });
  fireEvent.change(screen.getByTestId("sm-bpjs-start-period"), { target: { value: "2027-01" } });
  await act(async () => { fireEvent.click(screen.getByTestId("save-salary-master")); });
  expect(mockPut).toHaveBeenCalledWith("/hr/salary-master/e2", expect.objectContaining({ bpjs_start_period: "2027-01", bpjs_end_period: "" }));
  expect(screen.getByTestId("hr-payroll-cancel-reason").value).toContain("dibuat ulang");
  // tombol di baris daftar memakai data yang sama: disebut sebabnya, tidak ada yang dikirim
  expect(await runPayrollAction(minus, "approve", "Toko Satu")).toBeNull();
  expect(mockConfirm).toHaveBeenCalledTimes(1);
  expect(mockConfirm.mock.calls[0][0]).toEqual(expect.objectContaining({ description: "Uji 2: minus Rp 38.710", cancelText: null }));
  expect(mockPost).not.toHaveBeenCalled();
});

test("gaji yang berubah disebut sebelum menyetujui; penyetuju yang gajinya sendiri berubah tidak ditawari tombolnya", async () => {
  const change = { employee_id: "e2", name: "Uji 2", from: 5000000, to: 9000000, changed_by_name: "Orang HR", changed_at: "2026-12-25T03:00:00+00:00" };
  const cycle = { ...CYCLE, unposted_variable: [], pay_changes: [change], approve_blocked: "Gaji Anda sendiri berubah di payroll ini" };
  mockGet.mockResolvedValue({ data: { data: cycle } });
  await act(async () => { render(<PayrollDetailDialog pid="p1" open onOpenChange={() => {}} outlets={[]} canApprove />); });
  const text = screen.getByTestId("hr-payroll-pay-changes").textContent.replace(/\u00a0/g, " ");
  expect(text).toContain("Uji 2: Rp 5.000.000 → Rp 9.000.000, diubah Orang HR 25 Des 2026");
  expect(screen.getByTestId("hr-payroll-approve-blocked")).toHaveTextContent("Gaji Anda sendiri berubah");
  expect(screen.queryByTestId("hr-payroll-detail-approve")).toBeNull();
  expect(await runPayrollAction(cycle, "approve", "Toko Satu")).toBeNull();
  expect(mockConfirm.mock.calls[0][0]).toEqual(expect.objectContaining({ title: "Harus disetujui orang lain", cancelText: null }));
  expect(mockPost).not.toHaveBeenCalled();
  mockGet.mockResolvedValue({ data: { data: { ...cycle, approve_blocked: null } } });
  mockConfirm.mockResolvedValue(false);
  await runPayrollAction(cycle, "approve", "Toko Satu");
  expect(mockConfirm.mock.calls[1][0].description.replace(/\u00a0/g, " ")).toContain("Uji 2: Rp 5.000.000 → Rp 9.000.000");
});

test("yang hanya boleh membuat payroll: bisa membatalkan, tombol Setujui tidak tampil", async () => {
  mockGet.mockResolvedValue({ data: { data: CYCLE } });
  await act(async () => { render(<PayrollDetailDialog pid="p1" open onOpenChange={() => {}} outlets={[]} canApprove={false} canManage />); });
  expect(screen.queryByTestId("hr-payroll-detail-approve")).toBeNull();
  expect(screen.getByTestId("hr-payroll-detail-cancel")).toBeInTheDocument();
});

test("penolakan membuat payroll menetap di dialog dan mengantar ke Salary Master; hilang saat periodenya diganti", async () => {
  mockPost.mockRejectedValueOnce(new Error("Buka Salary Master-nya, lalu isi Penghasilan sebelumnya"));
  const toSalary = jest.fn();
  await act(async () => { render(<PayrollFormDialog open onOpenChange={() => {}} outlets={[]} onCreated={() => {}} onOpenSalary={toSalary} />); });
  await act(async () => { fireEvent.click(screen.getByTestId("hr-payroll-submit")); });
  expect(screen.getByTestId("hr-payroll-form-error")).toHaveTextContent("Penghasilan sebelumnya");
  fireEvent.click(screen.getByTestId("hr-payroll-form-salary"));
  expect(toSalary).toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("hr-payroll-period"), { target: { value: "2027-03" } });
  expect(screen.queryByTestId("hr-payroll-form-error")).toBeNull();
});

test("penghasilan sebelumnya hanya ditanyakan ke yang masuk sesudah Januari; pilihan bukti potong membuka angkanya", async () => {
  const year = new Date().getFullYear();
  const open = async (join_date) => {
    mockGet.mockResolvedValue({ data: { data: { basic_salary: 5000000, bpjs_enrolled: false, join_date } } });
    let view;
    await act(async () => { view = render(<SalaryMasterDialog smData={{ employee_id: "e1", employee_name: "Uji" }} outlets={[]} onClose={() => {}} onSaved={() => {}} />); });
    return view;
  };
  (await open(`${year}-01-05`)).unmount();
  expect(screen.queryByTestId("sm-prior-income")).toBeNull();
  await open(`${year}-02-10`);
  fireEvent.keyDown(screen.getByTestId("sm-prior-income-select"), { key: "Enter" });
  await act(async () => { fireEvent.keyDown(screen.getByRole("option", { name: "Ada, isi dari bukti potongnya" }), { key: "Enter" }); });
  fireEvent.change(screen.getByTestId("sm-prior-income-slip"), { target: { value: "2600A1" } });
  expect(screen.getByTestId("sm-prior-income-net")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("save-salary-master")); });
  const body = mockPut.mock.calls.at(-1)[1];
  expect(body).toEqual(expect.objectContaining({ prior_income: "slip", prior_income_slip_no: "2600A1" }));
  expect(body).not.toHaveProperty("join_date");
});
