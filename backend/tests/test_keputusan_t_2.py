"""Keputusan pemilik 2026-12-25, paket T bagian 2 — kas kecil toko (tanpa jaringan).

- M-240: staf memilih kategori pengeluaran; akun pembukuannya terisi otomatis dari daftar yang diatur keuangan.
- M-382: batas kas kecil di Aturan Bisnis sungguh dijalankan: di atas batas menunggu persetujuan orang lain, foto struk wajib.
"""
import pytest

from core.clock import today_str
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.race import race, yield_db_ops
from tests.test_uat_a import PNG

KASIR = ["outlet.petty_cash.create", "outlet.petty_cash.read"]
PENYETUJU = ["finance.payment.approve", "outlet.daily_sales.validate", "outlet.petty_cash.read"]
ATURAN = {"approval_threshold": 100_000, "max_per_txn": 300_000, "monthly_limit": 500_000, "require_receipt": False}
URL = "/api/outlet/petty-cash"


@pytest.fixture()
def db(monkeypatch, tmp_path):
    from services import gl_mapping
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    mdb = fresh_db(monkeypatch, "keputusan_t_2")
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="pemilik@contoh.com", password="Uji#Acak-2026x")
        await mdb.brands.insert_one({"id": "b-1", "code": "B1", "name": "Brand 1", "deleted_at": None})
        for oid in ("o-1", "o-2"):
            await mdb.outlets.insert_one({"id": oid, "code": oid.upper(), "name": f"Toko {oid}", "brand_id": "b-1",
                                          "status": "active", "deleted_at": None})
    run(seed())
    return mdb


async def _orang(db) -> dict:
    return {"kasir": await make_user(db, KASIR, outlet_ids=["o-1"], uid="u-kasir"),
            "fin": await make_user(db, PENYETUJU, uid="u-fin"),
            "fin_o2": await make_user(db, PENYETUJU, outlet_ids=["o-2"], uid="u-fin-o2"),
            "bayar_saja": await make_user(db, ["finance.payment.approve"], uid="u-bayar"),
            "dua_peran": await make_user(db, [*KASIR, *PENYETUJU], uid="u-dua"),
            "akun": await make_user(db, ["finance.coa.manage", "finance.coa.read"], uid="u-akun")}


async def _aturan(rule_data: dict, **scope) -> dict:
    """Aturan Bisnis lewat pembuat aslinya."""
    from services import business_rules_service as br
    return await br.create_rule({"rule_type": "petty_cash_policy", "scope_type": "outlet", "scope_id": "o-1", "name": "Kas kecil",
                                 "effective_from": "2026-01-01", "rule_data": rule_data, "active": True, **scope},
                                user={"id": "u-admin"})


async def _saldo(c, o, amount=2_000_000):
    """Isi laci kas kecil lewat alur resmi (ajukan, lalu disetujui orang lain)."""
    r = await c.post(URL, headers=o["kasir"], json={"outlet_id": "o-1", "type": "replenish", "amount": amount,
                                                    "txn_date": today_str(), "description": "Isi ulang"})
    r = await c.post(f"{URL}/{r.json()['data']['id']}/approve", headers=o["fin"])
    assert r.status_code == 200, r.text


async def _belanja(c, h, amount, **body):
    return await c.post(URL, headers=h, json={"outlet_id": "o-1", "type": "purchase", "amount": amount, "txn_date": today_str(),
                                              "description": "Es batu", "category_id": "bahan", **body})


async def _coa(db, code) -> str:
    return (await db.chart_of_accounts.find_one({"code": code, "deleted_at": None}))["id"]


async def _kabar(db, uid) -> list[str]:
    return [n["title"] async for n in db.notifications.find({"user_id": uid, "source_type": "petty_cash"})]


# ───────────────────────────── M-240: kategori ─────────────────────────────

