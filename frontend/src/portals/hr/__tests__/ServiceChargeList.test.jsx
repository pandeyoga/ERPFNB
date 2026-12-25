/** Service charge: potongan mengikuti aturan admin (M-383); posting ditanya dulu & bisa dibatalkan (M-363); HR menghitung dari
 *  hari kerja toko (M-362), keuangan yang bukan penghitungnya memutuskan (M-364). */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ServiceChargeList from "../ServiceChargeList";

const mockPost = jest.fn();
const mockConfirm = jest.fn();
const mockPrompt = jest.fn();
const mockSearch = new URLSearchParams();
const mockSetSearch = jest.fn();
const SHARE = [{ employee_id: "e1", employee_name: "Satu", days_worked: 12.5, amount: 1000 }];
const HR = ["hr.service_charge.calculate", "hr.service_charge.post"];
const FINANCE = ["finance.staff_pay.approve"];
let mockPerms = [];
let mockSheet = null;
let mockPolicy;
const ROWS = [
  { id: "s1", period: "2026-12", outlet_id: "o1", status: "approved", lb_pct: 0.02, ld_pct: 0, allocations: SHARE, calculated_by: "u-hr",
    post_warnings: ["Bulan 2026-12 belum selesai"] },
  { id: "s3", period: "2026-10", outlet_id: "o1", status: "calculated", lb_pct: 0, ld_pct: 0, allocations: SHARE, calculated_by: "u-hr", distributable: 1000 },
  { id: "s4", period: "2026-09", outlet_id: "o1", status: "calculated", lb_pct: 0, ld_pct: 0, allocations: SHARE, calculated_by: "u-fin" },
  { id: "s5", period: "2026-08", outlet_id: "o1", status: "calculated", lb_pct: 0, ld_pct: 0, allocations: [], calculated_by: "u-hr",
    approve_blocked: "Toko Satu belum punya karyawan" },
  { id: "s2", period: "2026-11", outlet_id: "o1", status: "posted", lb_pct: 0.02, ld_pct: 0, allocations: [] },
];
const mockGet = (url) => Promise.resolve({ data: { data:
  url.endsWith("/policy") ? mockPolicy
    : url === "/hr/workdays" ? mockSheet : url === "/hr/service-charges" ? ROWS : ROWS.find((r) => url.endsWith(r.id)) } });
