/** GLMapping — Keuangan › Buku Besar › Pemetaan Akun (/finance/gl-mapping).
 *
 * Audit 30 Nov F3b: jurnal otomatis (penjualan, pembelian, payroll, kas & bank, pajak) memakai kunci logis yang
 * dipetakan ke akun COA. Layar ini menampilkan semua kunci per kelompok dengan status (terpetakan / belum diisi /
 * bermasalah), memilih akun (divalidasi: bisa diposting & jenisnya cocok), dan "Isi Otomatis" dari kode akun standar.
 * Kategori kas kecil toko → akun beban (M-240) diatur di kartu terakhir, disimpan lewat bar yang sama.
 * API: GET/PUT /api/finance/gl-mapping, POST /api/finance/gl-mapping/autofill, PUT /api/finance/gl-mapping/petty-cash-categories.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link2, Wand2, CheckCircle2, AlertTriangle, CircleDashed } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { Button } from "@/components/ui/button";
import { CardTitle } from "@/components/ui/card";
import PageHeader from "@/components/shared/PageHeader";
import { GroupLevelBadge } from "@/components/shared/ScopeControls";
import DataTable from "@/components/shared/DataTable";
import StatusPill from "@/components/shared/StatusPill";
import CompactStatCard from "@/components/shared/CompactStatCard";
import SimpleSelect from "@/components/shared/SimpleSelect";
import LoadingState from "@/components/shared/LoadingState";
import { FormActionBar } from "@/components/shared/UnsavedChanges";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { toast } from "sonner";
import { coaOption, errMsg, usePostableCoa } from "./cashBankShared";
import PettyCashCategories, { categoryPayload } from "./PettyCashCategories";

const TYPE_LABEL = { asset: "aset", liability: "kewajiban", equity: "ekuitas", revenue: "pendapatan", expense: "beban", cogs: "HPP" };
const STATUS = {
  ok: { status: "active", label: "Terpetakan" },
  missing: { status: "pending", label: "Belum diisi" },
  invalid: { status: "rejected", label: "Bermasalah" },
};

export default function GLMapping() {
  const { user } = useAuth();
  const canManage = permitted(user, "finance.coa.manage");
  const coas = usePostableCoa();
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState({});
  const [catDraft, setCatDraft] = useState({});
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try { setData(unwrap(await api.get("/finance/gl-mapping", { scope: false }))); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat pemetaan akun")); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const changed = Object.keys(draft).length + Object.keys(catDraft).length;
  const dirty = changed > 0;
  const byGroup = useMemo(() => {
    const out = {};
    (data?.rows || []).forEach((r) => { (out[r.group] = out[r.group] || []).push(r); });
    return out;
  }, [data]);

  const save = async () => {
    const cats = categoryPayload(data.petty_cash_categories || [], catDraft);
    if (cats.error) { toast.error(cats.error); return; }
    setSaving(true);
    try {
      if (Object.keys(draft).length) {
        const res = unwrap(await api.put("/finance/gl-mapping", { mapping: draft }));
        setData(res); setDraft({});
      }
      if (cats.categories.length) {
        const rows = unwrap(await api.put("/finance/gl-mapping/petty-cash-categories", cats));
        setData((d) => ({ ...d, petty_cash_categories: rows })); setCatDraft({});
      }
      toast.success("Pemetaan akun disimpan");
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan pemetaan")); }
    finally { setSaving(false); }
  };

  const autofill = async () => {
    const ok = await confirmDialog({
      title: "Isi otomatis?",
      description: "Kunci yang kosong atau bermasalah diisi dari kode akun COA standar (bila akunnya ada). Yang sudah benar tidak diubah.",
      confirmText: "Isi Otomatis",
    });
    if (!ok) return;
    try {
      const res = unwrap(await api.post("/finance/gl-mapping/autofill", { apply: true }));
      setData(res); setDraft({});
      toast.success(res.filled?.length ? `${res.filled.length} kunci diisi otomatis` : "Tidak ada yang bisa diisi otomatis");
    } catch (e) { toast.error(errMsg(e, "Gagal mengisi otomatis")); }
  };

  const columns = useMemo(() => [
    { key: "label", label: "Kegunaan", primary: true,
      render: (r) => (
        <div>
          <div>{r.label}{r.required ? "" : <span className="text-muted-foreground"> (opsional)</span>}</div>
          <div className="text-xs text-muted-foreground">
            {r.key} · {r.types.map((t) => TYPE_LABEL[t] || t).join(" / ")}
            {r.per_outlet ? ` · bawaan semua toko${r.outlet_overrides ? `, ${r.outlet_overrides} toko khusus` : ""}` : ""}
          </div>
        </div>
      ) },
    { key: "coa_id", label: "Akun COA",
      render: (r) => {
        const value = draft[r.key] !== undefined ? draft[r.key] : (r.coa_id || "");
        if (!canManage) return r.coa_code ? `${r.coa_code} — ${r.coa_name}` : "—";
        const opts = coas.filter((c) => r.types.includes(c.type)).map(coaOption);
        if (r.coa_id && !opts.some((o) => o.value === r.coa_id)) {
          opts.unshift({ value: r.coa_id, label: r.coa_code ? `${r.coa_code} — ${r.coa_name}` : "Akun tidak ditemukan" });
        }
        return (
          <SimpleSelect value={value} className="w-full min-w-[220px]"
            onValueChange={(v) => setDraft((d) => {
              const n = { ...d };
              if (v === (r.coa_id || "")) delete n[r.key]; else n[r.key] = v || null;
              return n;
            })}
            options={[{ value: "", label: "— belum diisi —" }, ...opts]}
            ariaLabel={`Akun untuk ${r.label}`} testId={`glmap-select-${r.key}`} />
        );
      } },
    { key: "status", label: "Status",
      render: (r) => (draft[r.key] !== undefined
        ? <StatusPill status="draft" label="Diubah" />
        : (
          <div>
            <StatusPill {...STATUS[r.status]} />
            {r.problem && <div className="text-xs text-red-700 dark:text-red-400 mt-0.5">{r.problem}</div>}
          </div>
        )) },
  ], [coas, draft, canManage]);

  if (!data) return <LoadingState />;
  const s = data.summary;
  const brokenCategories = (data.petty_cash_categories || []).filter((c) => c.active && c.problem).length;
  const invalid = s.invalid + brokenCategories;
  return (
    <div className="space-y-3 lg:space-y-4" data-testid="gl-mapping-page">
      <PageHeader
        icon={Link2}
        title="Pemetaan Akun"
        subtitle="Akun COA yang dipakai jurnal otomatis: penjualan, pembelian, payroll, kas & bank, dan pajak."
        actions={(
          <>
            <GroupLevelBadge />
            {canManage && (
              <Button variant="outline" onClick={autofill} disabled={dirty} data-testid="glmap-autofill">
                <Wand2 className="h-4 w-4" />Isi Otomatis
              </Button>
            )}
          </>
        )}
      />
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="glmap-kpi">
        <CompactStatCard label="Terpetakan" icon={CheckCircle2} tone="success" value={`${s.ok} / ${s.total}`} testId="glmap-kpi-ok" />
        <CompactStatCard label="Wajib belum diisi" icon={CircleDashed} tone={s.missing_required ? "warning" : "default"}
          value={s.missing_required} testId="glmap-kpi-missing" />
        <CompactStatCard label="Bermasalah" icon={AlertTriangle} tone={invalid ? "danger" : "default"}
          value={invalid} sub={brokenCategories ? `Termasuk ${brokenCategories} kategori kas kecil` : "Akun hilang, header, nonaktif, atau jenis salah"} testId="glmap-kpi-invalid" />
      </div>
      {data.groups.map((g) => (
        <div key={g} className="glass-card p-3 md:p-4 space-y-3" data-testid={`glmap-group-${g.replace(/[^a-z]+/gi, "-").toLowerCase()}`}>
          <CardTitle className="text-base">{g}</CardTitle>
          <DataTable columns={columns} rows={byGroup[g] || []} keyField="key" rowTestIdPrefix="glmap-row" stickyHeader={false} />
        </div>
      ))}
      <PettyCashCategories saved={data.petty_cash_categories} draft={catDraft} setDraft={setCatDraft} coas={coas} canManage={canManage} />
      {canManage && (
        <FormActionBar dirty={dirty} hint="Pilih akun untuk tiap kegunaan, lalu simpan." testId="glmap-actions">
          <Button variant="outline" onClick={() => { setDraft({}); setCatDraft({}); }} disabled={!dirty || saving}>Batal</Button>
          <Button onClick={save} disabled={!dirty || saving} data-testid="glmap-save">
            {saving ? "Menyimpan…" : `Simpan${dirty ? ` (${changed})` : ""}`}
          </Button>
        </FormActionBar>
      )}
    </div>
  );
}
