/** e-Faktur — Faktur Pajak keluaran per dokumen + berkas impor Coretax (P1-1; audit data 2026-12-12 L-14).
 *
 * Nomor seri faktur pajak (NSFP) diberikan Coretax DJP setelah faktur diunggah; ERP hanya memberi nomor rujukan
 * internal (FK-…) dan mencatat NSFP yang diterima. Preview tidak membuat/menomori apa pun.
 */
import { useState, useEffect, useCallback } from "react";
import { FileText, Download, CheckCircle2, Eye, RefreshCw, AlertTriangle, Hash } from "lucide-react";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import PageHeader from "@/components/shared/PageHeader";
import RowActions from "@/components/shared/RowActions";
import StatusPill from "@/components/shared/StatusPill";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { toast } from "sonner";
import { formatCurrency, formatDateID } from "@/lib/format";
import { logger } from "@/lib/logger";

const FILE_LABELS = {
  xml_keluaran: ["XML Coretax (Keluaran)", "xml"],
  csv_keluaran: ["CSV e-Faktur lama (Keluaran)", "csv"],
  csv_digunggung: ["CSV rekap digunggung", "csv"],
  xml_digunggung: ["XML Coretax (Digunggung)", "xml"],
  csv_masukan: ["CSV rekonsiliasi Masukan", "csv"],
};