const MockSelect = "select";   // tiruan Radix Select
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (u) => mockGet(u), post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data.data, unwrapError: (e) => e?.response?.data?.errors?.[0]?.message || "galat",
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u-fin" }, can: (p) => mockPerms.includes(p) }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [{ id: "o1", name: "Toko Satu" }] }) }));
jest.mock("react-router-dom", () => ({ useSearchParams: () => [mockSearch, mockSetSearch] }), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
jest.mock("@/components/shared/confirmDialog", () => ({
  confirmDialog: (...a) => mockConfirm(...a), promptDialog: (...a) => mockPrompt(...a),
}));
jest.mock("@/components/ui/select", () => ({
  Select: ({ value, onValueChange, children }) => <MockSelect data-testid="outlet" value={value} onChange={(e) => onValueChange(e.target.value)}><option value="" />{children}</MockSelect>,
  SelectTrigger: () => null, SelectValue: () => null, SelectContent: ({ children }) => children,
  SelectItem: ({ value, children }) => <option value={value}>{children}</option>,
}));
jest.mock("../WorkdaysDialog", () => ({ __esModule: true, default: ({ start }) => start ? <p data-testid="workdays-dialog">{JSON.stringify(start)}</p> : null }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const klik = (id) => act(async () => { fireEvent.click(screen.getAllByTestId(id)[0]); });
const GROUP_POLICY = { lb_pct: 0.02, ld_pct: 0.01, source: "group", sources: { lb_pct: "group", ld_pct: "group" } };
beforeEach(() => { mockPerms = FINANCE; mockSheet = null; mockPolicy = GROUP_POLICY; [mockPost, mockConfirm, mockPrompt].forEach((m) => m.mockReset()); mockPost.mockResolvedValue({ data: { data: {} } }); });

test("formulir hitung terisi aturan admin, menyebut asalnya, dan hanya mengirim angka yang diubah", async () => {
  mockPerms = HR;
  render(<ServiceChargeList />);
  await klik("hr-sc-calc-btn");
  fireEvent.change(screen.getByTestId("outlet"), { target: { value: "o1" } });
  await waitFor(() => expect(screen.getByTestId("hr-sc-lb")).toHaveValue("0,02"));
  expect(screen.getByTestId("hr-sc-policy-origin")).toHaveTextContent("L&B 2%, L&D 1% — dari aturan Group");
  await klik("hr-sc-calc-submit");
  expect(mockPost.mock.calls[0][1]).toMatchObject({ outlet_id: "o1", lb_pct: undefined, ld_pct: undefined });
  await klik("hr-sc-calc-btn");
  fireEvent.change(screen.getByTestId("outlet"), { target: { value: "o1" } });
  await waitFor(() => expect(screen.getByTestId("hr-sc-lb")).toHaveValue("0,02"));
  fireEvent.change(screen.getByTestId("hr-sc-lb"), { target: { value: "0.05" } });
  expect(screen.getByTestId("hr-sc-policy-origin")).toHaveTextContent("Anda mengubahnya");
  await klik("hr-sc-calc-submit");
  expect(mockPost.mock.calls[1][1]).toMatchObject({ lb_pct: 0.05, ld_pct: undefined });
});

test("potongan dari aturan yang berbeda disebut asalnya satu per satu", async () => {
  mockPerms = HR;
  mockPolicy = { ...GROUP_POLICY, source: "outlet", sources: { lb_pct: "group", ld_pct: "outlet" } };
  render(<ServiceChargeList />);
  await klik("hr-sc-calc-btn");
  fireEvent.change(screen.getByTestId("outlet"), { target: { value: "o1" } });
  await waitFor(() => expect(screen.getByTestId("hr-sc-policy-origin")).toHaveTextContent("Berlaku: L&B 2% dari aturan Group, L&D 1% dari aturan toko ini."));
});

test("posting bulan belum selesai: dua pertanyaan, baru dikirim dengan tanda sadar", async () => {
  const err = { response: { data: { errors: [{ code: "SERVICE_CHARGE_INCOMPLETE", message: "1 dari 31 hari" }] } } };
  render(<ServiceChargeList />);
  await screen.findAllByTestId("hr-sc-post-s1");
  mockConfirm.mockResolvedValueOnce(false);
  await klik("hr-sc-post-s1");
  expect(mockPost).not.toHaveBeenCalled();
  mockConfirm.mockResolvedValue(true);
  mockPost.mockRejectedValueOnce(err);
  await klik("hr-sc-post-s1");
  expect(mockConfirm.mock.calls[2][0].description).toBe("1 dari 31 hari");
  expect(mockPost).toHaveBeenLastCalledWith("/hr/service-charges/s1/post", { confirm_incomplete: true });
});

test("yang sudah diposting bisa dibatalkan dengan alasan; peringatan tampil di detail yang belum diposting", async () => {
  mockPrompt.mockResolvedValue("Sisa bulan belum ikut");
  render(<ServiceChargeList />);
  fireEvent.click((await screen.findAllByTestId("hr-sc-row-s2"))[0]);
  await screen.findByTestId("hr-sc-detail-cancel");
  await klik("hr-sc-detail-cancel");
  expect(mockPost).toHaveBeenCalledWith("/hr/service-charges/s2/cancel", { reason: "Sisa bulan belum ikut" });
  fireEvent.click((await screen.findAllByTestId("hr-sc-row-s1"))[0]);
  expect(await screen.findByTestId("hr-sc-detail-notes")).toHaveTextContent("belum selesai");
  expect(screen.queryByTestId("hr-sc-detail-cancel")).toBeNull();
});

test("HR menghitung tetapi tidak memutuskan; hari kerja yang belum diisi terlihat sebelum menghitung", async () => {
  mockPerms = HR;
  mockSheet = { status: "draft", total_days: 22, rows: [{ employee_id: "e1", employee_name: "Satu", days: 22 }, { employee_id: "e2", employee_name: "Dua", days: null }] };
  render(<ServiceChargeList />);
  await screen.findAllByTestId("hr-sc-row-s3");
  expect(screen.queryByTestId("hr-sc-approve-s3")).toBeNull();
  await klik("hr-sc-calc-btn");
  fireEvent.change(screen.getByTestId("outlet"), { target: { value: "o1" } });
  expect(await screen.findByTestId("hr-sc-workdays-state")).toHaveTextContent("belum diisi untuk Dua");
  await klik("hr-sc-workdays-open");
  expect(screen.getByTestId("workdays-dialog")).toHaveTextContent('"outletId":"o1"');
});

test("keuangan menyetujui dari baris, menolak dengan alasan, dan tidak memutus hitungannya sendiri", async () => {
  mockConfirm.mockResolvedValue(true);
  mockPrompt.mockResolvedValue("Hari kerja Satu keliru");
  render(<ServiceChargeList />);
  await screen.findAllByTestId("hr-sc-approve-s3");
  expect(screen.queryByTestId("hr-sc-calc-btn")).toBeNull();
  expect(screen.queryByTestId("hr-sc-approve-s4")).toBeNull();                    // dihitung sendiri
  expect(screen.queryByTestId("hr-sc-approve-s5")).toBeNull();                    // toko tanpa karyawan
  await klik("hr-sc-approve-s3");
  expect(mockConfirm.mock.calls[0][0].description).toContain("Toko Satu");
  expect(mockPost).toHaveBeenLastCalledWith("/hr/service-charges/s3/approve");
  fireEvent.click(screen.getAllByTestId("hr-sc-row-s3")[0]);
  await screen.findByTestId("hr-sc-detail-reject");
  await klik("hr-sc-detail-reject");
  expect(mockPost).toHaveBeenLastCalledWith("/hr/service-charges/s3/reject", { reason: "Hari kerja Satu keliru" });
  expect(mockPrompt.mock.calls[0][0].minLength).toBe(5);
});

test("klik ganda pada Setujui: satu pertanyaan, satu permintaan", async () => {
  mockConfirm.mockResolvedValue(true);
  render(<ServiceChargeList />);
  const btn = (await screen.findAllByTestId("hr-sc-approve-s3"))[0];
  await act(async () => { fireEvent.click(btn); fireEvent.click(btn, { detail: 2 }); });
  expect(mockConfirm).toHaveBeenCalledTimes(1);
  expect(mockPost.mock.calls.filter(([url]) => url.endsWith("/approve"))).toHaveLength(1);
});

test("toko tanpa karyawan: sebabnya terlihat dan tombol setujui mati", async () => {
  render(<ServiceChargeList />);
  fireEvent.click((await screen.findAllByTestId("hr-sc-row-s5"))[0]);
  expect(await screen.findByTestId("hr-sc-detail-held")).toHaveTextContent("belum punya karyawan");
  expect(screen.getByTestId("hr-sc-detail-approve")).toBeDisabled();
  expect(screen.getAllByText("Ditahan").length).toBeGreaterThan(0);
});
