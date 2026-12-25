/** Isian angka (UAT M-230): titik ribuan saat mengetik, 0 tampil kosong, angka lama terblok saat diketuk. */
import { useState } from "react";
import { act, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { MoneyInput, QtyInput, formatNumberText, rawNumber } from "../NumberInput";
import SuggestPopover from "../SuggestPopover";
import { ConfirmDialogHost, confirmDialog } from "../confirmDialog";

const mockGalat = jest.fn();
jest.mock("sonner", () => ({ toast: { error: (...a) => mockGalat(...a) } }));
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

test("jumlah 1.500 yang diketik ditanyakan: tidak diam-diam menjadi 1,5", () => {
  const { rerender } = render(<Uji Kotak={QtyInput} />);
  act(() => kotak().focus());
  ketik("1.50");
  expect(lihat).toHaveBeenLastCalledWith("1.50");
  ketik("0");
  expect(kotak()).toHaveValue("1.500");
  expect(kotak()).toHaveAttribute("aria-invalid", "true");
  expect(lihat).toHaveBeenLastCalledWith("");             // sampai dipilih, layar menganggapnya belum diisi
  ketik("0");                                              // angka ke-4 tidak meloloskan 1,5
  expect(lihat).toHaveBeenLastCalledWith("");
  fireEvent.blur(kotak());
  expect(kotak()).toHaveValue("1.500");                    // pindah kotak tidak menghapus pertanyaannya
  fireEvent.click(screen.getByTestId("qty-read-thousands"));
  expect(lihat).toHaveBeenLastCalledWith("1500");
  expect(kotak()).toHaveValue("1.500");
  expect(kotak()).not.toHaveAttribute("aria-invalid", "true");
  expect(screen.queryByTestId("qty-read-thousands")).toBeNull();

  rerender(<Uji key="b" Kotak={QtyInput} decimals={2} />);  // dua desimal: angka ketiga tidak boleh sekadar dibuang
  act(() => kotak().focus());
  ketik("12.500");
  expect(kotak()).toHaveValue("12.500");
  fireEvent.click(screen.getByTestId("qty-read-decimal"));
  expect(lihat).toHaveBeenLastCalledWith("12.5");
  expect(kotak()).toHaveValue("12,5");
});

test("selama jumlah masih ditanyakan, Simpan ditahan dengan penjelasan; isian lain dan Batal tetap jalan", () => {
  const [simpan, batal, kirim, pilih] = [jest.fn(), jest.fn(), jest.fn((e) => e.preventDefault()), jest.fn()];
  render(<form onSubmit={kirim}><Uji Kotak={QtyInput} />
    <button type="button" onClick={simpan}>Simpan</button><button type="button" onClick={batal}>Batal</button>
    <button type="button" role="combobox" aria-expanded="false" aria-controls="x" onClick={pilih}>Bahan</button></form>);
  act(() => kotak().focus());
  ketik("1.500");
  fireEvent.click(screen.getByText("Simpan"));
  fireEvent.submit(kotak().form);
  expect(simpan).not.toHaveBeenCalled();
  expect(kirim).not.toHaveBeenCalled();
  expect(mockGalat).toHaveBeenLastCalledWith(expect.stringContaining("1.500"), expect.anything());
  expect(kotak()).toHaveFocus();
  fireEvent.click(screen.getByText("Batal"));
  fireEvent.click(screen.getByText("Bahan"));
  expect([batal.mock.calls.length, pilih.mock.calls.length]).toEqual([1, 1]);
  fireEvent.click(screen.getByTestId("qty-read-thousands"));
  fireEvent.click(screen.getByText("Simpan"));
  fireEvent.submit(kotak().form);
  expect([simpan.mock.calls.length, kirim.mock.calls.length]).toEqual([1, 1]);
});

test("selama jumlah masih ditanyakan, saran barang tetap bisa dipilih dan Buang perubahan tetap jalan", async () => {
  const pilih = jest.fn();
  render(<><Uji Kotak={QtyInput} /><ConfirmDialogHost />
    <SuggestPopover open onClose={() => {}} label="Saran" input={<input aria-label="barang" />}>
      <button type="button" onClick={pilih}>Telur Ayam Negeri</button></SuggestPopover></>);
  act(() => kotak().focus());
  ketik("1.500");
  mockGalat.mockClear();
  fireEvent.click(screen.getByText("Telur Ayam Negeri"));
  expect(pilih).toHaveBeenCalledTimes(1);
  let jawab;
  await act(async () => { confirmDialog({ title: "Buang perubahan?", confirmText: "Buang perubahan" }).then((v) => { jawab = v; }); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Buang perubahan" })); });
  expect(jawab).toBe(true);
  expect(mockGalat).not.toHaveBeenCalled();
});

test("jumlah: yang tidak meragukan tidak ditanya", () => {
  const { rerender } = render(<Uji Kotak={QtyInput} />);
  const coba = (teks, layar, nilai, props = {}) => {
    rerender(<Uji key={teks + layar} Kotak={QtyInput} {...props} />);
    act(() => kotak().focus());
    ketik(teks);
    expect([kotak().value, lihat.mock.calls.at(-1)[0]]).toEqual([layar, nilai]);
    expect(screen.queryByTestId("qty-read-thousands")).toBeNull();
  };
  coba("1,500", "1,500", "1.500");                         // koma = desimal, jelas
  coba("0.125", "0,125", "0.125");
  coba("1500", "1.500", "1500");
  coba("1.500.000", "1.500.000", "1500000");
  coba("1.500,5", "1.500,5", "1500.5");
  coba("1.500", "1.500", "1500", { decimals: 0 });
  coba("1.250", "1.250", "1250", { Kotak: MoneyInput });
});

test("jumlah: menghapus satu angka dari 1.500 kembali jelas, mengetiknya lagi ditanya lagi", () => {
  render(<Uji Kotak={QtyInput} />);
  act(() => kotak().focus());
  ketik("1.500");
  hapus();
  expect([kotak().value, lihat.mock.calls.at(-1)[0]]).toEqual(["1,50", "1.50"]);
  ketik("0");
  expect(lihat).toHaveBeenLastCalledWith("");
  expect(screen.getByTestId("qty-read-decimal")).toHaveTextContent("1,5");
  fireEvent.change(kotak(), { target: { value: "2.750" } });   // tempelan yang sama meragukannya
  expect(kotak()).toHaveValue("2.750");
  expect(screen.getByTestId("qty-read-thousands")).toHaveTextContent("2750");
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
