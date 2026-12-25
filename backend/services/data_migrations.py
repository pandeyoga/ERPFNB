"""Idempotent startup data migrations for audit Phase 2c (B1/SSOT-05).

Semua migrasi di sini dipanggil lewat buku migrasi `core/migrations.run_migration` (L-58): tercatat di
`schema_migrations` (versi, waktu, hasil, jumlah berubah) dan dikunci antar-proses.
"""
import logging
import re
from datetime import date
from typing import Optional

from core.db import get_db
from core.money import dual
from utils.invoice_no import normalize_invoice_no

logger = logging.getLogger("aurora.migrations")


async def unify_journal_schema() -> dict:
    """B1/RPT-10/SSOT-05: every JE carries doc_no AND je_number, and a top-level outlet_id when single-outlet."""
    db = get_db()
    a = await db.journal_entries.update_many(
        {"doc_no": {"$in": [None, ""]}, "je_number": {"$nin": [None, ""]}}, [{"$set": {"doc_no": "$je_number"}}])
    b = await db.journal_entries.update_many(
        {"je_number": {"$in": [None, ""]}, "doc_no": {"$nin": [None, ""]}}, [{"$set": {"je_number": "$doc_no"}}])
    c = 0
    async for je in db.journal_entries.find({"outlet_id": {"$in": [None, ""]}, "lines.dim_outlet": {"$nin": [None, ""]}},
                                            {"id": 1, "lines.dim_outlet": 1}):
        outs = {ln.get("dim_outlet") for ln in je.get("lines", []) if ln.get("dim_outlet")}
        if len(outs) == 1:
            await db.journal_entries.update_one({"id": je["id"]}, {"$set": {"outlet_id": outs.pop()}})
            c += 1
    res = {"doc_no": a.modified_count, "je_number": b.modified_count, "outlet_id": c}
    if any(res.values()):
        logger.info("journal schema unified: %s", res)
    return res


async def customer_identity_keys() -> dict:
    """POS-05/DB-01: backfill `customers.phone_key` and enforce one member per phone/email.

    Duplicates that already exist are NOT merged automatically (points/history must be reviewed);
    they are logged and the unique index is created once they are resolved.
    """
    from core.db import _unique_or_warn
    from services.customer_service import phone_key
    db = get_db()
    await db.customers.update_many({"deleted_at": {"$exists": False}}, {"$set": {"deleted_at": None}})
    n = 0
    async for c in db.customers.find({"phone": {"$nin": [None, ""]}, "phone_key": {"$exists": False}},
                                     {"id": 1, "phone": 1}):
        await db.customers.update_one({"id": c["id"]}, {"$set": {"phone_key": phone_key(c["phone"])}})
        n += 1
    dups = [g async for g in db.customers.aggregate([
        {"$match": {"deleted_at": None, "phone_key": {"$type": "string"}}},
        {"$group": {"_id": "$phone_key", "ids": {"$push": "$id"}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}}])]
    for g in dups:
        logger.error("duplicate loyalty members for phone_key=%s ids=%s — merge required", g["_id"], g["ids"])
    await _unique_or_warn(db.customers, [("phone_key", 1)], "customers_phone_key_unique",
                          {"phone_key": {"$type": "string"}, "deleted_at": None})
    await _unique_or_warn(db.customers, [("email", 1)], "customers_email_unique",
                          {"email": {"$type": "string"}, "deleted_at": None})
    # (index unik `id` dibuat untuk semua koleksi aktif oleh core.db._ensure_identity_indexes)
    res = {"phone_key_backfilled": n, "duplicate_phone_groups": len(dups)}
    if n or dups:
        logger.info("customer identity keys: %s", res)
    return res


