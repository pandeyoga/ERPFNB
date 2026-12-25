/** /ai/settings — Pemakaian & Pengaturan AI (izin ai.agent.admin): tombol darurat, aksi tulis, anggaran bulanan,
 * batas KERAS per pengguna & per fitur, override per peran, jam tenang notifikasi otomasi, riwayat versi kebijakan,
 * kesehatan AI & WhatsApp, status mesin suara (STT/TTS), serta pemakaian & biaya per fitur / pengguna / hari.
 * Backend: routers/ai.py (/policy, /policy/versions, /health, /usage, /quality), /ai/agent/voice/config. */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Settings2, Wallet, Cpu, Activity, AlertTriangle, Trash2, Users, History, HeartPulse } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import DataTable from "@/components/shared/DataTable";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { InlineHelp } from "@/components/shared/InlineHelp";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import { FormActionBar } from "@/components/shared/UnsavedChanges";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { fmtDateTime, fmtNumber, periodJakarta, fmtPct } from "@/lib/format";

export const FEATURE_LABELS = {
  agent: "Asisten AI (agen)",
  gl_categorize: "Kategori GL otomatis",
  ocr_receipt: "OCR struk / invoice",
  journal_generator: "Generator jurnal",
  exec_qa: "Executive Q&A",
  exec_qa_legacy: "Insights (lama)",
  opname_variance: "Analisis selisih opname",
  vendor_recommend: "Rekomendasi vendor",
  daily_briefing: "Daily briefing",
  seo: "SEO konten",
  ai_recon: "Rekonsiliasi bank AI",
  close_assistant: "Asisten tutup buku",
  knowledge_ocr: "Baca dokumen pengetahuan",
  pricelist_read: "Baca price list supplier",
  settlement_read: "Baca settlement EDC/QRIS",
  smart_import_map: "Impor Cerdas (pemetaan kolom)",
  vendor_statement_read: "Baca statement supplier",
  admin_test: "Tes koneksi",
};

// Label field kebijakan untuk riwayat versi
const POLICY_FIELDS = {
  enabled: "AI aktif", write_actions_enabled: "Aksi tulis AI", monthly_budget_usd: "Anggaran bulanan",
  alert_pct: "Ambang peringatan", agent_effort: "Kedalaman berpikir", agent_max_steps: "Maks. langkah",
  practice_mode: "Mode latihan", mask_pii: "Samarkan data pribadi", retention_days: "Retensi data AI",
  user_monthly_budget_usd: "Batas per pengguna", feature_budgets_usd: "Batas per fitur", role_overrides: "Override per peran",
  quiet_hours: "Jam tenang",
};

const BUDGET_MODES = [
  { value: "inherit", label: "Ikut batas bawaan" },
  { value: "unlimited", label: "Tanpa batas" },
  { value: "limit", label: "Batas khusus" },
];

const EFFORTS = [
  { value: "low", label: "Rendah — cepat & hemat" },
  { value: "medium", label: "Sedang" },
  { value: "high", label: "Tinggi — disarankan" },
  { value: "max", label: "Maksimal — paling teliti, paling mahal" },
];

