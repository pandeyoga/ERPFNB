/** M-193: penyetuju melihat barang dan arah tambah/kurang stok di antrean, bukan hanya nominalnya. */
import { render, screen } from "@testing-library/react";
import MyApprovals from "../MyApprovals";

const mockItem = {
  entity_type: "stock_adjustment", entity_id: "a1", label: "Stock Adjustment", title: "ADJ-1 · waste", status: "submitted", amount: 50000,
  summary: "Terbuang: Susu UHT −2,5 kg", link: "/inventory/adjustments", outlet_name: "Toko A", created_at: "2026-12-14T03:00:00+00:00",
};
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (url) => Promise.resolve({ data: { data: url.endsWith("/queue") ? [mockItem] : url.endsWith("/counts") ? { by_entity: { stock_adjustment: 1 } } : [] } }) },
  unwrap: (r) => r.data.data,
  unwrapError: (e) => String(e),
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: ["*"] }, can: () => true }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useSearchParams: () => [new URLSearchParams(), () => {}],
}), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

test("baris penyesuaian stok menyebut isi dan arahnya", async () => {
  render(<MyApprovals />);
  expect(await screen.findByTestId("queue-summary-a1")).toHaveTextContent("Terbuang: Susu UHT −2,5 kg");
});
