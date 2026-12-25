import { useEffect, useState, useCallback } from "react";
import { Link, useParams, useNavigate } from "react-router-dom";
import { ArrowLeft, TrendingUp, TrendingDown, Gift, Save, Plus, Minus, UserRound, Coins, Award, Receipt, Ticket } from "lucide-react";
import api, { unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "sonner";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import { fmtDate, fmtDateTime } from "@/lib/format";

const TIER_BADGE = {
  bronze: "bg-amber-100 text-amber-900 dark:bg-amber-900/30 dark:text-amber-200",
  silver: "bg-muted text-foreground dark:bg-slate-700 dark:text-slate-100",
  gold: "bg-yellow-100 text-yellow-900 dark:bg-yellow-900/30 dark:text-yellow-200",
};

// Cermin backend `admin_loyalty_service.MAX_POINTS_PER_ADJUSTMENT`
const MAX_ADJUST_POINTS = 10000;
const MAX_ADJUST_LABEL = MAX_ADJUST_POINTS.toLocaleString("id-ID");
const EMPTY_ADJUST = { points: 100, description: "", sign: "+" };

export default function LoyaltyAdminCustomerDetail() {
  const { customerId } = useParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  const canEditIdentity = permitted(user, "admin.loyalty.edit_identity");
  const canEditProfile = canEditIdentity || permitted(user, "admin.loyalty.manage_customers");
  const canAdjustPoints = permitted(user, "admin.loyalty.adjust_points");
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [transactions, setTransactions] = useState([]);
  const [redemptions, setRedemptions] = useState([]);
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileForm, setProfileForm] = useState({
    full_name: "",
    phone: "",
    date_of_birth: "",
    gender: "",
  });
  const [adjustOpen, setAdjustOpen] = useState(false);
  const [adjustForm, setAdjustForm] = useState(EMPTY_ADJUST);
  const [adjusting, setAdjusting] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [detRes, txRes, redRes] = await Promise.all([
        api.get(`/admin/loyalty/customers/${customerId}`),
        api.get(`/admin/loyalty/customers/${customerId}/transactions?limit=100`),
        api.get(`/admin/loyalty/customers/${customerId}/redemptions?limit=100`),
      ]);
      setDetail(detRes.data);
      setTransactions(txRes.data || []);
      setRedemptions(redRes.data || []);
      const c = detRes.data?.customer || {};
      setProfileForm({
        full_name: c.full_name || "",
        phone: c.phone || "",
        date_of_birth: c.date_of_birth || "",
        gender: c.gender || "",
      });
    } catch {
      toast.error("Gagal memuat detail customer");
    } finally {
      setLoading(false);
    }
  }, [customerId]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  async function saveProfile() {
    setSavingProfile(true);
    try {
      const { full_name, phone, ...rest } = profileForm;
      const res = await api.put(`/admin/loyalty/customers/${customerId}`, canEditIdentity ? profileForm : rest);
      toast.success("Data member disimpan");
      // Nomor dibetulkan → sandi dari nomor lama dihapus; staf perlu tahu apakah tautan baru sampai
      const link = res.data?.password_link;
      if (link) (link.status === "sent" ? toast.success : toast.error)(link.message);
      loadAll();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setSavingProfile(false);
    }
  }

  async function submitAdjust() {
    const description = adjustForm.description.trim();
    if (description.length < 3) {
      toast.error("Alasan wajib diisi, minimal 3 huruf");
      return;
    }
    const absPoints = Number(adjustForm.points);
    if (!Number.isInteger(absPoints) || absPoints < 1 || absPoints > MAX_ADJUST_POINTS) {
      toast.error(`Isi jumlah poin 1 sampai ${MAX_ADJUST_LABEL} (bilangan bulat)`);
      return;
    }
    const points = adjustForm.sign === "+" ? absPoints : -absPoints;
    setAdjusting(true);
    try {
      await api.post(`/admin/loyalty/customers/${customerId}/adjust-points`, {
        points,
        description,
      });
      toast.success(
        `${points > 0 ? "Menambahkan" : "Mengurangi"} ${absPoints.toLocaleString("id-ID")} poin`
      );
      setAdjustOpen(false);
      setAdjustForm(EMPTY_ADJUST);
      loadAll();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setAdjusting(false);
    }
  }

  if (loading && !detail) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-10 w-48" />
        <Skeleton className="h-[88px]" />
        <Skeleton className="h-64" />
      </div>
    );
  }

  if (!detail) {
    return (
      <Card>
        <EmptyState
          icon={UserRound}
          title="Customer tidak ditemukan"
          description="Data customer mungkin sudah dihapus atau ID tidak valid."
          action={
            <Button variant="outline" onClick={() => navigate("/admin/loyalty?tab=customers")}>
              <ArrowLeft className="h-4 w-4" /> Kembali ke Customers
            </Button>
          }
        />
      </Card>
    );
  }

  const c = detail.customer;

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="admin-loyalty-customer-detail">
      {/* Back affordance (satu tombol ghost) */}
      <Button asChild variant="ghost" size="sm" className="-ml-2">
        <Link to="/admin/loyalty?tab=customers" data-testid="customer-detail-back">
          <ArrowLeft className="h-4 w-4" />
          Kembali ke Customers
        </Link>
      </Button>

      <PageHeader
        icon={UserRound}
        title={c.full_name}
        subtitle={c.email}
        actions={canAdjustPoints && (
          <Button onClick={() => { setAdjustForm(EMPTY_ADJUST); setAdjustOpen(true); }} data-testid="open-adjust-points">
            <Plus className="h-4 w-4" />
            Sesuaikan Poin
          </Button>
        )}
      >
        <div className="flex items-center gap-2">
          <Badge className={`capitalize ${TIER_BADGE[c.loyalty_tier] || ""}`} variant="secondary">
            {c.loyalty_tier}
          </Badge>
          {detail.is_active ? (
            <Badge variant="outline" className="border-emerald-500/40 text-emerald-700 dark:text-emerald-400">
              Aktif
            </Badge>
          ) : (
            <Badge variant="outline" className="border-red-500/40 text-red-700 dark:text-red-400">
              Nonaktif
            </Badge>
          )}
        </div>
      </PageHeader>

      {/* Stats */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3" data-testid="customer-stats">
        <CompactStatCard
          testId="stat-total-points"
          label="Total Poin"
          icon={Coins}
          color="aurora-5"
          value={<span data-testid="customer-total-points">{c.total_points.toLocaleString("id-ID")}</span>}
        />
        <CompactStatCard
          testId="stat-lifetime-points"
          label="Lifetime Poin"
          icon={Award}
          color="aurora-2"
          value={<span data-testid="customer-lifetime-points">{c.lifetime_points.toLocaleString("id-ID")}</span>}
        />
        <CompactStatCard
          testId="stat-transaction-count"
          label="Transaksi"
          icon={Receipt}
          color="aurora-3"
          value={<span data-testid="customer-tx-count">{detail.transaction_count}</span>}
        />
        <CompactStatCard
          testId="stat-redemption-count"
          label="Redemption"
          icon={Ticket}
          color="aurora-4"
          value={<span data-testid="customer-redemption-count">{detail.redemption_count}</span>}
        />
      </div>

      {/* Tabs */}
      <Tabs defaultValue="profile">
        <TabsList data-testid="customer-detail-tabs">
          <TabsTrigger value="profile" data-testid="tab-profile">Profile</TabsTrigger>
          <TabsTrigger value="transactions" data-testid="tab-transactions">Transaksi ({transactions.length})</TabsTrigger>
          <TabsTrigger value="redemptions" data-testid="tab-redemptions">Redemption ({redemptions.length})</TabsTrigger>
        </TabsList>

        <TabsContent value="profile">
          <Card data-testid="profile-form-card">
            <CardHeader>
              <CardTitle>Informasi Customer</CardTitle>
            </CardHeader>
            <CardContent className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <Label htmlFor="profile-full-name">Nama Lengkap</Label>
                <Input
                  id="profile-full-name"
                  value={profileForm.full_name}
                  onChange={(e) => setProfileForm({ ...profileForm, full_name: e.target.value })}
                  className="mt-1.5"
                  disabled={!canEditIdentity}
                  data-testid="profile-full-name"
                />
              </div>
              <div>
                <Label htmlFor="profile-email">Email</Label>
                <Input id="profile-email" value={c.email} disabled className="mt-1.5 bg-muted" data-testid="profile-email" />
              </div>
              <div>
                <Label htmlFor="profile-phone">Nomor Telepon</Label>
                <Input
                  id="profile-phone"
                  value={profileForm.phone}
                  onChange={(e) => setProfileForm({ ...profileForm, phone: e.target.value })}
                  className="mt-1.5"
                  placeholder="+628..."
                  disabled={!canEditIdentity}
                  aria-describedby={canEditIdentity ? "profile-phone-hint" : undefined}
                  data-testid="profile-phone"
                />
                {canEditIdentity && (
                  <p id="profile-phone-hint" className="mt-1 text-xs text-muted-foreground">
                    Bila nomor diganti, member keluar dari semua perangkat. Sandi yang dibuat lewat tautan WhatsApp dihapus
                    dan tautan baru dikirim ke nomor ini.
                  </p>
                )}
              </div>
              <div>
                <Label htmlFor="profile-dob">Tanggal Lahir</Label>
                <Input
                  id="profile-dob"
                  type="date"
                  value={profileForm.date_of_birth || ""}
                  onChange={(e) =>
                    setProfileForm({ ...profileForm, date_of_birth: e.target.value })
                  }
                  className="mt-1.5"
                  disabled={!canEditProfile}
                  data-testid="profile-dob"
                />
              </div>
              {!canEditIdentity && (
                <p className="sm:col-span-2 text-xs text-muted-foreground" data-testid="profile-identity-locked">
                  Nama dan nomor HP menentukan pemilik akun. Mengubahnya butuh izin khusus — minta admin bila data ini salah.
                </p>
              )}
              {canEditProfile && (
                <div className="sm:col-span-2 flex justify-end">
                  <Button onClick={saveProfile} disabled={savingProfile} data-testid="save-customer-profile">
                    <Save className="h-4 w-4" />
                    {savingProfile ? "Menyimpan…" : "Simpan Perubahan"}
                  </Button>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Persetujuan UU 27/2022 PDP (ledger persetujuan, KP-23) — hanya baca */}
          <Card className="mt-3" data-testid="customer-consent-card">
            <CardHeader>
              <CardTitle>Persetujuan (UU PDP)</CardTitle>
            </CardHeader>
            <CardContent className="divide-y divide-border">
              {Object.entries(detail.consents || {}).length === 0 ? (
                <p className="text-sm text-muted-foreground">Belum ada catatan persetujuan.</p>
              ) : (
                Object.entries(detail.consents).map(([purpose, st]) => (
                  <div key={purpose} className="flex items-center justify-between gap-3 py-2" data-testid={`consent-row-${purpose}`}>
                    <div className="min-w-0">
                      <p className="text-sm font-medium">{st.label}</p>
                      <p className="text-xs text-muted-foreground">
                        {st.recorded_at
                          ? `${st.last_action === "withdraw" ? "Ditarik" : "Diberikan"} ${fmtDate(st.recorded_at)} · ${st.channel}`
                          : "Belum pernah diberikan"}
                      </p>
                    </div>
                    {st.active ? (
                      <StatusPill status="active" />
                    ) : (
                      <StatusPill status="inactive" label={st.last_action === "withdraw" ? "Ditarik" : "Belum ada"} />
                    )}
                  </div>
                ))
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="transactions">
          <Card>
            <CardContent className="p-0">
              {transactions.length === 0 ? (
                <EmptyState icon={Receipt} title="Belum ada transaksi" description="Transaksi poin customer akan tampil di sini." />
              ) : (
                <ul className="divide-y">
                  {transactions.map((t) => {
                    const pos = t.points >= 0;      // 0 = belanja kecil tanpa poin, bukan pengurangan
                    return (
                      <li key={t.id} className="flex items-center justify-between px-4 py-3" data-testid={`tx-${t.id}`}>
                        <div className="flex items-center gap-3">
                          <div
                            className={`h-9 w-9 rounded-full flex items-center justify-center ${pos ? "bg-emerald-500/15 text-emerald-800 dark:text-emerald-400" : "bg-red-500/15 text-red-800 dark:text-red-400"}`}
                          >
                            {pos ? (
                              <TrendingUp className="h-4 w-4" />
                            ) : (
                              <TrendingDown className="h-4 w-4" />
                            )}
                          </div>
                          <div>
                            <div className="font-medium text-sm">{t.description}</div>
                            <div className="text-xs text-muted-foreground">
                              {fmtDateTime(t.created_at)} · {t.transaction_type}
                            </div>
                          </div>
                        </div>
                        <div className={`font-semibold tabular-nums ${pos ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400"}`}>
                          {pos ? "+" : ""}
                          {t.points.toLocaleString("id-ID")}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="redemptions">
          <Card>
            <CardContent className="p-0">
              {redemptions.length === 0 ? (
                <EmptyState icon={Gift} title="Belum ada redemption" description="Penukaran reward oleh customer ini akan tampil di sini." />
              ) : (
                <ul className="divide-y">
                  {redemptions.map((r) => (
                    <li key={r.id} className="flex items-center justify-between px-4 py-3" data-testid={`redemption-${r.id}`}>
                      <div className="flex items-center gap-3 min-w-0">
                        <div className="h-9 w-9 rounded-full bg-amber-500/15 text-amber-800 dark:text-amber-400 flex items-center justify-center shrink-0">
                          <Gift className="h-4 w-4" />
                        </div>
                        <div className="min-w-0">
                          <div className="font-medium text-sm truncate">{r.reward_name}</div>
                          <div className="text-xs text-muted-foreground">
                            {fmtDateTime(r.created_at)}
                            {r.voucher_code && (
                              <>
                                {" · "}
                                <span className="font-medium tabular-nums">{r.voucher_code}</span>
                              </>
                            )}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-3 shrink-0">
                        <Badge variant="secondary" className="capitalize">
                          {r.status}
                        </Badge>
                        <div className="font-semibold text-red-700 dark:text-red-400 tabular-nums">
                          -{r.points_used.toLocaleString("id-ID")}
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      {/* Adjust points dialog */}
      <Dialog open={adjustOpen} onOpenChange={setAdjustOpen}>
        <DialogContent data-testid="adjust-points-dialog">
          <DialogHeader>
            <DialogTitle>Sesuaikan Poin Customer</DialogTitle>
            <DialogDescription>
              Perubahan tercatat di riwayat poin member dan audit log, lengkap dengan alasannya. Tier member tidak berubah.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="flex gap-2" role="group" aria-label="Jenis penyesuaian">
              <Button
                type="button"
                variant={adjustForm.sign === "+" ? "default" : "outline"}
                onClick={() => setAdjustForm({ ...adjustForm, sign: "+" })}
                size="sm"
                className="flex-1"
              >
                <Plus className="h-4 w-4" /> Tambah
              </Button>
              <Button
                type="button"
                variant={adjustForm.sign === "-" ? "default" : "outline"}
                onClick={() => setAdjustForm({ ...adjustForm, sign: "-" })}
                size="sm"
                className="flex-1"
              >
                <Minus className="h-4 w-4" /> Kurangi
              </Button>
            </div>
            <div>
              <Label htmlFor="adjust-points-amount">Jumlah Poin *</Label>
              <Input
                id="adjust-points-amount"
                type="number"
                min={1}
                max={MAX_ADJUST_POINTS}
                value={adjustForm.points}
                onChange={(e) => setAdjustForm({ ...adjustForm, points: e.target.value })}
                className="mt-1.5"
                data-testid="adjust-points-amount"
              />
              <p className="mt-1 text-xs text-muted-foreground">Maksimal {MAX_ADJUST_LABEL} poin per transaksi.</p>
            </div>
            <div>
              <Label htmlFor="adjust-points-description">Deskripsi / Alasan *</Label>
              <Input
                id="adjust-points-description"
                value={adjustForm.description}
                onChange={(e) => setAdjustForm({ ...adjustForm, description: e.target.value })}
                placeholder="Contoh: Kompensasi promo Lebaran"
                className="mt-1.5"
                data-testid="adjust-points-description"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAdjustOpen(false)} disabled={adjusting}>
              Batal
            </Button>
            <Button onClick={submitAdjust} disabled={adjusting} data-testid="submit-adjust-points">
              {adjusting ? "Memproses…" : "Konfirmasi"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