async def legacy_seed_field_names() -> dict:
    """UI-DATA-01/02/03: older demo seeds wrote reservations as guest_name/date/time, PRs as
    `converted_to_po` and anomalies as high/medium/low; the API and pages read customer_name/reservation_date/reservation_time and
    `converted` (procurement_service), so those rows showed blank names and an empty "Converted" tab.
    """
    db = get_db()
    renames = {"guest_name": "customer_name", "guest_phone": "customer_phone", "guest_email": "customer_email",
               "date": "reservation_date", "time": "reservation_time"}
    n = 0
    for old, new in renames.items():
        r = await db.reservations.update_many(
            {old: {"$exists": True}, new: {"$exists": False}}, {"$rename": {old: new}})
        n = max(n, r.modified_count)
    r = await db.reservations.update_many({"deposit_status": {"$exists": False}}, {"$set": {"deposit_status": "none"}})
    n = max(n, r.modified_count)
    # P3/F6 (ADR-0012): DP kosong = 0 ditulis ganda (sen + cermin rupiah)
    # money-ok: migrasi boot SEBELUM backfill `money_sen.*` (server.lifespan) — reservasi seed lama yang sama sekali tanpa
    # field DP; filter `deposit_amount_sen` akan menimpa DP lama yang belum di-backfill menjadi 0
    r = await db.reservations.update_many({"deposit_amount": {"$exists": False}}, {"$set": dual("deposit_amount", 0)})
    n = max(n, r.modified_count)
    p = await db.purchase_requests.update_many({"status": "converted_to_po"}, {"$set": {"status": "converted"}})
    # anomaly detectors emit severe/mild; old seeds wrote high/medium/low (filters & counters saw 0)
    a = 0
    for old_sev, new_sev in (("critical", "severe"), ("high", "severe"), ("medium", "mild"), ("low", "mild")):
        a += (await db.anomaly_events.update_many({"severity": old_sev}, {"$set": {"severity": new_sev}})).modified_count
    # payroll seed lama menulis `allowances: 0`, bukan daftar → `money_sen.payroll_cycles` menolak dan server tidak start
    pay = 0
    async for d in db.payroll_cycles.find({"employees.allowances": 0}, {"employees.allowances": 1}):
        fix = {f"employees.{i}.allowances": [] for i, e in enumerate(d["employees"]) if e.get("allowances") == 0}
        # money-ok: hanya mengganti angka 0 dengan daftar kosong, SEBELUM backfill `money_sen.*` mengisi `_sen`
        pay += (await db.payroll_cycles.update_one({"_id": d["_id"]}, {"$set": fix})).modified_count
    # order KDO/BDO seed lama (kdo_bdo_orders) → penyimpanan layanan KDO; ikut jalan saat startup lewat fungsi ini
    k = (await kdo_bdo_orders_to_purchase_requests())["migrated"]
    res = {"reservations": n, "purchase_requests": p.modified_count, "anomaly_events": a, "kdo_bdo_orders": k,
           "payroll_cycles": pay}
    if any(res.values()):
        logger.info("legacy seed field names normalized: %s", res)
    return res


_KDO_LEGACY = "kdo_bdo_orders"


async def kdo_bdo_orders_to_purchase_requests() -> dict:
    """B2/AK5: order KDO/BDO/FDO lama di `kdo_bdo_orders` (hanya pernah diisi seed) → `purchase_requests` ber-`source`,
    penyimpanan yang ditulis & dibaca layanan KDO (kdo_bdo_service). Idempoten: id PR deterministik dari id lama +
    penanda `migrated_from`/`legacy_id`; dokumen lama TIDAK dihapus, hanya ditandai `migrated_to`/`migrated_at`.

    Status: order KDO asli sengaja masuk alur PR (persetujuan → PO, realisasi budget toko). Dokumen lama sudah
    selesai di luar mesin itu (tanpa approval_chain/PO), jadi diberi status `closed` (status asli di `legacy_status`)
    agar tidak muncul sebagai PR menunggu persetujuan, PR siap jadi PO, draft KDO "menunggu", atau realisasi budget.
    """
    import uuid
    from datetime import datetime, timezone
    from services import kdo_bdo_service

    db = get_db()
    now = datetime.now(timezone.utc).isoformat()
    items: dict[str, str] = {}
    outlets: dict[str, str | None] = {}
    migrated = skipped = 0
    async for old in db[_KDO_LEGACY].find({"migrated_to": {"$exists": False}, "migration_skipped": {"$exists": False}}):
        lid = str(old.get("id") or old["_id"])
        kind = str(old.get("kind") or old.get("source") or "").strip().lower()
        if kind not in kdo_bdo_service.KINDS:  # ditandai agar tidak dicatat ulang tiap startup
            logger.warning("kdo_bdo_orders %s: jenis %r tidak dikenal — dilewati", lid, old.get("kind"))
            await db[_KDO_LEGACY].update_one({"_id": old["_id"]}, {"$set": {"migration_skipped": f"jenis {old.get('kind')!r}"}})
            skipped += 1
            continue
        oid = old.get("outlet_id")
        if oid and oid not in outlets:
            o = await db.outlets.find_one({"id": oid}, {"brand_id": 1})
            outlets[oid] = (o or {}).get("brand_id")
        lines = []
        for ln in old.get("lines") or []:
            iid = ln.get("item_id")
            if iid and iid not in items:
                it = await db.items.find_one({"id": iid}, {"name": 1})
                items[iid] = (it or {}).get("name") or ""
            cost = float(ln.get("unit_cost") or ln.get("unit_price") or ln.get("est_cost") or 0)  # money-ok: harga satuan (tarif ADR-0004) disalin apa adanya
            lines.append({"item_id": iid, "name": ln.get("name") or ln.get("item_name") or items.get(iid, ""),
                          "qty": float(ln.get("qty") or 0), "unit": ln.get("unit") or "pcs",
                          "unit_cost": cost, "est_cost": cost, "note": ln.get("note") or ln.get("notes") or None})
        req_date = old.get("req_date") or old.get("request_date") or str(old.get("created_at") or now)[:10]
        pr_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{_KDO_LEGACY}:{lid}"))
        doc = {
            "id": pr_id,
            "doc_no": old.get("doc_no") or f"{kind.upper()}-{lid[:8]}",
            "requester_user_id": old.get("requested_by") or old.get("created_by"),
            "outlet_id": oid,
            "brand_id": old.get("brand_id") or outlets.get(oid),
            "request_date": req_date,
            "needed_by": old.get("needed_by"),
            "source": kind,
            "lines": lines,
            "notes": old.get("notes"),
            "status": "closed",
            "legacy_status": old.get("status"),
            "approval_chain": [],
            "approved_by": old.get("approved_by"),
            "approved_at": old.get("approved_at"),
            "submitted_at": old.get("submitted_at"),
            "converted_to_po_ids": [],
            "created_at": old.get("created_at") or now,
            "updated_at": now,
            "deleted_at": old.get("deleted_at"),
            "created_by": old.get("created_by") or "system:data_migrations",
            "migrated_from": _KDO_LEGACY,
            "legacy_id": lid,
            "migrated_at": now,
        }
        res = await db.purchase_requests.update_one({"id": pr_id}, {"$setOnInsert": doc}, upsert=True)
        if res.upserted_id is not None:
            migrated += 1
        await db[_KDO_LEGACY].update_one({"_id": old["_id"]}, {"$set": {"migrated_to": pr_id, "migrated_at": now}})
    res = {"migrated": migrated, "skipped": skipped}
    if migrated or skipped:
        logger.info("kdo_bdo_orders → purchase_requests: %s", res)
    return res


