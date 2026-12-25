/** Isian angka (UAT M-230): titik ribuan saat mengetik, 0 tampil kosong, angka lama terblok saat diketuk. */
import { useState } from "react";
import { act, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { MoneyInput, QtyInput, formatNumberText, rawNumber } from "../NumberInput";

const lihat = jest.fn();
function Uji({ Kotak = MoneyInput, awal = "", ...props }) {
  const [v, setV] = useState(awal);
  return <Kotak aria-label="kotak" value={v} onValueChange={(x) => { lihat(x); setV(x); }} {...props} />;
}
const kotak = () => screen.getByLabelText("kotak");
/** Tiru satu ketukan papan ketik di posisi kursor (blokir diganti), seperti peristiwa `input` peramban. */
function ketik(huruf) {
  const el = kotak();
  for (const h of huruf) {
    const [a, b] = [el.selectionStart, el.selectionEnd];
    const next = el.value.slice(0, a) + h + el.value.slice(b);
    const ev = createEvent.input(el, { target: { value: next }, inputType: "insertText" });
    el.setSelectionRange(a + 1, a + 1);
    fireEvent(el, ev);
  }
}
function hapus() {
  const el = kotak();
  const [a, b] = [el.selectionStart, el.selectionEnd];
  const from = a === b ? a - 1 : a;
  const ev = createEvent.input(el, { target: { value: el.value.slice(0, from) + el.value.slice(b) }, inputType: "deleteContentBackward" });
  el.setSelectionRange(from, from);
  fireEvent(el, ev);
}
beforeEach(() => lihat.mockClear());

test("mengetik 3500000 tampil 3.500.000 dan menyimpan angka baku", () => {
  render(<Uji awal={0} />);
  expect(kotak()).toHaveValue("");                       // 0 bawaan = kosong dengan petunjuk
  expect(kotak()).toHaveAttribute("placeholder", "0");
  act(() => kotak().focus());
  ketik("3500000");
  expect(kotak()).toHaveValue("3.500.000");
  expect(lihat).toHaveBeenLastCalledWith("3500000");
});

test("angka lama terblok saat diketuk: ketikan mengganti, bukan menyambung", () => {
  render(<Uji Kotak={QtyInput} awal={1} />);
  const el = kotak();
  act(() => el.focus());
  el.setSelectionRange(1, 1);                            // peramban menaruh kursor sesudah focus
  fireEvent.mouseUp(el);
  expect([el.selectionStart, el.selectionEnd]).toEqual([0, 1]);
  ketik("5");
  expect(el).toHaveValue("5");
  expect(lihat).toHaveBeenLastCalledWith("5");
});

test("jumlah: titik papan ketik HP = koma desimal, 2.5 tidak menjadi 25", () => {
  render(<Uji Kotak={QtyInput} />);
  act(() => kotak().focus());
  ketik("2.");
  expect(kotak()).toHaveValue("2,");
  ketik("5");
  expect(kotak()).toHaveValue("2,5");
  expect(lihat).toHaveBeenLastCalledWith("2.5");
  fireEvent.blur(kotak());
  expect(kotak()).toHaveValue("2,5");
});

test("beberapa huruf sekaligus (saran papan klip HP): 2.5 dan 2,5 tetap 2,5", () => {
  render(<Uji Kotak={QtyInput} />);
  const sekaligus = (data) => fireEvent(kotak(), createEvent.input(kotak(), { target: { value: data }, inputType: "insertText", data }));
  for (const teks of ["2.5", "2,5"]) {
    sekaligus(teks);
    expect(kotak()).toHaveValue("2,5");
    expect(lihat).toHaveBeenLastCalledWith("2.5");
    sekaligus("7");
  }
});

test("uang: titik yang diketik diabaikan; menghapus dan menyisip di tengah tetap benar", () => {
  render(<Uji />);
  const el = kotak();
  act(() => el.focus());
  ketik("3.500.000");
  expect(el).toHaveValue("3.500.000");
  hapus();
  expect(el).toHaveValue("350.000");
  expect(lihat).toHaveBeenLastCalledWith("350000");
  el.setSelectionRange(4, 4);                            // tepat sesudah titik ribuan
  hapus();                                               // menghapus titik: angka tetap, kursor melewati titik
  expect(el).toHaveValue("350.000");
  hapus();
  expect(lihat).toHaveBeenLastCalledWith("35000");
  ketik("9");
  expect(el).toHaveValue("359.000");
  expect(el.selectionStart).toBe(3);
});

test("tempel dan nilai dari server", () => {
  render(<Uji awal={100000.5} />);
  expect(kotak()).toHaveValue("100.000,5");
  const tempel = (v) => { fireEvent.change(kotak(), { target: { value: v } }); return [kotak().value, lihat.mock.calls.at(-1)[0]]; };
  expect(tempel("Rp 3.500.000")).toEqual(["3.500.000", "3500000"]);
  expect(tempel("1000000")).toEqual(["1.000.000", "1000000"]);
  expect(tempel("1,500,000.25")).toEqual(["1.500.000,25", "1500000.25"]);
  expect(tempel("2.5")).toEqual(["2,5", "2.5"]);
  expect(tempel("-3")).toEqual(["-3", "-3"]);            // minus terlihat, ditolak layarnya — tidak menjadi 3
  expect(tempel("")).toEqual(["", ""]);
});

test("format & angka baku", () => {
  expect(formatNumberText("0")).toBe("");
  expect(formatNumberText(null)).toBe("");
  expect(formatNumberText(110000000)).toBe("110.000.000");
  expect(formatNumberText("0.125", 3)).toBe("0,125");
  expect(rawNumber("1.500,50")).toBe("1500.50");
});
