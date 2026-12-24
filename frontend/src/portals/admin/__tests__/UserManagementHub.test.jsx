/** Users & Roles (UAT M-190): centang izin yang belum disimpan tidak hilang diam-diam saat pindah tab. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import UserManagementHub from "../UserManagementHub";

let mockDirty = true;
jest.mock("react-router-dom", () => ({
  useSearchParams: () => {
    const [params, set] = require("react").useState(() => new URLSearchParams("tab=roles"));
    return [params, (next) => set(new URLSearchParams(next))];
  },
  useNavigate: () => jest.fn(), useLocation: () => ({}),
}), { virtual: true });
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1>, HubHeaderProvider: ({ children }) => children }));
jest.mock("@/lib/portalGate", () => ({ useVisibleTabs: (tabs) => tabs }));
jest.mock("../Users", () => () => <div>isi users</div>);
jest.mock("../AuditLog", () => () => <div>isi log</div>);
jest.mock("../Roles", () => function MockRoles() {
  require("@/components/shared/UnsavedChanges").useUnsavedChanges(mockDirty);
  return <div>isi roles</div>;
});

/** Ketukan sungguhan: mousedown lalu fokus — Radix Tabs memindah tab pada keduanya. */
const ketuk = async (id) => { const el = screen.getByTestId(id); await act(async () => { fireEvent.mouseDown(el, { button: 0 }); el.focus(); }); };
const buka = (dirty) => { mockDirty = dirty; render(<><UserManagementHub /><ConfirmDialogHost /></>); };

test("ada perubahan → ditanya dulu; Kembali = tetap di tab Roles, tanpa ditanya ulang", async () => {
  buka(true);
  await ketuk("user-mgmt-tab-users");
  expect(screen.getByText("isi roles")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("confirm-cancel")); await new Promise((r) => setTimeout(r, 50)); });
  expect(screen.queryByTestId("confirm-dialog")).toBeNull();
  expect(screen.getByText("isi roles")).toBeInTheDocument();
  await ketuk("user-mgmt-tab-audit-log");
  await act(async () => { fireEvent.click(screen.getByTestId("confirm-ok")); });
  await waitFor(() => expect(screen.getByText("isi log")).toBeInTheDocument());
});

test("tanpa perubahan → langsung pindah", async () => {
  buka(false);
  await ketuk("user-mgmt-tab-users");
  await waitFor(() => expect(screen.getByText("isi users")).toBeInTheDocument());
  expect(screen.queryByTestId("confirm-dialog")).toBeNull();
});