async def backfill_invoice_no_norm(db) -> dict:
    """Isi `invoice_no_norm` untuk data lama (idempoten; dijalankan SEBELUM index unik dibuat)."""
    res = {}
    for coll in ("goods_receipts", "ap_ledgers"):
        n = 0
        async for d in db[coll].find({"invoice_no": {"$type": "string", "$ne": ""}}, {"id": 1, "invoice_no": 1, "invoice_no_norm": 1}):
            norm = normalize_invoice_no(d.get("invoice_no"))
            if d.get("invoice_no_norm") != norm:
                await db[coll].update_one({"_id": d["_id"]}, {"$set": {"invoice_no_norm": norm}})
                n += 1
        res[coll] = n
    return res


async def backfill_ar_invoice_no_norm(db) -> int:
    """L-36 / A1-23 (E-39): isi `ar_invoices.invoice_no_norm` data lama (idempoten; SEBELUM index unik dibuat)."""
    n = 0
    async for d in db.ar_invoices.find({"invoice_no": {"$type": "string", "$ne": ""}},
                                       {"id": 1, "invoice_no": 1, "invoice_no_norm": 1}):
        norm = normalize_invoice_no(d.get("invoice_no"))
        if d.get("invoice_no_norm") != norm:
            await db.ar_invoices.update_one({"_id": d["_id"]}, {"$set": {"invoice_no_norm": norm}})
            n += 1
    return n


async def duplicate_groups(db, coll: str, statuses: list[str]) -> list[dict]:
    """Kelompok (vendor, nomor ternormalisasi) kembar di dokumen aktif — dilaporkan, TIDAK digabung otomatis."""
    groups: dict[tuple, list[str]] = {}
    async for d in db[coll].find({"invoice_no_norm": {"$type": "string"}, "status": {"$in": statuses}, "deleted_at": None},
                                 {"id": 1, "vendor_id": 1, "invoice_no_norm": 1}):
        groups.setdefault((d.get("vendor_id"), d["invoice_no_norm"]), []).append(d["id"])
    return [{"vendor_id": k[0], "invoice_no_norm": k[1], "ids": v} for k, v in groups.items() if len(v) > 1]


# Rahasia yang mungkin tersimpan di entri audit lama (sebelum redaksi di core/audit.py). Hanya level atas before/after:
# begitulah bentuk tulisan lama (`after=serialize(doc)`, mis. create user → `after.password_hash`).
_AUDIT_SECRET_KEYS = ("password_hash", "hashed_password", "password", "pin_hash", "code_hash", "otp_hash", "token_hash",
                      "access_token", "refresh_token", "mfa_secret", "totp_secret")


async def redact_audit_log_secrets() -> dict:
    """P0-2 (audit data 2026-12-12, S-02 / E-04): `$unset` hash/rahasia yang sudah tersimpan di `audit_log`.

    Idempoten: jalan kedua tidak mengubah apa pun. Satu `update_many` (satu kali pindai koleksi) per startup.
    """
    db = get_db()
    paths = [f"{side}.{k}" for side in ("before", "after") for k in _AUDIT_SECRET_KEYS]
    res = await db.audit_log.update_many({"$or": [{p: {"$exists": True}} for p in paths]},
                                         {"$unset": {p: "" for p in paths}})
    out = {"modified": res.modified_count}
    if res.modified_count:
        logger.warning("audit_log: %d entri lama berisi hash/rahasia dibersihkan (S-02)", res.modified_count)
    return out


_UNPAID_PAY = ["draft", "submitted", "awaiting_approval", "approved"]


