/** MyApprovals — "Pusat Persetujuan": SATU inbox approval untuk semua modul.
 *
 * Semua path lama (/finance/approvals, /hr/approvals, …) di-redirect ke sini.
 * Tab: Antrean (kartu filter per tipe dokumen + quick approve/reject, swipe di mobile)
 * dan Delegasi (sebelumnya hanya ada di ApprovalCenter yang tidak pernah ter-render).
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import AIActionsPage from "@/portals/ai/AIActionsPage";
import { approvalDocPath, canOpenPath } from "@/lib/unifiedNav";
import {
  Inbox, RefreshCw, ShoppingCart, Package, Sliders, Wallet,
  ClipboardCheck, Sparkles, AlertTriangle, ShoppingBag,
  Check, X, ChevronRight, CalendarDays, CreditCard, ArrowLeftRight, PiggyBank, FileText, Receipt, Clock, Undo2, Send, Trash2, Truck, Scale, Gift,
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter,
} from "@/components/ui/dialog";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import PageHeader, { HubHeaderProvider } from "@/components/shared/PageHeader";
import ListToolbar, { StatusTabs } from "@/components/shared/ListToolbar";
import { approveBody, confirmQueueItem, isStale, seenVersion } from "@/components/shared/approvalDecision";
import { postMoneyOut } from "@/components/shared/lowFunds";
import ApprovalDelegations, { APPROVAL_ENTITY_LABELS, QUEUE_ONLY_LABELS } from "@/components/shared/ApprovalDelegations";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import StatusPill from "@/components/shared/StatusPill";
import UrgentPurchaseReview from "@/components/shared/UrgentPurchaseReview";
import { fmtRelative, fmtApprovalAmount } from "@/lib/format";
import { cn } from "@/lib/utils";
import { toast } from "sonner";

/** Tipe dokumen yang bisa masuk antrean. Kartu filter hanya tampil untuk tipe yang
 * punya item menunggu (sebelumnya hanya 4 tipe statis → cuti, payment request, dll.
 * tidak bisa difilter). */
const ENTITY_ICONS = {
  purchase_request:  ClipboardCheck,
  purchase_order:    ShoppingCart,
  stock_adjustment:  Sliders,
  employee_advance:  Wallet,
  urgent_purchase:   ShoppingBag,
  leave_request:     CalendarDays,
  reimbursement:     Receipt,
  overtime:          Clock,
  cash_voucher:      FileText,
  fund_transfer:     ArrowLeftRight,
  credit_note:       Undo2,
  petty_cash:        Wallet,
  payment_request:   CreditCard,
  stock_transfer:    ArrowLeftRight,
  budget:            PiggyBank,
  ar_invoice:        FileText,
  ar_invoice_send:   Send,
  payment_cancellation: Undo2,
  service_charge:    Receipt,
  incentive_run:     Gift,
  item_master:       Package,
  stock_opname:      ClipboardCheck,
  stock_waste:       Trash2,
  transfer_shortage: Truck,
  gr_price_variance: Scale,
};

const FORECAST_GUARD_PERMS = ["executive.dashboard.read", "finance.report.profit_loss"];

