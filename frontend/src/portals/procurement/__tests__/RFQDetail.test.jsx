/** RFQ: barang yang diketik bebas tetap punya harganya sendiri (M-147), harga kosong = tidak menawar (M-148),
 *  toko tujuan wajib dipilih (M-149). */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import RFQDetail, { RFQForm } from "../RFQDetail/index";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockToastError = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: jest.fn() },
  unwrap: (r) => r?.data?.data ?? null,
  fetchAll: () => Promise.resolve({ data: { data: [{ id: "v1", name: "CV Ternak" }] } }),
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useParams: () => ({ id: "r1" }), Link: ({ children }) => <a href="/">{children}</a>,
}), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: (...a) => mockToastError(...a), success: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true }) }));
const TOKO = [{ id: "o1", name: "Toko Satu" }, { id: "o2", name: "Toko Dua" }];
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ scopedOutlets: TOKO, allOutlets: TOKO, outletId: "" }) }));

const line = (id, name, price) => ({ line_id: id, item_id: null, item_name: name, qty: 1, uom: "kg", unit_price: price, moq: 1, lead_time_days: 3 });
const RFQ = {
  id: "r1", rfq_no: "RFQ-26-0002", title: "Bahan", status: "quotes_received", outlet_id: "o1", vendor_ids: ["v1"],
  vendor_map: { v1: "CV Ternak" },
  items: [line("a", "Daging"), line("b", "Ayam"), line("c", "Beras")].map((l, i) => ({ ...l, qty: [50, 40, 200][i] })),
  quotes: [{ vendor_id: "v1", vendor_name: "CV Ternak", total_est: 8800000, quoted_items: 2, item_count: 3, complete: false,
    missing_items: ["Ayam"], notes: "", lines: [line("a", "Daging", 120000), line("b", "Ayam", null), line("c", "Beras", 14000)] }],
};

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockImplementation((url) => Promise.resolve({ data: { data: url.endsWith("/compare") ? null : RFQ } }));
  mockPost.mockResolvedValue({ data: { data: { id: "r1", rfq_no: "RFQ-1", po: { doc_no: "PO-1" } } } });
});

async function buka() {
  render(<><RFQDetail /><ConfirmDialogHost /></>);
  const tab = await screen.findByTestId("rfq-tab-quotes");
  await act(async () => { fireEvent.mouseDown(tab); fireEvent.click(tab); });
  return screen.findByTestId("rfq-quote-edit-v1");
}

test("Ubah penawaran memuat harga baris masing-masing; harga kosong terkirim sebagai tidak menawar", async () => {
  fireEvent.click(await buka());
  expect(await screen.findByTestId("quote-line-0-price")).toHaveValue("120.000");
  expect(screen.getByTestId("quote-line-1-price")).toHaveValue("");
  expect(screen.getByTestId("quote-line-2-price")).toHaveValue("14.000");
  fireEvent.change(screen.getByTestId("quote-notes"), { target: { value: "COD" } });
  await act(async () => { fireEvent.click(screen.getByTestId("quote-save")); });
  const [url, body] = mockPost.mock.calls[0];
  expect(url).toBe("/rfq/r1/quotes/v1");
  expect(body.lines.map((l) => [l.line_id, l.unit_price])).toEqual([["a", 120000], ["b", null], ["c", 14000]]);
  expect(body.notes).toBe("COD");
});

test("penawaran belum lengkap diberi tanda; Terima menyebut barang yang tidak ikut dan toko tujuannya", async () => {
  await buka();
  expect(screen.getByTestId("rfq-quote-incomplete-v1")).toHaveTextContent("tidak menawar Ayam");
  fireEvent.click(screen.getByTestId("rfq-quote-accept-v1"));
  const dlg = await screen.findByTestId("rfq-accept-confirm");
  expect(dlg).toHaveTextContent("Toko Satu");
  expect(dlg).toHaveTextContent("tidak menawar Ayam");
  expect(dlg).toHaveTextContent("Status PKP vendor ini belum diisi, jadi PO dibuat tanpa PPN");
  await act(async () => { fireEvent.click(screen.getByTestId("rfq-accept-confirm-confirm")); });
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/rfq/r1/accept/v1", null, { params: { allow_incomplete: true } }));
});

test("RFQ baru tanpa toko tujuan tidak tersimpan", async () => {
  render(<RFQForm />);
  fireEvent.change(screen.getByTestId("rfq-form-title"), { target: { value: "Bahan" } });
  fireEvent.click(await screen.findByTestId("rfq-form-vendor-v1"));
  fireEvent.change(screen.getByTestId("rfq-form-line-0-name"), { target: { value: "Daging" } });
  expect(screen.getByTestId("rfq-form-line-0-unlinked")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("rfq-form-submit")); });
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToastError).toHaveBeenCalledWith(expect.stringContaining("toko tujuan"));
});

test("harga minus ditolak dengan nama barangnya, bukan disimpan sebagai tidak menawar", async () => {
  fireEvent.click(await buka());
  fireEvent.change(await screen.findByTestId("quote-line-0-price"), { target: { value: "-5" } });
  await act(async () => { fireEvent.click(screen.getByTestId("quote-save")); });
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToastError).toHaveBeenCalledWith(expect.stringMatching(/^Harga .+ tidak boleh kurang dari 0/));
});
