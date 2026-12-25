/** M-019 — saldo buku kurang: alasan diminta sebelum menyetujui, atau sesudah server menolak, lalu dikirim ulang. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ConfirmDialogHost } from "../confirmDialog";
import { confirmApprove } from "../approvalDecision";
import { postMoneyOut, withReason } from "../lowFunds";
import { fundsShort } from "@/portals/finance/cashBankShared";

const mockPost = jest.fn();
jest.mock("react-router-dom", () => ({ Navigate: () => null }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: null }) }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: (...a) => mockPost(...a) } }));

const KURANG = { response: { status: 409, data: { errors: [{ code: "INSUFFICIENT_FUNDS", message: "Saldo buku BCA Rp 1. Kurang Rp 2." }] } } };
const tulis = async (id, teks) => {
  await act(async () => { fireEvent.change(await screen.findByTestId(`${id}-input`), { target: { value: teks } }); });
  await act(async () => { fireEvent.click(screen.getByTestId(`${id}-confirm`)); });
};
beforeEach(() => { mockPost.mockReset(); render(<ConfirmDialogHost />); });

test("ditolak server karena saldo → alasan diminta, kiriman kedua membawanya", async () => {
  mockPost.mockRejectedValueOnce(KURANG).mockResolvedValueOnce({ data: 1 });
  let hasil;
  await act(async () => { hasil = postMoneyOut("/x", { a: 1 }); });
  expect(await screen.findByTestId("low-funds-dialog")).toHaveTextContent("Kurang Rp 2.");
  expect(screen.getByTestId("low-funds-dialog-confirm")).toBeDisabled();           // alasan wajib
  await tulis("low-funds-dialog", "Setoran sore");
  expect(await hasil).toEqual({ data: 1 });
  expect(mockPost).toHaveBeenLastCalledWith("/x", { a: 1, low_funds_reason: "Setoran sore" });
});

test("batal menulis alasan → tidak dikirim ulang; galat lain diteruskan", async () => {
  mockPost.mockRejectedValueOnce(KURANG);
  let hasil;
  await act(async () => { hasil = postMoneyOut("/x"); });
  await act(async () => { fireEvent.click(await screen.findByTestId("low-funds-dialog-cancel")); });
  expect(await hasil).toBeNull();
  expect(mockPost).toHaveBeenCalledTimes(1);
  mockPost.mockRejectedValueOnce(new Error("lain"));
  await expect(postMoneyOut("/x")).rejects.toThrow("lain");
});

test("dialog setujui: saldo kurang yang sudah diketahui → alasan ditulis di dialog yang sama", async () => {
  let ok;
  await act(async () => { ok = confirmApprove({ label: "Voucher", title: "BBK-1", amount: 5, funds: { short: true, message: "Saldo buku BCA kurang Rp 4." } }); });
  expect(await screen.findByTestId("approve-confirm-dialog")).toHaveTextContent("Saldo buku BCA kurang Rp 4.");
  await tulis("approve-confirm-dialog", "Darurat");
  expect(withReason(await ok, { note: "" })).toEqual({ note: "", low_funds_reason: "Darurat" });
  expect(withReason(true)).toEqual({});
});

test("peringatan formulir: tepat sama dengan saldo tersedia = cukup, lebih Rp 1 = kurang", () => {
  const bca = { name: "BCA", balance: 100, committed: 40 };
  expect(fundsShort(bca, 60)).toBeNull();
  expect(fundsShort(bca, 61).message).toMatch(/dikurangi Payment lain.*Rp\s40.*kurang Rp\s1\./);
  expect(fundsShort({ name: "Tanpa akun", balance: null }, 5)).toBeNull();
});
