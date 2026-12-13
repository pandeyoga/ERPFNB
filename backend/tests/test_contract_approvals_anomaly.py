"""Tes kontrak "satu angka, satu fungsi" (audit skema data 11 Des 2026, AK1 + AK2).

Data dibuat HANYA lewat fungsi produsen asli; setiap konsumen wajib menampilkan angka yang sama:
- B4 persetujuan tertunda: voucher kas di atas ambang + pemindahan dana (cash_bank_service) → Pusat Persetujuan
  (/queue, /counts, /pending) == Beranda == Briefing harian == Digest Owner (+ notifikasi in-app) == jadwal laporan.
- B3 anomali: upsert_event (storage_notif) → Digest Owner (baru 24 jam) & Briefing (anomali berat terbaru) & Beranda.
- B10 permintaan tambahan budget toko: create_increase_request → pengguna aktif yang memegang
  outlet_budget.approve_increase LEWAT PERAN menerima notifikasi.
Tanpa jaringan (mongomock); model AI di-stub (tidak ada panggilan Anthropic).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["contract"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    # Eksternal saja yang di-stub: model AI (briefing memakai teks deterministik)
    from services.ai import client as ai_client

    async def _no_ai():
        return False

    async def _no_ask(*a, **k):  # pragma: no cover — tidak boleh terpanggil
        raise AssertionError("panggilan model AI tidak boleh terjadi di tes kontrak")

    monkeypatch.setattr(ai_client, "is_available", _no_ai)
    monkeypatch.setattr(ai_client, "ask", _no_ask)
    return mdb


STAFF_PERMS = ["finance.cash_bank.read", "finance.voucher.create", "finance.voucher.approve"]
STAFF = {"id": "u-kasir", "email": "kasir@contoh.com", "full_name": "Kasir", "status": "active", "deleted_at": None,
         "outlet_ids": ["*"], "role_ids": ["r-kasir-test"], "permissions": STAFF_PERMS}
FM = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [],
      "permissions": ["finance.cash_bank.read", "finance.cash_bank.manage", "finance.voucher.create",
                      "finance.voucher.approve", "finance.voucher.approve_high"]}


async def _setup(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345", full_name="Pak Owner")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-kasir-test", "code": "KASIR_TEST", "permissions": STAFF_PERMS,
                               "deleted_at": None})
    await db.users.insert_one({k: v for k, v in STAFF.items() if k != "permissions"})
    owner = await db.users.find_one({"email": "owner@contoh.com"}, {"_id": 0})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    return owner, coa


async def _role_id(db, code: str) -> str:
    return (await db.roles.find_one({"code": code, "deleted_at": None}))["id"]


def test_pending_approvals_same_number_everywhere(db):
    """B4: angka 'menunggu persetujuan' satu sumber (antrean Pusat Persetujuan) untuk semua konsumen."""
    from routers import approvals
    from services import approval_service
    from services import cash_bank_service as cb
    from services import daily_briefing_service, home_service, owner_digest_service, report_schedule_service

    async def go():
        owner, coa = await _setup(db)
        bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                      "account_number": "123", "gl_account_id": coa["1110"]}, user=FM)
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas Toko", "type": "cash",
                                     "gl_account_id": coa["1101"]}, user=FM)
        # Produsen asli: voucher BBK di atas ambang (perlu approve_high) + pemindahan dana
        big = await cb.create_voucher({"direction": "out", "account_id": bank["id"], "date": "2026-12-04",
                                       "counterparty": "PLN",
                                       "lines": [{"coa_id": coa["5101"], "amount": 6_500_000}]}, user=STAFF)
        trf = await cb.create_transfer({"from_account_id": bank["id"], "to_account_id": kas["id"],
                                        "amount": 1_000_000, "date": "2026-12-06"}, user=STAFF)
        assert big["status"] == "submitted" and trf["status"] == "submitted"

        queue = await approval_service.build_queue(owner)
        n = len(queue)
        assert n == 2 and {q["entity_id"] for q in queue} == {big["id"], trf["id"]}

        # Router Pusat Persetujuan (perilaku tetap)
        q_env = await approvals.my_queue(entity_type=None, entity_types=None, min_amount=None, outlet_only=False,
                                         page=1, per_page=50, user=owner)
        c_env = await approvals.my_counts(entity_types=None, min_amount=None, outlet_only=False, user=owner)
        p_env = await approvals.pending_approvals_alias(entity_type=None, page=1, per_page=50, user=owner)
        assert q_env["meta"]["total"] == n and len(q_env["data"]) == n
        assert c_env["data"]["total"] == n and c_env["data"]["by_entity"]["cash_voucher"] == 1
        assert c_env["data"]["by_entity"]["fund_transfer"] == 1 and p_env["meta"]["total"] == n

        # Beranda
        home = await home_service.summary(owner)
        home_items = {x["id"]: x for x in home["perlu_tindakan"]}
        assert home_items["approvals"]["count"] == n

        # Briefing harian
        briefing = await daily_briefing_service.generate_daily_briefing(owner)
        assert briefing["highlights"]["pending_approvals"] == n
        assert any(a["type"] == "approvals" and a["title"].startswith(f"{n} ") for a in briefing["urgent_actions"])

        # Digest Owner (payload + notifikasi in-app yang benar-benar dikirim)
        digest = await owner_digest_service.build_digest_payload(owner, force_refresh=True)
        assert digest["pending_approvals"] == n
        await owner_digest_service.send_digest_to_user(owner)
        notif = await db.notifications.find_one({"user_id": owner["id"], "type": "owner_digest"})
        assert f"Pending approval {n}" in notif["body"]

        # Jadwal laporan (tanpa pengguna → semua dokumen yang menunggu, lihat docstring)
        assert await approval_service.pending_count(None) == n
        report = await report_schedule_service.build_payload("owner_daily_digest")
        assert f"Persetujuan tertunda: {n}" in report["text"]
        assert report["stats"].get("pending_approvals") == n

        # Non-super: Finance Manager (izin lewat peran) melihat voucher besar; kasir tidak (di atas ambangnya)
        await db.roles.insert_one({"id": "r-fm-test", "code": "FM_TEST", "permissions": FM["permissions"],
                                   "deleted_at": None})
        fm_user = {"id": "u-fm2", "email": "fm2@contoh.com", "full_name": "Bu FM", "status": "active",
                   "deleted_at": None, "outlet_ids": ["*"], "role_ids": ["r-fm-test"]}
        await db.users.insert_one(dict(fm_user))
        fm_n = await approval_service.pending_count(fm_user)
        assert fm_n == 2
        assert ({x["id"]: x for x in (await home_service.summary(fm_user))["perlu_tindakan"]}["approvals"]["count"]
                == fm_n)
        assert (await daily_briefing_service.generate_daily_briefing(fm_user))["highlights"]["pending_approvals"] == fm_n
        assert (await owner_digest_service.build_digest_payload(fm_user, force_refresh=True))["pending_approvals"] == fm_n
        kasir_q = {x["entity_id"] for x in await approval_service.build_queue(STAFF)}
        assert big["id"] not in kasir_q
    run(go())


def test_new_anomaly_reaches_digest_and_briefing(db):
    """B3: anomali yang disimpan produsen muncul di Digest Owner (24 jam) dan Briefing (anomali berat terbaru)."""
    from services import daily_briefing_service, home_service, owner_digest_service, report_schedule_service
    from services._anomaly.storage_notif import upsert_event

    async def go():
        owner, _ = await _setup(db)
        events = []
        for i in range(6):  # > batas daftar briefing (5): yang terbaru wajib tetap tampil
            events.append(await upsert_event({
                "type": "sales_deviation", "severity": "severe",
                "source_type": "daily_sales", "source_id": f"ds-{i}", "source_doc_no": f"2026-12-0{i + 1}",
                "outlet_id": "o-1", "observed_value": 1_000_000 + i, "deviation_pct": -55.0 - i,
                "period": "2026-12", "title": f"Toko Uji — Sales turun {55 + i}%",
                "message": f"Sales tervalidasi 2026-12-0{i + 1} jauh di bawah baseline (#{i}).",
            }))
        newest = events[-1]
        # Scan ulang sumber yang sama = update (bukan duplikat); tetap dihitung sekali
        await upsert_event({"type": "sales_deviation", "severity": "severe", "source_type": "daily_sales",
                            "source_id": "ds-0", "title": events[0]["title"], "message": events[0]["message"]})

        digest = await owner_digest_service.build_digest_payload(owner, force_refresh=True)
        assert digest["anomaly_count"] == 6 and digest["anomaly_severe"] == 6
        digest_ids = [a.get("id") for a in digest["anomalies"]]
        assert newest["id"] in digest_ids
        top = next(a for a in digest["anomalies"] if a.get("id") == newest["id"])
        assert top["type"] == "sales_deviation" and top["description"] == newest["message"]

        briefing = await daily_briefing_service.generate_daily_briefing(owner)
        assert briefing["highlights"]["anomaly_count"] == 6                       # jumlah sebenarnya, bukan panjang daftar
        data = await daily_briefing_service._aggregate_briefing_data(owner)
        assert len(data["anomalies_severe"]) == 5                                 # daftar dibatasi 5 — terbaru dulu
        assert newest["title"] in [a["title"] for a in data["anomalies_severe"]]
        assert newest["title"] in [a["title"] for a in briefing["urgent_actions"] if a["type"] == "anomaly"]

        home = {x["id"]: x for x in (await home_service.summary(owner))["perlu_tindakan"]}
        assert home["findings"]["count"] == 6

        report = await report_schedule_service.build_payload("owner_daily_digest")
        assert report["stats"]["anomalies"] == 6 and "Anomali terbuka: 6 (6 severe)" in report["text"]
    run(go())


def test_budget_increase_notifies_executives_via_role(db):
    """B10: izin diturunkan dari role_ids (tidak disimpan di dokumen user) — eksekutif tetap menerima notifikasi."""
    from services import outlet_budget_service as obs

    async def go():
        owner, _ = await _setup(db)
        exec_role = await _role_id(db, "EXECUTIVE")
        om_role = await _role_id(db, "OUTLET_MANAGER")
        staff_role = await _role_id(db, "OUTLET_STAFF")
        await db.outlets.insert_one({"id": "o-1", "code": "TK1", "name": "Toko Uji", "brand_id": "b-1",
                                     "deleted_at": None})
        users = {
            "exec": {"id": "u-exec", "email": "exec@contoh.com", "full_name": "Pak Eksekutif", "status": "active",
                     "role_ids": [exec_role], "outlet_ids": ["*"], "deleted_at": None},
            "exec_off": {"id": "u-exec-off", "email": "off@contoh.com", "full_name": "Nonaktif", "status": "disabled",
                         "role_ids": [exec_role], "outlet_ids": ["*"], "deleted_at": None},
            "om": {"id": "u-om", "email": "om@contoh.com", "full_name": "Manajer Toko", "status": "active",
                   "role_ids": [om_role], "outlet_ids": ["o-1"], "deleted_at": None},
            "staff": {"id": "u-st", "email": "st@contoh.com", "full_name": "Staf Toko", "status": "active",
                      "role_ids": [staff_role], "outlet_ids": ["o-1"], "deleted_at": None},
        }
        for u in users.values():
            await db.users.insert_one(dict(u))

        budget = await obs.set_budget({"outlet_id": "o-1", "period_type": "monthly", "period_key": "2026-12",
                                       "period_start": "2026-12-01", "period_end": "2026-12-31",
                                       "kdo_budget": 5_000_000, "fdo_budget": 3_000_000, "bdo_budget": 2_000_000},
                                      user=users["exec"])
        req = await obs.create_increase_request({"budget_id": budget["id"], "outlet_id": "o-1", "bucket": "kdo",
                                                 "requested_amount": 750_000, "reason": "Event akhir tahun"},
                                                user=users["om"])
        assert req["status"] == "pending"

        async def notified(uid):
            return await db.notifications.find_one({"user_id": uid, "link": "/executive/budget-increase-requests"})

        n_exec = await notified("u-exec")
        assert n_exec, "eksekutif (izin lewat peran EXECUTIVE) harus menerima notifikasi"
        assert "Toko Uji" in n_exec["title"] and "KDO" in n_exec["title"]
        assert await notified(owner["id"])                        # Super Admin ('*')
        assert not await notified("u-exec-off")                   # user nonaktif
        assert not await notified("u-st") and not await notified("u-om")   # tanpa izin approve_increase
    run(go())


def test_users_with_perm_matches_get_user_permissions(db):
    """Fungsi resmi 'pengguna aktif pemegang izin X' konsisten dengan get_user_permissions (sumber izin)."""
    from core.security import get_user_permissions, users_with_any_perm

    async def go():
        owner, _ = await _setup(db)
        exec_role = await _role_id(db, "EXECUTIVE")
        await db.users.insert_one({"id": "u-exec", "email": "e@contoh.com", "status": "active", "deleted_at": None,
                                   "role_ids": [exec_role]})
        await db.users.insert_one({"id": "u-del", "email": "d@contoh.com", "status": "active",
                                   "deleted_at": "2026-12-01T00:00:00+00:00", "role_ids": [exec_role]})
        got = {u["id"] for u in await users_with_any_perm(["outlet_budget.approve_increase"])}
        expected = set()
        async for u in db.users.find({"deleted_at": None, "status": "active"}):
            p = await get_user_permissions(u)
            if "*" in p or "outlet_budget.approve_increase" in p:
                expected.add(u["id"])
        assert got == expected == {owner["id"], "u-exec"}
    run(go())


def test_queue_uses_same_eligibility_as_approve(db):
    """B14: antrean memakai aturan kelayakan yang sama dengan saat menyetujui (`_user_matches_step`).

    Dulu langkah workflow mode role/user (any_of_perms kosong) dianggap "semua orang berhak" → muncul di antrean &
    angka Beranda semua pengguna, padahal approve ditolak; sebaliknya penerima delegasi tidak melihat dokumennya.
    """
    from core.exceptions import ForbiddenError
    from routers import approval_matrix
    from services import approval_service, procurement_service
    from services._approval.delegations import create_delegation

    async def make_user(uid, perms):
        await db.roles.insert_one({"id": f"r-{uid}", "code": uid.upper(), "permissions": perms, "deleted_at": None})
        u = {"id": uid, "email": f"{uid}@contoh.com", "full_name": uid, "status": "active", "deleted_at": None,
             "outlet_ids": ["*"], "role_ids": [f"r-{uid}"]}
        await db.users.insert_one(dict(u))
        return u

    async def go():
        owner, _ = await _setup(db)
        chef = await make_user("chef", ["procurement.pr.read", "procurement.pr.approve"])
        buyer = await make_user("buyer", ["procurement.pr.read", "procurement.pr.approve"])
        asisten = await make_user("asisten", ["procurement.pr.read"])
        requester = await make_user("peminta", ["procurement.pr.read", "procurement.pr.create"])
        # P2-3: PR hanya boleh merujuk toko & item yang ada dan aktif
        await db.outlets.insert_one({"id": "o-1", "code": "TK1", "name": "Toko Uji", "active": True, "deleted_at": None})
        await db.items.insert_one({"id": "it-1", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True,
                                   "deleted_at": None})
        line = [{"item_id": "it-1", "name": "Beras", "qty": 5, "unit": "kg", "unit_cost": 12_000}]

        # A. Langkah mode ROLE: hanya peran Head Chef
        await approval_matrix.upsert_workflow(payload={"entity_type": "purchase_request", "tiers": [
            {"min_amount": 0, "label": "Semua", "steps": [
                {"label": "Head Chef", "match_mode": "role", "any_of_role_ids": ["r-chef"]}]}]}, user=owner)
        pr = await procurement_service.create_pr({"outlet_id": "o-1", "lines": line}, user=requester)
        assert pr["status"] == "submitted"
        ids = lambda q: {x["entity_id"] for x in q}  # noqa: E731
        assert pr["id"] in ids(await approval_service.build_queue(chef))
        assert pr["id"] not in ids(await approval_service.build_queue(buyer))      # dulu: muncul
        assert await approval_service.pending_count(buyer) == 0
        with pytest.raises(ForbiddenError):                                          # ...dan memang ditolak
            await procurement_service.approve_pr(pr["id"], user=buyer)
        await procurement_service.approve_pr(pr["id"], user=chef)
        assert pr["id"] not in ids(await approval_service.build_queue(chef))

        # B. Langkah mode PERMISSION + delegasi: asisten tanpa izin approve, lalu didelegasikan oleh chef
        await approval_matrix.upsert_workflow(payload={"entity_type": "purchase_request", "tiers": [
            {"min_amount": 0, "label": "Semua", "steps": [
                {"label": "Approver PR", "match_mode": "permission",
                 "any_of_perms": ["procurement.pr.approve"]}]}]}, user=owner)
        pr2 = await procurement_service.create_pr({"outlet_id": "o-1", "lines": line}, user=requester)
        assert pr2["id"] not in ids(await approval_service.build_queue(asisten))
        await create_delegation({"delegate_id": asisten["id"], "entity_types": ["purchase_request"]},
                                user_id=chef["id"])
        assert pr2["id"] in ids(await approval_service.build_queue(asisten))        # dulu: tidak muncul
        assert await approval_service.pending_count(asisten) == 1
        await procurement_service.approve_pr(pr2["id"], user=asisten)              # dan memang boleh
    run(go())


def test_kdo_new_item_notifies_market_list_managers(db):
    """B13: item baru dari order dapur memberi tahu pemegang izin market list (lewat PERAN, pengguna `status`).

    Dulu penerima difilter `users.active: True` — field yang tidak dimiliki pengguna seed produksi / UI admin.
    """
    from services import kdo_bdo_service

    async def go():
        owner, _ = await _setup(db)
        await db.roles.insert_one({"id": "r-ml", "code": "ML_TEST", "deleted_at": None,
                                   "permissions": ["inventory.market_list.manage"]})
        ml = {"id": "u-ml", "email": "ml@contoh.com", "full_name": "Purchasing", "status": "active",
              "deleted_at": None, "outlet_ids": ["*"], "role_ids": ["r-ml"]}
        await db.users.insert_one(dict(ml))
        await db.users.insert_one({**ml, "id": "u-ml-off", "email": "off@contoh.com", "status": "inactive"})
        await db.outlets.insert_one({"id": "o-1", "code": "TK1", "name": "Toko Uji", "active": True,  # P2-3
                                     "deleted_at": None})
        pr = await kdo_bdo_service.create({"outlet_id": "o-1", "status": "draft",
                                           "lines": [{"name": "Daun Kemangi Organik", "qty": 2, "unit": "ikat"}]},
                                          kind="kdo", user=owner)
        assert pr["source"] == "kdo"
        to = {n["user_id"] async for n in db.notifications.find({"type": "market_list_pending"})}
        assert "u-ml" in to and owner["id"] in to          # pemegang izin lewat peran + Super Admin ('*')
        assert "u-ml-off" not in to
    run(go())
