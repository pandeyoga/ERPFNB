/** Klik ganda pada tombol dialog: klik keduanya tidak boleh menekan tombol lain di layar di bawahnya. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ConfirmDialogHost, confirmDialog, promptDialog } from "../confirmDialog";

test("klik kedua dari klik ganda diabaikan, klik baru tetap jalan", async () => {
  const below = jest.fn();
  render(<><button type="button" data-testid="di-bawah" onClick={below}>Posting</button><ConfirmDialogHost /></>);
  let answer;
  act(() => { confirmDialog({ title: "Setujui?", testId: "dlg" }).then((v) => { answer = v; }); });
  fireEvent.click(screen.getByTestId("dlg-confirm"), { detail: 1 });
  await act(async () => {});
  expect(answer).toBe(true);
  fireEvent.click(screen.getByTestId("di-bawah"), { detail: 2 });
  expect(below).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("di-bawah"), { detail: 1 });
  expect(below).toHaveBeenCalledTimes(1);
});

test("alasan yang terlalu pendek: dialog tetap terbuka, isiannya utuh, dan batasnya tertulis", async () => {
  render(<ConfirmDialogHost />);
  let answer = "belum";
  act(() => { promptDialog({ title: "Batalkan insentif?", label: "Alasan", minLength: 5, testId: "dlg" }).then((v) => { answer = v; }); });
  expect(screen.getByTestId("dlg")).toHaveTextContent("Minimal 5 huruf");
  fireEvent.change(screen.getByTestId("dlg-input"), { target: { value: "ya   " } });
  expect(screen.getByTestId("dlg-confirm")).toBeDisabled();
  expect(screen.getByTestId("dlg-input")).toHaveValue("ya   ");
  fireEvent.change(screen.getByTestId("dlg-input"), { target: { value: "salah angka" } });
  fireEvent.click(screen.getByTestId("dlg-confirm"));
  await act(async () => {});
  expect(answer).toBe("salah angka");
});
