/** Isian angka format Indonesia (UAT M-230): 3500000 tampil "3.500.000" saat diketik, angka lama terblok saat kotak
 *  diketuk (ketikan pertama menggantikannya), dan nilai 0/kosong tampil kosong dengan petunjuk — bukan "0"/"1" yang
 *  mudah tersambung menjadi 10 kali lipat.
 *
 *  - <MoneyInput>  uang & hitungan: titik = pemisah ribuan (titik yang diketik diabaikan), koma = desimal. Hitungan
 *                  bulat: `decimals={0}`.
 *  - <QtyInput>    jumlah barang: titik yang DIKETIK dianggap koma desimal (papan ketik HP sering hanya punya titik),
 *                  jadi 2.5 → 2,5 dan tidak pernah menjadi 25. "1.500" bisa 1500 atau 1,5 → ditanyakan di bawah kotaknya;
 *                  sampai dipilih nilainya kosong dan tombol lain (Simpan) ditahan — `useAnswerFirst`.
 *
 *  Pengganti langsung <Input type="number">: `value` angka atau teks angka, `onValueChange(teks)` memberi teks angka
 *  baku ("3500000", "2.5", "" bila kosong) — sama dengan `e.target.value` dulu. Minus tidak dibuang diam-diam; layar yang
 *  menolaknya. `components/ui/input.jsx` tidak diubah.
 */
import { forwardRef, useLayoutEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { QUESTION, useAnswerFirst } from "@/hooks/useAnswerFirst";
import { cn } from "@/lib/utils";

const DIGIT = /[\d,-]/;
const group = (digits) => digits.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+$)/g, ".");

/** Teks layar (koma desimal, titik ribuan) → rapi sesuai jumlah desimal. */
function tidy(text, decimals) {
  const minus = text.trim().startsWith("-") ? "-" : "";
  const [int, ...rest] = text.replace(/[^\d,]/g, "").split(",");
  const dec = rest.join("").slice(0, decimals);
  if (!int && !rest.length) return minus;
  return `${minus}${group(int || "0")}${rest.length && decimals > 0 ? `,${dec}` : ""}`;
}

/** Teks layar → teks angka baku untuk state/kiriman ("" bila belum ada angkanya). */
export function rawNumber(text) {
  const raw = text.replace(/\./g, "").replace(",", ".").replace(/\.$/, "");
  return raw === "-" ? "" : raw;
}

/** Angka atau teks angka baku → teks layar. 0 dan kosong → "". */
export function formatNumberText(value, decimals = 2) {
  if (value === "" || value == null || !Number.isFinite(Number(value)) || Number(value) === 0) return "";
  const s = typeof value === "number" ? String(Number(value.toFixed(decimals))) : String(value);
  return tidy(s.replace(".", ","), decimals);
}

/** Tempelan / isian sekaligus: "Rp 3.500.000", "3500000", "3,500,000.50", "2.5" → teks berkoma desimal. */
function normalizePaste(text) {
  const dots = (text.match(/\./g) || []).length;
  const commas = (text.match(/,/g) || []).length;
  const swap = (t) => t.replace(/,/g, "").replace(".", ",");
  if (dots && commas) return text.lastIndexOf(".") > text.lastIndexOf(",") ? swap(text) : text;
  if (commas > 1) return text.replace(/,/g, "");
  if (dots === 1 && !/\.\d{3}$/.test(text)) return swap(text);
  return text;
}

/** "1,500" yang komanya berasal dari titik: ribuan atau desimal? → {ribuan: "1500", desimal: "1.5"}; null bila jelas. */
function twoReadings(text) {
  const m = /^([1-9]\d{0,2})[.,](\d{3})$/.exec(text.trim());
  return m && { ribuan: m[1] + m[2], desimal: String(Number(`${m[1]}.${m[2]}`)) };
}

const sameNumber = (a, b) => (a === "" || b === "" || a == null || b == null
  ? (a ?? "") === (b ?? "") : Number(a) === Number(b));

