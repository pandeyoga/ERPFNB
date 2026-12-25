"""Keputusan pemilik M-194: bahan terbuang dicatat semua staf toko, stok berkurang setelah orang lain mengesahkan. Tanpa
jaringan; peran bawaan & pembantu sama dengan `test_keputusan_s.py`."""
import asyncio

import pytest

from core.clock import today_str
from core.exceptions import AuroraException
from tests.race import race, yield_db_ops
from tests.test_keputusan_s import (BOS, SOD, app, buy, call, count, jam, limits, make_db, no, ok, person, queue, run,  # noqa: F401
                                    stock, submit, told, transit, who)

W = "/api/inventory/waste"


@pytest.fixture()
def db(monkeypatch):
    return make_db(monkeypatch, "keputusan_s2")


async def report(app, *, by="staff", qty=5, cause="tumpah", outlet="o1", item="beras", **kw) -> dict:
    return await ok(app, "POST", W, {"outlet_id": outlet, "cause": cause, "lines": [{"item_id": item, "qty": qty}], **kw}, by=by)


async def movements(db, wid: str) -> int:
    return await db.inventory_movements.count_documents({"ref_id": wid, "deleted_at": None})


def test_m194_staf_mencatat_stok_berkurang_setelah_disahkan(app, db):
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app, notes="Karung sobek")
        assert (w["status"], w["cause_label"], w["created_by_name"], w["lines"][0]["qty"]) == ("submitted", "Tumpah", "Orang staff", 5)
        assert await stock("o1") == 100 and await movements(db, w["id"]) == 0
        note, = await told(db, "manager", "Bahan terbuang menunggu")
        assert "Beras" in note["title"] and "Toko Satu" in note["body"] and w["id"] in note["link"]
        for g in ("gudang", "gudang2"):
            assert not await told(db, g, "Bahan terbuang menunggu"), g            # toko sudah punya manajernya
        r = await ok(app, "POST", f"{W}/{w['id']}/approve", {"note": "sudah dilihat"}, by="manager")
        assert (r["status"], r["approved_by_name"], r["value"]) == ("approved", "Orang manager", 50_000)
        assert await stock("o1") == 95 and await movements(db, w["id"]) == 1
        doc = await db.adjustments.find_one({"id": w["id"]})
        from services import gl_mapping
        je = await db.journal_entries.find_one({"id": doc["journal_entry_id"]})
        loss = await gl_mapping.resolve("loss_breakage")
        assert sum(x["dr"] for x in je["lines"] if x["coa_id"] == loss) == 50_000 and await transit(db) == (0, 0)
        assert len(await told(db, "staff", "disahkan")) == 1
        await no(app, "POST", f"{W}/{w['id']}/approve", by="manager", status=409)
    run(go())


@pytest.mark.parametrize("by", ["dapur", "bar", "floor", "staff", "manager"])
def test_m194_semua_staf_toko_boleh_mencatat_untuk_tokonya(app, db, by):
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app, by=by, cause="rusak")
        assert [x["id"] for x in await ok(app, "GET", W, by=by)] == [w["id"]]
        await no(app, "POST", W, {"outlet_id": "o2", "cause": "rusak", "lines": [{"item_id": "beras", "qty": 1}]}, by=by, status=403)
        await no(app, "GET", f"{W}/{w['id']}", by="staff2", status=404)
        assert await ok(app, "GET", W, by="staff2") == []
        if by != "manager":
            await no(app, "POST", f"{W}/{w['id']}/approve", by=by, status=403)
    run(go())


def test_m194_nilai_rupiah_tidak_tampil_ke_staf(app, db):
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app, by="dapur")
        for path in (W, f"{W}/{w['id']}"):
            r = await call(app, "GET", path, user=who("dapur"))
            assert "50000" not in r.text and '"value"' not in r.text and "cost" not in r.text
        assert "value" not in w
        assert (await ok(app, "GET", f"{W}/{w['id']}", by="manager"))["value"] == 50_000
    run(go())


