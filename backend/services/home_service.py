"""Beranda (AI-native): ringkasan "Perlu tindakan" + checklist persiapan perusahaan per pengguna.

Hanya menghitung hal yang boleh dilihat pengguna (izin & cakupan toko) — tidak ada panggilan model (gratis, cepat).
Briefing naratif dibuat agen hanya bila diminta dari Beranda.
"""
from __future__ import annotations

from core.clock import date_label, today_local
from core.db import get_db
from services import outlet_reads
from core.security import get_user_permissions, outlet_in_scope, scoped_outlet_ids

FINDING_PERMS = ("anomaly.feed.read", "finance.sales.validate", "finance.report.profit_loss", "finance.report.cashflow",
                 "executive.dashboard.read", "procurement.pr.approve", "procurement.po.approve")
SETUP_PERMS = ("admin.master_data",)


def _has(perms: set[str], need: str) -> bool:
    return "*" in perms or need in perms or any(p.startswith(need + ".") for p in perms)


async def _setup_steps(perms: set[str]) -> list[dict]:
    from services.ai import client as ai_client
    db = get_db()
    nd = {"deleted_at": None}
    gl = await db.system_settings.find_one({"key": "gl_mapping"}, {"_id": 0, "value": 1})
    steps = [
        ("brand", "Tambah brand", "Brand usaha Anda (mis. nama kafe/resto)", "/admin/master/brands",
         await db.brands.count_documents(nd) > 0),
        ("outlet", "Tambah toko", "Satu baris per toko/outlet — dasar laporan, stok & budget", "/admin/master/outlets",
         await db.outlets.count_documents(nd) > 0),
        ("coa", "Periksa Chart of Accounts", "COA standar F&B sudah disiapkan — sesuaikan bila perlu", "/admin/master/chart-of-accounts",
         await db.chart_of_accounts.count_documents(nd) > 0 and bool((gl or {}).get("value"))),
        ("bank", "Tambah rekening bank", "Rekening untuk pembayaran, penerimaan & rekonsiliasi", "/admin/master/bank-accounts",
         await db.bank_accounts.count_documents(nd) > 0),
        ("users", "Undang tim", "Buat akun & peran untuk tim (Finance, Outlet, Purchasing…)", "/admin/user-management",
         await db.users.count_documents(nd) > 1),
        ("ai", "Aktifkan Asisten AI", "Isi kunci Claude (ANTHROPIC_API_KEY) di pengaturan AI", "/ai/settings",
         bool((await ai_client.status()).get("available"))),
        ("data", "Impor data awal", "Saldo awal, item, supplier, atau penjualan — cukup unggah file di chat",
         "/ai/import", await db.items.count_documents(nd) > 0 or await outlet_reads.has_any_sales()),
    ]
    return [{"id": i, "label": label, "hint": hint, "path": path, "done": bool(done)}
            for i, label, hint, path, done in steps]


_MAX_REJECTED = 3      # laporan ditolak yang ditulis satu per satu beserta alasannya; sisanya satu baris ke daftar


async def _rejected_sales_items(user: dict, perms: set[str]) -> list[dict]:
    """Penjualan harian yang ditolak Finance dan belum diajukan ulang (M-236) — untuk toko dalam lingkup pengguna."""
    if not any(_has(perms, p) for p in ("outlet.daily_sales.submit", "outlet.daily_sales.create")):
        return []
    rows = await outlet_reads.find_sales_to_fix(outlet=scoped_outlet_ids(user))
    names = {o["id"]: o.get("name") async for o in get_db().outlets.find(
        {"id": {"$in": [r["outlet_id"] for r in rows[:_MAX_REJECTED]]}}, {"_id": 0, "id": 1, "name": 1})}
    items = []
    for r in rows[:_MAX_REJECTED]:
        reason = (r.get("rejected_reason") or "").strip()
        reason = reason if len(reason) <= 120 else reason[:119] + "…"
        items.append({"id": f"sales_rejected_{r['id']}", "count": 1, "tone": "danger",
                      "path": f"/outlet/daily-sales/{r['id']}/edit",
                      "label": f"Penjualan {date_label(r['sales_date'])} {names.get(r['outlet_id']) or 'toko'} "
                               + ("dibuka kembali Finance — perbaiki" if r.get("reopened_reason") else "ditolak — perbaiki")
                               + (f": {reason}" if reason else "")})
    rest = len(rows) - _MAX_REJECTED
    if rest > 0:
        items.append({"id": "sales_rejected_more", "label": f"{rest} laporan penjualan lain ditolak — perbaiki",
                      "count": rest, "path": "/outlet/daily-sales?status=rejected", "tone": "danger"})
    return items


