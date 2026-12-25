"""Aturan kas kecil toko (keputusan pemilik 2026-12-25).

- M-240: staf memilih KATEGORI; akun bebannya ditentukan di sini dari daftar yang diatur keuangan di Pemetaan Akun. Akun yang
  dikirim sendiri (layar, API, Asisten AI, WhatsApp) ditolak. Selama daftarnya belum pernah disimpan, kategori bawaan dipakai
  langsung dari kode akun standar, jadi instalasi lama dan baru berperilaku sama tanpa migrasi.
- M-382: `petty_cash_policy` di Aturan Bisnis sungguh dijalankan. Belanja di atas batas menunggu persetujuan keuangan; tepat di
  batas = boleh, batas kosong = tanpa batas, 0 = semua menunggu. Foto struk wajib kecuali aturannya mematikannya. Toko tanpa
  aturan berlaku = tanpa batas.
"""
import uuid
from contextlib import asynccontextmanager
from typing import Optional

from core import outbox
from core.audit import log as audit_log
from core.claims import short_lock
from core.clock import date_label, now_iso, period_label
from core.db import get_db
from core.exceptions import ValidationError
from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from core.security import outlet_in_scope, users_with_any_perm
from services import business_rules_service, outlet_reads, upload_service
from services.gl_mapping_admin import _problem
from utils.rupiah import rp

SETTING_KEY = "petty_cash_categories"     # dokumen di system_settings
ACCOUNT_TYPES = ("expense",)
MAPPING_PERM = "finance.coa.manage"       # = guard simpan Pemetaan Akun
APPROVER_PERMS = ("finance.payment.approve", "outlet.daily_sales.validate")   # = guard approve/reject: harus punya keduanya
# (id, nama, kode akun beban COA standar)
DEFAULTS = (("bahan", "Bahan", "5101"), ("kebersihan", "Kebersihan", "5301"), ("transport", "Parkir & Transport", "5303"),
            ("atk", "ATK", "5301"), ("perbaikan", "Perbaikan kecil", "5304"), ("lainnya", "Lain-lain", "5301"))
_POLICY_FIELDS = ("approval_threshold", "max_per_txn", "monthly_limit")


# ───────────────────────────── kategori (M-240) ─────────────────────────────

async def _stored() -> list[dict]:
    """[{id, name, gl_account_id, active}] tersimpan; belum pernah disimpan → kategori bawaan dari kode akun standar."""
    db = get_db()
    doc = await db.system_settings.find_one({"key": SETTING_KEY}, {"_id": 0, "value": 1})
    if doc and doc.get("value"):
        return [dict(r) for r in doc["value"]]
    codes = {c["code"]: c["id"] async for c in db.chart_of_accounts.find(
        {"code": {"$in": [d[2] for d in DEFAULTS]}, "deleted_at": None}, {"_id": 0, "id": 1, "code": 1})}
    return [{"id": i, "name": n, "gl_account_id": codes.get(code), "active": True} for i, n, code in DEFAULTS]


async def list_categories() -> list[dict]:
    """Semua kategori + akunnya untuk layar keuangan. `problem` = sebab kategori itu belum bisa dipakai staf."""
    rows = await _stored()
    coas = {c["id"]: c async for c in get_db().chart_of_accounts.find(
        {"id": {"$in": [r["gl_account_id"] for r in rows if r.get("gl_account_id")]}}, {"_id": 0})}
    out = []
    for r in rows:
        coa = coas.get(r.get("gl_account_id"))
        out.append({**r, "coa_code": (coa or {}).get("code"), "coa_name": (coa or {}).get("name"),
                    "problem": _problem(coa, ACCOUNT_TYPES) if r.get("gl_account_id") else "Akun belum dipilih"})
    return out


async def category_options() -> list[dict]:
    """Kategori yang bisa dipilih staf: aktif dan akunnya beres. Tanpa kode akun."""
    return [{"id": c["id"], "name": c["name"]} for c in await list_categories() if c["active"] and not c["problem"]]


async def category_for_account(coa_id: Optional[str]) -> Optional[dict]:
    """Kategori aktif pertama yang memakai akun ini (usulan AI dari struk); None bila tidak ada."""
    return next((c for c in await list_categories() if coa_id and c["gl_account_id"] == coa_id and c["active"]
                 and not c["problem"]), None)