async def withholding_rate_units() -> dict:
    """P0-6 (L-04; A1-03/R4-25/E-07): satu satuan tarif PPh potong — item template = PERSEN, Payment Request = pecahan.

    Dulu satuan ditebak dari besarnya angka (≤ 1 → pecahan): item template 0,5 % / 1 % (diketik persen di UI) menjadi PAY
    50 % / 100 %. Migrasi idempoten (nilai lama disimpan di `*_legacy`):
    - item template ber-PPh tanpa `wh_rate_unit` dengan 0 < tarif < 0,2 → ditulis klien sebagai pecahan (0,02) → ×100
      (tidak ada tarif PPh 23/4(2) < 0,2 %); semua item ditandai `wh_rate_unit="percent"`;
    - PAY dari template yang BELUM dibayar dengan tarif tersimpan 0,2–1 dan `wh_amount == amount × tarif` (hasil tebakan
      lama) → tarif/100 dan nominal PPh dihitung ulang. PAY yang sudah dibayar TIDAK diubah (sudah berjurnal) — diukur
      oleh `scripts/audit_impact.py` E-07 untuk koreksi manual.
    """
    db = get_db()
    items_fixed = tmpl_marked = 0
    async for t in db.payment_run_templates.find({"items": {"$elemMatch": {"wh_rate_unit": {"$exists": False}}}},
                                                 {"_id": 0, "id": 1, "items": 1}):
        # Hanya field tarif/satuan per baris (`items.<i>.wh_*`) yang ditulis: migrasi ini jalan SEBELUM backfill
        # `money_sen.*`, jadi menulis ulang larik `items` lama (nominal tanpa `amount_sen`) ditolak penjaga cermin
        # (`core/money_guard.py`) — dulu galatnya ditelan server.lifespan dan tarif baru benar sesudah boot kedua.
        sets: dict = {}
        # bersyarat isi yang dibaca (jumlah baris, tarif, belum bersatuan): larik yang diganti di tengah jalan → dilewati
        flt: dict = {"id": t["id"], "items": {"$size": len(t.get("items") or [])}}
        fixed = 0
        for i, it in enumerate(t.get("items") or []):
            if "wh_rate_unit" in it:
                continue
            try:
                r = float(it.get("wh_rate") or 0)
            except (TypeError, ValueError):
                r = 0.0
            if it.get("wh_type") and 0 < r < 0.2:
                sets[f"items.{i}.wh_rate_legacy"] = it.get("wh_rate")
                sets[f"items.{i}.wh_rate"] = round(r * 100, 4)
                fixed += 1
            sets[f"items.{i}.wh_rate_unit"] = "percent"
            flt[f"items.{i}.wh_rate_unit"] = {"$exists": False}
            flt[f"items.{i}.wh_rate"] = it.get("wh_rate")
        # money-ok: `sets` hanya `items.<i>.wh_rate`/`wh_rate_unit`/`wh_rate_legacy` (tarif & satuan), bukan nominal
        res = await db.payment_run_templates.update_one(flt, {"$set": sets})
        if not res.modified_count:
            continue
        items_fixed += fixed
        tmpl_marked += 1
    pays_fixed = 0
    async for p in db.payment_requests.find({"deleted_at": None, "template_id": {"$nin": [None, ""]},
                                             "status": {"$in": _UNPAID_PAY}, "wh_type": {"$nin": [None, ""]},
                                             "wh_rate": {"$gte": 0.2, "$lte": 1},
                                             "wh_rate_legacy": {"$exists": False}},
                                            {"_id": 0, "id": 1, "amount": 1, "amount_sen": 1, "wh_rate": 1,
                                             "wh_amount": 1, "wh_amount_sen": 1}):
        from core.money import apply_rate, pct, read_cents
        # nominal dari `*_sen` bila ada (P4 / G19, ADR-0015 — migrasi ini juga jalan sesudah backfill sen), selain itu
        # data lama: nominal rupiah apa adanya (perilaku awal) → sen; r = tarif (rasio), bukan nominal
        amount_c, r = read_cents(p, "amount"), float(p.get("wh_rate") or 0)
        if abs(read_cents(p, "wh_amount") - apply_rate(amount_c, repr(r))) > 1:   # > 1 sen
            continue  # nominal diisi manual → bukan hasil tebakan; biarkan untuk ditinjau
        await db.payment_requests.update_one({"id": p["id"], "wh_rate_legacy": {"$exists": False}}, {"$set": {
            "wh_rate_legacy": p.get("wh_rate"), "wh_amount_legacy": p.get("wh_amount"),
            "wh_rate": round(r / 100, 6), **dual("wh_amount", pct(amount_c, repr(r)))}})
        pays_fixed += 1
    res = {"template_items_converted": items_fixed, "templates_marked": tmpl_marked,
           "payment_requests_fixed": pays_fixed}
    if items_fixed or pays_fixed:
        logger.warning("withholding rate units migrated: %s", res)
    return res