def test_m240_akun_terisi_dari_kategori_dan_akun_bebas_ditolak(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            await _saldo(c, o)
            info = (await c.get(f"{URL}/form-info", headers=o["kasir"], params={"outlet_id": "o-1"})).json()["data"]
            r = await _belanja(c, o["kasir"], 50_000, category_id="kebersihan")
            tolak = [await _belanja(c, o["kasir"], 50_000, gl_account_id=await _coa(db, "5101")),
                     await _belanja(c, o["kasir"], 50_000, category_id=None),
                     await _belanja(c, o["kasir"], 50_000, category_id="tidak-ada")]
            lain = await c.get(f"{URL}/form-info", headers=o["kasir"], params={"outlet_id": "o-2"})
        je = await db.journal_entries.find_one({"id": r.json()["data"]["journal_entry_id"]})
        return info, r.json()["data"], [(t.status_code, t.json()["errors"][0]["field"]) for t in tolak], lain.status_code, je, \
            await _coa(db, "5301"), await db.petty_cash_transactions.count_documents({"type": "purchase"})

    info, t, tolak, lain, je, akun, n = run(go())
    assert [k["name"] for k in info["categories"]] == ["Bahan", "Kebersihan", "Parkir & Transport", "ATK", "Perbaikan kecil", "Lain-lain"]
    assert all(set(k) == {"id", "name"} for k in info["categories"]) and info["policy"] is None
    assert (t["status"], t["category_name"], t["gl_account_id"]) == ("posted", "Kebersihan", akun)
    assert [ln["coa_id"] for ln in je["lines"] if ln["dr_sen"]] == [akun]
    assert tolak == [(400, "gl_account_id"), (400, "category_id"), (400, "category_id")] and lain == 403 and n == 1


def test_m240_kategori_hanya_diatur_keuangan_dan_harus_akun_beban(db):
    async def go():
        o = await _orang(db)
        url, out = "/api/finance/gl-mapping/petty-cash-categories", {}
        beban, kas = await _coa(db, "5303"), await _coa(db, "1101")
        async with client() as c:
            async def simpan(rows, h=None):
                return await c.put(url, headers=h or o["akun"], json={"categories": rows})
            out["kasir"] = (await simpan([{"name": "Gas", "gl_account_id": beban}], o["kasir"])).status_code
            out["kas"] = await simpan([{"name": "Gas", "gl_account_id": kas}])
            out["kembar"] = await simpan([{"name": "bahan", "gl_account_id": beban}])
            r = await simpan([{"name": "Gas", "gl_account_id": beban},
                              {"id": "atk", "name": "ATK", "gl_account_id": beban, "active": False}])
            out["simpan"] = (r.status_code, {k["name"]: (k["active"], k["coa_code"]) for k in r.json()["data"]})
            out["layar"] = len((await c.get("/api/finance/gl-mapping", headers=o["akun"])).json()["data"]["petty_cash_categories"])
            await _saldo(c, o)
            out["nonaktif"] = (await _belanja(c, o["kasir"], 10_000, category_id="atk")).status_code
            baru = next(k["id"] for k in r.json()["data"] if k["name"] == "Gas")
            out["baru"] = (await _belanja(c, o["kasir"], 10_000, category_id=baru)).json()["data"]["gl_account_id"] == beban
        out["audit"] = await db.audit_log.count_documents({"entity_type": "petty_cash_categories"})
        return out

    o = run(go())
    assert o["kasir"] == 403
    assert o["kas"].status_code == 400 and "seharusnya expense" in o["kas"].text
    assert o["kembar"].status_code == 400 and "sudah dipakai" in o["kembar"].text
    code, rows = o["simpan"]
    assert code == 200 and rows["Gas"] == (True, "5303") and rows["ATK"] == (False, "5303") and rows["Bahan"] == (True, "5101")
    assert len(rows) == 7 == o["layar"]                       # yang tidak dikirim tidak hilang
    assert o["nonaktif"] == 400 and o["baru"] and o["audit"] == 1


def test_m240_akun_yang_dipakai_kategori_tidak_bisa_dihapus_dan_dokumen_lama_terbaca(db):
    async def go():
        from services.master_refs import references_to
        o = await _orang(db)
        await db.petty_cash_transactions.insert_one({      # bentuk sebelum M-240: akun dipilih sendiri, tanpa kategori
            "id": "pc-lama", "outlet_id": "o-1", "type": "purchase", "amount": 25_000.0, "amount_sen": 2_500_000, "money_v": 1,
            "txn_date": today_str(), "status": "posted", "gl_account_id": await _coa(db, "5101"), "deleted_at": None})
        async with client() as c:
            r = await c.get(URL, headers=o["kasir"], params={"outlet_id": "o-1"})
        return await references_to("chart_of_accounts", await _coa(db, "5304")), r.status_code, r.json()["data"][0]["id"]

    refs, code, id_ = run(go())
    assert any("kategori kas kecil (Perbaikan kecil)" in x for x in refs)
    assert (code, id_) == (200, "pc-lama")


# ───────────────────────────── M-382: batas & struk ─────────────────────────────

@pytest.mark.parametrize("aturan,nominal,sebab", [
    ({"approval_threshold": 100_000}, 99_999, None),
    ({"approval_threshold": 100_000}, 100_000, None),                                    # tepat di batas = boleh
    ({"approval_threshold": 100_000}, 100_001, "Di atas batas tanpa persetujuan Rp 100.000"),
    ({"approval_threshold": 100_000, "max_per_txn": 300_000}, 300_001, "Di atas maksimum per transaksi Rp 300.000"),
    ({"monthly_limit": 500_000}, 500_000, None),
    ({"monthly_limit": 500_000}, 500_001, "di atas batas sebulan Rp 500.000"),
    ({"approval_threshold": 0}, 1, "Di atas batas tanpa persetujuan Rp 0"),              # 0 = semua menunggu
    ({"approval_threshold": None, "max_per_txn": None, "monthly_limit": None}, 1_500_000, None),    # kosong = tanpa batas
])
def test_m382_di_bawah_tepat_dan_di_atas_batas(db, aturan, nominal, sebab):
    async def go():
        from services import outlet_service
        o = await _orang(db)
        await _aturan({**aturan, "require_receipt": False})
        async with client() as c:
            await _saldo(c, o)
            r = await _belanja(c, o["kasir"], nominal)
        assert r.status_code == 200, r.text
        return r.json()["data"], await outlet_service.petty_cash_balance("o-1")

    t, saldo = run(go())
    if sebab is None:
        assert (t["status"], t["approval_reasons"], saldo) == ("posted", [], 2_000_000 - nominal)
    else:
        assert t["status"] == "pending_approval" and sebab in t["approval_reasons"][0]
        assert saldo == 2_000_000 and t["journal_entry_id"] is None


def test_m382_batas_sebulan_menghitung_yang_menunggu_bukan_yang_ditolak(db):
    async def go():
        o = await _orang(db)
        await _aturan(ATURAN)
        async with client() as c:
            await _saldo(c, o)

            async def belanja(n):
                return (await _belanja(c, o["kasir"], n)).json()["data"]
            besar = await belanja(450_000)                              # menunggu (di atas per transaksi)
            kedua = await belanja(60_000)                               # 510.000 > 500.000
            info = (await c.get(f"{URL}/form-info", headers=o["kasir"], params={"outlet_id": "o-1"})).json()["data"]
            for t in (besar, kedua):
                r = await c.post(f"{URL}/{t['id']}/reject", headers=o["fin"], json={"reason": "Tidak perlu"})
                assert r.status_code == 200, r.text
            return kedua, info, await belanja(60_000)

    kedua, info, ketiga = run(go())
    assert kedua["status"] == "pending_approval" and "menjadi Rp 510.000" in kedua["approval_reasons"][0]
    assert info["month_spent"] == 510_000 and info["policy"] == ATURAN
    assert ketiga["status"] == "posted"


def test_m382_foto_struk_wajib_dan_harus_berkas_yang_diunggah(db):
    async def go():
        o = await _orang(db)
        await _aturan({"approval_threshold": 100_000})                  # `require_receipt` tidak diisi = wajib
        async with client() as c:
            await _saldo(c, o)
            up = await c.post("/api/uploads", headers=o["kasir"], files={"file": ("struk.png", PNG, "image/png")},
                              data={"category": "receipt", "source_type": "petty_cash"})
            url = up.json()["data"]["url"]
            return [((r := await _belanja(c, o["kasir"], 50_000, receipt_url=u)).status_code, r.text) for u in
                    (None, "sudah ada", "/api/uploads/00000000-0000-0000-0000-000000000000", url)]

    tanpa, teks, palsu, asli = run(go())
    for code, text in (tanpa, teks, palsu):
        assert code == 400 and "Foto struk wajib" in text
    assert asli[0] == 200, asli[1]


def test_m382_setuju_orang_lain_membukukan_dan_mengabari(db):
    async def go():
        from services import outlet_service
        o, out = await _orang(db), {}
        await _aturan(ATURAN)
        async with client() as c:
            await _saldo(c, o)
            t = (await _belanja(c, o["kasir"], 150_000)).json()["data"]
            milik = (await _belanja(c, o["dua_peran"], 150_000)).json()["data"]

            async def antrean(h):
                r = await c.get("/api/approvals/queue", headers=h, params={"entity_type": "petty_cash"})
                return next((x for x in r.json()["data"] if x["entity_id"] == t["id"]), None)
            out["antrean"], out["antrean_o2"] = await antrean(o["fin"]), await antrean(o["fin_o2"])
            out["kabar"] = {u: await _kabar(db, u) for u in ("u-fin", "u-fin-o2", "u-bayar", "u-kasir")}
            out["salah_orang"] = [(await c.post(f"{URL}/{t['id']}/approve", headers=o[k])).status_code
                                  for k in ("kasir", "bayar_saja", "fin_o2")]
            out["sendiri"] = (await c.post(f"{URL}/{milik['id']}/approve", headers=o["dua_peran"])).status_code
            out["setuju"] = (await c.post(f"{URL}/{t['id']}/approve", headers=o["fin"])).json()["data"]
        out["saldo"] = await outlet_service.petty_cash_balance("o-1")
        out["je"] = await db.journal_entries.find_one({"id": out["setuju"]["journal_entry_id"]})
        out["kabar_kasir"] = await _kabar(db, "u-kasir")
        out["akun"] = await _coa(db, "5101")
        return out

    o = run(go())
    assert o["antrean"] and "Pengeluaran" in o["antrean"]["title"] and "Di atas batas tanpa persetujuan" in o["antrean"]["title"]
    assert o["antrean_o2"] is None
    belanja = "Perlu persetujuan: pengeluaran kas kecil Toko o-1"
    assert o["kabar"]["u-fin"].count(belanja) == 2                      # dari kasir & dari yang berperan ganda
    assert o["kabar"]["u-fin-o2"] == [] and o["kabar"]["u-bayar"] == [] and belanja not in o["kabar"]["u-kasir"]
    assert o["salah_orang"] == [403, 403, 404] and o["sendiri"] == 403
    assert (o["setuju"]["status"], o["saldo"]) == ("posted", 1_850_000)
    assert [(ln["coa_id"], ln["dr_sen"]) for ln in o["je"]["lines"] if ln["dr_sen"]] == [(o["akun"], 15_000_000)]
    assert "Kas kecil Rp 150.000 disetujui" in o["kabar_kasir"]


def test_m382_ditolak_tanpa_jurnal_dan_pembuatnya_dikabari(db):
    async def go():
        from services import outlet_service
        o = await _orang(db)
        await _aturan(ATURAN)
        async with client() as c:
            await _saldo(c, o)
            t = (await _belanja(c, o["kasir"], 150_000)).json()["data"]
            r = await c.post(f"{URL}/{t['id']}/reject", headers=o["fin"], json={"reason": "Beli di pemasok saja"})
        n = await db.notifications.find_one({"user_id": "u-kasir", "title": "Kas kecil Rp 150.000 ditolak"})
        return r.json()["data"], await outlet_service.petty_cash_balance("o-1"), n

    t, saldo, n = run(go())
    assert (t["status"], t["journal_entry_id"], saldo) == ("rejected", None, 2_000_000)
    assert n and "Alasan: Beli di pemasok saja" in n["body"]


def test_m382_dua_belanja_bersamaan_tidak_sama_sama_lolos_batas_sebulan(db, monkeypatch):
    """POST /api/outlet/petty-cash dua kali bersamaan: hanya satu yang muat di batas sebulan, sisanya menunggu atau diminta ulang."""
    async def go():
        o = await _orang(db)
        await _aturan({"monthly_limit": 100_000, "require_receipt": False})
        async with client() as c:
            await _saldo(c, o)
            yield_db_ops(monkeypatch)
            hasil, galat = await race(_belanja(c, o["kasir"], 80_000), _belanja(c, o["kasir"], 80_000, description="Gas"))
        assert not galat, galat
        return [r.status_code for r in hasil], await db.petty_cash_transactions.count_documents({"type": "purchase", "status": "posted"})

    codes, n = run(go())
    assert n == 1 and set(codes) <= {200, 409}


def test_m382_dua_penyetuju_bersamaan_satu_jurnal(db, monkeypatch):
    """POST /api/outlet/petty-cash/{id_}/approve dua kali bersamaan → satu jurnal, saldo berkurang sekali."""
    async def go():
        from services import outlet_service
        o = await _orang(db)
        await _aturan(ATURAN)
        async with client() as c:
            await _saldo(c, o)
            t = (await _belanja(c, o["kasir"], 150_000)).json()["data"]
            yield_db_ops(monkeypatch)
            hasil, galat = await race(c.post(f"{URL}/{t['id']}/approve", headers=o["fin"]),
                                      c.post(f"{URL}/{t['id']}/approve", headers=o["fin"]))
        assert not galat, galat
        return sorted(r.status_code for r in hasil), await outlet_service.petty_cash_balance("o-1"), \
            await db.journal_entries.count_documents({"source_id": t["id"]})

    codes, saldo, je = run(go())
    assert codes[0] == 200 and codes[1] in (400, 409) and (saldo, je) == (1_850_000, 1)


def test_m240_struk_kas_kecil_diusulkan_sebagai_transaksi_bukan_jurnal(db, monkeypatch):
    """Asisten AI: struk yang dibayar kas kecil → body POST /outlet/petty-cash (kategori + foto), lalu benar-benar bisa disimpan."""
    from core.exceptions import ValidationError
    from services import ai_service
    from services.ai_finance import receipts

    async def ocr(att, user):
        return {"vendor_name": "Toko Jaya", "receipt_no": "9", "receipt_date": today_str(), "total": 45_000, "tax": 0,
                "items": [{"name": "Sabun cuci"}], "confidence_overall": 0.95}, "hash-9"

    async def go():
        o = await _orang(db)
        akun = await _coa(db, "5301")

        async def tebak(*_a, **_k):
            return {"gl_id": akun, "source": "llm", "reason": "sabun"}
        monkeypatch.setattr(receipts, "_ocr", ocr)
        monkeypatch.setattr(ai_service, "categorize_expense", tebak)
        kasir = await db.users.find_one({"id": "u-kasir"})
        with pytest.raises(ValidationError, match="Pilih tokonya"):
            await receipts.analyze(kasir, ["att-9"], payment="petty")
        res = await receipts.analyze(kasir, ["att-9"], payment="petty", outlet_id="o-1")
        async with client() as c:
            await _saldo(c, o)
            r = await c.post(URL, headers=o["kasir"], json=res["items"][0]["petty_cash"])
        return res["items"][0], r

    item, r = run(go())
    assert item["journal"] is None and item["kategori"] == "Kebersihan"
    assert r.status_code == 200, r.text
    assert (r.json()["data"]["status"], r.json()["data"]["amount"], r.json()["data"]["category_id"]) == ("posted", 45_000, "kebersihan")


# ───────────────────────────── M-382: jejak perubahan batas ─────────────────────────────
RULES = "/api/admin/business-rules"


async def _buat(c, h, data, *, jenis="control_limits_policy", scope=("group", "*"), ganti=None, **isi):
    return await c.post(RULES, headers=h, params={"replace": ganti} if ganti is not None else None, json={
        "rule_type": jenis, "scope_type": scope[0], "scope_id": scope[1], "name": "Batas Group", "rule_data": data, "active": True, **isi})


async def _batas(c, h, **data) -> dict:
    r = await _buat(c, h, data)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _daftar(c, h, jenis="control_limits_policy") -> list[dict]:
    r = await c.get(RULES, headers=h, params={"rule_type": jenis})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_m382_perubahan_batas_meninggalkan_jejak_di_riwayat(db):
    """PATCH/archive aturan: daftar yang dipakai layar memuat nilai lama → baru, siapa, dan kapan; simpan tanpa perubahan tidak
    menambah jejak; nilai baru langsung dipakai."""
    from services.control_limits import get_limits

    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        b = await make_user(db, ["admin.business_rules.manage"], uid="u-budi")
        async with client() as c:
            r = await _batas(c, a, opname_approval_idr=500_000, cash_deposit_days=2)
            url = f"{RULES}/{r['id']}"
            x = await c.patch(url, headers=b, json={"rule_data": {"opname_approval_idr": 1_000_000, "cash_deposit_days": 2,
                                                                  "card_settlement_days": 4}, "description": ""})
            assert x.status_code == 200, x.text
            limits = await get_limits()
            await c.patch(url, headers=b, json={"rule_data": x.json()["data"]["rule_data"], "name": "Batas Group"})
            await c.post(f"{url}/archive", headers=a)
            palsu = await c.patch(url, headers=a, json={"change_log": []})
            rows = (await c.get(RULES, headers=a, params={"rule_type": "control_limits_policy"})).json()["data"]
        audit = [d async for d in db.audit_log.find({"entity_id": r["id"], "action": "update"})]
        return limits, palsu.status_code, rows, audit

    limits, palsu, rows, audit = run(go())
    assert (limits["opname_approval_idr"], limits["card_settlement_days"]) == (1_000_000, 4)
    assert len(rows) == 1 and palsu == 422                       # jejak tidak bisa ditimpa lewat API
    arsip, ubah, buat = rows[0]["change_log"]                    # terbaru di atas; simpan tanpa perubahan tidak tercatat
    assert (buat["action"], buat["by_name"]) == ("create", "u-rina")
    assert {"field": "rule_data.opname_approval_idr", "after": 500_000} in buat["changes"]
    assert (arsip["by_name"], arsip["changes"]) == ("u-rina", [{"field": "active", "before": True, "after": False}])
    assert ubah["by_name"] == "u-budi" and ubah["at"][:4].isdigit()
    assert ubah["changes"] == [{"field": "rule_data.opname_approval_idr", "before": 500_000, "after": 1_000_000},
                               {"field": "rule_data.card_settlement_days", "after": 4}]
    assert (audit[0]["user_id"], audit[0]["before"]["rule_data"]["opname_approval_idr"],
            audit[0]["after"]["rule_data"]["opname_approval_idr"]) == ("u-budi", 500_000, 1_000_000)
    assert all("change_log" not in (d["after"] or {}) for d in audit)


def test_m382_mengubah_aturan_lama_tidak_mengalahkan_yang_dijadwalkan(db):
    """Nomor versi menentukan aturan mana yang menang, jadi perubahan dicatat tanpa menaikkannya."""
    from services.control_limits import get_limits

    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            lama = await _batas(c, a, opname_approval_idr=500_000)
            r = await _buat(c, a, {"opname_approval_idr": 2_000_000}, effective_from="2099-01-01", ganti=True)
            assert r.status_code == 200, r.text
            r = await c.patch(f"{RULES}/{lama['id']}", headers=a, json={"rule_data": {"opname_approval_idr": 700_000}})
            assert r.status_code == 200, r.text
        return [(await get_limits(on_date=d))["opname_approval_idr"] for d in (today_str(), "2099-02-01")]

    assert run(go()) == [700_000, 2_000_000]


def test_m382_dua_perubahan_bersamaan_jejaknya_tetap_benar(db, monkeypatch):
    """PATCH bersamaan: tiap perubahan yang tersimpan punya jejak yang bersambung; yang kalah diminta memuat ulang (409)."""
    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            r = await _batas(c, a, opname_approval_idr=100)
            yield_db_ops(monkeypatch)
            hasil, galat = await race(*(c.patch(f"{RULES}/{r['id']}", headers=a, json={"rule_data": {"opname_approval_idr": n}})
                                        for n in (200, 300)))
        assert not galat, galat
        return [x.status_code for x in hasil], await db.business_rules.find_one({"id": r["id"]})

    codes, doc = run(go())
    steps = [(ch["before"], ch["after"]) for e in doc["change_log"] if e.get("action") != "create" for ch in e["changes"]]
    assert set(codes) <= {200, 409} and codes.count(200) == len(steps) >= 1
    assert steps[0][0] == 100 and steps[-1][1] == doc["rule_data"]["opname_approval_idr"]
    assert all(steps[i][1] == steps[i + 1][0] for i in range(len(steps) - 1))


# ───────────────────────────── M-382: aturan satu toko tidak melonggarkan batas lain ─────────────────────────────

BATAS_GROUP = {"opname_approval_idr": 100_000, "transfer_loss_approval_idr": 50_000, "incentive_max_pct": 0.03,
               "advance_max_salary_multiple": 0.5}


def test_m382_aturan_toko_hanya_mengganti_yang_diisi(db):
    """Isian yang tidak ada di aturan toko mengikuti brand lalu Group, untuk semua jenis aturan."""
    from services.control_limits import DEFAULT_LIMITS, get_limits
    TOKO1 = ("outlet", "o-1")

    async def go():
        o = await _orang(db)
        a = await make_user(db, ["admin.business_rules.manage", "hr.service_charge.calculate"], uid="u-rina")
        async with client() as c:
            for data, isi in (
                (BATAS_GROUP, {}), ({"cash_deposit_days": 4}, {"scope": TOKO1}),
                ({"approval_threshold": 100_000, "max_per_txn": 150_000, "monthly_limit": 900_000}, {"jenis": "petty_cash_policy"}),
                ({"require_receipt": False}, {"jenis": "petty_cash_policy", "scope": ("brand", "b-1")}),
                ({"approval_threshold": 500_000}, {"jenis": "petty_cash_policy", "scope": TOKO1}),
                ({"lb_pct": 0.02, "ld_pct": 0.01}, {"jenis": "service_charge_policy", "effective_from": "2026-01-01"}),
                ({"ld_pct": 0.03}, {"jenis": "service_charge_policy", "scope": TOKO1, "effective_from": "2026-01-01"}),
                ({"sales_deviation": {"sigma_mild": 2, "window_days": 7}}, {"jenis": "anomaly_threshold_policy"}),
                ({"sales_deviation": {"sigma_severe": 4}}, {"jenis": "anomaly_threshold_policy", "scope": TOKO1})):
                r = await _buat(c, a, data, **isi)
                assert r.status_code == 200, r.text
            await _saldo(c, o)
            belanja = [(await _belanja(c, o["kasir"], n)).json()["data"] for n in (120_000, 160_000)]     # tanpa foto struk
            sc = (await c.get("/api/hr/service-charges/policy", headers=a, params={"outlet_id": "o-1", "period": "2026-12"})).json()["data"]
            anom = (await c.get("/api/anomalies/thresholds/resolve", headers=a, params={"outlet_id": "o-1"})).json()["data"]
        return await get_limits(outlet_id="o-1"), await get_limits(outlet_id="o-2"), belanja, sc, anom

    toko1, toko2, belanja, sc, anom = run(go())
    assert toko1 == {**DEFAULT_LIMITS, **BATAS_GROUP, "cash_deposit_days": 4}
    assert toko2 == {**DEFAULT_LIMITS, **BATAS_GROUP}
    assert [(b["status"], b.get("approval_reasons")) for b in belanja] == [
        ("posted", []), ("pending_approval", ["Di atas maksimum per transaksi Rp 150.000"])]
    assert (sc["lb_pct"], sc["ld_pct"], sc["sources"]) == (0.02, 0.03, {"lb_pct": "group", "ld_pct": "outlet"})
    assert {k: anom["sales_deviation"][k] for k in ("sigma_mild", "sigma_severe", "window_days", "min_points")} == {
        "sigma_mild": 2, "sigma_severe": 4, "window_days": 7, "min_points": 7}


def test_m382_layar_menunjukkan_asal_angka_dan_aturan_toko_yang_lebih_longgar(db):
    """Aturan toko lama yang tersimpan penuh tidak diubah; layar menunjukkan isian mana yang lebih longgar dari Group."""
    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        fin = await make_user(db, ["finance.sales.validate"], uid="u-lain")
        penuh = {"opname_approval_idr": 500_000, "transfer_loss_approval_idr": 50_000, "incentive_max_pct": 0.02,
                 "advance_max_salary_multiple": None, "cash_deposit_days": 2, "card_settlement_days": 3}
        async with client() as c:
            await _batas(c, a, **BATAS_GROUP)
            await _buat(c, a, penuh, scope=("outlet", "o-1"), name="Aturan lama")
            await _buat(c, a, {"require_receipt": False}, jenis="petty_cash_policy", scope=("outlet", "o-1"))

            async def lihat(scope, jenis="control_limits_policy", h=a):
                r = await c.get(f"{RULES}/effective", headers=h, params={"rule_type": jenis, "scope_type": scope[0], "scope_id": scope[1]})
                return r.json()["data"] if r.status_code == 200 else r.status_code
            out = [await lihat(s) for s in (("outlet", "o-1"), ("outlet", "o-2"), ("group", "*"), ("brand", "b-1"))]
            out += [await lihat(("group", "*"), "petty_cash_policy"), await lihat(("group", "*"), "sales_input_schema"),
                    await lihat(("group", "*"), h=fin)]
        return out, (await db.business_rules.find_one({"name": "Aturan lama"}))["rule_data"], penuh

    (toko1, toko2, group, brand, kecil, asing, tolak), tersimpan, penuh = run(go())
    per = {f["field"]: f for f in toko1["fields"]}
    assert toko1["scope_name"] == "Toko o-1" and toko1["own_rule"]["name"] == "Aturan lama" and tersimpan == penuh
    assert [k for k, f in per.items() if f["looser"]] == ["opname_approval_idr", "advance_max_salary_multiple"]
    opname = per["opname_approval_idr"]
    assert (opname["value"], opname["source"]["scope_type"], opname["above"], opname["above_source"]["scope_name"]) == (
        500_000, "outlet", 100_000, "Group")
    ikut = {f["field"]: f for f in toko2["fields"]}
    assert toko2["own_rule"] is None and not any(f["looser"] for f in toko2["fields"])
    assert ikut["opname_approval_idr"]["value"] == 100_000 and ikut["opname_approval_idr"]["source"]["rule_name"] == "Batas Group"
    assert ikut["cash_deposit_days"]["value"] == 2 and ikut["cash_deposit_days"]["source"] is None              # bawaan
    for d in (group, brand):
        assert [(b["scope_name"], [f["field"] for f in b["fields"]]) for b in d["looser_below"]] == [
            ("Toko o-1", ["opname_approval_idr", "advance_max_salary_multiple"])]
    assert kecil["looser_below"] == []                      # tanpa aturan Group tidak ada yang dilonggarkan
    assert asing == 400 and tolak == 403


# ───────────────────────────── M-382: satu aturan aktif per lingkup & tanggal ─────────────────────────────

def test_m382_aturan_baru_menggantikan_yang_aktif_sesudah_diberi_tahu(db):
    from datetime import date, timedelta
    from core.clock import date_label
    from services.control_limits import get_limits
    kemarin = (date.fromisoformat(today_str()) - timedelta(days=1)).isoformat()

    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        b = await make_user(db, ["admin.business_rules.manage"], uid="u-budi")
        async with client() as c:
            lama = await _batas(c, a, opname_approval_idr=100_000, advance_max_salary_multiple=0.5)
            baru = {"advance_max_salary_multiple": 9}
            tanya = await _buat(c, b, baru, name="Kasbon longgar", effective_from=today_str())
            sebelum = await get_limits(), len(await _daftar(c, a))
            r = await _buat(c, b, baru, name="Kasbon longgar", effective_from=today_str(), ganti=True)
            assert r.status_code == 200, r.text
            rows = await _daftar(c, a)
            hidup = await c.patch(f"{RULES}/{lama['id']}", headers=a, json={"effective_to": None})      # menghidupkan lagi = bentrok
            arsip = (await c.post(f"{RULES}/{r.json()['data']['id']}/archive", headers=a)).status_code
            balik = await c.patch(f"{RULES}/{lama['id']}", headers=a, json={"effective_to": None})
            bentrok = await c.post(f"{RULES}/{r.json()['data']['id']}/activate", headers=a)
            ganti = await c.post(f"{RULES}/{r.json()['data']['id']}/activate", headers=a, params={"replace": True})
        return tanya, sebelum, rows, hidup, arsip, balik, bentrok, ganti, [
            (await get_limits(on_date=d))["advance_max_salary_multiple"] for d in (kemarin, today_str())]

    tanya, sebelum, rows, hidup, arsip, balik, bentrok, ganti, batas = run(go())
    assert tanya.status_code == 409 and tanya.json()["errors"][0]["code"] == "RULE_OVERLAP"
    pesan = tanya.json()["errors"][0]["message"]
    assert f'"Batas Group" berakhir {date_label(kemarin)}' in pesan and "1 isian aturan lama tidak diisi" in pesan
    assert sebelum[0]["advance_max_salary_multiple"] == 0.5 and sebelum[1] == 1             # belum ada yang berubah
    per = {r["name"]: r for r in rows}
    assert (per["Batas Group"]["effective_to"], per["Kasbon longgar"]["effective_from"]) == (kemarin, today_str())
    akhir, _buatan = per["Batas Group"]["change_log"]
    assert (akhir["by_name"], akhir["note"]) == ("u-budi", 'Digantikan aturan "Kasbon longgar"')
    assert akhir["changes"] == [{"field": "effective_to", "before": None, "after": kemarin}]
    buat = per["Kasbon longgar"]["change_log"][0]
    assert (buat["by_name"], buat["note"]) == ("u-budi", 'Menggantikan aturan "Batas Group"')
    assert {"field": "rule_data.advance_max_salary_multiple", "after": 9} in buat["changes"]
    assert hidup.status_code == 409 and arsip == 200 and balik.status_code == 200
    assert bentrok.status_code == 409 and ganti.status_code == 200 and batas == [0.5, 9]


def test_m382_aturan_sementara_lalu_aturan_lama_berlaku_lagi(db):
    """Aturan baru di tengah masa berlaku aturan lama: sesudah berakhir, batas lama kembali, bukan bawaan yang lebih longgar."""
    from services.control_limits import get_limits

    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            await _batas(c, a, opname_approval_idr=100_000)
            isi = {"data": {"opname_approval_idr": 900_000}, "effective_from": "2027-02-01", "effective_to": "2027-02-28", "name": "Promo"}
            pesan = (await _buat(c, a, **isi)).json()["errors"][0]["message"]
            assert (await _buat(c, a, **isi, ganti=True)).status_code == 200
            depan = (await _buat(c, a, {"opname_approval_idr": 1}, effective_to="2026-12-31", name="Awal")).json()["errors"][0]["message"]
            salah = await _buat(c, a, {}, effective_from="besok")
            rows = await _daftar(c, a)
        return pesan, depan, salah, rows, [(await get_limits(on_date=d))["opname_approval_idr"]
                                           for d in ("2027-01-31", "2027-02-01", "2027-02-28", "2027-03-01")]

    pesan, depan, salah, rows, batas = run(go())
    assert batas == [100_000, 900_000, 900_000, 100_000]
    assert '"Batas Group" berhenti mulai 1 Feb 2027, lalu berlaku lagi mulai 1 Mar 2027' in pesan
    assert '"Batas Group" baru berlaku mulai 1 Jan 2027' in depan and salah.status_code == 400
    lanjut = next(r for r in rows if r["effective_from"] == "2027-03-01")
    assert lanjut["change_log"][0]["note"] == 'Lanjutan aturan "Batas Group" sesudah "Promo" berakhir'


def test_m382_dua_aturan_dibuat_bersamaan_hanya_satu_yang_aktif(db, monkeypatch):
    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            yield_db_ops(monkeypatch)
            hasil, galat = await race(*(_buat(c, a, {"opname_approval_idr": n}, name=f"Batas {n}") for n in (200, 300)))
        assert not galat, galat
        return sorted(r.status_code for r in hasil), await db.business_rules.count_documents(
            {"rule_type": "control_limits_policy", "active": True})
    assert run(go()) == ([200, 409], 1)


def test_m382_data_lama_yang_bentrok_ditandai_mana_yang_dipakai(db):
    """Aturan dari versi lama aplikasi bisa bentrok: yang dipakai versi tertinggi, yang kalah tidak lagi tampil sebagai Aktif."""
    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            lama = await _batas(c, a, opname_approval_idr=1)
            doc = await db.business_rules.find_one({"id": lama["id"]}, {"_id": 0})
            doc.pop("change_log")
            await db.business_rules.insert_one({**doc, "id": "r-2", "version": 2, "name": "Kedua"})
            return {r["name"]: r for r in await _daftar(c, a)}
    per = run(go())
    assert per["Batas Group"]["overridden_by"]["name"] == "Kedua" and "overridden_by" not in per["Kedua"]
    [buat] = per["Kedua"]["change_log"]                                     # pembuatan yang belum pernah dicatat tetap terlihat
    assert (buat["action"], buat["by_name"], buat["changes"]) == ("create", "u-rina", [])


# ───────────────────────────── temuan ringan uji layar 2026-12-25 ─────────────────────────────

def test_m240_mematikan_akun_yang_dipakai_kategori_diperingatkan_dan_keuangan_diberi_tahu(db):
    async def go():
        o = await _orang(db)
        lain = await make_user(db, ["finance.coa.manage"], uid="u-akun-2")
        akun = await _coa(db, "5301")
        url = f"/api/master/chart-of-accounts/{akun}"
        async with client() as c:
            await _saldo(c, o)
            tanya = await c.patch(url, headers=o["akun"], json={"active": False})
            masih = (await db.chart_of_accounts.find_one({"id": akun})).get("active")
            ya = await c.patch(url, headers=o["akun"], json={"active": False, "confirm_in_use": True})
            staf = await _belanja(c, o["kasir"], 50_000, category_id="kebersihan")
            ulang = await c.patch(url, headers=o["akun"], json={"active": False, "name": "Beban Kebersihan"})     # sudah nonaktif
            baru = await c.post("/api/master/chart-of-accounts", headers=lain, json={
                "code": "5399", "name": "Beban Uji", "type": "expense", "normal_balance": "Dr"})
            bebas = await c.patch(f"/api/master/chart-of-accounts/{baru.json()['data']['id']}", headers=lain, json={"active": False})
        doc = await db.chart_of_accounts.find_one({"id": akun})
        kabar = [n async for n in db.notifications.find({"source_type": "petty_cash_categories"})]
        return tanya, masih, ya, staf, ulang, bebas, doc, kabar

    tanya, masih, ya, staf, ulang, bebas, doc, kabar = run(go())
    galat = tanya.json()["errors"][0]
    assert (tanya.status_code, galat["code"]) == (409, "ACCOUNT_IN_USE") and masih is not False
    assert "kategori kas kecil (Kebersihan, ATK, Lain-lain)" in galat["message"]
    assert ya.status_code == 200, ya.text
    assert doc["active"] is False and "confirm_in_use" not in doc
    assert "u-akun-2" in (penerima := [n["user_id"] for n in kabar]) and "u-akun" not in penerima      # yang mematikan sudah tahu
    assert len(penerima) == len(set(penerima))
    assert "Kebersihan, ATK, Lain-lain" in kabar[0]["body"] and kabar[0]["link"] == "/finance/gl-mapping"
    pesan = staf.json()["errors"][0]["message"]
    assert staf.status_code == 400 and "Kebersihan" in pesan and "5301" not in pesan     # staf tidak melihat kode akun
    assert ulang.status_code == 200 and bebas.status_code == 200, (ulang.text, bebas.text)


def test_m382_kalimat_anomali_menyebut_jendela_hari_yang_dipakai(db):
    from core.money import dual
    from services._anomaly.live import check_sales_live

    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            r = await _buat(c, a, {"sales_deviation": {"window_days": 7, "min_points": 3}}, jenis="anomaly_threshold_policy")
            assert r.status_code == 200, r.text
        for i in range(10, 20):
            await db.daily_sales.insert_one({
                "id": f"s-{i}", "outlet_id": "o-1", "brand_id": "b-1", "sales_date": f"2026-12-{i}", "status": "validated",
                **dual("grand_total", 100_000_000 + i * 100_000), "deleted_at": None})
        return await check_sales_live({"id": "s-20", "outlet_id": "o-1", "brand_id": "b-1", "sales_date": "2026-12-20",
                                       **dual("grand_total", 0)})
    event = run(go())
    assert "Rata-rata 7 hari sebelumnya" in event["message"] and "14" not in event["message"].split("Rata-rata")[1][:12]


def test_m382_aturan_kas_ap_yang_mulai_di_tengah_bulan_berlaku_bulan_itu(db, monkeypatch):
    """Uji layar S8: aturan mulai hari ini sudah dipakai pindai bulan berjalan; bulan lalu tetap memakai aturannya sendiri."""
    from core.clock import period_now, shift_period, today_str
    from services._anomaly import batch
    dipakai = []

    async def rekam(*, thresholds, **_):
        dipakai.append(thresholds["enabled"])
        return {"severity": "none"}
    monkeypatch.setattr(batch, "detect_ap_cash_spike", rekam)
    monkeypatch.setattr(batch, "_today_iso", lambda: today_str())

    async def go():
        a = await make_user(db, ["admin.business_rules.manage"], uid="u-rina")
        async with client() as c:
            r = await _buat(c, a, {"ap_cash_spike": {"enabled": False}}, jenis="anomaly_threshold_policy", effective_from=today_str())
            assert r.status_code == 200, r.text
        await batch.scan_ap_cash()
        await batch.scan_ap_cash(period=shift_period(period_now(), -1))
    run(go())
    n = len(dipakai) // 2
    assert n and dipakai == [False] * n + [True] * n
