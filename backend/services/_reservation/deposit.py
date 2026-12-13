"""DP (uang muka) reservasi sebagai KEWAJIBAN — P1-5 / L-18 (audit data 2026-12-12; A2-22, E-26, R2-19, C-25).

Keputusan pemilik (KP-09): DP reservasi adalah uang muka pelanggan (akun `customer_deposit`, COA 2170), bukan
pendapatan; dilepas saat dipakai membayar tagihan atau dikembalikan. Dulu DP hanya status tanpa jurnal, nominal bebas
(boleh negatif), batal → "refunded" otomatis tanpa uang keluar, no-show → "forfeited" tanpa pendapatan, PUT umum boleh
mengubah status DP.

Siklus `deposit_status` (status antara *-ing = klaim atomik `core/claims`, terlihat bila proses mati di tengah):

    none ─▶ pending            DP diminta (nominal > 0), belum ada uang
    none/pending ─▶ paid       DP diterima:   Dr kas/bank/piutang kartu (per metode)   Cr Uang Muka Pelanggan
    paid ─▶ applied            DP dipakai membayar tagihan. Jurnalnya = Daily Sales hari itu: porsi DP dicatat dengan
                               metode bayar ber-tipe `deposit` ("DP Reservasi") yang mendebit Uang Muka Pelanggan
                               (`_journal/_common.resolve_receipt_target`). Aksi ini menandai buku pembantu (sekali pakai).
    paid/refund_pending ─▶ refunded   Dr Uang Muka Pelanggan   Cr kas/bank
    paid/refund_pending ─▶ forfeited  Dr Uang Muka Pelanggan   Cr Pendapatan lain (hangus; reservasi no-show/batal)
    reservasi dibatalkan saat DP paid ─▶ refund_pending (menunggu pengembalian nyata atau keputusan hangus)

Jurnal + status akhir ditulis dalam SATU transaksi (`core/tx.run_in_transaction`); klaim di luar transaksi dan
dikembalikan bila gagal. DP lunas data lama (sebelum perbaikan, tanpa jurnal penerimaan) dilepas tanpa jurnal agar
akun kewajiban tidak minus (`legacy_no_journal`).

P3/F6 (ADR-0012): nominal DP = integer sen (`deposit_amount_sen` + cermin rupiah lewat `money.dual`). Jurnal terima /
kembalikan / hangus dibukukan dengan baris `dr_sen`/`cr_sen` = DP sen tersimpan PERSIS — pengembalian tidak pernah
melebihi (atau kurang dari) DP; tidak ada pengembalian sebagian (keputusan bisnis terpisah bila dibutuhkan).
"""
from __future__ import annotations

import math
from typing import Optional

from core.claims import claim_transition, release_claim
from core.db import get_db
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, MoneyError, dual, read_cents, to_cents
from core.tx import run_in_transaction
from models.reservation import DP_PAYMENT_METHODS
from services._reservation._common import _now

ACTIVE_RES_STATUSES = ("pending", "waitlist", "confirmed", "rescheduled")
APPLY_RES_STATUSES = ("confirmed", "rescheduled", "completed")
FORFEIT_RES_STATUSES = ("no_show", "cancelled")
HELD = ("paid", "refund_pending")        # DP yang masih menjadi kewajiban
# metode DP (models.reservation.DP_PAYMENT_METHODS) → tipe metode bayar untuk resolve_receipt_target. `other` TIDAK
# dipetakan (L-41 / E-62: dulu = Kas diam-diam) — wajib memilih rekening bank / metode bayar master.
_RECEIPT_KIND = {"cash": "cash", "transfer_bank": "transfer", "qris": "qris", "ovo": "ewallet", "gopay": "ewallet",
                 "dana": "ewallet", "shopeepay": "ewallet"}


