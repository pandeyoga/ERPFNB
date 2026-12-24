/**
 * Setelah toko baru ditambah (atau diaktifkan lagi): pengguna yang semula mencakup semua toko tidak lagi tingkat Group —
 * Kas & Bank menjadi Rp 0 dan Cockpit gagal dimuat (uji lapangan IJ no. 2). Admin memilih siapa yang diberi akses; tidak
 * ada yang otomatis. Penyimpanan memakai PATCH /admin/users/{id} yang sama dengan layar Pengguna (izin, aturan, audit).
 * `review` = `meta.access_review` dari server: { outlet_id, count, can_grant, users | ask }.
 */
import { useEffect, useState } from "react";
import { toast } from "sonner";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

const SHOWN = 5;     // baris yang muat tanpa menggulir

export default function OutletAccessDialog({ review, outlet, onClose }) {
  const [picked, setPicked] = useState([]);
  const [done, setDone] = useState([]);
  const [errors, setErrors] = useState({});
  const [saving, setSaving] = useState(false);
  useEffect(() => { setPicked([]); setDone([]); setErrors({}); }, [review]);
  if (!review) return null;

  const users = (review.users || []).filter((u) => !done.includes(u.id));
  const name = outlet?.name || "toko ini";
  const toggle = (id) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));

  const grant = async () => {
    setSaving(true);
    const ok = [], failed = {};
    for (const id of picked) {
      try {
        // daftar toko terbaru dibaca dulu supaya perubahan admin lain tidak tertimpa
        const u = unwrap(await api.get(`/admin/users/${id}`));
        const brands = u.brand_ids || [];
        await api.patch(`/admin/users/${id}`, {
          outlet_ids: [...new Set([...(u.outlet_ids || []), review.outlet_id])],
          ...(outlet?.brand_id && !brands.includes(outlet.brand_id) ? { brand_ids: [...brands, outlet.brand_id] } : {}),
        });
        ok.push(id);
      } catch (e) { failed[id] = unwrapError(e); }
    }
    setSaving(false);
    if (ok.length) toast.success(`${ok.length} pengguna diberi akses ke ${name}`);
    if (!Object.keys(failed).length) return onClose();
    setDone((d) => [...d, ...ok]);
    setPicked([]);
    return setErrors(failed);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !saving && onClose()}>
      <DialogContent className="max-w-lg" onInteractOutside={(e) => e.preventDefault()} data-testid="outlet-access-dialog">
        <DialogHeader>
          <DialogTitle>Siapa yang perlu melihat {name}?</DialogTitle>
          <DialogDescription>
            {review.count} pengguna sebelumnya bisa melihat semua toko. Tanpa akses ke {name}, mereka tidak bisa melihat
            angka gabungan: Kas &amp; Bank kosong dan laporan Group ditolak.
          </DialogDescription>
        </DialogHeader>
        {review.can_grant ? (
          <>
            <p className="text-sm text-muted-foreground">
              Centang yang memang bertugas untuk semua toko, misalnya finance dan pemilik. Kasir dan staf toko lain tidak perlu.
            </p>
            {users.length > SHOWN && (
              <p className="text-xs text-muted-foreground" data-testid="outlet-access-more">{users.length} pengguna. Gulir daftar ini untuk melihat semuanya.</p>
            )}
            <ul className="max-h-72 space-y-1 overflow-y-auto rounded-lg border border-border p-1">
              {users.map((u) => (
                <li key={u.id}>
                  <label className="flex items-start gap-3 rounded-lg px-2 py-2 text-sm hover:bg-muted/50">
                    <Checkbox checked={picked.includes(u.id)} onCheckedChange={() => toggle(u.id)} disabled={saving}
                      className="mt-0.5" data-testid={`outlet-access-user-${u.id}`} />
                    <span className="min-w-0">
                      <span className="block font-medium">{u.full_name}</span>
                      <span className="block text-xs text-muted-foreground">{u.roles.join(", ") || "Belum punya peran"}</span>
                      {errors[u.id] && <span className="block text-xs text-destructive" role="alert">Gagal: {errors[u.id]}</span>}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="text-sm" data-testid="outlet-access-ask">
            Anda tidak bisa memberi akses toko ini. Minta {review.ask?.length ? review.ask.join(" atau ") : "Super Admin"} membuka
            Admin › Pengguna, lalu mencentang {name} untuk pengguna yang bertugas di semua toko.
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={saving} data-testid="outlet-access-later">
            {review.can_grant ? "Nanti" : "Mengerti"}
          </Button>
          {review.can_grant && (
            <Button onClick={grant} disabled={saving || !picked.length} data-testid="outlet-access-grant">
              {saving ? "Menyimpan…" : `Beri akses${picked.length ? ` (${picked.length})` : ""}`}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