def test_m194_pencatat_tidak_mengesahkan_catatannya(app, db):
    """Pencatatnya manajer toko → manajer gudang (atau manajer lain) yang mengesahkan, dan diberi tahu."""
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app, by="manager")
        await no(app, "POST", f"{W}/{w['id']}/approve", by="manager", status=403, code=SOD)
        assert not (await ok(app, "GET", f"{W}/{w['id']}", by="manager"))["viewer"]["can_approve"]
        await no(app, "POST", f"{W}/{w['id']}/approve", by="manager2", status=404)                 # manajer toko lain
        assert len(await told(db, "gudang", "Bahan terbuang menunggu")) == 1
        assert await stock("o1") == 100
        await ok(app, "POST", f"{W}/{w['id']}/approve", by="gudang")
        assert await stock("o1") == 95
        b = await report(app, by="bos")
        await no(app, "POST", f"{W}/{b['id']}/approve", by="bos", status=403, code=SOD)            # izin pengecualian tidak berlaku
    run(go())


def test_m194_ditolak_stok_tetap_dan_pencatat_tahu_alasannya(app, db):
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app, by="bar", qty=50)
        await no(app, "POST", f"{W}/{w['id']}/reject", {"reason": " "}, by="manager", status=400)
        r = await ok(app, "POST", f"{W}/{w['id']}/reject", {"reason": "Harusnya 5 kg"}, by="manager")
        assert (r["status"], r["rejected_reason"], r["rejected_by_name"]) == ("rejected", "Harusnya 5 kg", "Orang manager")
        note, = await told(db, "bar", "ditolak")
        assert "Harusnya 5 kg" in note["body"] and await stock("o1") == 100 and await movements(db, w["id"]) == 0
        await no(app, "POST", f"{W}/{w['id']}/approve", by="gudang", status=409)
    run(go())


@pytest.mark.parametrize("body, field", [
    ({"cause": "lainnya"}, "notes"), ({"cause": "lainnya", "notes": "  "}, "notes"), ({"cause": "hilang"}, None),
    ({"cause": "rusak", "lines": []}, None), ({"cause": "rusak", "lines": [{"item_id": "beras", "qty": 0}]}, None),
    ({"cause": "rusak", "lines": [{"item_id": "beras", "qty": -2}]}, None),
    ({"cause": "rusak", "lines": [{"item_id": "tidak-ada", "qty": 1}]}, "item_id"),
    ({"cause": "rusak", "lines": [{"item_id": "beras", "qty": 1}, {"item_id": "beras", "qty": 2}]}, "lines"),
    ({"cause": "rusak", "photo_id": "foto-orang-lain"}, "photo_id")])
def test_m194_isian_yang_tidak_lengkap_ditolak(app, db, body, field):
    async def go():
        await buy("o1", "beras", 100)
        r = await call(app, "POST", W, {"outlet_id": "o1", "lines": [{"item_id": "beras", "qty": 1}], **body}, user=who("staff"))
        assert r.status_code in (400, 422) and (field is None or r.json()["errors"][0]["field"] == field), r.text
        assert await db.adjustments.count_documents({}) == 0
    run(go())


def test_m194_satuan_lain_dan_foto(app, db, monkeypatch):
    from core import object_storage
    from services import upload_service

    async def disimpan(path, data, content_type):                                  # tes tidak menulis berkas ke disk
        return {"path": path}
    monkeypatch.setattr(object_storage, "put_object", disimpan)

    async def go():
        await buy("o1", "beras", 100)
        fid = (await upload_service.save_upload(file_bytes=b"\xff\xd8\xff\xe0" + b"0" * 32, filename="a.jpg", content_type="image/jpeg",
                                                user=await person("dapur")))["id"]
        body = {"outlet_id": "o1", "cause": "kedaluwarsa", "photo_id": fid, "lines": [{"item_id": "beras", "qty": 500, "unit": "g"}]}
        await no(app, "POST", W, body, by="staff", status=400)                    # foto milik orang lain
        w = await ok(app, "POST", W, body, by="dapur")
        assert (w["lines"][0]["qty"], w["lines"][0]["unit"]) == (500, "g") and fid in w["photo_url"]
        att = await db.attachments.find_one({"id": fid})
        assert (att["source_type"], att["source_id"]) == ("stock_waste", w["id"])
        from core.exceptions import ForbiddenError
        await upload_service._assert_can_access_attachment(await person("manager"), att)      # manajer toko itu bisa melihat fotonya
        with pytest.raises(ForbiddenError):
            await upload_service._assert_can_access_attachment(await person("manager2"), att)  # toko lain tidak
        await ok(app, "POST", f"{W}/{w['id']}/approve", by="manager")
        assert await stock("o1") == 99.5
        mv = await db.inventory_movements.find_one({"ref_id": w["id"]})
        assert mv["reason"] == "expired"                                          # ikut laporan waste yang sudah ada
    run(go())


