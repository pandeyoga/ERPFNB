/** Budget Allocation (UAT M-230): nominal bertitik ribuan, ringkasan perubahan sebelum simpan, hanya toko yang berubah dikirim. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { toast } from "sonner";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import OutletBudgetAllocation from "../OutletBudgetAllocation";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockToko = [{ id: "o1", code: "T1", name: "Toko Satu", brand_id: "b1" }, { id: "o2", code: "T2", name: "Toko Dua", brand_id: "b1" }];
const mockScope = { contextOutlets: mockToko, loaded: true };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) } }));
jest.mock("@/contexts/ScopeContext", () => ({ useScope: () => mockScope }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("@/components/shared/NoOutletsState", () => () => null);
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useLocation: () => ({}) }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn(), warning: jest.fn() } }));

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockImplementation(async (url) => ({ data: { data: url.includes("increase-requests") ? { total: 0 }
    : { items: [{ id: "b-1", outlet_id: "o1", budget_mode: "per_bucket", kdo_budget: 11000000, fdo_budget: 0, bdo_budget: 2000000, combined_budget: 0 }] } } }));
  mockPost.mockResolvedValue({ data: { data: {} } });
});

const buka = async () => {
  render(<><OutletBudgetAllocation /><ConfirmDialogHost /></>);
  await screen.findAllByTestId("cell-T1-kdo");
};
const sel = (id) => screen.getAllByTestId(id)[0];
const simpan = () => act(async () => { fireEvent.click(screen.getByTestId("btn-save")); });

test("nominal tampil 11.000.000; salah nol terlihat di ringkasan dan bisa dibatalkan", async () => {
  await buka();
  expect(sel("cell-T1-kdo")).toHaveValue("11.000.000");
  expect(sel("cell-T1-fdo")).toHaveValue("");
  fireEvent.change(sel("cell-T1-kdo"), { target: { value: "110000000" } });
  await simpan();
  const isi = screen.getByTestId("confirm-dialog-desc").textContent.replace(/\u00a0/g, " ");
  expect(isi).toMatch(/Toko Satu\n• KDO Rp ?11\.000\.000 → Rp ?110\.000\.000 — naik 10 kali lipat, periksa jumlah nolnya/);
  expect(isi).not.toContain("Toko Dua");
  await act(async () => { fireEvent.click(screen.getByTestId("budget-changes-cancel")); });
  expect(mockPost).not.toHaveBeenCalled();
});

test("disetujui → hanya toko yang berubah yang dikirim, sebagai angka", async () => {
  await buka();
  fireEvent.change(sel("cell-T1-bdo"), { target: { value: "3500000" } });
  await simpan();
  await act(async () => { fireEvent.click(screen.getByTestId("budget-changes-confirm")); });
  const [url, body] = mockPost.mock.calls[0];
  expect(url).toBe("/outlet-budget/budgets/bulk");
  expect(body.items).toEqual([{ outlet_id: "o1", brand_id: "b1", budget_mode: "per_bucket",
    kdo_budget: 11000000, fdo_budget: 0, bdo_budget: 3500000, combined_budget: 0 }]);
});

test("tidak ada yang berubah atau minus → tidak dikirim, sebabnya disebut", async () => {
  await buka();
  await simpan();
  expect(toast.info).toHaveBeenCalledWith("Belum ada budget yang berubah.");
  fireEvent.change(sel("cell-T2-kdo"), { target: { value: "-5000" } });
  await simpan();
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Budget Toko Dua tidak boleh minus"));
  expect(mockPost).not.toHaveBeenCalled();
});

test("kolom Lain menambah total toko dan hanya dikirim bila diisi", async () => {
  await buka();
  fireEvent.change(sel("cell-T1-other"), { target: { value: "4000000" } });
  await simpan();
  expect(screen.getByTestId("confirm-dialog-desc").textContent.replace(/\u00a0/g, " ")).toMatch(/• Lain Rp ?0 → Rp ?4\.000\.000/);
  await act(async () => { fireEvent.click(screen.getByTestId("budget-changes-confirm")); });
  expect(mockPost.mock.calls[0][1].items[0]).toMatchObject({ kdo_budget: 11000000, bdo_budget: 2000000, other_budget: 4000000 });
});
