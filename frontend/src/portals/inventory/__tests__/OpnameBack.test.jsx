/** Opname (UAT M-190): "Kembali ke Stock Opname" bertanya dulu bila ada hitungan yang belum disimpan. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import OpnameSession from "../OpnameSession";

const mockNavigate = jest.fn();
const mockSesi = { id: "s1", doc_no: "OPN-1", status: "in_progress", outlet_id: "o1", opname_date: "2026-12-20", counted_items: 0, total_items: 1,
  lines: [{ item_id: "beras", item_name: "Beras", unit: "kg", system_qty: 10, unit_cost: 1000 }] };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: () => Promise.resolve({ data: { data: mockSesi } }) }, unwrap: (r) => r?.data?.data }));
jest.mock("react-router-dom", () => ({ useParams: () => ({ id: "s1" }), useNavigate: () => mockNavigate, useLocation: () => ({ pathname: "/" }) }), { virtual: true });
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true, user: {} }) }));
const mockScope = { allOutlets: [{ id: "o1", name: "Toko A" }] };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => mockScope }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("../AIVariancePanel", () => ({ __esModule: true, default: () => null }));

const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });

test("hitungan belum disimpan → ditanya; Kembali = tetap di layar dan angkanya utuh; tanpa isian → langsung keluar", async () => {
  render(<><OpnameSession /><ConfirmDialogHost /></>);
  const kotak = (await screen.findAllByTestId("opn-count-beras"))[0];
  await klik("opn-sess-back");
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  fireEvent.change(kotak, { target: { value: "8" } });
  await klik("opn-sess-back");
  expect(screen.getByTestId("confirm-dialog")).toBeInTheDocument();
  await klik("confirm-cancel");
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(screen.getAllByTestId("opn-count-beras")[0].value).toBe("8");
  await klik("opn-sess-back");
  await klik("confirm-ok");
  expect(mockNavigate).toHaveBeenLastCalledWith("/inventory/opname");
  expect(mockNavigate).toHaveBeenCalledTimes(2);
});