async def _lowercase_emails(db, coll: str) -> tuple[int, list[str]]:
    """Email → huruf kecil tanpa spasi; bentrok (kembar setelah dinormalkan) dilaporkan, TIDAK digabung otomatis."""
    from pymongo.errors import DuplicateKeyError
    fixed, clashes = 0, []
    async for d in db[coll].find({"email": {"$type": "string"}}, {"_id": 0, "id": 1, "email": 1, "deleted_at": 1}):
        norm = d["email"].strip().lower() or None
        if norm == d["email"]:
            continue
        if norm and await db[coll].find_one({"email": norm, "deleted_at": None, "id": {"$ne": d["id"]}}, {"_id": 1}) \
                and d.get("deleted_at") is None:
            clashes.append(d["id"])
            continue
        try:
            await db[coll].update_one({"id": d["id"]}, {"$set": {"email": norm}})
            fixed += 1
        except DuplicateKeyError:
            clashes.append(d["id"])
    return fixed, clashes


async def employee_identity() -> dict:
    """P1-4 (L-17 / L-46; kueri E-24, E-52): identitas orang satu definisi. Idempoten, aman diulang tiap startup.

    1. Email `users` & `employees` dinormalkan (huruf kecil, trim); kembar dilaporkan (log ERROR), tidak digabung.
    2. Index unik parsial `employees.user_id` & `employees.email` (lewat `_unique_or_warn`: data lama kembar →
       INDEX_FAILURES, startup tetap jalan).
    3. Cuti lama ber-`employee_id` = `users.id` → `employees.id` karyawan tertaut (+ outlet dari data karyawan).
       Cuti yang akunnya tidak tertaut dibiarkan & dihitung (`leave_unlinked`) untuk ditautkan HR.
    """
    from core.db import _unique_or_warn
    from services.self_service import employee_of
    db = get_db()
    u_fixed, u_clash = await _lowercase_emails(db, "users")
    e_fixed, e_clash = await _lowercase_emails(db, "employees")
    for coll, ids in (("users", u_clash), ("employees", e_clash)):
        if ids:
            logger.error("%s: email kembar setelah dinormalkan (huruf besar/kecil) ids=%s — gabungkan manual", coll, ids)
    dup_links = [g async for g in db.employees.aggregate([
        {"$match": {"deleted_at": None, "user_id": {"$type": "string"}}},
        {"$group": {"_id": "$user_id", "ids": {"$push": "$id"}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}}])]
    for g in dup_links:
        logger.error("employees: akun %s tertaut ke >1 karyawan %s — tautkan ulang di Master Karyawan", g["_id"], g["ids"])
    await _unique_or_warn(db.employees, [("user_id", 1)], "employees_user_id_unique",
                          {"user_id": {"$type": "string"}, "deleted_at": None})
    await _unique_or_warn(db.employees, [("email", 1)], "employees_email_unique",
                          {"email": {"$type": "string"}, "deleted_at": None})

    mapped = unlinked = 0
    emp_ids = {e["id"] async for e in db.employees.find({}, {"_id": 0, "id": 1})}
    users: dict[str, dict | None] = {}
    async for lr in db.leave_requests.find({"employee_id": {"$type": "string"}}, {"_id": 0, "id": 1, "employee_id": 1,
                                                                                  "outlet_id": 1}):
        ref = lr["employee_id"]
        if ref in emp_ids:
            continue
        if ref not in users:
            u = await db.users.find_one({"id": ref}, {"_id": 0, "id": 1, "email": 1})
            users[ref] = await employee_of(u) if u else None
        emp = users[ref]
        if not emp:
            unlinked += 1
            continue
        upd = {"employee_id": emp["id"], "employee_id_legacy": ref}
        if not lr.get("outlet_id") and emp.get("outlet_id"):
            upd["outlet_id"] = emp["outlet_id"]
        await db.leave_requests.update_one({"id": lr["id"], "employee_id": ref}, {"$set": upd})
        mapped += 1
    res = {"users_email_normalized": u_fixed, "employees_email_normalized": e_fixed,
           "email_clashes": len(u_clash) + len(e_clash), "duplicate_user_links": len(dup_links),
           "leave_mapped": mapped, "leave_unlinked": unlinked}
    if any(res.values()):
        logger.info("employee identity migration: %s", res)
    return res


async def payment_request_schema() -> dict:
    """P2-2 / L-40 (audit data 2026-12-12; E-40 / A1-24): satu skema `payment_requests` (idempoten).

    - Bentuk lama mingguan (`period_week` + `items[]`, modul dipensiunkan P0-04) → `kind="legacy_weekly_pr"`. TIDAK
      dikonversi menjadi Payment: tidak punya akun debit (`gl_debit_id`) & rekening, banyak vendor dalam satu dokumen, dan
      "paid"-nya dulu tanpa jurnal — membuat Payment otomatis berisiko pembayaran ganda. Dokumen itu hanya-baca di
      /api/finance/payment-requests; alur Payment, antrean approval & payment run menolaknya (`core.enums.payment_only`).
    - Payment tanpa `kind` (dibuat sebelum P2-2; dari template dulu tanpa `ap_ledger_id`/`invoice_date`/`notes`/
      `attachments`/`tax_detail_id`) → `kind="payment"` + field kanonis yang hilang diisi nilai bawaan
      (`payment_service.PAY_DEFAULTS`). Nilai yang sudah ada tidak diubah; status tidak disentuh.
    """
    from core.enums import PayKind
    from services.payment_service import PAY_DEFAULTS
    db = get_db()
    legacy = await db.payment_requests.update_many(
        {"kind": {"$exists": False},
         "$or": [{"period_week": {"$exists": True}}, {"items": {"$exists": True}, "gl_debit_id": {"$exists": False}}]},
        {"$set": {"kind": PayKind.LEGACY_WEEKLY}})
    pays = 0
    async for p in db.payment_requests.find({"kind": {"$exists": False}}, {"_id": 0}):
        missing = {k: (list(v) if isinstance(v, list) else v) for k, v in PAY_DEFAULTS.items() if k not in p}
        missing["kind"] = PayKind.PAYMENT
        from core.money import dual
        for f in ("amount", "wh_amount"):   # P3/F2: nominal bawaan 0 ditulis ganda (sen + cermin)
            if f in missing:
                missing.update(dual(f, 0))
        # money-ok: nominal bawaan (amount/wh_amount = 0) ditulis lewat dual di atas
        res = await db.payment_requests.update_one({"id": p["id"], "kind": {"$exists": False}}, {"$set": missing})
        pays += res.modified_count
    out = {"legacy_weekly_marked": legacy.modified_count, "payments_normalized": pays}
    if any(out.values()):
        logger.info("payment_requests schema migration: %s", out)
    return out