def test_m194_stok_tidak_cukup_catatannya_tetap_menunggu(app, db):
    async def go():
        await buy("o1", "beras", 3)
        w = await report(app, qty=5, confirmed_item_ids=["beras"])
        await no(app, "POST", f"{W}/{w['id']}/approve", by="manager", status=400)
        assert (await ok(app, "GET", f"{W}/{w['id']}", by="manager"))["status"] == "submitted" and await stock("o1") == 3
        await buy("o1", "beras", 10)
        await ok(app, "POST", f"{W}/{w['id']}/approve", by="manager")
        assert await stock("o1") == 8
    run(go())


def test_m194_jumlah_melebihi_stok_diperingatkan_tetapi_tetap_bisa_dicatat(app, db):
    async def go():
        await buy("o1", "beras", 28)
        body = {"outlet_id": "o1", "cause": "tumpah", "lines": [{"item_id": "beras", "qty": 9999}]}
        msg = await no(app, "POST", W, body, by="dapur", status=409, code="WASTE_OVER_STOCK")
        assert "Beras 9.999 kg" in msg and "28" not in msg                       # pencatat belum tentu boleh melihat angka stok
        assert await db.adjustments.count_documents({"waste_report": True}) == 0
        w = await ok(app, "POST", W, {**body, "confirmed_item_ids": ["beras"]}, by="dapur")
        assert w["status"] == "submitted" and await stock("o1") == 28
        await report(app, qty=28)                                                # tepat sebanyak stok: tanpa peringatan
        await no(app, "POST", W, {**body, "outlet_id": "o2"}, by="dapur", status=403)
    run(go())


def test_m194_barang_yang_sudah_dihitung_opname_tidak_dikurangi_dua_kali(app, db):
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app)
        sid = await count(app, {"beras": 95})                                    # 5 kg yang terbuang sudah tidak terhitung
        pv = await ok(app, "GET", f"/api/inventory/opname/{sid}/submit-preview", by="staff")
        assert pv["pending_waste"] == ["Beras"]
        assert (await submit(app, sid))["status"] == "posted"
        msg = await no(app, "POST", f"{W}/{w['id']}/approve", by="manager", status=409, code="WASTE_ALREADY_COUNTED")
        assert "Beras" in msg and "Tolak catatan ini" in msg and await stock("o1") == 95
        await ok(app, "POST", f"{W}/{w['id']}/reject", {"reason": "sudah masuk opname"}, by="manager")
        later = await report(app, qty=2)                                         # terbuang sesudah dihitung → tetap dikurangi
        await ok(app, "POST", f"{W}/{later['id']}/approve", by="manager")
        assert await stock("o1") == 93
    run(go())


ADJ = "/api/inventory/adjustments"


async def adjust(app, qty=-5, *, reason="damage", item="beras", **kw) -> dict:
    """Penyesuaian dari gudang (minus = stok berkurang), disetujui orang gudang lain."""
    return await ok(app, "POST", ADJ, {"outlet_id": "o1", "reason": reason, "lines": [{"item_id": item, "qty_delta": qty}], **kw}, by="gudang")


@pytest.mark.parametrize("reason, qty", [
    ("waste", -5), ("damage", -5), ("expired", -5), ("correction", -5), ("correction", 5), ("other", -5), ("other", 5),
    ("production", 5), ("Sampel untuk tamu", -5)])
