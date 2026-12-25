/** Insentif (M-365): HR membuat skema & menghitung; keuangan yang bukan penghitungnya menyetujui dan membukukan. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import IncentiveList from "../IncentiveList";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockConfirm = jest.fn();
let mockPerms = [];
const RUN = { id: "r1", doc_no: "INC-1", scheme_name: "Skema A", period: "2026-11", status: "approved", total_amount: 500000,
  base_sales: 10000000, calculated_by: "u-hr", allocations: [{ employee_id: "e1", employee_name: "Satu", amount: 500000 }] };
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) }, fetchAll: (...a) => mockGet(...a),
  unwrap: (r) => r.data.data, unwrapError: (e) => e?.message || "galat",
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u-fin" }, can: (p) => mockPerms.includes(p) }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("react-router-dom", () => ({ useSearchParams: () => [new URLSearchParams(), () => {}] }), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: (...a) => mockConfirm(...a), promptDialog: jest.fn() }));
jest.mock("../WorkdaysDialog", () => ({ __esModule: true, default: () => null }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const klik = (el) => act(async () => { fireEvent.click(el); });
beforeEach(() => {
  mockGet.mockReset().mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/r1") ? RUN : url === "/hr/incentive-runs" ? [RUN] : [] } }));
  mockPost.mockReset().mockResolvedValue({ data: { data: RUN } });
  mockConfirm.mockReset();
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

test("penjualan dasarnya berubah: sebabnya terlihat dan tombol posting mati", async () => {
  mockPerms = ["finance.staff_pay.approve"];
  const held = { ...RUN, approve_blocked: "Penjualan berubah sejak dihitung. Minta HR menghitung ulang dulu." };
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/r1") ? held : url === "/hr/incentive-runs" ? [RUN] : [] } }));
  render(<IncentiveList />);
  await klik((await screen.findAllByTestId("hr-inc-run-row-r1"))[0]);
  expect(await screen.findByTestId("hr-inc-detail-held")).toHaveTextContent("menghitung ulang");
  expect(screen.getByTestId("hr-inc-detail-post")).toBeDisabled();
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
