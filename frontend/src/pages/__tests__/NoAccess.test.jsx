/** /no-access: akun yang punya portal lain diberi tahu halamannya di luar aksesnya, bukan "belum punya portal mana pun". */
import { render, screen } from "@testing-library/react";
import NoAccess from "../NoAccess";

let mockUser;
jest.mock("react-router-dom", () => ({}), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser, logout: jest.fn() }) }));

test("punya portal toko → pesan halaman di luar akses dan jalan kembali", () => {
  mockUser = { email: "toko@contoh.test", permissions: ["outlet.daily_sales.read"] };
  render(<NoAccess />);
  expect(screen.getByTestId("no-access-reason")).toHaveTextContent("tidak punya izin untuk halaman yang baru dibuka");
  expect(screen.getByTestId("no-access-home")).toBeInTheDocument();
});

test("tanpa portal → minta akses ke administrator", () => {
  mockUser = { email: "baru@contoh.test", permissions: [] };
  render(<NoAccess />);
  expect(screen.getByTestId("no-access-reason")).toHaveTextContent("belum memiliki akses ke portal mana pun");
  expect(screen.queryByTestId("no-access-home")).toBeNull();
});