const NumberInput = forwardRef(function NumberInput(
  { value, onValueChange, decimals = 2, dotIsDecimal = false, className, onFocus, onBlur, onMouseUp, placeholder = "0", ...props }, outerRef,
) {
  const ref = useRef(null);
  // Teks yang sedang diketik (mis. "2," — belum punya bentuk angka). dot = komanya berasal dari titik; ask = dua bacaan.
  const [draft, setDraft] = useState(null);
  const caret = useRef(null);                       // {right: jumlah angka di kanan kursor} — dipulihkan sesudah titik ribuan bergeser
  const fresh = useRef(false);                      // baru diketuk: blok seluruh isi
  const ask = draft?.ask && !Number(value) ? draft.ask : null;
  const shown = draft && (ask || sameNumber(draft.raw, value)) ? draft.text : formatNumberText(value, decimals);
  useAnswerFirst(ask ? shown : null, ref);

  useLayoutEffect(() => {
    const el = ref.current;
    if (caret.current == null || !el || document.activeElement !== el) return;
    let pos = el.value.length;
    for (let n = caret.current.right; n > 0 && pos > 0; pos -= 1) if (DIGIT.test(el.value[pos - 1])) n -= 1;
    if (!caret.current.forward && el.value[pos - 1] === ".") pos -= 1;   // Backspace tidak tersangkut di titik ribuan
    caret.current = null;
    el.setSelectionRange(pos, pos);
  });

  const change = (e) => {
    const el = e.target;
    let next = el.value;
    const how = e.nativeEvent?.inputType || "";
    // Lebih dari satu huruf sekaligus (saran papan klip HP, dikte, isi otomatis) = tempelan: "2.5" utuh tidak menjadi 25.
    const whole = how === "insertText" && (e.nativeEvent.data || "").length > 1;
    const typed = !whole && /^(insertText|insertCompositionText|delete)/.test(how);
    const at = el.selectionStart ?? next.length;
    let dot = false;
    if (!typed) {
      dot = dotIsDecimal && decimals > 0 && !!twoReadings(next) && next.includes(".");
      if (!dot) next = normalizePaste(next);
    } else if (ask) {
      if (at === next.length && next.length > shown.length) {
        if (!/[.,]/.test(next[at - 1])) { setDraft({ ...draft }); return; }        // angka ke-4 di belakang titik: tetap ditanya
        next = ask.ribuan + (next[at - 1] === "," ? "," : "");                     // "1.500." / "1.500," → jelas ribuan
      } else { next = next.replace(".", ","); dot = next.includes(","); }
    } else if (next[at - 1] === "." && next.length > shown.length) {   // titik yang baru diketik
      dot = dotIsDecimal && decimals > 0 && !shown.includes(",");
      next = next.slice(0, at - 1) + (dot ? "," : "") + next.slice(at);
    } else dot = !!draft?.dot && next.includes(",");
    const readings = dot ? twoReadings(next) : null;
    if (readings) {
      caret.current = { right: 0, forward: false };
      setDraft({ text: next.trim().replace(",", "."), raw: "", dot, ask: readings });
      onValueChange?.("");
      return;
    }
    const text = tidy(next, decimals);
    caret.current = { right: typed ? [...el.value.slice(at)].filter((c) => DIGIT.test(c)).length : 0, forward: how === "deleteContentForward" };
    const raw = rawNumber(text);
    setDraft({ text, raw, dot });
    onValueChange?.(raw);
  };
  const selectAll = (el) => { try { el.setSelectionRange(0, el.value.length); } catch (_) { /* kotak sudah hilang */ } };

  const input = (
    <Input
      {...props}
      {...(ask ? { "aria-invalid": true } : null)}
      ref={(el) => { ref.current = el; if (typeof outerRef === "function") outerRef(el); else if (outerRef) outerRef.current = el; }}
      type="text"
      inputMode="decimal"
      autoComplete="off"
      value={shown}
      placeholder={placeholder}
      onChange={change}
      onFocus={(e) => { fresh.current = true; selectAll(e.target); onFocus?.(e); }}
      onMouseUp={(e) => {
        // Ketukan pertama menaruh kursor di tengah angka SESUDAH `focus` → blok lagi, kecuali pengguna memang memblok sebagian.
        const el = e.currentTarget;
        if (fresh.current && el.selectionStart === el.selectionEnd) { e.preventDefault(); selectAll(el); }
        fresh.current = false;
        onMouseUp?.(e);
      }}
      onBlur={(e) => { fresh.current = false; setDraft((d) => (d?.ask ? d : null)); onBlur?.(e); }}
      className={cn("text-right tabular-nums", ask && "border-destructive", className)}
    />
  );
  if (!dotIsDecimal) return input;
  const pick = (raw) => { setDraft(null); onValueChange?.(raw); ref.current?.focus(); };
  return (
    <Popover open={!!ask}>
      <PopoverAnchor asChild>{input}</PopoverAnchor>
      {ask && (
        <PopoverContent align="end" className="w-auto p-3 space-y-2" aria-label="Pastikan jumlahnya" {...QUESTION}
          onOpenAutoFocus={(e) => e.preventDefault()} onCloseAutoFocus={(e) => e.preventDefault()}>
          <p className="text-xs" role="alert">&ldquo;{shown}&rdquo; bisa dibaca dua cara. Maksudnya:</p>
          <div className="flex gap-2">
            <Button type="button" size="sm" variant="outline" data-testid="qty-read-thousands" onClick={() => pick(ask.ribuan)}>{ask.ribuan}</Button>
            <Button type="button" size="sm" variant="outline" data-testid="qty-read-decimal" onClick={() => pick(ask.desimal)}>{ask.desimal.replace(".", ",")}</Button>
          </div>
        </PopoverContent>
      )}
    </Popover>
  );
});

export const MoneyInput = NumberInput;
export const QtyInput = forwardRef(function QtyInput({ decimals = 3, placeholder = "Jumlah", ...props }, ref) {
  return <NumberInput ref={ref} decimals={decimals} placeholder={placeholder} dotIsDecimal {...props} />;
});
export default NumberInput;
