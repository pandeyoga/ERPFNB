"""Kas & Bank (audit 30 Nov F3a): rekening kas/bank/e-wallet bertautan akun GL, pemindahan dana, dan voucher
BKM/BKK/BBM/BBK bernomor dengan persetujuan berjenjang + jurnal otomatis.

- Rekening = koleksi `bank_accounts` (yang sudah dipakai pembayaran, payment run, penerimaan AR & rekonsiliasi bank),
  kini dengan `type` (bank | cash | petty_cash | ewallet), `gl_account_id` wajib, toko opsional. Saldo = saldo buku GL.
- Voucher: BKM/BKK (rekening kas/kas kecil) & BBM/BBK (bank/e-wallet), nomor `BKK-YYMM-0001` (K6).
  Nominal > ambang (`VOUCHER_APPROVAL_THRESHOLD`, bawaan Rp 5 jt) hanya bisa disetujui pemegang
  `finance.voucher.approve_high` (Finance Manager); di bawahnya `finance.voucher.approve`. Masuk Pusat Persetujuan.
- Pemindahan dana (TRF-): Dr rekening tujuan, Dr biaya transfer, Cr rekening asal — aturan persetujuan sama.
- Voucher dari reimburse yang disetujui (Pengajuan Saya) → saat diposting reimburse menjadi `paid`.
- Batal (void) dokumen terposting = jurnal pembalik, tidak menghapus.
- Konkurensi (audit data 2026-12-12 L-27 / R4-01 / R4-09, P0-7): semua transisi status lewat `core/claims`
  (`draft|submitted → posting → posted`, `posted → voiding → void`); hanya pemenang klaim yang memosting jurnal /
  membalik jurnal / menandai reimburse `paid`. Batal ∥ setujui tidak lagi menghasilkan `void` + jurnal tanpa pembalik.
  Satu reimburse = satu voucher hidup (index unik parsial `cv_source_live_unique` di `core/db.py` + klaim
  `approved → paid` pada reimburse).
- Idempotensi (P0-15 / L-09): `create_voucher` (termasuk `post_now`) menghormati `Idempotency-Key` /
  `idempotency_key` / `client_request_id` (`core/idempotency.py`) — retry/klik ganda = satu voucher, satu jurnal.
- SoD (P2-5 / L-42, A1-15): pembuat voucher/pemindahan dana tidak boleh menyetujuinya, termasuk `post_now` — kecuali
  izin eksplisit `finance.sod.override` (tercatat di audit log). Helper bersama `approval_service.enforce_sod`.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Iterable, Optional

from pymongo.errors import DuplicateKeyError

from core import idempotency
from core.audit import log as audit_log
from core.claims import claim_transition, claimed, short_lock
from core.clock import today_str
from core.db import get_db, serialize
from utils.mongo_regex import prefix_match
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import HALF_UP, cents_to_float, dual, read_cents, to_cents
from core.status_labels import moved_on
from services._finance import cash_balances
from services._money.spec import mark as money_mark
from services.master_refs import account_gl_slot, bank_gl_account
from utils.rupiah import rp
from utils.number_series import next_doc_no
from core.clock import now_iso as _now

ACCOUNT_TYPES = {"bank": "Bank", "cash": "Kas", "petty_cash": "Kas kecil", "ewallet": "E-wallet"}
_CASH_TYPES = ("cash", "petty_cash")
DEFAULT_THRESHOLD = 5_000_000
APPROVE = "finance.voucher.approve"
APPROVE_HIGH = "finance.voucher.approve_high"


def _perms(user: dict) -> set:
    return set(user.get("permissions") or [])


def _has(user: dict, perm: str) -> bool:
    p = _perms(user)
    return "*" in p or perm in p


async def approval_threshold() -> float:
    from services._system_settings.crud import get_value
    raw = await get_value("VOUCHER_APPROVAL_THRESHOLD")
    try:
        return float(raw) if raw not in (None, "") else float(DEFAULT_THRESHOLD)
    except (TypeError, ValueError):
        return float(DEFAULT_THRESHOLD)


def _needs_high(amount: float, threshold: float) -> bool:
    return to_cents(amount, rounding=HALF_UP) > to_cents(threshold, rounding=HALF_UP)


async def required_perm(amount: float) -> str:
    """Izin penyetuju menurut nominal vs ambang (setelan rupiah) — dibandingkan dalam sen (ADR-0012)."""
    return APPROVE_HIGH if _needs_high(amount, await approval_threshold()) else APPROVE


def approval_denied(perms, amount: float, threshold: float) -> Optional[str]:
    """Alasan pemegang `perms` tidak boleh menyetujui nominal ini (None = boleh).
    Dipakai eksekusi (`_assert_can_approve`) dan antrean/panel (`_approval/authority.decide`)."""
    if "*" in perms or APPROVE_HIGH in perms:
        return None
    if _needs_high(amount, threshold):
        return f"Nominal di atas Rp {threshold:,.0f} perlu persetujuan Finance Manager".replace(",", ".")
    return None if APPROVE in perms else "Tidak punya izin menyetujui voucher kas/bank"


async def _assert_can_approve(user: dict, amount: float) -> None:
    msg = approval_denied(_perms(user), amount, await approval_threshold())
    if msg:
        raise ForbiddenError(msg, code="VOUCHER_APPROVAL_REQUIRED")


async def _sod(entity_type: str, doc: dict, user: dict, *, action: str = "approve", log: bool = False) -> bool:
    """SoD P2-5: pembuat ≠ penyetuju (403) → True bila pengecualian dipakai; dicatat lewat `_sod_log` sesudah posting."""
    from services.approval_service import enforce_sod
    return await enforce_sod(entity_type, doc, user, action=action, log=log)


async def _sod_log(entity_type: str, doc: dict, user: dict, *, action: str) -> None:
    """Pembuat menyetujui/memposting sendiri (hanya lolos dengan `finance.sod.override`) → catat pemakaian pengecualian
    SoD sesudah posting berhasil."""
    from services.approval_service import log_sod_override
    await log_sod_override(entity_type, doc, user, action=action)


# ---------------- rekening ----------------

async def _coa(coa_id: str, *, field: str = "gl_account_id") -> dict:
    c = await get_db().chart_of_accounts.find_one({"id": coa_id, "deleted_at": None}) if coa_id else None
    if not c:
        raise ValidationError("Akun GL tidak ditemukan", field=field)
    if c.get("is_postable") is False or c.get("active") is False:
        raise ValidationError(f"Akun {c.get('code')} adalah akun header/nonaktif", field=field)
    return c


async def gl_balances(coa_ids: list[str]) -> dict[str, float]:
    """Saldo buku (Dr − Cr) per akun dari jurnal terposting."""
    return {k: cents_to_float(v or 0) for k, v in (await _gl_totals(coa_ids)).items()}


async def _gl_totals(coa_ids: list[str]) -> dict[str, Optional[int]]:
    """{akun: saldo buku dalam sen}; None = akun itu belum punya jurnal."""
    if not coa_ids:
        return {}
    out: dict[str, Optional[int]] = dict.fromkeys(coa_ids)   # integer sen (ADR-0012)
    async for je in get_db().journal_entries.find(
            {"status": "posted", "deleted_at": None, "lines.coa_id": {"$in": coa_ids}}, {"_id": 0, "lines": 1}):
        for ln in je.get("lines") or []:
            if ln.get("coa_id") in out:
                out[ln["coa_id"]] = (out[ln["coa_id"]] or 0) + read_cents(ln, "dr") - read_cents(ln, "cr")
    return out


async def _compare_with_bank(rows: list[dict]) -> None:
    """M-005: total layar Rekening = saldo resmi. Tambah saldo menurut bank per rekening (`bank_compare`; `bank` = nama
    banknya) dan baris akun kas/bank di pembukuan yang belum didaftarkan sebagai rekening (`unregistered`)."""
    from services import cash_position_service
    book = await cash_balances.cash_rows()
    banks = await cash_balances.bank_comparison(book, await cash_position_service.list_accounts())
    own = {b["bank_account_id"]: banks.get(b["key"]) for b in book if b["bank_account_id"] and not b["split"]}
    for r in rows:
        r["bank_compare"] = own.get(r["id"])
    loose: dict[str, dict] = {}
    for b in book:
        if b["bank_account_id"]:
            continue
        row = loose.setdefault(b["coa_id"], {
            "id": f"gl-{b['coa_id']}", "code": b["gl_code"], "name": b["gl_name"], "type": b["type"],
            "type_label": ACCOUNT_TYPES.get(b["type"], b["type"]), "gl_account_id": b["coa_id"], "gl_account_code": b["gl_code"],
            "gl_account_name": b["gl_name"], "balance_sen": 0, "has_journal": True, "active": True, "unregistered": True})
        row["balance_sen"] += b["balance_sen"]
    for row in loose.values():
        row["balance"] = cents_to_float(row.pop("balance_sen"))
        rows.append(row)


async def list_accounts(*, include_inactive: bool = False, outlet_ids: Optional[list[str]] = None,
                        compare_bank: bool = False) -> list[dict]:
    """`compare_bank` = layar Rekening (tingkat Group): + saldo menurut bank & akun yang belum terdaftar.
    `outlet_ids` = lingkup toko pemanggil (None = Group). P1-16: rekening pusat (tanpa toko) & rekening toko lain
    tidak terlihat oleh akun berlingkup toko (saldo GL rekening = data tingkat Group)."""
    db = get_db()
    q: dict = {"deleted_at": None}
    if not include_inactive:
        q["active"] = {"$ne": False}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    rows = [serialize(r) for r in await db.bank_accounts.find(q, {"_id": 0}).sort("code", 1).to_list(500)]
    gl_ids = [r["gl_account_id"] for r in rows if r.get("gl_account_id")]
    bal = await _gl_totals(gl_ids)
    promised = await _promised(gl_ids)
    coas = {c["id"]: c async for c in db.chart_of_accounts.find({"id": {"$in": gl_ids}}, {"_id": 0, "id": 1, "code": 1, "name": 1})}
    outlets = {o["id"]: o.get("name") async for o in db.outlets.find({}, {"_id": 0, "id": 1, "name": 1})}
    for r in rows:
        r["type"] = r.get("type") or "bank"
        r["type_label"] = ACCOUNT_TYPES.get(r["type"], r["type"])
        c = coas.get(r.get("gl_account_id")) or {}
        r["gl_account_code"], r["gl_account_name"] = c.get("code"), c.get("name")
        r["balance"] = cents_to_float(bal.get(r["gl_account_id"]) or 0) if r.get("gl_account_id") else None
        r["has_journal"] = bal.get(r.get("gl_account_id")) is not None
        # M-019: Payment disetujui yang belum dibayar dari rekening ini (formulir voucher & pemindahan memberi peringatan)
        r["committed"] = cents_to_float(sum(p["sen"] for p in promised.get(r.get("gl_account_id"), [])))
        r["outlet_name"] = outlets.get(r.get("outlet_id"))
    if compare_bank and outlet_ids is None:
        await _compare_with_bank(rows)
    return rows


async def _account(account_id: str, *, field: str = "account_id") -> dict:
    a = await get_db().bank_accounts.find_one({"id": account_id, "deleted_at": None}) if account_id else None
    if not a:
        raise ValidationError("Rekening tidak ditemukan", field=field)
    if a.get("active") is False:
        raise ValidationError(f"Rekening {a.get('name')} nonaktif", field=field)
    bank_gl_account(a, field=field)
    return a


# ---------------- saldo cukup? (M-019, keputusan pemilik 2026-12-25) ----------------
# Uang keluar melebihi saldo buku tetap boleh, tetapi hanya dengan alasan tertulis. Pakai `funds_guard` untuk cek + tulis;
# `require_funds` untuk cek saja. Saldo tersedia = saldo buku akun GL rekening − Payment lain yang disetujui & belum dibayar
# (janji). Saat Payment yang sudah disetujui DIBAYAR (`promises=False`), yang dilihat hanya saldo nyatanya: uangnya ada,
# jadi tidak perlu alasan.

LOW_FUNDS = "INSUFFICIENT_FUNDS"


async def account_of_gl(gl_account_id: Optional[str], *, outlet_id: Optional[str] = None) -> Optional[str]:
    """Rekening yang memakai akun GL ini (milik toko itu lebih dulu), untuk alur yang hanya tahu akunnya. Tidak ada → None."""
    rows = await get_db().bank_accounts.find({"gl_account_id": gl_account_id, "deleted_at": None},
                                             {"_id": 0, "id": 1, "outlet_id": 1}).to_list(None) if gl_account_id else []
    rows.sort(key=lambda a: a.get("outlet_id") != outlet_id)
    return rows[0]["id"] if rows else None


async def _promised(gl_ids: Iterable[str]) -> dict[str, list[dict]]:
    """{akun GL: [{id, sen}]} Payment disetujui yang belum dibayar, dari semua rekening yang memakai akun itu."""
    from services.payment_service import approved_unpaid
    gls = [g for g in set(gl_ids) if g]
    gl_of = {a["id"]: a["gl_account_id"] async for a in get_db().bank_accounts.find(
        {"gl_account_id": {"$in": gls}}, {"_id": 0, "id": 1, "gl_account_id": 1})} if gls else {}
    out: dict[str, list[dict]] = {}
    for p in await approved_unpaid(list(gl_of)):
        out.setdefault(gl_of[p["bank_account_id"]], []).append(p)
    return out


async def funds_statuses(items: list[Optional[dict]], *, user: dict) -> list[Optional[dict]]:
    """Per item `{account_id, amount (rupiah), exclude_payments, promises}`: keadaan saldo bila uangnya keluar; None = rekening belum
    dipilih/tanpa akun GL. `message` = kalimat untuk layar bila kurang (tepat sama dengan saldo = cukup); angka saldonya
    tidak ditampilkan ke akun berlingkup toko untuk rekening di luar lingkupnya (P1-16)."""
    from core.security import outlet_in_scope
    items = [i or {} for i in items]
    ids = {i["account_id"] for i in items if i.get("account_id")}
    accs = {a["id"]: a async for a in get_db().bank_accounts.find(
        {"id": {"$in": list(ids)}, "deleted_at": None, "gl_account_id": {"$nin": [None, ""]}},
        {"_id": 0, "id": 1, "name": 1, "gl_account_id": 1, "outlet_id": 1})} if ids else {}
    gls = list({a["gl_account_id"] for a in accs.values()})
    book, promised = await _gl_totals(gls), await _promised(gls)
    out: list[Optional[dict]] = []
    for i in items:
        acc = accs.get(i.get("account_id"))
        if not acc:
            out.append(None)
            continue
        gl, skip = acc["gl_account_id"], set(i.get("exclude_payments") or ())
        balance, amount = book.get(gl) or 0, to_cents(i.get("amount") or 0, rounding=HALF_UP)
        committed = sum(p["sen"] for p in promised.get(gl, []) if p["id"] not in skip) if i.get("promises", True) else 0
        short = max(amount - (balance - committed), 0)
        if not outlet_in_scope(user, acc.get("outlet_id")):
            out.append({"account_id": acc["id"], "account_name": acc["name"], "short": bool(short), "message":
                        f"Saldo buku {acc['name']} tidak cukup untuk dokumen ini." if short else None})
            continue
        b, c, a, s = (cents_to_float(x) for x in (balance, committed, amount, short))
        text = f"Saldo buku {acc['name']} {rp(b)}" if book.get(gl) is not None \
            else f"{acc['name']} belum punya saldo di pembukuan (dihitung {rp(0)})"
        if c:
            text += f", dikurangi Payment lain yang sudah disetujui dan belum dibayar {rp(c)}"
        out.append({"account_id": acc["id"], "account_name": acc["name"], "balance": b, "committed": c, "amount": a,
                    "shortfall": s, "short": bool(short), "message": f"{text}. Dokumen ini mengeluarkan {rp(a)}, jadi saldo kurang {rp(s)}."
                    if short else None})
    return out


async def funds_status(account_id: Optional[str], amount: float, *, user: dict,
                       exclude_payments: Iterable[str] = (), promises: bool = True) -> Optional[dict]:
    return (await funds_statuses([{"account_id": account_id, "amount": amount, "exclude_payments": exclude_payments,
                                   "promises": promises}], user=user))[0]


async def require_funds(account_id: Optional[str], amount: float, *, user: dict, reason: Optional[str] = None,
                        action: str = "bayar", exclude_payments: Iterable[str] = (), promises: bool = True) -> Optional[dict]:
    """Cukup → None. Kurang + alasan → catatan untuk disimpan di dokumen (`low_funds_fields`). Kurang tanpa alasan, atau
    lewat WhatsApp/Asisten AI (alasannya bukan tulisan penyetuju) → 409 `INSUFFICIENT_FUNDS`.

    `amount` = rupiah yang benar-benar keluar dari rekening (Payment ber-PPh: sesudah dipotong)."""
    st = await funds_status(account_id, amount, user=user, exclude_payments=exclude_payments, promises=promises)
    if not st or not st["short"]:
        return None
    if user.get("via"):
        raise ConflictError(f"{st['message']} Lewat WhatsApp atau Asisten AI alasannya tidak bisa ditulis. Buka dokumennya "
                            "di aplikasi untuk melanjutkan.", code=LOW_FUNDS)
    text = (reason or "").strip()
    if not text:
        raise ConflictError(f"{st['message']} Tulis alasan bila tetap dilanjutkan.", code=LOW_FUNDS,
                            field="low_funds_reason")
    return {"reason": text[:500], "action": action, "detail": st["message"], "account_id": st["account_id"],
            "by": user["id"], "by_name": user.get("full_name") or user.get("name") or user.get("email"), "at": _now()}


def low_funds_fields(doc: dict, note: Optional[dict]) -> dict:
    """`$set` untuk dokumennya: alasan melanjutkan walau saldo kurang (satu entri per keputusan)."""
    return {"low_funds_notes": [*(doc.get("low_funds_notes") or []), note]} if note else {}


@asynccontextmanager
async def funds_guard(account_id: Optional[str], amount: float, *, user: dict, entity: tuple[str, str],
                      reason: Optional[str] = None, action: str = "bayar",
                      exclude_payments: Iterable[str] = (), promises: bool = True) -> AsyncIterator[Optional[dict]]:
    """`require_funds` + kunci per akun GL selama blok: dua uang keluar bersamaan tidak sama-sama melihat saldo lama.
    Sesudah blok berhasil, alasannya masuk audit log `entity` = (jenis, id)."""
    acc: Any = await get_db().bank_accounts.find_one({"id": account_id}, {"_id": 0, "gl_account_id": 1}) if account_id else None
    if not (acc or {}).get("gl_account_id"):
        yield None
        return
    async with short_lock(f"funds:{acc['gl_account_id']}", ttl=120,
                          message="Rekening ini sedang dipakai transaksi lain. Coba lagi sebentar"):
        note = await require_funds(account_id, amount, user=user, reason=reason, action=action,
                                   exclude_payments=exclude_payments, promises=promises)
        yield note
    if note:
        await audit_log(user_id=user["id"], entity_type=entity[0], entity_id=entity[1], action="low_funds_override",
                        reason=note["reason"], after={"action": action, "detail": note["detail"]})


async def save_account(payload: dict, *, user: dict, account_id: Optional[str] = None) -> dict:
    db = get_db()
    existing = None
    if account_id:
        existing = await db.bank_accounts.find_one({"id": account_id, "deleted_at": None})
        if not existing:
            raise NotFoundError("Rekening")
    data = {**(existing or {}), **{k: v for k, v in payload.items() if k in (
        "code", "name", "type", "bank", "account_number", "account_holder", "currency", "gl_account_id",
        "outlet_id", "active", "notes")}}
    for f, label in (("code", "Kode"), ("name", "Nama"), ("gl_account_id", "Akun GL")):
        if not str(data.get(f) or "").strip():
            raise ValidationError(f"{label} wajib diisi", field=f)
    data["type"] = data.get("type") or "bank"
    if data["type"] not in ACCOUNT_TYPES:
        raise ValidationError(f"Tipe rekening: {', '.join(ACCOUNT_TYPES)}", field="type")
    if data["type"] in ("bank", "ewallet") and not str(data.get("account_number") or "").strip():
        raise ValidationError("No. rekening wajib untuk bank/e-wallet", field="account_number")
    coa = await _coa(data["gl_account_id"])
    if coa.get("type") not in (None, "asset"):
        raise ValidationError(f"Akun GL rekening harus akun aset (kas/bank), bukan {coa.get('type')}", field="gl_account_id")
    dup = await db.bank_accounts.find_one({"code": data["code"], "deleted_at": None, "id": {"$ne": account_id}})
    if dup:
        raise ConflictError(f"Kode rekening {data['code']} sudah dipakai")
    if data.get("outlet_id") and not await db.outlets.find_one({"id": data["outlet_id"]}, {"_id": 1}):
        raise ValidationError("Toko tidak dikenal", field="outlet_id")
    data.update({"currency": data.get("currency") or "IDR", "active": data.get("active", True) is not False,
                 "updated_at": _now(), "updated_by": user["id"]})
    async with account_gl_slot(data, existing):
        if existing:
            data.pop("_id", None)
            await db.bank_accounts.update_one({"id": account_id}, {"$set": data})
        else:
            data.update({"id": str(uuid.uuid4()), "created_at": _now(), "created_by": user["id"], "deleted_at": None})
            await db.bank_accounts.insert_one(data)
    await audit_log(user_id=user["id"], entity_type="bank_account", entity_id=data["id"],
                    action="update" if existing else "create")
    return serialize(await db.bank_accounts.find_one({"id": data["id"]}, {"_id": 0}))


# ---------------- voucher BKM/BKK/BBM/BBK ----------------

def voucher_kind(account_type: str, direction: str) -> str:
    base = "BK" if account_type in _CASH_TYPES else "BB"
    return base + ("M" if direction == "in" else "K")


KIND_LABEL = {"BKM": "Bukti Kas Masuk", "BKK": "Bukti Kas Keluar", "BBM": "Bukti Bank Masuk", "BBK": "Bukti Bank Keluar"}


async def _clean_lines(lines: list[dict]) -> tuple[list[dict], int]:
    """Baris voucher + total dalam integer sen (ADR-0012 F3): Σ sen tepat, cermin rupiah turunan `money.dual`."""
    if not lines:
        raise ValidationError("Minimal satu baris akun", field="lines")
    out, total = [], 0
    for i, ln in enumerate(lines):
        amt = to_cents(ln.get("amount") or 0, rounding=HALF_UP)
        if amt <= 0:
            raise ValidationError(f"Baris {i + 1}: nominal harus > 0", field="lines")
        c = await _coa(ln.get("coa_id"), field="lines")
        out.append({"coa_id": c["id"], "coa_code": c.get("code"), "coa_name": c.get("name"), **dual("amount", amt),
                    "memo": (ln.get("memo") or "").strip()[:200] or None, "outlet_id": ln.get("outlet_id") or None})
        total += amt
    return out, total


async def create_voucher(payload: dict, *, user: dict) -> dict:
    """Buat voucher. `submit=True` (bawaan) langsung masuk persetujuan; `post_now=True` memposting langsung bila
    pembuat berhak menyetujui nominal itu.

    Idempoten per kunci klien (audit P0-15 / L-09): POST identik dengan `Idempotency-Key`/`idempotency_key`/
    `client_request_id` yang sama → voucher pertama dikembalikan (`idempotent_replay: true`), tanpa jurnal kedua."""
    return await idempotency.run_once("cash_voucher.create", idempotency.key_from(payload), user_id=user["id"],
                                      payload=payload, run=lambda: _create_voucher(payload, user=user),
                                      load=get_voucher)


async def _create_voucher(payload: dict, *, user: dict) -> dict:
    db = get_db()
    direction = payload.get("direction")
    if direction not in ("in", "out"):
        raise ValidationError("direction harus 'in' (masuk) atau 'out' (keluar)", field="direction")
    acc = await _account(payload.get("account_id"))
    lines, total_c = await _clean_lines(payload.get("lines") or [])
    total = cents_to_float(total_c)
    from services._journal._common import normalize_entry_date
    date = normalize_entry_date(payload.get("date") or today_str())
    source, home = payload.get("source") or {}, None
    if source.get("type") == "reimbursement":
        rb = await db.reimbursements.find_one({"id": source.get("id"), "deleted_at": None})
        if not rb or rb.get("status") != "approved":
            raise ValidationError("Reimburse harus berstatus disetujui (approved) sebelum dibayar", field="source")
        if direction != "out":
            raise ValidationError("Pembayaran reimburse adalah voucher keluar", field="direction")
        if await db.cash_vouchers.find_one({"source.id": rb["id"], "status": {"$nin": ["void", "rejected"]},
                                            "deleted_at": None}):
            raise ConflictError(f"Reimburse {rb.get('doc_no')} sudah punya voucher pembayaran")
        if total_c != read_cents(rb, "amount"):    # tepat ke sen (dulu toleransi Rp 0,5)
            raise ValidationError("Total voucher harus sama dengan nominal reimburse", field="lines")
        home = rb.get("outlet_id")
    # M-018: `outlet_id: null` = "Pusat" dipilih sadar; tidak dikirim (klien lama) = toko karyawan reimburse / toko rekening
    from services.master_refs import require_ref
    outlet_id = payload["outlet_id"] if "outlet_id" in payload else home or acc.get("outlet_id")
    await require_ref("outlets", payload.get("outlet_id"), field="outlet_id")
    if payload.get("post_now"):
        await _assert_can_approve(user, total)   # sebelum insert: tanpa hak → tidak meninggalkan draft yatim
        await _sod("cash_voucher", {"created_by": user["id"]}, user, action="post_now")
        if direction == "out":
            await require_funds(acc["id"], total, user=user, reason=payload.get("low_funds_reason"))
    kind = voucher_kind(acc.get("type") or "bank", direction)
    doc = {
        "id": str(uuid.uuid4()), "doc_no": await next_doc_no(kind), "kind": kind, "direction": direction,
        "account_id": acc["id"], "account_name": acc.get("name"), "account_type": acc.get("type") or "bank",
        "gl_account_id": acc["gl_account_id"], "date": date,
        "counterparty": (payload.get("counterparty") or "").strip() or None,
        "description": (payload.get("description") or "").strip() or None,
        "lines": lines, **dual("total", total_c), "outlet_id": outlet_id,
        "attachment_ids": [a for a in (payload.get("attachment_ids") or []) if isinstance(a, str)][:10],
        "source": {"type": source.get("type"), "id": source.get("id")} if source.get("type") else None,
        "status": "draft", "required_perms": [await required_perm(total)],
        "created_by": user["id"], "created_by_name": user.get("full_name") or user.get("name") or user.get("email"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None, **money_mark("cash_vouchers"),
    }
    try:
        await db.cash_vouchers.insert_one(doc)
    except DuplicateKeyError:   # cv_source_live_unique: voucher lain untuk reimburse ini masuk lebih dulu (R4-01)
        raise ConflictError("Reimburse ini sudah punya voucher pembayaran (dibuat bersamaan) — muat ulang daftar")
    await audit_log(user_id=user["id"], entity_type="cash_voucher", entity_id=doc["id"], action="create",
                    after={"doc_no": doc["doc_no"], "total": total})
    if payload.get("post_now"):
        try:
            out = await _post_voucher(doc["id"], user=user, from_status="draft",
                                      low_funds_reason=payload.get("low_funds_reason"))
            await _sod_log("cash_voucher", doc, user, action="post_now")
            return out
        except BaseException:
            # Semua-atau-tidak: draft yang gagal diposting tidak dibiarkan (bisa disetujui lagi = bayar ganda saat retry)
            await db.cash_vouchers.update_one({"id": doc["id"], "status": "draft"},
                                              {"$set": {"deleted_at": _now(), "deleted_reason": "post_now gagal"}})
            raise
    if payload.get("submit", True):
        return await submit_voucher(doc["id"], user=user)
    return serialize(doc)


async def _get(col: str, doc_id: str, label: str) -> dict:
    d = await get_db()[col].find_one({"id": doc_id, "deleted_at": None})
    if not d:
        raise NotFoundError(label)
    return d


async def submit_voucher(vid: str, *, user: dict) -> dict:
    v = await _get("cash_vouchers", vid, "Voucher")
    if v["status"] != "draft":
        raise ValidationError(moved_on("Voucher ini", v["status"], "tidak bisa diajukan lagi"))
    return serialize(await claim_transition("cash_vouchers", vid, "draft", "submitted",
                                            set_fields={"submitted_at": _now()}))


_BUSY = "Voucher sedang/sudah diproses pengguna lain (setujui/batal bersamaan) — muat ulang halaman"


async def _post_voucher(vid: str, *, user: dict, from_status=("submitted", "draft"),
                        note: Optional[str] = None, low_funds_reason: Optional[str] = None) -> dict:
    """Klaim `from_status → posting`, posting jurnal (+ reimburse `approved → paid`), lalu `posted`.

    Hanya pemenang klaim yang memosting (L-27 / R4-09). Jurnal gagal → reimburse & status dikembalikan."""
    db = get_db()
    done: dict = {"approved_by": user["id"], "approved_at": _now(), **({"approval_note": note} if note else {})}
    cur = await _get("cash_vouchers", vid, "Voucher")
    async with funds_guard(cur["account_id"] if cur["direction"] == "out" else None, cur["total"], user=user,
                           entity=("cash_voucher", vid), reason=low_funds_reason) as low:          # M-019
        async with claimed("cash_vouchers", vid, from_status, "posting", "posted", done_fields=done, message=_BUSY) as v:
            je = await _post_voucher_effects(db, v, user=user)
            done.update({"journal_entry_id": je.get("id"), "journal_doc_no": je.get("doc_no"), "approved_at": _now(),
                         **low_funds_fields(v, low)})
    await cash_balances.refresh_screens()
    await audit_log(user_id=user["id"], entity_type="cash_voucher", entity_id=vid, action="post",
                    after={"journal": done.get("journal_doc_no")})
    return serialize(await db.cash_vouchers.find_one({"id": vid}, {"_id": 0}))


async def _post_voucher_effects(db, v: dict, *, user: dict) -> dict:
    rb_id = (v.get("source") or {}).get("id") if (v.get("source") or {}).get("type") == "reimbursement" else None
    if rb_id:   # klaim reimburse dulu: approved → paid (tepat satu voucher yang membayarnya)
        res = await db.reimbursements.update_one(
            {"id": rb_id, "status": "approved", "deleted_at": None},
            {"$set": {"status": "paid", "paid_at": _now(), "voucher_id": v["id"], "voucher_doc_no": v["doc_no"],
                      "updated_at": _now()}})
        if not res.modified_count:
            raise ConflictError("Reimburse sudah dibayar / bukan berstatus disetujui — muat ulang halaman")
    try:
        return await _post_voucher_journal(v, user=user)
    except BaseException:
        if rb_id:
            await db.reimbursements.update_one({"id": rb_id, "status": "paid", "voucher_id": v["id"]}, {"$set": {
                "status": "approved", "paid_at": None, "voucher_id": None, "voucher_doc_no": None,
                "updated_at": _now()}})
        raise


async def _post_voucher_journal(v: dict, *, user: dict) -> dict:
    from services._journal._common import _post_journal
    acc_line = {"coa_id": v["gl_account_id"], "memo": f"{v['doc_no']} {v.get('counterparty') or ''}".strip()}
    lines = []
    for ln in v["lines"]:
        side = {"cr": ln["amount"]} if v["direction"] == "in" else {"dr": ln["amount"]}
        lines.append({"coa_id": ln["coa_id"], "memo": ln.get("memo") or v.get("description"),
                      "dim_outlet": ln.get("outlet_id") or v.get("outlet_id"), **side})
    lines.append({**acc_line, **({"dr": v["total"]} if v["direction"] == "in" else {"cr": v["total"]}),
                  "dim_outlet": v.get("outlet_id")})
    return await _post_journal(entry_date=v["date"], description=f"{KIND_LABEL[v['kind']]} {v['doc_no']} — "
                               f"{v.get('description') or v.get('counterparty') or ''}".rstrip(" —"),
                               source_type="cash_voucher", source_id=v["id"], lines=lines, user_id=user["id"],
                               dim_outlet=v.get("outlet_id"))


async def approve_voucher(vid: str, *, user: dict, note: Optional[str] = None,
                          low_funds_reason: Optional[str] = None) -> dict:
    v = await _get("cash_vouchers", vid, "Voucher")
    if v["status"] in ("posting", "posted", "voiding", "void", "rejected"):
        raise ConflictError(moved_on("Voucher ini", v["status"], "tidak bisa disetujui"))
    if v["status"] not in ("submitted", "draft"):
        raise ValidationError(moved_on("Voucher ini", v["status"], "tidak bisa disetujui"))
    await _assert_can_approve(user, v["total"])
    override = await _sod("cash_voucher", v, user)   # P2-5: pembuat ≠ penyetuju
    out = await _post_voucher(vid, user=user, note=note, low_funds_reason=low_funds_reason)
    if override:
        await _sod_log("cash_voucher", v, user, action="approve")
    return out


async def reject_voucher(vid: str, *, user: dict, reason: Optional[str]) -> dict:
    db = get_db()
    v = await _get("cash_vouchers", vid, "Voucher")
    if v["status"] != "submitted":
        raise ValidationError(moved_on("Voucher ini", v["status"], "tidak bisa ditolak"))
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    await _assert_can_approve(user, v["total"])
    await claim_transition("cash_vouchers", vid, "submitted", "rejected", message=_BUSY,
                           set_fields={"rejected_by": user["id"], "rejection_reason": reason.strip()})
    return serialize(await db.cash_vouchers.find_one({"id": vid}, {"_id": 0}))


async def _reverse(je_id: Optional[str], *, user: dict, reason: str) -> Optional[str]:
    if not je_id:
        return None
    from services._finance.journals import reverse_journal
    rev = await reverse_journal(je_id, user=user, reason=reason, allow_sources=("cash_voucher", "fund_transfer"))
    return rev.get("id")


async def void_voucher(vid: str, *, user: dict, reason: Optional[str]) -> dict:
    """Batal voucher. Terposting → klaim `posted → voiding → void` + jurnal pembalik (hanya pemenang); belum
    terposting → transisi atomik `draft|submitted → void`. Batal ∥ setujui: satu menang, lainnya 409 (R4-09)."""
    db = get_db()
    v = await _get("cash_vouchers", vid, "Voucher")
    if v["status"] in ("void", "rejected"):
        raise ValidationError(moved_on("Voucher ini", v["status"], "tidak bisa dibatalkan"))
    if not (reason or "").strip():
        raise ValidationError("Alasan pembatalan wajib diisi", field="reason")
    fields = {"void_reason": reason.strip(), "voided_by": user["id"]}
    if v["status"] in ("posted", "posting", "voiding"):
        await _assert_can_approve(user, v["total"])
        done: dict = dict(fields)
        async with claimed("cash_vouchers", vid, "posted", "voiding", "void", done_fields=done, message=_BUSY) as cur:
            done["reversal_je_id"] = await _reverse(cur.get("journal_entry_id"), user=user,
                                                    reason=f"Batal {cur['doc_no']}: {reason}")
            if (cur.get("source") or {}).get("type") == "reimbursement":
                await db.reimbursements.update_one({"id": cur["source"]["id"], "voucher_id": vid}, {"$set": {
                    "status": "approved", "paid_at": None, "voucher_id": None, "voucher_doc_no": None,
                    "updated_at": _now()}})
    else:
        if v["created_by"] != user["id"]:
            await _assert_can_approve(user, v["total"])
        await claim_transition("cash_vouchers", vid, ("draft", "submitted"), "void", message=_BUSY,
                               set_fields={**fields, "reversal_je_id": None})
    return serialize(await db.cash_vouchers.find_one({"id": vid}, {"_id": 0}))


async def list_vouchers(*, status: Optional[str] = None, kind: Optional[str] = None, account_id: Optional[str] = None,
                        period: Optional[str] = None, limit: int = 300,
                        outlet_ids: Optional[list[str]] = None) -> list[dict]:
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:  # S-09: lingkup toko pemanggil (None = Group)
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if status:
        q["status"] = {"$in": status.split(",")}
    if kind:
        q["kind"] = {"$in": kind.split(",")}
    if account_id:
        q["account_id"] = account_id
    if period:
        q["date"] = prefix_match(period[:7])  # S-22
    rows = await get_db().cash_vouchers.find(q, {"_id": 0}).sort([("date", -1), ("doc_no", -1)]).to_list(limit)
    return [serialize(r) for r in rows]


async def get_voucher(vid: str) -> dict:
    return serialize(await _get("cash_vouchers", vid, "Voucher"))


# ---------------- pemindahan dana ----------------

def transfer_out(t: dict) -> float:
    """Rupiah yang keluar dari rekening asal: nominal + biaya transfer."""
    return cents_to_float(read_cents(t, "amount") + read_cents(t, "fee"))


async def create_transfer(payload: dict, *, user: dict) -> dict:
    db = get_db()
    src = await _account(payload.get("from_account_id"), field="from_account_id")
    dst = await _account(payload.get("to_account_id"), field="to_account_id")
    if src["id"] == dst["id"]:
        raise ValidationError("Rekening asal dan tujuan harus berbeda", field="to_account_id")
    amount_c = to_cents(payload.get("amount") or 0, rounding=HALF_UP)
    fee_c = to_cents(payload.get("fee") or 0, rounding=HALF_UP)
    amount = cents_to_float(amount_c)
    if amount_c <= 0:
        raise ValidationError("Nominal harus > 0", field="amount")
    if fee_c < 0:
        raise ValidationError("Biaya transfer tidak boleh negatif", field="fee")
    from services._journal._common import normalize_entry_date
    from services.master_refs import require_ref
    date = normalize_entry_date(payload.get("date") or today_str())
    await require_ref("outlets", payload.get("outlet_id"), field="outlet_id")
    doc = {
        "id": str(uuid.uuid4()), "doc_no": None, "date": date,
        "outlet_id": payload.get("outlet_id") or None,
        "from_account_id": src["id"], "from_account_name": src.get("name"), "from_gl_account_id": src["gl_account_id"],
        "to_account_id": dst["id"], "to_account_name": dst.get("name"), "to_gl_account_id": dst["gl_account_id"],
        **dual("amount", amount_c), **dual("fee", fee_c),
        "description": (payload.get("description") or "").strip() or None,
        "reference": (payload.get("reference") or "").strip() or None,
        "status": "submitted", "required_perms": [await required_perm(amount)], "submitted_at": _now(),
        "created_by": user["id"], "created_by_name": user.get("full_name") or user.get("name") or user.get("email"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None, **money_mark("fund_transfers"),
    }
    if payload.get("post_now"):   # sebelum insert: tanpa hak/SoD → tidak meninggalkan pemindahan yatim
        await _assert_can_approve(user, amount)
        await _sod("fund_transfer", doc, user, action="post_now")
        await require_funds(src["id"], transfer_out(doc), user=user, reason=payload.get("low_funds_reason"))
    doc["doc_no"] = await next_doc_no("TRF")      # paling akhir: yang ditahan di atas tidak memakan nomor
    await db.fund_transfers.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="fund_transfer", entity_id=doc["id"], action="create",
                    after={"doc_no": doc["doc_no"], "amount": amount})
    if payload.get("post_now"):
        out = await _post_transfer(doc["id"], user=user, low_funds_reason=payload.get("low_funds_reason"))
        await _sod_log("fund_transfer", doc, user, action="post_now")
        return out
    return serialize(doc)


_TRF_BUSY = "Pemindahan dana sedang/sudah diproses pengguna lain — muat ulang halaman"


async def _post_transfer(tid: str, *, user: dict, low_funds_reason: Optional[str] = None) -> dict:
    """Klaim `submitted → posting`, posting jurnal, lalu `posted` — setujui ganda/bersamaan = satu jurnal (L-27)."""
    db = get_db()
    done: dict = {"approved_by": user["id"]}
    cur = await _get("fund_transfers", tid, "Pemindahan dana")
    async with funds_guard(cur["from_account_id"], transfer_out(cur), user=user, entity=("fund_transfer", tid),
                           reason=low_funds_reason) as low:                                        # M-019
        async with claimed("fund_transfers", tid, "submitted", "posting", "posted", done_fields=done,
                           message=_TRF_BUSY) as t:
            je = await _post_transfer_journal(t, user=user)
            done.update({"journal_entry_id": je.get("id"), "journal_doc_no": je.get("doc_no"), "approved_at": _now(),
                         **low_funds_fields(t, low)})
    await cash_balances.refresh_screens()
    return serialize(await db.fund_transfers.find_one({"id": tid}, {"_id": 0}))


async def _post_transfer_journal(t: dict, *, user: dict) -> dict:
    from services import gl_mapping
    from services._journal._common import _post_journal
    store = {"dim_outlet": t["outlet_id"]} if t.get("outlet_id") else {}      # M-006: setoran milik toko ini
    lines = [{"coa_id": t["to_gl_account_id"], "dr": t["amount"], "memo": f"Dari {t['from_account_name']}", **store},
             {"coa_id": t["from_gl_account_id"], **store, "cr": transfer_out(t),
              "memo": f"Ke {t['to_account_name']}"}]
    if t["fee"]:
        lines.append({"coa_id": await gl_mapping.resolve("bank_charges"), "dr": t["fee"], "memo": "Biaya transfer"})
    return await _post_journal(entry_date=t["date"], description=f"Pemindahan dana {t['doc_no']}: "
                               f"{t['from_account_name']} → {t['to_account_name']}", source_type="fund_transfer",
                               source_id=t["id"], lines=lines, user_id=user["id"])


async def approve_transfer(tid: str, *, user: dict, note: Optional[str] = None,
                           low_funds_reason: Optional[str] = None) -> dict:
    t = await _get("fund_transfers", tid, "Pemindahan dana")
    if t["status"] in ("posting", "posted", "voiding", "void", "rejected"):
        raise ConflictError(moved_on("Pemindahan dana ini", t["status"], "tidak bisa disetujui"))
    if t["status"] != "submitted":
        raise ValidationError(moved_on("Pemindahan dana ini", t["status"], "tidak bisa disetujui"))
    await _assert_can_approve(user, t["amount"])
    override = await _sod("fund_transfer", t, user)   # P2-5: pembuat ≠ penyetuju
    out = await _post_transfer(tid, user=user, low_funds_reason=low_funds_reason)
    if override:
        await _sod_log("fund_transfer", t, user, action="approve")
    return out


async def reject_transfer(tid: str, *, user: dict, reason: Optional[str]) -> dict:
    db = get_db()
    t = await _get("fund_transfers", tid, "Pemindahan dana")
    if t["status"] != "submitted":
        raise ValidationError(moved_on("Pemindahan dana ini", t["status"], "tidak bisa ditolak"))
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    await _assert_can_approve(user, t["amount"])
    await claim_transition("fund_transfers", tid, "submitted", "rejected", message=_TRF_BUSY,
                           set_fields={"rejected_by": user["id"], "rejection_reason": reason.strip()})
    return serialize(await db.fund_transfers.find_one({"id": tid}, {"_id": 0}))


async def void_transfer(tid: str, *, user: dict, reason: Optional[str]) -> dict:
    db = get_db()
    t = await _get("fund_transfers", tid, "Pemindahan dana")
    if t["status"] in ("void", "rejected"):
        raise ValidationError(moved_on("Pemindahan dana ini", t["status"], "tidak bisa dibatalkan"))
    if not (reason or "").strip():
        raise ValidationError("Alasan pembatalan wajib diisi", field="reason")
    fields = {"void_reason": reason.strip(), "voided_by": user["id"]}
    if t["status"] in ("posted", "posting", "voiding"):
        await _assert_can_approve(user, t["amount"])
        done: dict = dict(fields)
        async with claimed("fund_transfers", tid, "posted", "voiding", "void", done_fields=done,
                           message=_TRF_BUSY) as cur:
            done["reversal_je_id"] = await _reverse(cur.get("journal_entry_id"), user=user,
                                                    reason=f"Batal {cur['doc_no']}: {reason}")
    else:
        if t["created_by"] != user["id"]:
            await _assert_can_approve(user, t["amount"])
        await claim_transition("fund_transfers", tid, "submitted", "void", message=_TRF_BUSY,
                               set_fields={**fields, "reversal_je_id": None})
    return serialize(await db.fund_transfers.find_one({"id": tid}, {"_id": 0}))


async def scoped_account_ids(outlet_ids: Optional[list[str]]) -> Optional[list[str]]:
    """Rekening milik toko dalam lingkup (None = Group/semua). Pemindahan dana tidak punya `outlet_id`; lingkupnya
    = rekening asal/tujuan (P1-16)."""
    if outlet_ids is None:
        return None
    return [a["id"] async for a in get_db().bank_accounts.find(
        {"deleted_at": None, "outlet_id": {"$in": list(outlet_ids)}}, {"_id": 0, "id": 1})]


async def transfer_in_scope(tid: str, outlet_ids: Optional[list[str]]) -> None:
    """P1-16: pemindahan dana yang rekening asal & tujuannya di luar lingkup toko pemanggil → 404."""
    if outlet_ids is None:
        return
    t = await get_db().fund_transfers.find_one({"id": tid, "deleted_at": None},
                                               {"_id": 0, "from_account_id": 1, "to_account_id": 1})
    accs = set(await scoped_account_ids(outlet_ids))
    if not t or not ({t.get("from_account_id"), t.get("to_account_id")} & accs):
        raise NotFoundError("Pemindahan dana tidak ditemukan")


async def list_transfers(*, status: Optional[str] = None, period: Optional[str] = None, limit: int = 300,
                         outlet_ids: Optional[list[str]] = None) -> list[dict]:
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = {"$in": status.split(",")}
    if period:
        q["date"] = prefix_match(period[:7])  # S-22
    accs = await scoped_account_ids(outlet_ids)
    if accs is not None:  # P1-16: hanya pemindahan yang menyentuh rekening toko dalam lingkup
        q["$or"] = [{"from_account_id": {"$in": accs}}, {"to_account_id": {"$in": accs}}]
    rows = await get_db().fund_transfers.find(q, {"_id": 0}).sort([("date", -1), ("doc_no", -1)]).to_list(limit)
    return [serialize(r) for r in rows]


async def payable_reimbursements(*, outlet_ids: Optional[list[str]] = None) -> list[dict]:
    """Reimburse yang disetujui dan belum dibayar (belum punya voucher aktif). `outlet_ids` = lingkup (P1-16)."""
    db = get_db()
    busy = {v["source"]["id"] async for v in db.cash_vouchers.find(
        {"source.type": "reimbursement", "status": {"$nin": ["void", "rejected"]}, "deleted_at": None},
        {"_id": 0, "source": 1})}
    rq: dict = {"status": "approved", "deleted_at": None}
    if outlet_ids is not None:
        rq["outlet_id"] = {"$in": list(outlet_ids)}
    rows = await db.reimbursements.find(rq, {"_id": 0}) \
        .sort("date", 1).to_list(300)
    return [serialize(r) for r in rows if r["id"] not in busy]
