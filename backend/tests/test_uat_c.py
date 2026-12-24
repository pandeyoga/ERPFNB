"""UAT paket C — kendali dua orang untuk jurnal (SEC-1, SEC-2, SEC-3).

- Pagar bawaan `post_manual_journal`: orang yang menyusun tidak bisa langsung memposting; pemanggil baru tanpa alasan
  pengecualian ditolak (dulu harus meminta `sod=True`, jadi tiga jalur di bawah lolos).
- SEC-1: templat jurnal berulang disetujui orang lain sekali; diubah → disetujui lagi; templat lama tetap jalan.
- SEC-2: usulan Analisis AI rekonsiliasi di atas Rp 100.000 diajukan, diposting orang lain, baru barisnya cocok.
- SEC-3: Impor Cerdas saldo awal GL menjadi pengajuan jurnal.
Tanpa jaringan; data lewat produsen asli (installer produksi, sesi rekonsiliasi, analisis rekon, impor).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError, ForbiddenError, ValidationError
from tests.race import race, yield_db_ops
from tests.test_p3_journal_asset_controls import (ALL, MGR, MGR2, OWNER, STAFF, STAFF2, _base, _code, _in_days,
                                                   _je_body, _today, call)

RECON = "finance.bank_reconciliation"


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch, tmp_path):
    mdb = mongomock_motor.AsyncMongoMockClient()["uat_c"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


async def _n_je(db) -> int:
    return await db.journal_entries.count_documents({"deleted_at": None})


def _tmpl(coa: dict, **kw) -> dict:
    return {"name": "Sewa toko", "frequency": "monthly", "day": int(_today()[8:10]) if int(_today()[8:10]) <= 28 else 0,
            "start_date": _today(), "lines": [{"coa_id": coa["5101"], "dr": 5_000_000}, {"coa_id": coa["1101"], "cr": 5_000_000}],
            **kw}


# ───────────────────────────── pagar bawaan ─────────────────────────────

def test_post_manual_journal_is_closed_by_default(db):
    """Pemanggil baru yang tidak menyebut alasan pengecualian = pembuat memposting sendiri → ditolak (juga Super Admin)."""
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _base(db)
        for u in (STAFF, MGR, ALL):
            with pytest.raises(ForbiddenError) as e:
                await post_manual_journal(_je_body(coa), user=u)
            assert e.value.code == "APPROVAL_SOD_VIOLATION"
        with pytest.raises(ForbiddenError):
            await post_manual_journal(_je_body(coa), user=STAFF, sod_exempt="  ")      # alasan kosong bukan alasan
        assert await _n_je(db) == 0
        assert (await post_manual_journal(_je_body(coa), user=STAFF, sod_exempt="uji"))["status"] == "posted"
        assert (await post_manual_journal(_je_body(coa), user=OWNER))["status"] == "posted"
        assert await db.audit_log.count_documents({"action": "sod_override", "user_id": OWNER["id"]}) == 1
    run(go())


# ───────────────────────────── SEC-1 jurnal berulang ─────────────────────────────

def test_sec1_staff_cannot_post_through_recurring_template(app, db):
    """Dulu: staf (hanya izin membuat jurnal) membuat templat lalu "Posting sekarang" → jurnal langsung posted."""
    async def go():
        coa = await _base(db)
        r = await call(app, "POST", "/api/finance/recurring-journals", _tmpl(coa), user=STAFF)
        t = r.json()["data"]
        assert r.status_code == 200 and t["approval_status"] == "pending", r.text
        r_run = await call(app, "POST", f"/api/finance/recurring-journals/{t['id']}/run", {}, user=STAFF)
        assert (r_run.status_code, _code(r_run)) == (400, "RECURRING_NOT_APPROVED"), r_run.text
        from services import recurring_journal_service as rj
        assert await rj.run_due(_in_days(40)) == {"posted": 0, "failed": 0} and await _n_je(db) == 0
        listed = (await call(app, "GET", "/api/finance/recurring-journals", user=STAFF)).json()["data"]["items"][0]
        assert listed["held"] is True and listed["approval_status"] == "pending"       # tertahan, terlihat di layar

        path, rev = f"/api/finance/recurring-journals/{t['id']}/approve", {"rev": t["content_rev"]}
        assert (await call(app, "POST", path, rev, user=STAFF2)).status_code == 403    # tanpa izin memposting
        assert (await call(app, "POST", path, {}, user=MGR)).status_code == 400        # versi yang diperiksa wajib disebut
        ok = await call(app, "POST", path, rev, user=MGR)
        assert ok.status_code == 200 and ok.json()["data"]["approved_by"] == MGR["id"], ok.text
        assert (await call(app, "POST", path, rev, user=MGR2)).status_code == 409      # cukup sekali

        out = await rj.run_due(_in_days(40))                                           # jadwal yang tertahan dikejar
        assert out["posted"] >= 1 and out["failed"] == 0
        je = await db.journal_entries.find_one({"recurring_id": t["id"]})
        assert je["created_by"] == STAFF["id"] and je["recurring_approved_by"] == MGR["id"]
    run(go())


def test_sec1_maker_and_editor_cannot_approve_and_edit_needs_new_approval(db):
    from services import recurring_journal_service as rj

    async def go():
        coa = await _base(db)
        t = await rj.save_template(_tmpl(coa), user=MGR)
        with pytest.raises(ForbiddenError) as e:                              # pembuat ≠ penyetuju walau berizin memposting
            await rj.approve_template(t["id"], user=MGR, rev=t["content_rev"])
        assert e.value.code == "APPROVAL_SOD_VIOLATION"
        t = await rj.approve_template(t["id"], user=MGR2, rev=t["content_rev"])
        assert t["approval_status"] == "approved"

        same = await rj.save_template({"name": t["name"]}, user=STAFF, tid=t["id"])      # simpan tanpa perubahan isi
        assert same["approval_status"] == "approved" and same["content_rev"] == t["content_rev"]
        changed = await rj.save_template({"lines": [{"coa_id": coa["5101"], "dr": 9_000_000},
                                                    {"coa_id": coa["1101"], "cr": 9_000_000}]}, user=MGR2, tid=t["id"])
        assert changed["approval_status"] == "pending" and changed["approved_by"] is None
        with pytest.raises(ValidationError):
            await rj.run_now(t["id"], user=STAFF)
        with pytest.raises(ConflictError):                                    # penyetuju melihat versi lama
            await rj.approve_template(t["id"], user=OWNER, rev=t["content_rev"])
        with pytest.raises(ForbiddenError):                                   # yang mengubah tidak menyetujui perubahannya
            await rj.approve_template(t["id"], user=MGR2, rev=changed["content_rev"])
        with pytest.raises(ValidationError):
            await rj.reject_template(t["id"], user=MGR2, rev=changed["content_rev"], reason=" ")
        rej = await rj.reject_template(t["id"], user=MGR2, rev=changed["content_rev"], reason="nominal salah")
        assert rej["approval_status"] == "rejected"
        with pytest.raises(ValidationError) as e:
            await rj.run_now(t["id"], user=STAFF)
        assert "nominal salah" in str(e.value)
        again = await rj.save_template({}, user=STAFF, tid=t["id"])           # diperiksa & disimpan ulang orang lain
        assert again["approval_status"] == "pending"
        done = await rj.approve_template(t["id"], user=MGR2, rev=again["content_rev"])
        assert done["approval_status"] == "approved" and await _n_je(db) == 0
        assert await db.notifications.count_documents({"source_id": t["id"], "user_id": MGR["id"], "type": "urgent"}) == 1
    run(go())


def test_sec1_override_holder_saves_approved_and_is_logged(db):
    from services import recurring_journal_service as rj

    async def go():
        coa = await _base(db)
        t = await rj.save_template(_tmpl(coa), user=OWNER)
        assert t["approval_status"] == "approved" and t["approved_by"] == OWNER["id"]
        assert await db.audit_log.count_documents({"action": "sod_override", "entity_id": t["id"]}) == 1
        t2 = await rj.save_template(_tmpl(coa, name="Super admin"), user=ALL)       # `*` bukan izin melewati dua orang
        assert t2["approval_status"] == "pending"
    run(go())


def test_sec1_templates_from_before_the_update_keep_running_until_changed(db):
    """Data lama: templat aktif tanpa penanda persetujuan tidak berhenti diam-diam; ditandai, dan baru berhenti menunggu
    orang kedua sesudah isinya diubah. Penanda yang hilang SESUDAH migrasi dianggap belum disetujui."""
    from core.migrations import ONCE, run_migration
    from services import recurring_journal_service as rj

    async def go():
        coa = await _base(db)
        old = await rj.save_template(_tmpl(coa), user=STAFF)
        strip = {"$unset": {k: "" for k in ("approval_status", "content_rev", "edited_by", "approved_by")}}
        await db.recurring_journals.update_one({"id": old["id"]}, strip)             # bentuk dokumen sebelum pembaruan
        assert await run_migration("t_legacy", rj.mark_legacy_templates, mode=ONCE) == 1
        assert (await rj.get_template(old["id"]))["approval_status"] == "legacy"
        assert (await rj.run_due(_today()))["posted"] == 1 and await _n_je(db) == 1
        kept = await rj.save_template({"description": ""}, user=STAFF, tid=old["id"])
        assert kept["approval_status"] == "legacy"                                    # tidak ada isi yang berubah
        with pytest.raises(ForbiddenError):
            await rj.approve_template(old["id"], user={**MGR, "id": STAFF["id"]}, rev=1)     # pembuatnya sendiri
        changed = await rj.save_template({"description": "naik"}, user=STAFF, tid=old["id"])
        assert changed["approval_status"] == "pending"
        assert (await rj.run_due(_in_days(40)))["posted"] == 0

        late = await rj.save_template(_tmpl(coa, name="Dipulihkan"), user=STAFF)
        await db.recurring_journals.update_one({"id": late["id"]}, strip)
        assert await run_migration("t_legacy", rj.mark_legacy_templates, mode=ONCE) is None
        assert (await rj.run_due(_in_days(40)))["posted"] == 0 and await _n_je(db) == 1
    run(go())


def test_sec1_approve_races_edit_single_outcome(db, monkeypatch):
    """Setujui ∥ ubah isi: yang disetujui selalu versi yang dilihat penyetuju; versi baru tidak ikut disetujui."""
    from services import recurring_journal_service as rj

    async def go():
        coa = await _base(db)
        t = await rj.save_template(_tmpl(coa), user=STAFF)
        yield_db_ops(monkeypatch)
        ok, errs = await race(rj.approve_template(t["id"], user=MGR, rev=t["content_rev"]),
                              rj.save_template({"description": "diam-diam diubah"}, user=STAFF, tid=t["id"]))
        assert ok and all(isinstance(e, ConflictError) for e in errs), errs
        cur = await rj.get_template(t["id"])
        assert (cur["approval_status"], cur.get("description") or "") in (("approved", ""), ("pending", "diam-diam diubah"))
    run(go())


# ───────────────────────────── SEC-2 Analisis AI rekonsiliasi ─────────────────────────────

async def _recon(db, rows, *, users=(STAFF, MGR, MGR2)) -> tuple[dict, dict, dict]:
    from services import cash_bank_service as cb
    from services._bank_recon.session import create_session_from_rows
    from services.ai_finance import recon
    coa = await _base(db)
    for u in users:
        await db.roles.update_one({"id": u["role_ids"][0]}, {"$push": {"permissions": RECON}})
    bank = await db.bank_accounts.find_one({"gl_account_id": coa["1110"], "deleted_at": None}, {"_id": 0}) or \
        await cb.save_account({"code": "BCA-T", "name": "BCA", "type": "bank", "bank": "BCA", "account_number": "1",
                               "gl_account_id": coa["1110"]}, user=ALL)
    s = await create_session_from_rows(bank_account_id=bank["id"], filename="mutasi.csv", user=STAFF, rows=[
        {"id": f"r{i}", "date": _today(), "description": d, "amount": a} for i, (d, a) in enumerate(rows, 1)])
    return coa, s, await recon.analyze(s["id"], STAFF, use_ai=False)


async def _row(db, sid, rid) -> dict:
    s = await db.bank_recon_sessions.find_one({"id": sid})
    return next(r for r in s["rows"] if r["id"] == rid)


def test_sec2_large_ai_recon_journal_needs_second_person(app, db):
    """Dulu: "Bukukan" memposting jurnal berapa pun atas nama satu orang. Kini > Rp 100.000 = pengajuan."""
    async def go():
        _, s, an = await _recon(db, [("BIAYA ADM BULANAN", -100_000), ("BIAYA ADMIN KHUSUS", -100_001)])
        assert [r["status"] for r in an["rows"]] == ["usulan", "usulan"], an["rows"]
        url = f"/api/ai/finance/recon/{s['id']}/apply"
        r = await call(app, "POST", url, {"row_ids": ["r1", "r2"], "analysis_id": an["analysis_id"]}, user=STAFF)
        out = r.json()["data"]
        assert r.status_code == 200 and not out["failed"], r.text
        assert [x["row_id"] for x in out["posted"]] == ["r1"] and [x["row_id"] for x in out["submitted"]] == ["r2"]
        assert await _n_je(db) == 1 and not (await _row(db, s["id"], "r2"))["matched"]
        rid = out["submitted"][0]["request_id"]
        assert await db.notifications.count_documents({"user_id": MGR["id"], "source_id": s["id"]}) == 1
        assert await db.notifications.count_documents({"user_id": STAFF["id"]}) == 0

        again = (await call(app, "POST", url, {"row_ids": ["r2"]}, user=STAFF)).json()["data"]      # tidak diajukan dua kali
        assert not again["submitted"] and "sudah diajukan" in again["failed"][0]["error"]
        an2 = (await call(app, "POST", f"/api/ai/finance/recon/{s['id']}/analyze", {"use_ai": False}, user=STAFF)).json()["data"]
        assert {x["row_id"]: x["status"] for x in an2["rows"]} == {"r1": "cocok", "r2": "diajukan"}
        assert an2["ringkasan"]["diajukan"] == 1

        post = f"/api/finance/journals/requests/{rid}/post"
        assert (await call(app, "POST", post, {}, user=STAFF)).status_code == 403
        ok = await call(app, "POST", post, {}, user=MGR)
        assert ok.status_code == 200 and "peringatan" not in ok.json()["data"], ok.text
        row = await _row(db, s["id"], "r2")
        je = await db.journal_entries.find_one({"id": row["match_target_id"]})
        assert row["matched"] and je["created_by"] == STAFF["id"] and je["posted_by"] == MGR["id"]
    run(go())


def test_sec2_rejected_or_taken_row_never_booked_twice(db):
    from services._bank_recon.session import set_manual_match
    from services._finance import journal_requests as jr
    from services._finance.journals import post_manual_journal
    from services.ai_finance import recon

    async def go():
        coa, s, an = await _recon(db, [("BIAYA ADMIN KHUSUS", -750_000)])
        first = (await recon.apply(s["id"], STAFF, row_ids=["r1"]))["submitted"][0]["request_id"]
        assert await db.bank_recon_row_claims.count_documents({}) == 1
        await jr.reject_request(first, user=MGR, reason="akun salah")
        assert await db.bank_recon_row_claims.count_documents({}) == 0         # baris fisik bebas lagi
        assert not (await _row(db, s["id"], "r1")).get("journal_request_id")
        second = (await recon.apply(s["id"], STAFF, row_ids=["r1"]))["submitted"][0]["request_id"]
        assert second != first

        # baris keburu dicocokkan ke jurnal lain → pengajuan tidak bisa diposting (mutasi tidak tercatat dua kali)
        je = await post_manual_journal({"entry_date": _today(), "description": "Biaya admin", "lines": [
            {"coa_id": coa["5304"], "dr": 750_000}, {"coa_id": coa["1110"], "cr": 750_000}]}, user=MGR, sod_exempt="uji")
        await set_manual_match(s["id"], "r1", "journal_entry", je["id"], user=STAFF)
        with pytest.raises(ConflictError) as e:
            await jr.post_request(second, user=MGR)
        assert "sudah dicocokkan" in str(e.value) and await _n_je(db) == 1
        await jr.reject_request(second, user=MGR, reason="sudah tercatat")
        assert (await _row(db, s["id"], "r1"))["matched"]
    run(go())


def test_sec2_failed_submission_releases_row_and_override_posts_directly(db):
    from services.ai_finance import recon

    async def go():
        _, s, _an = await _recon(db, [("BIAYA ADMIN KHUSUS", -750_000)])
        await db.recon_analyses.update_many({}, {"$set": {"rows.0.lines.0.coa_id": "tidak-ada"}})
        out = await recon.apply(s["id"], STAFF, row_ids=["r1"])
        assert out["failed"] and not out["submitted"]
        row = await _row(db, s["id"], "r1")
        assert not row.get("journal_request_id") and not row.get("ai_apply_claim")
        assert await db.bank_recon_row_claims.count_documents({}) == 0 and await db.manual_journal_requests.count_documents({}) == 0
        await recon.analyze(s["id"], STAFF, use_ai=False)
        out = await recon.apply(s["id"], OWNER, row_ids=["r1"])                # izin eksplisit: langsung, tercatat
        assert len(out["posted"]) == 1 and (await _row(db, s["id"], "r1"))["matched"]
        assert await db.audit_log.count_documents({"action": "sod_override", "user_id": OWNER["id"]}) == 1
    run(go())


def test_sec2_request_finished_by_sweeper_is_matched_on_next_analysis(db):
    """Proses mati sesudah jurnal terposting, sebelum baris dipasangkan: analisis berikutnya memasangkan, bukan
    mengusulkan jurnal kedua."""
    from services._bank_recon import journal_link
    from services._finance import journal_requests as jr
    from services.ai_finance import recon

    async def go():
        _, s, _an = await _recon(db, [("BIAYA ADMIN KHUSUS", -750_000)])
        rid = (await recon.apply(s["id"], STAFF, row_ids=["r1"]))["submitted"][0]["request_id"]
        real, journal_link.match_posted = journal_link.match_posted, _noop
        try:
            await jr.post_request(rid, user=MGR)
        finally:
            journal_link.match_posted = real
        assert not (await _row(db, s["id"], "r1"))["matched"]
        an = await recon.analyze(s["id"], STAFF, use_ai=False)
        assert an["rows"][0]["status"] == "cocok" and await _n_je(db) == 1
    run(go())


def test_sec2_recon_rules_follow_the_same_limit(db):
    """Saudara SEC-2: aturan rekonsiliasi (kata kunci → akun) dibuat & dijalankan orang yang sama; di atas Rp 100.000
    jurnalnya diajukan, di bawahnya langsung."""
    from services._bank_recon import rules
    from services._finance import journal_requests as jr

    async def go():
        coa, s, _an = await _recon(db, [("POTONGAN MISTERIUS", -900_000), ("POTONGAN KECIL", -6_500)])
        await rules.save_rule({"name": "Potongan", "keywords": "potongan", "direction": "out", "coa_id": coa["5304"]}, user=STAFF)
        pv = await rules.apply_rules(s["id"], user=STAFF, dry_run=True)
        assert {p["row_id"]: p["needs_second_person"] for p in pv["proposals"]} == {"r1": True, "r2": False}
        res = await rules.apply_rules(s["id"], user=STAFF)
        assert (res["applied"], res["submitted"], res["failed"]) == (1, 1, []) and await _n_je(db) == 1
        again = await rules.apply_rules(s["id"], user=STAFF)
        assert (again["applied"], again["submitted"]) == (0, 0)
        req = await db.manual_journal_requests.find_one({})
        assert [(ln["coa_id"], ln["dr"], ln["cr"]) for ln in req["lines"]] == [(coa["5304"], 900_000, 0), (coa["1110"], 0, 900_000)]
        await jr.post_request(req["id"], user=MGR)
        assert (await _row(db, s["id"], "r1"))["matched"]
    run(go())


async def _noop(*_a, **_k):
    return None


# ───────────────────────────── SEC-3 Impor Cerdas saldo awal GL ─────────────────────────────

_CSV = "Kode Akun;Nama Akun;Debit;Kredit\n1101;Kas;10.000.000;\n1110;Bank;40.000.000;\n"


async def _import_gl(user) -> dict:
    from services import upload_service
    from services.smart_import import service
    att = await upload_service.save_upload(file_bytes=_CSV.encode(), filename="neraca.csv", content_type="text/csv",
                                           user=user, category="import")
    b = await service.create_batch(user, attachment_id=att["id"], target="opening_gl", use_ai=False)
    await service.update_batch(b["id"], user, options={"opening_date": _in_days(-20)})
    return await service.commit(b["id"], user)


def test_sec3_opening_gl_import_becomes_journal_request(db):
    from services._finance import journal_requests as jr
    from services.smart_import import service

    async def go():
        await _base(db)
        res = await _import_gl(ALL)                                            # Super Admin tanpa izin eksplisit pun diajukan
        made = res["result"]["created"]
        assert await _n_je(db) == 0 and "journal_entries" not in made and "diajukan" in res["result"]["jurnal"]
        rid = made["manual_journal_requests"][0]
        req = await db.manual_journal_requests.find_one({"id": rid})
        assert req["status"] == "submitted" and req["total"] == 50_000_000
        with pytest.raises(ForbiddenError):
            await jr.post_request(rid, user=ALL)
        je = (await jr.post_request(rid, user=MGR))["journal"]
        rb = (await service.rollback(res["id"], ALL))["rollback"]
        assert rb["jurnal_dibalik"] == 1 and (await db.journal_entries.find_one({"id": je["id"]}))["reversed"]

        res = await _import_gl(ALL)                                            # dibatalkan sebelum diposting → ditarik
        rid = res["result"]["created"]["manual_journal_requests"][0]
        assert (await service.rollback(res["id"], ALL))["rollback"]["pengajuan_jurnal_ditarik"] == 1
        with pytest.raises(ConflictError):
            await jr.post_request(rid, user=MGR)

        res = await _import_gl(OWNER_ALL)
        assert res["result"]["created"]["journal_entries"] and res["result"]["jurnal"].startswith("JE")
    run(go())


OWNER_ALL = {**OWNER, "permissions": [*OWNER["permissions"], "*"]}