function NsfpDialog({ target, onClose, onSaved }) {
  const [nsfp, setNsfp] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => { setNsfp(""); }, [target]);

  async function save() {
    setSaving(true);
    try {
      unwrap(await api.post(`/efaktur/tax-invoices/${target.id}/nsfp`, { nsfp }));
      toast.success(`NSFP dicatat untuk ${target.doc_no}`);
      onClose();
      onSaved?.();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={!!target} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-w-md" data-testid="efaktur-nsfp-dialog">
        <DialogHeader>
          <DialogTitle>Catat NSFP</DialogTitle>
          <DialogDescription>
            Salin Nomor Seri Faktur Pajak (17 digit) dari Coretax untuk {target?.doc_no} — {target?.source_no}.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-1.5">
          <Label htmlFor="efaktur-nsfp">NSFP</Label>
          <Input id="efaktur-nsfp" inputMode="numeric" value={nsfp} onChange={(e) => setNsfp(e.target.value)}
            data-testid="efaktur-nsfp-input" />
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Batal</Button>
          <Button onClick={save} disabled={saving || !nsfp} data-testid="efaktur-nsfp-save">Simpan</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function EFakturExport({ embedded = false }) {
  const { can } = useAuth();
  const canExport = can("tax.efaktur.export");
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7));
  const [jobType, setJobType] = useState("keluaran");
  const [company, setCompany] = useState(null);
  const [preview, setPreview] = useState(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exports, setExports] = useState([]);
  const [lastExport, setLastExport] = useState(null);
  const [fakturs, setFakturs] = useState([]);
  const [nsfpTarget, setNsfpTarget] = useState(null);

  const loadExports = async () => {
    try {
      const res = await api.get("/efaktur/exports", { params: { per_page: 10 } });
      setExports(unwrap(res)?.items || []);
    } catch (err) {
      logger.error("Failed to load e-Faktur export history", { error: err.message });
    }
  };

  const loadFakturs = useCallback(async () => {
    try {
      const res = await api.get("/efaktur/tax-invoices", { params: { period, per_page: 100 } });
      setFakturs(unwrap(res)?.items || []);
    } catch (err) {
      logger.error("Failed to load tax invoices", { error: err.message });
    }
  }, [period]);

  useEffect(() => {
    loadExports();
    api.get("/efaktur/company-tax-info").then((r) => setCompany(unwrap(r))).catch(() => {});
  }, []);

  useEffect(() => { loadFakturs(); }, [loadFakturs]);

  const loadPreview = async () => {
    setLoading(true);
    try {
      const data = unwrap(await api.get("/efaktur/preview", { params: { period, job_type: jobType } }));
      setPreview(data);
      toast.success(`Preview dimuat: ${data.keluaran.length + data.masukan.length} faktur`);
    } catch (err) {
      setPreview(null);
      toast.error(unwrapError(err) || "Gagal memuat preview");
    } finally {
      setLoading(false);
    }
  };

  const generateExport = async () => {
    setExporting(true);
    try {
      const job = unwrap(await api.post("/efaktur/export", { period, job_type: jobType }));
      setLastExport(job);
      toast.success(`Berkas ekspor dibuat: ${job.faktur_count} faktur`);
      loadExports();
      loadFakturs();
    } catch (err) {
      toast.error(unwrapError(err) || "Gagal membuat file ekspor");
    } finally {
      setExporting(false);
    }
  };

  const downloadFile = (key, job = lastExport) => {
    const content = job?.files?.[key];
    if (!content) {
      toast.error(`File ${key} tidak ditemukan`);
      return;
    }
    const ext = FILE_LABELS[key]?.[1] || "txt";
    const blob = new Blob([content], { type: ext === "csv" ? "text/csv" : "application/xml" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `efaktur_${key}_${job.period}.${ext}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const redownload = async (jobId) => {
    try {
      const job = unwrap(await api.get(`/efaktur/exports/${jobId}`));
      setLastExport(job);
    } catch (err) {
      toast.error(unwrapError(err));
    }
  };

  const keluaranColumns = [
    { key: "ref", label: "Rujukan", primary: true, render: (f) => <span className="text-xs font-medium tabular-nums">{f.ref}</span> },
    { key: "nsfp", label: "NSFP", render: (f) => <span className="text-xs tabular-nums">{f.nsfp || "—"}</span> },
    { key: "tanggal_faktur", label: "Tanggal", render: (f) => formatDateID(f.tanggal_faktur) },
    { key: "nama_pembeli", label: "Pembeli", render: (f) => <span className="block truncate max-w-xs">{f.nama_pembeli}</span> },
    { key: "dpp", label: "DPP", numeric: true, sortable: true, render: (f) => formatCurrency(f.dpp) },
    { key: "ppn", label: "PPN", numeric: true, sortable: true, render: (f) => formatCurrency(f.ppn) },
    { key: "status", label: "Status", render: (f) => <StatusPill status={f.status} /> },
  ];
  const masukanColumns = [
    { key: "faktur_no", label: "No Faktur Vendor", primary: true, render: (f) => <span className="text-xs tabular-nums">{f.faktur_no || "—"}</span> },
    { key: "tanggal_faktur", label: "Tanggal", render: (f) => formatDateID(f.tanggal_faktur) },
    { key: "nama_penjual", label: "Penjual", render: (f) => <span className="block truncate max-w-xs">{f.nama_penjual}</span> },
    { key: "dpp", label: "DPP", numeric: true, render: (f) => formatCurrency(f.dpp) },
    { key: "ppn", label: "PPN", numeric: true, render: (f) => formatCurrency(f.ppn) },
    { key: "validation_issues", label: "Catatan", render: (f) => <span className="text-xs text-muted-foreground">{(f.validation_issues || []).join("; ") || "—"}</span> },
  ];
  const historyColumns = [
    { key: "period", label: "Periode", primary: true },
    { key: "job_type", label: "Tipe", render: (e) => <Badge variant="outline">{e.job_type}</Badge> },
    { key: "faktur_count", label: "Jumlah", numeric: true },
    { key: "total_ppn", label: "Total PPN", numeric: true, render: (e) => formatCurrency(e.total_ppn) },
    { key: "created_at", label: "Tanggal", render: (e) => new Date(e.created_at).toLocaleString("id-ID") },
  ];
  const fakturColumns = [
    ...keluaranColumns.slice(0, 2),
    { key: "source_no", label: "Invoice", render: (f) => <span className="text-xs">{f.source_no}</span> },
    { key: "tanggal_faktur", label: "Tanggal", render: (f) => formatDateID(f.tanggal_faktur) },
    { key: "ppn", label: "PPN", numeric: true, render: (f) => formatCurrency(f.ppn) },
    { key: "status", label: "Status", render: (f) => <StatusPill status={f.status} /> },
  ];

  const notPkp = company && (company.configured === false || company.is_pkp === false);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="efaktur-export">
      <PageHeader
          icon={FileText}
          title="e-Faktur Export"
          subtitle="Faktur Pajak keluaran per invoice — berkas impor XML Coretax; NSFP dicatat dari DJP"
          className="mb-0 md:mb-0"
        />

      {notPkp && (
        <Alert data-testid="efaktur-profile-alert">
          <AlertTriangle className="h-4 w-4" />
          <AlertDescription>
            {company.configured === false
              ? "Profil Pajak entitas belum diatur — atur PKP/non-PKP di tab PPN sebelum membuat e-Faktur."
              : "Entitas tercatat non-PKP — tidak menerbitkan Faktur Pajak. Ubah Profil Pajak di tab PPN bila sudah dikukuhkan PKP."}
          </AlertDescription>
        </Alert>
      )}

      <Card data-testid="export-form-card">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <FileText className="h-4 w-4" />
            Buat file ekspor
          </CardTitle>
          <CardDescription>
            Pilih masa pajak, tampilkan preview, lalu buat berkas impor. Ekspor ulang memakai dokumen & rujukan yang sama.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="efaktur-period">Masa Pajak</Label>
              <Input
                id="efaktur-period"
                type="month"
                value={period}
                onChange={(e) => { setPeriod(e.target.value); setPreview(null); }}
                data-testid="period-input"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="job-type">Tipe Faktur</Label>
              <Select value={jobType} onValueChange={(v) => { setJobType(v); setPreview(null); }}>
                <SelectTrigger id="job-type" data-testid="job-type-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="keluaran">Faktur Keluaran (Penjualan)</SelectItem>
                  <SelectItem value="masukan">Faktur Masukan (Pembelian)</SelectItem>
                  <SelectItem value="all">Keduanya</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={loadPreview} disabled={loading} data-testid="preview-btn">
              {loading ? <RefreshCw className="animate-spin" /> : <Eye />}
              {loading ? "Memuat…" : "Preview"}
            </Button>
            <Button
              onClick={generateExport}
              disabled={exporting || !preview || !canExport}
              data-testid="generate-btn"
            >
              {exporting ? <RefreshCw className="animate-spin" /> : <Download />}
              {exporting ? "Membuat…" : "Buat file ekspor"}
            </Button>
            {!preview && <span className="text-xs text-muted-foreground">Tampilkan preview dulu untuk mengaktifkan ekspor.</span>}
          </div>
        </CardContent>
      </Card>

      {preview && (
        <Card data-testid="preview-card">
          <CardHeader>
            <CardTitle>Preview Data</CardTitle>
            <CardDescription>
              {preview.keluaran.length} faktur keluaran | DPP: {formatCurrency(preview.total_dpp)} | PPN: {formatCurrency(preview.total_ppn)}
              {preview.warning_count > 0 && ` | ${preview.warning_count} perlu diperiksa`}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Tabs defaultValue="keluaran">
              <TabsList>
                <TabsTrigger value="keluaran">Keluaran ({preview.keluaran.length})</TabsTrigger>
                <TabsTrigger value="missing" data-testid="efaktur-tab-missing">Perlu Faktur ({preview.missing_faktur.length})</TabsTrigger>
                <TabsTrigger value="digunggung">Digunggung ({preview.digunggung.length})</TabsTrigger>
                <TabsTrigger value="masukan">Masukan ({preview.masukan.length})</TabsTrigger>
              </TabsList>
              <TabsContent value="keluaran">
                <DataTable
                  rows={preview.keluaran}
                  columns={keluaranColumns}
                  keyField="id"
                  rowTestIdPrefix="efaktur-keluaran-row"
                  empty={<div className="p-3"><EmptyState title="Tidak ada faktur keluaran" description="Dokumen Faktur Pajak dibuat saat invoice AR ber-PPN diterbitkan." /></div>}
                />
              </TabsContent>
              <TabsContent value="missing">
                <DataTable
                  rows={preview.missing_faktur}
                  keyField="invoice_id"
                  rowTestIdPrefix="efaktur-missing-row"
                  columns={[
                    { key: "invoice_no", label: "Invoice", primary: true },
                    { key: "invoice_date", label: "Tanggal", render: (r) => formatDateID(r.invoice_date) },
                    { key: "ppn", label: "PPN", numeric: true, render: (r) => formatCurrency(r.ppn) },
                  ]}
                  empty={<div className="p-3"><EmptyState title="Semua invoice ber-PPN punya Faktur Pajak" description="Invoice lama tanpa dokumen faktur dibuatkan saat ekspor bila identitas pembeli lengkap." /></div>}
                />
              </TabsContent>
              <TabsContent value="digunggung">
                <DataTable
                  rows={preview.digunggung}
                  keyField="source_id"
                  rowTestIdPrefix="efaktur-digunggung-row"
                  columns={[
                    { key: "tanggal", label: "Tanggal", primary: true, render: (r) => formatDateID(r.tanggal) },
                    { key: "harga_jual", label: "Harga Jual", numeric: true, render: (r) => formatCurrency(r.harga_jual) },
                    { key: "ppn_aturan", label: "PPN aturan", numeric: true, render: (r) => formatCurrency(r.ppn_aturan) },
                    { key: "ppn_tercatat", label: "PPN tercatat", numeric: true, render: (r) => formatCurrency(r.ppn_tercatat) },
                    { key: "validation_issues", label: "Catatan", render: (r) => <span className="text-xs text-muted-foreground">{r.validation_issues.join("; ") || "—"}</span> },
                  ]}
                  empty={<div className="p-3"><EmptyState title="Tidak ada penjualan toko ber-PPN" description="Penjualan restoran dikenai PBJT daerah, bukan PPN." /></div>}
                />
              </TabsContent>
              <TabsContent value="masukan">
                <DataTable
                  rows={preview.masukan}
                  columns={masukanColumns}
                  keyField="source_id"
                  rowTestIdPrefix="efaktur-masukan-row"
                  empty={<div className="p-3"><EmptyState title="Tidak ada faktur masukan" description="Tidak ada GR terposting pada masa ini." /></div>}
                />
              </TabsContent>
            </Tabs>
          </CardContent>
        </Card>
      )}

      {lastExport && (
        <Alert data-testid="download-alert">
          <CheckCircle2 className="h-4 w-4" />
          <AlertDescription>
            <div className="font-semibold mb-2">
              Berkas ekspor masa {lastExport.period} siap. Unggah XML ke Coretax, lalu catat NSFP yang diberikan DJP.
            </div>
            <div className="flex gap-2 flex-wrap">
              {Object.keys(lastExport.files || {}).map((key) => (
                <Button key={key} size="sm" variant="outline" onClick={() => downloadFile(key)} data-testid={`download-${key.replace("_", "-")}`}>
                  <Download /> {FILE_LABELS[key]?.[0] || key}
                </Button>
              ))}
            </div>
            {(lastExport.skipped || []).length > 0 && (
              <p className="mt-2 text-xs">
                {lastExport.skipped.length} invoice belum bisa dibuatkan Faktur Pajak: {lastExport.skipped.map((s) => `${s.invoice_no} (${s.issue})`).join("; ")}
              </p>
            )}
          </AlertDescription>
        </Alert>
      )}

      <Card data-testid="efaktur-documents-card">
        <CardHeader>
          <CardTitle>Faktur Pajak keluaran — {period}</CardTitle>
          <CardDescription>Satu dokumen per invoice ber-PPN. Status: Draft → Exported (diunggah) → Disetujui (NSFP tercatat).</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          <DataTable
            rows={fakturs.map((f) => ({ ...f, ref: f.doc_no }))}
            columns={fakturColumns}
            keyField="id"
            rowTestIdPrefix="efaktur-doc-row"
            rowAction={(f) => (
              <RowActions
                primary={{ label: "Catat NSFP", icon: Hash, onClick: () => setNsfpTarget(f),
                           hidden: !canExport || f.status !== "exported", testId: `efaktur-nsfp-${f.id}` }}
              />
            )}
            empty={<EmptyState title="Belum ada Faktur Pajak" description="Faktur Pajak dibuat saat invoice AR ber-PPN diterbitkan oleh entitas PKP." />}
          />
        </CardContent>
      </Card>

      <Card data-testid="export-history-card">
        <CardHeader>
          <CardTitle>Riwayat ekspor</CardTitle>
        </CardHeader>
        <CardContent>
          <DataTable
            rows={exports}
            columns={historyColumns}
            keyField="id"
            rowTestIdPrefix="efaktur-history-row"
            rowAction={(e) => (
              <RowActions primary={{ label: "Unduh", icon: Download, onClick: () => redownload(e.id), testId: `efaktur-redownload-${e.id}` }} />
            )}
            empty={<EmptyState title="Belum ada ekspor" description="Riwayat ekspor e-Faktur akan muncul di sini setelah file pertama dibuat." />}
          />
        </CardContent>
      </Card>

      <NsfpDialog target={nsfpTarget} onClose={() => setNsfpTarget(null)} onSaved={loadFakturs} />
    </div>
  );
}
