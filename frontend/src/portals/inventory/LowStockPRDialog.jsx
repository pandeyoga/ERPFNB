/** Low Stock → PR untuk beberapa toko (M-134): ringkasan per toko dulu, lalu satu draft PR per toko. Toko yang gagal
 *  tetap di daftar dengan sebabnya dan bisa dicoba lagi tanpa membuat ulang PR yang sudah jadi. */
import { useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, AlertTriangle } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { fmtRp } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const cost = (it) => Number(it.last_unit_cost || 0);
const qty = (it) => it.suggested_reorder || 1;

export function groupByOutlet(items) {
  const groups = new Map();
  for (const it of items) {
    if (!groups.has(it.outlet_id)) groups.set(it.outlet_id, { outlet_id: it.outlet_id, outlet_name: it.outlet_name, items: [] });
    groups.get(it.outlet_id).items.push(it);
  }
  return [...groups.values()];
}

/** groups = hasil groupByOutlet saat dialog dibuka; onClose(adaPR) */
export default function LowStockPRDialog({ groups, onClose }) {
  const [result, setResult] = useState({});   // { [outlet_id]: { pr } | { error } }
  const [saving, setSaving] = useState(false);
  const todo = groups.filter((g) => !result[g.outlet_id]?.pr);
  const made = groups.length - todo.length;

  async function create() {
    setSaving(true);
    for (const g of todo) {
      let out;
      try {
        out = { pr: unwrap(await api.post("/procurement/prs", {
          outlet_id: g.outlet_id, source: "manual", status: "draft",
          notes: `Otomatis dari Low Stock — ${g.items.length} item perlu replenish.`,
          lines: g.items.map((it) => ({ item_id: it.item_id, item_name: it.item_name, qty: qty(it), unit: it.unit, est_cost: cost(it) })),
        })) };
      } catch (e) {
        out = { error: e.response?.data?.errors?.[0]?.message || "Gagal membuat PR — periksa koneksi, lalu coba lagi" };
      }
      setResult((r) => ({ ...r, [g.outlet_id]: out }));
    }
    setSaving(false);
  }

  return (
    <Dialog open onOpenChange={(o) => !o && !saving && onClose(made > 0)}>
      <DialogContent className="max-w-lg" data-testid="low-pr-dialog">
        <DialogHeader>
          <DialogTitle>{todo.length ? `Buat ${todo.length} PR, satu per toko` : `${made} draft PR dibuat`}</DialogTitle>
          <DialogDescription>
            {todo.length ? "Tiap toko mendapat PR sendiri berisi barangnya saja. PR disimpan sebagai draft." : "Buka tiap PR untuk memeriksa lalu mengajukannya."}
          </DialogDescription>
        </DialogHeader>
        <ul className="divide-y divide-border/50 max-h-[50vh] overflow-y-auto" data-testid="low-pr-summary">
          {groups.map((g) => {
            const r = result[g.outlet_id];
            return (
              <li key={g.outlet_id} className="py-2.5 text-sm" data-testid={`low-pr-row-${g.outlet_id}`}>
                <div className="flex items-center justify-between gap-3">
                  <span className="font-medium">{g.outlet_name}</span>
                  {r?.pr
                    ? <Link to={`/procurement/pr/${r.pr.id}`} className="inline-flex items-center gap-1 text-primary hover:underline" data-testid={`low-pr-link-${g.outlet_id}`}><CheckCircle2 className="h-4 w-4" /> {r.pr.doc_no}</Link>
                    : <span className="text-muted-foreground tabular-nums">{g.items.length} item · {fmtRp(g.items.reduce((s, it) => s + qty(it) * cost(it), 0))}</span>}
                </div>
                {!r?.pr && g.items.some((it) => !cost(it)) && (
                  <p className="mt-1 text-xs text-amber-800 dark:text-amber-400" data-testid={`low-pr-noprice-${g.outlet_id}`}>
                    {g.items.filter((it) => !cost(it)).length} item belum punya harga beli. Isi perkiraan harganya di draft PR sebelum diajukan.
                  </p>
                )}
                {r?.error && <p className="mt-1 text-red-700 dark:text-red-400"><AlertTriangle className="inline h-3.5 w-3.5 mr-1 -mt-0.5" />{r.error}</p>}
              </li>
            );
          })}
        </ul>
        <DialogFooter>
          <Button variant="outline" onClick={() => onClose(made > 0)} disabled={saving} data-testid="low-pr-close">{made ? "Selesai" : "Batal"}</Button>
          {todo.length > 0 && (
            <Button onClick={create} disabled={saving} data-testid="low-pr-confirm">
              {saving ? "Membuat…" : made ? `Coba lagi ${todo.length} toko` : `Buat ${todo.length} draft PR`}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