async def _inventory_items(user: dict, perms: set[str]) -> list[dict]:
    """Transfer yang belum diterima toko tujuan dan batch hampir/sudah kedaluwarsa (T2-84), lewat fungsi modul persediaan."""
    items: list[dict] = []
    scope = scoped_outlet_ids(user)
    if _has(perms, "inventory.transfer.receive"):
        from services import inventory_service
        rows, _ = await inventory_service.list_transfers(outlet_ids=scope, status="in_transit", per_page=200)
        rows = [t for t in rows if outlet_in_scope(user, t.get("to_outlet_id"))
                and user["id"] not in (t.get("created_by"), t.get("sent_by"))]       # M-196: diterima orang lain
        if rows:
            path = f"/inventory/transfers/{rows[0]['id']}" if len(rows) == 1 else "/inventory/transfers"
            items.append({"id": "transfers_in_transit", "label": f"{len(rows)} kiriman dalam perjalanan ke toko Anda, belum diterima",
                          "count": len(rows), "path": path, "tone": "warning"})
    if _has(perms, "inventory.balance.read"):
        from services._inventory import batches
        exp = await batches.expiring(outlet_ids=scope, limit=1)
        if exp["total"]:
            late = f" · {exp['expired']} sudah lewat tanggal" if exp["expired"] else ""
            items.append({"id": "batches_expiring", "label": f"{exp['total']} batch stok perlu dicek kedaluwarsanya{late}",
                          "count": exp["total"], "path": "/inventory/batches", "tone": "danger" if exp["expired"] else "warning"})
    return items


async def _reservation_items(user: dict, perms: set[str]) -> list[dict]:
    """Reservasi mendatang yang menunggu konfirmasi (M-259) — bagi yang boleh mengonfirmasi, toko dalam lingkupnya."""
    from services import _reservation as reservations
    if not any(_has(perms, p) for p in reservations.MANAGE_PERMS):
        return []
    n = await reservations.pending_count(scoped_outlet_ids(user))
    return [{"id": "reservations", "label": f"{n} reservasi menunggu konfirmasi", "count": n,
             "path": f"/outlet/reservations?status=pending&date_from={today_local().isoformat()}", "tone": "warning"}] if n else []


async def summary(user: dict) -> dict:
    perms = set(await get_user_permissions(user))
    items: list[dict] = []

    by_entity: dict[str, int] = {}
    try:  # dokumen menunggu persetujuan saya — fungsi resmi yang sama dengan Pusat Persetujuan
        from services import approval_service
        counts = await approval_service.pending_counts(user)
        by_entity = counts["by_entity"]
        if counts["total"]:
            items.append({"id": "approvals", "label": f"{counts['total']} dokumen menunggu persetujuan Anda",
                          "path": "/my-approvals", "count": counts["total"], "tone": "warning"})
    except Exception:  # noqa: BLE001 — ringkasan tidak boleh menggagalkan Beranda
        pass

    ai_ok = _has(perms, "ai.agent.use")
    if ai_ok:
        from services.ai.agent.actions import count_open_for_user
        n = await count_open_for_user(user["id"])
        if n:
            items.append({"id": "ai_proposals", "label": f"{n} usulan AI menunggu persetujuan", "count": n,
                          "path": "/my-approvals?view=ai", "tone": "info"})

    # Rincian self-service — bagian dari antrean di atas (bukan query terpisah), agar angkanya selalu sama
    for et, coll, label in (("reimbursement", "reimbursements", "reimburse karyawan menunggu persetujuan"),
                            ("overtime", "overtime_requests", "lembur karyawan menunggu persetujuan")):
        n = by_entity.get(et, 0)
        if n:
            items.append({"id": coll, "label": f"{n} {label}", "count": n, "path": "/my-approvals", "tone": "warning"})

    # Pekerjaan toko, persediaan & reservasi (M-236, T2-84, M-259)
    scoped_user = {**user, "permissions": sorted(perms)}
    for build in (_rejected_sales_items, _inventory_items, _reservation_items):
        items.extend(await build(scoped_user, perms))

    if any(_has(perms, p) for p in FINDING_PERMS):
        from services._anomaly.queries import open_summary
        found = await open_summary(limit=0)
        n, severe = found["count"], found["severe"]
        if n:
            items.append({"id": "findings", "label": f"{n} temuan terbuka" + (f" · {severe} berat" if severe else ""),
                          "count": n, "path": "/executive/anomaly", "tone": "danger" if severe else "warning"})

    setup = await _setup_steps(perms) if any(_has(perms, p) for p in SETUP_PERMS) else []
    from services.ai import client as ai_client
    return {
        "perlu_tindakan": items,
        "setup": setup if setup and not all(s["done"] for s in setup) else [],
        "ai": {"izin": ai_ok, "aktif": bool((await ai_client.status()).get("available"))},
    }