async def resolve_category(payload: dict) -> dict:
    """→ {category_id, category_name, gl_account_id} untuk disimpan di transaksi belanja."""
    if payload.get("gl_account_id"):
        raise ValidationError("Akun pembukuan tidak dipilih sendiri. Pilih kategorinya, akunnya ditentukan dari daftar keuangan.",
                              field="gl_account_id")
    if not payload.get("category_id"):
        raise ValidationError("Pilih kategori pengeluaran", field="category_id")
    cat = next((c for c in await list_categories() if c["id"] == payload["category_id"]), None)
    if not cat or not cat["active"]:
        raise ValidationError("Kategori ini tidak ada atau sudah dinonaktifkan. Pilih kategori lain.", field="category_id")
    if cat["problem"]:
        raise ValidationError(f"Kategori {cat['name']} sedang tidak bisa dipakai. Pilih kategori lain, atau minta keuangan "
                              "memperbaikinya di Pemetaan Akun.", field="category_id")
    return {"category_id": cat["id"], "category_name": cat["name"], "gl_account_id": cat["gl_account_id"]}


async def tell_finance(coa: dict, *, user: dict) -> None:
    """Akun yang dimatikan membuat kategorinya hilang dari pilihan staf → beri tahu pengatur Pemetaan Akun yang lain."""
    broken = [c["name"] for c in await list_categories() if c["active"] and c["problem"] and c["gl_account_id"] == coa["id"]]
    if not broken:
        return
    people = await users_with_any_perm([MAPPING_PERM], projection={"_id": 0, "id": 1})
    await outbox.flush([await outbox.enqueue("notification.push", {
        "user_id": u["id"], "type": "warn", "title": "Kategori kas kecil tidak bisa dipakai toko", "link": "/finance/gl-mapping",
        "body": f"{', '.join(broken)}: akun {coa.get('code')} {coa.get('name') or ''} dinonaktifkan. Pilih akun lain di Pemetaan Akun.",
        "source_type": "petty_cash_categories", "source_id": coa["id"],
    }, key=f"petty_cash_categories:{coa['id']}:{coa.get('updated_at')}:{u['id']}", source_type="petty_cash_categories",
        source_id=coa["id"]) for u in people if u["id"] != user["id"]])


async def save_categories(rows: list[dict], *, user: dict) -> list[dict]:
    """Baris dengan `id` = ubah, tanpa `id` = kategori baru, yang tidak dikirim tidak berubah. Tidak ada hapus: transaksi lama
    menyebut kategorinya, jadi cukup dinonaktifkan."""
    db = get_db()
    before = await _stored()
    after = {r["id"]: dict(r) for r in before}
    coas = {c["id"]: c async for c in db.chart_of_accounts.find(
        {"id": {"$in": [r["gl_account_id"] for r in rows]}}, {"_id": 0})}
    errors = []
    for r in rows:
        if r.get("id") and r["id"] not in after:
            errors.append(f"{r['name']}: kategori tidak ditemukan, muat ulang halaman")
            continue
        cid = r.get("id") or str(uuid.uuid4())
        active = r.get("active") is not False
        problem = _problem(coas.get(r["gl_account_id"]), ACCOUNT_TYPES)
        if problem and active:
            errors.append(f"{r['name']}: {problem}. Pilih akun beban yang bisa diposting")
        after[cid] = {"id": cid, "name": r["name"], "gl_account_id": r["gl_account_id"], "active": active}
    names = [r["name"].casefold() for r in after.values()]
    errors += [f"{r['name']}: nama kategori sudah dipakai" for r in rows if names.count(r["name"].casefold()) > 1][:1]
    if not errors and not any(r["active"] for r in after.values()):
        errors.append("Minimal satu kategori harus aktif")
    if errors:
        raise ValidationError("; ".join(errors[:6]), field="categories")
    value = list(after.values())
    await db.system_settings.update_one(
        {"key": SETTING_KEY}, {"$set": {"value": value, "updated_at": now_iso(), "updated_by": user["id"]}}, upsert=True)
    await audit_log(user_id=user["id"], entity_type="petty_cash_categories", entity_id=SETTING_KEY, action="update",
                    before={"categories": before}, after={"categories": value})
    return await list_categories()


# ───────────────────────────── batas & struk (M-382) ─────────────────────────────

async def policy_for(outlet_id: str, on_date: str) -> Optional[dict]:
    """Batas kas kecil yang berlaku untuk toko itu pada tanggal transaksi, digabung per isian toko → brand → Group; None = tanpa
    satu pun aturan."""
    eff = await business_rules_service.resolve("petty_cash_policy", outlet_id=outlet_id, on_date=on_date)
    if not eff.rule:
        return None
    return {**{f: (None if eff.values[f] is None else float(eff.values[f])) for f in _POLICY_FIELDS},
            "require_receipt": eff.values["require_receipt"] is not False}


async def month_spent_sen(outlet_id: str, on_date: str) -> int:
    """Belanja kas kecil toko sebulan itu (sen): yang sudah dibukukan + yang menunggu persetujuan; yang ditolak tidak dihitung."""
    return await outlet_reads.sum_petty_cash_purchases_sen(outlet_id, on_date[:7])


