/** M-289: lupa sandi & buat sandi dari tautan WhatsApp; kasir hanya melihat hasil kirimnya. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import LoyaltyPassword from "../LoyaltyPassword";
import LoyaltyPointsEntry from "@/portals/outlet/LoyaltyPointsEntry";

jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>, useNavigate: () => jest.fn(), useLocation: () => ({}),
}), { virtual: true });
jest.mock("axios", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a) },
  errMsg: (e, f) => e?.response?.data?.errors?.[0]?.message || f,
}));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/portals/outlet/OutletScopeContext", () => ({ useOutletScopeCtx: () => ({ outletId: "o-1" }) }));
global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const submit = () => fireEvent.click(screen.getByTestId("loyalty-password-submit"));

const channels = (active) => axios.get.mockResolvedValue({ data: { data: { whatsapp_active: active, password_link_active: active } } });

beforeEach(() => { channels(true); axios.post.mockReset(); mockApi.get.mockReset(); mockApi.post.mockReset(); window.location.hash = ""; });

test("lupa sandi: jawaban server ditampilkan apa adanya", async () => {
  axios.post.mockResolvedValue({ data: { data: { whatsapp_active: false, message: "Hubungi toko tempat Anda mendaftar." } } });
  render(<LoyaltyPassword />);
  type("loyalty-forgot-phone", " 081234567890 ");
  submit();
  expect(await screen.findByTestId("loyalty-forgot-answer")).toHaveTextContent("Hubungi toko");
  expect(axios.post.mock.calls[0].slice(0, 2)).toEqual(["/api/loyalty/password/forgot", { phone: "081234567890" }]);
});

test("tautan: rahasia dihapus dari alamat, sandi diperiksa dulu, tautan mati menawarkan yang baru", async () => {
  window.location.hash = "#m-1.rahasia";
  axios.post.mockRejectedValue({ response: { data: { errors: [{ message: "Tautan ini sudah dipakai" }] } } });
  render(<LoyaltyPassword />);
  expect(window.location.hash).toBe("");
  type("loyalty-new-password", "aaaaaaaa"); type("loyalty-new-password-again", "aaaaaaaa"); submit();
  expect(await screen.findByTestId("loyalty-password-error")).toHaveTextContent("huruf besar");
  type("loyalty-new-password", "Uji-Layar9"); submit();
  expect(screen.getByTestId("loyalty-password-error")).toHaveTextContent("belum sama");
  expect(axios.post).not.toHaveBeenCalled();
  type("loyalty-new-password-again", "Uji-Layar9"); submit();
  await waitFor(() => expect(screen.getByTestId("loyalty-password-error")).toHaveTextContent("sudah dipakai"));
  expect(axios.post.mock.calls[0][1]).toEqual({ link: "m-1.rahasia", new_password: "Uji-Layar9" });
  fireEvent.click(screen.getByText("Minta tautan baru"));
  expect(screen.getByTestId("loyalty-forgot-phone")).toBeInTheDocument();
});

test("kasir: tautan yang gagal terlihat dan bisa dikirim lagi", async () => {
  mockApi.get.mockResolvedValue({ data: { success: true, data: null } });
  mockApi.post.mockImplementation((url) => Promise.resolve({ data: { success: true, data: url.endsWith("password-link")
    ? { status: "sent", message: "Tautan untuk membuat sandi sudah dikirim" }
    : { customer: { id: "m-1", full_name: "Member 7890", total_points: 10 }, points_awarded: 10, was_created: true,
      password_link: { status: "failed", message: "Tautan sandi gagal dikirim. Kuota pesan WhatsApp habis." } } } }));
  render(<LoyaltyPointsEntry />);
  type("cashier-phone-input", "081234567890");
  fireEvent.click(screen.getByTestId("cashier-search-button"));
  fireEvent.click(await screen.findByTestId("cashier-consent-membership"));
  type("cashier-amount-input", "100000"); type("cashier-order-ref-input", "S-1");
  fireEvent.click(screen.getByTestId("cashier-add-points-button"));
  expect(await screen.findByTestId("cashier-password-link")).toHaveTextContent("Kuota pesan WhatsApp habis");
  fireEvent.click(screen.getByTestId("cashier-send-password-link"));
  await waitFor(() => expect(screen.getByTestId("cashier-password-link")).toHaveTextContent("sudah dikirim"));
  expect(mockApi.post).toHaveBeenLastCalledWith("/outlet/loyalty/cashier/password-link", { customer_id: "m-1" });
  expect(screen.queryByTestId("cashier-send-password-link")).toBeNull();
});

test("WhatsApp belum aktif: tidak menjanjikan kiriman, langsung menunjukkan jalan lain (S3)", async () => {
  channels(false);
  render(<LoyaltyPassword />);
  expect(screen.queryByText(/kami kirim ke WhatsApp/)).toBeNull();                 // sebelum jawabannya diketahui
  expect(await screen.findByTestId("loyalty-forgot-off")).toHaveTextContent("hubungi toko tempat Anda mendaftar");
  expect(screen.queryByText(/kami kirim ke WhatsApp|Kirim tautan ke WhatsApp/)).toBeNull();
  expect(screen.queryByTestId("loyalty-forgot-phone")).toBeNull();
});

test("WhatsApp mati saat dikirim: janji di atas jawabannya ikut hilang (S3)", async () => {
  axios.post.mockResolvedValue({ data: { data: { whatsapp_active: false, message: "Hubungi toko tempat Anda mendaftar." } } });
  render(<LoyaltyPassword />);
  expect(await screen.findByText(/kami kirim ke WhatsApp/)).toBeInTheDocument();
  type("loyalty-forgot-phone", "081234567890");
  submit();
  await screen.findByTestId("loyalty-forgot-answer");
  expect(screen.queryByText(/kami kirim ke WhatsApp/)).toBeNull();
});

test("tautan ditempel di tab yang sudah membuka halaman ini: terbaca dan hilang dari alamat (R7)", async () => {
  render(<LoyaltyPassword />);
  expect(screen.getByTestId("loyalty-forgot-phone")).toBeInTheDocument();
  act(() => { window.location.hash = "#m-1.rahasia"; window.dispatchEvent(new HashChangeEvent("hashchange")); });
  expect(await screen.findByTestId("loyalty-new-password")).toBeInTheDocument();
  expect(window.location.hash).toBe("");
});
