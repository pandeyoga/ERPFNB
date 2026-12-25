/** Payment Request create/edit form — Sprint 1 PPh withholding support. */
import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Banknote, Info, Save, Calculator, ChevronDown, ChevronRight } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import LoadingState from "@/components/shared/LoadingState";
import PageHeader from "@/components/shared/PageHeader";
import { FormActionBar, useDirtyState, confirmDiscard } from "@/components/shared/UnsavedChanges";
import { fmtRp, fmtDate, todayJakartaISO, fmtPct } from "@/lib/format";
import { toast } from "sonner";
import SimpleSelect from "@/components/shared/SimpleSelect";
import WithholdingNotice from "./WithholdingNotice";
import { COST_OUTLET_REQUIRED, useCostOutlet } from "./costOutlet";
import { useWithholdingTypes, withholdingProblem } from "./withholding";
import { activeOnly } from "./cashBankShared";

// Jenis PPh 23 / 4(2) + tarif TIDAK ditulis di sini: dari backend `GET /tax/types?date=<tanggal>` (satu sumber
// berlaku-tanggal `services/tax_rules_id.WITHHOLDING_OBJECTS`; dulu salinan dengan tarif konstruksi PP 51/2008),
// dimuat oleh `useWithholdingTypes`.

const BACK_PATH = "/finance/ap?tab=payments";

