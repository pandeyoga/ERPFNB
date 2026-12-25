/** PR Form — create new Purchase Request; `/procurement/pr/:id/edit` mengubah draf (UAT M-127).
 *  Phase 9C: supports `?prefill=<base64-json>` query param (from Low Stock Alert).
 *  Phase 9D: AI Vendor Recommendation per-line + consensus panel.
 */
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, Save, Send, Plus, Trash2, Sparkles, FileText } from "lucide-react";
import api, { unwrap, fetchAll } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import SimpleSelect from "@/components/shared/SimpleSelect";
import PageHeader from "@/components/shared/PageHeader";
import { FormActionBar, useDirtyState, confirmDiscard } from "@/components/shared/UnsavedChanges";
import { Textarea } from "@/components/ui/textarea";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import { AIVendorRecommendationModal } from "@/components/shared/AIVendorRecommendation";
import { fmtRp, todayJakartaISO } from "@/lib/format";
import { decodePrefill } from "@/lib/prefill";
import UnlinkedItemNote from "./UnlinkedItemNote";
import ItemUnitField, { rescale, useItemUnits } from "./ItemUnitField";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import useOutletScope from "@/hooks/useOutletScope";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { isBlankLine, lineProblem } from "@/portals/outlet/dailyOrderKinds";
import { confirmZeroPrice, estimateTotal, hasPrice, priceSourceLabel } from "./zeroPrice";
import { PRICE_PENDING, sentPriceSource, useLinePrices } from "./linePrices";
import useBudgetBlock from "@/hooks/useBudgetBlock";

const emptyLine = () => ({ item_name: "", item_id: null, qty: "", unit: "pcs", est_cost: "", notes: "" });
/** Masalah baris (jumlah kosong/0/minus, barang kosong) — aturan sama dengan pesanan harian (M-216). */
const problemOf = (ln) => lineProblem({ ...ln, name: ln.item_name });

