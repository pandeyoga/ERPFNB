"""Fixed Asset service — Sprint 2.

Handles:
- CRUD for fixed assets
- Depreciation calculation (straight-line, declining balance)
- Monthly depreciation posting (auto + manual)
- Disposal flow (with gain/loss JE)
- Revaluation flow (with JE)

P0-4 (audit data 2026-12-12; L-01 / E-02 / A1-04 / R4-17): register aset = buku besar.
- Akun dari `gl_mapping` (accumulated_depreciation, depreciation_expense, fixed_asset, asset_disposal_gain/loss,
  revaluation_surplus) atau akun kategori di COA — tidak ada lagi kode literal 1601/6101/1001/8001/7001/3300.
  Kunci kosong → 409 (transaksi ditolak), bukan JE dilewati.
- Penyusutan/pelepasan/revaluasi: aset diklaim atomik (status antara, `core.claims`), JE WAJIB; galat JE → galat 4xx
  dan status/akumulasi/nilai buku TIDAK berubah (dulu galat ditelan lalu register tetap berubah).
- Satu entri penyusutan per (aset, periode): diperiksa di dalam klaim + index unik `dep_asset_period_unique` (core/db).
- `SOURCE_DEP` = kontrak nama sumber jurnal; checklist tutup buku memakai `depreciation_status()` (satu angka, satu fungsi).

P3 (L-01 sisa / E-02): aset bisa dibuat BERSAMA jurnal perolehan (`acquisition_credit_id` = akun lawan: bank/hutang/saldo
awal) dalam satu transaksi — seed demo dulu menyisipkan aset langsung ke koleksi sehingga register ≠ GL. Kode aset
dari seri nomor atomik per kategori (G12: dulu `count + 1` → dua aset bersamaan berkode sama).

UAT M-497/M-498: aset menyebut cara perolehannya (`acquisition_method`: paid/payable/opening → jurnal perolehan;
recorded → jurnalnya sudah ada di dokumen lain); aset lama tanpa jurnal dicatat lewat `record_acquisition`. Semua jurnal
aset (penyusutan, revaluasi, pelepasan) membawa toko aset — dulu tanpa toko, jadi bebannya masuk Pusat.
"""
from __future__ import annotations

import logging
import re
import uuid
from calendar import monthrange
from fractions import Fraction
from itertools import accumulate
from core.clock import period_label, period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, cents_to_float, dual, read_cents, round_sen, split_even, to_cents
from models.fixed_asset import make_asset_doc, make_dep_entry, make_asset_event, ASSET_CATEGORIES
from services import gl_mapping
from services.master_refs import known_id, require_ref
from services._money.spec import mark as money_mark
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.fixed_asset")

SOURCE_DEP = "fixed_asset_dep"                     # source_type JE penyusutan (dibaca juga oleh laporan/checklist)
SOURCE_DISPOSAL = "fixed_asset_disposal"
SOURCE_REVALUATION = "fixed_asset_revaluation"
SOURCE_ACQUISITION = "fixed_asset_acquisition"
DEPRECIABLE = ("active", "revalued")               # status yang boleh disusutkan
DISPOSABLE = ("active", "revalued", "fully_depreciated")
_IN_PROGRESS = ("depreciating", "disposing", "revaluing", "acquiring")   # status antara selama klaim
_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_BUSY = "Aset sedang diproses (perolehan/penyusutan/pelepasan/revaluasi) oleh proses lain — muat ulang lalu coba lagi"


async def _category_account(category: Optional[str]) -> Optional[str]:
    """Akun aset bawaan per kategori (ASSET_CATEGORIES.coa_code) bila ada & bisa diposting di COA."""
    info = next((c for c in ASSET_CATEGORIES if c["code"] == category), None)
    if not info or not info.get("coa_code"):
        return None
    c = await get_db().chart_of_accounts.find_one({"code": info["coa_code"], "deleted_at": None,
                                                   "is_postable": {"$ne": False}, "active": {"$ne": False}})
    return c["id"] if c else None


async def _account_doc(coa_id: str, label: str) -> dict:
    c = await get_db().chart_of_accounts.find_one({"id": coa_id, "deleted_at": None})
    if not c or c.get("is_postable") is False or c.get("active") is False:
        raise ValidationError(f"Akun {label} tidak valid (harus akun COA aktif yang bisa diposting)", field=label)
    return c


async def _check_account(coa_id: str, label: str) -> str:
    return (await _account_doc(coa_id, label))["id"]


_CREDIT_TYPE = {"paid": "asset", "payable": "liability", "opening": "equity"}   # jenis akun lawan per cara perolehan


async def acquisition_accounts(*, outlet_ids: Optional[list[str]] = None) -> dict:
    """Pilihan akun lawan per cara perolehan (GET /api/assets/acquisition-accounts): paid = akun GL rekening kas/bank
    dalam lingkup (`outlet_ids`; None = Group), payable/opening = akun kewajiban/ekuitas selain akun kontrol."""
    from services import cash_bank_service as cb
    from services.coa_classification import control_accounts
    control = await control_accounts()
    out: dict = {"paid": [{"id": a["gl_account_id"], "bank_account_id": a["id"], "label": f"{a['name']} ({a['type_label']})"}
                          for a in await cb.list_accounts(outlet_ids=outlet_ids) if a.get("gl_account_id")],
                 "payable": [], "opening": []}
    async for c in get_db().chart_of_accounts.find(
            {"type": {"$in": ["liability", "equity"]}, "deleted_at": None, "is_postable": {"$ne": False},
             "active": {"$ne": False}}, {"_id": 0, "id": 1, "code": 1, "name": 1, "type": 1}).sort("code", 1):
        if c["id"] not in control:
            out["payable" if c["type"] == "liability" else "opening"].append(
                {"id": c["id"], "label": f"{c['code']} — {c['name']}"})
    return out


