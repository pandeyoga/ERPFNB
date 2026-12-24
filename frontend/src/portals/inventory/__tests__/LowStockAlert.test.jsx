/** M-134: barang menipis dari beberapa toko → satu PR per toko; barang toko lain tidak pernah masuk PR toko pertama. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import LowStockAlert from "../LowStockAlert";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockNavigate = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) }, unwrap: (r) => r?.data?.data ?? null }));
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate, useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children, to, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn(), warning: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => mockCanPR, user: {} }) }));
let mockCanPR = true;
const SCOPE = { scopedOutlets: [], outletId: "", setOutletId: () => {}, allLabel: "Semua toko" };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => SCOPE }));

const it_ = (item, toko, qty) => ({ item_id: item, item_name: item, item_code: item, outlet_id: toko, outlet_name: `Toko ${toko}`, unit: "kg", qty: 0, par_level: qty, deficit: qty, suggested_reorder: qty, last_unit_cost: 1000, severity: "low" });
beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockResolvedValue({ data: { data: { outlets: [], total_below: 3, items: [it_("gula", "o1", 5), it_("keju", "o1", 4), it_("gula", "o2", 3)] } } });
  let n = 0;
  mockPost.mockImplementation(() => { n += 1; return Promise.resolve({ data: { data: { id: `pr${n}`, doc_no: `PR-${n}` } } }); });
});

/** Semua PR yang dihasilkan layar: [toko, barang[]] — dari POST maupun form PR yang terisi lewat URL. */
function prYangTerbentuk() {
  const viaForm = mockNavigate.mock.calls.map(([url]) => {
    const raw = new URLSearchParams(url.split("?")[1]).get("prefill");
    return JSON.parse(decodeURIComponent(escape(atob(raw))));
  });
  return [...mockPost.mock.calls.map((c) => c[1]), ...viaForm].map((pr) => [pr.outlet_id, pr.lines.map((l) => `${l.item_id}:${l.qty}`)]);
}

test("dua toko: ringkasan per toko lalu satu draft PR per toko", async () => {
  render(<LowStockAlert />);
  await screen.findAllByTestId("low-select-gula-o2");
  fireEvent.click(screen.getAllByTestId("low-select-all")[0]);
  await act(async () => { fireEvent.click(screen.getByTestId("low-create-pr")); });
  const lanjut = screen.queryByTestId("low-pr-confirm");
  if (lanjut) await act(async () => { fireEvent.click(lanjut); });
  expect(prYangTerbentuk()).toEqual([["o1", ["gula:5", "keju:4"]], ["o2", ["gula:3"]]]);
});

test("toko yang gagal bisa dicoba lagi tanpa membuat ulang PR yang sudah jadi", async () => {
  render(<LowStockAlert />);
  await screen.findAllByTestId("low-select-gula-o2");
  fireEvent.click(screen.getAllByTestId("low-select-all")[0]);
  fireEvent.click(screen.getByTestId("low-create-pr-bar"));
  expect(screen.getByTestId("low-pr-row-o1")).toHaveTextContent("2 item");
  mockPost.mockResolvedValueOnce({ data: { data: { id: "pr1", doc_no: "PR-1" } } })
    .mockRejectedValueOnce({ response: { data: { errors: [{ message: "Toko nonaktif" }] } } });
  await act(async () => { fireEvent.click(screen.getByTestId("low-pr-confirm")); });
  expect(screen.getByTestId("low-pr-link-o1")).toHaveTextContent("PR-1");
  expect(screen.getByTestId("low-pr-row-o2")).toHaveTextContent("Toko nonaktif");
  await act(async () => { fireEvent.click(screen.getByTestId("low-pr-confirm")); });
  expect(mockPost.mock.calls.map((c) => c[1].outlet_id)).toEqual(["o1", "o2", "o2"]);
  expect(screen.queryByTestId("low-pr-confirm")).toBeNull();
});

test("satu toko: tetap lewat form PR, barang pilihan yang tersaring kata kunci tetap ikut", async () => {
  render(<LowStockAlert />);
  fireEvent.click((await screen.findAllByTestId("low-select-gula-o1"))[0]);
  fireEvent.click(screen.getAllByTestId("low-select-keju-o1")[0]);
  fireEvent.change(screen.getByTestId("low-search"), { target: { value: "keju" } });
  expect(screen.getByTestId("low-selection-bar")).toHaveTextContent("2 item dari 1 toko");
  fireEvent.click(screen.getByTestId("low-create-pr"));
  expect(prYangTerbentuk()).toEqual([["o1", ["gula:5", "keju:4"]]]);
});

test("HP: tiap kartu hanya punya satu kotak centang untuk barisnya; Pilih semua ada di atas daftar", async () => {
  render(<LowStockAlert />);
  const card = await screen.findByTestId("low-row-card-gula-o1");
  const boxes = within(card).getAllByRole("checkbox");
  expect(boxes.map((b) => b.getAttribute("aria-label"))).toEqual(["Pilih gula — Toko o1"]);
  fireEvent.click(boxes[0]);
  expect(screen.getByTestId("low-create-pr")).toHaveTextContent("Buat PR (1)");
  expect(screen.getAllByTestId("low-select-all")).toHaveLength(1);           // hanya di kepala tabel desktop
  const all = screen.getByTestId("low-select-all-mobile");
  expect(all).toHaveTextContent("Pilih semua (3 barang)");
  fireEvent.change(screen.getByTestId("low-search"), { target: { value: "keju" } });
  fireEvent.click(screen.getByTestId("low-select-all-mobile"));
  expect(screen.getByTestId("low-create-pr")).toHaveTextContent("Buat PR (2)");   // gula yang sudah dipilih tidak hilang
});

test("tanpa izin membuat PR: daftar tetap terbaca, tanpa kotak centang", async () => {
  mockCanPR = false;
  render(<LowStockAlert />);
  expect(await screen.findByTestId("low-row-card-gula-o1")).toHaveTextContent("gula");
  expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
  mockCanPR = true;
});
