"""Idempotent startup data migrations for audit Phase 2c (B1/SSOT-05)."""
import logging

from core.db import get_db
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
    for field, default in (("deposit_status", "none"), ("deposit_amount", 0)):
        r = await db.reservations.update_many({field: {"$exists": False}}, {"$set": {field: default}})
        n = max(n, r.modified_count)
    p = await db.purchase_requests.update_many({"status": "converted_to_po"}, {"$set": {"status": "converted"}})
    # anomaly detectors emit severe/mild; old seeds wrote high/medium/low (filters & counters saw 0)
    a = 0
    for old_sev, new_sev in (("critical", "severe"), ("high", "severe"), ("medium", "mild"), ("low", "mild")):
        a += (await db.anomaly_events.update_many({"severity": old_sev}, {"$set": {"severity": new_sev}})).modified_count
    # order KDO/BDO seed lama (kdo_bdo_orders) → penyimpanan layanan KDO; ikut jalan saat startup lewat fungsi ini
    k = (await kdo_bdo_orders_to_purchase_requests())["migrated"]
    res = {"reservations": n, "purchase_requests": p.modified_count, "anomaly_events": a, "kdo_bdo_orders": k}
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
            cost = float(ln.get("unit_cost") or ln.get("unit_price") or ln.get("est_cost") or 0)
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
        items = []
        for it in t.get("items") or []:
            it = dict(it)
            if "wh_rate_unit" not in it:
                try:
                    r = float(it.get("wh_rate") or 0)
                except (TypeError, ValueError):
                    r = 0.0
                if it.get("wh_type") and 0 < r < 0.2:
                    it["wh_rate_legacy"] = it.get("wh_rate")
                    it["wh_rate"] = round(r * 100, 4)
                    items_fixed += 1
                it["wh_rate_unit"] = "percent"
            items.append(it)
        await db.payment_run_templates.update_one({"id": t["id"]}, {"$set": {"items": items}})
        tmpl_marked += 1
    pays_fixed = 0
    async for p in db.payment_requests.find({"deleted_at": None, "template_id": {"$nin": [None, ""]},
                                             "status": {"$in": _UNPAID_PAY}, "wh_type": {"$nin": [None, ""]},
                                             "wh_rate": {"$gte": 0.2, "$lte": 1},
                                             "wh_rate_legacy": {"$exists": False}},
                                            {"_id": 0, "id": 1, "amount": 1, "wh_rate": 1, "wh_amount": 1}):
        amount, r = float(p.get("amount") or 0), float(p.get("wh_rate") or 0)
        if abs(float(p.get("wh_amount") or 0) - round(amount * r, 2)) > 0.01:
            continue  # nominal diisi manual → bukan hasil tebakan; biarkan untuk ditinjau
        await db.payment_requests.update_one({"id": p["id"], "wh_rate_legacy": {"$exists": False}}, {"$set": {
            "wh_rate_legacy": p.get("wh_rate"), "wh_amount_legacy": p.get("wh_amount"),
            "wh_rate": round(r / 100, 6), "wh_amount": round(amount * r / 100, 2)}})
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
        res = await db.payment_requests.update_one({"id": p["id"], "kind": {"$exists": False}}, {"$set": missing})
        pays += res.modified_count
    out = {"legacy_weekly_marked": legacy.modified_count, "payments_normalized": pays}
    if any(out.values()):
        logger.info("payment_requests schema migration: %s", out)
    return out
