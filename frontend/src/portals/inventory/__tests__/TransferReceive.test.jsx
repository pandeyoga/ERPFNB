/** Terima kiriman antar toko (M-196, M-197): yang kurang wajib beralasan berapa pun nilainya; di atas batas menunggu manajer gudang. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ReceiveDialog, ShortageCard } from "../TransferReceive";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: (...a) => mockPost(...a) }, unwrap: (r) => r?.data?.data ?? null }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const TRF = { id: "t1", doc_no: "TRF-1", from_outlet_name: "Toko A", to_outlet_name: "Toko B", shortage_limit_idr: 500000,
  lines: [{ item_id: "i1", item_name: "Kopi", unit: "kg", qty: 10, total_cost: 2000000, qty_short: 4 }] };
const klik = (id) => act(async () => { fireEvent.click(screen.getByTestId(id)); });
const isi = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
beforeEach(() => mockPost.mockReset().mockResolvedValue({ data: {} }));

const buka = () => { const onDone = jest.fn(); render(<ReceiveDialog transfer={TRF} open onClose={() => {}} onDone={onDone} />); return onDone; };

test("diterima lengkap: jumlahnya dihitung sendiri (mulai kosong), tanpa alasan", async () => {
  const onDone = buka();
  expect(screen.getByTestId("trf-receive-qty-0")).toHaveValue("");
  expect(screen.getByTestId("trf-receive-dialog")).toHaveTextContent("Dikirim 10 kg");
  expect(screen.getByTestId("trf-receive-confirm")).toBeDisabled();
  isi("trf-receive-qty-0", "10");
  expect(screen.queryByTestId("trf-short-reason")).toBeNull();
  await klik("trf-receive-confirm");
  expect(mockPost).toHaveBeenCalledWith("/inventory/transfers/t1/receive", { lines: [{ line_index: 0, qty_received: 10 }] });
  expect(onDone).toHaveBeenCalled();
});

test("kurang tepat di batas: alasan wajib, langsung dicatat rugi", async () => {
  buka();
  isi("trf-receive-qty-0", "7,5");
  expect(screen.getByTestId("trf-receive-confirm")).toBeDisabled();
  expect(screen.getByTestId("trf-receive-dialog")).toHaveTextContent("dicatat sebagai kerugian");
  isi("trf-short-reason", "tumpah di jalan");
  await klik("trf-receive-confirm");
  expect(mockPost.mock.calls[0][1]).toEqual({ lines: [{ line_index: 0, qty_received: 7.5 }], shortage_reason: "tumpah di jalan" });
});

test("kurang di atas batas: layar menyebut batas dan siapa yang memutus", () => {
  buka();
  isi("trf-receive-qty-0", "7");
  expect(screen.getByTestId("trf-receive-dialog")).toHaveTextContent(/600\.000, di atas batas .*500\.000: manajer gudang memutus dulu/);
});

test("melebihi yang dikirim ditahan", () => {
  buka();
  isi("trf-receive-qty-0", "11");
  expect(screen.getByTestId("trf-receive-problem")).toHaveTextContent("melebihi yang dikirim");
  expect(screen.getByTestId("trf-receive-confirm")).toBeDisabled();
});

test("kartu kekurangan: manajer gudang menyetujui", async () => {
  const onChanged = jest.fn();
  render(<><ShortageCard onChanged={onChanged} transfer={{ ...TRF, shortage_status: "awaiting_approval", shortage_value: 800000, shortage_reason: "hilang",
    viewer: { shortage: { can_approve: true, can_reject: true } } }} /><ConfirmDialogHost /></>);
  expect(screen.getByTestId("trf-shortage-card")).toHaveTextContent("800.000");
  await klik("trf-short-approve");
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Setujui" }).pop()); });
  expect(mockPost).toHaveBeenCalledWith("/inventory/transfers/t1/shortage/approve", {});
  expect(onChanged).toHaveBeenCalled();
});

test("ditolak: penerima mengisi yang ketemu, sisanya tetap wajib beralasan", async () => {
  render(<ShortageCard onChanged={() => {}} transfer={{ ...TRF, shortage_status: "rejected", shortage_value: 800000, viewer: { can_fix: ["destination"] } }} />);
  await klik("trf-fix-destination");
  isi("trf-fix-qty-0", "3");
  expect(screen.getByTestId("trf-fix-confirm")).toBeDisabled();
  isi("trf-short-reason", "1 kg memang hilang");
  await klik("trf-fix-confirm");
  expect(mockPost).toHaveBeenCalledWith("/inventory/transfers/t1/shortage/fix", { side: "destination", lines: [{ line_index: 0, qty: 3 }], reason: "1 kg memang hilang" });
});
