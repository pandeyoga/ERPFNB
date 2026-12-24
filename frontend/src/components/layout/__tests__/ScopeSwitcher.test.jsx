/** Pemilih Brand/Toko: toko yang belum punya brand tetap bisa dipilih (M-387). */
import { fireEvent, render, screen } from "@testing-library/react";
import ScopeSwitcher from "../ScopeSwitcher";
import { ScopeProvider, useScope } from "@/contexts/ScopeContext";

const mockRows = {
  "/master/brands": [{ id: "b1", name: "Brand Satu" }],
  "/master/outlets": [{ id: "o1", name: "Toko Satu", brand_id: "b1" }, { id: "o9", name: "Warung Baru" }],
};
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: () => Promise.resolve({ data: { data: {} } }), put: () => Promise.resolve({}) },
  fetchAll: (u) => Promise.resolve({ data: { data: mockRows[u] } }), unwrap: (r) => r?.data?.data, setRequestScope: () => {},
}));
const mockUser = { id: "x", permissions: ["*"] };
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("@/lib/queryClient", () => ({ queryClient: { removeQueries: () => {} } }));
jest.mock("@/components/shared/UnsavedChanges", () => ({ confirmDiscard: () => Promise.resolve(true) }));
jest.mock("react-router-dom", () => ({ Link: ({ children }) => <a href="/x">{children}</a> }), { virtual: true });
global.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
Element.prototype.scrollIntoView = () => {};

const Konteks = () => { const { params } = useScope(); return <output data-testid="ctx">{JSON.stringify(params)}</output>; };

test("toko tanpa brand muncul dengan penanda dan bisa dijadikan konteks kerja", async () => {
  render(<ScopeProvider><ScopeSwitcher /><Konteks /></ScopeProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Konteks kerja/ }));
  const opt = await screen.findByTestId("scope-option-outlet-o9");
  expect(opt).toHaveTextContent("Belum ada brand");
  fireEvent.click(opt);
  await screen.findByText('{"outlet_id":"o9"}');
  expect(screen.getByTestId("scope-label")).toHaveTextContent("Warung Baru");
});
