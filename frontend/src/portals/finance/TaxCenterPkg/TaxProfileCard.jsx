/** TaxProfileCard — Profil Pajak entitas (P1-1; audit data 2026-12-12 L-13 / L-14).
 *
 * PKP atau non-PKP, berlaku mulai tanggal (versi). PPN keluaran (invoice AR, kalkulator, e-Faktur) dihitung dari profil
 * yang berlaku pada tanggal dokumen: tarif & metode DPP (nilai lain 11/12) dari tabel bersumber di backend
 * (`services/tax_rules_id.py`). Non-PKP → invoice tidak boleh memungut PPN dan e-Faktur ditolak.
 */
import { useCallback, useEffect, useState } from "react";
import { Plus, ShieldCheck } from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDate } from "@/lib/format";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";

const PKP_OPTIONS = [
  { value: "true", label: "PKP — memungut PPN & menerbitkan Faktur Pajak" },
  { value: "false", label: "Non-PKP — tanpa PPN keluaran (mis. restoran ber-PBJT)" },
];

const EMPTY_FORM = {
  effective_from: "", is_pkp: "false", npwp: "", nitku: "", pkp_name: "", pkp_address: "",
  dpp_method: "", ppn_rate: "", efaktur_format: "coretax_xml", kop_map: "", note: "",
};

function kopToText(map) {
  return Object.entries(map || {}).map(([k, v]) => `${k}=${v}`).join("\n");
}

function textToKop(text) {
  const out = {};
  (text || "").split("\n").map((l) => l.trim()).filter(Boolean).forEach((l) => {
    const [k, v] = l.split("=").map((s) => (s || "").trim());
    if (k) out[k] = v || "";
  });
  return out;
}

function PkpPill({ profile }) {
  if (!profile) return <StatusPill status="draft" label="Belum diatur" />;
  return profile.is_pkp ? <StatusPill status="active" label="PKP" /> : <StatusPill status="inactive" label="Non-PKP" />;
}