# ── P2-1 (L-37 / E-59, KTR-TANGGAL; L-40 / E-74) — format waktu kanonik & kode akun baris jurnal ────────────────────
# Dijalankan sekali per versi lewat buku migrasi (core/migrations.py, mode `once`); naikkan versi untuk mengulang.
TIME_FORMATS_VERSION = 1
JOURNAL_COA_CODES_VERSION = 1

# koleksi → (field stempel waktu, field tanggal bisnis). Sumber: kueri KTR-TANGGAL (scripts/audit_impact.py DATE_SPEC),
# field yang dipakai query rentang/urutan, + stempel naif lama (_bank_recon `reconciled_at`/`updated_at`, riwayat job).
# Hanya koleksi berformat TEKS ISO (koleksi BSON Date seperti loyalty/CMS tidak disentuh). audit_log tidak ikut: satu
# penulis (core/audit.py) yang sejak awal kanonik — pindai penuh koleksi besar tanpa manfaat.
TIME_FORMAT_SPEC: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "journal_entries": (("created_at", "updated_at", "posted_at", "reconciled_at"), ("entry_date",)),
    "ar_invoices": (("created_at", "updated_at"), ("invoice_date", "due_date")),
    "ar_receipts": (("created_at",), ("receipt_date",)),
    "ap_ledgers": (("created_at", "updated_at"), ("invoice_date", "due_date")),
    "goods_receipts": (("created_at", "updated_at"), ("receive_date", "invoice_date")),
    "purchase_orders": (("created_at", "updated_at"), ("order_date",)),
    "payment_requests": (("created_at", "updated_at", "reconciled_at"), ("request_date", "payment_date")),
    "daily_sales": (("created_at", "updated_at", "submitted_at"), ("sales_date",)),
    "petty_cash_transactions": (("created_at",), ("txn_date",)),
    "urgent_purchases": (("created_at",), ("purchase_date",)),
    "inventory_movements": (("created_at",), ("movement_date",)),
    "adjustments": (("created_at",), ("adjustment_date",)),
    "leave_requests": (("created_at",), ("start_date", "end_date")),
    "payroll_cycles": (("created_at",), ("payroll_date",)),
    "employees": (("created_at", "updated_at"), ("join_date",)),
    "credit_notes": (("created_at",), ("date",)),
    "cash_vouchers": (("created_at",), ("date",)),
    "reimbursements": (("created_at",), ("date",)),
    "overtime_requests": (("created_at",), ("date",)),
    "vouchers": (("created_at",), ("issue_date",)),
    "fixed_assets": (("created_at",), ("purchase_date",)),
    "bank_recon_sessions": (("created_at", "updated_at", "committed_at"), ()),
    "scheduler_runs": (("ran_at",), ()),
    "job_applications": (("created_at", "updated_at"), ()),   # routers/hr.py dulu menulis updated_at BSON Date
}
# Koleksi yang stempelnya BSON Date (domain loyalty/CRM: customer_service, kueri CRM `$gte datetime`/`$dateToString`):
# teks ISO di sana tidak pernah cocok dengan batas datetime → dinormalkan ke BSON Date (member dari reservasi).
BSON_STAMP_SPEC: dict[str, tuple[str, ...]] = {"customers": ("created_at", "updated_at")}

# Sudah kanonik: stempel UTC ber-offset +00:00, tanggal saja, atau kosong (tanggal saja di field stempel dibiarkan).
_CANON_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00|\d{4}-\d{2}-\d{2}|)$")
_CANON_DAY = re.compile(r"^(\d{4}-\d{2}-\d{2}|)$")
_ISO_DAY_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_MONTH_ONLY = re.compile(r"^\d{4}-\d{1,2}$")
_YMD_LOOSE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")


def _noncanonical(field: str, pattern) -> list[dict]:
    return [{field: {"$type": "date"}}, {field: {"$type": "string", "$not": pattern}}]