export default function PRForm() {
  const navigate = useNavigate();
  const { id: editId } = useParams();
  const [ready, setReady] = useState(!editId);   // mode ubah: tunggu isi draf dimuat
  const [showProblems, setShowProblems] = useState(false);
  const [searchParams] = useSearchParams();
  const { user, can } = useAuth();
  // form: daftar = semua toko dalam akses; nilai awal = toko konteks TopNav bila konteksnya satu toko
  const { allOutlets, loaded, outletId: contextOutletId } = useOutletScope("", { form: true });
  const outlets = allOutlets; // FIX: Get outlets from hook
  const [brands, setBrands] = useState([]);
  const [saving, setSaving] = useState(false);
  const [prefillBanner, setPrefillBanner] = useState(null);
  const [form, setForm] = useState({
    outlet_id: "", brand_id: "", source: "manual",
    request_date: todayJakartaISO(), needed_by: "",
    lines: [emptyLine()],
    notes: "",
  });

  const { dirty, markSaved } = useDirtyState(form, ready);
  const budget = useBudgetBlock();

  useEffect(() => {
    if (!editId) return;
    api.get(`/procurement/prs/${editId}`).then((res) => {
      const pr = unwrap(res);
      if (pr.status !== "draft") {
        toast.error("PR ini sudah diajukan atau dibatalkan, jadi isinya tidak bisa diubah lagi.");
        navigate(`/procurement/pr/${editId}`, { replace: true });
        return;
      }
      setForm({
        outlet_id: pr.outlet_id || "", brand_id: pr.brand_id || "", source: pr.source || "manual",
        request_date: pr.request_date || todayJakartaISO(), needed_by: pr.needed_by || "", notes: pr.notes || "",
        lines: (pr.lines || []).map(l => ({
          item_id: l.item_id || null, item_name: l.item_name || l.name || "", qty: l.qty ?? "", unit: l.unit || "pcs",
          est_cost: l.est_cost || l.unit_cost || l.estimated_price || "", price_source: l.price_source || null,
          notes: l.notes || l.note || "",
        })),
      });
      setReady(true);
    }).catch((e) => {
      toast.error(e.response?.data?.errors?.[0]?.message || "Draf PR gagal dimuat. Periksa koneksi lalu coba lagi.");
      navigate("/procurement/pr", { replace: true });
    });
  }, [editId, navigate]);

  // ---- Apply prefill from URL once ----
  useEffect(() => {
    const raw = searchParams.get("prefill");
    if (!raw) return;
    const data = decodePrefill(raw);
    if (!data || !Array.isArray(data.lines)) return;
    // M-134: satu PR untuk satu toko — baris toko lain (tautan lama) tidak ikut
    data.lines = data.lines.filter(l => !l.outlet_id || !data.outlet_id || l.outlet_id === data.outlet_id);
    if (data.lines.length === 0) return;
    setForm(f => ({
      ...f,
      outlet_id: data.outlet_id || f.outlet_id,
      source: data.source === "low_stock" ? "manual" : (data.source || f.source),
      lines: data.lines.map(l => ({
        item_id: l.item_id || null,
        item_name: l.item_name || "",
        qty: Number(l.qty || 1),
        unit: l.unit || "pcs",
        est_cost: Number(l.unit_cost) || "", price_source: Number(l.unit_cost) ? null : PRICE_PENDING,
        notes: "",
      })),
      notes: data.note || f.notes,
    }));
    setPrefillBanner({
      source: data.source,
      lines_count: data.lines.length,
    });
    toast.success(`Form di-prefill dari ${data.source === "low_stock" ? "Low Stock Alert" : "halaman lain"} (${data.lines.length} item)`);
  }, [searchParams]);

  // Opsi Brand (sebelumnya tidak pernah dimuat → dropdown selalu kosong)
  useEffect(() => {
    fetchAll("/master/brands", { active: true })
      .then(r => setBrands(unwrap(r) || []))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const userOutlets = user?.outlet_ids || [];
    const initial = contextOutletId || (userOutlets.length === 1 ? userOutlets[0] : "");
    if (initial) setForm(f => (f.outlet_id ? f : { ...f, outlet_id: initial }));
  }, [user, contextOutletId]);

  const userOutlets = useMemo(() => {
    if ((user?.permissions || []).includes("*")) return outlets;
    const ids = new Set(user?.outlet_ids || []);
    return outlets.filter(o => ids.has(o.id));
  }, [outlets, user]);

  const itemUnits = useItemUnits(form.lines.map(l => l.item_id));
  const totalEst = estimateTotal(form.lines.filter(l => !isBlankLine({ ...l, name: l.item_name })));
  useLinePrices(form.lines, form.outlet_id, (priced) => setForm(f => ({ ...f, lines: f.lines.map(priced) })));

  function setLine(i, key, val) {
    setForm(f => {
      const lines = [...f.lines];
      lines[i] = { ...lines[i], [key]: val };
      return { ...f, lines };
    });
  }
  function addLine() {
    setForm(f => ({
      ...f, lines: [...f.lines, emptyLine()],
    }));
  }
  function removeLine(i) {
    setForm(f => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) }));
  }

  async function save(submit = false) {
    if (!form.outlet_id) { toast.error("Outlet wajib"); return; }
    const lines = form.lines.filter(l => !isBlankLine({ ...l, name: l.item_name }));
    if (!lines.length) { toast.error("Isi minimal 1 barang dan jumlahnya."); return; }
    const bad = form.lines.findIndex(problemOf);
    setShowProblems(bad >= 0);
    if (bad >= 0) {
      const { item_name: nama } = form.lines[bad];
      toast.error(`Baris ${bad + 1}${nama ? ` (${nama})` : ""}: ${problemOf(form.lines[bad])}`); return;
    }
    if (submit && !(await confirmZeroPrice(lines))) return;
    const payload = {
      outlet_id: form.outlet_id,
      brand_id: form.brand_id || null,
      source: form.source,
      request_date: form.request_date,
      needed_by: form.needed_by || null,
      lines: lines.map(l => ({
        item_id: l.item_id, item_name: l.item_name,
        qty: Number(l.qty), unit: l.unit,
        est_cost: Number(l.est_cost || 0), price_source: sentPriceSource(l), notes: l.notes,
      })),
      notes: form.notes,
      status: submit ? "submitted" : "draft",
    };
    setSaving(true);
    try {
      const res = await (editId ? api.put(`/procurement/prs/${editId}`, payload) : api.post("/procurement/prs", payload));
      const pr = unwrap(res);
      toast.success(submit ? "PR diajukan" : "Draft PR disimpan");
      markSaved();
      navigate(`/procurement/pr/${pr.id}`);
    } catch (e) {
      if (submit && await budget.handle(e, { ...payload, id: editId })) return;      // isi form tetap ada
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal simpan");
    } finally { setSaving(false); }
  }

  return (
    <div className="space-y-3 lg:space-y-4 max-w-5xl mx-auto" data-testid="pr-form-page">
      <div>
        <Button variant="ghost" size="sm" onClick={async () => { if (await confirmDiscard()) navigate(-1); }} className="-ml-2 mb-1" data-testid="pr-back">
          <ArrowLeft /> Kembali
        </Button>
        <PageHeader
          icon={FileText}
          title={editId ? "Ubah Draft PR" : "PR Baru"}
          subtitle="Ajukan permintaan pembelian. Simpan sebagai draft atau langsung ajukan untuk approval."
          className="mb-0 md:mb-0"
        />
      </div>

      {prefillBanner && (
        <div className="glass-card p-3 bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-800 dark:text-emerald-300 flex items-start gap-2"
             data-testid="pr-prefill-banner">
          <Sparkles className="h-4 w-4 mt-0.5 shrink-0" />
          <div>
            <b>Form di-prefill</b> dari {prefillBanner.source === "low_stock" ? "Low Stock Alert" : "halaman terkait"} —
            {" "}{prefillBanner.lines_count} item siap di-review. Sesuaikan qty/cost sebelum submit.
          </div>
        </div>
      )}

      <div className="glass-card p-4 grid grid-cols-1 md:grid-cols-3 gap-3 lg:gap-4" data-testid="pr-form-header-card">
        <h3 className="md:col-span-3 text-sm md:text-base font-semibold leading-[1.3]">Detail permintaan</h3>
        <div className="space-y-1">
          <Label className="text-xs md:text-sm font-medium">Outlet *</Label>
          <SimpleSelect
            value={form.outlet_id}
            onValueChange={(v) => setForm(f => ({ ...f, outlet_id: v }))}
            options={[{ value: "", label: "Pilih outlet" }, ...userOutlets.map(o => ({ value: o.id, label: o.name }))]}
            placeholder="Pilih outlet"
            ariaLabel="Outlet"
            className="glass-input w-full"
            testId="pr-outlet"
          />
        </div>
        <div className="space-y-1">
          <Label className="text-xs md:text-sm font-medium">Brand</Label>
          <SimpleSelect
            value={form.brand_id}
            onValueChange={(v) => setForm(f => ({ ...f, brand_id: v }))}
            options={[{ value: "", label: "Tanpa brand (opsional)" }, ...brands.map(b => ({ value: b.id, label: b.name }))]}
            placeholder="Tanpa brand (opsional)"
            ariaLabel="Brand"
            className="glass-input w-full"
            testId="pr-brand"
          />
        </div>
        <div className="space-y-1">
          <Label className="text-xs md:text-sm font-medium">Sumber</Label>
          <SimpleSelect
            value={form.source}
            onValueChange={(v) => setForm(f => ({ ...f, source: v }))}
            options={[
              { value: "manual", label: "Manual" },
              { value: "KDO", label: "KDO (Kitchen Daily Order)" },
              { value: "BDO", label: "BDO (Bar Daily Order)" },
            ]}
            ariaLabel="Sumber"
            disabled={!!editId}
            className="glass-input w-full"
            testId="pr-source"
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="pr-request-date" className="text-xs md:text-sm font-medium">Tanggal Pengajuan</Label>
          <Input id="pr-request-date" type="date" value={form.request_date}
            onChange={e => setForm(f => ({ ...f, request_date: e.target.value }))}
            className="glass-input" data-testid="pr-request-date" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="pr-needed-by" className="text-xs md:text-sm font-medium">Tanggal Dibutuhkan</Label>
          <Input id="pr-needed-by" type="date" value={form.needed_by}
            onChange={e => setForm(f => ({ ...f, needed_by: e.target.value }))}
            className="glass-input" data-testid="pr-needed-by" />
        </div>
      </div>

      <div className="glass-card p-4" data-testid="pr-lines-card">
        <div className="flex items-center justify-between mb-3" data-testid="pr-lines-toolbar">
          <h3 className="text-sm md:text-base font-semibold">Item yang diminta</h3>
          <Button onClick={addLine} variant="outline" size="sm" data-testid="pr-add-line">
            <Plus /> Tambah item
          </Button>
        </div>
        <DataTable
          rows={form.lines.map((ln, i) => ({ ...ln, _idx: i }))}
          keyField="_idx"
          loading={!loaded || !ready}
          loadingRows={2}
          stickyHeader={false}
          rowTestIdPrefix="pr-line-row"
          empty={<EmptyState title="Belum ada item" description="Tambah line item untuk Purchase Request." />}
          columns={[
            { key: "item", label: "Item", primary: true, nowrap: false,
              render: (ln) => (<>
                <ItemAutocomplete
                  value={ln.item_name} outletId={form.outlet_id || undefined}
                  onChange={v => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx
                    // nama diketik ulang = barang lain: harga perkiraan barang sebelumnya tidak ikut
                    ? { ...l, item_name: v, item_id: null, ...(l.price_source ? { est_cost: "", price_source: null } : {}) } : l)) }))}
                  onSelect={(it) => {
                    setForm(f => {
                      const lines = [...f.lines];
                      lines[ln._idx] = {
                        ...lines[ln._idx],
                        item_name: it.name, item_id: it.id,
                        unit: it.unit || lines[ln._idx].unit,
                        est_cost: "", price_source: PRICE_PENDING,      // diisi useLinePrices, sama dengan yang disimpan server
                      };
                      return { ...f, lines };
                    });
                  }}
                  placeholder="Cari item…"
                  dataTestId={`pr-line-item-${ln._idx}`}
                />
                <UnlinkedItemNote line={ln} testId={`pr-line-unlinked-${ln._idx}`} />
              </>) },
            { key: "qty", label: "Qty", numeric: true,
              render: (ln) => (
                <div>
                  <QtyInput value={ln.qty}
                    aria-label={`Qty baris ${ln._idx + 1}`}
                    aria-invalid={showProblems && !!problemOf(ln)}
                    onValueChange={v => setLine(ln._idx, "qty", v)}
                    className="glass-input w-24 ml-auto"
                    data-testid={`pr-line-qty-${ln._idx}`} />
                  {showProblems && problemOf(ln) && (
                    <p className="mt-1 text-xs text-destructive text-right whitespace-normal" data-testid={`pr-line-problem-${ln._idx}`}>{problemOf(ln)}</p>
                  )}
                </div>
              ) },
            { key: "unit", label: "Unit",
              render: (ln) => (
                <ItemUnitField units={itemUnits[ln.item_id]} value={ln.unit} ariaLabel={`Unit baris ${ln._idx + 1}`}
                  onChange={(unit, ratio) => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx
                    ? { ...l, unit, ...(ratio !== 1 ? { est_cost: rescale(l.est_cost, ratio) } : {}) } : l)) }))}
                  testId={`pr-line-unit-${ln._idx}`} />
              ) },
            { key: "est_cost", label: "Est. harga", numeric: true,
              render: (ln) => (
                <div>
                  <MoneyInput value={ln.est_cost}
                    aria-label={`Estimasi harga baris ${ln._idx + 1}`}
                    onValueChange={v => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx ? { ...l, est_cost: v, price_source: null } : l)) }))}
                    // dikosongkan lagi = kembali ke harga perkiraan
                    onBlur={() => !Number(ln.est_cost) && ln.item_id && !ln.price_source && setLine(ln._idx, "price_source", PRICE_PENDING)}
                    placeholder="Otomatis"
                    className="glass-input w-32 ml-auto" data-testid={`pr-line-est-cost-${ln._idx}`} />
                  {priceSourceLabel(ln) && <p className="mt-1 text-xs text-muted-foreground text-right" data-testid={`pr-line-price-source-${ln._idx}`}>{priceSourceLabel(ln)}</p>}
                  {!hasPrice(ln) && ln.price_source === "unknown" && <p className="mt-1 text-xs text-right text-amber-800 dark:text-amber-400" data-testid={`pr-line-price-unknown-${ln._idx}`}>Belum pernah dibeli</p>}
                </div>
              ) },
            { key: "subtotal", label: "Subtotal", numeric: true,
              render: (ln) => {
                const subtotal = Number(ln.qty || 0) * Number(ln.est_cost || 0);
                return <span className="font-medium" data-testid={`pr-line-subtotal-${ln._idx}`}>{hasPrice(ln) ? fmtRp(subtotal) : "—"}</span>;
              } },
            { key: "notes", label: "Catatan",
              render: (ln) => (
                <Input value={ln.notes || ""}
                  aria-label={`Catatan baris ${ln._idx + 1}`}
                  onChange={e => setLine(ln._idx, "notes", e.target.value)}
                  className="glass-input h-9" placeholder="—" data-testid={`pr-line-notes-${ln._idx}`} />
              ) },
          ]}
          rowAction={(ln) => (
            <div className="flex items-center justify-end gap-1">
              {ln.item_id && can("ai.vendor_recommend.use") && (
                <AIVendorRecommendationModal
                  itemId={ln.item_id}
                  triggerLabel=""
                  onSelect={() => {
                    toast.info("Rekomendasi vendor dipilih — gunakan saat membuat PO dari PR ini.");
                  }}
                />
              )}
              <Button variant="ghost" size="icon-sm" onClick={() => removeLine(ln._idx)}
                className="hover:bg-destructive/10 hover:text-destructive"
                aria-label={`Hapus baris ${ln._idx + 1}`}
                data-testid={`pr-line-remove-${ln._idx}`}>
                <Trash2 />
              </Button>
            </div>
          )}
          footer={
            <tr className="font-semibold" data-testid="pr-totals-row">
              <td colSpan={4} className="px-4 py-3 text-right">Total Estimasi</td>
              <td className="px-4 py-3 text-right tabular-nums" data-testid="pr-total-est">
                {totalEst.text}
                {totalEst.note && <span className="block text-xs font-normal text-amber-800 dark:text-amber-400">{totalEst.note}</span>}
              </td>
              <td colSpan={2} />
            </tr>
          }
        />
      </div>

      <p className="text-xs text-muted-foreground" data-testid="pr-price-hint">
        Harga boleh dikosongkan: diisi otomatis dari pembelian terakhir. Barang yang belum pernah dibeli dan tanpa harga membuat PR naik ke penyetuju tertinggi.
      </p>

      <div className="glass-card p-4 space-y-1" data-testid="pr-notes-card">
        <Label htmlFor="pr-notes" className="text-xs md:text-sm font-medium">Catatan</Label>
        <Textarea id="pr-notes" value={form.notes}
          onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
          className="glass-input min-h-[80px]" data-testid="pr-notes" />
      </div>

      {/* Simpan/Ajukan selalu terlihat di bawah form (DESIGN_SYSTEM §10.4). */}
      <FormActionBar dirty={dirty} hint="Simpan sebagai draft, atau ajukan untuk approval.">
        <Button onClick={() => save(false)} disabled={saving} variant="outline" data-testid="pr-save-draft">
          <Save /> Simpan draft
        </Button>
        <Button onClick={() => save(true)} disabled={saving} data-testid="pr-submit">
          <Send /> Ajukan PR
        </Button>
      </FormActionBar>
      {budget.dialog}
    </div>
  );
}