function ProfileDialog({ open, onOpenChange, initial, meta, onSaved }) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  useEffect(() => { if (open) setForm({ ...EMPTY_FORM, ...initial }); }, [open, initial]);
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));

  async function save() {
    setSaving(true);
    try {
      const body = {
        effective_from: form.effective_from, is_pkp: form.is_pkp === "true", npwp: form.npwp || null,
        nitku: form.nitku || null, pkp_name: form.pkp_name || null, pkp_address: form.pkp_address || null,
        dpp_method: form.dpp_method || null, ppn_rate: form.ppn_rate === "" ? null : Number(form.ppn_rate),
        efaktur_format: form.efaktur_format || "coretax_xml", kop_map: textToKop(form.kop_map), note: form.note || null,
      };
      unwrap(await api.post("/tax/profile", body));
      toast.success("Profil Pajak disimpan");
      onOpenChange(false);
      onSaved?.();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setSaving(false);
    }
  }

  const dppOptions = [{ value: "", label: "Bawaan per tanggal (11/12 mulai 2025)" },
    ...Object.entries(meta?.dpp_methods || {}).map(([value, label]) => ({ value, label }))];
  const fmtOptions = Object.entries(meta?.efaktur_formats || {}).map(([value, label]) => ({ value, label }));

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl" data-testid="tax-profile-form">
        <DialogHeader>
          <DialogTitle>Tambah versi Profil Pajak</DialogTitle>
          <DialogDescription>
            Berlaku mulai tanggal yang dipilih sampai ada versi berikutnya. Versi dengan tanggal sama diganti.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="tp-from">Berlaku mulai</Label>
              <Input id="tp-from" type="date" value={form.effective_from}
                onChange={(e) => set("effective_from")(e.target.value)} data-testid="tax-profile-from" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tp-pkp">Status</Label>
              <SimpleSelect id="tp-pkp" value={form.is_pkp} onValueChange={set("is_pkp")} options={PKP_OPTIONS}
                testId="tax-profile-pkp" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tp-npwp">NPWP entitas (16 digit)</Label>
              <Input id="tp-npwp" inputMode="numeric" value={form.npwp} onChange={(e) => set("npwp")(e.target.value)}
                placeholder="15 digit lama otomatis jadi 16 digit" data-testid="tax-profile-npwp" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tp-nitku">NITKU (22 digit, opsional)</Label>
              <Input id="tp-nitku" inputMode="numeric" value={form.nitku} onChange={(e) => set("nitku")(e.target.value)}
                placeholder="Kosong = NPWP + 000000 (pusat)" data-testid="tax-profile-nitku" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tp-name">Nama PKP</Label>
              <Input id="tp-name" value={form.pkp_name} onChange={(e) => set("pkp_name")(e.target.value)}
                data-testid="tax-profile-name" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tp-address">Alamat PKP</Label>
              <Input id="tp-address" value={form.pkp_address} onChange={(e) => set("pkp_address")(e.target.value)}
                data-testid="tax-profile-address" />
            </div>
          </div>
          {form.is_pkp === "true" && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="tp-dpp">Metode DPP</Label>
                <SimpleSelect id="tp-dpp" value={form.dpp_method} onValueChange={set("dpp_method")} options={dppOptions}
                  testId="tax-profile-dpp" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="tp-rate">Tarif PPN (opsional)</Label>
                <QtyInput decimals={4} id="tp-rate" value={form.ppn_rate}
                  onValueChange={set("ppn_rate")} placeholder="Kosong = tabel per tanggal"
                  data-testid="tax-profile-rate" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="tp-format">Format e-Faktur</Label>
                <SimpleSelect id="tp-format" value={form.efaktur_format} onValueChange={set("efaktur_format")}
                  options={fmtOptions} testId="tax-profile-format" />
              </div>
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="tp-kop">Kode objek pajak e-Bupot (satu per baris: jenis=kode)</Label>
            <Textarea id="tp-kop" rows={3} value={form.kop_map} onChange={(e) => set("kop_map")(e.target.value)}
              placeholder="pph23:jasa=NN-NNN-NN" data-testid="tax-profile-kop" />
            <p className="text-xs text-muted-foreground">
              Isi bersama konsultan pajak. Jenis tanpa kode ditahan dari berkas e-Bupot (tidak ditebak).
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="tp-note">Catatan</Label>
            <Input id="tp-note" value={form.note} onChange={(e) => set("note")(e.target.value)}
              placeholder="mis. dikukuhkan PKP sejak …" data-testid="tax-profile-note" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={save} disabled={saving || !form.effective_from} data-testid="tax-profile-save">Simpan</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function TaxProfileCard() {
  const { can } = useAuth();
  const canRead = ["finance.tax.manage", "tax.efaktur.read", "tax.ebupot.read", "system.settings.manage"].some((p) => can(p));
  const canManage = can("finance.tax.manage") || can("system.settings.manage");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);

  const load = useCallback(async () => {
    if (!canRead) return;
    setLoading(true);
    try {
      setData(unwrap(await api.get("/tax/profile")));
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setLoading(false);
    }
  }, [canRead]);

  useEffect(() => { load(); }, [load]);

  if (!canRead) return null;
  const cur = data?.current;
  const initial = cur ? {
    is_pkp: String(!!cur.is_pkp), npwp: cur.npwp || "", nitku: cur.nitku || "", pkp_name: cur.pkp_name || "",
    pkp_address: cur.pkp_address || "", dpp_method: cur.dpp_method || "", ppn_rate: cur.ppn_rate ?? "",
    efaktur_format: cur.efaktur_format || "coretax_xml", kop_map: kopToText(cur.kop_map),
  } : { npwp: data?.group_npwp || "", pkp_name: data?.legal_name || "" };

  return (
    <div data-testid="tax-profile-card" className="glass-card p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold flex items-center gap-2">
            <ShieldCheck className="h-4 w-4" /> Profil Pajak entitas <PkpPill profile={cur} />
          </h3>
          <p className="text-xs text-muted-foreground">
            PPN keluaran & e-Faktur mengikuti profil yang berlaku pada tanggal dokumen. Angka & format perlu verifikasi
            konsultan pajak.
          </p>
        </div>
        {canManage && (
          <Button size="sm" variant="outline" onClick={() => setOpen(true)} data-testid="tax-profile-add">
            <Plus /> Tambah versi
          </Button>
        )}
      </div>

      {loading && !data ? (
        <LoadingState rows={2} />
      ) : cur ? (
        <dl className="grid grid-cols-1 sm:grid-cols-3 gap-x-4 gap-y-2 text-sm" data-testid="tax-profile-current">
          <div><dt className="text-xs text-muted-foreground">NPWP</dt><dd className="tabular-nums">{cur.npwp || "-"}</dd></div>
          <div><dt className="text-xs text-muted-foreground">NITKU</dt><dd className="tabular-nums">{cur.nitku || "-"}</dd></div>
          <div><dt className="text-xs text-muted-foreground">Berlaku mulai</dt><dd>{fmtDate(cur.effective_from)}</dd></div>
          <div><dt className="text-xs text-muted-foreground">Nama PKP</dt><dd>{cur.pkp_name || "-"}</dd></div>
          <div><dt className="text-xs text-muted-foreground">Metode DPP</dt>
            <dd>{cur.is_pkp ? (data?.dpp_methods?.[cur.dpp_method] || "Bawaan per tanggal") : "—"}</dd></div>
          <div><dt className="text-xs text-muted-foreground">Format e-Faktur</dt>
            <dd>{cur.is_pkp ? (cur.efaktur_format === "coretax_xml" ? "XML Coretax" : "CSV e-Faktur lama") : "—"}</dd></div>
        </dl>
      ) : (
        <EmptyState title="Profil Pajak belum diatur"
          description="Tentukan PKP atau non-PKP. Sebelum diatur, e-Faktur ditolak dan invoice memakai tarif bawaan tanpa Faktur Pajak." />
      )}

      {(data?.versions || []).length > 0 && (
        <DataTable
          rows={data.versions}
          keyField="effective_from"
          stickyHeader={false}
          rowTestIdPrefix="tax-profile-version"
          columns={[
            { key: "effective_from", label: "Berlaku mulai", primary: true, render: (v) => fmtDate(v.effective_from) },
            { key: "is_pkp", label: "Status", render: (v) => <PkpPill profile={v} /> },
            { key: "npwp", label: "NPWP", render: (v) => <span className="tabular-nums">{v.npwp || "-"}</span> },
            { key: "dpp_method", label: "Metode DPP", render: (v) => v.dpp_method || "Bawaan" },
            { key: "note", label: "Catatan", render: (v) => v.note || "-" },
          ]}
        />
      )}

      <ProfileDialog open={open} onOpenChange={setOpen} initial={initial} meta={data} onSaved={load} />
    </div>
  );
}
