/** Kategori kas kecil (M-240) di layar Pemetaan Akun: staf toko hanya memilih nama kategori, akun bebannya diatur di sini.
 *
 * Perubahan disimpan bersama pemetaan akun lewat bar simpan yang sama, jadi drafnya dipegang `GLMapping`:
 * `draft` = { [id]: {name?, gl_account_id?, active?} }; kategori baru memakai kunci sementara `new-…`.
 * Tidak ada hapus: transaksi lama menyebut kategorinya, cukup dinonaktifkan.
 */
import { useMemo } from "react";
import { Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import DataTable from "@/components/shared/DataTable";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";
import { coaOption } from "./cashBankShared";

const isNew = (id) => id.startsWith("new-");

/** Draf → isi PUT /finance/gl-mapping/petty-cash-categories (hanya baris yang berubah). `error` = yang masih kurang. */
export function categoryPayload(rows, draft) {
  const out = [];
  for (const [id, patch] of Object.entries(draft)) {
    const r = { ...(rows.find((x) => x.id === id) || { name: "", gl_account_id: "", active: true }), ...patch };
    const name = (r.name || "").trim();
    if (!name) return { error: "Nama kategori kas kecil wajib diisi" };
    if (!r.gl_account_id) return { error: `Pilih akun beban untuk kategori ${name}` };
    out.push({ ...(isNew(id) ? {} : { id }), name, gl_account_id: r.gl_account_id, active: r.active !== false });
  }
  return { categories: out };
}

/** `saved` = kategori dari server; belum ada = masih dimuat. */
export default function PettyCashCategories({ saved, draft, setDraft, coas, canManage }) {
  const rows = useMemo(() => saved || [], [saved]);
  const expense = useMemo(() => coas.filter((c) => c.type === "expense").map(coaOption), [coas]);
  const shown = useMemo(() => [
    ...rows.map((r) => ({ ...r, ...draft[r.id] })),
    ...Object.entries(draft).filter(([id]) => isNew(id)).map(([id, d]) => ({ id, ...d })),
  ], [rows, draft]);

  const edit = (id, field, value) => setDraft((d) => {
    const next = { ...d[id], [field]: value };
    const before = rows.find((r) => r.id === id);
    if (before && Object.keys(next).every((k) => next[k] === (before[k] ?? ""))) {      // kembali seperti semula
      const { [id]: _, ...rest } = d;
      return rest;
    }
    return { ...d, [id]: next };
  });
  const add = () => setDraft((d) => ({ ...d, [`new-${Date.now()}`]: { name: "", gl_account_id: "", active: true } }));
  const drop = (id) => setDraft(({ [id]: _, ...rest }) => rest);

  const columns = [
    { key: "name", label: "Kategori", primary: true,
      render: (r) => (canManage
        ? <Input value={r.name} maxLength={60} onChange={(e) => edit(r.id, "name", e.target.value)} placeholder="Mis. Gas"
          aria-label={`Nama kategori ${r.name || "baru"}`} className="min-w-[160px]" data-testid={`pccat-name-${r.id}`} />
        : r.name) },
    { key: "gl_account_id", label: "Akun Beban",
      render: (r) => {
        if (!canManage) return r.coa_code ? `${r.coa_code} — ${r.coa_name}` : "—";
        const opts = [...expense];
        if (r.gl_account_id && !opts.some((o) => o.value === r.gl_account_id)) {
          opts.unshift({ value: r.gl_account_id, label: r.coa_code ? `${r.coa_code} — ${r.coa_name}` : "Akun tidak ditemukan" });
        }
        return (
          <SimpleSelect value={r.gl_account_id || ""} onValueChange={(v) => edit(r.id, "gl_account_id", v)}
            options={[{ value: "", label: "— belum dipilih —" }, ...opts]} className="w-full min-w-[220px]"
            ariaLabel={`Akun beban untuk ${r.name || "kategori baru"}`} testId={`pccat-account-${r.id}`} />
        );
      } },
    { key: "active", label: "Dipakai",
      render: (r) => (canManage
        ? <Switch checked={r.active !== false} onCheckedChange={(v) => edit(r.id, "active", v)}
          aria-label={`Kategori ${r.name || "baru"} dipakai`} data-testid={`pccat-active-${r.id}`} />
        : (r.active !== false ? "Ya" : "Tidak")) },
    { key: "status", label: "Status",
      render: (r) => {
        if (draft[r.id]) {
          return (
            <div className="flex items-center gap-1">
              <StatusPill status="draft" label={isNew(r.id) ? "Baru" : "Diubah"} />
              {isNew(r.id) && (
                <Button size="icon-sm" variant="ghost" onClick={() => drop(r.id)} aria-label="Batal menambah kategori"
                  data-testid={`pccat-drop-${r.id}`}><X className="h-4 w-4" /></Button>
              )}
            </div>
          );
        }
        if (r.active === false) return <StatusPill status="inactive" label="Nonaktif" />;
        return (
          <div>
            <StatusPill status={r.problem ? "rejected" : "active"} label={r.problem ? "Bermasalah" : "Terpetakan"} />
            {r.problem && <div className="text-xs text-red-700 dark:text-red-400 mt-0.5">{r.problem}. Staf belum bisa memilihnya.</div>}
          </div>
        );
      } },
  ];

  return (
    <div className="glass-card p-3 md:p-4 space-y-3" data-testid="pccat-card">
      <div className="flex items-start justify-between gap-3">
        <div>
          <CardTitle className="text-base">Kategori Kas Kecil</CardTitle>
          <p className="text-sm text-muted-foreground mt-0.5">Staf toko memilih kategorinya, akun bebannya terisi dari daftar ini.</p>
        </div>
        {canManage && (
          <Button size="sm" variant="outline" onClick={add} data-testid="pccat-add"><Plus className="h-4 w-4" />Tambah Kategori</Button>
        )}
      </div>
      <DataTable columns={columns} rows={shown} loading={!saved} keyField="id" rowTestIdPrefix="pccat-row" stickyHeader={false} />
    </div>
  );
}
