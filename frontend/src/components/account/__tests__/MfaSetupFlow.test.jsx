/** Aktivasi 2FA: password akun wajib ikut terkirim (server menolak tanpa itu), kode tidak terkirim sebelum password diisi. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import MfaSetupFlow from "../MfaSetupFlow";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { post: (...a) => mockPost(...a) },
  unwrap: (r) => r.data.data,
  unwrapError: (e) => e.response?.data?.errors?.[0]?.message || "galat",
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ refreshMe: jest.fn() }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
// Panel kode pemulihan memuat react-router-dom v7 (subpath "exports" belum dibaca Jest 27) — bukan yang diuji di sini
jest.mock("../RecoveryCodesPanel", () => ({ __esModule: true, default: ({ codes }) => <div>{codes.join(" ")}</div> }));
// input-otp memakai API tata letak yang tidak ada di jsdom → pengganti dengan kontrak yang sama
jest.mock("../OtpCodeInput", () => ({
  __esModule: true,
  OTP_LENGTH: 6,
  default: ({ value, onChange, onComplete, testId, disabled }) => (
    <input data-testid={testId} value={value} disabled={disabled}
           onChange={(e) => { onChange(e.target.value); if (e.target.value.length === 6) onComplete(e.target.value); }} />
  ),
}));

const SETUP = { secret: "ABCD", secret_display: "ABCD", otpauth_uri: "otpauth://totp/x?secret=ABCD", issuer: "ERP", account: "a@contoh.com" };
const ok = (data) => Promise.resolve({ data: { data } });
const fail = (code, message) => Promise.reject({ response: { data: { errors: [{ code, message }] } } });
const enables = () => mockPost.mock.calls.filter(([url]) => url === "/auth/mfa/enable");
const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

async function open(onEnable) {
  mockPost.mockReset();
  mockPost.mockImplementation((url) => (url === "/auth/mfa/setup" ? ok(SETUP) : onEnable()));
  render(<MfaSetupFlow testId="mfa" />);
  fireEvent.click(screen.getByTestId("mfa-start"));
  await screen.findByTestId("mfa-password");
}

test("password + kode dikirim bersama begitu kode lengkap", async () => {
  await open(() => ok({ recovery_codes: ["AAAA-BBBB"] }));
  type("mfa-password", " rahasia uji ");
  type("mfa-code", "123456");
  await screen.findByText("AAAA-BBBB");
  expect(enables()).toEqual([["/auth/mfa/enable", { password: " rahasia uji ", code: "123456" }]]);
});

test("kode lengkap tanpa password tidak terkirim; tombol aktif setelah keduanya terisi", async () => {
  await open(() => ok({ recovery_codes: ["AAAA-BBBB"] }));
  type("mfa-code", "123456");
  expect(enables()).toHaveLength(0);
  expect(screen.getByTestId("mfa-password")).toHaveFocus();
  expect(screen.getByTestId("mfa-enable")).toBeDisabled();
  type("mfa-password", "rahasia");
  fireEvent.click(screen.getByTestId("mfa-enable"));
  await screen.findByText("AAAA-BBBB");
  expect(enables()).toHaveLength(1);
});

test("password salah → password & kode dikosongkan, QR yang sama tetap dipakai", async () => {
  await open(() => fail("INVALID_CREDENTIALS", "Password salah"));
  type("mfa-password", "salah");
  type("mfa-code", "123456");
  await waitFor(() => expect(screen.getByTestId("mfa-password")).toHaveValue(""));
  expect(screen.getByTestId("mfa-code")).toHaveValue("");
  expect(screen.getByTestId("mfa-secret")).toHaveTextContent("ABCD");
});

test("kode salah → hanya kode dikosongkan", async () => {
  await open(() => fail("MFA_INVALID_CODE", "Kode salah"));
  type("mfa-password", "benar");
  type("mfa-code", "123456");
  await waitFor(() => expect(screen.getByTestId("mfa-code")).toHaveValue(""));
  expect(screen.getByTestId("mfa-password")).toHaveValue("benar");
});
