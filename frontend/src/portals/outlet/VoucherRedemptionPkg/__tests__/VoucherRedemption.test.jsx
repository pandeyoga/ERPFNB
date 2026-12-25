/** Voucher Redemption: kasir melihat apa yang harus diberikan (persen, rupiah, barang); voucher lama tanpa isi ditandai;
 * hadiah barang bisa diserahkan; baris tanpa kode memberi pesan, bukan galat. */
import { isoDateJakarta } from "@/lib/format";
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
  { id: "r3", reward_name: "Kopi", voucher_code: "KOPI123456", points_used: 10, expires_at: `${isoDateJakarta()}T00:00:01+07:00` },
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

  expect(await screen.findByTestId("voucher-card-r3")).toHaveTextContent("Hari terakhir");      // berlaku sampai akhir hari ini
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

test("voucher perusahaan (M-277): nilainya jelas, tanpa poin/pelanggan, dan kasir diberi tahu cara mencatat penjualannya", async () => {
  verify = { valid: true, status: "valid", voucher_type: "company", discount_type: "fixed", benefit_label: "Potongan Rp50.000", reward_name: "Voucher perusahaan", expiry: null, message: "Voucher valid." };
  mockApi.post.mockResolvedValue({ data: { data: { success: true, voucher_type: "company", message: "Voucher dipakai. Potongan Rp50.000 dari tagihan pelanggan.", reward_name: "Voucher perusahaan" } } });
  render(<VoucherRedemption />);
  fireEvent.change(screen.getByTestId("voucher-code-input"), { target: { value: "promo-1" } });
  fireEvent.click(screen.getByTestId("verify-btn"));
  expect(await screen.findByTestId("voucher-benefit")).toHaveTextContent("Potongan Rp50.000");
  expect(screen.queryByText("Poin Digunakan")).toBeNull();
  fireEvent.click(screen.getByTestId("proceed-to-confirm"));
  expect(screen.getByText(/tidak bisa dipakai lagi di toko mana pun/)).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("confirm-claim-btn"));
  expect(await screen.findByTestId("company-voucher-note")).toHaveTextContent("sesudah potongan");
  expect(mockApi.post).toHaveBeenCalledWith("/outlet/vouchers/claim", { code: "PROMO-1", outlet_id: "o-1", voucher_type: "company" });
});

test("kode ada di dua jenis (M-277): kasir memilih jenisnya dulu", async () => {
  verify = { valid: false, status: "ambiguous", message: "Kode ini ada di dua jenis", reward_name: "Tumbler", choices: [
    { voucher_type: "member", reward_name: "Tumbler" }, { voucher_type: "company", reward_name: "Voucher perusahaan" }] };
  render(<VoucherRedemption />);
  fireEvent.change(screen.getByTestId("voucher-code-input"), { target: { value: "promo-1" } });
  fireEvent.click(screen.getByTestId("verify-btn"));
  expect(await screen.findByText("Pilih Jenis Voucher")).toBeInTheDocument();
  expect(screen.queryByTestId("proceed-to-confirm")).toBeNull();
  verify = { valid: true, status: "valid", voucher_type: "company", discount_type: "fixed", benefit_label: "Potongan Rp50.000", reward_name: "Voucher perusahaan" };
  fireEvent.click(screen.getByTestId("voucher-type-company"));
  expect(await screen.findByTestId("proceed-to-confirm")).toBeInTheDocument();
  expect(mockApi.get).toHaveBeenCalledWith("/outlet/vouchers/verify/PROMO-1", { params: { voucher_type: "company" } });
});

test("sisa hari terbaca, dan kode tidak dikenal tidak menulis masa berlaku atau poin (uji C R11)", async () => {
  const lusa = isoDateJakarta(new Date(Date.now() + 2 * 86400000));
  verify = { valid: true, status: "valid", voucher_type: "company", discount_type: "fixed", benefit_label: "Potongan Rp50.000", reward_name: "Voucher perusahaan", expiry: lusa, message: "Voucher valid." };
  render(<VoucherRedemption />);
  fireEvent.change(screen.getByTestId("voucher-code-input"), { target: { value: "promo-1" } });
  fireEvent.click(screen.getByTestId("verify-btn"));
  expect((await screen.findByText(/hari lagi/)).parentElement.textContent).toMatch(/\d{4} \(2 hari lagi\)$/);

  verify = { valid: false, status: "invalid", voucher_type: "member", reward_name: "", expiry: null, message: "Kode voucher 'SALAH' tidak ditemukan" };
  fireEvent.click(screen.getByTestId("back-to-lookup"));
  fireEvent.change(screen.getByTestId("voucher-code-input"), { target: { value: "salah" } });
  fireEvent.click(screen.getByTestId("verify-btn"));
  expect(await screen.findByText(/tidak ditemukan/)).toBeInTheDocument();
  expect(screen.queryByText("Berlaku Hingga")).toBeNull();
  expect(screen.queryByText("Poin Digunakan")).toBeNull();
});
