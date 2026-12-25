/** Insentif (M-365): HR membuat skema & menghitung; keuangan yang bukan penghitungnya menyetujui dan membukukan. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { toast } from "sonner";
import IncentiveList from "../IncentiveList";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
const mockConfirm = jest.fn();
const mockPrompt = jest.fn();
let mockPerms = [];
const RUN = { id: "r1", doc_no: "INC-1", scheme_name: "Skema A", period: "2026-11", status: "approved", total_amount: 500000,
  base_sales: 10000000, calculated_by: "u-hr", allocations: [{ employee_id: "e1", employee_name: "Satu", amount: 500000 }] };
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), patch: (...a) => mockPatch(...a) }, fetchAll: (...a) => mockGet(...a),
  unwrap: (r) => r.data.data, unwrapError: (e) => e?.message || "galat",
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u-fin" }, can: (p) => mockPerms.includes(p) }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("react-router-dom", () => ({ useSearchParams: () => [new URLSearchParams(), () => {}] }), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: (...a) => mockConfirm(...a), promptDialog: (...a) => mockPrompt(...a) }));
jest.mock("../WorkdaysDialog", () => ({ __esModule: true, default: () => null }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

Element.prototype.scrollIntoView = () => {};       // Radix Select di jsdom
const klik = (el) => act(async () => { fireEvent.click(el); });
beforeEach(() => {
  mockGet.mockReset().mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/r1") ? RUN : url === "/hr/incentive-runs" ? [RUN] : [] } }));
  mockPost.mockReset().mockResolvedValue({ data: { data: RUN } });
  mockConfirm.mockReset();
  toast.error.mockClear();
});

test("keuangan: tidak memuat skema & karyawan, posting dari detail ditanya dulu", async () => {
  mockPerms = ["finance.staff_pay.approve"];
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-run-row-r1"))[0]);
  expect(mockGet.mock.calls.map((c) => c[0])).not.toEqual(expect.arrayContaining(["/hr/incentive-schemes"]));
  expect(screen.queryByTestId("hr-inc-tab-schemes")).toBeNull();
  expect(screen.queryByTestId("hr-inc-calc-btn")).toBeNull();
  mockConfirm.mockResolvedValueOnce(false);
  await klik(await screen.findByTestId("hr-inc-detail-post"));
  expect(mockPost).not.toHaveBeenCalled();
  mockConfirm.mockResolvedValueOnce(true);
  await klik(screen.getByTestId("hr-inc-detail-post"));
  expect(mockPost).toHaveBeenCalledWith("/hr/incentive-runs/r1/post");
});

const seen = (over) => mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/r1") ? { ...RUN, ...over }
  : url === "/hr/incentive-runs" ? [{ ...RUN, ...over }] : url === "/hr/incentive-schemes" ? SCHEMES : [] } }));

test("bulan belum selesai: terlihat di detail, dan posting butuh konfirmasi kedua", async () => {
  mockPerms = ["finance.staff_pay.approve"];
  seen({ post_warnings: ["Des 2026 belum selesai: 24 dari 31 hari."] });
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-run-row-r1"))[0]);
  expect(await screen.findByTestId("hr-inc-detail-notes")).toHaveTextContent("24 dari 31 hari");
  const err = { response: { data: { errors: [{ code: "INCENTIVE_INCOMPLETE", message: "24 dari 31 hari" }] } } };
  mockPost.mockRejectedValueOnce(err);
  mockConfirm.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
  await klik(screen.getByTestId("hr-inc-detail-post"));
  expect(mockConfirm).toHaveBeenLastCalledWith(expect.objectContaining({ title: "Insentif belum lengkap", description: "24 dari 31 hari", confirmText: "Tetap posting" }));
  expect(mockPost).toHaveBeenCalledTimes(1);
  mockPost.mockRejectedValueOnce(err);
  mockConfirm.mockResolvedValue(true);
  await klik(screen.getByTestId("hr-inc-detail-post"));
  expect(mockPost).toHaveBeenLastCalledWith("/hr/incentive-runs/r1/post", { confirm_incomplete: true });
});

test("payroll bulan itu sudah lewat: disebut sesudah menghitung dan di dialog Setujui", async () => {
  const lewat = "Insentif tidak bisa diposting: payroll P-1 sudah diposting tanpa nilai ini.";
  mockPerms = ["hr.incentive.calculate"];
  seen({ status: "calculated", post_blocked: lewat });
  mockPost.mockResolvedValue({ data: { data: { ...RUN, post_blocked: lewat } } });
  const { unmount } = render(<IncentiveList />);
  await screen.findAllByTestId("hr-inc-run-row-r1");
  await klik(screen.getByTestId("hr-inc-calc-btn"));
  fireEvent.keyDown(screen.getByTestId("hr-inc-calc-scheme"), { key: "Enter" });
  await klik(screen.getByRole("option"));
  await klik(screen.getByTestId("hr-inc-calc-submit"));
  expect(mockConfirm).toHaveBeenLastCalledWith(expect.objectContaining({ description: lewat, cancelText: null }));
  unmount();
  mockPerms = ["finance.staff_pay.approve"];
  mockConfirm.mockResolvedValue(false);
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-approve-r1"))[0]);
  const asked = mockConfirm.mock.calls.pop()[0];
  expect(asked.title).toBe("Setujui insentif?");
  expect(asked.description).toContain(`Perhatian: ${lewat}`);
  expect(asked.description).not.toContain("ikut payroll bulan itu");
});

test("payroll sudah lewat: Posting langsung menyebut sebabnya, tanpa bertanya dulu", async () => {
  mockPerms = ["finance.staff_pay.approve"];
  seen({ post_blocked: "Payroll P-1 sudah diposting" });
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-post-r1"))[0]);
  expect(mockConfirm).toHaveBeenCalledTimes(1);
  expect(mockConfirm).toHaveBeenCalledWith(expect.objectContaining({ title: "Tidak bisa diposting", cancelText: null }));
  expect(mockPost).not.toHaveBeenCalled();
});

test("penjualan dasarnya berubah: sebabnya terlihat dan tombol posting mati", async () => {
  mockPerms = ["finance.staff_pay.approve"];
  const held = { ...RUN, approve_blocked: "Penjualan berubah sejak dihitung. Minta HR menghitung ulang dulu." };
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/r1") ? held : url === "/hr/incentive-runs" ? [RUN] : [] } }));
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-run-row-r1"))[0]);
  expect(await screen.findByTestId("hr-inc-detail-held")).toHaveTextContent("menghitung ulang");
  expect(screen.getByTestId("hr-inc-detail-post")).toBeDisabled();
  // tombol di baris daftar: dialognya menyebut sebabnya, tanpa pilihan lanjut
  await klik(screen.getAllByTestId("hr-inc-post-r1")[0]);
  expect(mockConfirm).toHaveBeenCalledTimes(1);
  expect(mockConfirm).toHaveBeenCalledWith(expect.objectContaining({ description: held.approve_blocked, cancelText: null }));
  expect(mockPost).not.toHaveBeenCalled();
});

test("yang sudah diposting bisa dibatalkan dengan alasan, hanya oleh yang berizin", async () => {
  const posted = { ...RUN, status: "posted" };
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/r1") ? posted : url === "/hr/incentive-runs" ? [posted] : [] } }));
  mockPerms = ["finance.staff_pay.approve"];
  const { unmount } = render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-run-row-r1"))[0]);
  mockPrompt.mockResolvedValueOnce(null).mockResolvedValueOnce("Penjualan keliru");
  await klik(await screen.findByTestId("hr-inc-detail-cancel"));
  expect(mockPost).not.toHaveBeenCalled();
  await klik(screen.getByTestId("hr-inc-detail-cancel"));
  expect(mockPost).toHaveBeenCalledWith("/hr/incentive-runs/r1/cancel", { reason: "Penjualan keliru" });
  expect(mockPrompt.mock.calls[0][0].minLength).toBe(5);
  unmount();
  mockPerms = ["hr.incentive.calculate"];
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-run-row-r1"))[0]);
  await screen.findByTestId("hr-inc-detail-total");
  expect(screen.queryByTestId("hr-inc-detail-cancel")).toBeNull();
});

test("HR: skema tanpa penerima ditolak di layar, dan tidak ada tombol setujui atau posting", async () => {
  mockPerms = ["hr.incentive.calculate"];
  render(<IncentiveList />);
  await screen.findAllByTestId("hr-inc-run-row-r1");
  expect(screen.queryByTestId("hr-inc-post-r1")).toBeNull();
  fireEvent.mouseDown(screen.getByTestId("hr-inc-tab-schemes"), { button: 0 });
  await klik(await screen.findByTestId("hr-inc-scheme-create"));
  fireEvent.change(screen.getByTestId("hr-inc-scheme-code"), { target: { value: "A" } });
  fireEvent.change(screen.getByTestId("hr-inc-scheme-name"), { target: { value: "Skema A" } });
  await klik(screen.getByTestId("hr-inc-scheme-submit"));
  expect(mockPost).not.toHaveBeenCalled();
});

const SCHEMES = [
  { id: "s1", code: "PCT", name: "Persen", scope_type: "global", rule_type: "pct_of_sales", rule_data: { pct: 0.025 }, employee_ids: ["e1"], active: true },
  { id: "s2", code: "LAMA", name: "Skema lama", scope_type: "global", rule_type: "pct_of_sales", rule_data: { pct: 0.01 }, employee_ids: ["e1"], active: false }];
const openSchemes = async () => {
  mockPerms = ["hr.incentive.calculate"];
  mockPatch.mockReset().mockResolvedValue({ data: { data: {} } });
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url === "/hr/incentive-schemes" ? SCHEMES
    : url === "/master/employees" ? [{ id: "e1", code: "E1", full_name: "Satu", status: "active" }] : [] } }));
  render(<IncentiveList />);
  await screen.findByTestId("hr-inc-tab-runs");
  fireEvent.mouseDown(screen.getByTestId("hr-inc-tab-schemes"), { button: 0 });
};

test("persen skema diisi sebagai persen: 2,5 berarti 2,5%", async () => {
  await openSchemes();
  await klik(await screen.findByTestId("hr-inc-scheme-create"));
  fireEvent.change(screen.getByTestId("hr-inc-scheme-code"), { target: { value: "A" } });
  fireEvent.change(screen.getByTestId("hr-inc-scheme-name"), { target: { value: "Skema A" } });
  fireEvent.change(screen.getByTestId("hr-inc-scheme-pct"), { target: { value: "2,5" } });
  await klik(screen.getByRole("checkbox"));
  await klik(screen.getByTestId("hr-inc-scheme-submit"));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ code: "A", rule_data: { pct: 0.025 }, employee_ids: ["e1"] });
});

test("persen 0, minus, atau kosong ditolak di layar dengan kalimat yang menyebut isiannya", async () => {
  await openSchemes();
  await klik((await screen.findAllByTestId("hr-inc-scheme-edit-s1"))[0]);
  for (const value of ["0", "-1", ""]) {
    fireEvent.change(screen.getByTestId("hr-inc-scheme-pct"), { target: { value } });
    await klik(screen.getByTestId("hr-inc-scheme-submit"));
    expect(toast.error).toHaveBeenLastCalledWith(expect.stringContaining("Persen dari penjualan harus lebih dari 0"));
  }
  expect(toast.error).toHaveBeenCalledTimes(3);
  expect(mockPatch).not.toHaveBeenCalled();
});

test("skema bisa diubah dan dimatikan; yang mati tidak ditawarkan saat menghitung", async () => {
  await openSchemes();
  expect((await screen.findAllByText("2,5% dari penjualan")).length).toBeGreaterThan(0);
  await klik(screen.getAllByTestId("hr-inc-scheme-edit-s1")[0]);
  expect(screen.getByTestId("hr-inc-scheme-pct")).toHaveValue("2,5");
  expect(screen.getByTestId("hr-inc-scheme-code")).toBeDisabled();
  fireEvent.change(screen.getByTestId("hr-inc-scheme-pct"), { target: { value: "3" } });
  await klik(screen.getByTestId("hr-inc-scheme-submit"));
  expect(mockPatch).toHaveBeenCalledWith("/hr/incentive-schemes/s1", { name: "Persen", rule_data: { pct: 0.03 }, employee_ids: ["e1"] });
  mockConfirm.mockResolvedValueOnce(true);
  fireEvent.keyDown(screen.getAllByTestId("hr-inc-scheme-actions-s1-more")[0], { key: "Enter" });
  await klik(await screen.findByTestId("hr-inc-scheme-toggle-s1"));
  expect(mockPatch).toHaveBeenLastCalledWith("/hr/incentive-schemes/s1", { active: false });
  fireEvent.mouseDown(screen.getByTestId("hr-inc-tab-runs"), { button: 0 });
  await klik(await screen.findByTestId("hr-inc-calc-btn"));
  fireEvent.keyDown(screen.getByTestId("hr-inc-calc-scheme"), { key: "Enter" });
  expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["Persen (PCT)"]);
});
