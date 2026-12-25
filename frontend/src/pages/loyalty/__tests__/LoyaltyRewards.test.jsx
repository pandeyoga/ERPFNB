/** Halaman Rewards member: hadiah barang juga mendapat kode, dan kode yang belum dipakai bisa dibuka lagi (Kode Saya). */
import { fireEvent, render, screen, within } from "@testing-library/react";
import axios from "axios";
import { isoDateJakarta } from "@/lib/format";
import LoyaltyRewards from "../LoyaltyRewards";

jest.mock("axios", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
jest.mock("react-router-dom", () => ({ Link: ({ children, to }) => <a href={to}>{children}</a> }), { virtual: true });
const mockAuth = { customer: { total_points: 5000 }, token: "t", refreshCustomer: () => Promise.resolve() };
jest.mock("@/contexts/LoyaltyAuthContext", () => ({ useLoyaltyAuth: () => mockAuth }));
jest.mock("@/components/loyalty/LoyaltyUserDropdown", () => ({ __esModule: true, default: () => null }));

const tumbler = { id: "rw1", name: "Tumbler", description: "500 ml", points_required: 1000, category: "merchandise", stock: null };
const redemption = { id: "r1", reward_name: "Tumbler", voucher_code: "TMB1234567", benefit_label: "Hadiah barang", status: "pending", expires_at: null };

test("tukar barang → kode tampil; sesudah ditutup kode tetap ada di Kode Saya (yang sudah diambil tidak ikut)", async () => {
  const kemarin = isoDateJakarta(new Date(Date.now() - 86400000));
  let mine = [{ ...redemption, id: "old", reward_name: "Kopi", voucher_code: "SUDAHPAKAI", status: "claimed" },
    { ...redemption, id: "late", voucher_code: "KEMARIN", expires_at: `${kemarin}T23:59:00+07:00` }];
  axios.get.mockImplementation((url) => Promise.resolve({ data: url.includes("my/redemptions") ? mine : [tumbler] }));
  const terakhir = { ...redemption, id: "last", voucher_code: "HARIINI", expires_at: `${isoDateJakarta()}T00:00:01+07:00` };
  axios.post.mockImplementation(() => { mine = [redemption, terakhir, ...mine]; return Promise.resolve({ data: redemption }); });
  render(<LoyaltyRewards />);
  fireEvent.click(await screen.findByTestId("redeem-btn-rw1"));
  expect(screen.queryByTestId("loyalty-my-codes")).toBeNull();
  fireEvent.click(await screen.findByTestId("redeem-confirm-btn"));
  expect(await screen.findByTestId("redeem-success-code")).toHaveTextContent("TMB1234567");
  fireEvent.click(screen.getByRole("button", { name: "Selesai" }));
  const codes = await screen.findByTestId("loyalty-my-codes");
  expect(within(codes).getByText("TMB1234567")).toBeInTheDocument();
  expect(within(codes).getByText(/tanpa batas waktu/)).toBeInTheDocument();
  expect(within(codes).queryByText("SUDAHPAKAI")).toBeNull();
  expect(within(codes).getByText("HARIINI")).toBeInTheDocument();                    // berlaku sampai akhir hari terakhirnya
  expect(within(codes).queryByText("KEMARIN")).toBeNull();
});