export default function PaymentForm() {
  const navigate = useNavigate();
  const { search } = useLocation();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [taxConfig, setTaxConfig] = useState(null);
  const [whOpen, setWhOpen] = useState(false); // expanded withholding section

  const [form, setForm] = useState({
    payee_type: "vendor",
    payee_id: "",
    payee_text: "",
    amount: "",
    description: "",
    gl_debit_id: "",
    bank_account_id: "",
    invoice_no: "",
    invoice_date: "",
    gr_id: "",
    ap_ledger_id: "",     // L-11: hutang tanpa GR (saldo awal hutang)
    request_date: todayJakartaISO(),
    outlet_id: "",        // M-018: toko penanggung biaya (costOutlet)
    notes: "",
    // PPh withholding fields
    wh_type: "",         // pph23 | pph42 | ""
    wh_subtype: "",      // e.g. jasa, sewa_bangunan — tarif selalu diturunkan dari jenis ini (whRate)
    wh_coa_id: "",
  });

  const [vendors, setVendors] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [coas, setCoas] = useState([]);
  const [banks, setBanks] = useState([]);
  const [unpaidGrs, setUnpaidGrs] = useState([]);
  const [selectedGr, setSelectedGr] = useState(null);
  const store = useCostOutlet(form.outlet_id, { document: selectedGr });
  const vendor = vendors.find(v => v.id === form.payee_id);

  // Jenis objek PPh yang BERLAKU pada tanggal pembayaran (mis. tarif konstruksi PP 9/2022 sejak 21 Feb 2022).
  const { status: whStatus, types: whTypes, reload: reloadWhTypes } = useWithholdingTypes(form.request_date);

  useEffect(() => {
    (async () => {
      setLoading(true);
      try {
        const [vRes, eRes, cRes, bRes, gRes, taxRes] = await Promise.all([
          api.get("/master/vendors?page=1&per_page=200"),
          api.get("/master/employees?page=1&per_page=200"),
          api.get("/master/chart-of-accounts?page=1&per_page=300"),
          api.get("/master/bank-accounts?page=1&per_page=50"),
          api.get("/finance/payments/unpaid-grs"),
          api.get("/tax/config").catch(() => ({ data: { success: false } })),
        ]);
        setVendors(unwrap(vRes) || []);
        setEmployees(unwrap(eRes) || []);
        setCoas((unwrap(cRes) || []).filter(c => c.is_postable && c.active));
        setBanks(activeOnly(unwrap(bRes)));
        setUnpaidGrs(unwrap(gRes) || []);
        if (taxRes?.data?.success) setTaxConfig(taxRes.data.data);
      } catch (e) {
        toast.error("Gagal memuat master data");
      } finally { setLoading(false); }
    })();
  }, []);

  // Akun Utang PPh tidak ditebak dari kode COA (P0-6): wh_coa_id kosong → backend memakai Pemetaan Akun
  // withholding_pph23 / withholding_pph42 (belum dipetakan → ditolak dengan pesan jelas).

  // Compute withholding amount automatically
  const gross = parseFloat(form.amount) || 0;
  const whType = form.payee_type === "vendor" ? form.wh_type : "";   // bagian PPh hanya ada untuk vendor
  const whSelected = (whTypes[whType] || []).find(t => t.code === form.wh_subtype) || null;
  const whRate = whSelected?.rate_pct || 0;                          // persen (P0-6)
  const whAmount = gross > 0 && whRate > 0 ? Math.round(gross * whRate / 100) : 0;
  const netToPay = gross - whAmount;
  const whProblem = withholdingProblem({ whType, status: whStatus, selected: whSelected, rate: whRate });

  function setField(k, v) { setForm(f => ({ ...f, [k]: v })); }

  function onWhTypeChange(v) {
    const next = v === "pph23" || v === "pph42" ? v : "";
    setForm(f => ({ ...f, wh_type: next, wh_subtype: (whTypes[next] || [])[0]?.code || "", wh_coa_id: "" }));
  }

  // Kandidat = GR belum lunas + hutang saldo awal (tanpa GR). Kunci unik: gr_id atau "ap:<id>".
  const candKey = (g) => g.gr_id || `ap:${g.ap_ledger_id}`;
  function onGrSelect(key) {
    const gr = unpaidGrs.find(g => candKey(g) === key);
    setSelectedGr(gr || null);
    if (!gr) setForm(f => ({ ...f, gr_id: "", ap_ledger_id: "" }));
    if (gr) {
      const apCoa = coas.find(c => c.code === "2101");
      setForm(f => ({
        ...f, gr_id: gr.gr_id || "", ap_ledger_id: gr.ap_ledger_id || "",
        payee_id: gr.vendor_id,
        amount: String(gr.outstanding),
        description: `Payment for ${gr.doc_no} — ${gr.vendor_name}`,
        invoice_no: gr.invoice_no || "",
        invoice_date: gr.receive_date,
        gl_debit_id: apCoa ? apCoa.id : f.gl_debit_id,
      }));
    }
  }

  // Dari tombol "Bayar" di AP Aging (?gr=<id> atau ?ap=<id hutang saldo awal>): tagihannya langsung terpilih (M-465).
  useEffect(() => {
    if (loading) return;
    const q = new URLSearchParams(search);
    const key = q.get("gr") || (q.get("ap") ? `ap:${q.get("ap")}` : "");
    if (!key) return;
    const found = unpaidGrs.find(g => candKey(g) === key);
    if (found?.match_status === "variance") toast.error("Tagihan ini punya selisih harga yang belum disetujui — setujui dulu di penerimaan barang (GR).");
    else if (found) onGrSelect(key);
    else toast.error("Tagihan ini tidak bisa dipilih — mungkin sudah lunas atau sudah diajukan di Payment lain. Pilih tagihan lain di daftar.");
  // eslint-disable-next-line react-hooks/exhaustive-deps -- hanya sekali sesudah data master termuat
  }, [loading, search]);

  async function submit(andSubmit = false) {
    if (!form.description.trim()) { toast.error("Deskripsi wajib diisi"); return; }
    if (!Number(form.amount) || Number(form.amount) <= 0) { toast.error("Amount harus > 0"); return; }
    if (!form.gl_debit_id) { toast.error("Pilih GL Debit"); return; }
    if (!form.bank_account_id) { toast.error("Pilih Bank Account"); return; }
    if (form.payee_type === "vendor" && !form.payee_id && !form.payee_text) {
      toast.error("Pilih vendor atau isi nama payee"); return;
    }
    if (!store.current) { toast.error(COST_OUTLET_REQUIRED); return; }
    if (whProblem) { toast.error(whProblem); return; }
    setSaving(true);
    try {
      const payload = {
        ...form,
        amount: Number(form.amount),
        outlet_id: store.apiValue,
        wh_amount: whAmount,
        wh_rate: whRate,
      };
      if (!whType) { delete payload.wh_type; delete payload.wh_subtype; delete payload.wh_rate; delete payload.wh_amount; delete payload.wh_coa_id; }
      if (form.payee_type === "other") payload.payee_id = null;
      if (!form.payee_id) delete payload.payee_id;
      if (!form.gr_id) delete payload.gr_id;
      if (!form.ap_ledger_id) delete payload.ap_ledger_id;
      const res = await api.post("/finance/payments", payload);
      const created = unwrap(res);
      if (andSubmit) {
        await api.post(`/finance/payments/${created.id}/submit`);
        toast.success(`PAY ${created.doc_no} dibuat & disubmit — menunggu approval`);
      } else {
        toast.success(`PAY ${created.doc_no} dibuat sebagai draft`);
      }
      markSaved();
      navigate(`/finance/payments/${created.id}`);
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyimpan");
    } finally { setSaving(false); }
  }

  const { dirty, markSaved } = useDirtyState(form, !loading);

  // Check if PPh is enabled for vendor payments
  const pph23Active = taxConfig?.pph23?.enabled;
  const pph42Active = taxConfig?.pph42?.enabled;
  const anyPphActive = pph23Active || pph42Active;

  if (loading) return <LoadingState rows={6} />;

  return (
    <div className="max-w-4xl" data-testid="payment-form-page">
      <PageHeader
        icon={Banknote}
        title="Payment Baru"
        subtitle="Bayar vendor (dari GR outstanding atau ad-hoc), karyawan, atau pihak lain. Field bertanda * wajib diisi."
      />
      <div className="glass-card p-4 space-y-4">

        {/* Link-to-GR quick selector */}
        {unpaidGrs.length > 0 && (
          <div className="p-3 rounded-lg bg-primary/5 border border-primary/10" data-testid="pay-gr-card">
            <Label htmlFor="pay-gr-select" className="text-xs md:text-sm font-medium">Bayar dari GR / hutang saldo awal (opsional)</Label>
            <Select value={form.gr_id || (form.ap_ledger_id ? `ap:${form.ap_ledger_id}` : "none")}
              onValueChange={(v) => onGrSelect(v === "none" ? "" : v)}>
              <SelectTrigger id="pay-gr-select" className="glass-input mt-1" data-testid="pay-gr-select">
                <SelectValue placeholder="Pilih GR untuk di-pay (auto-fill form)" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="none">— Tanpa GR (ad-hoc payment) —</SelectItem>
                {unpaidGrs.map(gr => (
                  <SelectItem key={candKey(gr)} value={candKey(gr)} disabled={gr.match_status === "variance"}>
                    {gr.doc_no} · {gr.vendor_name} · {fmtRp(gr.outstanding)} ({fmtDate(gr.receive_date)})
                    {gr.match_status === "variance" ? " · selisih harga belum disetujui" : ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}

        <div className="grid md:grid-cols-2 gap-4">
          <Field label="Tipe Payee" htmlFor="pay-payee-type" required>
            <Select value={form.payee_type} onValueChange={v => setField("payee_type", v)}>
              <SelectTrigger id="pay-payee-type" className="glass-input" data-testid="pay-payee-type">
                <SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="vendor">Vendor</SelectItem>
                <SelectItem value="employee">Employee</SelectItem>
                <SelectItem value="other">Other</SelectItem>
              </SelectContent>
            </Select>
          </Field>

          <Field label="Tanggal Pengajuan" htmlFor="pay-date" required>
            <Input type="date" value={form.request_date} onChange={e => setField("request_date", e.target.value)}
              id="pay-date" className="glass-input" data-testid="pay-date" />
          </Field>

          {form.payee_type === "vendor" && (
            <Field label="Vendor" htmlFor="pay-vendor" required className="md:col-span-2">
              <Select value={form.payee_id || ""} onValueChange={v => setField("payee_id", v)}>
                <SelectTrigger id="pay-vendor" className="glass-input" data-testid="pay-vendor"><SelectValue placeholder="Pilih vendor..." /></SelectTrigger>
                <SelectContent>{vendors.map(v => (<SelectItem key={v.id} value={v.id}>{v.name}</SelectItem>))}</SelectContent>
              </Select>
              {vendor && (
                <p className="text-xs text-muted-foreground mt-1" data-testid="pay-vendor-bank">
                  {vendor.bank_account_no
                    ? <>Rekening tujuan: <span className="font-medium text-foreground">{vendor.bank_name} {vendor.bank_account_no}</span>
                      {vendor.bank_account_name ? ` a.n. ${vendor.bank_account_name}` : ""}</>
                    : "Rekening vendor belum diisi. Lengkapi di Master Data › Vendors."}
                </p>
              )}
            </Field>
          )}
          {form.payee_type === "employee" && (
            <Field label="Karyawan" htmlFor="pay-emp" required className="md:col-span-2">
              <Select value={form.payee_id || ""} onValueChange={v => setField("payee_id", v)}>
                <SelectTrigger id="pay-emp" className="glass-input" data-testid="pay-emp"><SelectValue placeholder="Pilih employee..." /></SelectTrigger>
                <SelectContent>{employees.map(e => (<SelectItem key={e.id} value={e.id}>{e.full_name} · {e.position}</SelectItem>))}</SelectContent>
              </Select>
            </Field>
          )}
          {form.payee_type === "other" && (
            <Field label="Nama Payee / Deskripsi" htmlFor="pay-payee-text" required className="md:col-span-2">
              <Input value={form.payee_text} onChange={e => setField("payee_text", e.target.value)}
                placeholder="mis. PLN, Telkom, dll" id="pay-payee-text" className="glass-input" data-testid="pay-payee-text" />
            </Field>
          )}

          <Field label="Nominal Bruto (Rp)" htmlFor="pay-amount" required>
            <MoneyInput value={form.amount}
              onValueChange={(v) => setField("amount", v)}
              id="pay-amount" className="glass-input tabular-nums" data-testid="pay-amount" />
          </Field>

          <Field label="Bank Account (sumber dana)" htmlFor="pay-bank" required>
            <Select value={form.bank_account_id} onValueChange={v => setField("bank_account_id", v)}>
              <SelectTrigger id="pay-bank" className="glass-input" data-testid="pay-bank"><SelectValue placeholder="Pilih bank account..." /></SelectTrigger>
              <SelectContent>{banks.map(b => (<SelectItem key={b.id} value={b.id}>{b.bank} {b.account_number} — {b.name}</SelectItem>))}</SelectContent>
            </Select>
          </Field>

          <Field label="GL Debit (COA yang didebit)" htmlFor="pay-gldebit" required className="md:col-span-2">
            <Select value={form.gl_debit_id} onValueChange={v => setField("gl_debit_id", v)}>
              <SelectTrigger id="pay-gldebit" className="glass-input" data-testid="pay-gldebit"><SelectValue placeholder="Pilih COA debit..." /></SelectTrigger>
              <SelectContent>{coas.map(c => (<SelectItem key={c.id} value={c.id}>{c.code} · {c.name} <span className="text-muted-foreground">({c.type})</span></SelectItem>))}</SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground mt-1">
              Untuk bayar vendor (link ke GR): gunakan COA Accounts Payable (2101). Untuk expense langsung: gunakan expense COA.
            </p>
          </Field>

          <Field label="Toko" htmlFor="pay-outlet" required className="md:col-span-2">
            <SimpleSelect id="pay-outlet" value={store.current} onValueChange={v => setField("outlet_id", v)} options={store.options}
              disabled={store.locked} className="glass-input" testId="pay-outlet" />
            <p className="text-xs text-muted-foreground mt-1">
              {store.locked ? `Mengikuti toko di ${selectedGr.doc_no}.`
                : "Biaya masuk laba rugi toko ini. Pilih Pusat bila bukan milik satu toko."}
            </p>
          </Field>

          <Field label="No. Invoice (opsional)" htmlFor="pay-invno">
            <Input value={form.invoice_no} onChange={e => setField("invoice_no", e.target.value)}
              id="pay-invno" className="glass-input" data-testid="pay-invno" />
          </Field>

          <Field label="Tanggal Invoice (opsional)" htmlFor="pay-invdate">
            <Input type="date" value={form.invoice_date} onChange={e => setField("invoice_date", e.target.value)}
              id="pay-invdate" className="glass-input" data-testid="pay-invdate" />
          </Field>

          <Field label="Deskripsi" htmlFor="pay-desc" required className="md:col-span-2">
            <Textarea value={form.description} onChange={e => setField("description", e.target.value)}
              placeholder="Alasan/keperluan pembayaran..." rows={2} id="pay-desc" className="glass-input" data-testid="pay-desc" />
          </Field>

          <Field label="Catatan (internal)" htmlFor="pay-notes" className="md:col-span-2">
            <Textarea value={form.notes} onChange={e => setField("notes", e.target.value)}
              placeholder="Catatan tambahan..." rows={2} id="pay-notes" className="glass-input" data-testid="pay-notes" />
          </Field>
        </div>

        {/* PPh Withholding Section (Sprint 1) */}
        {form.payee_type === "vendor" && (
          <div className="rounded-lg border border-amber-500/30 overflow-hidden">
            <button
              type="button"
              onClick={() => setWhOpen(o => !o)}
              aria-expanded={whOpen}
              data-testid="pay-wh-toggle"
              className="w-full flex items-center justify-between px-4 py-3 bg-amber-500/5 hover:bg-amber-500/10 transition-colors text-sm"
            >
              <div className="flex items-center gap-2">
                <Calculator size={15} className="text-amber-800 dark:text-amber-400" />
                <span className="font-medium text-amber-800 dark:text-amber-300">
                  PPh Withholding
                  {form.wh_type && (
                    <span className="ml-2 px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-800 dark:text-amber-300 text-xs font-semibold">
                      {form.wh_type.toUpperCase()} — {fmtPct(whRate, 2)} → Potong {fmtRp(whAmount)}
                    </span>
                  )}
                  {!anyPphActive && !form.wh_type && (
                    <span className="ml-2 text-xs text-amber-800 dark:text-amber-400">(aktifkan di Admin → Tax)</span>
                  )}
                </span>
              </div>
              {whOpen ? <ChevronDown size={16} className="text-amber-800 dark:text-amber-400" /> : <ChevronRight size={16} className="text-amber-800 dark:text-amber-400" />}
            </button>

            {/* Terlihat juga saat bagian ini dilipat: alasan tombol simpan nonaktif. */}
            {(whProblem || whStatus === "error") && (
              <div className="px-4 pt-4 last:pb-4">
                <WithholdingNotice status={whStatus} problem={whProblem} onReload={reloadWhTypes} testId="pay-wh-notice" />
              </div>
            )}

            {whOpen && (
              <div className="p-4 space-y-4">
                {!anyPphActive && (
                  <div className="text-sm text-amber-800 dark:text-amber-300 bg-amber-500/10 rounded-lg p-3 border border-amber-500/30">
                    PPh 23 dan PPh 4(2) belum diaktifkan. Aktifkan di <strong>Admin → Tax / Pajak</strong> untuk menggunakan fitur ini.
                  </div>
                )}

                <div className="grid md:grid-cols-2 gap-4">
                  <Field label="Jenis PPh" htmlFor="pay-wh-type">
                    <Select value={form.wh_type || "none"} onValueChange={v => onWhTypeChange(v === "none" ? "" : v)}>
                      <SelectTrigger id="pay-wh-type" className="glass-input" data-testid="pay-wh-type">
                        <SelectValue placeholder="Tidak ada withholding..." />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="none">— Tidak ada withholding —</SelectItem>
                        {(pph23Active || !anyPphActive) && <SelectItem value="pph23">PPh 23 (Jasa/Royalti)</SelectItem>}
                        {(pph42Active || !anyPphActive) && <SelectItem value="pph42">PPh 4(2) (Sewa/Konstruksi)</SelectItem>}
                      </SelectContent>
                    </Select>
                  </Field>

                  {form.wh_type && (
                    <Field label="Jenis Transaksi" htmlFor="pay-wh-subtype">
                      <Select value={whSelected?.code || ""} onValueChange={v => setField("wh_subtype", v)} disabled={whStatus !== "ready"}>
                        <SelectTrigger id="pay-wh-subtype" className="glass-input" data-testid="pay-wh-subtype">
                          <SelectValue placeholder="Pilih jenis..." />
                        </SelectTrigger>
                        <SelectContent>
                          {(whTypes[form.wh_type] || []).map(t => (
                            <SelectItem key={t.code} value={t.code}>
                              {t.label} — {fmtPct(t.rate_pct, 2)}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      {whSelected?.catatan && (
                        <p className="mt-1 text-xs text-muted-foreground" data-testid="pay-wh-subtype-note">{whSelected.catatan}</p>
                      )}
                    </Field>
                  )}
                </div>

                {form.wh_type && gross > 0 && (
                  <div className="grid grid-cols-3 gap-3 p-3 rounded-lg bg-muted/40 border text-sm" data-testid="pay-wh-summary">
                    <div>
                      <div className="text-muted-foreground text-xs mb-1">Bruto (Gross)</div>
                      <div className="font-semibold tabular-nums" data-testid="pay-wh-gross">{fmtRp(gross)}</div>
                    </div>
                    <div>
                      <div className="text-red-700 dark:text-red-400 text-xs mb-1">PPh Dipotong ({fmtPct(whRate, 2)})</div>
                      <div className="font-semibold tabular-nums text-red-700 dark:text-red-400" data-testid="pay-wh-amount">— {fmtRp(whAmount)}</div>
                    </div>
                    <div>
                      <div className="text-emerald-700 dark:text-emerald-400 text-xs mb-1">Net ke Vendor</div>
                      <div className="font-semibold tabular-nums text-emerald-700 dark:text-emerald-400" data-testid="pay-wh-net">{fmtRp(netToPay)}</div>
                    </div>
                  </div>
                )}

                {form.wh_type && (
                  <p className="text-xs text-muted-foreground" data-testid="pay-wh-je-preview">
                    JE: Dr GL Debit ({fmtRp(gross)}) / Cr Bank ({fmtRp(netToPay)}) / Cr Utang {form.wh_type.toUpperCase()} ({fmtRp(whAmount)})
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {selectedGr && (
          <div className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-sm flex items-start gap-2" data-testid="pay-selected-gr">
            <Info className="h-4 w-4 mt-0.5 text-emerald-700 dark:text-emerald-400" />
            <div>
              <div className="font-semibold text-emerald-800 dark:text-emerald-300">{selectedGr.gr_id ? "GR" : "Hutang"} {selectedGr.doc_no} akan ditandai "paid" setelah mark-paid.</div>
              <div className="text-xs text-emerald-700 dark:text-emerald-400 mt-0.5">
                Outstanding: {fmtRp(selectedGr.outstanding)} · Vendor: {selectedGr.vendor_name}
              </div>
            </div>
          </div>
        )}

      </div>

      {/* Simpan/Ajukan selalu terlihat di bawah form (DESIGN_SYSTEM §10.4). */}
      <FormActionBar dirty={dirty} hint="Field bertanda * wajib diisi." testId="pay-form-actions">
        <Button variant="ghost" onClick={async () => { if (await confirmDiscard()) navigate(BACK_PATH); }} data-testid="pay-cancel">Batal</Button>
        <Button variant="outline" onClick={() => submit(false)} disabled={saving || !!whProblem} data-testid="pay-save-draft">
          <Save className="h-4 w-4" /> Simpan draft
        </Button>
        <Button onClick={() => submit(true)} disabled={saving || !!whProblem} data-testid="pay-save-submit">
          {saving ? "Menyimpan..." : "Simpan & ajukan approval"}
        </Button>
      </FormActionBar>
    </div>
  );
}

function Field({ label, htmlFor, required = false, children, className = "" }) {
  return (
    <div className={className}>
      <Label htmlFor={htmlFor} className="text-xs md:text-sm font-medium">
        {label}{required && <span className="text-red-700 dark:text-red-400"> *</span>}
      </Label>
      <div className="mt-1">{children}</div>
    </div>
  );
}