@pytest.mark.parametrize("menunggu", [False, True])
def test_penyesuaian_yang_sudah_terhitung_opname_tidak_dihitung_dua_kali(app, db, reason, qty, menunggu):
    """Apa pun alasannya: barang yang keluar atau masuk sebelum dihitung sudah tercermin di jumlah fisiknya."""
    async def go():
        await limits(db, opname_approval_idr=0 if menunggu else 500_000)
        await buy("o1", "beras", 100)
        await buy("o1", "gula", 10)
        a, other = await adjust(app, qty, reason=reason), await adjust(app, -1, item="gula", reason=reason if qty < 0 else "correction")
        sid = await count(app, {"beras": 100 + qty})
        done = await submit(app, sid)
        assert done["status"] == ("awaiting_approval" if menunggu else "posted")
        for path, body in ((f"{ADJ}/{a['id']}/approve", {}), ("/api/approvals/quick-action", {
                "entity_type": "stock_adjustment", "entity_id": a["id"], "action": "approve"})):
            msg = await no(app, "POST", path, body, by="gudang2", status=409, code="WASTE_ALREADY_COUNTED")
            assert f"Beras sudah dihitung di opname {done['doc_no']}" in msg and "Tolak catatan ini" in msg
            assert ("menambah" if qty > 0 else "mengurangi") in msg and "rusak" not in msg
            assert ("hitungan opnamenya yang salah" in msg) is (reason not in ("waste", "damage", "expired"))
        assert await movements(db, a["id"]) == 0 and await transit(db) == (0, 0)
        assert (await ok(app, "POST", f"{ADJ}/{a['id']}/reject", {"reason": "sudah masuk opname"}, by="gudang2"))["status"] == "rejected"
        await ok(app, "POST", f"{ADJ}/{other['id']}/approve", by="gudang2")       # gula tidak dihitung di opname itu
        if menunggu:                                                              # selisih opname itu sendiri tidak ikut tertahan
            await ok(app, "POST", f"/api/inventory/opname/{sid}/approve", by="gudang2")
        assert await stock("o1", "gula") == 9 and await stock("o1") == 100 + qty and await transit(db) == (0, 0)
    run(go())


@pytest.mark.parametrize("reason, qty", [("damage", -5), ("correction", -5), ("correction", 5)])
@pytest.mark.parametrize("dicatat, tanggal, ditahan", [
    ("2026-12-09", None, True),              # dicatat sebelum dihitung
    ("2026-12-11", "2026-12-08", True),      # baru dicatat sesudahnya, tetapi kejadiannya sebelum dihitung
    ("2026-12-09", "2026-12-12", False),     # dicatat lebih dulu untuk kejadian sesudah dihitung
    ("2026-12-11", None, False)])            # kejadiannya sesudah dihitung
def test_penyesuaian_ditahan_menurut_tanggal_kejadiannya(app, db, jam, reason, qty, dicatat, tanggal, ditahan):
    async def go():
        async def note():
            jam(dicatat)
            return await adjust(app, qty, reason=reason, **({"adjustment_date": tanggal} if tanggal else {}))
        jam("2026-12-01")
        await buy("o1", "beras", 100)
        a = await note() if dicatat < "2026-12-10" else None
        jam("2026-12-10")
        await submit(app, await count(app, {"beras": 100 + qty}))
        a = a or await note()
        jam("2026-12-12")
        if ditahan:
            msg = await no(app, "POST", f"{ADJ}/{a['id']}/approve", by="gudang2", status=409, code="WASTE_ALREADY_COUNTED")
            assert "pada 10 Des 2026" in msg and f"bertanggal {(tanggal or dicatat)[-2:].lstrip('0')} Des 2026" in msg
        else:
            await ok(app, "POST", f"{ADJ}/{a['id']}/approve", by="gudang2")
        assert await stock("o1") == 100 + qty * (1 if ditahan else 2) and await transit(db) == (0, 0)
    run(go())


