/** Menu samping: seksi yang tinggal satu halaman memakai nama halamannya (staf dapur mencari "Bahan Terbuang", M-194). */
import { render, screen } from "@testing-library/react";
import NavTree from "../NavTree";

let mockUser;
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useLocation: () => ({ pathname: "/outlet/daily-orders" }),
}), { virtual: true });

test("staf dapur melihat Daily Orders dan Bahan Terbuang di menu", () => {
  mockUser = { email: "dapur@contoh.com", permissions: ["outlet.kdo.create", "outlet.waste.create"] };
  render(<NavTree />);
  expect(screen.getByTestId("sidebar-section-daily-ops")).toHaveTextContent("Daily Orders");
  expect(screen.getByTestId("sidebar-section-inventory")).toHaveTextContent("Bahan Terbuang");
  expect(screen.getByTestId("sidebar-section-inventory")).toHaveAttribute("href", "/outlet/inventory/waste");
  expect(screen.queryByText("Outlet Inventory")).toBeNull();
});
