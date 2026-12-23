/** Peran yang izinnya melebihi hak pengubah hanya bisa dilihat (backend menolak dengan PRIVILEGE_ESCALATION). */
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import RolesAccess from "../RolesAccess";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r.data.data,
}));
let mockUser = null;
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27
jest.mock("@/components/shared/UnsavedChanges", () => ({
  FormActionBar: ({ children }) => <div data-testid="form-action-bar">{children}</div>,
  confirmDiscard: jest.fn(), useUnsavedChanges: jest.fn(),
}));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("../RoleDialogs", () => ({
  CompareRolesSheet: () => null, CreateRoleDialog: () => null, DuplicateRoleDialog: () => null,
}));

const CATALOG = { portals: [{ id: "finance", label: "Finance", modules: [
  { id: "finance.ap", label: "Hutang", permissions: [{ code: "finance.ap.read", label: "Lihat", kind: "read" }] }] }] };
const ROLE = { id: "r1", code: "UJI", name: "Uji", description: "", permissions: ["finance.ap.read"], user_count: 0,
  is_system: false, locked: false };

function renderRoles(permissions) {
  mockUser = { id: "u1", permissions };
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data:
    url === "/admin/permissions" ? CATALOG : url === "/admin/roles" ? [ROLE] : [] } }));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><RolesAccess /></QueryClientProvider>);
}

test("peran berisi izin yang tidak saya miliki → hanya baca, tanpa Simpan", async () => {
  renderRoles(["admin.role.manage"]);
  expect(await screen.findByTestId("role-beyond-note")).toBeInTheDocument();
  expect(screen.getByTestId("role-name")).toBeDisabled();
  expect(screen.queryByTestId("form-action-bar")).toBeNull();
});

test.each([[["admin.role.manage", "finance.ap.read"]], [["*"]]])("hak mencakup peran (%j) → bisa diubah", async (perms) => {
  renderRoles(perms);
  expect(await screen.findByTestId("role-name")).toBeEnabled();
  expect(screen.getByTestId("role-save")).toBeInTheDocument();
  expect(screen.queryByTestId("role-beyond-note")).toBeNull();
});