def parse_amount_sen(value, field: str = "deposit_amount", *, allow_zero: bool = False) -> int:
    """Nominal DP dari klien (rupiah) → integer sen: angka hingga, > 0 (L-18: dulu −500.000 diterima); `allow_zero`
    untuk PUT umum (0 = tidak ada DP). Lebih dari 2 desimal dibulatkan HALF_UP sekali (= tipe `Money` di API)."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValidationError("Nominal DP harus lebih dari 0", field=field)
    try:
        c = to_cents(value, rounding=HALF_UP)
    except (MoneyError, TypeError, ValueError):
        raise ValidationError("Nominal DP harus berupa angka", field=field) from None
    return require_positive_sen(c, field, allow_zero=allow_zero)


def require_positive_sen(c: int, field: str = "deposit_amount", *, allow_zero: bool = False) -> int:
    if c < 0 or (c == 0 and not allow_zero):
        raise ValidationError("Nominal DP harus lebih dari 0", field=field)
    return c


def held_sen(doc: dict) -> int:
    """DP tersimpan reservasi (sen, `deposit_amount_sen` atau cermin lama) — wajib > 0 untuk dijurnal."""
    try:
        c = read_cents(doc, "deposit_amount")
    except MoneyError:
        raise ValidationError("Nominal DP harus berupa angka", field="deposit_amount") from None
    return require_positive_sen(c)


async def _load(reservation_id: str) -> dict:
    doc = await get_db().reservations.find_one({"id": reservation_id, "deleted_at": None}, {"_id": 0})
    if not doc:
        raise NotFoundError("Reservasi tidak ditemukan")
    return doc


async def _cash_account(doc: dict, *, method: Optional[str], payment_method_id: Optional[str],
                        bank_account_id: Optional[str], outgoing: bool) -> str:
    """Akun kas/bank lawan DP. Masuk: per metode (QRIS/e-wallet → piutang kartu, transfer → bank, tunai → kas).
    Keluar (refund): rekening bank yang dipilih, tunai → kas, selain itu bank utama."""
    from services import gl_mapping
    from services._journal._common import resolve_receipt_target
    db = get_db()
    if bank_account_id:
        ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
        if not ba or not ba.get("gl_account_id"):
            raise ValidationError("Rekening bank tidak ditemukan / belum terhubung ke akun COA", field="bank_account_id")
        return ba["gl_account_id"]
    if payment_method_id and not outgoing:
        pm = await db.payment_methods.find_one({"id": payment_method_id, "deleted_at": None})
        if not pm:
            raise ValidationError("Metode bayar tidak ditemukan", field="payment_method_id")
        if pm.get("type") == "deposit":
            raise ValidationError("Metode 'DP Reservasi' dipakai saat DP digunakan di tagihan, bukan saat diterima",
                                  field="payment_method_id")
        return await resolve_receipt_target(pm, doc.get("outlet_id"))
    if outgoing:
        if (method or "cash") == "cash":
            return await gl_mapping.resolve("cash_on_hand")
        return await gl_mapping.resolve("bank_default")   # L-41: refund non-tunai tidak jatuh ke Kas bila bank kosong
    kind = _RECEIPT_KIND.get(method or "cash")
    if kind is None:
        raise ValidationError(f"Metode DP '{method}' tidak punya akun tujuan — pilih rekening bank atau metode bayar "
                              "(Data Master › Payment Methods) agar DP tidak tercatat sebagai kas", field="bank_account_id")
    return await resolve_receipt_target({"type": kind, "name": method}, doc.get("outlet_id"))


async def _post(doc: dict, *, source_type: str, entry_date: str, description: str, dr: str, cr: str,
                amount_sen: int, user_id: str) -> dict:
    from services._journal._common import _post_journal
    je = await _post_journal(
        entry_date=entry_date, description=description, source_type=source_type, source_id=doc["id"],
        lines=[{"coa_id": dr, "dr_sen": amount_sen, "memo": description},
               {"coa_id": cr, "cr_sen": amount_sen, "memo": description}],
        user_id=user_id, dim_outlet=doc.get("outlet_id"), dim_brand=doc.get("brand_id"))
    if not je or not je.get("id"):
        raise ValidationError("Jurnal DP tidak terbentuk")
    return je


async def _transition(doc: dict, from_statuses: tuple, via: str, to: str, *, user_id: str, effect=None,
                      set_fields: Optional[dict] = None, res_statuses: Optional[tuple] = None, message: str) -> dict:
    """Klaim `deposit_status` asal → `via` (atomik), jalankan `effect` (jurnal) + tulis status akhir dalam satu
    transaksi; gagal → klaim dikembalikan ke status asal dan galat diteruskan."""
    rid = doc["id"]
    extra = {"status": {"$in": list(res_statuses)}} if res_statuses else None
    origin = None
    for st in from_statuses:
        try:
            await claim_transition("reservations", rid, st, via, field="deposit_status", extra_filter=extra,
                                   set_fields={"deposit_claimed_at": _now()}, message=message)
            origin = st
            break
        except ConflictError:
            continue
    if origin is None:
        raise ConflictError(message)

    async def _write() -> None:
        fields = dict(set_fields or {})
        if effect is not None:
            je_field, je_id = await effect()      # hanya id jurnal (dp_*_journal_entry_id), tanpa nilai uang
            fields[je_field] = je_id
        res = await get_db().reservations.update_one(
            {"id": rid, "deposit_status": via},
            {"$set": {"deposit_status": to, "updated_at": _now(), "updated_by": user_id, **fields},
             "$unset": {"deposit_claimed_at": ""}})
        if not res.modified_count:
            raise ConflictError("Status DP berubah saat diproses — muat ulang lalu periksa hasilnya")

    try:
        await run_in_transaction(_write)
    except BaseException:
        await release_claim("reservations", rid, via, origin, field="deposit_status", unset=["deposit_claimed_at"])
        raise
    from core.audit import log as audit_log
    after = {k: v for k, v in (set_fields or {}).items() if not k.endswith("_sen")}   # audit tetap rupiah
    await audit_log(user_id=user_id, entity_type="reservation", entity_id=rid, action=f"deposit_{to}",
                    before={"deposit_status": origin}, after={"deposit_status": to, **after})
    return await _load(rid)


async def request_deposit(reservation_id: str, *, user_id: str, amount, dp_deadline: Optional[str] = None) -> dict:
    """none/pending → pending: minta DP sebesar `amount` (> 0). Belum ada uang → belum ada jurnal."""
    amt = parse_amount_sen(amount)
    doc = await _load(reservation_id)
    fields = {**dual("deposit_amount", amt), **({"dp_deadline": dp_deadline} if dp_deadline is not None else {})}
    await claim_transition("reservations", doc["id"], ["none", "pending"], "pending", field="deposit_status",
                           set_fields={**fields, "updated_by": user_id},
                           extra_filter={"status": {"$in": list(ACTIVE_RES_STATUSES)}},
                           message="DP sudah diterima/diproses atau reservasi tidak aktif — nominal tidak bisa diubah")
    return await _load(doc["id"])


async def cancel_request(reservation_id: str, *, user_id: str) -> dict:
    """pending → none (DP tidak jadi diminta)."""
    doc = await _load(reservation_id)
    await claim_transition("reservations", doc["id"], ["none", "pending"], "none", field="deposit_status",
                           set_fields={"updated_by": user_id},
                           message="DP sudah diterima/diproses — gunakan pengembalian DP")
    return await _load(doc["id"])


async def receive_deposit(reservation_id: str, *, user_id: str, amount=None, method: Optional[str] = None,
                          payment_method_id: Optional[str] = None, bank_account_id: Optional[str] = None,
                          reference: Optional[str] = None, received_date: Optional[str] = None) -> dict:
    """none/pending → paid. Jurnal: Dr kas/bank (per metode), Cr Uang Muka Pelanggan."""
    from core.clock import today_str
    from services import gl_mapping
    doc = await _load(reservation_id)
    amt = parse_amount_sen(amount) if amount is not None else held_sen(doc)
    if method is not None and method not in DP_PAYMENT_METHODS:
        raise ValidationError(f"Metode DP tidak dikenal: {method}", field="dp_payment_method")
    if doc.get("status") not in ACTIVE_RES_STATUSES:
        raise ValidationError(f"Reservasi berstatus {doc.get('status')} tidak bisa menerima DP", field="status")
    date = (received_date or today_str())[:10]
    dr = await _cash_account(doc, method=method, payment_method_id=payment_method_id, bank_account_id=bank_account_id,
                             outgoing=False)
    cr = await gl_mapping.resolve("customer_deposit")

    async def effect() -> tuple[str, str]:
        je = await _post(doc, source_type="reservation_deposit", entry_date=date, amount_sen=amt, user_id=user_id,
                         dr=dr, cr=cr, description=f"DP reservasi {doc.get('customer_name') or ''} {doc.get('reservation_date') or ''}".strip())
        return "dp_journal_entry_id", je["id"]

    return await _transition(doc, ("none", "pending"), "receiving", "paid", user_id=user_id, effect=effect,
                             res_statuses=ACTIVE_RES_STATUSES,
                             set_fields={**dual("deposit_amount", amt), "dp_paid_at": _now(), "dp_received_date": date,
                                         "dp_received_by": user_id,
                                         **({"dp_payment_method": method} if method else {}),
                                         **({"dp_payment_method_id": payment_method_id} if payment_method_id else {}),
                                         **({"dp_reference": reference} if reference is not None else {})},
                             message="DP sudah diterima atau sedang diproses pengguna lain — muat ulang halaman")


async def apply_deposit(reservation_id: str, *, user_id: str, sales_date: Optional[str] = None,
                        reference: Optional[str] = None) -> dict:
    """paid → applied: DP dipakai membayar tagihan (sekali). Pelepasan kewajiban dibukukan oleh Daily Sales hari itu
    lewat metode bayar ber-tipe `deposit` — aksi ini tidak menjurnal agar tidak terhitung dua kali."""
    from core.clock import today_str
    doc = await _load(reservation_id)
    return await _transition(doc, ("paid",), "applying", "applied", user_id=user_id, res_statuses=APPLY_RES_STATUSES,
                             set_fields={"dp_applied_at": _now(), "dp_applied_by": user_id,
                                         "dp_applied_sales_date": (sales_date or today_str())[:10],
                                         **({"dp_applied_reference": reference} if reference else {})},
                             message="DP tidak berstatus lunas / reservasi belum dikonfirmasi — tidak bisa dipakai")


async def refund_deposit(reservation_id: str, *, user_id: str, method: Optional[str] = None,
                         bank_account_id: Optional[str] = None, reference: Optional[str] = None,
                         refund_date: Optional[str] = None, reason: Optional[str] = None) -> dict:
    """paid/refund_pending → refunded. Jurnal: Dr Uang Muka Pelanggan, Cr kas/bank (uang benar-benar keluar)."""
    from core.clock import today_str
    from services import gl_mapping
    doc = await _load(reservation_id)
    if method is not None and method not in DP_PAYMENT_METHODS:
        raise ValidationError(f"Metode pengembalian tidak dikenal: {method}", field="dp_payment_method")
    date = (refund_date or today_str())[:10]
    legacy = not doc.get("dp_journal_entry_id")
    effect = None
    if not legacy:
        amt = held_sen(doc)          # pengembalian = DP tersimpan, sen persis (tidak lebih, tidak kurang)
        cr = await _cash_account(doc, method=method or doc.get("dp_payment_method"), payment_method_id=None,
                                 bank_account_id=bank_account_id, outgoing=True)
        dr = await gl_mapping.resolve("customer_deposit")

        async def effect() -> tuple[str, str]:
            je = await _post(doc, source_type="reservation_deposit_refund", entry_date=date, amount_sen=amt,
                             user_id=user_id, dr=dr, cr=cr,
                             description=f"Pengembalian DP reservasi {doc.get('customer_name') or ''}".strip())
            return "dp_refund_journal_entry_id", je["id"]

    return await _transition(doc, HELD, "refunding", "refunded", user_id=user_id, effect=effect,
                             set_fields={"dp_refunded_at": _now(), "dp_refunded_by": user_id, "dp_refund_date": date,
                                         **({"dp_refund_reference": reference} if reference else {}),
                                         **({"dp_refund_reason": reason} if reason else {}),
                                         **({"legacy_no_journal": True} if legacy else {})},
                             message="DP tidak berstatus lunas/menunggu pengembalian — muat ulang halaman")


async def forfeit_deposit(reservation_id: str, *, user_id: str, reason: Optional[str] = None,
                          forfeit_date: Optional[str] = None) -> dict:
    """paid/refund_pending → forfeited (reservasi no-show/batal sesuai kebijakan). Jurnal: Dr Uang Muka Pelanggan,
    Cr Pendapatan lain. Perlakuan pajak DP hangus (PB1/PBJT) perlu dikonfirmasi konsultan + Perda setempat: UU 1/2022
    (HKPD) Pasal 57 ayat (1) dasar PBJT = jumlah yang dibayar konsumen dan Pasal 59 ayat (3) PBJT terutang saat
    pembayaran, penyerahan, atau konsumsi — apakah DP (dan DP hangus tanpa konsumsi) sudah terutang PBJT bergantung pada
    Perda/tafsiran daerah; ERP tidak menghitung PBJT atas DP (docs/tax/VERIFIKASI_PAJAK_2026-12.md)."""
    from core.clock import today_str
    from services import gl_mapping
    doc = await _load(reservation_id)
    if doc.get("status") not in FORFEIT_RES_STATUSES:
        raise ValidationError("DP hanya bisa dinyatakan hangus untuk reservasi no-show/batal", field="deposit_status")
    date = (forfeit_date or today_str())[:10]
    legacy = not doc.get("dp_journal_entry_id")
    effect = None
    if not legacy:
        amt = held_sen(doc)
        dr = await gl_mapping.resolve("customer_deposit")
        cr = await gl_mapping.resolve("revenue_other")

        async def effect() -> tuple[str, str]:
            je = await _post(doc, source_type="reservation_deposit_forfeit", entry_date=date, amount_sen=amt,
                             user_id=user_id, dr=dr, cr=cr,
                             description=f"DP reservasi hangus {doc.get('customer_name') or ''}".strip())
            return "dp_forfeit_journal_entry_id", je["id"]

    return await _transition(doc, HELD, "forfeiting", "forfeited", user_id=user_id, effect=effect,
                             res_statuses=FORFEIT_RES_STATUSES,
                             set_fields={"dp_forfeited_at": _now(), "dp_forfeited_by": user_id,
                                         **({"dp_forfeit_reason": reason} if reason else {}),
                                         **({"legacy_no_journal": True} if legacy else {})},
                             message="DP tidak berstatus lunas/menunggu pengembalian — muat ulang halaman")