async def _acquisition_credit(payload: dict, asset_acc: str) -> Optional[str]:
    """Akun lawan perolehan yang sah untuk cara perolehan ini; None = tanpa jurnal (sudah dicatat / klien lama)."""
    from services.coa_classification import control_accounts
    method, credit = payload.get("acquisition_method"), payload.get("acquisition_credit_id")
    if method == "recorded" and credit:
        raise ValidationError("Perolehan yang sudah dicatat di dokumen lain tidak memakai akun lawan (jurnalnya akan dobel)",
                              field="acquisition_credit_id")
    if not credit:
        if method and method != "recorded":
            raise ValidationError("Pilih akun lawan perolehan (rekening pembayar, akun hutang, atau akun saldo awal)",
                                  field="acquisition_credit_id")
        return None
    if credit == asset_acc:
        raise ValidationError("Akun lawan perolehan tidak boleh sama dengan akun aset", field="acquisition_credit_id")
    acc = await _account_doc(credit, "acquisition_credit_id")
    if control := (await control_accounts()).get(credit):
        raise ValidationError(f"Akun {control} tidak bisa dipakai di sini karena daftar rinciannya tidak ikut berubah. "
                              "Untuk aset yang belum dibayar, pilih akun hutang lain (mis. Accrued Expenses), lalu lunasi "
                              "lewat voucher Kas & Bank ke akun itu", field="acquisition_credit_id",
                              code="COA_CONTROL_ACCOUNT")
    if method and acc.get("type") != _CREDIT_TYPE[method]:
        raise ValidationError("Akun lawan tidak cocok dengan cara perolehan: dibayar = rekening kas/bank, belum dibayar = "
                              "akun hutang, saldo awal = akun modal", field="acquisition_credit_id")
    return credit


async def _acquisition_date(value: str) -> str:
    from services._journal._common import normalize_entry_date
    from services._period import assert_period_unlocked
    day = normalize_entry_date(value)
    await assert_period_unlocked(day[:7], action="perolehan aset")
    return day


async def _asset_account(asset: dict) -> str:
    return (asset.get("coa_asset_id") or await _category_account(asset.get("category"))
            or await gl_mapping.resolve("fixed_asset"))


async def _accum_account(asset: dict) -> str:
    return asset.get("coa_accum_dep_id") or await gl_mapping.resolve("accumulated_depreciation")


async def _dep_expense_account(asset: dict) -> str:
    return asset.get("coa_dep_exp_id") or await gl_mapping.resolve("depreciation_expense")


async def _claim(asset_id: str, origins: tuple, via: str) -> tuple[dict, str]:
    """Klaim aset atomik (status asal → status antara). Hanya satu proses per aset; pemenang membaca nilai terbaru."""
    from core.claims import claim_transition
    for i, origin in enumerate(origins):
        try:
            doc = await claim_transition("fixed_assets", asset_id, origin, via,
                                         set_fields={"claimed_at": _now(), "claim_from": origin}, message=_BUSY)
            return doc, origin
        except ConflictError:
            if i == len(origins) - 1:
                raise
    raise ConflictError(_BUSY)  # pragma: no cover


async def _release(asset_id: str, via: str, origin: str) -> None:
    from core.claims import release_claim
    await release_claim("fixed_assets", asset_id, via, origin, unset=["claimed_at", "claim_from"])


async def _finish(asset_id: str, via: str, fields: dict, *, dep_entry: Optional[str] = None,
                  event: Optional[str] = None) -> None:
    """Selesaikan klaim status aset; `$push` hanya menambah id entri penyusutan (`dep_entries`) atau event (`events`)."""
    upd: dict = {"$set": {**fields, "updated_at": _now()}, "$unset": {"claimed_at": "", "claim_from": ""},
                 **({"$push": {"dep_entries": dep_entry}} if dep_entry
                    else {"$push": {"events": event}} if event else {})}
    res = await get_db().fixed_assets.update_one({"id": asset_id, "status": via}, upd)
    if not res.modified_count:
        raise ConflictError("Status aset berubah saat diproses — muat ulang lalu periksa hasilnya")


def _require_je(je: Optional[dict], what: str) -> dict:
    if not je or not je.get("id"):
        raise ValidationError(f"Jurnal {what} tidak terbentuk (nominal 0?) — transaksi dibatalkan")
    return je


# ────────────────────────────────────────────────
# 1. AUTO-CODE GENERATION
# ────────────────────────────────────────────────

async def next_asset_code(category: str) -> str:
    """`<KATEGORI>-0001` dari seri nomor `FA-<KATEGORI>` (atomik, `utils.number_series`). Seri dibuat sekali dengan nilai
    awal = jumlah aset kategori itu, jadi penomoran data lama berlanjut."""
    from utils.number_series import next_doc_no
    db = get_db()
    prefix = category.upper()[:4]
    series = f"FA-{prefix}"
    if not await db.number_series.find_one({"code": series}, {"_id": 1}):
        start = await db.fixed_assets.count_documents({"category": category})
        try:
            await db.number_series.update_one({"code": series}, {"$setOnInsert": {
                "id": str(uuid.uuid4()), "code": series, "prefix": prefix, "format": prefix + "-{0000}", "padding": 4,
                "reset": "never", "current_value": start, "deleted_at": None}}, upsert=True)
        except DuplicateKeyError:
            pass  # proses lain membuat seri yang sama bersamaan
    return await next_doc_no(series)


# ────────────────────────────────────────────────
# 2. CRUD
# ────────────────────────────────────────────────

async def _second_person(user: Optional[dict]) -> bool:
    """Jurnal perolehan harus diposting orang lain? `user` = pengguna yang menekan tombol (None = proses internal/seed).
    Aturannya sama dengan JE manual: langsung hanya dengan izin eksplisit `finance.sod.override`, dan itu tercatat."""
    if user is None:
        return False
    from services._approval.permissions import has_sod_override
    return not await has_sod_override(user)


async def _log_direct(asset: dict, user: Optional[dict]) -> None:
    if user is not None:
        from services._approval.permissions import log_sod_override
        await log_sod_override("fixed_asset", {**asset, "created_by": user["id"]}, user, action="post_now")


