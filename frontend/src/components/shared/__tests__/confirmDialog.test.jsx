/** Klik ganda pada tombol dialog: klik keduanya tidak boleh menekan tombol lain di layar di bawahnya. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ConfirmDialogHost, confirmDialog } from "../confirmDialog";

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
