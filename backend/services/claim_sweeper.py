"""Penyapu klaim macet — dokumen yang tertinggal di status antara klaim (audit data 2026-12-12: L-33 / R2-08 / R1-10;
P1-13 sisa "proses mati di tengah klaim").

Klaim atomik (`core/claims.py`, P0-7) memindah dokumen ke status antara (`paying`, `posting`, `voiding`, …) sebelum
efek uang dijalankan. Proses yang mati di antara klaim dan status akhir (restart, OOM, deploy, galat kompensasi)
meninggalkan dokumen di status antara SELAMANYA: tidak bisa diulang (klaim menolak) dan tidak bisa dibatalkan, tanpa
alarm. Job `claim_sweeper` (tiap 10 menit, di bawah kunci scheduler) mencari dokumen yang lebih tua dari ambang
(`CLAIM_SWEEP_STALE_MINUTES`, bawaan 15; umur = `claimed_at`, atau `updated_at` bila klaim lama tidak menulis
`claimed_at`) lalu memutuskan per dokumen dari BUKTI efek uang yang dibaca lewat fungsi modul pemiliknya:

- efek uang lengkap ada (jurnal sumber, pelunasan AP, PPh potong final) → selesaikan ke status akhir (`finish`);
- tidak ada efek sama sekali → lepas klaim ke status asal (`claim_from`, atau asal tetap klaim lama) (`release`);
- selain itu (efek sebagian, status yang tidak bisa diputuskan otomatis) → biarkan + alarm pemilik (`alert`).

Setiap perubahan memakai `claim_transition` dengan compare-and-set pada `claimed_at`/`updated_at` yang teramati
(proses asli yang ternyata masih hidup, atau dua penyapu, tidak bisa saling menimpa), dan tercatat di audit_log
(`claim_sweep.finish` / `claim_sweep.release` / `claim_sweep.alert`). Alarm untuk keadaan yang sama tidak diulang.
Dengan transaksi MongoDB (replica set, core/tx.py) dokumen macet hampir selalu "tanpa efek" (transaksi dibatalkan
utuh); efek sebagian hanya mungkin di mode fallback standalone.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db
from core.exceptions import ConflictError
from core.money import read_cents
from core.clock import now_utc as _now
from services._reservation import deposit as dp

logger = logging.getLogger("aurora.claim_sweeper")

CLAIM_FIELDS = ("claimed_at", "claim_from")


@dataclass
class Decision:
    action: str                                # finish | release | alert | skip
    reason: str
    target: Optional[str] = None               # status tujuan (finish/release)
    set_fields: dict = field(default_factory=dict)
    after: Optional[Callable[[], Awaitable[Any]]] = None   # efek lanjutan setelah CAS menang (mis. lepas PAY run)


@dataclass(frozen=True)
class Spec:
    coll: str
    via: str
    label: str
    resolver: Optional[Callable[[dict], Awaitable[Decision]]] = None   # None = hanya alarm
    query: tuple = ()                           # filter tambahan (pasangan key, value)
    link: str = "/admin/operations"
    audience: str = "finance"
    field: str = "status"                       # field status yang diklaim (DP reservasi: `deposit_status`)
    claim_fields: tuple = CLAIM_FIELDS          # (waktu klaim, status asal, … penanda lain yang dihapus)


def stale_minutes() -> int:
    try:
        return max(1, int(os.environ.get("CLAIM_SWEEP_STALE_MINUTES") or 15))
    except ValueError:
        return 15


def _parse(v: Any) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, str) and v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _claimed_at(spec: Spec, doc: dict) -> Any:
    # `decided_at`: usulan aksi AI sebelum `claimed_at` ditulis (koleksi itu tidak punya `updated_at`)
    return doc.get(spec.claim_fields[0]) or doc.get("updated_at") or doc.get("decided_at")


def _claim_time(spec: Spec, doc: dict) -> Optional[datetime]:
    return _parse(doc.get(spec.claim_fields[0])) or _parse(doc.get("updated_at")) or _parse(doc.get("decided_at"))


def _observed(spec: Spec, doc: dict) -> dict:
    """Filter CAS: keadaan klaim persis seperti yang dibaca penyapu."""
    at = spec.claim_fields[0]
    return {at: doc.get(at), "updated_at": doc.get("updated_at")}


def _before(spec: Spec, doc: dict) -> dict:
    return {spec.field: spec.via, "claim_from": doc.get(spec.claim_fields[1]), "claimed_at": _claimed_at(spec, doc)}


# ── bukti efek uang (fungsi modul pemilik) ─────────────────────────────────────────────────────────────────────────
async def _journals(source_type: str, source_id: str) -> list[dict]:
    from services._finance.journals import live_journals_for_source
    return await live_journals_for_source(source_type, source_id)


async def _ap_applied(payment_id: str) -> bool:
    from services._finance.ap_settlement import payment_applied
    return await payment_applied(get_db(), payment_id)


async def _withholding_final(source_id: str) -> bool:
    from services import tax_service
    return bool(await tax_service.get_withholding_by_source("payment_request", source_id))


def _finish_fields(je: dict, *, extra: Optional[dict] = None) -> dict:
    return {"journal_entry_id": je.get("id"), "claim_swept_at": _now().isoformat(), **(extra or {})}


# ── resolver per alur ──────────────────────────────────────────────────────────────────────────────────────────────
async def _resolve_payment(doc: dict) -> Decision:
    """mark_paid (payment_service): klaim approved → paying; AP → PPh → JE `payment_request` → paid."""
    pid = doc["id"]
    jes = await _journals("payment_request", pid)
    applied = bool(doc.get("gr_id")) and await _ap_applied(pid)
    wh_final = await _withholding_final(pid)
    if not jes and not applied and not wh_final:
        return Decision("release", "tidak ada jurnal, pelunasan AP, maupun PPh potong", target="approved")
    complete = (len(jes) == 1 and (applied or not doc.get("gr_id"))
                and (wh_final or read_cents(doc, "wh_amount") <= 0))
    if complete:
        je = jes[0]
        return Decision("finish", f"jurnal {je.get('doc_no') or je.get('id')} & pelunasan sudah ada", target="paid",
                        set_fields=_finish_fields(je, extra={
                            "paid_at": je.get("created_at") or _now().isoformat(),
                            "paid_by": je.get("posted_by") or je.get("created_by"),
                            "payment_date": doc.get("payment_date") or je.get("entry_date")}))
    return Decision("alert", f"efek sebagian: jurnal={len(jes)}, AP dilunasi={applied}, PPh final={wh_final}")


async def _resolve_payment_cancel(doc: dict) -> Decision:
    """Pengesahan pembatalan (M-467): klaim paid → cancelling; jurnal balik adalah tulisan pertama transaksinya."""
    from services._finance.payment_cancellation import money_returned
    if await money_returned(doc):
        return Decision("alert", "jurnal pembayaran sudah dibalik tetapi pembatalannya belum selesai")
    return Decision("release", "belum ada jurnal pembalik", target="paid")


async def _resolve_payment_in_run(doc: dict) -> Decision:
    """PAY `paying` milik payment run: diputuskan bersama run-nya; run tidak lagi `posting` → alarm."""
    return Decision("alert", f"PAY diklaim payment run {doc.get('payment_run_id')} yang tidak lagi berstatus posting")


async def _resolve_payment_run(doc: dict) -> Decision:
    """post_payment_run: klaim run confirmed → posting + PAY approved → paying; AP → PPh → JE → paid → posted."""
    from services._finance import payment_runs
    rid = doc["id"]
    effects: list[str] = []
    if await _journals("payment_run", rid):
        effects.append("jurnal run")
    for p in await payment_runs.run_claimed_pays(rid):
        name = p.get("doc_no") or p["id"]
        if p.get("status") == "paid":
            effects.append(f"{name} paid")
        if await _journals("payment_request", p["id"]):
            effects.append(f"{name} berjurnal")
        if p.get("gr_id") and await _ap_applied(p["id"]):
            effects.append(f"{name} AP dilunasi")
        if await _withholding_final(p["id"]):
            effects.append(f"{name} PPh final")
    if effects:
        return Decision("alert", "efek sebagian: " + ", ".join(effects[:8]))

    async def release_pays() -> None:
        await payment_runs._release_run_claims(get_db(), rid)
    return Decision("release", "tidak ada jurnal, pelunasan AP, maupun PPh potong untuk run & PAY-nya",
                    target="confirmed", after=release_pays)


async def _resolve_deposit(doc: dict) -> Decision:
    """DP reservasi (services/_reservation/deposit.py), klaim di `deposit_status`. Jurnal per aksi = efek satu-satunya
    (DP lama tanpa jurnal penerimaan: tanpa efek): cocok → selesaikan, tidak ada → lepas ke status asal, selain itu → alarm."""
    from services._finance.journals import live_journals_for_source
    via, origin = doc["deposit_status"], doc.get("deposit_claim_from")
    source, name, done_fields, done = {
        "receiving": ("reservation_deposit", "penerimaan", dp.receive_done_fields, dp.held_status(doc)),
        "refunding": ("reservation_deposit_refund", "pengembalian", dp.refund_done_fields, "refunded"),
        "forfeiting": ("reservation_deposit_forfeit", "hangus", dp.forfeit_done_fields, "forfeited"),
    }[via]
    jes = await live_journals_for_source(source, doc["id"], with_credits=True)
    if not jes:
        if via == "receiving" and not origin:       # klaim lama: none atau pending tidak bisa dibedakan
            return Decision("alert", "jurnal penerimaan DP belum ada dan status asal klaim tidak tercatat")
        return Decision("release", f"jurnal {name} DP belum ada",
                        target=origin if via == "receiving" else dp.held_status(doc, origin))
    fields = done_fields(doc, jes[0]) if len(jes) == 1 else None
    if fields is None:
        return Decision("alert", f"{len(jes)} jurnal {name} DP sudah ada tetapi tidak bisa dicocokkan dengan data "
                                 "reservasi — periksa lalu selesaikan manual")
    return Decision("finish", f"jurnal {jes[0].get('doc_no') or jes[0]['id']} sudah ada", target=done,
                    set_fields={**fields, "claim_swept_at": _now().isoformat()})


async def _resolve_deposit_apply(doc: dict) -> Decision:
    """apply_deposit: sengaja TANPA jurnal — porsi DP dilepas Daily Sales hari itu, digabung per metode bayar tanpa rujukan
    reservasi. Tidak ada bukti yang membedakan "sudah" dari "belum" dipakai; melepas ke `paid` membuka lagi pengembalian
    DP yang mungkin sudah dipakai di tagihan (kewajiban dilepas dua kali, uang keluar) → hanya alarm."""
    day = (doc.get("deposit_claim_fields") or {}).get("dp_applied_sales_date")
    return Decision("alert", "pemakaian DP tidak punya jurnal sendiri — cocokkan dengan metode bayar DP di Daily Sales"
                             + (f" {day}" if day else ""))


async def _resolve_payroll(doc: dict) -> Decision:
    """post_payroll: klaim approved → posting; JE `payroll` → cicilan kasbon → posted."""
    jes = await _journals("payroll", doc["id"])
    if not jes:
        return Decision("release", "jurnal payroll belum ada", target="approved")
    return Decision("alert", f"jurnal payroll {jes[0].get('doc_no')} sudah ada — cicilan kasbon mungkin belum "
                             "ditandai lunas; periksa lalu selesaikan manual")


def _journal_or_release(source_type: str, *, release_ok: Callable[[dict], bool] = lambda d: True,
                        finish_extra: Callable[[dict], dict] = lambda je: {}):
    """Alur `claimed()` dengan jurnal sebagai efek TERAKHIR: jurnal ada → posted; tanpa jurnal → kembali ke asal bila
    efek sebelumnya tidak mungkin ada (`release_ok`)."""
    async def resolve(doc: dict) -> Decision:
        jes = await _journals(source_type, doc["id"])
        if len(jes) == 1:
            je = jes[0]
            return Decision("finish", f"jurnal {je.get('doc_no') or je.get('id')} sudah ada", target="posted",
                            set_fields=_finish_fields(je, extra={"journal_doc_no": je.get("doc_no"), **finish_extra(je)}))
        if jes:
            return Decision("alert", f"{len(jes)} jurnal {source_type} untuk satu dokumen")
        if not doc.get("claim_from"):
            return Decision("alert", "status asal klaim (claim_from) tidak tercatat")
        if not release_ok(doc):
            return Decision("alert", "jurnal belum ada tetapi efek sebelumnya (saldo/stok/reimburse) mungkin sudah "
                                     "terjadi — periksa lalu selesaikan manual")
        return Decision("release", "jurnal belum ada", target=doc["claim_from"])
    return resolve


async def _resolve_ai_action(doc: dict) -> Decision:
    """Usulan aksi AI (`services/ai/agent/actions.approve`): pending → executing → panggil route → done/failed.
    Bukti = catatan `Idempotency-Key` milik route: `done` → aksinya selesai; selain itu hasilnya tidak pasti → `failed`
    dengan pesan agar diperiksa dulu. Dilepas (bukan dibiarkan) karena satu aksi macet menahan seluruh batch usulannya."""
    from core.idempotency import http_status
    state = await http_status(doc["user_id"], doc.get("idempotency_key"))
    if state == "running":
        return Decision("skip", "permintaan masih berjalan")
    if state == "done":
        return Decision("finish", "route sudah selesai (catatan Idempotency-Key)", target="done",
                        set_fields={"finished_at": _now().isoformat(), "result": {"ok": True}})
    error = ("Terhenti karena server dimulai ulang saat aksi dijalankan — hasilnya tidak pasti. Periksa datanya dulu "
             "sebelum mengusulkan ulang.")

    async def tell_owner() -> None:
        from services import notification_service
        await notification_service.push(user_id=doc["user_id"], type="warn", title=f"Aksi AI terhenti: {doc.get('title')}",
                                        body=error, link=f"/erp?session={doc.get('session_id')}",
                                        source_type="ai_action", source_id=doc["id"])
    return Decision("release", "proses berhenti sebelum hasil aksi tercatat", target="failed",
                    set_fields={"finished_at": _now().isoformat(), "error": error}, after=tell_owner)


def _no_reimbursement(doc: dict) -> bool:
    return (doc.get("source") or {}).get("type") != "reimbursement"


# DP reservasi: klaim di `deposit_status` (bukan `status`) dengan penanda sendiri
_DEPOSIT = {"link": "/finance/ar?tab=deposits", "field": "deposit_status", "claim_fields": dp.CLAIM_FIELDS}


SPECS: tuple[Spec, ...] = (
    # urutan penting: run dulu (melepas PAY-nya) sebelum PAY tunggal
    Spec("payment_runs", "posting", "Payment run", _resolve_payment_run, link="/finance/ap"),
    Spec("payment_requests", "paying", "Payment", _resolve_payment, query=(("payment_run_id", None),),
         link="/finance/ap"),
    Spec("payment_requests", "paying", "Payment (run)", _resolve_payment_in_run,
         query=(("payment_run_id", {"$ne": None}),), link="/finance/ap"),
    Spec("payment_requests", "cancelling", "Pembatalan Payment", _resolve_payment_cancel, link="/finance/ap"),
    Spec("payroll_cycles", "posting", "Payroll", _resolve_payroll, link="/hr/compensation?tab=payroll"),
    Spec("credit_notes", "posting", "Credit/debit note",
         _journal_or_release("credit_note", release_ok=lambda d: False), link="/finance/ap"),
    Spec("cash_vouchers", "posting", "Cash voucher",
         _journal_or_release("cash_voucher", release_ok=_no_reimbursement), link="/finance/cash-bank"),
    Spec("fund_transfers", "posting", "Pemindahan dana", _journal_or_release("fund_transfer"),
         link="/finance/cash-bank"),
    # P3 / L-42 (A1-15): pengajuan JE manual — jurnal (source manual, source_id = id pengajuan) = efek satu-satunya
    Spec("manual_journal_requests", "posting", "Pengajuan jurnal manual", _journal_or_release("manual"),
         link="/finance/journals"),
    Spec("reservations", "receiving", "Penerimaan DP reservasi", _resolve_deposit, **_DEPOSIT),
    Spec("reservations", "refunding", "Pengembalian DP reservasi", _resolve_deposit, **_DEPOSIT),
    Spec("reservations", "forfeiting", "DP reservasi hangus", _resolve_deposit, **_DEPOSIT),
    Spec("reservations", "applying", "Pemakaian DP reservasi", _resolve_deposit_apply, **_DEPOSIT),
    # hanya alarm: efek tidak bisa dibuktikan aman dari luar modulnya
    Spec("credit_notes", "voiding", "Credit/debit note (void)", link="/finance/ap"),
    Spec("cash_vouchers", "voiding", "Cash voucher (void)", link="/finance/cash-bank"),
    Spec("fund_transfers", "voiding", "Pemindahan dana (void)", link="/finance/cash-bank"),
    Spec("ar_invoices", "writing_off", "Invoice AR (write-off)", link="/finance/ar"),
    Spec("ar_invoices", "sending", "Invoice AR (terbit)", link="/finance/ar"),
    Spec("fixed_assets", "acquiring", "Aset tetap (jurnal perolehan)", link="/finance/assets"),
    Spec("fixed_assets", "depreciating", "Aset tetap (penyusutan)", link="/finance/assets"),
    Spec("fixed_assets", "disposing", "Aset tetap (pelepasan)", link="/finance/assets"),
    Spec("fixed_assets", "revaluing", "Aset tetap (revaluasi)", link="/finance/assets"),
    Spec("service_charge_periods", "posting", "Service charge", link="/finance/staff-pay?tab=service-charge"),
    Spec("service_charge_periods", "reversing", "Service charge (pembatalan)", link="/finance/staff-pay?tab=service-charge"),
    Spec("incentive_runs", "posting", "Insentif", link="/finance/staff-pay?tab=incentive"),
    Spec("incentive_runs", "reversing", "Insentif (pembatalan)", link="/finance/staff-pay?tab=incentive"),
    Spec("petty_cash_transactions", "approving", "Kas kecil", link="/outlet/petty-cash"),
    Spec("urgent_purchases", "approving", "Urgent purchase", link="/outlet/urgent-purchase"),
    Spec("vouchers", "redeeming", "Voucher", audience="ops"),
    Spec("transfers", "sending", "Transfer stok (kirim)", link="/outlet/inventory/transfers", audience="ops"),
    Spec("transfers", "receiving", "Transfer stok (terima)", link="/outlet/inventory/transfers", audience="ops"),
    Spec("transfers", "posting", "Transfer stok (barang kurang)", link="/outlet/inventory/transfers", audience="ops",
         field="shortage_status"),
    Spec("opname_sessions", "submitting", "Stock opname (pengajuan)", link="/inventory/opname", audience="ops"),
    Spec("opname_sessions", "posting", "Stock opname (pengesahan)", link="/inventory/opname", audience="ops"),
    Spec("import_batches", "committing", "Impor Cerdas", link="/ai/import", audience="ops"),
    # P1-17 / L-10 (A4): klaim antara pembatalan GR & rollback impor — hanya alarm (efek stok/AP/jurnal diputuskan manual)
    Spec("goods_receipts", "reversing", "GR (pembatalan)", link="/procurement/gr", audience="ops"),
    Spec("import_batches", "rolling_back", "Impor Cerdas (pembatalan)", link="/ai/import", audience="ops"),
    # P1-7 (G1): status antara klaim dua fase baru — hanya alarm (efek diputuskan pemilik modul)
    Spec("bank_recon_sessions", "committing", "Rekonsiliasi bank (commit)", link="/finance/cash-bank?tab=bank-recon"),
    Spec("bank_recon_sessions", "reversing", "Rekonsiliasi bank (batal commit)", link="/finance/cash-bank?tab=bank-recon"),
    Spec("employee_advances", "disbursing", "Kasbon (pencairan)", link="/finance/staff-pay?tab=advances"),
    Spec("budget_increase_requests", "approving", "Kenaikan budget outlet", link="/executive/budget-increase-requests"),
    Spec("rfqs", "accepting", "RFQ (terima penawaran)", link="/procurement/rfq", audience="ops"),
    Spec("ai_actions", "executing", "Usulan aksi AI", _resolve_ai_action, link="/erp", audience="ops"),
)


async def _stuck(spec: Spec, cutoff: datetime, limit: int) -> list[dict]:
    q: dict = {spec.field: spec.via, "deleted_at": None, **dict(spec.query)}
    out = []
    async for d in get_db()[spec.coll].find(q, {"_id": 0}).limit(limit):
        t = _claim_time(spec, d)
        if t is not None and t <= cutoff:
            out.append(d)
    return out


def _stamp(spec: Spec, doc: dict) -> str:
    return f"{spec.coll}:{doc['id']}:{spec.via}:{_claimed_at(spec, doc)}"


async def _alert(spec: Spec, doc: dict, reason: str) -> bool:
    """Alarm pemilik sekali per keadaan klaim (stamp sama → tidak diulang). True bila alarm baru dikirim."""
    stamp = _stamp(spec, doc)
    if await get_db().audit_log.find_one({"entity_type": spec.coll, "entity_id": doc["id"],
                                          "action": "claim_sweep.alert", "after.stamp": stamp}, {"_id": 1}):
        return False
    await audit_log(user_id=None, entity_type=spec.coll, entity_id=doc["id"], action="claim_sweep.alert",
                    before=_before(spec, doc), after={"stamp": stamp}, reason=reason)
    from services import ops_alerts
    name = doc.get("doc_no") or doc["id"]
    await ops_alerts.alert(
        f"{spec.label} {name} macet di status '{spec.via}'",
        f"Sejak {_claimed_at(spec, doc)}. {reason}. Dokumen tidak bisa diproses ulang sampai "
        "diselesaikan manual.", link=spec.link, source_type=spec.coll, source_id=doc["id"], audience=spec.audience)
    return True


async def _apply(spec: Spec, doc: dict, d: Decision) -> str:
    """Terapkan keputusan finish/release lewat klaim CAS. → "finish" | "release" | "raced"."""
    try:
        await claim_transition(spec.coll, doc["id"], spec.via, d.target, extra_filter=_observed(spec, doc),
                               field=spec.field, set_fields=d.set_fields, unset=spec.claim_fields,
                               message="dokumen berubah sejak dibaca penyapu")
    except ConflictError:
        return "raced"       # proses asli/penyapu lain sudah mengubahnya — tidak ada yang ditimpa
    if d.after:
        await d.after()
    await audit_log(user_id=None, entity_type=spec.coll, entity_id=doc["id"], action=f"claim_sweep.{d.action}",
                    before=_before(spec, doc),
                    after={spec.field: d.target, **{k: v for k, v in d.set_fields.items()
                                                    if k != "claim_swept_at" and not k.endswith("_sen")}},
                    reason=d.reason)
    logger.warning("claim_sweeper: %s %s %s → %s (%s)", spec.coll, doc["id"], spec.via, d.target, d.reason)
    return d.action


async def sweep(*, stale_after_minutes: Optional[int] = None, limit: int = 200) -> dict:
    """Satu putaran penyapu (job `claim_sweeper`). Idempoten: dokumen yang sudah diputuskan tidak lagi berstatus antara,
    alarm yang sama tidak diulang."""
    cutoff = _now() - timedelta(minutes=stale_after_minutes or stale_minutes())
    out: dict[str, Any] = {"finished": 0, "released": 0, "alerted": 0, "raced": 0, "seen": 0, "items": []}
    for spec in SPECS:
        try:
            docs = await _stuck(spec, cutoff, limit)
        except Exception:  # noqa: BLE001 — koleksi rusak tidak menghentikan spesifikasi lain
            logger.exception("claim_sweeper: gagal membaca %s/%s", spec.coll, spec.via)
            continue
        for doc in docs:
            out["seen"] += 1
            try:
                d = await spec.resolver(doc) if spec.resolver else Decision("alert", "perlu diputuskan manual")
                if d.action in ("finish", "release"):
                    res = await _apply(spec, doc, d)
                else:
                    res = "alert" if d.action == "alert" and await _alert(spec, doc, d.reason) else "skip"
            except Exception as e:  # noqa: BLE001
                logger.exception("claim_sweeper: %s %s gagal diputuskan", spec.coll, doc.get("id"))
                res = "alert" if await _alert(spec, doc, f"penyapu gagal: {type(e).__name__}") else "skip"
            key = {"finish": "finished", "release": "released", "alert": "alerted", "raced": "raced"}.get(res)
            if key:
                out[key] += 1
                out["items"].append({"collection": spec.coll, "id": doc["id"], "doc_no": doc.get("doc_no"),
                                     "status": spec.via, "result": res})
    return out
