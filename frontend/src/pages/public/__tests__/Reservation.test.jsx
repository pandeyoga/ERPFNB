/** Halaman reservasi situs: toko yang belum tertaut ke toko operasional tidak bisa dipilih; tamu mendapat telepon/WhatsApp
 * toko itu sejak awal, bukan penolakan setelah formulir terisi. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import Reservation from "../Reservation";
import { waLink } from "@/lib/publicContact";

jest.mock("react-router-dom", () => ({ Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });

const outlets = [
  { id: "a", name: "Toko Aktif", address: "Jl Satu", phone: "0812 3456 7890", accepts_reservations: true },
  { id: "b", name: "Toko Belum", address: "Jl Dua", phone: "+62-22-250-7890", whatsapp: "0813-9876-5432", accepts_reservations: false },
  { id: "c", name: "Toko Tanpa Kontak", address: "", phone: "", accepts_reservations: false },
];
const serve = (list) => {
  global.fetch = jest.fn(() => Promise.resolve({ json: () => Promise.resolve({ success: true, data: list }) }));
};

test("toko belum tertaut: tidak bisa dipilih, tampilkan telepon & WhatsApp", async () => {
  serve(outlets);
  render(<Reservation />);
  const off = await screen.findByTestId("reservation-outlet-b");
  expect(within(off).queryByRole("button")).toBeNull();
  expect(within(off).getByText(/Belum menerima reservasi online/)).toBeInTheDocument();
  expect(within(off).getByRole("link", { name: /Telepon/ })).toHaveAttribute("href", "tel:+62222507890");
  expect(within(off).getByRole("link", { name: /WhatsApp/ }).getAttribute("href")).toMatch(/^https:\/\/wa\.me\/6281398765432\?text=/);
  expect(within(screen.getByTestId("reservation-outlet-c")).queryByRole("link")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: /Toko Aktif/ }));
  expect(screen.getByRole("button", { name: /Toko Aktif/ })).toHaveAttribute("aria-pressed", "true");
  // nomor WhatsApp toko itu sendiri, bukan nomor contoh
  expect(screen.getByRole("link", { name: /reservasi via WhatsApp/ }).getAttribute("href")).toMatch(/^https:\/\/wa\.me\/6281234567890\?text=.*Toko%20Aktif/);
});

test("tak satu pun toko menerima reservasi online → formulir tidak ditawarkan", async () => {
  serve(outlets.slice(1));
  render(<Reservation />);
  await screen.findByText(/Reservasi online belum tersedia/);
  expect(screen.queryByRole("button", { name: /Kirim Reservasi/ })).toBeNull();
  expect(screen.queryByText(/otomatis terdaftar di program/)).toBeNull();
});

test.each([[true, "Konfirmasi reservasi dikirim ke WhatsApp"], [false, "Dipakai tim toko untuk menghubungi Anda"]])(
  "janji WhatsApp di formulir mengikuti layanannya (M-258): aktif=%s", async (active, text) => {
    global.fetch = jest.fn((url) => Promise.resolve({ json: () => Promise.resolve({ success: true,
      data: url.endsWith("contact-channels") ? { whatsapp_active: active } : outlets }) }));
    render(<Reservation />);
    expect(await screen.findByText(new RegExp(text))).toBeInTheDocument();
  });

test("waLink: nomor telepon rumah tidak dijadikan WhatsApp; format nomor dinormalkan", () => {
  expect(waLink({ phone: "+62-22-250-7890" }, "x")).toBe("");
  expect(waLink({ phone: "0812 3456 7890" })).toBe("https://wa.me/6281234567890");
  expect(waLink({ whatsapp: "+62 813-9876-5432" }, "a b")).toBe("https://wa.me/6281398765432?text=a%20b");
  expect(waLink({})).toBe("");
});

test("jam, area, dan batas tamu mengikuti toko yang dipilih, tanpa memanggil API yang butuh login (R9)", async () => {
  global.fetch = jest.fn((url) => Promise.resolve({ json: () => Promise.resolve({ success: true,
    data: url.includes("reservation-settings") ? { time_slots: ["17:00", "19:30"], area_options: ["Teras"], max_pax: 3 }
      : url.endsWith("contact-channels") ? {} : outlets }) }));
  const { container } = render(<Reservation />);
  fireEvent.click(await screen.findByRole("button", { name: /Toko Aktif/ }));
  expect(await screen.findByRole("button", { name: "Teras" })).toBeInTheDocument();
  fireEvent.change(container.querySelector("input[type=date]"), { target: { value: "2099-01-10" } });
  expect(screen.getByRole("button", { name: /19:30/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /18:00/ })).toBeNull();
  for (let i = 0; i < 5; i += 1) fireEvent.click(screen.getByRole("button", { name: "+" }));
  expect(screen.getByText("3")).toBeInTheDocument();
  const urls = global.fetch.mock.calls.map(([u]) => u);
  expect(urls).toContain("/api/public/reservation-settings?outlet_id=a");
  expect(urls.some((u) => u.startsWith("/api/reservations"))).toBe(false);
});
