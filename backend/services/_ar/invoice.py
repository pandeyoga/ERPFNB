"""AR Invoice CRUD (create, list, get, update, send)."""
from __future__ import annotations

import logging
import math
from core.clock import TZ as _BIZ_TZ, period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone, timedelta
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.enums import ArStatus  # L-40 (E-64)
from core.money import HALF_UP, MoneyError, cents_to_float, dual, read_cents, sum_cents, to_cents
from models.ar import make_ar_invoice
from models.money_in import MONEY_MAX, QTY_MAX
from services._ar.journal import _post_ar_je
from services.master_refs import require_ref

logger = logging.getLogger("aurora.ar")


async def _next_invoice_no() -> str:
    db = get_db()
    year = datetime.now(_BIZ_TZ).year  # L-37 / E-38: tahun WIB (31 Des 17:30Z = 1 Jan WIB → INV-<tahun baru>)
    key = f"AR_INV_SEQ_{year}"
    result = await db.system_settings.find_one_and_update(
        {"key": key},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    seq = result.get("seq", 1) if result else 1
    return f"INV-{year}-{str(seq).zfill(5)}"


# ── PPN keluaran (P1-1; audit L-13 / A1-25 / R4-26) ──────────────────────────────────────────────────────────────
# Dulu: PPN per baris = 12 % × harga (tanpa DPP nilai lain 11/12), dibulatkan sen per baris; tarif dari setelan lepas.
# Kini: SATU fungsi hitung (`tax_rules_id.compute_ppn_document`) dengan ketentuan dari Profil Pajak entitas pada tanggal
# invoice — tingkat dokumen, rupiah penuh, kode transaksi faktur ikut tersimpan. Entitas non-PKP tidak boleh memungut PPN.
_BUYER_EXTRA = ("customer_nik", "customer_passport", "customer_nitku", "customer_email")


def _buyer_extra(payload: dict, cust: Optional[dict]) -> dict:
    """Identitas pembeli tambahan untuk Faktur Pajak (NIK/paspor bila tanpa NPWP, NITKU, email)."""
    cust = cust or {}
    src = {"customer_nik": "nik", "customer_passport": "passport", "customer_nitku": "nitku", "customer_email": "email"}
    return {k: (payload.get(k) or cust.get(c) or None) for k, c in src.items()}


def _raw_lines(stored: list) -> list:
    """Baris tersimpan → bentuk masukan (`include_ppn` dari tarif/ PPN baris) untuk dihitung ulang."""
    return [{"description": ln.get("description", ""), "qty": ln.get("qty", 1), "unit_price": ln.get("unit_price", 0),
             "discount": ln.get("discount", 0), "goods_or_service": ln.get("goods_or_service"),
             "include_ppn": bool(ln.get("include_ppn", float(ln.get("ppn_rate") or 0) > 0 or read_cents(ln, "ppn") > 0))}
            for ln in stored]


def _line_sen(qty: float, unit_price: float, disc: int) -> tuple[int, int, int]:
    """(bruto, diskon, DPP) baris dalam sen — qty × harga dihitung desimal persis lalu HALF_UP (bukan float);
    `disc` = diskon baris dalam integer sen."""
    from decimal import Decimal
    gross = to_cents(Decimal(repr(qty)) * Decimal(repr(unit_price)), rounding=HALF_UP)
    return gross, disc, gross - disc


def _rp(d) -> float:
    """Nilai PPN/DPP dokumen (Decimal rupiah penuh dari `compute_ppn_document`) → rupiah lewat sen (tepat)."""
    return cents_to_float(to_cents(d))


async def _price_lines(raw_lines: list, invoice_date: str) -> tuple[list, int, int, Optional[dict]]:
    """Hitung baris + subtotal + PPN dokumen. Return (lines, subtotal_sen, tax_amount_sen, ppn_terms|None).
    P3/F2 (ADR-0012): diskon/DPP/PPN baris ditulis ganda (`*_sen` + cermin rupiah); subtotal = Σ DPP sen."""
    from core.exceptions import ConflictError, ValidationError
    from services import tax_profile_service as tps, tax_rules_id as rules
    lines: list = []
    for i, ln in enumerate(raw_lines):
        try:
            qty = float(ln.get("qty", 1))
            unit_price = float(ln.get("unit_price", 0))  # money-ok: harga satuan (tarif ADR-0004); qty × harga eksak di _line_sen
            disc_sen = to_cents(ln.get("discount", 0) or 0, rounding=HALF_UP)   # MoneyError ⊂ ValueError
        except (TypeError, ValueError, AttributeError):
            raise ValidationError("qty/unit_price/discount harus angka", field="lines")
        # L-39 / R4-24 (E-63): qty 0/negatif dulu diterima — invoice bernilai minus = credit note terselubung tanpa
        # persetujuan. Koreksi tagihan lewat Credit Note. Berlaku juga untuk pemanggil service langsung (AI, impor).
        if not (math.isfinite(qty) and 0 < qty <= QTY_MAX):
            raise ValidationError(f"Baris {i + 1}: qty harus lebih dari 0 (koreksi tagihan pakai Credit Note)",
                                  field=f"lines.{i}.qty")
        if not (math.isfinite(unit_price) and 0 <= unit_price <= MONEY_MAX):
            raise ValidationError(f"Baris {i + 1}: harga satuan harus angka ≥ 0", field=f"lines.{i}.unit_price")
        try:
            _gross, disc, dpp = _line_sen(qty, unit_price, disc_sen)
        except MoneyError:
            _gross, disc, dpp = 0, 0, -1
        if not (0 <= disc and dpp >= 0):
            raise ValidationError(f"Baris {i + 1}: diskon harus ≥ 0 dan tidak melebihi qty × harga",
                                  field=f"lines.{i}.discount")
        kind = ln.get("goods_or_service") if ln.get("goods_or_service") in rules.CORETAX_OPT else "barang"
        lines.append({"description": ln.get("description", ""), "qty": qty, "unit_price": unit_price,
                      **dual("discount", disc), **dual("dpp", dpp), "ppn_rate": 0, **dual("ppn", 0),
                      "include_ppn": bool(ln.get("include_ppn")), "goods_or_service": kind})
    subtotal = sum_cents(ln["dpp_sen"] for ln in lines)
    ppn_idx = [i for i, ln in enumerate(lines) if ln["include_ppn"]]
    if not ppn_idx:
        return lines, subtotal, 0, None
    invoice_date = tps.iso_date(invoice_date, "invoice_date")   # ketentuan PPN berlaku-tanggal → tanggal wajib valid
    profile = await tps.resolve(invoice_date)
    if profile and not profile.get("is_pkp"):
        raise ConflictError("Entitas bukan PKP pada tanggal invoice — invoice tidak boleh memungut PPN "
                            "(hapus centang PPN atau ubah Profil Pajak)", code="ENTITY_NOT_PKP", field="lines")
    terms = tps.terms(invoice_date, profile)
    try:
        calc = rules.compute_ppn_document([lines[i]["dpp"] for i in ppn_idx], terms)
    except ValueError as e:
        raise ValidationError(str(e), field="lines")
    for i, c in zip(ppn_idx, calc["lines"]):
        lines[i].update({"ppn_rate": float(terms["rate"]), "dpp_method": terms["dpp_method"],
                         "dpp_faktur": _rp(c["dpp"]), "dpp_nilai_lain": _rp(c["dpp_nilai_lain"]),
                         **dual("ppn", to_cents(c["ppn"], rounding=HALF_UP))})
    ppn_terms = {"rate": float(terms["rate"]), "dpp_method": terms["dpp_method"],
                 "kode_transaksi": terms["kode_transaksi"], "dpp": _rp(calc["dpp"]),
                 "dpp_nilai_lain": _rp(calc["dpp_nilai_lain"]), "ppn": _rp(calc["ppn"]),
                 "profile_configured": bool(profile)}
    return lines, subtotal, to_cents(calc["ppn"], rounding=HALF_UP), ppn_terms


def _assert_billable(lines: list, total_sen: int) -> None:
    """M-473 S3: tagihan ke pelanggan harus bernilai dan jelas isinya, sejak draf (dulu Rp 0 tanpa deskripsi bisa terkirim)."""
    from core.exceptions import ValidationError
    for i, ln in enumerate(lines):
        if not str(ln.get("description") or "").strip():
            raise ValidationError(f"Baris {i + 1}: deskripsi wajib diisi", field=f"lines.{i}.description")
    if total_sen <= 0:
        raise ValidationError("Total invoice masih Rp 0. Isi harga barisnya dulu", field="lines")


def _totals(subtotal: int, tax_amount: int, paid: int) -> dict:
    """Subtotal/PPN/total/sisa dalam sen + cermin rupiah (F2) — satu tempat untuk buat, ubah & hitung ulang draft."""
    total = subtotal + tax_amount
    return {**dual("subtotal", subtotal), **dual("tax_amount", tax_amount), **dual("total_amount", total),
            **dual("outstanding", total - paid)}


async def buyer_identity(invoice: dict) -> dict:
    """Identitas pembeli invoice (invoice > master customer) untuk Faktur Pajak."""
    cust = {}
    if invoice.get("customer_id"):
        cust = await get_db().ar_customers.find_one({"id": invoice["customer_id"]}) or {}
    return {"npwp": invoice.get("customer_npwp") or cust.get("npwp"),
            "nik": invoice.get("customer_nik") or cust.get("nik"),
            "passport": invoice.get("customer_passport") or cust.get("passport"),
            "nitku": invoice.get("customer_nitku") or cust.get("nitku"),
            "email": invoice.get("customer_email") or cust.get("email"),
            "name": invoice.get("customer_name") or cust.get("name"),
            "address": invoice.get("customer_address") or cust.get("address")}


async def list_ppn_invoices(period: str) -> list[dict]:
    """Invoice AR terbit (bukan draft/batal) ber-PPN pada masa pajak — dipakai e-Faktur (cek dokumen faktur hilang)."""
    q = {"deleted_at": None, "period": period, "status": {"$nin": list(ArStatus.NOT_IN_SUBLEDGER)},
         "tax_amount_sen": {"$gt": 0}}
    proj = {"_id": 0, "id": 1, "invoice_no": 1, "invoice_date": 1, "tax_amount": 1, "tax_amount_sen": 1, "status": 1,
            "ppn_terms": 1}
    return await get_db().ar_invoices.find(q, proj).to_list(5000)


INVOICE_NO_INDEX = "ar_invoice_no_norm_unique"
_DUP_CODE = "AR_INVOICE_NO_DUPLICATE"


def _dup_error(invoice_no: str, other: Optional[str] = None):
    from core.exceptions import ConflictError
    return ConflictError(f"Nomor invoice {invoice_no} sudah dipakai" + (f" (invoice {other})" if other else "")
                         + " — nomor invoice AR harus unik", code=_DUP_CODE, field="invoice_no")


async def _invoice_no_for(payload: dict) -> tuple[str, str]:
    """L-36 / A1-23 (E-39): nomor invoice AR unik. Nomor dari klien dinormalisasi (`utils.invoice_no`: huruf kecil,
    tanpa spasi/tanda baca/zero-width — "INV-001" = "inv 001") lalu dicek; kembar → 409 `AR_INVOICE_NO_DUPLICATE`.
    Nomor otomatis yang kebetulan sudah dipakai nomor manual dilewati ke nomor berikutnya. Index unik parsial
    `ar_invoice_no_norm_unique` (core/db.py) menjaga balapan dua permintaan bersamaan."""
    from core.exceptions import ValidationError
    from utils.invoice_no import normalize_invoice_no
    db = get_db()
    manual = str(payload.get("invoice_no") or "").strip()
    if manual:
        norm = normalize_invoice_no(manual)
        if not norm:
            raise ValidationError("Nomor invoice harus berisi huruf/angka", field="invoice_no")
        other = await db.ar_invoices.find_one({"invoice_no_norm": norm, "deleted_at": None}, {"invoice_no": 1})
        if other:
            raise _dup_error(manual, other.get("invoice_no"))
        return manual, norm
    for _ in range(20):
        no = await _next_invoice_no()
        norm = normalize_invoice_no(no)
        if not await db.ar_invoices.find_one({"invoice_no_norm": norm, "deleted_at": None}, {"_id": 1}):
            return no, norm
    raise _dup_error(no)


def _invoice_date(value) -> str:
    """Tanggal invoice = tanggal bisnis WIB `YYYY-MM-DD` yang valid (L-37: teks bebas dulu memotong periode salah)."""
    from core.exceptions import ValidationError
    from models.money_in import YEAR_MAX, YEAR_MIN
    raw = str(value or "").strip()
    try:
        if len(raw) != 10:
            raise ValueError
        d = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("invoice_date harus tanggal YYYY-MM-DD yang valid", field="invoice_date")
    if not YEAR_MIN <= d.year <= YEAR_MAX:
        raise ValidationError("invoice_date di luar rentang tahun wajar", field="invoice_date")
    return raw


# ── Jejak audit (M-473 S2): siapa membuat, mengubah, mengirim, membatalkan, dengan nilai lama → baru ──
_AUDITED = ("customer_name", "customer_npwp", "customer_address", "channel", "invoice_date", "due_date", "outlet_id", "notes",
            "lines", "subtotal", "tax_amount", "total_amount", *_BUYER_EXTRA)
_LINE_AUDITED = ("description", "qty", "unit_price", "discount", "include_ppn")
_PRIVATE = ("customer_nik", "customer_passport")      # nomor identitas: dicatat berubah, nilainya tidak disalin ke log


def _audit_view(doc: dict) -> dict:
    out = {k: doc.get(k) for k in _AUDITED if doc.get(k) not in (None, "", [])}
    if "lines" in out:
        out["lines"] = [{k: ln.get(k) for k in _LINE_AUDITED} for ln in out["lines"]]
    return out


def audit_diff(before: dict, after: dict) -> tuple[dict, dict]:
    """(lama, baru) hanya field yang berbeda."""
    old, new = _audit_view(before), _audit_view(after)
    keys = [k for k in _AUDITED if old.get(k) != new.get(k)]

    def show(src: dict) -> dict:
        return {k: "(tidak ditampilkan)" if k in _PRIVATE and src.get(k) else src.get(k) for k in keys}
    return show(old), show(new)


async def create_invoice(payload: dict, *, user_id: str, user: Optional[dict] = None) -> dict:
    """Buat invoice AR (draft), atau langsung terbit bila `auto_post` (jurnal + Faktur Pajak + status `sent`).

    L-52 / E-71 / B-15 (audit data 2026-12-12): dulu `auto_post` menyimpan draft + memakai nomor lalu posting gagal
    (mis. periode terkunci) → 409 padahal draft & nomor tertinggal; klien mengulang → draft yatim menumpuk. Kini
    "gagal terbit = tidak ada invoice": periode & pemetaan akun dicek SEBELUM nomor diambil, lalu nomor → invoice →
    jurnal → faktur → status ditulis dalam SATU transaksi (`core/tx.py`; nomor ikut batal). Fallback standalone: draft
    yang gagal terbit (belum berjurnal) dihapus kembali (nomor seri tetap terpakai — butuh replica set)."""
    from core.exceptions import ValidationError
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 line item diperlukan")
    if payload.get("auto_post"):
        # P2-5 / L-42: terbit langsung = pembuat memposting invoicenya sendiri → hanya dengan finance.sod.override;
        # dicek sebelum dokumen dibuat (tanpa draft yatim)
        await _sod_issue({"created_by": user_id}, user_id=user_id, user=user)   # dicatat oleh mark_sent
    invoice_date = _invoice_date(payload.get("invoice_date") or _biz_today())
    period = invoice_date[:7]
    auto_post = bool(payload.get("auto_post"))
    await require_ref("outlets", payload.get("outlet_id"), field="outlet_id")   # M-475: toko dari Master Data

    lines, subtotal, tax_amount, ppn_terms = await _price_lines(payload.get("lines", []), invoice_date)
    _assert_billable(lines, subtotal + tax_amount)
    if auto_post:   # prasyarat posting dicek sebelum nomor diambil (sama dengan GR: periode → 400 PERIOD_LOCKED)
        from services._ar.journal import resolve_ar_accounts
        from services._period import assert_period_unlocked
        await assert_period_unlocked(period, action="terbitkan AR Invoice")
        await resolve_ar_accounts()
    if not auto_post:
        draft = await _insert_invoice(payload, invoice_date, period, lines, subtotal, tax_amount, ppn_terms,
                                      user_id=user_id, user=user)
        await _notify_senders(draft)
        return draft

    from core.tx import run_in_transaction
    return await run_in_transaction(_insert_invoice, payload, invoice_date, period, lines, subtotal, tax_amount,
                                    ppn_terms, user_id=user_id, user=user)


async def _insert_invoice(payload: dict, invoice_date: str, period: str, lines: list, subtotal: int,
                          tax_amount: int, ppn_terms: Optional[dict], *, user_id: str,
                          user: Optional[dict] = None) -> dict:
    """Nomor → dokumen invoice → (auto_post) terbit. Dijalankan di dalam transaksi untuk `auto_post` (bisa diulang)."""
    from core.tx import tx_active
    db = get_db()
    invoice_no, invoice_no_norm = await _invoice_no_for(payload)   # setelah validasi baris: galat tidak memakan nomor

    customer_id = payload.get("customer_id")
    customer_name = payload.get("customer_name", "")
    cust = await db.ar_customers.find_one({"id": customer_id}) if customer_id else None
    if customer_id and not customer_name:
        customer_name = (cust or {}).get("name", "")

    credit_days = int(payload.get("credit_terms_days", 30) or 30)
    try:
        inv_dt = datetime.strptime(invoice_date, "%Y-%m-%d")
        due_date = (inv_dt + timedelta(days=credit_days)).strftime("%Y-%m-%d")
    except Exception:
        due_date = invoice_date

    doc = make_ar_invoice(
        invoice_no=invoice_no,
        customer_id=customer_id,
        customer_name=customer_name,
        customer_npwp=payload.get("customer_npwp") or (cust or {}).get("npwp"),
        customer_address=payload.get("customer_address") or (cust or {}).get("address"),
        channel=payload.get("channel", "b2b"),
        invoice_date=invoice_date,
        due_date=payload.get("due_date") or due_date,
        lines=lines,
        subtotal_sen=subtotal,
        tax_amount_sen=tax_amount,
        total_amount_sen=subtotal + tax_amount,
        outlet_id=payload.get("outlet_id"),
        period=period,
        notes=payload.get("notes"),
        created_by=user_id,
    )
    doc.update(_buyer_extra(payload, cust))
    doc["invoice_no_norm"] = invoice_no_norm
    if ppn_terms:
        doc["ppn_terms"] = ppn_terms
    if payload.get("auto_post") and tax_amount > 0:
        # terbit langsung: identitas pembeli Faktur Pajak (PKP) dicek sebelum dokumen dibuat — tidak ada draft yatim
        from services import efaktur_service
        await efaktur_service.prepare_ar_faktur(doc, await buyer_identity(doc))
    from pymongo.errors import DuplicateKeyError
    try:
        # money-ok: dokumen dari models/ar.make_ar_invoice (dual + mark ar_invoices)
        await db.ar_invoices.insert_one(doc)
    except DuplicateKeyError:   # nomor sama disimpan permintaan lain bersamaan (index ar_invoice_no_norm_unique)
        raise _dup_error(invoice_no)
    await audit_log(user_id=user_id, entity_type="ar_invoice", entity_id=doc["id"], action="create",
                    after={"invoice_no": invoice_no, **audit_diff({}, serialize(doc))[1]})
    if payload.get("auto_post"):
        # FIN-05: posting = issuing. Mark the invoice sent so it can no longer be edited behind
        # the GL (edits after auto_post never reached the ledger: JE 112k vs invoice 1.12M).
        try:
            return await mark_sent(doc["id"], user_id=user_id, user=user)
        except BaseException:
            if not tx_active():   # fallback standalone (L-52): draft yang gagal terbit & belum berjurnal dihapus lagi
                await db.ar_invoices.delete_one({"id": doc["id"], "status": "draft", "je_id": None})
            raise
    return serialize(doc)


async def _notify_senders(draft: dict) -> None:
    """M-473: staf membuat, orang lain mengirim. Pengirim diberi tahu begitu drafnya tersimpan supaya tagihan tidak mengendap
    (drafnya juga tampil di Pusat Persetujuan: jenis `ar_invoice_send`)."""
    from core.security import has_group_scope, users_with_any_perm
    from services._approval.notifications import _push_approval_notif
    from services._approval.permissions import involved_in
    from services._ar.draft import DRAFT_LINK
    from utils.rupiah import rp
    senders = await users_with_any_perm(["finance.ar.send"],
                                        projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})
    for u in senders:
        if u["id"] not in involved_in(draft) and has_group_scope(u):       # Piutang = modul tingkat Group (routers/ar.py)
            await _push_approval_notif(
                user_id=u["id"], type_="warn", title=f"Invoice {draft['invoice_no']} menunggu Anda kirim",
                body=f"{draft.get('customer_name') or 'Pelanggan'} · {rp(draft.get('total_amount'))}",
                entity_type="ar_invoice", entity_id=draft["id"], link=DRAFT_LINK.format(draft["id"]))


