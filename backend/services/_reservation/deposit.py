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
    paid/refund_pending ─▶ refunded   penuh:    Dr Uang Muka Pelanggan (DP)   Cr kas/bank (DP)
                                      sebagian (P4, hanya reservasi batal/no-show): SATU jurnal
                                                Dr Uang Muka Pelanggan (DP tersimpan)
                                                Cr kas/bank (nominal dikembalikan)
                                                Cr Pendapatan lain (sisa = biaya pembatalan)
    paid/refund_pending ─▶ forfeited  Dr Uang Muka Pelanggan   Cr Pendapatan lain (hangus; reservasi no-show/batal)
    reservasi dibatalkan saat DP paid ─▶ refund_pending (menunggu pengembalian nyata atau keputusan hangus)

Pengembalian sebagian (P4, keputusan pemilik 2026-12): hanya untuk reservasi berstatus batal/no-show
(`FORFEIT_RES_STATUSES`) dengan DP `paid`/`refund_pending`; sisa DP yang tidak dikembalikan langsung menjadi Pendapatan
lain (biaya pembatalan) di jurnal yang sama dan DP selesai (`refunded`). Reservasi aktif → hanya pengembalian penuh.
Tanpa persetujuan tambahan (izin & alur sama dengan pengembalian penuh); nominal kembali & ditahan dicatat di dokumen
(`dp_refund_amount`/`dp_retained_amount`, tulis-ganda sen) dan di audit log. DP lunas lama tanpa jurnal penerimaan
(`legacy_no_journal`) hanya bisa dikembalikan penuh atau dinyatakan hangus. DP `refunded` lama (sebelum P4) tidak punya
`dp_refund_amount` → pembaca memakai DP tersimpan sebagai nominal kembali (penuh) dan 0 sebagai porsi ditahan.
Perlakuan pajak (PBJT) atas porsi ditahan = sama dengan DP hangus: PERLU VERIFIKASI KONSULTAN PAJAK
(lihat `forfeit_deposit`; docs/tax/VERIFIKASI_PAJAK_2026-12.md butir 17) — ERP tidak menghitung PBJT atasnya.

Jurnal + status akhir ditulis dalam SATU transaksi (`core/tx.run_in_transaction`); klaim di luar transaksi dan
dikembalikan bila gagal. DP lunas data lama (sebelum perbaikan, tanpa jurnal penerimaan) dilepas tanpa jurnal agar
akun kewajiban tidak minus (`legacy_no_journal`).

P3/F6 (ADR-0012): nominal DP = integer sen (`deposit_amount_sen` + cermin rupiah lewat `money.dual`). Jurnal terima /
kembalikan / hangus dibukukan dengan baris `dr_sen`/`cr_sen` dari DP sen tersimpan PERSIS — pengembalian tidak pernah
melebihi DP; pengembalian sebagian (P4) memecah DP persis dalam sen: kembali + ditahan = DP tersimpan.
"""
from __future__ import annotations

import math
from typing import Optional

from core.claims import claim_transition, release_claim
from core.db import get_db
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, MoneyError, cents_to_float, dual, from_cents, read_cents, to_cents
from core.status_labels import status_label
from core.tx import run_in_transaction
from models.reservation import DP_PAYMENT_METHODS
from services._reservation._common import _now

ACTIVE_RES_STATUSES = ("pending", "waitlist", "confirmed", "rescheduled")
APPLY_RES_STATUSES = ("confirmed", "rescheduled", "completed")
FORFEIT_RES_STATUSES = ("no_show", "cancelled")
HELD = ("paid", "refund_pending")        # DP yang masih menjadi kewajiban
# penanda klaim `*-ing` (dilepas/dibaca claim_sweeper): waktu, status asal, dan isian non-nominal aksi itu (metode bayar,
# tanggal, referensi, alasan) — agar klaim macet yang jurnalnya sudah terposting diselesaikan persis, bukan ditebak
CLAIM_FIELDS = ("deposit_claimed_at", "deposit_claim_from", "deposit_claim_fields")
# metode DP (models.reservation.DP_PAYMENT_METHODS) → tipe metode bayar untuk resolve_receipt_target. `other` TIDAK
# dipetakan (L-41 / E-62: dulu = Kas diam-diam) — wajib memilih rekening bank / metode bayar master.
_RECEIPT_KIND = {"cash": "cash", "transfer_bank": "transfer", "qris": "qris", "ovo": "ewallet", "gopay": "ewallet",
                 "dana": "ewallet", "shopeepay": "ewallet"}


def require_receive_method(method: Optional[str], *, field: str = "dp_payment_method") -> str:
    """UAT M-264: DP yang ditandai lunas wajib menyebut cara bayarnya — dulu kosong = Kas di Tangan, sehingga DP transfer
    tercatat sebagai uang laci. `other` tidak punya akun tujuan (L-41): perlu rekening/metode bayar master."""
    if not method:
        raise ValidationError("Pilih metode pembayaran DP dulu — uangnya masuk ke mana (tunai, transfer, QRIS, …) "
                              "menentukan akun yang dicatat", field=field)
    if method not in _RECEIPT_KIND:
        raise ValidationError(f"Metode DP '{method}' belum punya akun tujuan — pilih tunai, transfer bank, QRIS, atau "
                              "e-wallet; atau simpan DP sebagai Menunggu Pembayaran", field=field)
    return method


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
    Tanpa metode/rekening apa pun → ditolak (M-264). Keluar (refund): rekening bank yang dipilih, tunai → kas, selain
    itu bank utama."""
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
    if not method:
        require_receive_method(method)
    kind = _RECEIPT_KIND.get(method)
    if kind is None:
        raise ValidationError(f"Metode DP '{method}' tidak punya akun tujuan — pilih rekening bank atau metode bayar "
                              "(Data Master › Payment Methods) agar DP tidak tercatat sebagai kas", field="bank_account_id")
    return await resolve_receipt_target({"type": kind, "name": method}, doc.get("outlet_id"))


