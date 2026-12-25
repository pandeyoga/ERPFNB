/** Opname (M-189): konfirmasi menyebut berapa barang dihitung & nilai selisih; hitungan yang jauh dari stok sistem dikonfirmasi
 *  satu per satu; gagal menyimpan = tidak jadi diajukan; hitungan bisa dikosongkan lagi. M-175: jumlah sampai 3 desimal. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import OpnameSession from "../OpnameSession";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { toast } from "sonner";

const mockGet = jest.fn();
const mockPatch = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), patch: (...a) => mockPatch(...a), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null, unwrapError: (e) => e?.response?.data?.errors?.[0]?.message || String(e) }));
jest.mock("react-router-dom", () => ({ useParams: () => ({ id: "s1" }), useNavigate: () => jest.fn(), useLocation: () => ({ pathname: "/", search: "" }), Link: ({ children }) => <a href="/">{children}</a> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true, user: {} }) }));
const mockScope = { allOutlets: [{ id: "o1", name: "Toko A" }] };
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => mockScope }));
jest.mock("../AIVariancePanel", () => ({ __esModule: true, default: () => null }));

const line = (id, system, counted = null, cost = 59000) => ({ item_id: id, item_name: id, unit: "kg", system_qty: system, counted_qty: counted, unit_cost: cost, variance: 0, notes: null });
const SESS = { id: "s1", doc_no: "OPN-1", status: "in_progress", outlet_id: "o1", opname_date: "2026-12-20", period: "2026-12", counted_items: 1, total_items: 3,
  total_variance_value: 0, large_variance_rule: { times: 5, times_min_value: 100000, share: 0.5, share_min_value: 1000000 },
  lines: [line("Beras", 20.9), line("Gula", 0.125, 0.125), line("Minyak", 10)] };
const LARGE = { item_id: "Beras", item_name: "Beras", unit: "kg", system_qty: 20.9, counted_qty: 209, variance: 188.1, variance_value: 11097900 };
let preview;
const bungkus = (d) => ({ data: { data: d } });
const gagal = (message, code) => ({ response: { data: { errors: [{ message, code }] } } });

beforeEach(() => {
  Object.values(toast).forEach((f) => f.mockReset());
  preview = { counted_items: 2, total_items: 3, variance_items: 1, gain_value: 11097900, loss_value: 0, net_value: 11097900, large: [LARGE] };
  mockGet.mockReset().mockImplementation((url) => Promise.resolve(bungkus(url.endsWith("/submit-preview") ? preview : SESS)));
  mockPatch.mockReset().mockResolvedValue(bungkus(SESS));
  mockPost.mockReset().mockResolvedValue(bungkus({ ...SESS, status: "completed" }));
});

const buka = async () => { render(<OpnameSession />); await screen.findAllByTestId("opn-count-Beras"); };
const isi = (id, value) => fireEvent.change(screen.getAllByTestId(`opn-count-${id}`)[0], { target: { value } });
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });

test("hitungan 10 kali stok: tanda di baris, lalu konfirmasi per barang sebelum bisa diajukan", async () => {
  await buka();
  isi("Beras", "209");
  expect(screen.getAllByTestId("opn-far-Beras")[0]).toHaveTextContent(/jauh/i);
  await klik("opn-submit");
  expect(mockPatch.mock.calls[0][1].lines).toContainEqual({ item_id: "Beras", counted_qty: 209 });
  const dlg = await screen.findByTestId("opn-submit-dialog");
  expect(dlg).toHaveTextContent("2 dari 3 barang dihitung");
  expect(dlg).toHaveTextContent("1 barang belum dihitung");
  expect(dlg).toHaveTextContent("20,9 kg");
  expect(dlg).toHaveTextContent("209 kg");
  expect(dlg).toHaveTextContent("11.097.900");
  expect(screen.getByTestId("opn-submit-confirm")).toBeDisabled();
  await klik("opn-large-Beras");
  await klik("opn-submit-confirm");
  expect(mockPost).toHaveBeenCalledWith("/inventory/opname/s1/submit", { confirmed_item_ids: ["Beras"] });
});

test("tanpa selisih besar: cukup satu konfirmasi", async () => {
  preview = { ...preview, large: [], net_value: -59000, loss_value: 59000, gain_value: 0 };
  await buka();
  isi("Beras", "19,9");
  expect(screen.queryByTestId("opn-far-Beras")).toBeNull();
  await klik("opn-submit");
  await klik("opn-submit-confirm");
  expect(mockPatch.mock.calls[0][1].lines).toContainEqual({ item_id: "Beras", counted_qty: 19.9 });
  expect(mockPost).toHaveBeenCalledWith("/inventory/opname/s1/submit", { confirmed_item_ids: [] });
});

test("gagal menyimpan hitungan → tidak diajukan", async () => {
  mockPatch.mockRejectedValueOnce(gagal("Koneksi terputus"));
  await buka();
  isi("Beras", "19");
  await klik("opn-submit");
  expect(toast.error).toHaveBeenCalledWith("Koneksi terputus");
  expect(screen.queryByTestId("opn-submit-dialog")).toBeNull();
  expect(mockPost).not.toHaveBeenCalled();
});

test("tulisan yang tidak jelas ditahan di isian, menyebut barangnya", async () => {
  await buka();
  isi("Beras", "1.250");
  await klik("opn-save");
  expect(mockPatch).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Beras"));
});

test("hitungan yang dikosongkan dikirim sebagai belum dihitung", async () => {
  await buka();
  expect(screen.getAllByTestId("opn-count-Gula")[0]).toHaveValue("0,125");
  isi("Gula", "");
  await klik("opn-save");
  expect(mockPatch.mock.calls[0][1].lines).toEqual([expect.objectContaining({ item_id: "Gula", counted_qty: null })]);
});

test("hanya hitungan yang berubah dikirim; hitungan orang lain di sesi yang sama tidak ditimpa", async () => {
  await buka();
  isi("Minyak", "9,75");
  await klik("opn-save");
  expect(mockPatch.mock.calls[0][1].lines).toEqual([{ item_id: "Minyak", counted_qty: 9.75 }]);
});

test("stok berubah sesudah ringkasan dibuka → ringkasan baru ditampilkan, tidak langsung dibukukan", async () => {
  preview = { ...preview, large: [] };
  await buka();
  await klik("opn-submit");
  preview = { ...preview, large: [LARGE] };
  mockPost.mockRejectedValueOnce(gagal("Hitungan 1 barang jauh dari stok sistem", "OPNAME_LARGE_VARIANCE"));
  await klik("opn-submit-confirm");
  await waitFor(() => expect(screen.getByTestId("opn-large-Beras")).toBeTruthy());
  expect(screen.getByTestId("opn-submit-confirm")).toBeDisabled();
});

test("dua penghitung: pembetulan orang lain yang ikut dalam jawaban server tidak dikirim balik dengan angka lama", async () => {
  await buka();                                                          // layar ini memuat Gula = 0,125
  const dariServer = (beras) => bungkus({ ...SESS, lines: [line("Beras", 20.9, beras), line("Gula", 0.125, 0.5), line("Minyak", 10)] });
  mockPatch.mockResolvedValueOnce(dariServer(19)).mockResolvedValueOnce(dariServer(18));
  isi("Beras", "19");
  await klik("opn-save");
  expect(screen.getAllByTestId("opn-count-Gula")[0]).toHaveValue("0,5");  // hitungan orang lain langsung terlihat
  expect(screen.queryByText(/belum disimpan/i)).toBeNull();
  isi("Beras", "18");
  await klik("opn-save");
  expect(mockPatch.mock.calls[1][1].lines).toEqual([{ item_id: "Beras", counted_qty: 18 }]);
});

test("angka yang diketik selama menunggu jawaban simpan tidak hilang", async () => {
  await buka();
  let selesai;
  mockPatch.mockReturnValueOnce(new Promise((r) => { selesai = r; }));
  isi("Beras", "19");
  await klik("opn-save");
  isi("Minyak", "7");
  await act(async () => { selesai(bungkus({ ...SESS, lines: [line("Beras", 20.9, 19), line("Gula", 0.125, 0.125), line("Minyak", 10)] })); });
  expect(screen.getAllByTestId("opn-count-Minyak")[0]).toHaveValue("7");
  await klik("opn-save");
  expect(mockPatch.mock.calls[1][1].lines).toEqual([{ item_id: "Minyak", counted_qty: 7 }]);
});

test("sesi yang salah dimulai bisa dibatalkan; sesudahnya tidak bisa diisi lagi", async () => {
  render(<><OpnameSession /><ConfirmDialogHost /></>);
  await screen.findAllByTestId("opn-count-Beras");
  mockGet.mockImplementation(() => Promise.resolve(bungkus({ ...SESS, status: "cancelled", cancelled_reason: "salah toko" })));
  await klik("opn-cancel");
  fireEvent.change(await screen.findByRole("textbox", { name: /alasan/i }), { target: { value: "salah toko" } });
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Batalkan sesi" }).pop()); });
  expect(mockPost).toHaveBeenCalledWith("/inventory/opname/s1/cancel", { reason: "salah toko" });
  expect(await screen.findByTestId("opn-closed-note")).toHaveTextContent("dibatalkan (salah toko)");
  expect(screen.queryByTestId("opn-submit")).toBeNull();
});

// ---- M-187: selisih di atas batas menunggu disahkan orang lain ----
const WAITING = { ...SESS, status: "awaiting_approval", approval_limit_idr: 500000, variance_abs_value: 1180000, variance_gain_value: 0, variance_loss_value: 1180000,
  people: { started_by: "Rina", counted_by: ["Rina", "Budi"], submitted_by: "Budi" }, lines: [{ ...line("Beras", 20.9, 0.9), system_qty_at_submit: 20.9, variance: -20, variance_value: -1180000 }],
  viewer: { can_approve: true, can_reject: true } };

test("ringkasan sebelum diajukan menyebut batas dan bahwa stok belum berubah", async () => {
  preview = { ...preview, large: [], abs_value: 1180000, approval_limit_idr: 500000, needs_approval: true, unpriced: ["Sedotan"], pending_waste: [] };
  mockPost.mockResolvedValue(bungkus({ ...SESS, status: "awaiting_approval" }));
  await buka();
  await klik("opn-submit");
  const note = await screen.findByTestId("opn-submit-waits");
  expect(note).toHaveTextContent("500.000");
  expect(note).toHaveTextContent("Stok belum berubah sampai disahkan");
  expect(screen.getByTestId("opn-submit-unpriced")).toHaveTextContent("Sedotan");
  await klik("opn-submit-confirm");
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("setelah disahkan"));
});

test("sesi yang menunggu: besar selisih, siapa menghitung, lalu disahkan", async () => {
  mockGet.mockImplementation(() => Promise.resolve(bungkus(WAITING)));
  render(<><OpnameSession /><ConfirmDialogHost /></>);
  const panel = await screen.findByTestId("opn-outcome");
  expect(panel).toHaveTextContent("Stok belum berubah");
  expect(panel).toHaveTextContent("1.180.000");
  expect(panel).toHaveTextContent("Rina, Budi");
  expect(screen.queryByTestId("opn-submit")).toBeNull();
  await klik("opn-approve");
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Setujui" }).pop()); });
  expect(mockPost).toHaveBeenCalledWith("/inventory/opname/s1/approve", {});
});

test("yang ikut menghitung tidak bisa mengesahkan, alasannya terbaca", async () => {
  mockGet.mockImplementation(() => Promise.resolve(bungkus({ ...WAITING, viewer: { can_approve: false, can_reject: false, reason: "Anda ikut menghitung opname ini." } })));
  render(<OpnameSession />);
  expect(await screen.findByTestId("opn-approve-blocked")).toHaveTextContent("ikut menghitung");
  expect(screen.queryByTestId("opn-approve")).toBeNull();
});

test("ditolak: alasannya tampil dan hitungan bisa dibetulkan lagi", async () => {
  mockGet.mockImplementation(() => Promise.resolve(bungkus({ ...SESS, rejected_reason: "Hitung ulang beras", people: { rejected_by: "Sari" } })));
  render(<OpnameSession />);
  expect(await screen.findByTestId("opn-rejected-note")).toHaveTextContent("Hitung ulang beras");
  expect(screen.getByTestId("opn-submit")).toBeEnabled();
});

test("belum ada yang dihitung: tidak bisa diajukan dan alasannya tertulis", async () => {
  mockGet.mockImplementation(() => Promise.resolve(bungkus({ ...SESS, counted_items: 0, lines: [line("Beras", 20.9), line("Gula", 0.125)] })));
  await buka();
  expect(screen.getByTestId("opn-submit")).toBeDisabled();
  expect(screen.getByTestId("form-action-bar-status")).toHaveTextContent("Isi kolom Fisik minimal satu barang");
  isi("Beras", "0");                                    // nol = sudah dihitung, barangnya habis
  expect(screen.getByTestId("opn-submit")).toBeEnabled();
});

test("sebagian dihitung: layar konfirmasi menyebut sisanya dianggap sama dengan catatan", async () => {
  preview = { ...preview, large: [], counted_items: 2, total_items: 13 };
  await buka();
  await klik("opn-submit");
  expect(await screen.findByTestId("opn-submit-dialog")).toHaveTextContent("2 dari 13 barang dihitung");
  expect(screen.getByTestId("opn-submit-uncounted")).toHaveTextContent("11 barang belum dihitung. Jumlahnya dianggap sama dengan catatan");
});

test("batas 0: tidak menulis 'di atas batas Rp 0'", async () => {
  mockGet.mockImplementation(() => Promise.resolve(bungkus({ ...WAITING, approval_limit_idr: 0 })));
  render(<OpnameSession />);
  const panel = await screen.findByTestId("opn-outcome");
  expect(panel).toHaveTextContent("manajer gudang atau keuangan, karena semua hasil opname harus disahkan");
  expect(panel).toHaveTextContent("Barang dihitung");
});

// ── bulan opname (M-030): bulan lalu dicatat per hari terakhir bulan itu ──
const PILIHAN = [{ period: "2026-12", book_date: "2026-12-02", current: true, closed: false }, { period: "2026-11", book_date: "2026-11-30", current: false, closed: false }];
const NOV = { ...SESS, period: "2026-11", opname_date: "2026-11-30", counted_on: "2026-12-02", booking: { date: "2026-11-30", problem: null, choices: PILIHAN } };
const dengan = (sesi) => mockGet.mockImplementation((url) => Promise.resolve(bungkus(url.endsWith("/submit-preview") ? preview : sesi)));

test("opname bulan lalu: tanggal dihitung dan tanggal dicatat tampil terpisah, juga di konfirmasi", async () => {
  dengan(NOV);
  preview = { ...preview, large: [], loss_value: 2200000, gain_value: 0, period: "2026-11", book_date: "2026-11-30", counted_on: "2026-12-02",
    today: "2026-12-05", late_items: 1, late_value: 1200000, price_fix_value: -25000, needs_approval: false, pending_waste: ["Beras"] };
  await buka();
  const info = screen.getByTestId("opn-sess-info");
  expect(info).toHaveTextContent("Dihitung02 Des 2026");
  expect(screen.getByTestId("opn-book-date")).toHaveTextContent("30 Nov 2026");
  expect(screen.getByTestId("opn-booking-note")).toHaveTextContent("dicatat per 30 Nov 2026, jadi masuk laba rugi November 2026");
  await klik("opn-submit");
  const dlg = await screen.findByTestId("opn-submit-booking");
  expect(dlg).toHaveTextContent("Selisihnya dicatat per 30 Nov 2026 (periode November 2026, dihitung 02 Des 2026)");
  expect(screen.getByTestId("opn-submit-late")).toHaveTextContent(/1\.200\.000 dari 1 barang, yang dicatat per 05 Des 2026/);
  expect(screen.getByTestId("opn-submit-price-fix")).toHaveTextContent(/25\.000 mengurangi HPP, dicatat per 05 Des 2026/);
  expect(screen.getByTestId("opn-submit-waste")).toHaveTextContent("Beras punya penyesuaian stok atau catatan barang terbuang yang belum disahkan");
});

test("barang yang bergerak sesudah dihitung disebut; 'Sudah ikut terhitung' mengirim ulang angkanya", async () => {
  dengan(NOV);
  preview = { ...preview, large: [], moved: [{ item_id: "Gula", item_name: "Gula", unit: "kg", qty: 20 }] };
  await buka();
  await klik("opn-submit");
  expect(await screen.findByTestId("opn-submit-moved")).toHaveTextContent("Gula +20 kg");
  mockPatch.mockResolvedValueOnce(bungkus(NOV));
  preview = { ...preview, moved: [] };
  await klik("opn-moved-Gula");
  expect(mockPatch).toHaveBeenLastCalledWith("/inventory/opname/s1/lines", { lines: [{ item_id: "Gula", counted_qty: 0.125 }] });
  expect(screen.queryByTestId("opn-submit-moved")).toBeNull();
  expect(screen.getByTestId("opn-submit-dialog")).toBeInTheDocument();
});

test("bukunya keburu ditutup: sebabnya terlihat sebelum mengajukan", async () => {
  dengan({ ...NOV, booking: { ...NOV.booking, problem: "Buku Nov 2026 sudah ditutup. Ganti periode opname ini ke Des 2026." } });
  await buka();
  expect(screen.getByTestId("opn-booking-problem")).toHaveTextContent("Ganti periode opname ini ke Des 2026");
  expect(screen.getByTestId("opn-book-date")).toHaveTextContent("Belum bisa dicatat");
});

test("menunggu disahkan dan bukunya ditutup: Setujui mati dengan sebabnya, Tolak tetap bisa", async () => {
  dengan({ ...NOV, status: "awaiting_approval", approval_limit_idr: 1000000, variance_abs_value: 2200000, viewer: { can_approve: true, can_reject: true },
    booking: { date: "2026-11-30", problem: "Buku Nov 2026 sudah ditutup. Tolak opname ini supaya dipindahkan ke Des 2026." } });
  await buka();
  expect(screen.getByTestId("opn-approve")).toBeDisabled();
  expect(screen.getByTestId("opn-reject")).toBeEnabled();
  expect(screen.getByTestId("opn-approve-blocked")).toHaveTextContent("Buku Nov 2026 sudah ditutup");
});

test("sudah dibukukan: tanggal pembukuan dan sisa yang dicatat belakangan disebut", async () => {
  dengan({ ...NOV, status: "posted", posted_at: "2026-12-05T03:00:00+00:00", late_booked_on: "2026-12-05", variance_abs_value: 2200000, booking: undefined });
  await buka();
  const ket = screen.getByTestId("opn-closed-note");
  expect(ket).toHaveTextContent("dicatat per 30 Nov 2026");
  expect(ket).toHaveTextContent("dicatat per 05 Des 2026");
});

test("ganti periode: isian yang belum disimpan tetap, hitungan orang lain yang ikut dimuat tidak ditimpa", async () => {
  const asli = window.HTMLElement.prototype.scrollIntoView;
  window.HTMLElement.prototype.scrollIntoView = () => {};                 // jsdom belum punya; dipakai daftar pilihan
  dengan(NOV);
  await buka();
  isi("Beras", "19");
  mockPatch.mockResolvedValue(bungkus({ ...NOV, period: "2026-12", lines: [line("Beras", 20.9), line("Gula", 0.125, 0.5), line("Minyak", 10)],
    booking: { ...NOV.booking, date: "2026-12-02" } }));
  fireEvent.keyDown(screen.getByTestId("opn-period"), { key: "ArrowDown" });
  await act(async () => { fireEvent.click(await screen.findByRole("option", { name: "Desember 2026 (bulan ini)" })); });
  expect(mockPatch).toHaveBeenLastCalledWith("/inventory/opname/s1/period", { period: "2026-12" });
  expect(screen.getByTestId("opn-book-date")).toHaveTextContent("02 Des 2026");
  expect(screen.getAllByTestId("opn-count-Beras")[0]).toHaveValue("19");
  await klik("opn-save");
  expect(mockPatch.mock.calls.at(-1)[1].lines).toEqual([{ item_id: "Beras", counted_qty: 19 }]);
  window.HTMLElement.prototype.scrollIntoView = asli;
});

test("barang ber-batch yang baru sebagian diisi: terlihat di baris dan ditanyakan sebelum diajukan (S7-7)", async () => {
  const susu = { ...line("Susu", 19), batches: [
    { batch_id: "a", batch_no: "A", system_qty: 10, counted_qty: null }, { batch_id: "b", batch_no: "B", expiry_date: "2027-02-01", system_qty: 9, counted_qty: null },
    { batch_id: "c", batch_no: "C", system_qty: 0, counted_qty: null }] };
  dengan({ ...SESS, lines: [susu] });
  mockPatch.mockResolvedValue(bungkus({ ...SESS, lines: [{ ...susu, counted_qty: 18, batches: [{ ...susu.batches[0], counted_qty: 9 }, susu.batches[1], susu.batches[2]] }] }));
  preview = { counted_items: 0, total_items: 1, gain_value: 0, loss_value: 59000, net_value: -59000, large: [],
    partial_batches: [{ item_id: "Susu", item_name: "Susu", unit: "liter", missing: 1, total: 2, batches: [{ batch_no: "B", expiry_date: "2027-02-01", system_qty: 9 }] }] };
  render(<OpnameSession />);
  fireEvent.change((await screen.findAllByTestId("opn-count-Susu-a"))[0], { target: { value: "9" } });
  expect(screen.getAllByTestId("opn-batches-left-Susu")[0]).toHaveTextContent("1 dari 2 batch belum dihitung");   // C menurut catatan kosong
  await klik("opn-submit");
  expect(await screen.findByTestId("opn-submit-partial")).toHaveTextContent("B (exp 01 Feb 2027), catatan 9 liter");
  expect(screen.queryByTestId("opn-submit-uncounted")).toBeNull();
  expect(screen.getByTestId("opn-submit-confirm")).toBeDisabled();
  await klik("opn-partial-Susu");
  await klik("opn-submit-confirm");
  expect(mockPost).toHaveBeenCalledWith("/inventory/opname/s1/submit", { confirmed_item_ids: ["Susu"] });
});
