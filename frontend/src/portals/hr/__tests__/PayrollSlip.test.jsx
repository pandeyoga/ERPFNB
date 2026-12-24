/** M-368: slip PDF & rincian payroll memakai baris yang sama dari server; lembur terlihat; slip setelah disetujui. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import PayrollDetailDialog from "../PayrollListPkg/PayrollDetailDialog";
import { generatePayslipPDF } from "../PayrollListPkg/pdfHelper";

const mockText = [];
jest.mock("jspdf", () => ({ jsPDF: function JsPdf() {
  return { setLineWidth() {}, line() {}, setFont() {}, setFontSize() {}, save() {}, text: (t) => mockText.push(String(t).replace(/\u00a0/g, " ")) };
} }));
const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() },
  unwrap: (r) => r.data.data, unwrapError: () => "galat" }));
jest.mock("@/components/ui/dialog", () => {
  const P = ({ children }) => <div>{children}</div>;
  return { Dialog: P, DialogContent: P, DialogFooter: P, DialogHeader: P, DialogTitle: P, DialogDescription: P };
});
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const SLIP = { status: "approved", npwp: "001234567890000", total_earnings: 5_110_000, total_deductions: -50_000,
  earnings: [{ label: "Gaji Pokok", amount: 5_000_000 }, { label: "Lembur 3 jam", amount: 110_000 }],
  deductions: [{ label: "BPJS Kesehatan", amount: 50_000 }, { label: "Pengembalian PPh 21", amount: -100_000 }] };
const EMP = { employee_id: "e1", name: "Karyawan Uji", basic: 5_000_000, overtime_pay: 110_000, gross: 5_110_000,
  deductions: -50_000, advance_repayment: 0, take_home: 5_160_000 };
const cycle = (status) => ({ id: "p1", doc_no: "PAYR-1", period: "2026-12", status, employees: [EMP] });
const open = async (status) => {
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.includes("/payslip/")
    ? { period: "2026-12", employee: EMP, company_name: "PT Uji", slip: SLIP } : cycle(status) } }));
  await act(async () => { render(<PayrollDetailDialog pid="p1" open onOpenChange={() => {}} outlets={[]} />); });
};
beforeEach(() => { mockText.length = 0; mockGet.mockReset(); });

test("slip PDF mencetak lembur, pengembalian PPh 21, NPWP, dan jumlah dari server", () => {
  generatePayslipPDF({ period: "2026-12", slip: SLIP }, EMP, "PT Uji", []);
  expect(mockText).toEqual(expect.arrayContaining(["Lembur 3 jam", "Rp 110.000", "Pengembalian PPh 21", "-Rp 100.000",
    "Rp 5.110.000", "-Rp 50.000", "Rp 5.160.000", "001234567890000", "BELUM DIPOSTING: angka masih bisa berubah"]));
  mockText.length = 0;
  generatePayslipPDF({ period: "2026-12", slip: { ...SLIP, status: "posted" } }, EMP, "PT Uji", []);
  expect(mockText.join()).not.toContain("BELUM DIPOSTING");
});

test("rincian payroll: kolom Lembur & Potongan, baris dibuka → komponen sama dengan slip", async () => {
  await open("approved");
  const row = screen.getByTestId("payroll-emp-0");
  expect(row.textContent.replace(/\u00a0/g, " ")).toContain("Rp 110.000");
  expect(screen.getAllByText("Lembur").length).toBeGreaterThan(0);
  await act(async () => { fireEvent.click(row); });
  expect(screen.getAllByTestId("payroll-emp-breakdown-0")[0]).toHaveTextContent("Pengembalian PPh 21");
  await act(async () => { fireEvent.click(screen.getAllByTestId("payslip-btn-0")[0]); });
  expect(mockText).toContain("Lembur 3 jam");
});

test("payroll draft: slip belum bisa diunduh dan alasannya tertulis", async () => {
  await open("draft");
  expect(screen.queryByTestId("payslip-btn-0")).toBeNull();
  expect(screen.getByTestId("hr-payroll-detail-hint")).toHaveTextContent("setelah payroll disetujui");
});
