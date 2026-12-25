/** Kotak ketik + daftar saran di bawahnya (ItemAutocomplete, VendorAutocomplete). M-130: daftar dirender lewat portal,
 *  jadi tidak terpotong kartu, tabel, atau dialog (`truncate`, `overflow-hidden`) — dulu di HP daftarnya tidak terlihat
 *  dan orang mengetik nama bebas. */
import { useEffect, useRef } from "react";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

const keepFocus = (e) => e.preventDefault(); // fokus tetap di kotak ketik
const ownScroll = (e) => e.stopPropagation(); // Dialog mengunci gulir di luar dirinya; daftar ini tetap bisa digulir

/** open = daftar tampil; onClose dipanggil saat menekan/berpindah fokus ke luar kotak & daftarnya, atau Esc. */
export default function SuggestPopover({ open, onClose, input, children, className, label, testId }) {
  const anchorRef = useRef(null);
  const listRef = useRef(null);

  // Tetap didengar walau daftar belum tampil: saran yang baru tiba setelah pemakai pindah tidak boleh muncul
  useEffect(() => {
    const onDown = (e) => {
      if (!anchorRef.current?.contains(e.target) && !listRef.current?.contains(e.target)) onClose();
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [onClose]);

  return (
    <Popover open={open} onOpenChange={(o) => !o && onClose()}>
      <PopoverAnchor asChild>
        <div ref={anchorRef} className={cn("relative", className)}>{input}</div>
      </PopoverAnchor>
      <PopoverContent ref={listRef} align="start" collisionPadding={8} aria-label={label}
        onOpenAutoFocus={keepFocus} onCloseAutoFocus={keepFocus} onWheel={ownScroll} onTouchMove={ownScroll}
        onInteractOutside={(e) => { if (anchorRef.current?.contains(e.target)) e.preventDefault(); }}
        className="w-[max(var(--radix-popover-trigger-width),16rem)] max-w-[calc(100vw-1rem)] max-h-[min(20rem,var(--radix-popover-content-available-height))] overflow-y-auto overscroll-contain p-0"
        data-suggestions="" data-testid={testId}>
        {children}
      </PopoverContent>
    </Popover>
  );
}