async def _post(doc: dict, *, source_type: str, entry_date: str, description: str, dr: str, cr: str,
                amount_sen: int, user_id: str, extra_cr: tuple = ()) -> dict:
    """Satu jurnal DP: Dr `dr` = `amount_sen`; Cr `cr` = `amount_sen` − Σ `extra_cr`, plus baris kredit tambahan
    `extra_cr` = ((akun, sen, memo), …) — P4: porsi DP ditahan (biaya pembatalan). Seimbang persis dalam sen."""
    from services._journal._common import _post_journal
    rest = amount_sen - sum(c for _a, c, _m in extra_cr)
    if rest < 0 or any(c <= 0 for _a, c, _m in extra_cr):
        raise ValidationError("Rincian jurnal DP tidak valid")
    je = await _post_journal(
        entry_date=entry_date, description=description, source_type=source_type, source_id=doc["id"],
        lines=[{"coa_id": dr, "dr_sen": amount_sen, "memo": description},
               {"coa_id": cr, "cr_sen": rest, "memo": description},
               *({"coa_id": a, "cr_sen": c, "memo": m} for a, c, m in extra_cr)],
        user_id=user_id, dim_outlet=doc.get("outlet_id"), dim_brand=doc.get("brand_id"))
    if not je or not je.get("id"):
        raise ValidationError("Jurnal DP tidak terbentuk")
    return je


