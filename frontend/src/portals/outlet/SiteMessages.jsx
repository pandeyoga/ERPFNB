/** Pesan dari Situs (M-309): pesan formulir kontak situs untuk toko ini; ditandai sampai dibalas. Balasannya dikirim staf
 * lewat WhatsApp/email sendiri, lalu dicatat di sini. */
import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Mail, MailQuestion, MessageCircle, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import api, { errMsg } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { fmtDateTime } from "@/lib/format";
import { waLink } from "@/lib/publicContact";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import ListToolbar, { ListSearch, StatusTabs } from "@/components/shared/ListToolbar";
import PageHeader from "@/components/shared/PageHeader";
import StatusPill from "@/components/shared/StatusPill";
import TablePager from "@/components/shared/TablePager";
import { useOutletScopeCtx } from "./OutletScopeContext";

const PATH = "/outlet/site-messages";
const STATUS = {
  new: { label: "Belum dibalas", variant: "warning" },
  replied: { label: "Dibalas", variant: "success" },
  done: { label: "Selesai", variant: "neutral" },
};
const HISTORY = { new: "Dibuka lagi", replied: "Ditandai dibalas", done: "Diselesaikan" };
const store = (m) => m.outlet_name || "Umum (Group)";
const PER_PAGE = 20;
const ANY_WIDTH = "[overflow-wrap:anywhere]";      // tautan/kata panjang dari tamu dipatahkan, tidak melebarkan dialog (S5)

/** Pengingat di Dashboard CRM selama masih ada pesan yang belum dibalas. */
export function SiteMessagesNotice() {
  const { user } = useAuth();
  const allowed = canOpenPath(user, PATH);
  const [waiting, setWaiting] = useState(0);
  useEffect(() => {
    if (!allowed) return;
    api.get(PATH, { params: { status: "new", per_page: 1 } })          // toko: konteks TopNav (lib/api.js)
      .then((r) => setWaiting(r.data?.meta?.total || 0)).catch(() => setWaiting(0));      // pengingat saja; daftarnya tetap bisa dibuka
  }, [allowed]);
  if (!waiting) return null;
  return (
    <div className="glass-card p-3 flex flex-wrap items-center gap-3" role="status" data-testid="crm-site-messages-notice">
      <MailQuestion className="h-4 w-4 shrink-0 text-amber-800 dark:text-amber-400" />
      <p className="flex-1 min-w-[12rem] text-sm">{waiting} pesan tamu dari situs belum dibalas.</p>
      <Button asChild size="sm" variant="outline"><Link to={PATH} data-testid="crm-open-site-messages">Buka pesan</Link></Button>
    </div>
  );
}

