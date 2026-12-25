/** Rekening kas/bank: total saldo buku tidak menghitung satu akun GL dua kali; ganti akun yang sudah berjurnal diberi tahu. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import CashBankAccounts from "../CashBankAccounts";
import { cashLikeCoas } from "../cashBankShared";

const mockPatch = jest.fn();
const COAS = [
  { id: "c1110", code: "1110", name: "Bank BCA", type: "asset", parent_id: "h1100", is_postable: true },
  { id: "c1111", code: "1111", name: "Bank Mandiri", type: "asset", parent_id: "h1100", is_postable: true },
  { id: "c1130", code: "1130", name: "Bank BNI", type: "asset", parent_id: "h1100", is_postable: true },
  { id: "c1301", code: "1301", name: "Persediaan", type: "asset", parent_id: "h1300", is_postable: true },
  { id: "c4100", code: "4100", name: "Penjualan", type: "revenue", parent_id: "h4000", is_postable: true }];
const acc = (code, over) => ({ id: code, code, name: `Rekening ${code}`, type: "bank", type_label: "Bank", account_number: "1", active: true,
  gl_account_id: "c1110", gl_account_code: "1110", balance: 20000000, has_journal: true, ...over });
let mockAccounts;
jest.mock("react-router-dom", () => ({ Navigate: () => null, useNavigate: () => jest.fn(), Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: () => Promise.resolve({ data: { data: mockAccounts } }), patch: (...a) => mockPatch(...a) },
  unwrap: (r) => r?.data?.data ?? null, errMsg: (e, f) => f, fetchAll: () => Promise.resolve({ data: { data: COAS } }),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: ["finance.cash_bank.manage"] } }) }));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: [] }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/SimpleSelect", () => {
  const Native = "select";
  return { __esModule: true, default: ({ value, onValueChange, options, testId }) => (
    <Native data-testid={testId} value={value} onChange={(e) => onValueChange(e.target.value)}>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </Native>) };
});
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
const mockConfirm = jest.fn();
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: (...a) => mockConfirm(...a) }));

beforeEach(() => {
  jest.clearAllMocks();
  mockPatch.mockResolvedValue({ data: {} });
  mockAccounts = [acc("BCA-1"), acc("BCA-2"), acc("MDR", { gl_account_id: "c1111", gl_account_code: "1111", balance: 5000000, has_journal: false })];
});

test("dua rekening dengan akun GL yang sama dihitung sekali dan ditandai saldo gabungan", async () => {
  render(<CashBankAccounts />);
  await waitFor(() => expect(screen.getByTestId("cb-kpi-total")).toHaveTextContent("Rp 25.000.000"));
  expect(screen.getByTestId("cb-kpi-bank")).toHaveTextContent("Rp 25.000.000");
  expect(screen.getAllByTestId("cb-account-shared-BCA-1")[0]).toHaveTextContent("Gabungan dengan BCA-2");
  expect(screen.queryAllByTestId("cb-account-shared-MDR")).toHaveLength(0);
});

test("pilihan akun hanya kelompok kas/bank; ganti akun berjurnal minta konfirmasi dulu", async () => {
  render(<CashBankAccounts />);
  fireEvent.click((await screen.findAllByTestId("cb-account-edit-BCA-2"))[0]);
  const gl = await screen.findByTestId("cb-account-gl");
  await waitFor(() => expect(within(gl).getAllByRole("option").map((o) => o.value)).toEqual(["", "c1110", "c1111", "c1130"]));
  fireEvent.change(gl, { target: { value: "c1130" } });
  mockConfirm.mockResolvedValueOnce(false);
  fireEvent.click(screen.getByTestId("cb-account-save"));
  await waitFor(() => expect(mockConfirm).toHaveBeenCalledWith(expect.objectContaining({
    description: expect.stringMatching(/1110 sudah berjurnal dengan saldo Rp\s20\.000\.000/) })));
  expect(mockPatch).not.toHaveBeenCalled();
  mockConfirm.mockResolvedValueOnce(true);
  fireEvent.click(screen.getByTestId("cb-account-save"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/finance/cash-bank/accounts/BCA-2", expect.objectContaining({ gl_account_id: "c1130" })));
});

test("COA dengan pengkodean lain tetap menawarkan semua akun aset; akun yang sudah terpasang tidak hilang", () => {
  expect(cashLikeCoas([{ id: "a", code: "A-01", type: "asset" }, { id: "b", code: "B-01", type: "expense" }]).map((c) => c.id)).toEqual(["a"]);
  // rekening baru di kelompok 11xx (mis. 1140) ikut, piutang di induk yang sama tidak
  expect(cashLikeCoas([{ id: "k", code: "1101", type: "asset", parent_id: "p" }, { id: "e", code: "1140", name: "E-wallet", type: "asset" },
    { id: "r", code: "1120", name: "Piutang Usaha", type: "asset", parent_id: "p" }]).map((c) => c.id)).toEqual(["k", "e"]);
  expect(cashLikeCoas(COAS, "c1301").map((c) => c.id)).toEqual(["c1110", "c1111", "c1130", "c1301"]);
});

test("nama bank tampil di samping angka menurut bank, dan tidak hilang saat isian lain diubah (M-005)", async () => {
  mockAccounts = [acc("BRI-1", { bank: "BRI", bank_compare: { balance: 19000000, date: "2026-12-22", difference: 1000000 } }),
    acc("BNI-1", { bank: "BNI", bank_compare: null, gl_account_id: "c1130", gl_account_code: "1130" })];
  render(<CashBankAccounts />);
  expect((await screen.findAllByText("BRI · 1")).length).toBeGreaterThan(0);
  expect(screen.getAllByText("BNI · 1").length).toBeGreaterThan(0);
  expect(screen.getAllByText("Rp 19.000.000").length).toBeGreaterThan(0);
  expect(screen.getAllByText("Selisih Rp 1.000.000").length).toBeGreaterThan(0);
  fireEvent.click(screen.getAllByTestId("cb-account-edit-BRI-1")[0]);
  expect(await screen.findByLabelText(/^Bank/)).toHaveValue("BRI");
  fireEvent.click(screen.getByTestId("cb-account-save"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledWith("/finance/cash-bank/accounts/BRI-1", expect.objectContaining({ bank: "BRI" })));
});
