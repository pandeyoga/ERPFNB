/** CMS Outlets — status tautan ke outlet ERP terlihat di daftar; tautan bisa dipilih & dilepas di form (M-257). */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import CMSOutlets from "../CMSOutlets";

const mockApi = { get: jest.fn(), post: jest.fn(), delete: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), delete: (...a) => mockApi.delete(...a),
    put: (...a) => mockApi.put(...a),
  },
}));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/hooks/useOutletScope", () => ({
  __esModule: true, default: () => ({ scopedOutlets: [{ id: "erp-1", name: "Bistro Braga" }, { id: "erp-2", name: "Bistro Dago" }] }),
}));
// Select Radix tak bisa dibuka di jsdom → pemilih toko cukup <input> berisi id toko
jest.mock("@/components/shared/OutletScopePicker", () => ({
  __esModule: true,
  default: ({ value, onChange, id }) => <input id={id} value={value} onChange={(e) => onChange(e.target.value)} />,
}));
jest.mock("@/components/shared/ImageUpload", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/CMSScheduleFields", () => ({ __esModule: true, default: () => null }));

const base = { brand_id: "b1", code: "x", address: "Jl", area: "A", phone: "022", email: "t@contoh.com", features: [],
  lat: 1, lng: 1, status: "published" };
const outlets = [
  { ...base, id: "s1", name: "The Bistro Braga", erp_outlet_id: "erp-1", erp_outlet_name: "Bistro Braga", accepts_reservations: true },
  { ...base, id: "s2", name: "The Bistro Dago", erp_outlet_id: null, erp_outlet_name: null, accepts_reservations: false },
];

beforeEach(() => {
  Object.values(mockApi).forEach((f) => f.mockReset());
  mockApi.get.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/brands") ? [{ id: "b1", name: "Bistro" }] : outlets } }));
  mockApi.put.mockResolvedValue({ data: {} });
});

const edit = async (id) => {
  fireEvent.click(within(await screen.findByTestId(`outlet-row-${id}`)).getByRole("button", { name: /Edit/ }));
  return screen.findByTestId("outlet-form-dialog");
};

test("daftar menandai outlet yang tertaut dan yang belum", async () => {
  render(<CMSOutlets />);
  const linked = await screen.findByTestId("outlet-row-s1");
  expect(within(linked).getByText("Reservasi online aktif")).toBeInTheDocument();
  expect(within(linked).getByText(/Outlet ERP: Bistro Braga/)).toBeInTheDocument();
  expect(within(screen.getByTestId("outlet-row-s2")).getByText("Belum ditautkan ke outlet ERP")).toBeInTheDocument();
});

test("outlet ERP yang sudah dipakai toko situs lain diberi peringatan", async () => {
  render(<CMSOutlets />);
  const dlg = await edit("s2");
  expect(within(dlg).queryByTestId("outlet-erp-shared")).toBeNull();
  fireEvent.change(within(dlg).getByLabelText(/Outlet ERP/), { target: { value: "erp-1" } });
  expect(within(dlg).getByTestId("outlet-erp-shared")).toHaveTextContent("The Bistro Braga");
});

test("menautkan & melepas tautan → erp_outlet_id terkirim; tanpa perubahan → tidak dikirim", async () => {
  render(<CMSOutlets />);
  let dlg = await edit("s2");
  fireEvent.change(within(dlg).getByLabelText(/Outlet ERP/), { target: { value: "erp-2" } });
  fireEvent.click(within(dlg).getByTestId("save-outlet"));
  await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/admin/cms/outlets/s2", expect.objectContaining({ erp_outlet_id: "erp-2" })));
  await waitFor(() => expect(screen.queryByTestId("outlet-form-dialog")).toBeNull());

  dlg = await edit("s1");
  fireEvent.click(within(dlg).getByTestId("outlet-erp-unlink"));
  fireEvent.click(within(dlg).getByTestId("save-outlet"));
  await waitFor(() => expect(mockApi.put).toHaveBeenLastCalledWith("/admin/cms/outlets/s1", expect.objectContaining({ erp_outlet_id: "" })));
  await waitFor(() => expect(screen.queryByTestId("outlet-form-dialog")).toBeNull());

  dlg = await edit("s2");
  fireEvent.click(within(dlg).getByTestId("save-outlet"));
  await waitFor(() => expect(mockApi.put).toHaveBeenCalledTimes(3));
  expect(mockApi.put.mock.calls[2][1]).not.toHaveProperty("erp_outlet_id");
});
