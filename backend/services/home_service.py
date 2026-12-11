"""Beranda (AI-native): ringkasan "Perlu tindakan" + checklist persiapan perusahaan per pengguna.

Hanya menghitung hal yang boleh dilihat pengguna (izin & cakupan toko) — tidak ada panggilan model (gratis, cepat).
Briefing naratif dibuat agen hanya bila diminta dari Beranda.
"""
from __future__ import annotations

from core.db import get_db
from core.security import get_user_permissions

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
         "/ai/import", await db.items.count_documents(nd) > 0 or await db.daily_sales.count_documents({}) > 0),
    ]
    return [{"id": i, "label": label, "hint": hint, "path": path, "done": bool(done)}
            for i, label, hint, path, done in steps]


async def summary(user: dict) -> dict:
    perms = set(await get_user_permissions(user))
    db = get_db()
    items: list[dict] = []

    try:  # dokumen menunggu persetujuan saya (alur yang sama dengan Pusat Persetujuan)
        from routers.approvals import _build_queue_for_user
        queue = await _build_queue_for_user(user, entity_types=None, min_amount=None, outlet_only=False)
        if queue:
            items.append({"id": "approvals", "label": f"{len(queue)} dokumen menunggu persetujuan Anda",
                          "path": "/my-approvals", "count": len(queue), "tone": "warning"})
    except Exception:  # noqa: BLE001 — ringkasan tidak boleh menggagalkan Beranda
        pass

    ai_ok = _has(perms, "ai.agent.use")
    if ai_ok:
        n = await db.ai_actions.count_documents({"user_id": user["id"], "status": {"$in": ["pending", "executing"]}})
        if n:
            items.append({"id": "ai_proposals", "label": f"{n} usulan AI menunggu persetujuan", "count": n,
                          "path": "/my-approvals?view=ai", "tone": "info"})

    for perm, coll, label in (("hr.reimburse.approve", "reimbursements", "reimburse karyawan menunggu persetujuan"),
                              ("hr.overtime.approve", "overtime_requests", "lembur karyawan menunggu persetujuan")):
        if _has(perms, perm):
            n = await db[coll].count_documents({"deleted_at": None, "status": "submitted", "user_id": {"$ne": user["id"]}})
            if n:
                items.append({"id": coll, "label": f"{n} {label}", "count": n, "path": "/my-approvals", "tone": "warning"})

    if any(_has(perms, p) for p in FINDING_PERMS):
        q = {"deleted_at": None, "status": {"$in": ["open", "acknowledged", "investigating"]}}
        n = await db.anomaly_events.count_documents(q)
        severe = await db.anomaly_events.count_documents({**q, "severity": "severe"})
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