async def form_info(outlet_id: str, txn_date: str) -> dict:
    """Bahan formulir: kategori yang bisa dipilih, batas yang berlaku, dan belanja bulan itu, supaya staf tahu sebelum menyimpan."""
    policy = await policy_for(outlet_id, txn_date)
    return {"categories": await category_options(), "policy": policy,
            "month_spent": cents_to_float(await month_spent_sen(outlet_id, txn_date))}


@asynccontextmanager
async def limit_lock(outlet_id: str, policy: Optional[dict]):
    """Belanja satu toko diperiksa bergiliran bila ada batas sebulan: dua belanja bersamaan tidak sama-sama lolos."""
    if not policy or policy["monthly_limit"] is None:
        yield
        return
    async with short_lock(f"petty_cash_limit:{outlet_id}", message="Belanja kas kecil lain di toko ini sedang disimpan. Coba lagi."):
        yield


async def approval_reasons(policy: Optional[dict], *, outlet_id: str, on_date: str, amount_sen: int) -> list[str]:
    """Sebab belanja ini harus disetujui keuangan dulu; kosong = langsung dibukukan. Tepat di batas = boleh."""
    if not policy:
        return []

    def over(field: str, sen: int) -> bool:
        return policy[field] is not None and sen > to_cents(policy[field], rounding=HALF_UP)
    out = []
    if over("max_per_txn", amount_sen):
        out.append(f"Di atas maksimum per transaksi {rp(policy['max_per_txn'])}")
    elif over("approval_threshold", amount_sen):
        out.append(f"Di atas batas tanpa persetujuan {rp(policy['approval_threshold'])}")
    if policy["monthly_limit"] is not None:
        total = await month_spent_sen(outlet_id, on_date) + amount_sen
        if over("monthly_limit", total):
            out.append(f"Belanja {period_label(on_date[:7])} menjadi {rp(cents_to_float(total))}, di atas batas sebulan "
                       f"{rp(policy['monthly_limit'])}")
    return out


async def assert_receipt(policy: Optional[dict], receipt_url: Optional[str]) -> None:
    if policy and policy["require_receipt"] and not await upload_service.receipt_exists(receipt_url):
        raise ValidationError("Foto struk wajib dilampirkan untuk pengeluaran kas kecil toko ini", field="receipt_url")


# ───────────────────────────── pemberitahuan ─────────────────────────────

async def enqueue_waiting(doc: dict, *, user: dict) -> list[str]:
    """Kabari penyetuju (pemegang KEDUA izin, toko dalam lingkupnya, bukan pembuatnya). Dipanggil di dalam transaksi."""
    both = [{u["id"]: u for u in await users_with_any_perm([p], projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})}
            for p in APPROVER_PERMS]
    outlet = await get_db().outlets.find_one({"id": doc["outlet_id"]}, {"_id": 0, "name": 1}) or {}
    kind = {"purchase": "pengeluaran", "replenish": "isi ulang", "adjustment": "penyesuaian"}[doc["type"]]
    body = ". ".join([f"{rp(cents_to_float(read_cents(doc, 'amount')))} · {doc.get('description') or '-'}",
                      *(doc.get("approval_reasons") or [])])
    return [await outbox.enqueue("notification.push", {
        "user_id": uid, "type": "warn", "title": f"Perlu persetujuan: {kind} kas kecil {outlet.get('name') or 'toko'}",
        "body": body, "link": "/outlet/petty-cash", "source_type": "petty_cash", "source_id": doc["id"],
    }, key=f"petty_cash:{doc['id']}:waiting:{uid}", source_type="petty_cash", source_id=doc["id"])
        for uid, u in both[0].items() if uid in both[1] and uid != user["id"] and outlet_in_scope(u, doc["outlet_id"])]


async def enqueue_decided(doc: dict, *, approved: bool, user: dict, reason: str = "") -> list[str]:
    """Kabari pembuatnya bahwa transaksinya sudah diputuskan."""
    if not doc.get("created_by") or doc["created_by"] == user["id"]:
        return []
    amount = rp(cents_to_float(read_cents(doc, "amount")))
    return [await outbox.enqueue("notification.push", {
        "user_id": doc["created_by"], "type": "done" if approved else "warn",
        "title": f"Kas kecil {amount} {'disetujui' if approved else 'ditolak'}",
        "body": f"{date_label(doc['txn_date'])} · {doc.get('description') or '-'}" + ("" if approved else f". Alasan: {reason}"),
        "link": "/outlet/petty-cash", "source_type": "petty_cash", "source_id": doc["id"],
    }, key=f"petty_cash:{doc['id']}:decided", source_type="petty_cash", source_id=doc["id"])]
