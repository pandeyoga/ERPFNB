"""P1-14 (audit data 2026-12-12; L-21 / R4-32 / R4-33 / KP-12): pulihkan ke database BARU, verifikasi, lalu swap.

Dulu satu-satunya pemulihan lewat aplikasi mengosongkan koleksi database AKTIF lalu mengisinya (tulisan selama proses
hilang, gagal di tengah = koleksi kosong) dan tidak ada latihan pulih. Sekarang `backup_service.restore_to_new_database`
hanya mengisi database baru yang kosong, `verify_database` + `scripts/restore_drill.py` memeriksa jumlah per koleksi,
keseimbangan jurnal, pengguna aktif dan ringkasan schema_diagnose; `deploy/restore-drill.sh` menjalankan latihan
triwulanan dan swap `DB_NAME` dengan jalan kembali. Data dibuat lewat produsen asli (installer produksi, `_post_journal`)
lalu dibackup dengan `create_backup` asli. Tanpa jaringan (mongomock).
"""
import asyncio
import os
import subprocess

import mongomock
import pytest
from mongomock_motor import AsyncMongoMockClient

from core import db as core_db
from scripts import restore_drill as rd
from services import backup_service as bs

USER = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    client = AsyncMongoMockClient()
    live = client["fnb_erp"]
    monkeypatch.setattr(core_db, "_db", live)
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return client, live, tmp_path


async def _live_data(live):
    from seed import seed_production as sp
    from services import gl_mapping
    from services._journal._common import _post_journal
    from core.clock import today_str
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    a, b = await gl_mapping.resolve("cash_on_hand"), await gl_mapping.resolve("bank_default")
    for i, amt in enumerate((125_000, 980_500.5, 42)):
        await _post_journal(entry_date=today_str(), description="uji pulih", source_type="test_p1_restore",
                            source_id=f"src-{i}", lines=[{"coa_id": a, "dr": amt}, {"coa_id": b, "cr": amt}],
                            user_id=USER["id"])


async def _backup_and_restore(client, live, tmp_path, target="fnb_erp_drill"):
    await _live_data(live)
    arch = tmp_path / "fnb-backup.tar.gz"
    manifest = await bs.create_backup(live, arch)
    res = await bs.restore_to_new_database(client[target], arch)
    return manifest, res


def test_pulih_ke_db_baru_lulus_verifikasi_dan_db_aktif_tak_tersentuh(env):
    client, live, tmp_path = env

    async def go():
        before = {n: await live[n].count_documents({}) for n in await live.list_collection_names()}
        manifest, res = await _backup_and_restore(client, live, tmp_path)
        assert res["errors"] == {}
        assert res["expected"] == manifest["collections"] and res["restored"] == manifest["collections"]
        assert res["restored"]["journal_entries"] == 3
        rep = await rd.run_verify(client["fnb_erp_drill"], reference_db=live, expected=res["expected"])
        assert rep["ok"], rd.render(rep)
        by = {c["id"]: c for c in rep["checks"]}
        assert by["counts"]["status"] == by["journal_balance"]["status"] == by["users"]["status"] == "ok"
        assert by["reference"]["status"] == "ok"
        assert rep["je"]["journals"] == 3 and rep["je"]["unbalanced"] == 0 and rep["je"]["diff_total"] == 0
        after = {n: await live[n].count_documents({}) for n in await live.list_collection_names()}
        assert {k: v for k, v in after.items() if k in before} == {k: v for k, v in before.items()}
        assert "LULUS" in rd.render(rep)
    run(go())


def test_verifikasi_gagal_bila_jurnal_tak_seimbang_atau_jumlah_beda(env):
    client, live, tmp_path = env

    async def go():
        _, res = await _backup_and_restore(client, live, tmp_path)
        tgt = client["fnb_erp_drill"]
        je = await tgt.journal_entries.find_one({})
        await tgt.journal_entries.update_one({"_id": je["_id"]}, {"$set": {"lines.0.dr": 1}})   # rusak: Dr ≠ Cr
        await tgt.audit_log.delete_many({})                                                     # dokumen hilang
        rep = await rd.run_verify(tgt, reference_db=live, expected=res["expected"])
        by = {c["id"]: c for c in rep["checks"]}
        assert rep["ok"] is False
        assert by["journal_balance"]["status"] == "fail" and rep["je"]["unbalanced"] == 1
        assert by["counts"]["status"] == "fail" and "audit_log" in by["counts"]["mismatch"]
        assert by["reference"]["status"] == "warn"
        text = rd.render(rep)
        assert "GAGAL" in text and "audit_log" in text
    run(go())


def test_verifikasi_gagal_tanpa_pengguna_aktif(env):
    client, live, tmp_path = env

    async def go():
        await _backup_and_restore(client, live, tmp_path)
        tgt = client["fnb_erp_drill"]
        await tgt.users.update_many({}, {"$set": {"status": "inactive"}})
        rep = await rd.run_verify(tgt)
        assert {c["id"]: c["status"] for c in rep["checks"]}["users"] == "fail"
    run(go())


def test_pulih_ke_db_yang_sudah_berisi_ditolak(env):
    client, live, tmp_path = env

    async def go():
        await _live_data(live)
        arch = tmp_path / "a.tar.gz"
        await bs.create_backup(live, arch)
        n_before = await live.journal_entries.count_documents({})
        with pytest.raises(bs.BackupError):
            await bs.restore_to_new_database(live, arch)          # database aktif = berisi → ditolak, tidak dihapus
        assert await live.journal_entries.count_documents({}) == n_before
    run(go())


