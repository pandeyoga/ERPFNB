"""Beranda (AI-native): ringkasan "Perlu tindakan" + checklist persiapan perusahaan per pengguna.

Hanya menghitung hal yang boleh dilihat pengguna (izin & cakupan toko) — tidak ada panggilan model (gratis, cepat).
Briefing naratif dibuat agen hanya bila diminta dari Beranda.
"""
from __future__ import annotations

from core.clock import today_local
from core.db import get_db
from services import outlet_reads
from core.security import get_user_permissions, scoped_outlet_ids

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

    from services import _reservation as reservations
    if any(_has(perms, p) for p in reservations.MANAGE_PERMS):        # M-259: yang boleh mengonfirmasi, toko dalam lingkupnya
        n = await reservations.pending_count(scoped_outlet_ids({**user, "permissions": list(perms)}))
        if n:
            items.append({"id": "reservations", "label": f"{n} reservasi menunggu konfirmasi", "count": n,
                          "path": f"/outlet/reservations?status=pending&date_from={today_local().isoformat()}", "tone": "warning"})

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
