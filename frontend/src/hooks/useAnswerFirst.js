/** Selama isian jumlah masih bertanya ("1.500" = 1500 atau 1,5?) nilainya kosong bagi layar. Tombol lain ditahan dulu
 *  dengan penjelasan, supaya Simpan tidak mencatatnya sebagai kosong. Yang tetap jalan: jawabannya, isian lain (juga
 *  memilih dari daftar saran), tautan, tombol keluar (Batal/Tutup), dan jendela konfirmasi "Buang perubahan?" yang
 *  menutupi pertanyaannya.
 */
import { useEffect } from "react";
import { toast } from "sonner";

/** Penanda jendela pertanyaannya; isi `data-*` di PopoverContent. */
export const QUESTION = { "data-qty-question": "" };
/** Masih ada jumlah yang belum dijawab? Untuk panel yang menutup sendiri saat diketuk di luar. */
export const hasOpenQuestion = () => !!document.querySelector("[data-qty-question]");

const FIELD = "[role=combobox],[role=option],[role=checkbox],[role=radio],[role=switch]";
/** Di luar jangkauan penahan: pertanyaannya sendiri, daftar saran (`SuggestPopover`), dan jendela `confirmDialog`. */
const FREE = "[data-qty-question],[data-suggestions],[data-confirm]";
const LEAVE = /^(batal|tutup|kembali|close)$/i;

export function useAnswerFirst(text, inputRef) {
  useEffect(() => {
    if (!text) return undefined;
    const hold = (e) => {
      const el = e.type === "click" ? e.target.closest?.("button,[role=button],[role=menuitem]") : e.target;
      if (!el || el.closest(FREE) || el.matches(FIELD)) return;
      if (LEAVE.test((el.getAttribute("aria-label") || el.textContent || "").trim())) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      inputRef.current?.scrollIntoView?.({ block: "center" });
      inputRef.current?.focus();
      toast.error(`Pilih dulu maksud "${text}" di kotak jumlah`, { id: "qty-question" });
    };
    document.addEventListener("click", hold, true);
    document.addEventListener("submit", hold, true);
    return () => { document.removeEventListener("click", hold, true); document.removeEventListener("submit", hold, true); };
  }, [text, inputRef]);
}