async def _sod_issue(doc: dict, *, user_id: str, user: Optional[dict]) -> Optional[dict]:
    """P2-5 / L-42 (A1-15): yang membuat ATAU mengubah draf (`sod_user_ids`, M-473 S2) tidak menerbitkannya sendiri, kecuali izin
    eksplisit `finance.sod.override` → pelaku dikembalikan agar pemakaiannya dicatat di audit log sesudah terbit."""
    from services.approval_service import enforce_sod, load_actor
    actor = await load_actor(user_id, user)
    return actor if await enforce_sod("ar_invoice", doc, actor, action="send", log=False) else None


def _with_overdue(d: dict, today: str) -> dict:
    """Status turunan `overdue` saat dibaca — hanya untuk piutang yang masih bisa ditagih. Dulu draft (belum terbit),
    credited & write-off yang lewat jatuh tempo juga tampil `overdue`: draft kehilangan tombol Edit/Kirim di daftar AR."""
    if d["status"] in ArStatus.RECEIVABLE and (d.get("due_date") or today) < today:
        d["status"] = ArStatus.OVERDUE
    return d


async def list_invoices(
    *,
    period: Optional[str] = None,
    status: Optional[str] = None,
    channel: Optional[str] = None,
    customer_id: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
) -> tuple[list, dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if period:
        q["period"] = period
    if status:
        q["status"] = status
    if channel:
        q["channel"] = channel
    if customer_id:
        q["customer_id"] = customer_id
    skip = (page - 1) * per_page
    items = await db.ar_invoices.find(q).sort([("invoice_date", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.ar_invoices.count_documents(q)
    today = _biz_today()
    result = [_with_overdue(serialize(inv), today) for inv in items]
    return result, {"page": page, "per_page": per_page, "total": total}


async def get_invoice(invoice_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.ar_invoices.find_one({"id": invoice_id, "deleted_at": None})
    if not doc:
        return None
    return _with_overdue(serialize(doc), _biz_today())


def _assert_seen(doc: dict, seen: Optional[tuple[int, int]]) -> None:
    """M-473: yang dikirim = yang dilihat pengirim. `seen` = (versi draf, total sen) di layarnya; None = pemanggil internal
    yang membuat & menerbitkan sekaligus (`auto_post`)."""
    if seen is not None and seen != (int(doc.get("draft_version") or 0), read_cents(doc, "total_amount")):
        from core.exceptions import ConflictError
        from utils.rupiah import rp
        raise ConflictError(f"Draf {doc['invoice_no']} berubah sejak Anda membukanya. Totalnya sekarang "
                            f"{rp(cents_to_float(read_cents(doc, 'total_amount')))}. Muat ulang, periksa isinya, lalu kirim lagi",
                            code="INVOICE_DRAFT_CHANGED")


async def mark_sent(invoice_id: str, *, user_id: str, user: Optional[dict] = None,
                    seen: Optional[tuple[int, int]] = None) -> dict:
    """Terbitkan invoice draft: jurnal AR + Faktur Pajak + status `sent`. Isi yang dilihat pengirim diikat lewat `seen`.

    P3/F2 temuan (b): dulu `find_one` → cek draft → jurnal → `update_one` — kirim ganda / kirim ∥ ubah sama-sama lolos
    cek draft → jurnal AR dua kali (piutang & pendapatan ganda) atau invoice diubah setelah jurnalnya dibuat. Kini klaim
    atomik `draft → sending → sent` (`core.claims.claimed`): satu pemenang, sisanya 409; galat di tengah → kembali
    `draft` (macet `sending` = alarm penyapu klaim)."""
    from core.claims import claimed
    db = get_db()
    doc = await db.ar_invoices.find_one({"id": invoice_id, "deleted_at": None})
    if not doc:
        from core.exceptions import NotFoundError
        raise NotFoundError("Invoice")
    if doc.get("status") != ArStatus.DRAFT:
        raise ValueError(f"Invoice {doc.get('invoice_no')} bukan draf lagi, jadi tidak bisa dikirim. Muat ulang halaman")
    if doc.get("returned_at"):
        from core.exceptions import ConflictError
        raise ConflictError(f"Draf {doc['invoice_no']} sudah dikembalikan ke pembuatnya. Kirim sesudah diperbaiki dan diajukan lagi")
    _assert_seen(doc, seen)
    _assert_billable(doc.get("lines") or [], read_cents(doc, "total_amount"))
    sod_actor = await _sod_issue(doc, user_id=user_id, user=user)
    now = datetime.now(timezone.utc).isoformat()
    async with claimed("ar_invoices", invoice_id, ArStatus.DRAFT, ArStatus.SENDING, ArStatus.SENT,
                       done_fields={"sent_at": now}, extra_filter={"draft_version": doc.get("draft_version"),
                                                                      "returned_at": None},
                       message="Draf ini baru saja diubah atau dikirim orang lain. Muat ulang halaman") as doc:
        faktur = None
        if read_cents(doc, "tax_amount") > 0:
            doc = await _reprice_legacy_draft(doc)
            _assert_seen(doc, seen)      # PPN dihitung ulang dengan ketentuan hari ini → total berbeda dari yang dilihat
            # P1-1 (L-14): PKP → identitas pembeli divalidasi SEBELUM jurnal; Faktur Pajak dibuat sekali per invoice
            from services import efaktur_service
            faktur = await efaktur_service.prepare_ar_faktur(doc, await buyer_identity(doc))
        if not doc.get("je_id"):
            await _post_ar_je(doc, user_id=user_id)
        if faktur:
            from services import efaktur_service
            await efaktur_service.ensure_ar_faktur(faktur, user_id=user_id)
    await audit_log(user_id=user_id, entity_type="ar_invoice", entity_id=invoice_id, action="send",
                    before={"status": ArStatus.DRAFT}, after={"status": ArStatus.SENT, "invoice_no": doc.get("invoice_no"),
                                                              "total_amount": cents_to_float(read_cents(doc, "total_amount"))})
    if sod_actor:
        from services.approval_service import log_sod_override
        await log_sod_override("ar_invoice", serialize(doc), sod_actor, action="send")
    return await get_invoice(invoice_id)


async def _reprice_legacy_draft(doc: dict) -> dict:
    """Draft yang dihitung tanpa Profil Pajak (dibuat sebelum P1-1, atau sebelum profil diatur) dihitung ulang dengan
    ketentuan PPN yang berlaku saat terbit — angka faktur = angka jurnal."""
    if doc.get("je_id") or (doc.get("ppn_terms") or {}).get("profile_configured"):
        return doc
    lines, subtotal, tax_amount, ppn_terms = await _price_lines(_raw_lines(doc.get("lines") or []),
                                                                str(doc.get("invoice_date") or _biz_today()))
    upd = {"lines": lines, **_totals(subtotal, tax_amount, read_cents(doc, "paid_amount")), "ppn_terms": ppn_terms}
    # dipanggil di dalam klaim `sending` (mark_sent) — bukan draft lagi
    await get_db().ar_invoices.update_one({"id": doc["id"], "status": ArStatus.SENDING, "je_id": None}, {"$set": upd})
    return {**doc, **upd}


async def update_invoice(invoice_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    """Update draft invoice fields.

    Recomputes derived totals when `lines` change, and `period` when
    `invoice_date` changes, so the stored invoice stays internally consistent
    (RC-7: avoid subtotal/tax/total drift). Draft-only. Pengubahnya dicatat di `sod_user_ids`: ia ikut menentukan isinya,
    jadi orang lain yang mengirim (M-473 S2).
    """
    db = get_db()
    invoice = await db.ar_invoices.find_one({"id": invoice_id, "deleted_at": None})
    if not invoice:
        return None
    if invoice.get("status") not in ("draft",):
        raise ValueError("Hanya invoice berstatus draft yang bisa diedit")
    if invoice.get("je_id"):
        raise ValueError("Invoice sudah diposting ke GL — batalkan/credit note, jangan diedit")

    allowed = ["customer_name", "customer_npwp", "customer_address", "channel",
               "invoice_date", "due_date", "lines", "notes", "outlet_id", *_BUYER_EXTRA]
    upd = {k: v for k, v in payload.items() if k in allowed}
    if upd.get("outlet_id") != invoice.get("outlet_id"):   # M-475; data lama bertoko tak dikenal tetap bisa diedit
        await require_ref("outlets", upd.get("outlet_id"), field="outlet_id")

    # Recompute line-derived amounts + totals when lines are edited — or when the date moves (PPN terms are dated, L-13)
    if "lines" in upd or upd.get("invoice_date"):
        from core.exceptions import ValidationError
        raw_lines = upd.get("lines") if "lines" in upd else _raw_lines(invoice.get("lines") or [])
        if not raw_lines:
            raise ValidationError("Minimal 1 line item diperlukan")
        inv_date = str(upd.get("invoice_date") or invoice.get("invoice_date") or _biz_today())
        lines, subtotal, tax_amount, ppn_terms = await _price_lines(raw_lines, inv_date)
        _assert_billable(lines, subtotal + tax_amount)
        upd["lines"] = lines
        upd.update(_totals(subtotal, tax_amount, read_cents(invoice, "paid_amount")))
        upd["ppn_terms"] = ppn_terms

    # Keep period in sync with invoice_date
    if upd.get("invoice_date"):
        upd["period"] = str(upd["invoice_date"])[:7]

    upd["updated_at"] = datetime.now(timezone.utc).isoformat()
    # P3/G12: tulis hanya selama masih draft tanpa jurnal — ubah ∥ terbitkan tidak mengubah invoice yang jurnalnya
    # sudah/sedang dibuat (dulu `{"id"}` saja: total invoice ≠ jurnal AR)
    # money-ok: nominal di `upd` dari _totals/_price_lines (dual)
    before = await db.ar_invoices.find_one_and_update(
        {"id": invoice_id, "status": ArStatus.DRAFT, "je_id": None, "deleted_at": None},
        {"$set": upd, "$inc": {"draft_version": 1}, "$addToSet": {"sod_user_ids": user_id}})
    if not before:
        from core.exceptions import ConflictError
        raise ConflictError("Draf ini baru saja dikirim orang lain. Muat ulang halaman")
    old, new = audit_diff(serialize(before), {**serialize(before), **upd})
    if new:
        await audit_log(user_id=user_id, entity_type="ar_invoice", entity_id=invoice_id, action="update", before=old, after=new)
    return await get_invoice(invoice_id)


async def send_invoice(invoice_id: str, *, user_id: str, user: Optional[dict] = None, version: Optional[int],
                       total_amount: Optional[float]) -> Optional[dict]:
    """Kirim draf dari layar Piutang, Pusat Persetujuan, atau agen AI/WhatsApp: `version` (`draft_version`) dan
    `total_amount` draf yang dilihat pengirimnya wajib disebut, dan ditolak 409 bila isinya sudah lain."""
    if version is None or total_amount is None:
        from core.exceptions import ValidationError
        raise ValidationError("Versi dan total draf yang Anda lihat tidak ikut terkirim. Muat ulang halaman lalu kirim lagi",
                              field="version")
    return await mark_sent(invoice_id, user_id=user_id, user=user, seen=(version, to_cents(total_amount, rounding=HALF_UP)))