def test_penyesuaian_batch_yang_tidak_dihitung_tidak_ditahan(app, db):
    """Hanya batch A yang dihitung: koreksi batch B belum tercermin di opname itu. Penyesuaian berisi barang yang sudah dan
    belum dihitung ditahan, dan jalan keluarnya disebut."""
    async def go():
        for no_, exp in (("A", "2027-02-01"), ("B", "2027-03-01")):
            await buy("o1", "susu", 10, batch_no=no_, expiry_date=exp)
        await buy("o1", "beras", 10)
        ids = {b["batch_no"]: b["id"] async for b in db.inventory_batches.find({"item_id": "susu"})}

        async def fix(*lines):
            return await ok(app, "POST", ADJ, {"outlet_id": "o1", "reason": "correction", "lines": list(lines)}, by="gudang")
        a, b = [await fix({"item_id": "susu", "qty_delta": -2, "batch_id": ids[k]}) for k in "AB"]
        mix = await fix({"item_id": "susu", "qty_delta": -2, "batch_id": ids["A"]}, {"item_id": "beras", "qty_delta": -1})
        s = await ok(app, "POST", "/api/inventory/opname/start", {"outlet_id": "o1"}, by="staff")
        await ok(app, "PATCH", f"/api/inventory/opname/{s['id']}/lines", {"lines": [{"item_id": "susu", "batch_id": ids["A"], "counted_qty": 8}]}, by="staff")
        await ok(app, "POST", f"/api/inventory/opname/{s['id']}/submit", {"confirmed_item_ids": ["susu"]}, by="staff")
        await no(app, "POST", f"{ADJ}/{a['id']}/approve", by="gudang2", status=409, code="WASTE_ALREADY_COUNTED")
        msg = await no(app, "POST", f"{ADJ}/{mix['id']}/approve", by="gudang2", status=409, code="WASTE_ALREADY_COUNTED")
        assert msg.startswith("Susu UHT sudah dihitung") and "buat lagi tanpa barang itu" in msg
        await ok(app, "POST", f"{ADJ}/{b['id']}/approve", by="gudang2")
        assert {x["batch_no"]: x["qty_remaining"] async for x in db.inventory_batches.find({"item_id": "susu"})} == {"A": 8, "B": 8}
        assert await stock("o1", "susu") == 16 and await stock("o1") == 10 and await transit(db) == (0, 0)
    run(go())


def test_barang_rusak_dua_jenjang_ditahan_di_jenjang_kedua(app, db):
    """Jenjang pertama setuju, lalu opname dibukukan: penyetuju berikutnya ditahan dan masih bisa menolak."""
    from services import approval_service

    async def go():
        await approval_service.seed_defaults()                                   # ≥ Rp 500.000: orang gudang, lalu keuangan
        await limits(db, opname_approval_idr=5_000_000)
        await buy("o1", "beras", 100)
        a = await adjust(app, -60)
        assert (await ok(app, "POST", f"{ADJ}/{a['id']}/approve", by="gudang2"))["status"] == "awaiting_approval"
        await submit(app, await count(app, {"beras": 40}))
        await no(app, "POST", f"{ADJ}/{a['id']}/approve", by="bos", status=409, code="WASTE_ALREADY_COUNTED")
        doc = await db.adjustments.find_one({"id": a["id"]})
        assert doc["status"] == "awaiting_approval" and len(doc["approval_chain"]) == 1 and await stock("o1") == 40
        assert (await ok(app, "POST", f"{ADJ}/{a['id']}/reject", {"reason": "sudah masuk opname"}, by="bos"))["status"] == "rejected"
    run(go())


@pytest.mark.parametrize("sumber, reason, qty", [("toko", "rusak", -5), ("gudang", "damage", -5), ("gudang", "correction", -5),
                                                ("gudang", "correction", 5)])