def _business_day(value) -> tuple[Optional[date], Optional[str]]:
    """(tanggal bisnis baru, tanggal lama 'YYYY-MM-DD' seperti yang dibaca query teks — None bila tidak pernah cocok)."""
    from datetime import date as _date, datetime as _datetime

    from core.clock import as_utc, local_date_of
    if isinstance(value, _datetime):            # BSON Date di field teks: tidak pernah cocok dengan batas teks
        return local_date_of(as_utc(value)), None
    if not isinstance(value, str) or not value.strip():
        return None, None
    s = value.strip()
    m = _ISO_DAY_PREFIX.match(s)
    old = None
    if m:
        try:
            old = _date.fromisoformat(m.group(1)).isoformat()
        except ValueError:
            old = None
    d = local_date_of(s)                        # ISO ber-zona → WIB; naif/tanggal saja → apa adanya
    loose = _YMD_LOOSE.match(s)                 # "2026-1-5" (tanpa nol di depan; FIN-10)
    if d is None and loose:
        try:
            d = _date(int(loose.group(1)), int(loose.group(2)), int(loose.group(3)))
        except ValueError:
            d = None
    elif d is None and not _MONTH_ONLY.match(s):  # "2026-11" (bulan saja) ambigu → dilaporkan, tidak ditebak
        from services.smart_import.parsing import parse_date
        try:
            d = parse_date(s, "DMY")            # 05/11/2026, 2026/11/05, 2026-1-5, 5 Nov 2026 (urutan Indonesia)
        except Exception:  # noqa: BLE001
            d = None
    return d, old


async def normalize_time_formats(*, dry_run: bool = False) -> dict:
    """P2-1 (L-37 / E-59; KP-27): format waktu non-kanonik di koleksi teks ISO → format kanonik `core/clock.py`.

    - Stempel waktu (`created_at`, `updated_at`, `*_at`): teks naif (tulisan server lama, dianggap UTC — kontainer),
      ber-`Z`, ber-offset lain (+07:00), BSON Date, atau `YYYY-MM-DD HH:MM:SS` → `2026-11-30T17:30:00+00:00`
      (`to_utc_iso`). Instan tidak berubah, hanya teksnya — perbandingan/urutan teks jadi benar.
    - Tanggal bisnis (`*_date`, `date`): timestamp (ber-zona → tanggal WIB), BSON Date (UTC → WIB), atau non-ISO
      (`05/11/2026` urutan hari-bulan, `2026-1-5`) → `YYYY-MM-DD`. DILEWATI (dihitung `skipped_period`) bila
      periode baru tertutup/terkunci, pindah ke periode lain dari teks lama, atau beda dengan field `period` dokumen —
      periode yang sudah dilaporkan tidak diubah; koreksi lewat jurnal di periode berjalan (keputusan pemilik).
    - Tak terbaca (mis. bulan saja `2026-11`) dibiarkan & dihitung `unparsed`. Tabrakan index unik → `conflicts`.
    Idempoten: dokumen kanonik tidak tersentuh; update bersyarat nilai lama (aman dari tulisan bersamaan).
    """
    from pymongo.errors import DuplicateKeyError

    from core.clock import parse_instant, to_utc_iso
    from services._period.guards import is_period_locked

    db = get_db()
    closed: dict[str, bool] = {}

    async def is_closed(period: str) -> bool:
        if period not in closed:
            info = await is_period_locked(period)
            closed[period] = bool(info.get("closed") or info.get("locked"))
        return closed[period]

    total = {"changed": 0, "stamp": 0, "date": 0, "skipped_period": 0, "unparsed": 0, "conflicts": 0}
    per: dict[str, dict] = {}
    for coll, (stamps, days) in TIME_FORMAT_SPEC.items():
        ors = [c for f in stamps for c in _noncanonical(f, _CANON_STAMP)] + \
              [c for f in days for c in _noncanonical(f, _CANON_DAY)]
        proj = {f: 1 for f in (*stamps, *days, "period")}
        cnt = {"docs": 0, "stamp": 0, "date": 0, "skipped_period": 0, "unparsed": 0, "conflicts": 0}
        async for doc in db[coll].find({"$or": ors}, proj):
            sets: dict = {}
            for f in stamps:
                v = doc.get(f)
                if v is None or (isinstance(v, str) and _CANON_STAMP.match(v)):
                    continue
                new = to_utc_iso(v)
                if new is None:
                    cnt["unparsed"] += 1
                elif new != v:
                    sets[f] = new
                    cnt["stamp"] += 1
            for f in days:
                v = doc.get(f)
                if v is None or (isinstance(v, str) and _CANON_DAY.match(v)):
                    continue
                d, old = _business_day(v)
                if d is None:
                    cnt["unparsed"] += 1
                    continue
                new, period = d.isoformat(), d.isoformat()[:7]
                doc_period = doc.get("period") if isinstance(doc.get("period"), str) else None
                if (old and old[:7] != period) or (doc_period and doc_period != period) or await is_closed(period):
                    cnt["skipped_period"] += 1
                    continue
                if new != v:
                    sets[f] = new
                    cnt["date"] += 1
            if not sets:
                continue
            if dry_run:
                cnt["docs"] += 1
                continue
            try:  # bersyarat nilai lama: tulisan bersamaan menang, migrasi tidak menimpa
                r = await db[coll].update_one({"_id": doc["_id"], **{f: doc.get(f) for f in sets}}, {"$set": sets})
                cnt["docs"] += r.modified_count
            except DuplicateKeyError:  # mis. daily_sales (toko, tanggal) unik → sudah ada dokumen di tanggal itu
                cnt["conflicts"] += 1
                logger.error("normalize_time_formats: %s %s bentrok index unik — dibiarkan", coll, doc.get("_id"))
        if any(cnt.values()):
            per[coll] = cnt
            total["changed"] += cnt["docs"]
            for k in ("stamp", "date", "skipped_period", "unparsed", "conflicts"):
                total[k] += cnt[k]
    for coll, stamps in BSON_STAMP_SPEC.items():
        cnt = {"docs": 0, "stamp": 0, "unparsed": 0}
        async for doc in db[coll].find({"$or": [{f: {"$type": "string"}} for f in stamps]}, {f: 1 for f in stamps}):
            sets = {}
            for f in stamps:
                v = doc.get(f)
                if not isinstance(v, str):
                    continue
                inst = parse_instant(v)
                if inst is None:
                    cnt["unparsed"] += 1 if v else 0
                    continue
                sets[f] = inst
                cnt["stamp"] += 1
            if not sets:
                continue
            if dry_run:
                cnt["docs"] += 1
                continue
            r = await db[coll].update_one({"_id": doc["_id"], **{f: doc.get(f) for f in sets}}, {"$set": sets})
            cnt["docs"] += r.modified_count
        if any(cnt.values()):
            per[coll] = cnt
            total["changed"] += cnt["docs"]
            total["stamp"] += cnt["stamp"]
            total["unparsed"] += cnt["unparsed"]
    res = {**total, "dry_run": dry_run, "per_collection": per}
    if any(total.values()):
        logger.warning("format waktu dinormalkan (P2-1): %s", res)
    return res


