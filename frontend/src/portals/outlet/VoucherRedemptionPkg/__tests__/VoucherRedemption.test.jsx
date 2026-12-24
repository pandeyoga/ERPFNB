/** Voucher Redemption: kasir melihat apa yang harus diberikan (persen, rupiah, barang); voucher lama tanpa isi ditandai;
 * hadiah barang bisa diserahkan; baris tanpa kode memberi pesan, bukan galat. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import VoucherRedemption from "..";

const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a) },
  unwrap: (r) => r?.data?.data,
}));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
let mockOutletId = "o-1";
jest.mock("../../OutletScopeContext", () => ({ useOutletScopeCtx: () => ({ outletId: mockOutletId }) }));

const customer = { id: "c1", full_name: "Budi", phone: "0812", loyalty_tier: "bronze", total_points: 10 };
const vouchers = [
  { id: "r1", reward_name: "Tumbler", voucher_code: "TMB1234567", benefit_label: "Hadiah barang", points_used: 1000, expires_at: null },
  { id: "r2", reward_name: "Data lama", voucher_code: null, points_used: 10, expires_at: null },
];
let verify;

beforeEach(() => {
  mockOutletId = "o-1";
  toast.error.mockReset();
  mockApi.post.mockReset().mockResolvedValue({ data: { data: { success: true, message: "Voucher berhasil diklaim!", reward_name: "Tumbler", benefit_label: "Hadiah barang" } } });
  mockApi.get.mockReset().mockImplementation((url) => {
    const data = url.includes("/loyalty/lookup") ? [customer] : url.includes("/vouchers/customer/") ? vouchers
      : url.includes("/vouchers/verify/") ? verify : [];
    return Promise.resolve({ data: { data } });
  });
});

test("hadiah barang: pilih dari daftar pelanggan → lihat isinya → serahkan", async () => {
  verify = { valid: true, status: "valid", discount_type: "item", benefit_label: "Hadiah barang", reward_name: "Tumbler", expiry: null, message: "Kode valid. Serahkan ke pelanggan: Tumbler." };
  render(<VoucherRedemption />);
  fireEvent.change(screen.getByTestId("customer-search-input"), { target: { value: "budi" } });
  fireEvent.click(await screen.findByTestId("search-result-c1"));

  fireEvent.click(await screen.findByTestId("voucher-card-r2"));                       // data lama tanpa kode
  expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/Kode voucher kosong/));

  fireEvent.click(screen.getByTestId("voucher-card-r1"));
  expect(within(await screen.findByTestId("voucher-benefit")).getByText("Hadiah barang")).toBeInTheDocument();
  expect(screen.getByText("Tidak ada batas")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("proceed-to-confirm"));
  fireEvent.click(screen.getByTestId("confirm-claim-btn"));
  await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith("/outlet/vouchers/claim", { code: "TMB1234567", outlet_id: "o-1" }));
  expect(await screen.findByTestId("process-another-btn")).toBeInTheDocument();
});

test("\"Semua toko\": klaim menunggu toko dipilih", async () => {
  mockOutletId = "";
  verify = { valid: true, status: "valid", discount_type: "item", benefit_label: "Hadiah barang", reward_name: "Tumbler", expiry: null, message: "Kode valid." };
  render(<VoucherRedemption />);
  fireEvent.change(screen.getByTestId("voucher-code-input"), { target: { value: "abc" } });
  fireEvent.click(screen.getByTestId("verify-btn"));
  fireEvent.click(await screen.findByTestId("proceed-to-confirm"));
  expect(screen.getByTestId("claim-needs-outlet")).toHaveTextContent("Pilih dulu toko");
  expect(screen.getByTestId("confirm-claim-btn")).toBeDisabled();
});

test("voucher lama tanpa jenis/nilai: ditandai belum diatur, bukan voucher valid biasa", async () => {
  verify = { valid: true, status: "valid", discount_type: null, benefit_label: "Nilai potongan belum diatur", reward_name: "Lama", expiry: null, message: "Kode valid, tetapi nilai potongannya belum diatur." };
  render(<VoucherRedemption />);
  fireEvent.change(screen.getByTestId("voucher-code-input"), { target: { value: "abc" } });
  fireEvent.click(screen.getByTestId("verify-btn"));
  expect(await screen.findByText("Isi Voucher Belum Diatur")).toBeInTheDocument();
  expect(screen.queryByText("Voucher Valid")).toBeNull();
  expect(screen.getByText("Nilai potongan belum diatur")).toBeInTheDocument();
});
