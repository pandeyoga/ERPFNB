/** Foto struk (UAT M-242): gagal unggah diberitahukan & bisa diulang; dihapus → form tidak menyimpan struk lama. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ReceiptCapture from "../ReceiptCapture";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: (...a) => mockPost(...a) }, unwrap: (r) => r.data.data, unwrapError: (e) => e.message }));
jest.mock("@/lib/logger", () => ({ logger: { warn: () => {} } }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const pilih = async () => {
  const f = new File(["x"], "struk.png", { type: "image/png" });
  await act(async () => { fireEvent.change(screen.getByTestId("receipt-file-input"), { target: { files: [f] } }); });
};

test("gagal → pesan + unggah ulang; berhasil → induk menerima lampiran; dihapus → null", async () => {
  const onUploaded = jest.fn();
  const onBusyChange = jest.fn();
  mockPost.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: { data: { id: "a1", url: "/api/uploads/a1" } } });
  render(<ReceiptCapture onUploaded={onUploaded} onBusyChange={onBusyChange} sourceType="petty_cash" />);
  await pilih();
  await screen.findByTestId("receipt-upload-failed");
  expect(onUploaded).not.toHaveBeenCalled();
  expect(onBusyChange.mock.calls.map((c) => c[0])).toEqual([true, false]);
  await act(async () => { fireEvent.click(screen.getByTestId("receipt-retry")); });
  await waitFor(() => expect(onUploaded).toHaveBeenLastCalledWith({ id: "a1", url: "/api/uploads/a1" }));
  expect(screen.queryByTestId("receipt-upload-failed")).toBeNull();
  fireEvent.click(screen.getByTestId("receipt-clear"));
  expect(onUploaded).toHaveBeenLastCalledWith(null);
});

test("berkas yang tidak didukung → sebabnya tampil", async () => {
  render(<ReceiptCapture />);
  await act(async () => { fireEvent.change(screen.getByTestId("receipt-file-input"), { target: { files: [new File(["x"], "a.heic", { type: "image/heic" })] } }); });
  expect(screen.getByTestId("receipt-error")).toHaveTextContent("tidak didukung");
});
