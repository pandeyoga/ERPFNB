"""Jurnal berulang & aturan rekonsiliasi bank (audit 30 Nov F3d): jadwal bulanan/akhir bulan/kuartalan, posting oleh
job atas nama pembuat (kejar jadwal terlewat, idempoten, berhenti di max_runs), auto-reverse, jeda; aturan kata kunci
→ jurnal biaya adm/bunga + baris cocok, pratinjau, auto-match tidak menimpa, lepas pasangan = jurnal dibalik.
Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["recurring"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


FIN = {"id": "u-fin", "email": "fin@contoh.com", "outlet_ids": ["*"], "role_ids": ["r-fin"], "status": "active",
       "permissions": ["finance.journal_entry.read", "finance.journal_entry.create", "finance.bank_reconciliation",
                       "finance.cash_bank.manage"]}
MGR = {**FIN, "id": "u-mgr", "permissions": [*FIN["permissions"], "finance.journal_entry.post"]}   # orang kedua (SEC-1)


async def _setup(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-fin", "code": "FIN_T", "permissions": FIN["permissions"], "deleted_at": None})
    await db.users.insert_one({**{k: v for k, v in FIN.items() if k != "permissions"}, "deleted_at": None})
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


def test_schedule_math():
    from services.recurring_journal_service import first_run, next_after
    assert first_run("2026-12-11", 1) == "2027-01-01"
    assert first_run("2026-12-01", 1) == "2026-12-01"
    assert first_run("2026-02-10", 0) == "2026-02-28"            # akhir bulan
    assert next_after("2026-01-31", "monthly", 0) == "2026-02-28"
    assert next_after("2026-11-15", "quarterly", 15) == "2027-02-15"
    assert next_after("2026-03-01", "yearly", 1) == "2027-03-01"


def test_recurring_journal_runs(db):
    from core.exceptions import ValidationError
    from services import recurring_journal_service as rj

    async def go():
        coa = await _setup(db)
        with pytest.raises(ValidationError):                                      # tidak seimbang
            await rj.save_template({"name": "Sewa", "lines": [{"coa_id": coa["5101"], "dr": 100},
                                                              {"coa_id": coa["1110"], "cr": 90}]}, user=FIN)
        t = await rj.save_template({"name": "Sewa toko", "frequency": "monthly", "day": 5, "start_date": "2026-09-01",
                                    "max_runs": 3, "lines": [{"coa_id": coa["5101"], "dr": 15_000_000, "memo": "Sewa"},
                                                             {"coa_id": coa["1110"], "cr": 15_000_000}]}, user=FIN)
        assert t["next_run_date"] == "2026-09-05" and t["status"] == "active" and t["amount"] == 15_000_000

        assert (await rj.run_due("2026-11-20"))["posted"] == 0                   # belum disetujui orang kedua
        await rj.approve_template(t["id"], user=MGR, rev=t["content_rev"])
        res = await rj.run_due("2026-11-20")                                      # kejar Sep, Okt, Nov
        assert res == {"posted": 3, "failed": 0}
        t = await rj.get_template(t["id"])
        assert t["run_count"] == 3 and t["status"] == "ended" and [r["date"] for r in t["runs"]] == [
            "2026-09-05", "2026-10-05", "2026-11-05"]
        jes = [j async for j in db.journal_entries.find({"recurring_id": t["id"]})]
        assert len(jes) == 3 and all(j["total_dr"] == 15_000_000 and j["posted_by"] == "u-fin" for j in jes)
        assert (await rj.run_due("2026-12-31"))["posted"] == 0                   # sudah berakhir

        # akhir bulan + auto-reverse; jeda menghentikan job; run_now memposting jadwal berikutnya
        acc = await rj.save_template({"name": "Accrual listrik", "day": 0, "start_date": "2026-12-01",
                                      "auto_reverse": True, "lines": [{"coa_id": coa["5101"], "dr": 2_000_000},
                                                                      {"coa_id": coa["1110"], "cr": 2_000_000}]}, user=FIN)
        assert acc["next_run_date"] == "2026-12-31"
        await rj.approve_template(acc["id"], user=MGR, rev=acc["content_rev"])
        await rj.set_status(acc["id"], "paused", user=FIN)
        assert (await rj.run_due("2027-01-05"))["posted"] == 0
        await rj.set_status(acc["id"], "active", user=FIN)
        out = await rj.run_now(acc["id"], user=FIN)
        assert out["date"] == "2026-12-31" and out["template"]["next_run_date"] == "2027-01-31"
        je = await db.journal_entries.find_one({"id": out["je_id"]})
        rev = await db.journal_entries.find_one({"id": je["reversal_je_id"]})
        assert je["auto_reverse"] and rev["entry_date"] == "2027-01-01"

        # pembuat kehilangan izin → posting gagal, jadwal tidak maju, galat dicatat
        await db.roles.update_one({"id": "r-fin"}, {"$set": {"permissions": ["finance.journal_entry.read"]}})
        res = await rj.run_due("2027-02-01")
        t2 = await rj.get_template(acc["id"])
        assert res["failed"] == 1 and t2["next_run_date"] == "2027-01-31" and "izin" in t2["last_error"]

    run(go())


def test_bank_recon_rules(db):
    from services import cash_bank_service as cb, gl_mapping
    from services._bank_recon import rules
    from services._bank_recon.session import auto_match, create_session_from_rows, get_session, unmatch_row

    async def go():
        coa = await _setup(db)
        bank = await cb.save_account({"code": "BCA-1", "name": "BCA", "type": "bank", "bank": "BCA",
                                      "account_number": "123", "gl_account_id": coa["1110"]}, user=FIN)
        added = await rules.add_defaults(user=FIN)
        assert len(added["added"]) == 3 and (await rules.add_defaults(user=FIN))["added"] == []
        rows = [{"id": "r1", "date": "2026-12-01", "description": "BIAYA ADM BULANAN", "amount": -15_000},
                {"id": "r2", "date": "2026-12-01", "description": "BUNGA JASA GIRO DES", "amount": 25_000},
                {"id": "r3", "date": "2026-12-02", "description": "TRF KE PT ABC", "amount": -1_000_000},
                {"id": "r4", "date": "2026-12-02", "description": "BUNGA koreksi", "amount": -5_000}]   # arah salah
        s = await create_session_from_rows(bank_account_id=bank["id"], filename="mutasi.csv", rows=rows, user=FIN)

        pv = await rules.apply_rules(s["id"], user=FIN, dry_run=True)
        assert pv["applied"] == 0 and {p["row_id"] for p in pv["proposals"]} == {"r1", "r2"}
        res = await rules.apply_rules(s["id"], user=FIN)
        assert res["applied"] == 2
        s = await get_session(s["id"])
        r1 = next(r for r in s["rows"] if r["id"] == "r1")
        assert r1["matched"] and r1["match_type"] == "rule" and "Biaya administrasi" in r1["match_reason"]
        je = await db.journal_entries.find_one({"id": r1["match_target_id"]})
        charges = await gl_mapping.resolve("bank_charges")
        assert any(x["coa_id"] == charges and x.get("dr") == 15_000 for x in je["lines"])
        assert any(x["coa_id"] == coa["1110"] and x.get("cr") == 15_000 for x in je["lines"])
        r2 = next(r for r in s["rows"] if r["id"] == "r2")
        je2 = await db.journal_entries.find_one({"id": r2["match_target_id"]})
        assert any(x["coa_id"] == coa["1110"] and x.get("dr") == 25_000 for x in je2["lines"])
        assert (await rules.apply_rules(s["id"], user=FIN))["applied"] == 0      # tidak dobel

        # auto-match ulang tidak menimpa hasil aturan
        s = await auto_match(s["id"], user=FIN)
        assert next(r for r in s["rows"] if r["id"] == "r1")["match_type"] == "rule"

        # lepas pasangan → jurnal aturan dibalik
        await unmatch_row(s["id"], "r1", user=FIN)
        je = await db.journal_entries.find_one({"id": r1["match_target_id"]})
        assert je.get("reversed") is True
        hits = {r["name"]: r["hit_count"] for r in await rules.list_rules()}
        assert hits["Biaya administrasi bank"] == 1 and hits["Bunga / jasa giro"] == 1

    run(go())
