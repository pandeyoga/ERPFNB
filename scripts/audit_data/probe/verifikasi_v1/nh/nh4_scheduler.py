"""R4 kelompok 4 — scheduler/sweeper: job yang sama dijalankan dua kali (2 replika, manual + terjadwal, kunci gagal,
jam replika bergeser), idempotensi job uang (recurring journal, penyusutan), job notifikasi/laporan.

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_s python nh4_scheduler.py   (hasil → out/nh4_scheduler.json)
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_s"))
from nhlib import *  # noqa

R = Rec("nh4_scheduler")
TODAY = "2026-12-11"


async def s01_lock_variants(C, X):
    from services._scheduler import _state
    runs = {"n": 0}

    async def job():
        runs["n"] += 1
        await asyncio.sleep(0.05)

    out = {"hipotesis": "Kunci tick scheduler_locks[_id=job@menit] (_scheduler/_state.py:76-94) mencegah 2 replika menjalankan "
                        "tick yang sama; TIDAK berlaku untuk 'Jalankan sekarang' (api.py:71), kunci yang gagal ditulis "
                        "(→ tetap jalan), dan replika dengan jam bergeser ≥1 menit."}
    # a) dua replika, tick sama
    runs["n"] = 0
    await asyncio.gather(_state._wrap_job("r4_job_a", job, scheduled=True)(), _state._wrap_job("r4_job_a", job, scheduled=True)())
    out["a_dua_replika_tick_sama"] = runs["n"]
    # b) manual + terjadwal bersamaan
    runs["n"] = 0
    await asyncio.gather(_state._wrap_job("r4_job_b", job, scheduled=True)(), _state._wrap_job("r4_job_b", job)())
    out["b_manual_plus_terjadwal"] = runs["n"]
    # c) penulisan kunci gagal (DB sesaat bermasalah) → dua replika sama-sama jalan
    runs["n"] = 0
    with fault("scheduler_locks", "insert_one", mode="raise", times=2) as fc:
        await asyncio.gather(_state._wrap_job("r4_job_c", job, scheduled=True)(), _state._wrap_job("r4_job_c", job, scheduled=True)())
    out["c_kunci_gagal_ditulis"] = {"jalan": runs["n"], "fault_hit": fc["hit"]}
    # d) jam replika B lebih cepat 61 detik (NTP mati) → _id kunci berbeda
    runs["n"] = 0
    real_dt = _state.datetime

    class SkewDT(real_dt):
        @classmethod
        def now(cls, tz=None):
            return real_dt.now(tz) + timedelta(seconds=61)
    await _state._wrap_job("r4_job_d", job, scheduled=True)()
    _state.datetime = SkewDT
    try:
        await _state._wrap_job("r4_job_d", job, scheduled=True)()
    finally:
        _state.datetime = real_dt
    out["d_jam_replika_geser_61dtk"] = runs["n"]
    # e) job lebih lama dari 1 menit: APScheduler default max_instances=1 per proses; antar-replika tidak ada kunci 'running'
    from services._scheduler import api as sapi
    import inspect
    out["e_add_job_args"] = [ln.strip() for ln in inspect.getsource(sapi).splitlines() if "add_job(" in ln]
    return out


async def s02_recurring_journal(C, X):
    db = X["db"]
    from services import recurring_journal_service as rj
    cash = X["banks"][0]["gl_account_id"]
    tid = str(uuid.uuid4())
    admin = await db.users.find_one({"email": ROLES["admin"]})
    await db.recurring_journals.insert_one({
        "id": tid, "name": "R4 sewa", "frequency": "monthly", "day": 1, "next_run_date": "2026-10-01", "status": "active",
        "lines": [{"coa_id": X["coa_exp"]["id"], "dr": 1500000, "cr": 0, "memo": "sewa"}, {"coa_id": cash, "dr": 0, "cr": 1500000, "memo": "sewa"}],
        "created_by": admin["id"], "deleted_at": None, "run_count": 0})
    rr = await asyncio.gather(rj.run_due(today=TODAY), rj.run_due(today=TODAY), rj.run_due(today=TODAY))
    jes = [j async for j in db.journal_entries.find({"recurring_id": tid, "deleted_at": None})]
    return {"hipotesis": "run_due mengklaim next_run_date dengan find_one_and_update (recurring_journal_service.py:186) → "
                         "3 run bersamaan (terjadwal + manual + replika) tetap 1 JE per tanggal (kontrol).",
            "hasil_run": rr, "je": len(jes), "tanggal_je": sorted(j.get("entry_date") or j.get("date") for j in jes),
            "next_run_date": (await db.recurring_journals.find_one({"id": tid}))["next_run_date"]}


async def s03_depreciation(C, X):
    db = X["db"]
    from services import fixed_asset_service as fa
    a = await db.fixed_assets.find_one({"status": "active", "deleted_at": None})
    if not a:
        return {"setup_gagal": "tak ada aset aktif"}
    period = "2027-01"
    acc0 = a.get("accumulated_dep")
    rr = await gather_n(3, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/assets/{a['id']}/depreciation/post", json={"period": period}))
    entries = await db.depreciation_entries.count_documents({"asset_id": a["id"], "period": period})
    je = await db.journal_entries.count_documents({"source_type": "fixed_asset_dep", "source_id": f"{a['id']}:{period}", "deleted_at": None})
    a1 = await db.fixed_assets.find_one({"id": a["id"]})
    # periode terkunci: JE gagal ditelan (logger.warning) tetapi entri penyusutan & akumulasi tetap diperbarui
    p_locked = "2026-10"
    per = await db.accounting_periods.find_one({"period": p_locked})
    await db.accounting_periods.update_one({"period": p_locked}, {"$set": {"status": "closed", "locked": True}})
    b = await db.fixed_assets.find_one({"status": "active", "deleted_at": None, "id": {"$ne": a["id"]}})
    await db.depreciation_entries.delete_many({"asset_id": b["id"], "period": p_locked})
    accb0 = b.get("accumulated_dep")
    r2 = await call(C["finance"], "POST", f"/api/assets/{b['id']}/depreciation/post", json={"period": p_locked})
    b1 = await db.fixed_assets.find_one({"id": b["id"]})
    e2 = await db.depreciation_entries.find_one({"asset_id": b["id"], "period": p_locked}) or {}
    await db.accounting_periods.update_one({"period": p_locked}, {"$set": {"status": (per or {}).get("status", "open"), "locked": (per or {}).get("locked", False)}})
    # aset lengkap COA (dibuat lewat API) — ulangi klik 3x & periode tertutup
    acc_coa = await db.chart_of_accounts.find_one({"name": {"$regex": "kumulasi|ccum", "$options": "i"}, "deleted_at": None}) or X["coa_exp"]
    cov = {}
    for p_ in ("2027-02", "2026-11"):
        pass
    s_, j_, ok_ = await call(C["finance"], "POST", "/api/assets", json={
        "name": "R4 Mesin Kopi", "category": "EQUIPMENT", "purchase_date": "2026-01-15", "purchase_cost": 36000000,
        "useful_life_years": 4, "coa_dep_exp_id": X["coa_exp"]["id"], "coa_accum_dep_id": acc_coa["id"],
        "coa_asset_id": acc_coa["id"]})
    na = data(j_) or {}
    if ok_:
        rr3 = await gather_n(3, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/assets/{na['id']}/depreciation/post", json={"period": "2027-02"}))
        cov["klik_3x_aset_lengkap"] = {"kode": counts(rr3),
                                       "entri": await db.depreciation_entries.count_documents({"asset_id": na["id"], "period": "2027-02"}),
                                       "je": await db.journal_entries.count_documents({"source_type": "fixed_asset_dep", "source_id": f"{na['id']}:2027-02", "deleted_at": None}),
                                       "akumulasi": (await db.fixed_assets.find_one({"id": na["id"]})).get("accumulated_dep")}
        await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": "closed", "locked": True}})
        r4 = await call(C["finance"], "POST", f"/api/assets/{na['id']}/depreciation/post", json={"period": "2026-11"})
        e4 = await db.depreciation_entries.find_one({"asset_id": na["id"], "period": "2026-11"}) or {}
        cov["periode_tertutup_aset_lengkap"] = {"kode": brief([r4]), "entri_dibuat": bool(e4), "je_id": e4.get("je_id"),
                                                "akumulasi": (await db.fixed_assets.find_one({"id": na["id"]})).get("accumulated_dep")}
        await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": "open", "locked": False}})
    else:
        cov["setup_gagal"] = err(j_)
    cov["aset_seed_tanpa_coa_dep_exp"] = await db.fixed_assets.count_documents({"coa_dep_exp_id": {"$in": [None]}})
    cov["aset_seed_total"] = await db.fixed_assets.count_documents({})
    return {"hipotesis": "post_depreciation: cek entri periode (find_one) lalu insert; JE idempoten per aset:periode; kegagalan JE "
                         "ditelan (fixed_asset_service.py:251-264).", **cov,
            "klik_3x": {"kode": counts(rr), "entri_penyusutan": entries, "je": je, "akumulasi_awal": acc0,
                        "akumulasi_akhir": a1.get("accumulated_dep")},
            "periode_tertutup": {"periode": p_locked, "status_periode_asli": (per or {}).get("status"), "kode": brief([r2]),
                                 "entri_dibuat": bool(e2), "je_id_entri": e2.get("je_id"),
                                 "akumulasi_awal": accb0, "akumulasi_akhir": b1.get("accumulated_dep")}}


async def s04_report_and_automation(C, X):
    db = X["db"]
    from services import report_schedule_service as rss
    from services.ai import automations as au
    from core.clock import now_local
    calls = {"dispatch": 0, "automation": 0}
    orig_d = rss.dispatch_schedule

    async def fake_dispatch(s):
        calls["dispatch"] += 1
        await asyncio.sleep(0.02)
        return {"status": "ok", "started_at": datetime.now(timezone.utc).isoformat()}
    rss.dispatch_schedule = fake_dispatch
    hhmm = now_local().strftime("%H:%M")
    await db.report_schedules.insert_one({"id": str(uuid.uuid4()), "name": "R4", "report_type": "sales_summary", "frequency": "daily",
                                          "run_time": hhmm, "enabled": True, "recipients": ["r4@example.invalid"], "deleted_at": None})
    try:
        await asyncio.gather(rss.run_due_schedules(), rss.run_due_schedules())
    finally:
        rss.dispatch_schedule = orig_d
    orig_r = au.run_one

    async def fake_run(a, *k, **kw):
        calls["automation"] += 1
        await asyncio.sleep(0.02)
    au.run_one = fake_run
    admin = await db.users.find_one({"email": ROLES["admin"]})
    past = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    await db.ai_automations.insert_one({"id": str(uuid.uuid4()), "user_id": admin["id"], "name": "R4", "kind": "monitor",
                                        "schedule": {"type": "daily", "time": "08:00"}, "enabled": True, "deleted_at": None,
                                        "next_run_at": past})
    try:
        await asyncio.gather(au.tick(), au.tick())
    except Exception as e:  # noqa: BLE001
        calls["automation_err"] = f"{type(e).__name__}: {str(e)[:120]}"
    finally:
        au.run_one = orig_r
    return {"hipotesis": "report_schedules tidak punya klaim per jadwal (report_schedule_service.py:443-463) → 2 eksekusi "
                         "bersamaan mengirim laporan 2x; ai_automations mengklaim next_run_at (automations.py:338) → 1x.",
            "report_dispatch": calls["dispatch"], "automation_run": calls["automation"], **({"automation_err": calls.get("automation_err")} if calls.get("automation_err") else {})}


async def s05_cms_publish(C, X):
    db = X["db"]
    from services._scheduler import jobs
    now = datetime.now(timezone.utc)
    await db.public_news.insert_one({"id": str(uuid.uuid4()), "title": "R4", "status": "draft", "publish_at": now - timedelta(minutes=1),
                                     "unpublish_at": None, "deleted_at": None})
    rr = await asyncio.gather(jobs.job_cms_schedule_publish(), jobs.job_cms_schedule_publish())
    return {"hipotesis": "publish CMS = update_many bersyarat status → idempoten (kontrol).", "hasil": rr,
            "published": await db.public_news.count_documents({"title": "R4", "status": "published"})}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        quiet()
        C = await clients(app)
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn in (("S01_kunci_tick", s01_lock_variants), ("S02_recurring_journal_x3", s02_recurring_journal),
                        ("S03_penyusutan", s03_depreciation), ("S04_laporan_otomasi_x2", s04_report_and_automation),
                        ("S05_cms_publish_x2", s05_cms_publish)):
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, C, X)
    R.dump()

asyncio.run(main())