async def create_asset(payload: dict, *, user_id: str, user: Optional[dict] = None) -> dict:
    """Aset baru. Dengan akun lawan: jurnal perolehannya dibuat sekaligus, atau diajukan untuk diposting orang lain bila
    pelakunya (`user`) tidak berizin melewati dua orang (`fixed_asset_requests`)."""
    from core.exceptions import require_fields
    require_fields(payload, "name", "purchase_date", "purchase_cost")
    db = get_db()
    category = payload.get("category", "OTHER")
    code = payload.get("asset_code")
    if code and await db.fixed_assets.find_one({"asset_code": code, "deleted_at": None}, {"_id": 1}):
        raise ConflictError(f"Kode aset {code} sudah dipakai", code="ASSET_CODE_EXISTS")
    code = code or await next_asset_code(category)

    # P0-4/L-01: akun dari pilihan pengguna → akun kategori di COA → gl_mapping (kosong → 409, aset tidak dibuat)
    coa_asset = (await _check_account(payload["coa_asset_id"], "coa_asset_id") if payload.get("coa_asset_id")
                 else await _asset_account({"category": category}))
    coa_accum = (await _check_account(payload["coa_accum_dep_id"], "coa_accum_dep_id")
                 if payload.get("coa_accum_dep_id") else await gl_mapping.resolve("accumulated_depreciation"))
    coa_dep_exp = (await _check_account(payload["coa_dep_exp_id"], "coa_dep_exp_id")
                   if payload.get("coa_dep_exp_id") else await gl_mapping.resolve("depreciation_expense"))

    try:
        cost = to_cents(payload["purchase_cost"], rounding=HALF_UP)   # P3/F7a: validasi langsung dalam sen
    except (TypeError, ValueError):                                     # MoneyError ⊂ ValueError
        raise ValidationError("Harga perolehan tidak valid", field="purchase_cost")
    if cost <= 0:
        raise ValidationError("Harga perolehan harus > 0", field="purchase_cost")
    if payload.get("outlet_id"):
        await require_ref("outlets", payload["outlet_id"], field="outlet_id")
    credit_acc = await _acquisition_credit(payload, coa_asset)
    acq_date = await _acquisition_date(payload["purchase_date"]) if credit_acc else None
    # P3/F1 (ADR-0012): nilai uang ditulis ganda di sini — `<field>_sen` integer + cermin rupiah (`money.dual`)
    doc = {**make_asset_doc(
        asset_code=code,
        name=payload["name"],
        category=category,
        purchase_date=payload["purchase_date"],
        useful_life_years=int(payload.get("useful_life_years", 5) or 5),
        dep_method=payload.get("dep_method", "straight_line"),
        outlet_id=payload.get("outlet_id") or None,
        location=payload.get("location"),
        vendor_id=payload.get("vendor_id"),
        invoice_no=payload.get("invoice_no"),
        purchase_payment_id=payload.get("purchase_payment_id"),
        coa_asset_id=coa_asset,
        coa_accum_dep_id=coa_accum,
        coa_dep_exp_id=coa_dep_exp,
        notes=payload.get("notes"),
        created_by=user_id,
    ), **dual("purchase_cost", cost), **dual("current_cost", cost), **dual("book_value", cost),
        **dual("salvage_value", to_cents(payload.get("salvage_value") or 0, rounding=HALF_UP)),
        **dual("accumulated_dep", 0), **money_mark("fixed_assets"),
        "acquisition_method": payload.get("acquisition_method")}
    if not credit_acc:
        await db.fixed_assets.insert_one(doc)
        return serialize(doc)
    if await _second_person(user):
        return await _insert_with_request(doc, credit_acc, acq_date, user=user)
    out = await _insert_with_acquisition(doc, credit_acc, acq_date, user_id=user_id)
    await _log_direct(out, user)
    return out


async def _post_acquisition(asset: dict, asset_acc: str, credit_acc: str, entry_date: str, *, user_id: str) -> dict:
    """JE perolehan: Dr akun aset / Cr akun lawan sebesar harga perolehan, di toko aset."""
    from services import journal_service
    cost, memo = read_cents(asset, "purchase_cost"), f"Perolehan {asset['asset_code']}"
    return _require_je(await journal_service._post_journal(
        entry_date=entry_date, description=f"Perolehan aset {asset['name']} [{asset['asset_code']}]",
        source_type=SOURCE_ACQUISITION, source_id=asset["id"], user_id=user_id, dim_outlet=asset.get("outlet_id"),
        lines=[{"coa_id": asset_acc, "dr_sen": cost, "memo": memo}, {"coa_id": credit_acc, "cr_sen": cost, "memo": memo}],
    ), "perolehan aset")


async def post_requested_acquisition(asset_id: str, *, asset_acc: str, credit_acc: str, entry_date: str,
                                     user_id: str) -> dict:
    """Orang kedua memposting jurnal perolehan yang diajukan (`fixed_asset_requests.post`) → jurnalnya. Aset yang sudah
    berjurnal (proses sebelumnya berhenti di tengah) → jurnal yang sama dikembalikan."""
    doc, origin = await _claim(asset_id, (*DISPOSABLE, "disposed"), "acquiring")
    try:
        outlet = await known_id("outlets", doc.get("outlet_id"))
        je = await _post_acquisition({**doc, "outlet_id": outlet}, asset_acc, credit_acc, entry_date, user_id=user_id)
    except BaseException:
        await _release(asset_id, "acquiring", origin)
        raise
    await _finish(asset_id, "acquiring", {"status": origin, "acquisition_je_id": je["id"], "acquisition_credit_id": credit_acc})
    return je


async def _submit_acquisition(asset_id: str, method: str, asset_acc: str, credit_acc: str, entry_date: str, *,
                              user: dict) -> dict:
    """Perolehan aset lama tanpa jurnal → diajukan. Tanda di aset ditulis dulu (compare-and-set): dua orang yang mencatat
    bersamaan hanya menghasilkan satu pengajuan."""
    from services import fixed_asset_requests as requests
    db, rid = get_db(), str(uuid.uuid4())
    asset = await db.fixed_assets.find_one({"id": asset_id, "deleted_at": None}) or {}
    if asset.get("acquisition_je_id"):
        raise ConflictError("Jurnal perolehan aset ini sudah ada", code="ASSET_ACQUISITION_EXISTS")
    if await requests.is_open(asset):
        raise ConflictError(requests.WAITING, code="ASSET_ACQUISITION_SUBMITTED")
    got = await db.fixed_assets.update_one(
        {"id": asset_id, "acquisition_je_id": None, "acquisition_request_id": asset.get("acquisition_request_id")},
        {"$set": {"acquisition_request_id": rid, "acquisition_method": method, "acquisition_credit_id": credit_acc}})
    if not got.modified_count:
        raise ConflictError(_BUSY)
    try:
        outlet = await known_id("outlets", asset.get("outlet_id"))
        await requests.submit({**asset, "outlet_id": outlet}, asset_acc, credit_acc, entry_date, user=user, request_id=rid)
    except BaseException:
        await requests.release({"asset_id": asset_id}, rid)
        raise
    await requests.notify(asset, user=user)
    return await get_asset(asset_id)


