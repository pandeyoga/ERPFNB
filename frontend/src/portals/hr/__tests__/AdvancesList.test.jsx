/** Kasbon: cicilan yang tidak terpotong gaji (mis. karyawan keluar) dicatat lunas oleh HR sesudah ditanya. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import AdvancesList from "../AdvancesList";

const mockPost = jest.fn(() => Promise.resolve({ data: { data: {} } }));
const mockConfirm = jest.fn();
const mockRefetch = jest.fn();
let mockPerms = ["hr.advance.approve"];
const ROW = { id: "a1", doc_no: "ADV-1", employee_name: "Satu", status: "repaying", principal: 3000000, terms_months: 2, schedule: [
  { period: "2027-01", amount: 1700000, paid: true, due_date: "2027-01-01", note: "Dipotong sebagian di gaji terakhir. Sisa Rp 1.300.000 ditagih HR ke karyawan" },
  { period: "2027-02", amount: 1300000, paid: false, due_date: "2027-02-01" }] };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: (...a) => mockPost(...a) }, fetchAll: jest.fn(),
  unwrap: (r) => r.data.data, unwrapError: () => "galat" }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u", permissions: mockPerms } }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ allOutlets: [] }) }));
jest.mock("@/hooks/useListQuery", () => ({ usePaginatedList: () => ({ data: { data: [ROW], meta: { total: 1 } }, isLoading: false, refetch: mockRefetch }) }));
jest.mock("@tanstack/react-query", () => ({ useQuery: () => ({ data: [] }) }));
jest.mock("react-router-dom", () => ({ useSearchParams: () => [new URLSearchParams(), () => {}] }), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ actions }) => <div>{actions}</div> }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: (...a) => mockConfirm(...a), promptDialog: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const expand = () => fireEvent.click(screen.getAllByTestId("hr-adv-a1")[0]);

test("hanya cicilan yang belum lunas yang bisa dicatat; ditanya dulu, lalu daftar dimuat ulang", async () => {
  render(<AdvancesList />);
  expand();
  expect(screen.getAllByText(/ditagih HR ke karyawan/).length).toBeGreaterThan(0);
  expect(screen.queryByTestId("hr-adv-paid-a1-2027-01")).toBeNull();
  mockConfirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  const click = () => act(async () => { fireEvent.click(screen.getAllByTestId("hr-adv-paid-a1-2027-02")[0]); });
  await click();
  expect(mockPost).not.toHaveBeenCalled();
  await click();
  expect(mockConfirm.mock.calls[0][0].description).toContain("diterima tunai");
  expect(mockPost).toHaveBeenCalledWith("/hr/advances/a1/installments/2027-02/mark-paid");
  expect(mockRefetch).toHaveBeenCalled();
});

test("tanpa izin: jadwalnya terlihat, tombolnya tidak", () => {
  mockPerms = [];
  render(<AdvancesList />);
  expand();
  expect(screen.queryAllByTestId("hr-adv-paid-a1-2027-02")).toHaveLength(0);
});