function MessageDialog({ message: m, onClose, onChanged }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const wa = waLink({ whatsapp: m.phone }, `Halo ${m.name}, kami membalas pesan Anda: "${m.subject}".`);

  const mark = async (status) => {
    if (status === "done" && m.status === "new" && !note.trim()) {
      setError("Pesan ini belum dibalas. Isi alasannya bila memang tidak perlu dibalas, mis. spam atau pesan ganda.");
      return;
    }
    setBusy(status); setError("");
    try {
      const { data } = await api.post(`${PATH}/${m.id}/status`, { status, ...(note.trim() ? { note: note.trim() } : {}) });
      toast.success(`Status pesan: ${STATUS[data.data.status].label}`);
      setNote("");
      onChanged(data.data);
    } catch (e) { setError(errMsg(e, "Status belum tersimpan")); } finally { setBusy(""); }
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-lg" data-testid="site-message-dialog">
        <DialogHeader>
          <DialogTitle className={`px-6 sm:pl-0 ${ANY_WIDTH}`}>{m.subject}</DialogTitle>
          <DialogDescription className={ANY_WIDTH}>{m.name}, {store(m)}, {fmtDateTime(m.created_at)}</DialogDescription>
        </DialogHeader>
        <div className="min-w-0 space-y-3 text-sm">
          <StatusPill status={m.status} {...STATUS[m.status]} />
          <p className={`whitespace-pre-wrap ${ANY_WIDTH} rounded-lg bg-muted/40 p-3 max-h-[40vh] overflow-y-auto`} data-testid="site-message-body">{m.message}</p>
          <div className="flex flex-wrap gap-2">
            {wa && <Button asChild variant="outline"><a href={wa} target="_blank" rel="noreferrer" data-testid="site-message-wa"><MessageCircle className="h-4 w-4" /> Balas ke {m.phone}</a></Button>}
            {m.email && <Button asChild variant="outline" className="max-w-full"><a href={`mailto:${m.email}?subject=${encodeURIComponent(`Balasan: ${m.subject}`)}`} data-testid="site-message-email"><Mail className="h-4 w-4 shrink-0" /> <span className="truncate">Balas ke {m.email}</span></a></Button>}
          </div>
          {(m.history || []).length > 0 && (
            <ul className={`space-y-1 text-xs text-muted-foreground ${ANY_WIDTH}`} data-testid="site-message-history">
              {m.history.map((h) => <li key={`${h.at}-${h.status}`}>{HISTORY[h.status]} oleh {h.by_name || "pengguna"}, {fmtDateTime(h.at)}{h.note ? `: ${h.note}` : ""}</li>)}
            </ul>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="site-message-note">Catatan {m.status === "new" ? "(wajib bila diselesaikan tanpa dibalas)" : "(opsional)"}</Label>
            <Textarea id="site-message-note" rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} data-testid="site-message-note" />
          </div>
          {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400" data-testid="site-message-error">{error}</p>}
        </div>
        <DialogFooter className="gap-2 sm:gap-0">
          {m.status !== "new" && <Button variant="outline" disabled={!!busy} onClick={() => mark("new")} data-testid="site-message-reopen">Buka lagi</Button>}
          {m.status !== "done" && <Button variant="outline" disabled={!!busy} onClick={() => mark("done")} data-testid="site-message-done">Selesai</Button>}
          {m.status === "new" && <Button disabled={!!busy} onClick={() => mark("replied")} data-testid="site-message-replied">Tandai sudah dibalas</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

const COLUMNS = [
  { key: "subject", label: "Pesan", primary: true, render: (m) => (
    <div className={`min-w-0 ${ANY_WIDTH}`}><div className="font-medium">{m.subject}</div><div className="text-xs text-muted-foreground line-clamp-1">{m.message}</div></div>) },
  { key: "name", label: "Pengirim" },
  { key: "outlet_name", label: "Toko", render: store },
  { key: "created_at", label: "Diterima", render: (m) => fmtDateTime(m.created_at) },
  { key: "status", label: "Status", render: (m) => <StatusPill status={m.status} {...STATUS[m.status]} /> },
];

export default function SiteMessages() {
  const { outletId } = useOutletScopeCtx();
  const [params, setParams] = useSearchParams();
  const [status, setStatus] = useState("new");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState({ rows: [], meta: {} });
  const [state, setState] = useState("loading");
  const [open, setOpen] = useState(null);
  const linked = params.get("open");

  const load = useCallback(async () => {
    setState("loading");
    try {
      const res = await api.get(PATH, { params: { status: status === "all" ? undefined : status, q: q.trim() || undefined,
        outlet_id: outletId || undefined, page, per_page: PER_PAGE } });
      setData({ rows: res.data?.data || [], meta: res.data?.meta || {} });
      setState("ready");
    } catch (e) { setState("failed"); toast.error(errMsg(e, "Daftar pesan belum bisa dimuat")); }
  }, [status, q, page, outletId]);
  useEffect(() => { const t = setTimeout(load, q ? 300 : 0); return () => clearTimeout(t); }, [load, q]);
  useEffect(() => { setPage(1); }, [outletId]);
  useEffect(() => {       // tautan notifikasi membuka pesannya langsung
    if (!linked) return;
    api.get(`${PATH}/${linked}`, { scope: false }).then((r) => setOpen(r.data?.data)).catch((e) => toast.error(errMsg(e, "Pesan itu tidak bisa dibuka")));
  }, [linked]);

  const close = () => { setOpen(null); if (linked) setParams({}, { replace: true }); };
  const counts = data.meta.counts || {};
  const options = [...Object.entries(STATUS).map(([key, s]) => ({ key, label: `${s.label} (${counts[key] || 0})` })), { key: "all", label: "Semua" }];

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="site-messages-page">
      <PageHeader icon={MailQuestion} title="Pesan dari Situs" subtitle="Pertanyaan dan keluhan tamu dari formulir kontak situs."
        actions={<Button variant="outline" onClick={load} disabled={state === "loading"} data-testid="site-messages-refresh"><RefreshCw className="h-4 w-4" /> Muat ulang</Button>} />
      <div className="glass-card overflow-hidden">
        <ListToolbar search={<ListSearch value={q} onChange={(v) => { setQ(v); setPage(1); }} placeholder="Cari nama, isi, atau nomor HP" testId="site-messages-search" />}>
          <StatusTabs value={status} onChange={(v) => { setStatus(v); setPage(1); }} options={options} testId="site-messages-status" tabTestId={(k) => `site-messages-status-${k}`} />
        </ListToolbar>
        <DataTable columns={COLUMNS} rows={data.rows} loading={state === "loading" && !data.rows.length} onRowClick={setOpen} rowTestIdPrefix="site-message-row"
          empty={state === "failed"
            ? <EmptyState icon={MailQuestion} title="Daftar pesan belum bisa dimuat" description="Periksa koneksi, lalu tekan Muat ulang." />
            : <EmptyState icon={MailQuestion} title={status === "new" && !q ? "Semua pesan sudah dibalas" : "Tidak ada pesan"} description="Pesan dari halaman Contact di situs muncul di sini." />} />
        <TablePager page={page} pageSize={PER_PAGE} total={data.meta.total || 0} onPage={setPage} testId="site-messages-pager" />
      </div>
      {open && <MessageDialog key={open.id} message={open} onClose={close} onChanged={(m) => { setOpen(m); load(); }} />}
    </div>
  );
}
