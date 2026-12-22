/** IG Posts — modal Tambah & konfirmasi Hapus memakai Dialog/AlertDialog design system (role, nama aksesibel, Esc),
 * perilaku simpan/hapus sama seperti sebelumnya. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import BrandInstagramPosts from "../BrandInstagramPosts";

const mockApi = { get: jest.fn(), post: jest.fn(), delete: jest.fn(), patch: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), delete: (...a) => mockApi.delete(...a),
    patch: (...a) => mockApi.patch(...a), put: (...a) => mockApi.put(...a),
  },
}));
const mockToast = { error: jest.fn(), success: jest.fn() };
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToast.error(...a), success: (...a) => mockToast.success(...a) } }));

const brand = { id: "b1", name: "The Coffeeshop", instagram: "@coffeeshop" };
const post = { id: "p1", caption: "Kopi pagi", image_url: "https://contoh.test/a.jpg", likes: 10, comments: 2, active: true,
  is_pinned: true, posted_at: "2026-12-01T00:00:00Z" };

beforeEach(() => {
  Object.values(mockApi).forEach((f) => f.mockReset());
  Object.values(mockToast).forEach((f) => f.mockReset());
  mockApi.get.mockResolvedValue({ data: { data: [post] } });
});

test("Tambah Post → dialog berlabel; validasi wajib; Esc menutup", async () => {
  render(<BrandInstagramPosts brand={brand} />);
  await screen.findByText("Kopi pagi");
  fireEvent.click(screen.getByTestId("ig-posts-add"));
  const dlg = await screen.findByRole("dialog", { name: /Tambah Instagram Post — The Coffeeshop/ });
  expect(dlg).toHaveAttribute("data-testid", "ig-post-form-dialog");
  expect(within(dlg).getByLabelText("URL Gambar Utama *")).toBeInTheDocument();
  expect(within(dlg).getByLabelText("Caption *")).toBeInTheDocument();

  fireEvent.click(within(dlg).getByTestId("ig-post-save"));
  expect(mockToast.error).toHaveBeenCalledWith("URL gambar wajib diisi");
  expect(mockApi.post).not.toHaveBeenCalled();

  fireEvent.keyDown(dlg, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

test("simpan → POST payload sama seperti sebelumnya, dialog tertutup & daftar dimuat ulang", async () => {
  mockApi.post.mockResolvedValue({ data: {} });
  render(<BrandInstagramPosts brand={brand} />);
  await screen.findByText("Kopi pagi");
  fireEvent.click(screen.getByTestId("ig-posts-add"));
  const dlg = await screen.findByRole("dialog");
  fireEvent.change(within(dlg).getByLabelText("URL Gambar Utama *"), { target: { value: "https://contoh.test/b.jpg" } });
  fireEvent.change(within(dlg).getByLabelText("Caption *"), { target: { value: "Menu baru" } });
  fireEvent.change(within(dlg).getByLabelText("Jumlah Likes"), { target: { value: "7" } });
  await act(async () => { fireEvent.click(within(dlg).getByTestId("ig-post-save")); });
  expect(mockApi.post).toHaveBeenCalledWith("/admin/cms/brands/b1/instagram", expect.objectContaining({
    image_url: "https://contoh.test/b.jpg", thumbnail_url: "https://contoh.test/b.jpg", caption: "Menu baru",
    likes: 7, comments: 0, post_type: "photo", is_pinned: false,
  }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(mockApi.get).toHaveBeenCalledTimes(2);
});

test("hapus → alertdialog berlabel; Batal menutup tanpa DELETE; Hapus memanggil DELETE", async () => {
  mockApi.delete.mockResolvedValue({ data: {} });
  render(<BrandInstagramPosts brand={brand} />);
  await screen.findByText("Kopi pagi");
  // badge PIN: teks gelap di atas kuning di kedua tema (dulu dark:text-yellow-400 di atas bg-yellow-400)
  expect(screen.getByText("PIN").className).not.toMatch(/dark:text-yellow-400/);

  fireEvent.click(screen.getByTestId("ig-post-delete-p1"));
  let dlg = await screen.findByRole("alertdialog", { name: "Hapus Post?" });
  fireEvent.click(within(dlg).getByRole("button", { name: "Batal" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  expect(mockApi.delete).not.toHaveBeenCalled();

  fireEvent.click(screen.getByTestId("ig-post-delete-p1"));
  dlg = await screen.findByRole("alertdialog");
  await act(async () => { fireEvent.click(within(dlg).getByTestId("ig-post-delete-confirm")); });
  expect(mockApi.delete).toHaveBeenCalledWith("/admin/cms/brands/b1/instagram/p1");
  await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
});
