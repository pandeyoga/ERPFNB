/**
 * Executive — Budget Increase Requests Inbox.
 *
 * Outlets submit increase requests with reason; Executive approves/rejects.
 * Approved increase amount is added to bucket immediately.
 */
import { useEffect, useState, useCallback } from "react";
import {
  Bell, CheckCircle, XCircle, RefreshCw, ClipboardCheck,
  AlertTriangle, MessageSquare, Wallet, Inbox,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import { toast } from "sonner";
import api from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import PageHeader from "@/components/shared/PageHeader";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import StatusPill from "@/components/shared/StatusPill";
import { fmtRp } from "@/lib/format";
import {
  fetchIncreaseRequests, approveIncrease, rejectIncrease,
  BUCKET_COLORS, bucketLabel, monthLabel,
} from "@/lib/outletBudgetApi";
import dayjs from "dayjs";

const STATUS_LABEL = { pending: "Menunggu", approved: "Disetujui", rejected: "Ditolak" };

export default function BudgetIncreaseRequests() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const canListUsers = permitted(user, "admin.user.read");
  const [status, setStatus] = useState("pending");
  const [items, setItems] = useState([]);
  const [outletsById, setOutletsById] = useState({});
  const [usersById, setUsersById] = useState({});
  const [loading, setLoading] = useState(true);
  const [decision, setDecision] = useState(null); // { kind: 'approve'|'reject', req }
  const [approvedAmount, setApprovedAmount] = useState("");
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const [olRes, usRes] = await Promise.all([
          api.get("/master/outlets"),
          // daftar user hanya untuk pemegang admin.user.read; peran lain memakai nama yang ikut di dokumen
          canListUsers
            ? api.get("/admin/users").catch(() => ({ data: { data: [] } }))
            : Promise.resolve({ data: { data: [] } }),
        ]);
        const m = {};
        for (const o of olRes.data.data || []) m[o.id] = o;
        setOutletsById(m);
        const u = {};
        const users = usRes.data?.data?.items || usRes.data?.data || [];
        for (const usr of users) u[usr.id] = usr;
        setUsersById(u);
      } catch (e) { /* ignore */ }
    })();
  }, [canListUsers]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchIncreaseRequests({ status });
      setItems(res.items || []);
    } catch (e) {
      toast.error("Gagal memuat request");
    } finally {
      setLoading(false);
    }
  }, [status]);
  useEffect(() => { load(); }, [load]);

  const openApprove = (req) => {
    setDecision({ kind: "approve", req });
    setApprovedAmount(String(req.requested_amount));
    setNote("");
  };
  const openReject = (req) => {
    setDecision({ kind: "reject", req });
    setNote("");
  };

  const submitDecision = async () => {
    if (!decision) return;
    setSubmitting(true);
    try {
      if (decision.kind === "approve") {
        const amt = parseFloat(approvedAmount);
        if (!amt || amt <= 0) {
          toast.error("Jumlah disetujui harus lebih dari 0");
          setSubmitting(false);
          return;
        }
        await approveIncrease(decision.req.id, { approvedAmount: amt, note });
        toast.success(decision.req.new_budget ? "Budget bulan itu ditetapkan." : "Budget berhasil ditambahkan.");
      } else {
        if (!note.trim()) {
          toast.error("Alasan penolakan wajib diisi");
          setSubmitting(false);
          return;
        }
        await rejectIncrease(decision.req.id, { note });
        toast.success("Request ditolak");
      }
      setDecision(null);
      await load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memproses");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="budget-increase-requests">
      <PageHeader
        icon={ClipboardCheck}
        title="Increase Requests"
        subtitle="Outlet meminta tambahan budget operasional beserta alasannya; Anda yang memutuskan."
        className="mb-0 md:mb-0"
        actions={
          <>
            <Button variant="outline" onClick={load} data-testid="increase-refresh">
              <RefreshCw /> Muat ulang
            </Button>
            <Button
              variant="outline"
              onClick={() => navigate("/executive/outlet-budgets")}
              data-testid="increase-go-allocation"
            >
              <Wallet /> Budget Allocation
            </Button>
          </>
        }
      />

      <Tabs value={status} onValueChange={setStatus}>
        <TabsList>
          <TabsTrigger value="pending" data-testid="tab-pending">
            <Bell /> Menunggu
          </TabsTrigger>
          <TabsTrigger value="approved" data-testid="tab-approved">
            <CheckCircle /> Disetujui
          </TabsTrigger>
          <TabsTrigger value="rejected" data-testid="tab-rejected">
            <XCircle /> Ditolak
          </TabsTrigger>
        </TabsList>
      </Tabs>

      <div className="grid grid-cols-1 gap-3">
        {loading ? (
          <LoadingState rows={3} />
        ) : items.length === 0 ? (
          <Card>
            <EmptyState
              icon={Inbox}
              title={`Tidak ada request berstatus ${STATUS_LABEL[status] || status}`}
              description={status === "pending" ? "Semua permintaan penambahan budget sudah diproses." : undefined}
            />
          </Card>
        ) : (
          items.map((req) => (
            <RequestCard
              key={req.id} req={req}
              outletsById={outletsById}
              usersById={usersById}
              onApprove={openApprove}
              onReject={openReject}
            />
          ))
        )}
      </div>

      {/* Decision Dialog */}
      <Dialog open={!!decision} onOpenChange={(o) => !o && setDecision(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {decision?.kind === "approve" ? "Setujui Request" : "Tolak Request"}
            </DialogTitle>
            <DialogDescription>
              {decision?.kind === "approve"
                ? (decision.req.new_budget
                    ? `Toko ini belum punya budget ${monthLabel(decision.req.period_key)}. Nominal yang Anda setujui menjadi budget gabungan untuk semua pembelian toko bulan itu.`
                    : "Anda bisa menyesuaikan jumlah yang disetujui (boleh kurang dari yang diminta).")
                : "Berikan alasan penolakan yang jelas — Outlet akan menerima notifikasi."}
            </DialogDescription>
          </DialogHeader>
          {decision && (
            <div className="space-y-3 text-sm">
              <div className="rounded-lg bg-muted/30 p-3 space-y-1">
                <div>
                  <span className="text-muted-foreground">Outlet:</span>{" "}
                  <strong>{outletsById[decision.req.outlet_id]?.name || decision.req.outlet_id.slice(0, 8)}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Bucket:</span>{" "}
                  <Badge variant="outline" style={{ borderColor: BUCKET_COLORS[decision.req.bucket] }}>
                    {bucketLabel(decision.req.bucket)}
                  </Badge>
                </div>
                <div>
                  <span className="text-muted-foreground">Diminta:</span>{" "}
                  <strong>{fmtRp(decision.req.requested_amount)}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Alasan:</span>{" "}
                  <em>{decision.req.reason}</em>
                </div>
              </div>
              {decision.kind === "approve" && (
                <div>
                  <Label htmlFor="approved-amount" className="text-xs md:text-sm font-medium">Jumlah disetujui (Rp) <span className="text-rose-700 dark:text-rose-400">*</span></Label>
                  <Input
                    id="approved-amount"
                    type="number" min="0" step="100000"
                    value={approvedAmount}
                    onChange={(e) => setApprovedAmount(e.target.value)}
                    className="mt-1"
                    data-testid="input-approved-amount"
                  />
                </div>
              )}
              <div>
                <Label htmlFor="decision-note" className="text-xs md:text-sm font-medium">
                  {decision.kind === "reject"
                    ? <>Alasan penolakan <span className="text-rose-700 dark:text-rose-400">*</span></>
                    : "Catatan (opsional)"}
                </Label>
                <Textarea
                  id="decision-note" value={note} onChange={(e) => setNote(e.target.value)}
                  rows={3} className="mt-1"
                  placeholder={decision.kind === "approve" ? "Misal: disetujui sesuai promo…" : "Misal: budget tidak prioritas, geser ke periode depan…"}
                  data-testid="input-decision-note"
                />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setDecision(null)} disabled={submitting}>Batal</Button>
            <Button
              onClick={submitDecision} disabled={submitting}
              variant={decision?.kind === "approve" ? "default" : "destructive"}
              data-testid="btn-decision-submit"
            >
              {submitting ? "Memproses…" : decision?.kind === "approve" ? (decision.req.new_budget ? "Setujui & Tetapkan" : "Setujui & Tambahkan") : "Tolak Request"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function RequestCard({ req, outletsById, usersById, onApprove, onReject }) {
  const ol = outletsById[req.outlet_id];
  const requester = usersById[req.requested_by];
  const decider = usersById[req.decided_by];
  const isPending = req.status === "pending";
  // StatusPill shared untuk warna; label disamakan dengan label tab (Menunggu/Disetujui/Ditolak).
  const statusBadge = <StatusPill status={req.status} label={STATUS_LABEL[req.status]} />;
  return (
    <Card className="hover:border-aurora/40 transition-colors" data-testid={`request-${req.id}`}>
      <CardHeader>
        <div className="flex items-start justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2">
              <Badge variant="outline" style={{ borderColor: BUCKET_COLORS[req.bucket] }} className="font-mono">
                {bucketLabel(req.bucket)}
              </Badge>
              {ol?.name || req.outlet_id.slice(0, 8)}
            </CardTitle>
            <CardDescription className="text-xs mt-1">
              {dayjs(req.requested_at).format("DD MMM YYYY HH:mm")}
              {(requester || req.requested_by_name) && <> • oleh {requester?.name || req.requested_by_name || requester?.email}</>}
            </CardDescription>
          </div>
          <div className="text-right">
            <div className="text-lg font-semibold tabular-nums inline-flex items-center gap-2">
              <span className="h-2.5 w-2.5 rounded-full shrink-0" style={{ backgroundColor: BUCKET_COLORS[req.bucket] }} aria-hidden="true" />
              {fmtRp(req.requested_amount)}
            </div>
            <div className="mt-1">{statusBadge}</div>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        {req.period_key && (
          <div className="text-xs text-muted-foreground" data-testid={`request-period-${req.id}`}>
            {req.new_budget ? "Budget pertama untuk " : "Tambahan untuk "}{/^\d{4}-\d{2}$/.test(req.period_key) ? monthLabel(req.period_key) : `periode ${req.period_key}`}
          </div>
        )}
        <div className="flex items-start gap-2">
          <MessageSquare className="h-4 w-4 mt-0.5 text-muted-foreground shrink-0" />
          <div className="text-foreground">{req.reason}</div>
        </div>
        {req.related_pr_amount && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <AlertTriangle className="h-3.5 w-3.5" />
            Terkait pembelian senilai {fmtRp(req.related_pr_amount)}
          </div>
        )}
        {!isPending && (
          <div className="rounded-md bg-muted/30 p-2 text-xs">
            <div>
              <strong>{req.status === "approved" ? "Disetujui" : "Ditolak"}:</strong>{" "}
              {req.decided_at && dayjs(req.decided_at).format("DD MMM YYYY HH:mm")}
              {(decider || req.decided_by_name) && <> oleh {decider?.name || req.decided_by_name || decider?.email}</>}
            </div>
            {req.status === "approved" && req.approved_amount != null && (
              <div>Jumlah disetujui: <strong>{fmtRp(req.approved_amount)}</strong></div>
            )}
            {req.decision_note && <div className="italic mt-1">"{req.decision_note}"</div>}
          </div>
        )}
        {isPending && (
          <div className="flex justify-end gap-2 pt-1">
            <Button
              size="sm" variant="outline"
              className="text-rose-700 dark:text-rose-400 hover:text-rose-700"
              onClick={() => onReject(req)}
              data-testid={`btn-reject-${req.id}`}
            >
              <XCircle /> Tolak
            </Button>
            <Button
              size="sm"
              onClick={() => onApprove(req)}
              data-testid={`btn-approve-${req.id}`}
            >
              <CheckCircle /> Setujui
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
