"""Accounts Payable aging report — sumber kanonik: ap_ledgers."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from core.db import get_db, serialize
from core.clock import today_local


async def ap_aging(*, as_of: Optional[str] = None, outlet_ids: Optional[list[str]] = None) -> dict:
    """AP Aging report (vendor-level) dari ap_ledgers (SSOT per ENGINEERING_GUARDRAILS).

    ap_ledgers adalah koleksi kanonik AP — bukan goods_receipts.
    Sebelumnya ap.py membaca goods_receipts sehingga total Rp77,2jt
    tidak sesuai ap_ledgers Rp93,8jt (selisih Rp16,6jt). Fix E4.
    """
    db = get_db()
    if as_of:
        try:
            today = datetime.strptime(as_of, "%Y-%m-%d").date()
        except Exception:  # noqa: BLE001
            today = today_local()  # L-37: WIB
    else:
        today = today_local()  # L-37: WIB

    from core.money import cents_to_float, read_cents
    from services._finance.reads import ap_balance_on_sen
    bucket_keys = ["current", "d_30", "d_60", "d_90", "d_90p"]
    buckets: dict[str, int] = {k: 0 for k in bucket_keys}   # P3/F2: dijumlahkan dalam integer sen
    rows: dict[str, dict] = {}
    grand_total = 0

    vendor_names: dict[str, str] = {}
    async for v in db.vendors.find({"deleted_at": None}):
        vendor_names[v["id"]] = v.get("name", v["id"])

    q: dict = {"deleted_at": None}
    if outlet_ids is not None:   # P1-16: lingkup toko pembaca (None = Group); hutang tanpa toko = tingkat Group
        q["outlet_id"] = {"$in": list(outlet_ids)}
    past = today < today_local()   # tanggal lampau: tanpa invoice sesudahnya, pembayaran sesudahnya belum mengurangi
    async for ap in db.ap_ledgers.find(q):
        # Hanya baris yang masih outstanding (balance > 0, status bukan paid)
        balance = ap_balance_on_sen(ap, str(today)) if past else read_cents(ap, "balance")
        if balance <= 0:
            continue
        if ap.get("status") == ("cancelled" if past else "paid"):
            continue

        vendor_id = ap.get("vendor_id", "unknown")
        vendor_name = vendor_names.get(vendor_id, vendor_id)

        # Hitung hari jatuh tempo dari due_date atau invoice_date + payment_terms_days
        due_date_str = ap.get("due_date")
        if not due_date_str:
            invoice_date_str = ap.get("invoice_date")
            terms = int(ap.get("payment_terms_days") or 30)
            if invoice_date_str:
                try:
                    inv_date = datetime.strptime(invoice_date_str, "%Y-%m-%d").date()
                    from datetime import timedelta
                    due_date_str = (inv_date + timedelta(days=terms)).strftime("%Y-%m-%d")
                except Exception:  # noqa: BLE001
                    due_date_str = None

        try:
            due_date = datetime.strptime(due_date_str, "%Y-%m-%d").date() if due_date_str else today
        except Exception:  # noqa: BLE001
            due_date = today

        days_overdue = (today - due_date).days
        if days_overdue <= 0:
            b_key = "current"
        elif days_overdue <= 30:
            b_key = "d_30"
        elif days_overdue <= 60:
            b_key = "d_60"
        elif days_overdue <= 90:
            b_key = "d_90"
        else:
            b_key = "d_90p"

        buckets[b_key] += balance
        grand_total += balance

        item_entry = {
            "ap_id": ap.get("id"),
            "gr_id": ap.get("gr_id"),   # M-465: tombol Bayar di layar memilih GR ini (kosong = hutang saldo awal)
            "invoice_no": ap.get("invoice_no"),
            "invoice_date": ap.get("invoice_date"),
            "due_date": due_date_str,
            "outstanding": cents_to_float(balance),
            "days_overdue": days_overdue,
            "bucket": b_key,
            "description": ap.get("description"),
        }

        if vendor_id not in rows:
            rows[vendor_id] = {
                "vendor_id": vendor_id,
                "vendor_name": vendor_name,
                "total": 0,
                "current": 0,
                "d_30": 0,
                "d_60": 0,
                "d_90": 0,
                "d_90p": 0,
                "items": [],
            }
        rows[vendor_id]["total"] += balance
        rows[vendor_id][b_key] += balance
        rows[vendor_id]["items"].append(item_entry)

    from services.payment_service import open_payments_by_debt
    paying = {} if past else await open_payments_by_debt()
    # Payment yang belum diposting: layar tidak menawarkan "Bayar" untuk tagihan yang sedang dibayar penuh
    for it in (it for r in rows.values() for it in r["items"]):
        if hit := paying.get(it["gr_id"] or it["ap_id"]):
            it["in_payment"] = {"amount": cents_to_float(hit["sen"]), "docs": hit["docs"]}
    for r in rows.values():
        r.update({k: cents_to_float(r[k]) for k in ("total", *bucket_keys)})
    return {
        "as_of": str(today),
        "grand_total": cents_to_float(grand_total),
        "buckets": {k: cents_to_float(v) for k, v in buckets.items()},
        "rows": sorted(rows.values(), key=lambda r: -r["total"]),
        "vendor_count": len(rows),
        "source": "ap_ledgers",  # dokumen audit trail
    }


async def list_ap_ledgers(*, status: Optional[str] = None, vendor_id: Optional[str] = None, page: int = 1,
                          per_page: int = 20, user: Optional[dict] = None) -> tuple[list[dict], dict]:
    """Daftar AP ledger (Kontra Bon) terbaru dulu — GET /api/finance/ap-ledger & alias /ap-invoices (G8: dulu query di
    router). `user` → lingkup toko (`scoped_query`, P1-16: hutang toko lain / tanpa toko tidak terlihat)."""
    from core.security import scoped_query
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = status
    if vendor_id:
        q["vendor_id"] = vendor_id
    if user is not None:
        q = scoped_query(user, q)
    db = get_db()
    total = await db.ap_ledgers.count_documents(q)
    items = await db.ap_ledgers.find(q, {"_id": 0}).sort("invoice_date", -1).skip((page - 1) * per_page) \
        .limit(per_page).to_list(per_page)
    # P3/F2: `*_sen`/`_money_v` internal — tidak dikirim ke respons (core/db.serialize)
    return [serialize(x) for x in items], {"page": page, "per_page": per_page, "total": total}


async def ap_subledger_balance() -> dict:
    """Saldo buku pembantu hutang = Σ `balance` seluruh ap_ledgers hidup (definisi sama dengan kueri produksi E-37 di
    scripts/audit_impact.py). Pembanding akun kontrol GL `accounts_payable` di job data_invariants (P1-9 / L-25)."""
    from core.money import MoneyError, cents_to_float, read_cents
    total, n, negative = 0, 0, 0   # P3/F2: integer sen — buku pembantu = GL persis, saldo minus 1 sen pun terlihat
    async for ap in get_db().ap_ledgers.find({"deleted_at": None}, {"_id": 0, "balance": 1, "balance_sen": 1}):
        n += 1
        try:
            bal = read_cents(ap, "balance")
        except (MoneyError, TypeError, ValueError):
            bal = 0
        total += bal
        negative += bal < 0
    return {"balance": cents_to_float(total), "balance_sen": total, "documents": n, "negative": negative}
