/** Admin Overview — tile master data hanya bila route & API-nya diizinkan (DESIGN_SYSTEM §10.7: widget tidak memanggil
 * API yang pasti 403; tautan = izin route). Bank Accounts butuh izin baca khusus (routers/master.py `_READ_PERMS`). */
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import AdminHome from "../AdminHome";
import { visibleMasterTiles, MASTER_TILES } from "@/hooks/useAdminDashboard";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) } }));
let mockUser = null;
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27 → Link cukup <a> untuk tes ini
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
}), { virtual: true });

function renderHome(user) {
  mockUser = user;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AdminHome />
    </QueryClientProvider>,
  );
}
const paths = () => mockGet.mock.calls.map(([url]) => url);

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockResolvedValue({ data: { data: [], meta: { total: 3 } } });
});

test("visibleMasterTiles: bank-accounts hanya untuk pemegang izin baca khusus atau '*'", () => {
  const ents = (perms) => visibleMasterTiles(perms).map((t) => t.entity);
  expect(ents(["admin.master_data.write"])).not.toContain("bank-accounts");
  expect(ents(["finance.ap.read"])).toContain("bank-accounts");
  expect(ents(["*"])).toHaveLength(MASTER_TILES.length);
});

test("Super Admin: 10 tile (5 kolom), semua /master/* dimuat", async () => {
  renderHome({ id: "u1", full_name: "Admin Satu", permissions: ["*"] });
  expect(await screen.findByTestId("tile-bank-accounts")).toBeInTheDocument();
  await waitFor(() => expect(paths()).toContain("/master/bank-accounts"));
  expect(screen.getByTestId("admin-master-tiles").querySelector(".md\\:grid-cols-5")).not.toBeNull();
});

test("pemegang master data tanpa izin bank: tile Bank Accounts tidak tampil & tidak dimuat (tanpa 403 pasti)", async () => {
  renderHome({ id: "u2", full_name: "Data Admin", permissions: ["admin.master_data.write"] });
  expect(await screen.findByTestId("tile-items")).toBeInTheDocument();
  await waitFor(() => expect(paths()).toContain("/master/items"));
  expect(screen.queryByTestId("tile-bank-accounts")).toBeNull();
  expect(paths()).not.toContain("/master/bank-accounts");
  expect(screen.getByTestId("admin-master-tiles").querySelector(".md\\:grid-cols-3")).not.toBeNull();   // 9 tile → 3 kolom
});

test("admin audit-log saja: tanpa tile master (route /admin/master/* butuh admin.master_data) & tanpa GET /master/*", async () => {
  renderHome({ id: "u3", full_name: "Auditor", permissions: ["admin.audit_log.read"] });
  expect(await screen.findByTestId("kpi-audit-log")).toBeInTheDocument();
  await waitFor(() => expect(paths()).toContain("/admin/audit-log"));
  expect(screen.queryByTestId("admin-master-tiles")).toBeNull();
  expect(paths().some((p) => p.startsWith("/master/"))).toBe(false);
  expect(screen.queryByTestId("tile-bulk-import")).toBeNull();
});