def test_penyesuaian_disahkan_bersamaan_dengan_opname(app, db, monkeypatch, sumber, reason, qty):
    """Siapa pun yang lebih dulu, 5 kg itu hanya dihitung sekali."""
    async def go():
        await buy("o1", "beras", 100)
        w = await (report(app, cause=reason) if sumber == "toko" else adjust(app, qty, reason=reason))
        path, by = (f"{W}/{w['id']}/approve", ("manager", "gudang")) if sumber == "toko" else (f"{ADJ}/{w['id']}/approve", ("gudang2", "bos"))
        sid = await count(app, {"beras": 100 + qty})
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(call(app, "POST", f"/api/inventory/opname/{sid}/submit", {}, user=who("staff")),
                                  *(call(app, "POST", path, {}, user=who(x)) for x in by))
        assert rs[0].status_code == 200, rs[0].text[:300]
        won = [r for r in rs[1:] if r.status_code == 200]
        assert len(won) <= 1 and {r.status_code for r in rs[1:]} <= {200, 409}, [r.text[:200] for r in rs]
        assert await stock("o1") == 100 + qty and await transit(db) == (0, 0)
        assert await movements(db, w["id"]) + await movements(db, sid) == 1
        assert (await db.adjustments.find_one({"id": w["id"]}))["status"] == ("approved" if won else "submitted")
    run(go())


def test_opname_menyebut_penyesuaian_gudang_yang_belum_disahkan(app, db):
    """Penyesuaian gudang, apa pun alasan dan arahnya, sama akibatnya dengan catatan toko: tampak sebagai selisih, dan
    pengesahannya ditahan begitu barangnya sudah dihitung."""
    async def go():
        for item in ("beras", "gula"):
            await buy("o1", item, 100)

        a = await adjust(app)
        g = await adjust(app, 5, item="gula", reason="correction")
        sid = await count(app, {"beras": 95, "gula": 100})

        async def warned():
            return (await ok(app, "GET", f"/api/inventory/opname/{sid}/submit-preview", by="staff"))["pending_waste"]
        assert await warned() == ["Beras", "Gula"]
        await db.adjustments.update_one({"id": g["id"]}, {"$set": {"status": "rejected"}})
        await db.adjustments.update_one({"id": a["id"]}, {"$set": {"status": "awaiting_approval"}})      # jenjang pertama sudah setuju
        assert await warned() == ["Beras"]
        await ok(app, "POST", f"/api/inventory/adjustments/{a['id']}/approve", by="bos")
        assert await warned() == [] and await stock("o1") == 95
    run(go())


def test_m194_disahkan_bersamaan_dikurangi_sekali(app, db, monkeypatch):
    from services._inventory.store_waste import approve_waste, reject_waste

    async def go():
        await buy("o1", "beras", 100)
        w = await report(app)
        m, g = await person("manager"), await person("gudang")
        yield_db_ops(monkeypatch)
        good, bad = await race(approve_waste(w["id"], user=m), approve_waste(w["id"], user=g), approve_waste(w["id"], user=m),
                               reject_waste(w["id"], user=g, reason="bersamaan"))
        assert len(good) == 1 and all(isinstance(e, AuroraException) and e.status_code == 409 for e in bad), bad
        won = good[0]["status"] == "approved"
        assert await stock("o1") == (95 if won else 100) and await movements(db, w["id"]) == (1 if won else 0)
    run(go())


def test_m194_klik_ganda_menyimpan_satu_catatan(app, db, monkeypatch):
    """Kunci yang sama (klik ganda, sinyal putus lalu dikirim ulang) → satu catatan & satu pemberitahuan. Kunci berbeda = dua
    kejadian: keduanya tersimpan bernomor sendiri dan diputus satu per satu; stok belum berubah oleh keduanya."""
    async def go():
        await buy("o1", "beras", 100)
        body = {"outlet_id": "o1", "cause": "rusak", "lines": [{"item_id": "beras", "qty": 1}]}

        def kirim(by, key):
            return call(app, "POST", "/api/inventory/waste", body, user=who(by), key=key)
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(kirim("staff", "klik-ganda-1") for _ in range(4)))
        assert 200 in {r.status_code for r in rs} <= {200, 409}, [r.text[:200] for r in rs]        # yang kalah: diulang atau 409
        ulang = await kirim("staff", "klik-ganda-1")
        ids = {r.json()["data"]["id"] for r in (*rs, ulang) if r.status_code == 200}
        assert len(ids) == 1 and await db.adjustments.count_documents({"waste_report": True}) == 1
        assert len(await told(db, "manager", "Bahan terbuang menunggu")) == 1
        rs = await asyncio.gather(kirim("dapur", "dapur-1"), kirim("bar", "bar-1"))
        docs = [r.json()["data"] for r in rs]
        assert len({d["id"] for d in docs} | ids) == 3 and docs[0]["doc_no"] != docs[1]["doc_no"]
        assert await stock("o1") == 100
    run(go())