async def record_acquisition(asset_id: str, payload: dict, *, user_id: str, user: Optional[dict] = None) -> dict:
    """Catat perolehan aset yang tersimpan tanpa jurnal (M-497): JE perolehan (langsung, atau diajukan untuk orang kedua
    — lihat `create_asset`), atau tandai "sudah dicatat".

    Sekali per aset: aset diklaim (status antara `acquiring`), dan JE unik per sumber `fixed_asset_acquisition:<id>`."""
    from core.audit import log as audit_log
    from services.fixed_asset_requests import WAITING, is_open
    asset = await get_db().fixed_assets.find_one({"id": asset_id, "deleted_at": None})
    if not asset:
        raise NotFoundError("Aset tidak ditemukan")
    method = payload["acquisition_method"]
    asset_acc = await _asset_account(asset)
    credit_acc = await _acquisition_credit(payload, asset_acc)
    entry_date = None
    if credit_acc:
        bought = str(asset.get("purchase_date") or "")[:10]
        if payload.get("entry_date") and payload["entry_date"] < bought:
            raise ValidationError(f"Tanggal jurnal tidak boleh sebelum tanggal perolehan aset ({bought})", field="entry_date")
        entry_date = await _acquisition_date(payload.get("entry_date") or bought)
        if await _second_person(user):
            return await _submit_acquisition(asset_id, method, asset_acc, credit_acc, entry_date, user=user)
    if await is_open(asset):
        raise ConflictError(WAITING, code="ASSET_ACQUISITION_SUBMITTED")
    doc, origin = await _claim(asset_id, (*DISPOSABLE, "disposed"), "acquiring")
    fields = {"status": origin, "acquisition_method": method}
    try:
        if doc.get("acquisition_je_id"):
            raise ConflictError("Jurnal perolehan aset ini sudah ada", code="ASSET_ACQUISITION_EXISTS")
        if credit_acc:
            # toko aset lama bisa sudah tidak dikenal: jurnalnya masuk Pusat, bukan ke toko yang tidak ada
            outlet = await known_id("outlets", doc.get("outlet_id"))
            je = await _post_acquisition({**doc, "outlet_id": outlet}, asset_acc, credit_acc, entry_date, user_id=user_id)
            fields.update({"acquisition_je_id": je["id"], "acquisition_credit_id": credit_acc})
    except BaseException:
        await _release(asset_id, "acquiring", origin)
        raise
    await _finish(asset_id, "acquiring", fields)
    if credit_acc:
        await _log_direct(doc, user)
    await audit_log(user_id=user_id, entity_type="fixed_asset", entity_id=asset_id, action="record_acquisition",
                    after={k: v for k, v in fields.items() if k != "status"})
    return await get_asset(asset_id)


async def _insert_with_request(doc: dict, credit_acc: str, acq_date: str, *, user: dict) -> dict:
    """Aset + pengajuan jurnal perolehannya dalam satu transaksi; pemosting dikabari sesudah tersimpan."""
    from core.tx import run_in_transaction, tx_active
    from services import fixed_asset_requests as requests
    db, rid = get_db(), str(uuid.uuid4())
    doc.update({"acquisition_request_id": rid, "acquisition_credit_id": credit_acc})
    state = {"inserted": False}

    async def _write() -> None:
        doc.pop("_id", None)
        state["inserted"] = False
        await db.fixed_assets.insert_one(doc)
        state["inserted"] = True
        await requests.submit(doc, doc["coa_asset_id"], credit_acc, acq_date, user=user, request_id=rid)

    try:
        await run_in_transaction(_write)
    except BaseException:
        if state["inserted"] and not tx_active():
            await db.fixed_assets.delete_one({"id": doc["id"]})
        raise
    await requests.notify(doc, user=user)
    return serialize(doc)


async def _insert_with_acquisition(doc: dict, credit_acc: str, acq_date: str, *, user_id: str) -> dict:
    """Aset + JE perolehan (Dr akun aset / Cr akun lawan, sumber `fixed_asset_acquisition:<id aset>`) — satu transaksi;
    tanpa replica set: aset dihapus lagi bila jurnal gagal (kompensasi hanya di luar transaksi)."""
    from core.tx import run_in_transaction, tx_active
    db = get_db()
    out: dict = {}

    async def _write() -> None:
        doc.pop("_id", None)
        out.clear()
        await db.fixed_assets.insert_one(doc)
        out["inserted"] = True
        je = await _post_acquisition(doc, doc["coa_asset_id"], credit_acc, acq_date, user_id=user_id)
        await db.fixed_assets.update_one({"id": doc["id"]}, {"$set": {
            "acquisition_je_id": je["id"], "acquisition_credit_id": credit_acc}})
        out["je"] = je

    try:
        await run_in_transaction(_write)
    except BaseException:
        if out.get("inserted") and not tx_active():
            await db.fixed_assets.delete_one({"id": doc["id"]})
        raise
    doc.update({"acquisition_je_id": out["je"]["id"], "acquisition_credit_id": credit_acc})
    return serialize(doc)


