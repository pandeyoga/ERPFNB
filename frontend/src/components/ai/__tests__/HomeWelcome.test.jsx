/** Beranda staf dapur/bar/floor (M-214): tombol "Pesan bahan" langsung ke formulir bagiannya, tanpa menunggu ringkasan. */
import { render, screen } from "@testing-library/react";
import HomeWelcome from "../HomeWelcome";

let mockPerms = [];
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("react-router-dom", () => ({ Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a> }), { virtual: true });
const buka = (perms, summary = { perlu_tindakan: [], setup: [] }) => { mockPerms = perms; render(<HomeWelcome summary={summary} />); };

test("staf bar: satu ketukan ke formulir pesanan bar, juga sebelum ringkasan selesai dimuat", () => {
  buka(["outlet.bdo.create"], null);
  expect(screen.getByTestId("home-order-new")).toHaveTextContent("Pesan bahan");
  expect(screen.getByTestId("home-order-new")).toHaveAttribute("href", "/outlet/daily-orders?type=bdo&new=1");
  expect(screen.getByTestId("home-order-list")).toHaveAttribute("href", "/outlet/daily-orders?type=bdo");
});

test("lebih dari satu bagian: ke daftar pesanan supaya bagiannya dipilih dulu", () => {
  buka(["outlet.kdo.create", "outlet.fdo.create"]);
  expect(screen.getByTestId("home-order-new")).toHaveAttribute("href", "/outlet/daily-orders?type=kdo");
});

test("bukan pemesan (Finance, super admin): tidak ada tombol pesan", () => {
  buka(["finance.ap.read"]);
  expect(screen.queryByTestId("home-order")).toBeNull();
  buka(["*"]);
  expect(screen.queryByTestId("home-order")).toBeNull();
});

test("staf dapur mencatat bahan terbuang dalam satu ketukan; tanpa izinnya tombolnya tidak ada (M-194)", () => {
  buka(["outlet.kdo.create", "outlet.waste.create"], null);
  expect(screen.getByTestId("home-waste-new")).toHaveTextContent("Catat bahan terbuang");
  expect(screen.getByTestId("home-waste-new")).toHaveAttribute("href", "/outlet/inventory/waste?new=1");
  document.body.innerHTML = "";
  buka(["outlet.kdo.create"]);
  expect(screen.queryByTestId("home-waste-new")).toBeNull();
});