def test_m194_antrean_pusat_persetujuan_dan_terpisah_dari_penyesuaian(app, db):
    async def go():
        await buy("o1", "beras", 100)
        w = await report(app, by="floor")
        row, = await queue("manager", "stock_waste")
        assert (row["entity_id"], row["amount"]) == (w["id"], 50_000) and w["id"] in row["link"]
        assert not await queue("manager2", "stock_waste") and not await queue("floor", "stock_waste")
        assert not await queue("gudang", "stock_adjustment")                      # tidak ikut antrean penyesuaian biasa
        await no(app, "POST", f"/api/inventory/adjustments/{w['id']}/approve", by="bos", status=404)
        await ok(app, "POST", "/api/approvals/quick-action", {"entity_type": "stock_waste", "entity_id": w["id"],
                                                              "action": "approve"}, by="manager")
        assert await stock("o1") == 95 and not await queue("manager", "stock_waste")
    run(go())


# ───────────────────────── M-160 selisih harga barang datang di Pusat Persetujuan ─────────────────────────

GR = "/api/procurement/grs"
QUICK = "/api/approvals/quick-action"


async def beda_harga(app, db, *, inv="INV-7", harga=15_000) -> dict:
    """PO sungguhan 10 kg × Rp 12.000, lalu staf gudang mencatat barang datang dengan harga invoice `harga`."""
    for key, code in (("pm", "PROCUREMENT_MANAGER"), ("fm", "FINANCE_MANAGER"), ("fm2", "FINANCE_MANAGER"), ("gdg", "INVENTORY_STAFF")):
        if not await db.users.find_one({"id": f"u-{key}"}):
            role = await db.roles.find_one({"code": code, "deleted_at": None})
            await db.users.insert_one({"id": f"u-{key}", "email": f"{key}@contoh.com", "full_name": f"Orang {key}", "status": "active",
                                       "outlet_ids": ["o1"] if key == "gdg" else ["*"], "role_ids": [role["id"]], "deleted_at": None})
    P = "/api/procurement/pos"
    po = await ok(app, "POST", P, {"vendor_id": "v1", "outlet_id": "o1", "expected_delivery_date": today_str(), "payment_terms_days": 14,
                                   "lines": [{"item_id": "beras", "item_name": "Beras", "qty": 10, "unit": "kg", "unit_cost": 12_000}]}, by="bos")
    await ok(app, "POST", f"{P}/{po['id']}/submit", by="bos")
    await ok(app, "POST", f"{P}/{po['id']}/approve", {}, by="pm")
    await ok(app, "POST", f"{P}/{po['id']}/send", by="pm")
    return await ok(app, "POST", GR, {"vendor_id": "v1", "outlet_id": "o1", "po_id": po["id"], "invoice_no": inv, "lines": [
        {"item_id": "beras", "po_line_index": 0, "qty_received": 10, "unit": "kg", "unit_cost": harga}]}, by="gdg")