@pytest.mark.parametrize("name,live,ok", [
    ("fnb_erp_drill", "fnb_erp", True),
    ("fnb_erp_r202612121530", "fnb_erp", True),
    ("fnb_erp_drill", "fnb_erp_r202612121530", True),         # sesudah swap: nama dasar tetap fnb_erp
    ("fnb_erp_r202701010900", "fnb_erp_r202612121530", True),
    ("fnb_erp", "fnb_erp", False),                            # database aktif
    ("fnb_erp", "fnb_erp_r202612121530", False),              # DB lama sebelum swap: bukan wewenang alat ini
    ("lain_drill", "fnb_erp", False),
    ("fnb_erp_r2026", "fnb_erp", False),
    ("fnb_erp_drill/../x", "fnb_erp", False),
])
def test_nama_database_sementara(name, live, ok):
    assert bs.is_scratch_db_name(name, live) is ok
    assert bs.drill_db_name(live) == "fnb_erp_drill"


def test_parse_log_mongorestore():
    log = ("2026-12-12T03:15:01.000+0700\tpreparing collections to restore from\n"
           "2026-12-12T03:15:01.100+0700\tfinished restoring fnb_erp_drill.users (3 documents, 0 failures)\n"
           "2026-12-12T03:15:01.200+0700\tfinished restoring fnb_erp_drill.journal_entries (920 documents, 2 failures)\n"
           "2026-12-12T03:15:02.000+0700\t921 document(s) restored successfully. 2 document(s) failed to restore.\n")
    p = rd.parse_restore_log(log)
    assert p == {"collections": {"users": 3, "journal_entries": 920}, "failures": 2, "restored": 921, "parsed": True}
    assert rd.parse_restore_log("tidak ada ringkasan")["parsed"] is False


def test_parse_log_mongorestore_namespace_backtick():
    """mongorestore 100.10+ menulis namespace dalam backtick (terlihat di CI deploy-e2e)."""
    log = ("2026-12-12T15:33:59.100+0000\tfinished restoring `fnb_erp_drill.audit_log` (3 documents, 0 failures)\n"
           "2026-12-12T15:33:59.200+0000\tfinished restoring `fnb_erp_drill.users` (1 document, 0 failures)\n"
           "2026-12-12T15:33:59.300+0000\t4 document(s) restored successfully. 0 document(s) failed to restore.\n")
    p = rd.parse_restore_log(log)
    assert p["collections"] == {"audit_log": 3, "users": 1}
    assert p["failures"] == 0 and p["restored"] == 4


def test_log_mongorestore_dengan_kegagalan_menggagalkan_latihan(env):
    client, live, tmp_path = env

    async def go():
        _, res = await _backup_and_restore(client, live, tmp_path)
        n = res["restored"]["users"]
        log = f"finished restoring fnb_erp_drill.users ({n} documents, 0 failures)\n" \
              f"{n} document(s) restored successfully. 1 document(s) failed to restore.\n"
        rep = await rd.run_verify(client["fnb_erp_drill"], restore_log=log)
        by = {c["id"]: c for c in rep["checks"]}
        assert by["mongorestore"]["status"] == "fail" and rep["ok"] is False
        assert by["counts"]["status"] == "ok"                     # jumlah per koleksi dari log dicocokkan
        rep2 = await rd.run_verify(client["fnb_erp_drill"], restore_log="")
        assert {c["id"]: c["status"] for c in rep2["checks"]}["mongorestore"] == "warn"
    run(go())


def test_ringkasan_schema_diagnose_baca_saja():
    d = mongomock.MongoClient()["fnb_erp_drill"]
    d.users.insert_many([{"id": "u1", "email": "a@x", "status": "active", "deleted_at": None},
                         {"id": "u1", "email": "b@x", "status": "active", "deleted_at": None}])   # id kembar
    s = rd.schema_summary(d, time_budget_s=30)
    assert s["id"] == "schema" and s["status"] == "warn" and s["duplicate_key_groups"] >= 1
    assert d.users.count_documents({}) == 2


def test_cli_menolak_target_database_aktif():
    assert rd.main(["restore", "--archive", "/tidak/ada.tar.gz", "--target", os.environ.get("DB_NAME", "x")]) == 2


# ── skrip shell ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_skrip_restore_drill_sintaks_dan_bantuan():
    sh = os.path.join(REPO, "deploy", "restore-drill.sh")
    assert subprocess.run(["bash", "-n", sh]).returncode == 0
    out = subprocess.run(["bash", sh, "--help"], capture_output=True, text=True)
    assert out.returncode == 0 and "--swap" in out.stdout and "--rollback" in out.stdout


def test_install_memasang_latihan_triwulanan_dan_backup_membaca_db_name_saat_jalan():
    src = open(os.path.join(REPO, "deploy", "install.sh"), encoding="utf-8").read()
    assert "fnb-erp-restore-drill" in src and "1,4,7,10" in src
    assert "restore-drill.sh" in src
    # skrip backup membaca DB_NAME dari .env saat jalan (bisa berubah setelah swap), bukan nilai saat instal.
    # W1-SEC: logika backup pindah ke deploy/backup.sh; install.sh memasang `fnb-erp-backup` sebagai pembungkusnya.
    assert 'exec bash "$APP_DIR/deploy/backup.sh"' in src
    backup = open(os.path.join(REPO, "deploy", "backup.sh"), encoding="utf-8").read()
    assert 'db_name="$(get_env DB_NAME)"' in backup and '--db "$db_name"' in backup
