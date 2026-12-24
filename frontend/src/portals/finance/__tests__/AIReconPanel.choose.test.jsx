/** Settlement QRIS/kartu dengan lebih dari satu kemungkinan (UAT M-489): pengguna memilih, baru bisa dibukukan. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import AIReconPanel from "../AIReconPanel";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: (...a) => mockPost(...a) }, unwrap: (r) => r?.data?.data ?? null,
  unwrapError: (e) => e?.response?.data?.errors?.[0]?.message || "gagal" }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn() } }));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { id: "x", permissions: ["finance.bank_recon.manage"] } }) }));
jest.mock("react-router-dom", () => ({ Navigate: () => null }), { virtual: true });   // dibawa portalGate

const ok = (data) => Promise.resolve({ data: { data } });
const options = [{ id: "a", label: "QRIS Toko Satu", explanation: "QRIS Toko Satu, penjualan 12 Des Rp 1.000.000" },
  { id: "b", label: "QRIS Toko Kemang", explanation: "QRIS Toko Kemang, penjualan 12 Des Rp 1.000.000" }];
const row = { row_id: "r1", status: "pilihan", date: "2026-12-13", description: "SETTLEMENT QRIS", amount: 993000,
  explanation: "Ada 2 kemungkinan penjualan yang cocok — pilih yang benar.", options };

test("pilih satu kemungkinan → jadi usulan tercentang → dibukukan dari analisis yang sama", async () => {
  mockPost.mockImplementation((url) => ok(url.endsWith("/analyze")
    ? { analysis_id: "an", rows: [row], ringkasan: { baris: 1, sudah_cocok: 0, usulan: 0, pilihan: 1, belum: 0, persen_tertangani: 0 } }
    : url.endsWith("/choose") ? { ...row, status: "usulan", chosen: "b", explanation: options[1].explanation,
      lines: [{ coa_id: "bank", dr: 993000, cr: 0 }] }
      : { posted: [], submitted: [{ row_id: "r1", request_id: "q1" }], failed: [] }));
  render(<><AIReconPanel sessionId="s1" open onOpenChange={() => {}} /><ConfirmDialogHost /></>);

  fireEvent.click(await screen.findByTestId("br-ai-row-r1"));
  expect(screen.getByTestId("br-ai-apply")).toBeDisabled();
  expect(screen.getAllByTestId("br-ai-choose-r1-a")[0]).toBeInTheDocument();     // tabel + kartu mobile sama-sama ada di jsdom
  fireEvent.click(screen.getAllByTestId("br-ai-choose-r1-b")[0]);
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/ai/finance/recon/s1/choose",
    { analysis_id: "an", row_id: "r1", option_id: "b" }));
  await waitFor(() => expect(screen.getByTestId("br-ai-apply")).toBeEnabled());
  fireEvent.click(screen.getByTestId("br-ai-apply"));
  expect(await screen.findByTestId("br-ai-apply-dialog")).toHaveTextContent("1 jurnal diajukan dulu");      // > Rp 100.000 → orang lain memposting
  fireEvent.click(screen.getByTestId("br-ai-apply-dialog-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/ai/finance/recon/s1/apply", { row_ids: ["r1"], analysis_id: "an" }));
  expect(await screen.findByText("Menunggu posting (1)")).toBeInTheDocument();
});

test("rincian usulan beberapa hari menampilkan tanggal, bukan mematikan layar", async () => {
  const usulan = { ...row, status: "usulan", confidence: 0.7, options: undefined, window: ["2026-12-12", "2026-12-11", "2026-12-10"],
    explanation: "Semua non-tunai Toko Satu, penjualan 10–12 Des", lines: [{ coa_id: "bank", dr: 993000, cr: 0 }] };
  mockPost.mockImplementation(() => ok({ analysis_id: "an", rows: [usulan],
    ringkasan: { baris: 1, sudah_cocok: 0, usulan: 1, pilihan: 0, belum: 0, persen_tertangani: 100 } }));
  render(<AIReconPanel sessionId="s1" open onOpenChange={() => {}} />);

  fireEvent.click(await screen.findByTestId("br-ai-row-r1"));
  const teks = (await screen.findAllByText(/Tanggal penjualan/))[0].textContent.replace(/\u00A0/g, " ");
  expect(teks).toBe("Tanggal penjualan: 12 Des 2026, 11 Des 2026, 10 Des 2026");
});

test("konfirmasi menghitung jatah harian: jurnal kecil sesudah jatah habis juga diajukan", async () => {
  const usulan = (n) => ({ ...row, row_id: `k${n}`, status: "usulan", options: undefined, amount: -90000, confidence: 0.95, lines: [{ coa_id: "b", dr: 90000, cr: 0 }] });
  mockPost.mockImplementation(() => ok({ analysis_id: "an", rows: [1, 2, 3].map(usulan),
    batas_langsung: { per_jurnal: 100000, per_hari: 500000, sisa_hari_ini: 140000 },
    ringkasan: { baris: 3, sudah_cocok: 0, usulan: 3, pilihan: 0, belum: 0, persen_tertangani: 100 } }));
  render(<><AIReconPanel sessionId="s1" open onOpenChange={() => {}} /><ConfirmDialogHost /></>);
  await screen.findByTestId("br-ai-row-k1");
  await waitFor(() => expect(screen.getByTestId("br-ai-apply")).toBeEnabled());
  fireEvent.click(screen.getByTestId("br-ai-apply"));
  const teks = (await screen.findByTestId("br-ai-apply-dialog")).textContent.replace(/\u00A0/g, " ");
  expect(teks).toContain("2 jurnal diajukan dulu");
  expect(teks).toMatch(/sisa Rp ?140\.000 dari Rp ?500\.000/);
});