def test_m160_selisih_harga_diputus_dari_pusat_persetujuan(app, db):
    async def go():
        gr = await beda_harga(app, db)
        assert gr["match_status"] == "variance"
        row, = await queue("fm", "gr_price_variance")
        assert (row["title"], row["amount"], row["party"], row["outlet_name"]) == (gr["doc_no"], 30_000, "Pemasok Uji", "Toko Satu")
        assert row["summary"] == "Beras 10 kg: harga PO Rp 12.000, harga invoice Rp 15.000. Invoice INV-7"
        assert row["can_reject"] is False and row["note_label"] and row["link"].endswith(gr["id"])
        for orang in ("gdg", "gudang", "manager", "pm"):
            assert await queue(orang, "gr_price_variance") == [], orang
        body = {"entity_type": "gr_price_variance", "entity_id": gr["id"], "action": "approve", "note": "Harga pasar naik"}
        await no(app, "POST", QUICK, body, by="gudang", status=403)
        await no(app, "POST", QUICK, {**body, "note": " "}, by="fm", status=400)                      # catatannya wajib
        assert "batalkan penerimaan" in await no(app, "POST", QUICK, {**body, "action": "reject", "reason": "x"}, by="fm", status=400)
        await ok(app, "POST", QUICK, body, by="fm")
        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
        assert (ap["match_status"], ap["match_approved_by"], ap["match_approval_note"]) == ("variance_approved", "u-fm", "Harga pasar naik")
        assert await queue("fm2", "gr_price_variance") == []
        assert len(await told(db, "gdg", "disetujui")) == 1                                          # pencatatnya diberi tahu
    run(go())


def test_m160_gr_batal_atau_cocok_tidak_masuk_antrean_dan_wa_harus_lewat_aplikasi(app, db):
    async def go():
        from services import approval_service, procurement_service as ps
        cocok = await beda_harga(app, db, inv="INV-8", harga=12_000)
        assert cocok["match_status"] == "matched" and await queue("fm", "gr_price_variance") == []
        gr = await beda_harga(app, db, inv="INV-9")
        assert await approval_service.document_amount("gr_price_variance", gr["id"], await person("fm")) is None
        await ps.reverse_gr(gr["id"], user=BOS, reason="Salah vendor")
        assert await queue("fm", "gr_price_variance") == []
    run(go())


def test_m160_dua_penyetuju_bersamaan_hanya_satu_yang_tercatat(app, db, monkeypatch):
    async def go():
        gr = await beda_harga(app, db)
        body = {"entity_type": "gr_price_variance", "entity_id": gr["id"], "action": "approve", "note": "Setuju"}
        yield_db_ops(monkeypatch)
        (a, b), _ = await race(call(app, "POST", "/api/approvals/quick-action", body, user=who("fm")),
                               call(app, "POST", "/api/approvals/quick-action", body, user=who("fm2")))
        assert sorted((a.status_code, b.status_code))[0] == 200 and max(a.status_code, b.status_code) >= 400, (a.text, b.text)
        assert await db.audit_log.count_documents({"entity_id": gr["id"], "action": "approve_match_variance"}) == 1
        assert len(await told(db, "gdg", "disetujui")) == 1
        late = await no(app, "POST", f"{GR}/{gr['id']}/approve-match", {"note": "Setuju"}, by="fm2", status=400)
        assert late == "Selisih harga GR ini sudah disetujui. Muat ulang halaman."
    run(go())


def test_nama_status_di_pesan_sama_dengan_layar():
    """Kode status ("receiving") tidak boleh sampai ke pengguna, dan katanya sama dengan pill di layar."""
    import re
    from pathlib import Path

    from core.status_labels import STATUS_LABELS, status_label
    root = Path(__file__).resolve().parents[2]
    pill = (root / "frontend/src/components/shared/StatusPill.jsx").read_text(encoding="utf-8")
    shown = dict(re.findall(r'^  (\w+): \["([^"]+)"', pill, re.M))
    assert {k: shown.get(k) for k in STATUS_LABELS} == STATUS_LABELS
    assert (status_label("variance_approved"), status_label("status_baru"), status_label(None)) == ("Selisih Disetujui", "Status baru", "—")
    raw = re.compile(r"""\{\w+(\.get\(["'](\w+_)?status["']\)|\[["'](\w+_)?status["']\])[}!:]""")
    files = [*(root / "backend/services/_inventory").glob("*.py"), root / "backend/services/inventory_service.py",
             root / "backend/services/procurement_service.py", *(root / "backend/services/_hr").glob("*.py"),
             *(root / "backend/services/_hr_payroll").glob("*.py"), root / "backend/services/leave_service.py",
             root / "backend/services/self_service.py"]
    assert [f"{f.name}: {ln.strip()}" for f in files for ln in f.read_text(encoding="utf-8").splitlines() if raw.search(ln) and "ptkp_status" not in ln] == []