const usd = (v) => `$${Number(v || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const thisMonth = () => periodJakarta();

export function toForm(p) {
  return {
    enabled: !!p.enabled,
    write_actions_enabled: !!p.write_actions_enabled,
    monthly_budget_usd: p.monthly_budget_usd ?? "",
    alert_pct: p.alert_pct ?? 80,
    agent_effort: p.agent_effort || "high",
    agent_max_steps: p.agent_max_steps ?? 15,
    practice_mode: !!p.practice_mode,
    mask_pii: !!p.mask_pii,
    retention_days: p.retention_days ?? "",
    user_monthly_budget_usd: p.user_monthly_budget_usd ?? "",
    feature_budgets: Object.entries(p.feature_budgets_usd || {}).map(([feature, limit]) => ({ feature, limit: String(limit) })),
    role_overrides: (p.role_overrides || []).map((o) => ({
      role_id: o.role_id, enabled: o.enabled !== false, write_actions_enabled: o.write_actions_enabled !== false,
      budget_mode: o.budget_mode || "inherit", user_monthly_budget_usd: o.user_monthly_budget_usd ?? "",
    })),
    quiet_hours: { enabled: !!p.quiet_hours?.enabled, start: p.quiet_hours?.start || "21:00", end: p.quiet_hours?.end || "07:00" },
  };
}

const numOrNull = (v) => (v === "" || v === null || v === undefined ? null : Number(v));

export function toPayload(f) {
  return {
    enabled: f.enabled, write_actions_enabled: f.write_actions_enabled, agent_effort: f.agent_effort,
    practice_mode: f.practice_mode, mask_pii: f.mask_pii,
    monthly_budget_usd: numOrNull(f.monthly_budget_usd), retention_days: numOrNull(f.retention_days),
    alert_pct: Number(f.alert_pct), agent_max_steps: Number(f.agent_max_steps),
    user_monthly_budget_usd: numOrNull(f.user_monthly_budget_usd),
    feature_budgets_usd: Object.fromEntries(f.feature_budgets.filter((r) => Number(r.limit) > 0).map((r) => [r.feature, Number(r.limit)])),
    role_overrides: f.role_overrides.map((o) => ({
      role_id: o.role_id, enabled: o.enabled, write_actions_enabled: o.write_actions_enabled, budget_mode: o.budget_mode,
      user_monthly_budget_usd: o.budget_mode === "limit" ? numOrNull(o.user_monthly_budget_usd) : null,
    })),
    quiet_hours: f.quiet_hours,
  };
}

/** Field yang berubah saja + versi yang dilihat: simpanan tab ini tidak menimpa perubahan admin lain (server menjawab 409
 *  AI_POLICY_STALE bila versinya basi). */
export function changedPayload(policy, form) {
  const before = toPayload(toForm(policy));
  const now = toPayload(form);
  const changed = Object.entries(now).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(before[k]));
  return { ...Object.fromEntries(changed), expected_version: policy.version ?? 0 };
}

const WA_STATE = {
  open: ["active", "Tersambung"], ok: ["active", "Tersambung"], close: ["rejected", "Terputus"],
  connecting: ["pending", "Menghubungkan"], error: ["error", "Gagal dicek"], not_checked: ["draft", "Belum dicek"],
};
const UNAVAILABLE = { ai_disabled_env: "Dimatikan di server", ai_disabled_policy: "Tombol darurat", no_api_key: "Kunci API kosong" };

/** Kesehatan AI & WhatsApp (GET /ai/health): tombol darurat, run gagal & latensi 24 jam, antrean otomasi, koneksi WA. */
function HealthCard() {
  const [h, setH] = useState(null);
  const [probing, setProbing] = useState(false);
  const load = useCallback((probe) => {
    if (probe) setProbing(true);
    api.get("/ai/health", { params: probe ? { probe_wa: true } : {}, scope: false })
      .then((r) => setH(unwrap(r) || {})).catch(() => setH({})).finally(() => setProbing(false));
  }, []);
  useEffect(() => { load(false); }, [load]);
  const wa = h?.whatsapp;
  const [waStatus, waLabel] = !wa ? ["draft", "…"] : !wa.configured ? ["inactive", "Belum dikonfigurasi"]
    : (WA_STATE[wa.state] || ["draft", wa.state]);
  const sec = (ms) => (ms == null ? "—" : `${(ms / 1000).toLocaleString("id-ID", { maximumFractionDigits: 1 })} dtk`);
  const queue = h?.otomasi ? (h.otomasi.jatuh_tempo || 0) + (h.otomasi.berjalan || 0) + (h.otomasi.notifikasi_tertunda || 0) : null;
  return (
    <Card className="p-4 space-y-3" data-testid="ai-health-card">
      <div className="flex items-center gap-2">
        <CardTitle className="text-base flex-1">Kesehatan AI & WhatsApp</CardTitle>
        <Button size="sm" variant="outline" onClick={() => load(true)} disabled={probing} data-testid="ai-health-probe-wa">
          <HeartPulse /> {probing ? "Mengecek…" : "Cek koneksi WA"}
        </Button>
      </div>
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 nested-cards">
        <CompactStatCard label="Status AI" testId="ai-health-status" value={!h?.ai ? "…" : h.ai.available ? "Aktif" : "Nonaktif"}
          sub={h?.ai ? (h.ai.available ? (h.ai.write_actions_enabled ? "Aksi tulis aktif" : "Aksi tulis dimatikan") : (UNAVAILABLE[h.ai.reason] || h.ai.reason)) : "…"}
          tone={h?.ai && !h.ai.available ? "danger" : "default"} />
        <CompactStatCard label="Run gagal 24 jam" testId="ai-health-failed" value={h?.run_24j ? fmtNumber(h.run_24j.gagal + h.run_24j.terputus) : "…"}
          sub={h?.run_24j ? `dari ${fmtNumber(h.run_24j.total)} permintaan · ${fmtNumber(h.run_24j.terputus)} terputus` : "…"}
          tone={h?.run_24j && h.run_24j.gagal + h.run_24j.terputus > 0 ? "warning" : "default"} />
        <CompactStatCard label="Latensi model rata-rata" testId="ai-health-latency" value={h?.model_24j ? sec(h.model_24j.latensi_rata2_ms) : "…"}
          sub={h?.model_24j ? `${fmtNumber(h.model_24j.panggilan)} panggilan · ${fmtNumber(h.model_24j.galat)} galat` : "…"} />
        <CompactStatCard label="Antrean otomasi" testId="ai-health-queue" value={queue == null ? "…" : fmtNumber(queue)}
          sub={h?.otomasi ? `${fmtNumber(h.otomasi.notifikasi_tertunda || 0)} tertunda jam tenang · ${fmtNumber(h.otomasi.gagal_24j)} gagal 24 jam` : "…"}
          tone={h?.otomasi?.gagal_24j ? "warning" : "default"} />
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="ai-health-wa">
        <span className="font-medium">WhatsApp</span>
        <StatusPill status={waStatus} label={waLabel} />
        {wa && (
          <span className="text-xs text-muted-foreground">
            Provider {wa.provider || "—"} · {fmtNumber(wa.tertaut || 0)} nomor tertaut · 24 jam: {fmtNumber(wa.masuk_24j || 0)} masuk, {fmtNumber(wa.keluar_24j || 0)} keluar
          </span>
        )}
      </div>
    </Card>
  );
}

/** Override per peran (bagian form kebijakan): AI aktif, aksi tulis AI, batas biaya per pengguna. */
function RoleOverridesCard({ roles, rows, onChange, defaultLimit }) {
  const used = new Set(rows.map((r) => r.role_id));
  const nameOf = (id) => roles.find((r) => r.id === id)?.name || id;
  const setRow = (id, patch) => onChange(rows.map((r) => (r.role_id === id ? { ...r, ...patch } : r)));
  const add = (id) => {
    if (!id) return;
    onChange([...rows, { role_id: id, enabled: true, write_actions_enabled: true, budget_mode: "inherit", user_monthly_budget_usd: "" }]);
  };
  const inheritLabel = defaultLimit === "" || defaultLimit == null ? "Ikut bawaan (tanpa batas)" : `Ikut bawaan (${usd(defaultLimit)})`;
  return (
    <Card className="p-4 space-y-3" data-testid="ai-role-overrides-card">
      <div className="flex items-center gap-2 flex-wrap">
        <CardHeader className="p-0 flex-row items-center gap-1.5 space-y-0 flex-1">
          <CardTitle className="text-base">Override per peran</CardTitle>
          <InlineHelp title="Override per peran" content={"Peran tanpa override mengikuti kebijakan umum di atas.\nPengguna dengan beberapa peran mendapat nilai paling longgar (sama seperti izin).\nTombol darurat umum (AI aktif / Aksi tulis) tetap menang atas override."} />
        </CardHeader>
        <SimpleSelect value="" onValueChange={add} ariaLabel="Tambah override peran" testId="ai-role-override-add" className="w-56"
          options={[{ value: "", label: "Tambah peran…" }, ...roles.filter((r) => !used.has(r.id)).map((r) => ({ value: r.id, label: r.name }))]} />
      </div>
      <DataTable rows={rows} keyField="role_id" rowTestIdPrefix="ai-role-override"
        columns={[
          { key: "role_id", label: "Peran", primary: true, render: (r) => nameOf(r.role_id) },
          { key: "enabled", label: "AI aktif", render: (r) => (
            <Switch checked={r.enabled} onCheckedChange={(v) => setRow(r.role_id, { enabled: v })} aria-label={`AI aktif untuk ${nameOf(r.role_id)}`} data-testid={`ai-role-override-enabled-${r.role_id}`} />) },
          { key: "write_actions_enabled", label: "Aksi tulis AI", render: (r) => (
            <Switch checked={r.write_actions_enabled} onCheckedChange={(v) => setRow(r.role_id, { write_actions_enabled: v })} aria-label={`Aksi tulis AI untuk ${nameOf(r.role_id)}`} data-testid={`ai-role-override-writes-${r.role_id}`} />) },
          { key: "budget_mode", label: "Batas per pengguna", render: (r) => (
            <div className="flex items-center gap-2 flex-wrap">
              <SimpleSelect value={r.budget_mode} onValueChange={(v) => setRow(r.role_id, { budget_mode: v })} ariaLabel={`Batas per pengguna ${nameOf(r.role_id)}`} className="w-52"
                options={BUDGET_MODES.map((m) => (m.value === "inherit" ? { ...m, label: inheritLabel } : m))} testId={`ai-role-override-budget-mode-${r.role_id}`} />
              {r.budget_mode === "limit" && (
                <Input type="number" min="0" step="1" className="w-28" value={r.user_monthly_budget_usd} placeholder="USD/bulan" aria-label={`Batas USD ${nameOf(r.role_id)}`}
                  onChange={(e) => setRow(r.role_id, { user_monthly_budget_usd: e.target.value })} data-testid={`ai-role-override-budget-${r.role_id}`} />
              )}
            </div>) },
        ]}
        rowAction={(r) => (
          <Button size="icon-sm" variant="ghost" aria-label={`Hapus override ${nameOf(r.role_id)}`} onClick={() => onChange(rows.filter((x) => x.role_id !== r.role_id))} data-testid={`ai-role-override-remove-${r.role_id}`}>
            <Trash2 />
          </Button>
        )}
        empty={<EmptyState icon={Users} title="Belum ada override" description="Semua peran mengikuti kebijakan umum. Tambah peran untuk mematikan AI atau aksi tulis AI, atau memberi batas biaya khusus." />} />
    </Card>
  );
}

/** Batas biaya per fitur (USD/bulan, semua pengguna): di 100% fitur itu berhenti sampai bulan berikutnya. */
function FeatureBudgetCard({ features, rows, onChange, usedByFeature }) {
  const used = new Set(rows.map((r) => r.feature));
  const labelOf = (id) => FEATURE_LABELS[id] || features.find((f) => f.id === id)?.label || id;
  const add = (id) => { if (id) onChange([...rows, { feature: id, limit: "" }]); };
  return (
    <Card className="p-4 space-y-3" data-testid="ai-feature-budget-card">
      <div className="flex items-center gap-2 flex-wrap">
        <CardHeader className="p-0 flex-row items-center gap-1.5 space-y-0 flex-1">
          <CardTitle className="text-base">Batas per fitur</CardTitle>
          <InlineHelp title="Batas per fitur" content={"Batas keras biaya Claude per bulan untuk satu fitur (semua pengguna).\nAdmin AI diberi peringatan di ambang %; di 100% fitur itu berhenti sampai awal bulan berikutnya."} />
        </CardHeader>
        <SimpleSelect value="" onValueChange={add} ariaLabel="Tambah batas fitur" testId="ai-feature-budget-add" className="w-56"
          options={[{ value: "", label: "Tambah fitur…" }, ...features.filter((f) => !used.has(f.id)).map((f) => ({ value: f.id, label: labelOf(f.id) }))]} />
      </div>
      <DataTable rows={rows} keyField="feature" rowTestIdPrefix="ai-feature-budget"
        columns={[
          { key: "feature", label: "Fitur", primary: true, render: (r) => labelOf(r.feature) },
          { key: "used", label: "Terpakai bulan ini", numeric: true, render: (r) => usd(usedByFeature[r.feature] || 0) },
          { key: "limit", label: "Batas (USD/bulan)", render: (r) => (
            <Input type="number" min="0" step="1" className="w-28" value={r.limit} aria-label={`Batas USD ${labelOf(r.feature)}`}
              onChange={(e) => onChange(rows.map((x) => (x.feature === r.feature ? { ...x, limit: e.target.value } : x)))} data-testid={`ai-feature-budget-input-${r.feature}`} />) },
        ]}
        rowAction={(r) => (
          <Button size="icon-sm" variant="ghost" aria-label={`Hapus batas ${labelOf(r.feature)}`} onClick={() => onChange(rows.filter((x) => x.feature !== r.feature))} data-testid={`ai-feature-budget-remove-${r.feature}`}>
            <Trash2 />
          </Button>
        )}
        empty={<EmptyState icon={Wallet} title="Tanpa batas per fitur" description="Semua fitur hanya dibatasi anggaran umum & batas per pengguna." />} />
    </Card>
  );
}

/** Riwayat versi kebijakan (GET /ai/policy/versions): setiap simpan yang mengubah sesuatu = satu versi. */
function PolicyVersionsCard({ refreshKey }) {
  const [rows, setRows] = useState(null);
  useEffect(() => {
    setRows(null);
    api.get("/ai/policy/versions", { params: { limit: 30 }, scope: false }).then((r) => setRows(unwrap(r) || [])).catch(() => setRows([]));
  }, [refreshKey]);
  return (
    <Card className="p-4 space-y-3" data-testid="ai-policy-versions-card">
      <CardHeader className="p-0"><CardTitle className="text-base">Riwayat versi kebijakan</CardTitle></CardHeader>
      <DataTable rows={rows || []} keyField="version" loading={!rows} rowTestIdPrefix="ai-policy-version"
        columns={[
          { key: "version", label: "Versi", render: (r) => `v${r.version}` },
          { key: "created_at", label: "Tanggal", render: (r) => fmtDateTime(r.created_at) },
          { key: "created_by_name", label: "Oleh", hideOnMobile: true, render: (r) => r.created_by_name || "—" },
          { key: "changed", label: "Perubahan", primary: true, render: (r) => (r.changed || []).map((k) => POLICY_FIELDS[k] || k).join(", ") || "—" },
        ]}
        empty={<EmptyState icon={History} title="Belum ada versi" description="Versi pertama tercatat saat kebijakan disimpan." />} />
    </Card>
  );
}

/** Ringkasan kualitas: keberhasilan run, persetujuan usulan, umpan balik pengguna, otomasi (GET /ai/quality). */
function QualityCard() {
  const [days, setDays] = useState("30");
  const [q, setQ] = useState(null);
  useEffect(() => {
    setQ(null);
    api.get("/ai/quality", { params: { days }, scope: false }).then((r) => setQ(unwrap(r))).catch(() => setQ({}));
  }, [days]);
  const pct = (v) => (v == null ? "—" : fmtPct(v));
  return (
    <Card className="p-4 space-y-3" data-testid="ai-quality-card">
      <div className="flex items-center gap-2">
        <CardTitle className="text-base flex-1">Kualitas</CardTitle>
        <SimpleSelect value={days} onValueChange={setDays} ariaLabel="Rentang kualitas" className="w-36"
          options={[{ value: "7", label: "7 hari" }, { value: "30", label: "30 hari" }, { value: "90", label: "90 hari" }]} />
      </div>
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 nested-cards">
        <CompactStatCard label="Permintaan berhasil" value={pct(q?.run?.persen_berhasil)} sub={q?.run ? `${fmtNumber(q.run.total)} permintaan · median ${q.run.median_detik ?? "—"} dtk` : "…"} />
        <CompactStatCard label="Usulan disetujui" value={pct(q?.aksi?.persen_disetujui)} sub={q?.aksi ? `${fmtNumber(q.aksi.diusulkan)} usulan · ${pct(q.aksi.persen_diedit)} diedit` : "…"} />
        <CompactStatCard label="Pengguna puas" value={pct(q?.umpan_balik?.persen_puas)} sub={q?.umpan_balik ? `👍 ${q.umpan_balik.suka} · 👎 ${q.umpan_balik.tidak_suka}` : "…"}
          tone={q?.umpan_balik?.persen_puas != null && q.umpan_balik.persen_puas < 70 ? "warning" : "default"} />
        <CompactStatCard label="Biaya rata-rata" value={q?.run?.biaya_rata2_usd != null ? usd(q.run.biaya_rata2_usd) : "—"} sub="per permintaan" />
      </div>
      <DataTable rows={q?.umpan_balik?.keluhan_terbaru || []} keyField="session_id" loading={!q} rowTestIdPrefix="ai-complaint"
        columns={[
          { key: "comment", label: "Keluhan terbaru (👎)", primary: true, render: (r) => r.comment || <span className="text-muted-foreground">tanpa catatan</span> },
          { key: "tanggal", label: "Tanggal" },
        ]}
        empty={<EmptyState icon={Activity} title="Belum ada keluhan" description="Jawaban yang ditandai 👎 akan muncul di sini untuk ditinjau." />} />
    </Card>
  );
}

/** Status mesin suara Asisten AI (read-only): STT & TTS server bila URL-nya diisi, selain itu mesin browser. */
function VoiceStatusCard() {
  const { user, can } = useAuth();
  const allowed = can("ai.agent.use"); // endpoint dijaga ai.agent.use — jangan memanggil API yang pasti 403
  const [cfg, setCfg] = useState(null);
  useEffect(() => {
    if (!allowed) { setCfg({ failed: true }); return; }
    api.get("/ai/agent/voice/config", { scope: false }).then((r) => setCfg(unwrap(r) || {})).catch(() => setCfg({ failed: true }));
  }, [allowed]);
  const engine = (k) => (cfg?.[k]?.engine === "server" ? "server" : "browser");
  const rows = [
    { key: "stt", label: "Ucapan → teks (STT)",
      server: "Rekaman dikirim ke server STT (STT_API_URL); audio tidak disimpan.",
      browser: "Pengenal suara bawaan browser (Chrome, Edge, Safari) — audio diproses Google/Apple." },
    { key: "tts", label: "Membacakan jawaban (TTS)",
      server: "Audio dari server TTS (TTS_API_URL); bila gagal memakai suara browser.",
      browser: "Suara bawaan perangkat pengguna (speechSynthesis, bahasa Indonesia)." },
  ];
  return (
    <Card className="p-4 space-y-3" data-testid="ai-voice-card">
      <CardHeader className="p-0 flex-row items-center gap-1.5 space-y-0">
        <CardTitle className="text-base">Suara (voice)</CardTitle>
        <InlineHelp title="Tentang suara" content={"Claude hanya menerima teks: ucapan diubah menjadi teks dulu (STT), lalu jawaban dibacakan (TTS) oleh mesin terpisah.\nPersetujuan usulan aksi tetap lewat klik, tidak lewat suara."} />
      </CardHeader>
      {!cfg ? (
        <p className="text-sm text-muted-foreground">Memuat status suara…</p>
      ) : cfg.failed ? (
        <p className="text-sm text-muted-foreground">
          {allowed ? "Status suara tidak bisa dimuat — pengguna memakai mesin browser." : "Butuh izin Asisten AI (ai.agent.use) untuk melihat status suara."}
        </p>
      ) : (
        <CardContent className="p-0 grid gap-4 md:grid-cols-2">
          {rows.map((r) => (
            <div key={r.key} className="flex items-start justify-between gap-3" data-testid={`ai-voice-${r.key}`}>
              <div className="min-w-0">
                <p className="text-sm font-medium">{r.label}</p>
                <p className="text-xs text-muted-foreground">{engine(r.key) === "server" ? r.server : r.browser}</p>
              </div>
              <StatusPill status={engine(r.key) === "server" ? "active" : "inactive"} label={engine(r.key) === "server" ? "Server" : "Browser"} />
            </div>
          ))}
        </CardContent>
      )}
      {cfg && !cfg.failed && cfg.enabled === false && (
        <p className="text-xs text-amber-800 dark:text-amber-400 flex items-center gap-1.5"><AlertTriangle className="h-3.5 w-3.5" /> AI sedang dimatikan — fitur suara ikut nonaktif.</p>
      )}
      <p className="text-xs text-muted-foreground">
        Mesin server: isi STT_API_URL (tab WhatsApp) / TTS_API_URL (tab AI) di Integrations.{" "}
        {canOpenPath(user, "/admin/integrations") && (
          <Link to="/admin/integrations" className="text-primary underline underline-offset-2" data-testid="ai-voice-settings-link">Buka Integrations</Link>
        )}
      </p>
    </Card>
  );
}

export default function AISettingsPage() {
  const [policy, setPolicy] = useState(null);
  const [form, setForm] = useState(null);
  const [usage, setUsage] = useState(null);
  const [month, setMonth] = useState(thisMonth());
  const [saving, setSaving] = useState(false);
  const [meta, setMeta] = useState({ roles: [], features: [] });
  const [versionKey, setVersionKey] = useState(0);
  const [stale, setStale] = useState("");

  const load = useCallback(() => api.get("/ai/policy", { scope: false }).then((r) => {
    const p = unwrap(r);
    setPolicy(p); setForm(toForm(p)); setMeta({ roles: p.roles || [], features: p.features || [] });
    setStale(""); setVersionKey((k) => k + 1);
  }).catch((e) => toast.error(unwrapError(e))), []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    setUsage(null);
    api.get("/ai/usage", { params: { month }, scope: false }).then((r) => setUsage(unwrap(r))).catch(() => setUsage({}));
  }, [month]);

  const dirty = useMemo(() => policy && form && JSON.stringify(toForm(policy)) !== JSON.stringify(form), [policy, form]);
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));

  const save = async () => {
    setSaving(true);
    try {
      const p = unwrap(await api.put("/ai/policy", changedPayload(policy, form)));
      setPolicy(p); setForm(toForm(p)); setVersionKey((k) => k + 1); setStale("");
      if (p.ignored_fields?.length) {
        toast.warning(`AI dimatikan. Perubahan lain tidak disimpan: ${p.ignored_fields.map((k) => POLICY_FIELDS[k] || k).join(", ")}.`);
      } else toast.success(`Pengaturan AI disimpan (versi ${p.version})`);
    } catch (e) {
      if (e.response?.data?.errors?.[0]?.code === "AI_POLICY_STALE") setStale(unwrapError(e));
      toast.error(unwrapError(e));
    } finally {
      setSaving(false);
    }
  };

  const usedByFeature = useMemo(() => (month === thisMonth()
    ? Object.fromEntries((usage?.by_feature || []).map((r) => [r.feature, r.cost_usd])) : {}), [usage, month]);
  const budget = usage?.budget_usd;
  const pct = budget ? Math.round(((usage?.cost_usd || 0) / budget) * 100) : null;
  const months = useMemo(() => {
    const out = [];
    const d = new Date();
    for (let i = 0; i < 6; i += 1) {
      const m = new Date(d.getFullYear(), d.getMonth() - i, 1);
      const v = `${m.getFullYear()}-${String(m.getMonth() + 1).padStart(2, "0")}`;
      out.push({ value: v, label: m.toLocaleDateString("id-ID", { month: "long", year: "numeric" }) });
    }
    return out;
  }, []);

  const featureCols = [
    { key: "feature", label: "Fitur", primary: true, render: (r) => FEATURE_LABELS[r.feature] || r.feature || "—" },
    { key: "calls", label: "Panggilan", numeric: true, render: (r) => fmtNumber(r.calls) },
    { key: "input_tokens", label: "Token input", numeric: true, hideOnMobile: true, render: (r) => fmtNumber(r.input_tokens) },
    { key: "output_tokens", label: "Token output", numeric: true, hideOnMobile: true, render: (r) => fmtNumber(r.output_tokens) },
    { key: "errors", label: "Galat", numeric: true, render: (r) => fmtNumber(r.errors) },
    { key: "cost_usd", label: "Biaya", numeric: true, render: (r) => usd(r.cost_usd) },
  ];
  const userCols = [
    { key: "user_name", label: "Pengguna", primary: true },
    { key: "calls", label: "Panggilan", numeric: true, render: (r) => fmtNumber(r.calls) },
    { key: "cost_usd", label: "Biaya", numeric: true, render: (r) => usd(r.cost_usd) },
  ];

  return (
    <div className="space-y-3 md:space-y-4" data-testid="ai-settings-page">
      <PageHeader icon={Settings2} title="Pemakaian & Pengaturan AI" subtitle="Tombol darurat, anggaran & batas biaya, override per peran, jam tenang, dan kesehatan AI"
        actions={<SimpleSelect value={month} onValueChange={setMonth} options={months} ariaLabel="Bulan pemakaian" testId="ai-usage-month" className="w-44" />} />

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" data-testid="ai-usage-kpi">
        <CompactStatCard label="Biaya bulan ini" value={usage ? usd(usage.cost_usd) : "…"} icon={Wallet}
          sub={budget ? `${fmtPct(pct, 2)} dari anggaran ${usd(budget)}` : "Tanpa batas anggaran"} tone={pct >= 100 ? "danger" : pct >= (form?.alert_pct || 80) ? "warning" : "default"} />
        <CompactStatCard label="Jumlah panggilan" value={usage ? fmtNumber(usage.calls) : "…"} icon={Activity} />
        <CompactStatCard label="Token input" value={usage ? fmtNumber(usage.input_tokens) : "…"} icon={Cpu} />
        <CompactStatCard label="Token output" value={usage ? fmtNumber(usage.output_tokens) : "…"} icon={Cpu} />
      </div>

      <HealthCard />

      {form && (
        <Card className="p-4 space-y-4" data-testid="ai-policy-card">
          <CardHeader className="p-0 flex-row items-center gap-1.5 space-y-0">
            <CardTitle className="text-base">Kebijakan</CardTitle>
            <InlineHelp title="Tentang biaya" content={"Model: Claude Opus 5.5 — $4 per juta token input, $20 per juta token output; token dari cache jauh lebih murah.\nAnggaran bulanan = peringatan ke admin AI di ambang & 100% (AI tetap jalan).\nBatas per pengguna & per fitur = batas keras: di 100% permintaan baru ditolak sampai bulan berikutnya."} />
          </CardHeader>
          <CardContent className="p-0 grid gap-4 md:grid-cols-2">
            <div className="flex items-start justify-between gap-3">
              <div>
                <Label htmlFor="ai-enabled">AI aktif</Label>
                <p className="text-xs text-muted-foreground">Tombol darurat: matikan untuk menghentikan semua fitur AI.</p>
              </div>
              <Switch id="ai-enabled" checked={form.enabled} onCheckedChange={set("enabled")} data-testid="ai-policy-enabled" />
            </div>
            <div className="flex items-start justify-between gap-3">
              <div>
                <Label htmlFor="ai-writes">Aksi tulis oleh AI</Label>
                <p className="text-xs text-muted-foreground">Buat/ubah/hapus data lewat AI (selalu menunggu persetujuan pengguna).</p>
              </div>
              <Switch id="ai-writes" checked={form.write_actions_enabled} onCheckedChange={set("write_actions_enabled")} data-testid="ai-policy-writes" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ai-budget">Anggaran bulanan semua pengguna (USD, peringatan)</Label>
              <Input id="ai-budget" type="number" min="0" step="1" value={form.monthly_budget_usd} placeholder="Kosong = tanpa batas"
                onChange={(e) => set("monthly_budget_usd")(e.target.value)} data-testid="ai-policy-budget" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ai-alert">Peringatan pada (% anggaran)</Label>
              <Input id="ai-alert" type="number" min="10" max="100" value={form.alert_pct}
                onChange={(e) => set("alert_pct")(e.target.value)} data-testid="ai-policy-alert" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ai-effort">Kedalaman berpikir agen</Label>
              <SimpleSelect id="ai-effort" value={form.agent_effort} onValueChange={set("agent_effort")} options={EFFORTS} ariaLabel="Kedalaman berpikir agen" testId="ai-policy-effort" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ai-steps">Maks. langkah per permintaan</Label>
              <Input id="ai-steps" type="number" min="3" max="40" value={form.agent_max_steps}
                onChange={(e) => set("agent_max_steps")(e.target.value)} data-testid="ai-policy-steps" />
            </div>
            <div className="flex items-start justify-between gap-3">
              <div>
                <Label htmlFor="ai-practice">Mode latihan untuk semua</Label>
                <p className="text-xs text-muted-foreground">Usulan yang disetujui hanya disimulasikan — cocok untuk masa pelatihan.</p>
              </div>
              <Switch id="ai-practice" checked={form.practice_mode} onCheckedChange={set("practice_mode")} data-testid="ai-policy-practice" />
            </div>
            <div className="flex items-start justify-between gap-3">
              <div>
                <Label htmlFor="ai-mask">Samarkan data pribadi</Label>
                <p className="text-xs text-muted-foreground">Telepon, email, NIK, NPWP, rekening & alamat disamarkan sebelum dikirim ke Claude (UU PDP).</p>
              </div>
              <Switch id="ai-mask" checked={form.mask_pii} onCheckedChange={set("mask_pii")} data-testid="ai-policy-mask" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ai-retention">Simpan percakapan & file AI (hari)</Label>
              <Input id="ai-retention" type="number" min="30" max="3650" value={form.retention_days} placeholder="Kosong = simpan selamanya"
                onChange={(e) => set("retention_days")(e.target.value)} data-testid="ai-policy-retention" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ai-user-budget">Batas per pengguna (USD/bulan)</Label>
              <Input id="ai-user-budget" type="number" min="0" step="1" value={form.user_monthly_budget_usd} placeholder="Kosong = tanpa batas"
                onChange={(e) => set("user_monthly_budget_usd")(e.target.value)} data-testid="ai-policy-user-budget" />
              <p className="text-xs text-muted-foreground">Batas keras: di 100% permintaan AI pengguna itu ditolak sampai bulan berikutnya.</p>
            </div>
            <div className="space-y-2 md:col-span-2">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <Label htmlFor="ai-quiet">Jam tenang notifikasi otomasi (WIB)</Label>
                  <p className="text-xs text-muted-foreground">Hasil otomasi biasa ditunda sampai jam tenang selesai; otomasi kritis tetap dikirim.</p>
                </div>
                <Switch id="ai-quiet" checked={form.quiet_hours.enabled} onCheckedChange={(v) => set("quiet_hours")({ ...form.quiet_hours, enabled: v })} data-testid="ai-policy-quiet-enabled" />
              </div>
              {form.quiet_hours.enabled && (
                <div className="flex items-center gap-2">
                  <Input type="time" className="w-32" value={form.quiet_hours.start} aria-label="Jam tenang mulai"
                    onChange={(e) => set("quiet_hours")({ ...form.quiet_hours, start: e.target.value })} data-testid="ai-policy-quiet-start" />
                  <span className="text-sm text-muted-foreground">sampai</span>
                  <Input type="time" className="w-32" value={form.quiet_hours.end} aria-label="Jam tenang selesai"
                    onChange={(e) => set("quiet_hours")({ ...form.quiet_hours, end: e.target.value })} data-testid="ai-policy-quiet-end" />
                </div>
              )}
            </div>
          </CardContent>
          {!form.enabled && (
            <p className="text-xs text-amber-800 dark:text-amber-400 flex items-center gap-1.5"><AlertTriangle className="h-3.5 w-3.5" /> Semua fitur AI akan berhenti setelah disimpan.</p>
          )}
        </Card>
      )}

      {form && (
        <RoleOverridesCard roles={meta.roles} rows={form.role_overrides} onChange={set("role_overrides")} defaultLimit={form.user_monthly_budget_usd} />
      )}

      {form && (
        <div className="grid gap-3 md:gap-4 lg:grid-cols-2">
          <FeatureBudgetCard features={meta.features} rows={form.feature_budgets} onChange={set("feature_budgets")} usedByFeature={usedByFeature} />
          <PolicyVersionsCard refreshKey={versionKey} />
        </div>
      )}

      <VoiceStatusCard />

      <QualityCard />

      <div className="grid gap-3 md:gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card className="p-4 space-y-3">
          <CardHeader className="p-0"><CardTitle className="text-base">Pemakaian per fitur</CardTitle></CardHeader>
          <DataTable columns={featureCols} rows={usage?.by_feature || []} keyField="feature" loading={!usage} rowTestIdPrefix="ai-usage-feature"
            empty={<EmptyState icon={Activity} title="Belum ada pemakaian" description="Pemakaian AI bulan ini akan muncul di sini." />} />
        </Card>
        <Card className="p-4 space-y-3">
          <CardHeader className="p-0"><CardTitle className="text-base">Pemakaian per pengguna</CardTitle></CardHeader>
          <DataTable columns={userCols} rows={usage?.by_user || []} keyField="user_id" loading={!usage} rowTestIdPrefix="ai-usage-user"
            empty={<EmptyState icon={Activity} title="Belum ada pemakaian" />} />
        </Card>
      </div>

      {stale && (
        <Card className="p-4 flex flex-wrap items-center justify-between gap-3" role="alert" data-testid="ai-policy-stale">
          <p className="text-sm text-amber-800 dark:text-amber-400 flex items-center gap-1.5"><AlertTriangle className="h-4 w-4 shrink-0" /> {stale}</p>
          <Button size="sm" variant="outline" onClick={load} data-testid="ai-policy-reload">Muat ulang pengaturan</Button>
        </Card>
      )}

      {form && (
        <FormActionBar dirty={!!dirty} hint="Perubahan berlaku untuk semua pengguna dan tersimpan sebagai versi baru.">
          <Button variant="outline" onClick={() => setForm(toForm(policy))} disabled={!dirty || saving}>Batal</Button>
          <Button onClick={save} disabled={!dirty || saving} data-testid="ai-policy-save">{saving ? "Menyimpan…" : "Simpan"}</Button>
        </FormActionBar>
      )}
    </div>
  );
}
