/** M-163: penyetuju selisih (Finance Manager) membaca daftar GR; gagal memuat tidak tampil sebagai "Belum ada GR". */
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import GRList from "../GRList";

const mockGet = jest.fn();
let mockId;
let mockPerms = [];
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (r) => r?.data?.data ?? null, fetchAll: () => Promise.resolve({ data: { data: [] } }) }));
jest.mock("react-router-dom", () => ({ useParams: () => ({ id: mockId }), useNavigate: () => jest.fn(), useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "u-fm", permissions: mockPerms }, can: () => false }) }));
const SCOPE = { scopedOutlets: [], allOutlets: [], outletId: "o9", setOutletId: () => {} };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => SCOPE }));
jest.mock("@/components/shared/OutletScopePicker", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));

const GR = { id: "gr1", doc_no: "GR-1", status: "posted", match_status: "variance", created_by: "u-lain", grand_total: 200000, lines: [] };
const buka = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><GRList /></QueryClientProvider>);
beforeEach(() => { jest.clearAllMocks(); mockId = undefined; mockPerms = ["procurement.gr.match_approve"]; });

test("403 tampil sebagai kurang izin, bukan 'Belum ada GR'", async () => {
  mockGet.mockRejectedValue({ response: { status: 403 } });
  buka();
  expect(await screen.findByText(/tidak punya izin melihat daftar GR/)).toBeInTheDocument();
  expect(screen.queryByText("Belum ada GR")).toBeNull();
});

test("Finance Manager membuka GR dari notifikasi: bisa menyetujui selisih, tidak ditawari Posting GR", async () => {
  mockId = "gr1";
  mockGet.mockResolvedValue({ data: { data: [GR], meta: { total: 1, per_page: 20 } } });
  buka();
  expect((await screen.findAllByTestId("gr-approve-match-gr1"))[0]).toHaveTextContent("Setujui selisih");
  expect(screen.queryByTestId("gr-new")).toBeNull();
  // satu GR by id: tanpa konteks toko TopNav
  expect(mockGet).toHaveBeenCalledWith("/procurement/grs", { params: { page: 1, per_page: 20, gr_id: "gr1" }, scope: false });
});