export default function MyApprovals() {
  const { user } = useAuth();
  // queue | ai (usulan Asisten AI — dulu menu "Persetujuan AI", audit 30 Nov F1) | delegation
  const [params, setParams] = useSearchParams();
  const showAI = canOpenPath(user, "/ai");
  const [view, setViewState] = useState(() => (params.get("view") === "ai" && showAI ? "ai" : params.get("view") === "delegation" ? "delegation" : "queue"));
  const setView = (v) => { setViewState(v); setParams(v === "queue" ? {} : { view: v }, { replace: true }); };
  const [aiCount, setAiCount] = useState(0);
  useEffect(() => {
    if (!showAI) return;
    api.get("/ai/agent/actions", { params: { status: "pending,executing", limit: 200 }, scope: false })
      .then((r) => setAiCount((unwrap(r) || []).length)).catch(() => {});
  }, [showAI]);
  const [tab, setTab] = useState("all");      // filter tipe dokumen
  const [items, setItems] = useState([]);
  const [counts, setCounts] = useState({});
  const [loading, setLoading] = useState(true);
  const [guardLogs, setGuardLogs] = useState({});
  const [actioning, setActioning] = useState(null);
  const [rejectModal, setRejectModal] = useState(null); // {item, action}
  const [rejectReason, setRejectReason] = useState("");
  const [reviewUp, setReviewUp] = useState(null); // urgent purchase: struk & akun GL diperiksa sebelum disetujui (M-242, M-247)

  async function load() {
    setLoading(true);
    try {
      const params = tab === "all" ? {} : { entity_type: tab };
      const [q, c] = await Promise.all([
        api.get("/approvals/queue", { params: { ...params, per_page: 200 } }),
        api.get("/approvals/counts"),
      ]);
      const queue = unwrap(q) || [];
      setItems(queue);
      setCounts((unwrap(c) || {}).by_entity || {});
      // Badge Forecast Guard hanya untuk peran yang boleh membaca log-nya (API: executive.dashboard.read |
      // finance.report.profit_loss) — peran lain tidak memanggil endpoint yang pasti 403.
      if (permitted(user, FORECAST_GUARD_PERMS)) {
        try {
          const lr = await api.get("/forecasting/guard/logs", { params: { days: 30, limit: 500 } });
          const logs = unwrap(lr) || [];
          const map = {};
          logs.forEach(l => { if (l.source_id) map[l.source_id] = l; });
          setGuardLogs(map);
        } catch { /* empty */ }
      }
    } catch {
      toast.error("Gagal memuat queue");
    } finally { setLoading(false); }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- muat ulang per tab; user hanya dibaca untuk izin badge
  useEffect(() => { load(); }, [tab]);

  const totalCount = useMemo(
    () => Object.values(counts || {}).reduce((s, v) => s + (v || 0), 0),
    [counts],
  );

  /** Dokumen sudah diputuskan: keluar dari daftar dan angkanya di tab & filter ikut turun. */
  function removeDecided(item) {
    setItems((arr) => arr.filter((x) => x.entity_id !== item.entity_id));
    setCounts((c) => ({ ...c, [item.entity_type]: Math.max(0, (c[item.entity_type] || 0) - 1) }));
  }

  async function quickAction(item, action, reason = null) {
    // M-100: tombol maupun geser hanya MEMBUKA ringkasan; dokumen disetujui sesudah tombol di dialog ditekan
    const ok = action !== "approve" || await confirmQueueItem(item, itemTitle(item));
    if (!ok) return;
    setActioning(`${item.entity_id}-${action}`);
    try {
      const body = {
        entity_type: item.entity_type,
        entity_id: item.entity_id,
        action,
        ...seenVersion(item),
      };
      if (action === "reject") body.reason = reason || "-";
      else body.note = reason || "";
      if (!(await postMoneyOut("/approvals/quick-action", action === "approve" ? approveBody(item, ok, body) : body))) return;
      const next = action === "approve" && item.next_step_label;
      const done = action === "reject" ? (item.reject_label ? "Dikembalikan" : "Ditolak") : item.approve_label ? `Berhasil: ${item.approve_label}` : "Disetujui";
      toast.success(`${done} — ${itemTitle(item)}${next ? `. Lanjut ke tahap ${next}` : ""}`);
      removeDecided(item);
    } catch (e) {
      toast.error(e?.response?.data?.errors?.[0]?.message || (action === "approve" ? "Gagal menyetujui" : "Gagal menolak"));
      if (isStale(e)) load();
    } finally { setActioning(null); }
  }

  // Kartu filter: "Semua" + tiap tipe yang punya antrean (+ tipe yang sedang dipilih).
  const filterTypes = useMemo(
    () => Object.keys(counts || {}).filter((k) => (counts[k] || 0) > 0 || k === tab),
    [counts, tab],
  );

  return (
    <HubHeaderProvider>
      <div className="space-y-3 max-w-6xl mx-auto" data-testid="my-approvals-page">
        <PageHeader hub
          icon={Inbox}
          title="Pusat Persetujuan"
          subtitle="Dokumen dari semua modul yang bisa Anda putuskan sekarang."
          actions={
            <Button variant="outline" onClick={load} data-testid="my-approvals-refresh">
              <RefreshCw className={cn(loading && "animate-spin")} /> Muat ulang
            </Button>
          }
        />

        <Tabs value={view} onValueChange={setView} data-testid="approval-center">
          <TabsList>
            <TabsTrigger value="queue" data-testid="tab-queue">
              Antrean
              {totalCount > 0 && (
                <span className="ml-0.5 rounded-full bg-foreground/10 px-1.5 text-xs leading-4 tabular-nums">{totalCount}</span>
              )}
            </TabsTrigger>
            {showAI && (
              <TabsTrigger value="ai" data-testid="tab-ai-proposals">
                Usulan AI
                {aiCount > 0 && (
                  <span className="ml-0.5 rounded-full bg-foreground/10 px-1.5 text-xs leading-4 tabular-nums">{aiCount}</span>
                )}
              </TabsTrigger>
            )}
            <TabsTrigger value="delegation" data-testid="tab-delegation">Delegasi</TabsTrigger>
          </TabsList>

          <TabsContent value="queue" className="space-y-3">
        {/* Satu kartu daftar: filter tipe di atas, baris antrean bergaris pemisah — bukan kartu per item (§10.3). */}
        <div className="glass-card overflow-hidden">
          <ListToolbar>
            <StatusTabs
              value={tab}
              onChange={setTab}
              ariaLabel="Filter tipe dokumen"
              testId="approval-kpi"
              tabTestId={(k) => (k === "all" ? "stat-total" : `stat-${k}`)}
              options={[
                { key: "all", label: <>Semua <Count n={totalCount} /></> },
                ...filterTypes.map((key) => ({
                  key,
                  label: <>{APPROVAL_ENTITY_LABELS[key] || QUEUE_ONLY_LABELS[key] || key.replace(/_/g, " ")} <Count n={counts?.[key] ?? 0} /></>,
                })),
              ]}
            />
          </ListToolbar>
        {loading ? <div className="p-3"><LoadingState rows={6} /></div> : (
          items.length === 0 ? (
            <EmptyState icon={Sparkles} title="Tidak ada approval menunggu"
              description="Semua dokumen yang membutuhkan aksi Anda sudah selesai." />
          ) : (
            <div className="divide-y divide-border/50">
              <AnimatePresence>
                {items.map((it, i) => (
                  <SwipeRow
                    key={it.entity_id}
                    item={it}
                    index={i}
                    guardLog={guardLogs[it.entity_id]}
                    busy={actioning?.startsWith(it.entity_id)}
                    docPath={approvalDocPath(user, it.link)}
                    onApprove={() => (it.entity_type === "urgent_purchase" ? setReviewUp(it) : quickAction(it, "approve"))}
                    onReject={() => { setRejectModal({ item: it }); setRejectReason(""); }}
                  />
                ))}
              </AnimatePresence>
            </div>
          )
        )}
        </div>

          </TabsContent>

          {showAI && (
            <TabsContent value="ai">
              <AIActionsPage embedded onCount={setAiCount} />
            </TabsContent>
          )}
          <TabsContent value="delegation">
            <ApprovalDelegations />
          </TabsContent>
        </Tabs>

        <UrgentPurchaseReview
          id={reviewUp?.entity_id}
          onClose={() => setReviewUp(null)}
          onApproved={() => { removeDecided(reviewUp); setReviewUp(null); }}
          onReject={() => { setRejectModal({ item: reviewUp }); setRejectReason(""); setReviewUp(null); }}
        />

        {/* Reject confirm modal */}
        <Dialog open={!!rejectModal} onOpenChange={(v) => !v && setRejectModal(null)}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle>{rejectModal?.item?.reject_label ? "Kembalikan ke pembuatnya" : `Tolak ${rejectModal?.item?.label}`}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <p className="text-sm text-muted-foreground">
                <span className="font-mono">{rejectModal && itemTitle(rejectModal.item)}</span> — {fmtApprovalAmount(rejectModal?.item)}
              </p>
              <div>
                <label className="text-xs font-semibold">Alasan</label>
                <Textarea value={rejectReason} onChange={(e) => setRejectReason(e.target.value)}
                          placeholder={rejectModal?.item?.reject_label ? "Mis. nominal atau pelanggannya salah" : "Mis. budget belum cukup, vendor belum diverifikasi, …"}
                          rows={3} data-testid="reject-reason-input" />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setRejectModal(null)}>Batal</Button>
              <Button variant="destructive"
                      onClick={async () => {
                        if (!rejectModal) return;                 // klik kedua saat dialog sedang menutup
                        if (!rejectReason.trim()) { toast.error("Alasan wajib"); return; }
                        const it = rejectModal.item;
                        setRejectModal(null);
                        await quickAction(it, "reject", rejectReason.trim());
                      }}
                      data-testid="reject-confirm-btn">
                {rejectModal?.item?.reject_label || "Konfirmasi Tolak"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>
    </HubHeaderProvider>
  );
}

function Count({ n }) {
  return <span className="ml-1 rounded-full bg-foreground/10 px-1.5 text-[11px] leading-4 tabular-nums">{n}</span>;
}

const itemTitle = (it) => it.title || it.doc_no || it.entity_id?.slice(0, 8);

function SwipeRow({ item, index, guardLog, busy, docPath, onApprove, onReject }) {
  const Icon = ENTITY_ICONS[item.entity_type] || Inbox;
  const isSevere = guardLog?.severity === "severe";
  const isMild   = guardLog?.severity === "mild";
  const title = itemTitle(item);
  const canReject = item.can_reject !== false;                        // selisih harga GR: diselesaikan lewat batal penerimaan (M-160)
  const refuse = item.reject_label || "Tolak";                        // draf invoice: "Kembalikan" ke pembuatnya (M-473)
  const verb = item.approve_label || (item.entity_type === "urgent_purchase" ? "Periksa & setujui" : "Setujui");
  const party = item.party && !title.includes(item.party) ? item.party : null;

  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, x: 60, scale: 0.96 }}
      drag="x"
      dragConstraints={{ left: -120, right: 120 }}
      dragElastic={0.2}
      dragSnapToOrigin
      onDragEnd={(_, info) => {
        if (info.offset.x > 90) onApprove();
        else if (info.offset.x < -90 && canReject) onReject();
      }}
      transition={{ delay: Math.min(index * 0.025, 0.4), duration: 0.18 }}
      className={cn(
        "p-3 cursor-grab active:cursor-grabbing select-none border-l-4 border-l-transparent",
        isSevere && "border-l-red-500 bg-red-500/5",
        isMild   && "border-l-amber-500 bg-amber-500/5",
        busy     && "opacity-60",
      )}
    >
      {/* Single-row layout: icon | info | amount | actions */}
      <div className="flex items-center gap-2">

        {/* Icon */}
        <div className="h-8 w-8 rounded-xl bg-aurora/10 flex items-center justify-center shrink-0">
          <Icon className="h-3.5 w-3.5 text-aurora" />
        </div>

        {/* Info block */}
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap leading-tight">
            {docPath ? (
              <Link
                to={docPath}
                className="font-mono text-xs font-semibold truncate hover:underline max-w-[160px] md:max-w-[280px]"
                data-testid={`queue-row-${item.entity_id}`}
                onClick={e => e.stopPropagation()}
              >
                {title}
              </Link>
            ) : (
              <span className="font-mono text-xs font-semibold" data-testid={`queue-row-${item.entity_id}`}>{title}</span>
            )}
            <span className="text-[11px] uppercase tracking-wide text-muted-foreground font-semibold">{item.label}</span>
            <StatusPill status={item.status} label={item.status_label || undefined} />
            {guardLog && (
              <span
                className={cn(
                  "inline-flex items-center gap-0.5 text-[11px] uppercase tracking-wide px-1.5 py-0.5 rounded-full font-bold",
                  isSevere ? "bg-red-500/20 text-red-800 dark:text-red-300" : "bg-amber-500/20 text-amber-800 dark:text-amber-300",
                )}
                title={guardLog.message}
              >
                <AlertTriangle className="h-2.5 w-2.5" />
                {guardLog.severity}
              </span>
            )}
          </div>
          {/* isi dokumen, mis. "Terbuang: Susu UHT −2 liter" (arah stok tidak terlihat dari nominal, M-193) */}
          {item.summary && <div className="text-xs mt-0.5 break-words" data-testid={`queue-summary-${item.entity_id}`}>{item.summary}</div>}
          {item.funds?.short && <div className="text-xs mt-0.5 break-words text-amber-800 dark:text-amber-400" data-testid={`queue-low-funds-${item.entity_id}`}>{item.funds.message}</div>}
          <div className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground mt-0.5">
            <span>
              {item.current_step_label && !item.is_legacy ? <>menunggu <b className="text-foreground">{item.current_step_label}</b></> : "menunggu persetujuan"}
            </span>
            <span aria-hidden="true">·</span>
            <span>{fmtRelative(item.submitted_at || item.created_at)}</span>
            {party && (<><span aria-hidden="true">·</span><span className="truncate">{party}</span></>)}
            {item.outlet_name && (<><span aria-hidden="true">·</span><span className="truncate">{item.outlet_name}</span></>)}
            {(item.amount != null || item.amount_unknown) && (
              <>
                <span aria-hidden="true">·</span>
                <span className="font-semibold text-foreground tabular-nums">{fmtApprovalAmount(item)}</span>
              </>
            )}
          </div>
        </div>

        {/* Inline action buttons */}
        <div className="flex items-center gap-1 shrink-0">
          {/* Aksi baris = outline/ghost (tombol utama hitam/hijau hanya untuk aksi layar, §10.1). */}
          <Button
            size="sm"
            disabled={busy}
            onClick={e => { e.stopPropagation(); onApprove(); }}
            variant="outline"
            className="gap-1 text-emerald-800 dark:text-emerald-400 border-emerald-600/40 hover:bg-emerald-500/10"
            aria-label={`${item.approve_label || "Setujui"} ${title}`}
            data-testid={`quick-approve-${item.entity_id}`}
          >
            <Check className="h-3 w-3" />
            <span className="hidden sm:inline">{verb}</span>
          </Button>
          {canReject && (
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={e => { e.stopPropagation(); onReject(); }}
              className="gap-1 text-rose-700 dark:text-rose-400 hover:bg-rose-500/10"
              aria-label={`${refuse} ${title}`}
              data-testid={`quick-reject-${item.entity_id}`}
            >
              <X className="h-3 w-3" />
              <span className="hidden sm:inline">{refuse}</span>
            </Button>
          )}
          {docPath && (
            <Link to={docPath} onClick={e => e.stopPropagation()}>
              <Button size="icon-sm" variant="ghost" aria-label="Buka detail" data-testid={`detail-${item.entity_id}`}>
                <ChevronRight className="h-3.5 w-3.5" />
              </Button>
            </Link>
          )}
        </div>
      </div>

      {/* Mobile swipe hint — satu kali di baris pertama saja */}
      {index === 0 && (
        <p className="md:hidden text-xs text-muted-foreground mt-1.5 text-center italic">
          Geser kanan = {(item.approve_label || "setujui").toLowerCase()} (ditanya dulu){canReject && ` · kiri = ${refuse.toLowerCase()}`}
        </p>
      )}
    </motion.div>
  );
}