async def list_assets(
    *,
    category: Optional[str] = None,
    outlet_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    status: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
) -> tuple[list, dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if category:
        q["category"] = category
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    elif outlet_id:
        q["outlet_id"] = outlet_id
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.fixed_assets.find(q).sort([("asset_code", 1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.fixed_assets.count_documents(q)
    return [serialize(i) for i in items], {"page": page, "per_page": per_page, "total": total}


async def get_asset(asset_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.fixed_assets.find_one({"id": asset_id, "deleted_at": None})
    return serialize(doc) if doc else None


async def update_asset(asset_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    db = get_db()
    if payload.get("outlet_id") and not await db.fixed_assets.find_one(
            {"id": asset_id, "outlet_id": payload["outlet_id"]}, {"_id": 1}):   # toko lama yang kini nonaktif tetap boleh
        await require_ref("outlets", payload["outlet_id"], field="outlet_id")
    upd = {k: payload[k] for k in ("name", "location", "outlet_id", "notes", "vendor_id", "invoice_no") if k in payload}
    await db.fixed_assets.update_one({"id": asset_id},
                                     {"$set": {**upd, "updated_at": datetime.now(timezone.utc).isoformat()}})
    return await get_asset(asset_id)


async def delete_asset(asset_id: str) -> bool:
    """Soft delete asset. L-01: aset yang sudah punya jurnal (perolehan/penyusutan/pelepasan/revaluasi) tidak boleh
    dihapus — register akan hilang sementara saldo GL-nya tetap; gunakan pelepasan (disposal)."""
    db = get_db()
    asset = await db.fixed_assets.find_one({"id": asset_id, "deleted_at": None})
    if not asset:
        raise NotFoundError("Aset tidak ditemukan")
    if (asset.get("acquisition_je_id")
            or await db.depreciation_entries.find_one({"asset_id": asset_id}, {"_id": 1})
            or await db.asset_events.find_one({"asset_id": asset_id, "je_id": {"$nin": [None, ""]}}, {"_id": 1})):
        raise ConflictError("Aset sudah berjurnal (perolehan/penyusutan/pelepasan/revaluasi) — tidak bisa dihapus; "
                            "gunakan Pelepasan Aset")
    from services.fixed_asset_requests import is_open
    if await is_open(asset):
        raise ConflictError("Jurnal perolehan aset ini sedang menunggu diposting — tarik atau tolak pengajuannya dulu di "
                            "Finance › Jurnal", code="ASSET_ACQUISITION_SUBMITTED")
    res = await db.fixed_assets.update_one(
        {"id": asset_id, "deleted_at": None, "status": {"$in": [*DISPOSABLE, "disposed", None]}},
        {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}},
    )
    if not res.modified_count:
        raise ConflictError(_BUSY)
    return True


# ────────────────────────────────────────────────
# 3. DEPRECIATION CALCULATION
# ────────────────────────────────────────────────

def _months_elapsed_since_purchase(asset: dict) -> int:
    """How many months have already been depreciated (used by SYD per-period rate)."""
    try:
        last = asset.get("last_dep_period")
        start = (asset.get("purchase_date") or "")[:7]
        if not start:
            return 0
        sy, sm = int(start[:4]), int(start[5:7])
        if last:
            ly, lm = int(last[:4]), int(last[5:7])
            return max(0, (ly - sy) * 12 + (lm - sm) + 1)
        return 0
    except Exception:
        return 0


def _asset_cents(asset: dict) -> tuple[int, int, int, int]:
    """(biaya kini, residu, akumulasi, nilai buku) dalam sen — `<field>_sen` bila ada, selain itu cermin lama (P3/F1)."""
    cost = read_cents(asset, "current_cost", default=None)
    cost = read_cents(asset, "purchase_cost") if cost is None else cost
    return (cost, read_cents(asset, "salvage_value"), read_cents(asset, "accumulated_dep"),
            read_cents(asset, "book_value", default=cost))


def _sl_share(base: int, n: int, accum: int, remaining: int) -> int:
    """Garis lurus eksak (P3/F1, ADR-0012): bulan berikut = bagian `split_even(base, n)` sesudah akumulasi; Σ n bulan =
    base PERSIS (dulu round(base/n) per bulan → selisih sen menumpuk jadi bulan ke-n+1). Bulan terakhir = sisa."""
    if base <= 0:
        return 0
    shares = split_even(base, n)
    i = next((i for i, c in enumerate(accumulate(shares)) if c > accum), n - 1)
    return remaining if i == n - 1 else min(shares[i], remaining)


def calc_monthly_dep_sen(asset: dict) -> int:
    """Penyusutan bulan berikut (sen), dibatasi nilai buku − residu."""
    cost, salvage, accum, book = _asset_cents(asset)
    life = int(asset.get("useful_life_years", 1) or 1)
    remaining = book - salvage
    if life <= 0 or remaining <= 0:
        return 0
    method = asset.get("dep_method", "straight_line")
    if method == "straight_line":
        return _sl_share(cost - salvage, life * 12, accum, remaining)
    if method == "sum_of_years_digits":
        # SYD: porsi tahunan (sisa umur / jumlah angka tahun) dibagi rata 12 bulan
        year_idx = _months_elapsed_since_purchase(asset) // 12
        dep = 0 if year_idx >= life else round_sen(
            Fraction((cost - salvage) * (life - year_idx) * 2, life * (life + 1) * 12))
    else:  # declining_balance (double declining)
        dep = round_sen(min(Fraction(book * 2, life * 12), Fraction(remaining, 12)))
    return min(dep, remaining)


def build_depreciation_schedule(asset: dict, months: int = 60) -> list[dict]:
    """Jadwal tampilan — angka sama dengan posting (`calc_monthly_dep_sen` bulan demi bulan dari aset baru)."""
    cost, salvage, _accum, _book = _asset_cents(asset)
    life = int(asset.get("useful_life_years", 1) or 1)
    start = (asset.get("purchase_date") or "")[:7]  # YYYY-MM
    try:
        y, m = int(start[:4]), int(start[5:7])
    except ValueError:
        return []
    sim = {"current_cost_sen": cost, "salvage_value_sen": salvage, "accumulated_dep_sen": 0, "book_value_sen": cost,
           "useful_life_years": life, "dep_method": asset.get("dep_method", "straight_line"),
           "purchase_date": asset.get("purchase_date"), "last_dep_period": None}
    schedule = []
    for _ in range(min(life * 12, months)):
        dep = calc_monthly_dep_sen(sim)
        if dep <= 0:
            break
        period = f"{y}-{m:02d}"
        sim.update({"accumulated_dep_sen": sim["accumulated_dep_sen"] + dep, "book_value_sen": sim["book_value_sen"] - dep,
                    "last_dep_period": period})
        schedule.append({"period": period, "dep_amount": cents_to_float(dep),
                         "accumulated_dep": cents_to_float(sim["accumulated_dep_sen"]),
                         "book_value": cents_to_float(sim["book_value_sen"])})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return schedule


def _bought(asset: dict) -> str:
    return str(asset.get("purchase_date") or "")[:10]


async def _depreciation_period(period) -> str:
    """Bulan penyusutan yang sah: YYYY-MM, belum ditutup, dan bukan bulan depan (dulu Januari bisa disusutkan di bulan
    Desember, sebelum Desembernya sendiri)."""
    from services._period import assert_period_unlocked
    period = str(period or "").strip()
    if not _PERIOD_RE.match(period):
        raise ValidationError(f"Periode tidak valid: {period!r} (format YYYY-MM)", field="period")
    if period > _biz_period():
        raise ValidationError(f"Penyusutan {period_label(period)} belum bisa diposting karena bulannya belum mulai",
                              field="period", code="PERIOD_IN_FUTURE")
    await assert_period_unlocked(period, action="posting penyusutan")
    return period


async def post_depreciation(asset_id: str, period: str, *, user_id: str) -> Optional[dict]:
    """Posting penyusutan bulanan satu aset (idempoten per periode).

    Kembali: entri penyusutan (baru atau yang sudah ada), atau None bila aset tidak perlu disusutkan (bukan aktif,
    dibeli sesudah bulan itu, nilai buku sudah = residu). Galat (periode tidak valid/ditutup, akun belum dipetakan, JE gagal) → 4xx dan TIDAK
    ada perubahan pada aset maupun entri (L-01/R4-17)."""
    from services.fixed_asset_requests import assert_booked
    period = await _depreciation_period(period)
    db = get_db()
    asset = await db.fixed_assets.find_one({"id": asset_id, "deleted_at": None})
    if not asset or asset.get("status") not in DEPRECIABLE:
        if asset and asset.get("status") in _IN_PROGRESS:
            raise ConflictError(_BUSY)
        return None
    existing = await db.depreciation_entries.find_one({"asset_id": asset_id, "period": period})
    if existing:
        return serialize(existing)
    if calc_monthly_dep_sen(asset) <= 0 or _bought(asset)[:7] > period:
        return None
    await assert_booked(asset, "disusutkan")
    accum_id = await _accum_account(asset)        # mapping kosong → 409 sebelum ada perubahan
    exp_id = await _dep_expense_account(asset)

    doc, origin = await _claim(asset_id, DEPRECIABLE, "depreciating")
    entry = None
    try:
        existing = await db.depreciation_entries.find_one({"asset_id": asset_id, "period": period})
        dep = calc_monthly_dep_sen(doc)
        if existing or dep <= 0:
            await _release(asset_id, "depreciating", origin)
            return serialize(existing) if existing else None
        cost, salvage, accum, _book = _asset_cents(doc)
        new_accum, new_book = accum + dep, cost - accum - dep
        # entri dulu (status pending_je) → index unik (asset_id, period) menolak duplikat; lalu JE wajib
        entry = {**make_dep_entry(asset_id=asset_id, period=period, dep_amount=cents_to_float(dep),
                                  accumulated_dep=cents_to_float(new_accum), book_value_after=cents_to_float(new_book),
                                  je_id=None, created_by=user_id), "status": "pending_je"}
        try:
            await db.depreciation_entries.insert_one(entry)
        except DuplicateKeyError:
            entry = None
            raise ConflictError(f"Penyusutan {period} untuk aset ini sudah tercatat")
        from services import journal_service
        outlet = await known_id("outlets", doc.get("outlet_id"))
        je = _require_je(await journal_service._post_journal(
            entry_date=max(period + "-01", _bought(doc)),     # dibeli tanggal 10 → penyusutannya tidak bertanggal 1
            description=f"Penyusutan {doc['name']} [{period}]",
            source_type=SOURCE_DEP,
            source_id=f"{asset_id}:{period}",
            lines=[
                {"coa_id": exp_id, "dr_sen": dep, "memo": f"Dep {doc['asset_code']}"},
                {"coa_id": accum_id, "cr_sen": dep, "memo": f"Accum dep {doc['asset_code']}"},
            ],
            user_id=user_id, dim_outlet=outlet,
        ), "penyusutan")
        # P1-7 (G1): entri yang baru disisipkan proses ini (`pending_je`) → `posted` dengan syarat status asal
        res = await db.depreciation_entries.update_one({"id": entry["id"], "status": "pending_je"},
                                                       {"$set": {"je_id": je["id"], "status": "posted"}})
        if not res.modified_count:
            raise ConflictError(f"Entri penyusutan {period} berubah saat diposting — muat ulang lalu periksa")
    except BaseException:
        if entry is not None:
            await db.depreciation_entries.delete_one({"id": entry["id"], "status": "pending_je"})
        await _release(asset_id, "depreciating", origin)
        raise
    final = "fully_depreciated" if new_book <= salvage else origin
    await _finish(asset_id, "depreciating", {
        **dual("accumulated_dep", new_accum), **dual("book_value", new_book), "last_dep_period": period, "status": final,
        "coa_accum_dep_id": accum_id, "coa_dep_exp_id": exp_id,
    }, dep_entry=entry["id"])
    return serialize({**entry, "je_id": je["id"], "status": "posted"})


async def post_all_depreciation(period: str, *, user_id: str) -> dict:
    """Post depreciation for ALL active assets for given period.

    Tiap aset atomik (lihat post_depreciation). Bila ada aset yang gagal → 409 berisi rincian (aset yang berhasil tetap
    terposting; menjalankan ulang aman karena idempoten per periode) — tidak ada "sukses" palsu."""
    from services.fixed_asset_requests import open_ids
    period = await _depreciation_period(period)
    db = get_db()
    assets = await db.fixed_assets.find({"status": {"$in": list(DEPRECIABLE)}, "deleted_at": None}).to_list(None)
    if any(not a.get("coa_accum_dep_id") or not a.get("coa_dep_exp_id") for a in assets):
        await gl_mapping.resolve("accumulated_depreciation")      # mapping kosong → 409 sebelum aset mana pun diproses
        await gl_mapping.resolve("depreciation_expense")
    done = {e["asset_id"] async for e in db.depreciation_entries.find({"period": period}, {"_id": 0, "asset_id": 1})}
    waiting = await open_ids(assets)      # harga perolehannya belum masuk buku besar → dilewati, dilaporkan terpisah
    posted = already = skipped = 0
    failed: list[dict] = []
    for a in assets:
        if a["id"] in done:
            already += 1
            continue
        if a["id"] in waiting:
            continue
        if int(a.get("useful_life_years", 0) or 0) <= 0:
            skipped += 1
            continue
        try:
            result = await post_depreciation(a["id"], period, user_id=user_id)
        except Exception as e:  # noqa: BLE001 — dilaporkan per aset di bawah
            failed.append({"asset_id": a["id"], "asset_code": a.get("asset_code"),
                           "error": getattr(e, "message", None) or str(e)[:200]})
            continue
        if result:
            posted += 1
        else:
            skipped += 1
    if failed:
        detail = "; ".join(f"{f['asset_code']}: {f['error']}" for f in failed[:5])
        raise ConflictError(f"Penyusutan {period}: {posted} aset diposting, {len(failed)} gagal — {detail}",
                            code="DEPRECIATION_PARTIAL")
    return {"period": period, "posted": posted, "already_posted": already, "waiting_acquisition": len(waiting - done),
            "skipped": skipped}


async def depreciation_status(period: str) -> dict:
    """Satu fungsi untuk "penyusutan periode X sudah dijalankan?" (checklist tutup buku, R4-17).

    `due` = aset yang disusutkan (umur > 0, dibeli ≤ periode); `posted` = punya entri berjurnal untuk periode itu;
    `pending` = due yang belum berjurnal dan masih punya nilai untuk disusutkan; `entries_without_je` = entri lama tanpa
    jurnal (sebelum P0-4); `waiting_acquisition` = aset yang harga perolehannya sendiri belum diposting orang kedua — tidak
    dihitung `due`, karena belum bisa disusutkan."""
    from services.fixed_asset_requests import open_ids
    try:
        y, m = int(period[:4]), int(period[5:7])
        end = f"{period}-{monthrange(y, m)[1]:02d}"
    except (TypeError, ValueError):
        raise ValidationError("period harus YYYY-MM")
    db = get_db()
    entries = [e async for e in db.depreciation_entries.find({"period": period}, {"_id": 0, "asset_id": 1, "je_id": 1})]
    with_je = {e["asset_id"] for e in entries if e.get("je_id")}
    without_je = sum(1 for e in entries if not e.get("je_id"))
    due = pending = done = 0
    assets = [a async for a in db.fixed_assets.find({"deleted_at": None, "status": {"$nin": ["disposed"]}}, {"_id": 0})
              if int(a.get("useful_life_years", 0) or 0) > 0 and _bought(a) <= end]
    waiting = await open_ids(assets) - with_je
    for a in assets:
        if a["id"] in waiting:
            continue
        if a["id"] in with_je:
            due += 1
            done += 1
        elif a.get("status") in (*DEPRECIABLE, "depreciating") and calc_monthly_dep_sen(a) > 0:
            due += 1
            pending += 1
    return {"period": period, "due": due, "posted": done, "pending": pending, "entries_without_je": without_je,
            "waiting_acquisition": len(waiting)}


# ────────────────────────────────────────────────
# 4. DISPOSAL
# ────────────────────────────────────────────────

async def _proceeds_account(bank_account_id: Optional[str]) -> str:
    if bank_account_id:
        ba = await get_db().bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
        if not ba or not ba.get("gl_account_id"):
            raise ValidationError("Rekening penerima hasil pelepasan tidak valid / belum terhubung ke akun GL",
                                  field="bank_account_id")
        return ba["gl_account_id"]
    return await gl_mapping.resolve("bank_default")


async def dispose_asset(asset_id: str, payload: dict, *, user_id: str) -> dict:
    """Dispose an asset. JE: Dr Accum Dep + Dr Cash(proceeds) + Dr/Cr Gain/Loss, Cr Asset.

    L-01: JE wajib — akun dari aset/kategori/gl_mapping (bank_default atau rekening `bank_account_id` untuk hasil
    penjualan, asset_disposal_gain/loss); gagal → galat, aset tetap aktif dengan nilai buku semula."""
    from services._journal._common import normalize_entry_date
    from services._period import assert_period_unlocked
    from services.fixed_asset_requests import assert_booked
    db = get_db()
    asset = await db.fixed_assets.find_one({"id": asset_id, "deleted_at": None})
    if not asset:
        raise NotFoundError("Aset tidak ditemukan")
    if asset.get("status") == "disposed":
        raise ConflictError("Aset sudah dilepas (disposed)")
    if asset.get("status") not in DISPOSABLE:
        raise ConflictError(_BUSY if asset.get("status") in _IN_PROGRESS
                            else f"Aset berstatus '{asset.get('status')}' tidak bisa dilepas")
    await assert_booked(asset, "dilepas")

    disposal_date = normalize_entry_date(payload.get("disposal_date") or _biz_today())
    await assert_period_unlocked(disposal_date[:7], action="pelepasan aset")
    try:
        proceeds = round(float(payload.get("disposal_proceeds", 0) or 0), 2)
    except (TypeError, ValueError):
        raise ValidationError("Nilai pelepasan tidak valid", field="disposal_proceeds")
    if proceeds < 0:
        raise ValidationError("Nilai pelepasan tidak boleh negatif", field="disposal_proceeds")
    asset_acc = await _asset_account(asset)
    accum_acc = await _accum_account(asset)
    cash_acc = await _proceeds_account(payload.get("bank_account_id")) if proceeds > 0 else None

    doc, origin = await _claim(asset_id, DISPOSABLE, "disposing")
    try:
        cost, _salvage, accum_dep, _book = _asset_cents(doc)   # P3/F1: sen
        book_sen = cost - accum_dep
        gl_sen = to_cents(proceeds, rounding=HALF_UP) - book_sen
        book_value, gain_loss = cents_to_float(book_sen), cents_to_float(gl_sen)
        lines = [
            {"coa_id": accum_acc, "dr_sen": accum_dep, "memo": "Clear accum dep"},
            {"coa_id": asset_acc, "cr_sen": cost, "memo": "Remove asset"},
        ]
        if proceeds > 0:
            lines.append({"coa_id": cash_acc, "dr_sen": to_cents(proceeds, rounding=HALF_UP), "memo": "Disposal proceeds"})
        if gl_sen > 0:
            lines.append({"coa_id": await gl_mapping.resolve("asset_disposal_gain"), "cr_sen": gl_sen,
                          "memo": "Gain on disposal"})
        elif gl_sen < 0:
            lines.append({"coa_id": await gl_mapping.resolve("asset_disposal_loss"), "dr_sen": -gl_sen,
                          "memo": "Loss on disposal"})
        from services import journal_service
        outlet = await known_id("outlets", doc.get("outlet_id"))
        je = _require_je(await journal_service._post_journal(
            entry_date=disposal_date,
            description=f"Disposal aset {doc['name']} [{doc['asset_code']}]",
            source_type=SOURCE_DISPOSAL,
            source_id=f"{asset_id}:disposal",
            lines=lines,
            user_id=user_id, dim_outlet=outlet,
        ), "pelepasan aset")
        event = make_asset_event(
            asset_id=asset_id,
            event_type="disposal",
            event_date=disposal_date,
            description=payload.get("notes") or "Asset disposal",
            amount_before=book_value,
            amount_after=0.0,
            gain_loss=gain_loss,
            je_id=je["id"],
            metadata={"proceeds": proceeds, "bank_account_id": payload.get("bank_account_id")},
            created_by=user_id,
        )
        await db.asset_events.insert_one(event)
    except BaseException:
        await _release(asset_id, "disposing", origin)
        raise
    await _finish(asset_id, "disposing", {"status": "disposed", **dual("book_value", 0), "disposal_date": disposal_date,
                                          "disposal_proceeds": proceeds, "coa_asset_id": asset_acc,
                                          "coa_accum_dep_id": accum_acc}, event=event["id"])
    return {**serialize(doc), "status": "disposed", "book_value": 0.0, "disposal": serialize(event),
            "gain_loss": gain_loss, "je_id": je["id"]}


# ────────────────────────────────────────────────
# 5. REVALUATION
# ────────────────────────────────────────────────

async def revalue_asset(asset_id: str, payload: dict, *, user_id: str) -> dict:
    """Revalue an asset (model revaluasi, metode eliminasi akumulasi).

    JE: Dr akumulasi (dieliminasi), Dr/Cr aset (biaya → nilai wajar), Cr/Dr surplus revaluasi (nilai wajar − nilai
    buku) — sehingga register (current_cost = nilai wajar, akumulasi 0) sama dengan GL. L-01: JE wajib; akun surplus dari
    gl_mapping `revaluation_surplus` (dulu kode 3300/3200 yang tidak ada → galat ditelan, register tetap berubah)."""
    from services._journal._common import normalize_entry_date
    from services._period import assert_period_unlocked
    from services.fixed_asset_requests import assert_booked
    db = get_db()
    asset = await db.fixed_assets.find_one({"id": asset_id, "deleted_at": None})
    if not asset:
        raise NotFoundError("Aset tidak ditemukan")
    if asset.get("status") not in DISPOSABLE:
        raise ConflictError(_BUSY if asset.get("status") in _IN_PROGRESS
                            else f"Aset berstatus '{asset.get('status')}' tidak bisa direvaluasi")
    await assert_booked(asset, "direvaluasi")
    try:
        fair = to_cents(payload.get("new_fair_value") or 0, rounding=HALF_UP)   # P3/F7a: sen sejak validasi
    except (TypeError, ValueError):                                           # MoneyError ⊂ ValueError
        raise ValidationError("Nilai wajar tidak valid", field="new_fair_value")
    new_fair_value = cents_to_float(fair)
    if fair <= 0:
        raise ValidationError("Nilai wajar baru wajib diisi (> 0)", field="new_fair_value")
    revaluation_date = normalize_entry_date(payload.get("revaluation_date") or _biz_today())
    await assert_period_unlocked(revaluation_date[:7], action="revaluasi aset")
    asset_acc = await _asset_account(asset)
    accum_acc = await _accum_account(asset)
    surplus_acc = await gl_mapping.resolve("revaluation_surplus")

    doc, origin = await _claim(asset_id, DISPOSABLE, "revaluing")
    try:
        cost_sen, _salvage, accum_sen, _book = _asset_cents(doc)
        adj_sen, d_cost = fair - (cost_sen - accum_sen), fair - cost_sen
        if not adj_sen:
            raise ValidationError("Nilai wajar sama dengan nilai buku — tidak ada revaluasi", field="new_fair_value")
        cost, accum_dep = cents_to_float(cost_sen), cents_to_float(accum_sen)
        old_book_value, adjustment = cents_to_float(cost_sen - accum_sen), cents_to_float(adj_sen)
        lines = [{"coa_id": accum_acc, "dr_sen": accum_sen, "memo": "Eliminate accum dep (revaluation)"}]
        if d_cost > 0:
            lines.append({"coa_id": asset_acc, "dr_sen": d_cost, "memo": "Asset revaluation increase"})
        elif d_cost < 0:
            lines.append({"coa_id": asset_acc, "cr_sen": -d_cost, "memo": "Asset revaluation decrease"})
        if adj_sen > 0:
            lines.append({"coa_id": surplus_acc, "cr_sen": adj_sen, "memo": "Revaluation surplus"})
        else:
            lines.append({"coa_id": surplus_acc, "dr_sen": -adj_sen, "memo": "Revaluation decrease"})
        from services import journal_service
        outlet = await known_id("outlets", doc.get("outlet_id"))
        je = _require_je(await journal_service._post_journal(
            entry_date=revaluation_date,
            description=f"Revaluasi {doc['name']} [{doc['asset_code']}]",
            source_type=SOURCE_REVALUATION,
            source_id=f"{asset_id}:reval:{revaluation_date}:{new_fair_value}",
            lines=lines,
            user_id=user_id, dim_outlet=outlet,
        ), "revaluasi")
        event = make_asset_event(
            asset_id=asset_id,
            event_type="revaluation",
            event_date=revaluation_date,
            description=payload.get("notes") or "Asset revaluation",
            amount_before=old_book_value,
            amount_after=new_fair_value,
            gain_loss=adjustment,
            je_id=je["id"],
            metadata={"new_fair_value": new_fair_value, "cost_before": cost, "accumulated_dep_before": accum_dep},
            created_by=user_id,
        )
        await db.asset_events.insert_one(event)
    except BaseException:
        await _release(asset_id, "revaluing", origin)
        raise
    await _finish(asset_id, "revaluing", {**dual("current_cost", fair), **dual("book_value", fair),
                                          **dual("accumulated_dep", 0), "status": "revalued", "coa_asset_id": asset_acc,
                                          "coa_accum_dep_id": accum_acc}, event=event["id"])
    return {**serialize(doc), "status": "revalued", "adjustment": adjustment, "je_id": je["id"]}


async def get_asset_register(outlet_id: Optional[str] = None, outlet_ids: Optional[list[str]] = None) -> dict:
    """Asset register report grouped by category (alias for asset_register_summary with outlet filter)."""
    db = get_db()
    match = {"deleted_at": None}
    if outlet_ids is not None:
        match["outlet_id"] = {"$in": outlet_ids}
    elif outlet_id:
        match["outlet_id"] = outlet_id
    pipeline = [
        {"$match": match},
        {"$group": {
            "_id": "$category",
            "count": {"$sum": 1},
            "total_cost": {"$sum": "$purchase_cost_sen"},       # P3/F1: Σ sen → rupiah
            "total_book_value": {"$sum": "$book_value_sen"},
            "total_accum_dep": {"$sum": "$accumulated_dep_sen"},
        }}
    ]
    rows = []
    async for r in db.fixed_assets.aggregate(pipeline):
        rows.append({
            "category": r["_id"],
            "count": r["count"],
            "total_cost": cents_to_float(r["total_cost"]),
            "total_book_value": cents_to_float(r["total_book_value"]),
            "total_accum_dep": cents_to_float(r["total_accum_dep"]),
        })
    return {"by_category": sorted(rows, key=lambda x: x["category"])}


async def asset_register_summary() -> dict:
    """Summary of all assets grouped by category."""
    return await get_asset_register()


async def depreciation_register_summary() -> dict:
    """Register penyusutan untuk rekonsiliasi GL (data_invariants, P1-9 / L-25; bandingkan E-02 audit_impact):
    Σ penyusutan berjurnal, jumlah entri tanpa jurnal, dan sumber JE (`source_type`) yang dipakai posting penyusutan."""
    total, with_je, without_je, amount_without_je = 0, 0, 0, 0   # nominal dalam integer sen (ADR-0012)
    async for e in get_db().depreciation_entries.find({}, {"_id": 0, "dep_amount": 1, "dep_amount_sen": 1, "je_id": 1}):
        amt = read_cents(e, "dep_amount")
        if e.get("je_id"):
            with_je += 1
            total += amt
        else:
            without_je += 1
            amount_without_je += amt
    return {"source_type": SOURCE_DEP, "amount_with_je": cents_to_float(total), "entries_with_je": with_je,
            "entries_without_je": without_je, "amount_without_je": cents_to_float(amount_without_je)}
