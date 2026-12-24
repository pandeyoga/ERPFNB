/** Akun member: aturan password sama dengan staf (SEC-8), halaman masuk tidak memberi petunjuk password awal (SEC-12). */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import LoyaltyLogin from "../LoyaltyLogin";
import LoyaltyProfile from "../LoyaltyProfile";
import LoyaltyRegister from "../LoyaltyRegister";

const mockRegister = jest.fn();
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  useNavigate: () => jest.fn(),
}), { virtual: true });
jest.mock("@/contexts/LoyaltyAuthContext", () => ({
  useLoyaltyAuth: () => ({
    register: mockRegister, login: jest.fn(), loginByPhone: jest.fn(), logout: jest.fn(), refreshCustomer: jest.fn(),
    customer: { full_name: "Budi Contoh", email: "budi@contoh.com", phone: "+6281234567890" },
  }),
}));
jest.mock("@/components/loyalty/LoyaltyUserDropdown", () => () => null);
jest.mock("axios", () => ({ __esModule: true, default: { post: jest.fn(), put: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

// Checkbox Radix memakai ResizeObserver (tidak ada di jsdom)
global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const STRONG = "Uji-Layar9";
const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

beforeEach(() => {
  mockRegister.mockReset().mockResolvedValue({});
  axios.post.mockReset().mockResolvedValue({ data: {} });
});

test("masuk dengan nomor HP: tidak ada petunjuk password awal", () => {
  render(<LoyaltyLogin />);
  fireEvent.mouseDown(screen.getByTestId("loyalty-login-phone-tab"), { button: 0 });
  expect(screen.getByTestId("loyalty-login-phone-password")).toBeInTheDocument();
  expect(document.body.textContent).not.toMatch(/password awal/i);
});

test("daftar: password lemah ditolak dengan syarat yang kurang, password kuat dikirim", async () => {
  render(<LoyaltyRegister />);
  type("register-full-name", "Budi Contoh");
  type("register-email", "budi@contoh.com");
  type("register-phone", "081234567890");
  fireEvent.click(screen.getByTestId("register-consent-membership"));
  type("register-password", "aaaaaaaa");
  type("register-confirm-password", "aaaaaaaa");
  expect(screen.getByTestId("register-password-strength")).toHaveTextContent("Lemah");
  fireEvent.click(screen.getByTestId("register-submit"));
  expect(await screen.findByTestId("register-error")).toHaveTextContent(/huruf besar.*angka.*karakter spesial/);
  expect(mockRegister).not.toHaveBeenCalled();

  type("register-password", STRONG);
  type("register-confirm-password", STRONG);
  fireEvent.click(screen.getByTestId("register-submit"));
  await waitFor(() => expect(mockRegister).toHaveBeenCalledTimes(1));
});

test("ganti password: aturan yang sama sebelum dikirim", async () => {
  render(<LoyaltyProfile />);
  type("password-current-input", "Lama-1234");
  type("password-new-input", "12345678");
  type("password-confirm-input", "12345678");
  fireEvent.click(screen.getByTestId("password-submit-button"));
  expect(await screen.findByTestId("password-error-alert")).toHaveTextContent(/belum memenuhi syarat/);
  expect(axios.post).not.toHaveBeenCalled();

  type("password-new-input", STRONG);
  type("password-confirm-input", STRONG);
  fireEvent.click(screen.getByTestId("password-submit-button"));
  await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
});