async def backfill_journal_coa_codes(*, dry_run: bool = False) -> dict:
    """L-40 / E-74 (B-19): baris jurnal tanpa `coa_code` (representasi campur: laporan/ekspor per kode akun kehilangan
    baris itu) → kode & nama dari `chart_of_accounts` lewat `coa_id`. Nominal tidak berubah. Jurnal di periode
    tertutup/terkunci DILEWATI (`skipped_period`); `coa_id` tak dikenal dihitung `unknown_coa`. Idempoten; update
    bersyarat per baris (coa_id sama & coa_code masih kosong). Penulis baru: `_journal/_common._post_journal`."""
    from core.clock import period_of
    from services._period.guards import is_period_locked

    db = get_db()
    coa = {c["id"]: c async for c in db.chart_of_accounts.find({}, {"_id": 0, "id": 1, "code": 1, "name": 1})}
    closed: dict[str, bool] = {}
    res = {"changed": 0, "lines": 0, "skipped_period": 0, "unknown_coa": 0, "dry_run": dry_run}
    async for je in db.journal_entries.find({"lines": {"$elemMatch": {"coa_code": {"$in": [None, ""]}}}},
                                            {"_id": 1, "lines": 1, "period": 1, "entry_date": 1}):
        period = je.get("period") if isinstance(je.get("period"), str) else period_of(je.get("entry_date"))
        if not period:
            res["skipped_period"] += 1
            continue
        if period not in closed:
            info = await is_period_locked(period)
            closed[period] = bool(info.get("closed") or info.get("locked"))
        if closed[period]:
            res["skipped_period"] += 1
            continue
        flt: dict = {"_id": je["_id"]}
        sets: dict = {}
        for i, ln in enumerate(je.get("lines") or []):
            if ln.get("coa_code"):
                continue
            acc = coa.get(ln.get("coa_id"))
            if not acc or not acc.get("code"):
                res["unknown_coa"] += 1
                continue
            flt.update({f"lines.{i}.coa_id": ln.get("coa_id"), f"lines.{i}.coa_code": {"$in": [None, ""]}})
            sets[f"lines.{i}.coa_code"] = acc["code"]
            if not ln.get("coa_name") and acc.get("name"):
                sets[f"lines.{i}.coa_name"] = acc["name"]
        if not sets:
            continue
        n = sum(1 for k in sets if k.endswith(".coa_code"))
        if dry_run:
            res["changed"] += 1
            res["lines"] += n
            continue
        # money-ok: `sets` hanya `lines.<i>.coa_code`/`coa_name` (kode & nama akun), tidak menyentuh dr/cr maupun *_sen
        r = await db.journal_entries.update_one(flt, {"$set": sets})
        if r.modified_count:
            res["changed"] += 1
            res["lines"] += n
    if res["changed"] or res["skipped_period"] or res["unknown_coa"]:
        logger.warning("baris jurnal tanpa coa_code (E-74): %s", res)
    return res
