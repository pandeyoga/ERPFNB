/** Toko baru: admin memilih siapa yang tetap melihat semua toko (uji lapangan IJ no. 2). */
import { act, fireEvent, render, screen } from "@testing-library/react";
import OutletAccessDialog from "../OutletAccessDialog";

const mockGet = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), patch: (...a) => mockPatch(...a) },
  unwrap: (r) => r.data.data, unwrapError: (e) => e.message }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const OUTLET = { id: "o9", name: "Toko Baru", brand_id: "b2" };
const REVIEW = { outlet_id: "o9", count: 2, can_grant: true,
  users: [{ id: "u1", full_name: "Finance Uji", roles: ["Finance Manager"] }, { id: "u2", full_name: "Kasir Uji", roles: ["Kasir"] }] };
const onClose = jest.fn();
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });
beforeEach(() => { [mockGet, mockPatch, onClose].forEach((m) => m.mockReset()); });

test("tidak ada yang tercentang sejak awal; akses ditambahkan ke daftar toko terbaru pengguna itu", async () => {
  mockGet.mockResolvedValue({ data: { data: { outlet_ids: ["o1", "o2"], brand_ids: ["b1"] } } });
  mockPatch.mockResolvedValue({});
  render(<OutletAccessDialog review={REVIEW} outlet={OUTLET} onClose={onClose} />);
  expect(screen.getByTestId("outlet-access-grant")).toBeDisabled();
  await klik("outlet-access-user-u1");
  await klik("outlet-access-grant");
  expect(mockPatch.mock.calls).toEqual([["/admin/users/u1", { outlet_ids: ["o1", "o2", "o9"], brand_ids: ["b1", "b2"] }]]);
  expect(onClose).toHaveBeenCalled();
});

test("yang ditolak server tetap tampil dengan alasannya", async () => {
  mockGet.mockResolvedValue({ data: { data: { outlet_ids: ["o1"], brand_ids: ["b2"] } } });
  mockPatch.mockResolvedValueOnce({}).mockRejectedValueOnce(new Error("Tidak boleh mengubah akun setara"));
  render(<OutletAccessDialog review={REVIEW} outlet={OUTLET} onClose={onClose} />);
  await klik("outlet-access-user-u1");
  await klik("outlet-access-user-u2");
  await klik("outlet-access-grant");
  expect(onClose).not.toHaveBeenCalled();
  expect(screen.queryByText("Finance Uji")).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("Tidak boleh mengubah akun setara");
});

test("tanpa izin mengubah pengguna: tertulis siapa yang harus diminta, tanpa tombol beri akses", () => {
  render(<OutletAccessDialog review={{ outlet_id: "o9", count: 2, can_grant: false, ask: ["Pemilik Uji"] }} outlet={OUTLET} onClose={onClose} />);
  expect(screen.getByTestId("outlet-access-ask")).toHaveTextContent("Minta Pemilik Uji membuka Admin › Pengguna");
  expect(screen.queryByTestId("outlet-access-grant")).toBeNull();
});