async def _transition(doc: dict, from_statuses: tuple, via: str, to: str, *, user_id: str, plan=None,
                      set_fields: Optional[dict] = None, res_statuses: Optional[tuple] = None, message: str) -> dict:
    """Klaim `deposit_status` asal → `via` (atomik), jalankan jurnal + tulis status akhir dalam satu transaksi; gagal →
    klaim dikembalikan ke status asal dan galat diteruskan.

    `plan(claimed)` → (effect | None, {field nominal: sen}): SEMUA yang bergantung isi reservasi (nominal DP, ada/tidaknya
    jurnal penerimaan, akun) dihitung dari dokumen HASIL KLAIM, bukan dari `doc` yang dibaca sebelumnya — di antara baca
    dan klaim, DP bisa diterima/diubah pengguna lain (dulu: refund ∥ terima DP → `refunded` tanpa jurnal, sisa di 2170).
    `effect()` menulis jurnal di dalam transaksi → (nama field id jurnal, id); None = DP lama tanpa jurnal penerimaan
    (ditandai `legacy_no_journal`). Nominalnya ditulis di sini lewat `money.dual` (sen + cermin rupiah)."""
    rid = doc["id"]
    extra = {"status": {"$in": list(res_statuses)}} if res_statuses else None
    origin = claimed = None
    for st in from_statuses:
        try:
            claimed = await claim_transition("reservations", rid, st, via, field="deposit_status", extra_filter=extra,
                                             set_fields={"deposit_claimed_at": _now(), "deposit_claim_from": st,
                                                         "deposit_claim_fields": dict(set_fields or {})},
                                             message=message)
            origin = st
            break
        except ConflictError:
            continue
    if origin is None:
        raise ConflictError(message)

    done = dict(set_fields or {})
    try:
        effect, amounts = await plan(claimed) if plan is not None else (None, {})
        if plan is not None and effect is None:
            done["legacy_no_journal"] = True
        for name, cents in amounts.items():
            done.update(dual(name, cents))

        async def _write() -> None:
            fields = dict(done)
            if effect is not None:
                je_field, je_id = await effect()      # hanya id jurnal (dp_*_journal_entry_id), tanpa nilai uang
                fields[je_field] = je_id
            res = await get_db().reservations.update_one(
                {"id": rid, "deposit_status": via},
                {"$set": {"deposit_status": to, "updated_at": _now(), "updated_by": user_id, **fields},
                 "$unset": {k: "" for k in CLAIM_FIELDS}})
            if not res.modified_count:
                raise ConflictError("Status DP berubah saat diproses — muat ulang lalu periksa hasilnya")

        await run_in_transaction(_write)
    except BaseException:
        await release_claim("reservations", rid, via, origin, field="deposit_status", unset=CLAIM_FIELDS)
        raise
    from core.audit import log as audit_log
    after = {k: v for k, v in done.items() if not k.endswith("_sen")}   # audit tetap rupiah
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
    amt_in = parse_amount_sen(amount) if amount is not None else None
    if amt_in is None:
        held_sen(doc)            # nominal belum pernah diminta → galat sebelum klaim
    if method is not None and method not in DP_PAYMENT_METHODS:
        raise ValidationError(f"Metode DP tidak dikenal: {method}", field="dp_payment_method")
    if not (payment_method_id or bank_account_id):
        method = method or doc.get("dp_payment_method")   # metode yang dicatat saat DP diminta
        if not method:
            require_receive_method(method)
    if doc.get("status") not in ACTIVE_RES_STATUSES:
        raise ValidationError(f"Reservasi berstatus {status_label(doc.get('status'))} tidak bisa menerima DP", field="status")
    date = (received_date or today_str())[:10]

    async def plan(cur: dict):
        amt = amt_in if amt_in is not None else held_sen(cur)
        dr = await _cash_account(cur, method=method, payment_method_id=payment_method_id,
                                 bank_account_id=bank_account_id, outgoing=False)
        cr = await gl_mapping.resolve("customer_deposit")

        async def effect() -> tuple[str, str]:
            je = await _post(cur, source_type="reservation_deposit", entry_date=date, amount_sen=amt, user_id=user_id,
                             dr=dr, cr=cr, description=f"DP reservasi {cur.get('customer_name') or ''} {cur.get('reservation_date') or ''}".strip())
            return "dp_journal_entry_id", je["id"]
        return effect, {"deposit_amount": amt}

    return await _transition(doc, ("none", "pending"), "receiving", "paid", user_id=user_id, plan=plan,
                             res_statuses=ACTIVE_RES_STATUSES,
                             set_fields={"dp_paid_at": _now(), "dp_received_date": date,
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


def _rp(cents: int) -> str:
    """Rp 1.234.567,89 (pesan galat)."""
    return "Rp " + f"{from_cents(cents):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def parse_refund_sen(amount) -> int:
    """Nominal dikembalikan dari klien (rupiah) → sen SEKALI (HALF_UP, = `parse_amount_sen`); ≤ 0 / bukan angka → 422."""
    try:
        return parse_amount_sen(amount, "refund_amount")
    except ValidationError:
        raise ValidationError("Nominal dikembalikan harus angka lebih dari 0", field="refund_amount",
                              status_code=422) from None


def refund_split(doc: dict, amount=None) -> tuple[int, int]:
    """(nominal dikembalikan, nominal ditahan) dalam sen untuk pengembalian DP `doc` — P4.

    `amount` = nominal dari klien (rupiah → sen SEKALI, HALF_UP seperti `parse_amount_sen`); None atau = DP tersimpan →
    penuh (ditahan 0). 0 < amount < DP → sebagian: hanya reservasi batal/no-show dengan DP berjurnal. amount ≤ 0, > DP,
    reservasi aktif, DP lama tanpa jurnal penerimaan → `ValidationError` 422 (field `refund_amount`)."""
    legacy = not doc.get("dp_journal_entry_id")
    if legacy:                       # DP lama tanpa jurnal: nominal hanya catatan, boleh kosong (L-18: dulu boleh < 0)
        try:
            held = max(read_cents(doc, "deposit_amount") or 0, 0)
        except MoneyError:
            raise ValidationError("Nominal DP harus berupa angka", field="deposit_amount") from None
    else:
        held = held_sen(doc)
    if amount is None:
        return held, 0
    refund = parse_refund_sen(amount)
    if refund > held:
        raise ValidationError(f"Nominal dikembalikan ({_rp(refund)}) melebihi DP tersimpan ({_rp(held)})",
                              field="refund_amount", status_code=422)
    if refund == held:
        return held, 0
    if legacy:
        raise ValidationError("DP lama tanpa jurnal penerimaan hanya bisa dikembalikan penuh atau dinyatakan hangus",
                              field="refund_amount", status_code=422)
    if doc.get("status") not in FORFEIT_RES_STATUSES:
        raise ValidationError("Pengembalian sebagian hanya untuk reservasi batal/no-show — reservasi aktif "
                              f"dikembalikan penuh ({_rp(held)})", field="refund_amount", status_code=422)
    return refund, held - refund


async def refund_deposit(reservation_id: str, *, user_id: str, method: Optional[str] = None,
                         bank_account_id: Optional[str] = None, reference: Optional[str] = None,
                         refund_date: Optional[str] = None, reason: Optional[str] = None, amount=None,
                         low_funds_reason: Optional[str] = None, user: Optional[dict] = None) -> dict:
    """paid/refund_pending → refunded. Penuh: Dr Uang Muka Pelanggan, Cr kas/bank (uang benar-benar keluar).

    P4 — `amount` < DP (hanya reservasi batal/no-show, `refund_split`): SATU jurnal Dr Uang Muka Pelanggan = DP
    tersimpan, Cr kas/bank = nominal dikembalikan, Cr Pendapatan lain = sisa (biaya pembatalan); DP selesai. Pajak
    (PBJT) atas porsi ditahan: perlu verifikasi konsultan pajak (sama dengan DP hangus, `forfeit_deposit`).

    M-019: melebihi saldo buku kas/bank asalnya → `low_funds_reason` wajib, tersimpan di `low_funds_notes`."""
    from core.clock import today_str
    from services import cash_bank_service as cb, gl_mapping
    doc = await _load(reservation_id)
    if method is not None and method not in DP_PAYMENT_METHODS:
        raise ValidationError(f"Metode pengembalian tidak dikenal: {method}", field="dp_payment_method")
    date = (refund_date or today_str())[:10]
    out_sen, _ = refund_split(doc, amount)      # masukan tidak sah → 422 sebelum klaim; angkanya dihitung ulang di `plan`
    source = None                               # rekening yang saldonya dicek; DP lama tanpa jurnal tidak mengeluarkan uang di buku
    if doc.get("dp_journal_entry_id"):
        gl = await _cash_account(doc, method=method or doc.get("dp_payment_method"), payment_method_id=None,
                                 bank_account_id=bank_account_id, outgoing=True)
        source = bank_account_id or await cb.account_of_gl(gl, outlet_id=doc.get("outlet_id"))

    async def plan(cur: dict):
        legacy = not cur.get("dp_journal_entry_id")
        refund, retained = refund_split(cur, amount)
        amounts = {"dp_refund_amount": refund, "dp_retained_amount": retained}
        if legacy:
            return None, amounts
        held = refund + retained     # = DP tersimpan, sen persis (tidak lebih, tidak kurang)
        cr = await _cash_account(cur, method=method or cur.get("dp_payment_method"), payment_method_id=None,
                                 bank_account_id=bank_account_id, outgoing=True)
        dr = await gl_mapping.resolve("customer_deposit")
        name = cur.get("customer_name") or ""
        extra = ()
        if retained:
            fee = f"Biaya pembatalan reservasi {name} {cur.get('reservation_date') or ''}".strip()
            extra = ((await gl_mapping.resolve("revenue_other"), retained, fee),)

        async def effect() -> tuple[str, str]:
            je = await _post(cur, source_type="reservation_deposit_refund", entry_date=date, amount_sen=held,
                             user_id=user_id, dr=dr, cr=cr, extra_cr=extra,
                             description=(f"Pengembalian sebagian DP reservasi {name}" if retained
                                          else f"Pengembalian DP reservasi {name}").strip())
            return "dp_refund_journal_entry_id", je["id"]
        return effect, amounts

    async with cb.funds_guard(source, cents_to_float(out_sen), user=user or {"id": user_id}, reason=low_funds_reason,
                              entity=("reservation", reservation_id), action="kembalikan DP") as low:
        return await _transition(doc, HELD, "refunding", "refunded", user_id=user_id, plan=plan,
                                 set_fields={"dp_refunded_at": _now(), "dp_refunded_by": user_id, "dp_refund_date": date,
                                             "dp_refund_method": "bank" if bank_account_id else method or doc.get("dp_payment_method") or "cash",
                                             **({"dp_refund_reference": reference} if reference else {}),
                                             **({"dp_refund_reason": reason} if reason else {}),
                                             **cb.low_funds_fields(doc, low)},
                                 message="DP tidak berstatus lunas/menunggu pengembalian — muat ulang halaman")


# ── klaim macet SETELAH jurnalnya terposting (claim_sweeper) ───────────────────────────────────────────────────────
# `je` = `live_journals_for_source(..., with_credits=True)`; hasil None = jurnal tidak cocok → diputuskan manual.

def receive_done_fields(doc: dict, je: dict) -> Optional[dict]:
    """`receiving` → DP diterima. Nominalnya = kredit Uang Muka Pelanggan di jurnal: `receive_deposit` menulis nominal
    yang sama ke jurnal & dokumen, dan boleh berbeda dari DP yang diminta (`deposit_amount` sebelum diterima). Tanpa
    isian klaim (klaim versi lama) metode bayarnya tidak diketahui — pengembalian berikutnya akan salah akun — → None."""
    credits, given = je.get("credit_cents") or [], doc.get("deposit_claim_fields")
    if len(credits) != 1 or not given:
        return None
    return {**given, **dual("deposit_amount", credits[0]), "dp_journal_entry_id": je["id"]}


def refund_done_fields(doc: dict, je: dict) -> Optional[dict]:
    """`refunding` → `refunded`: kredit pertama = dikembalikan, kredit kedua = ditahan (lihat `_post`)."""
    credits = je.get("credit_cents") or []
    if len(credits) not in (1, 2) or sum(credits) != read_cents(doc, "deposit_amount"):
        return None
    retained = credits[1] if len(credits) == 2 else 0
    return {"dp_refund_date": je.get("entry_date"), "dp_refunded_at": je.get("created_at") or _now(),
            "dp_refunded_by": je.get("posted_by"), **(doc.get("deposit_claim_fields") or {}),
            **dual("dp_refund_amount", credits[0]), **dual("dp_retained_amount", retained),
            "dp_refund_journal_entry_id": je["id"]}


def forfeit_done_fields(doc: dict, je: dict) -> Optional[dict]:
    """`forfeiting` → `forfeited`: seluruh DP tersimpan menjadi pendapatan (satu kredit)."""
    if (je.get("credit_cents") or []) != [read_cents(doc, "deposit_amount")]:
        return None
    return {"dp_forfeited_at": je.get("created_at") or _now(), "dp_forfeited_by": je.get("posted_by"),
            **(doc.get("deposit_claim_fields") or {}), "dp_forfeit_journal_entry_id": je["id"]}


def held_status(doc: dict, origin: Optional[str] = None) -> str:
    """Status DP yang (masih/kini) dipegang: `origin` (bawaan `paid`; klaim lama tidak mencatat asalnya), kecuali
    reservasinya sudah batal → `refund_pending`, seperti pembatalan reservasi ber-DP lunas."""
    return "refund_pending" if doc.get("status") == "cancelled" else (origin or "paid")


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

    async def plan(cur: dict):
        if not cur.get("dp_journal_entry_id"):
            return None, {}
        amt = held_sen(cur)
        dr = await gl_mapping.resolve("customer_deposit")
        cr = await gl_mapping.resolve("revenue_other")

        async def effect() -> tuple[str, str]:
            je = await _post(cur, source_type="reservation_deposit_forfeit", entry_date=date, amount_sen=amt,
                             user_id=user_id, dr=dr, cr=cr,
                             description=f"DP reservasi hangus {cur.get('customer_name') or ''}".strip())
            return "dp_forfeit_journal_entry_id", je["id"]
        return effect, {}

    return await _transition(doc, HELD, "forfeiting", "forfeited", user_id=user_id, plan=plan,
                             res_statuses=FORFEIT_RES_STATUSES,
                             set_fields={"dp_forfeited_at": _now(), "dp_forfeited_by": user_id,
                                         **({"dp_forfeit_reason": reason} if reason else {})},
                             message="DP tidak berstatus lunas/menunggu pengembalian — muat ulang halaman")
