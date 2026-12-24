/** Pusat Persetujuan — baris selalu bisa diputuskan; tautan ke dokumen hanya bila halamannya memang bisa dibuka. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import MyApprovals from "../MyApprovals";

const mockPost = jest.fn();
let mockPerms = [];
const ITEM = {
  entity_type: "urgent_purchase", entity_id: "u1", label: "Urgent Purchase", title: "Gas 3 kg · Warung Bu Sri", status: "submitted",
  amount: 120000, link: "/outlet/urgent-purchase", outlet_name: "Toko Kemang", created_at: "2026-12-14T03:00:00+00:00",
};
// isi yang dilihat penyetuju: struk + akun GL dari kategori barang (M-242, M-247)
const DOKUMEN = {
  id: "u1", doc_no: "UP-1", status: "submitted", total: 120000, receipt_url: "/api/uploads/11111111-1111-1111-1111-111111111111",
  items: [{ name: "Gas 3 kg", qty: 1, total: 120000, account: { id: "a1", code: "6101", name: "Beban Gas" } }],
};
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url.startsWith("/outlet/urgent-purchases/") ? DOKUMEN : url.endsWith("/queue") ? [ITEM] : url.endsWith("/counts") ? { by_entity: { urgent_purchase: 1 } } : [] } }),
    post: (...a) => mockPost(...a),
  },
  API_BASE: "/api",
  fetchAll: () => Promise.resolve({ data: { data: [{ id: "a1", code: "6101", name: "Beban Gas", is_postable: true, active: true }] } }),
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: mockPerms }, can: (p) => mockPerms.includes(p) }) }));
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27 → Link cukup <a>
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useSearchParams: () => [new URLSearchParams(), () => {}],
}), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const buka = async () => {
  render(<MyApprovals />);
  return screen.findByTestId("queue-row-u1");
};
beforeEach(() => { mockPost.mockReset().mockResolvedValue({ data: { data: {} } }); });

test("tanpa akses portal Outlet → tanpa tautan, isi & toko tetap terlihat, bisa disetujui", async () => {
  mockPerms = ["finance.payment.approve"];
  const row = await buka();
  expect(row.tagName).toBe("SPAN");
  expect(screen.queryByTestId("detail-u1")).toBeNull();
  expect(row).toHaveTextContent("Gas 3 kg · Warung Bu Sri");
  expect(screen.getByText("Toko Kemang")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("quick-approve-u1")); });
  expect(mockPost).not.toHaveBeenCalled();                                  // struk & akun diperiksa dulu
  expect(await screen.findByTestId("up-review-receipt")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("up-review-approve")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/outlet/urgent-purchases/u1/approve", {}));
  await waitFor(() => expect(screen.queryByTestId("queue-row-u1")).toBeNull());
});

test("halaman bisa dibuka → tautan ke dokumennya", async () => {
  mockPerms = ["finance.payment.approve", "outlet.daily_sales.validate"];
  const row = await buka();
  expect(row).toHaveAttribute("href", "/outlet/urgent-purchase");
  expect(screen.getByTestId("detail-u1")).toBeInTheDocument();
});
