/** Pengajuan Saya untuk akun yang belum tertaut (M-339): semua tab menyebut siapa yang dihubungi & di mana menautkannya. */
import { fireEvent, render, screen } from "@testing-library/react";
import MyRequests from "../MyRequests";

let mockPerms = [];
let mockTab = "cuti";
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: () => Promise.resolve({ data: { data: { tertaut: false, karyawan: null, hubungi: ["Rina HR"] } } }) },
  unwrap: (r) => r.data.data,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { email: "staf@contoh.com", permissions: mockPerms } }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useSearchParams: () => [new URLSearchParams({ tab: mockTab }), () => {}],
}), { virtual: true });
jest.mock("@/portals/hr/LeaveRequests", () => ({ __esModule: true, default: () => <div>daftar cuti</div> }));
jest.mock("@/components/shared/FileDropZone", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));

test.each(["cuti", "kasbon", "slip"])("tab %s: menyebut nama HR dan letak isian Akun login", async (tab) => {
  mockTab = tab; mockPerms = [];
  render(<MyRequests />);
  const box = await screen.findByTestId("me-not-linked");
  expect(box).toHaveTextContent("Rina HR");
  expect(box).toHaveTextContent("staf@contoh.com");
  expect(box).toHaveTextContent("SDM › Karyawan › Edit › Akun login");
  expect(screen.queryByText("daftar cuti")).toBeNull();
  expect(screen.queryByTestId("me-link-employees")).toBeNull();
});

test("HR yang belum tertaut mendapat tautan ke layar Karyawan", async () => {
  mockTab = "cuti"; mockPerms = ["hr.read", "hr.employee.read"];
  render(<MyRequests />);
  expect(await screen.findByTestId("me-link-employees")).toHaveAttribute("href", "/hr/employees");
  fireEvent.click(screen.getByTestId("me-tab-cuti"));
});
