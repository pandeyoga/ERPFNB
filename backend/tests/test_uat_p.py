"""UAT paket P — temuan penguji layar pembelian dan kas & bank — tanpa jaringan, data lewat produsen asli.

- Settlement bank: toko yang disebut keterangan mutasi tidak boleh dijurnal ke toko lain.
- Payment run yang dibayar satu transfer = satu kandidat rekonsiliasi; nominal yang beda harus dikonfirmasi.
- Dua rekening bank tidak boleh memakai satu akun GL; total saldo buku tidak menghitung akun yang sama dua kali.
- PPN PO dari RFQ, satuan persen pajak, dan pesan pembelian menyebut baris serta nomor dokumen.
"""
import pytest

from tests import test_p3_money_f2 as f2
from tests.test_p3_money_f2 import A, B, run
from tests.test_p2_finance_controls import _je
from tests.test_p3_money_f3 import _d, _sales, db, frozen  # noqa: F401 — fixture dipakai bersama (dunia F2/F3)
from tests.test_uat_e import _credit, _gr, _recon, _settle_world, _world


# ───────────────────────────── settlement salah toko ─────────────────────────────

async def _named_stores(db, *names: str) -> dict:
    """Toko tambahan lewat Master Data → {nama: id}."""
    from services import master_service as ms
    out = {}
    for i, name in enumerate(names):
        o = await ms.insert_record("outlets", {"code": f"S{i}", "name": name, "brand_id": "b-1", "active": True},
                                   user_id=A["id"], uniq="code")
        out[name] = o["id"]
    return out


def test_settlement_toko_bernama_umum_tidak_diusulkan_ke_toko_lain(db, frozen):
    """"The Bakery" semua katanya umum: dulu tidak dikenali, lalu penjualan The Lounge diusulkan sebagai usulan jadi."""
    async def go():
        ctx = await _settle_world(db)
        o = await _named_stores(db, "The Bakery", "The Lounge")
        await _sales(db, o["The Lounge"], _d(1), (1_000_000, 0, 0), [("DEBIT", 1_000_000)])
        salah = await _recon(ctx, (0, "SETTLEMENT EDC THE BAKERY", 993_000))
        await _sales(db, o["The Bakery"], _d(1), (1_000_000, 0, 0), [("DEBIT", 1_000_000)])
        benar = await _recon(ctx, (0, "SETTLEMENT EDC THE BAKERY 001", 993_000))
        return o, salah["rows"][0], benar["rows"][0]

    o, salah, benar = run(go())
    assert salah["status"] == "pilihan" and not salah.get("lines"), salah
    assert "tidak sesuai keterangan mutasi" in salah["explanation"]
    assert all("tidak sesuai keterangan mutasi" in x["explanation"] for x in salah["options"])
    assert benar["status"] == "usulan" and _credit(benar) == {o["The Bakery"]: 1_000_000}


def test_setoran_tunai_mengikuti_toko_di_keterangan_dan_tidak_menebak(db, frozen):
    """Dulu toko pertama yang nominalnya sama diusulkan, walau keterangan mutasi menyebut toko lain."""
    async def go():
        ctx = await _settle_world(db)
        o = await _named_stores(db, "The Bakery", "The Lounge")
        await _sales(db, o["The Lounge"], _d(1), (1_000_000, 0, 0), [("CASH", 1_000_000)])
        lain = await _recon(ctx, (0, "SETORAN TUNAI THE BAKERY", 1_000_000))
        await _sales(db, o["The Bakery"], _d(1), (1_000_000, 0, 0), [("CASH", 1_000_000)])
        sama = await _recon(ctx, (0, "SETORAN TUNAI", 1_000_000))
        jelas = await _recon(ctx, (0, "SETORAN TUNAI THE BAKERY 2", 1_000_000))
        return o, lain["rows"][0], sama["rows"][0], jelas["rows"][0]

    o, lain, sama, jelas = run(go())
    assert not lain.get("lines") and "di The Bakery" in lain["explanation"], lain
    assert not sama.get("lines") and "The Bakery" in sama["explanation"] and "The Lounge" in sama["explanation"], sama
    assert _credit(jelas) == {o["The Bakery"]: 1_000_000}


@pytest.mark.parametrize("ket,toko", [
    ("SETTLEMENT EDC THE BAKERY", {"b"}), ("STLM THE BAKERY KEMANG QRIS", {"bk"}), ("QRIS THE BAKERY-KEMANG", {"bk"}),
    ("QRIS KEMANG", {"bk", "kk"}), ("QRIS LOUNGE", {"l"}), ("EDC LNG 0012", {"l"}), ("EDC MERCHANT BAKERY", None),
    ("THEBAKERY", None), ("QRIS 001", None), ("", None)])
def test_nama_toko_di_keterangan_mutasi(ket, toko):
    from services.ai_finance.settlement import named_outlets
    outlets = {"b": {"name": "The Bakery", "code": "BK"}, "bk": {"name": "The Bakery Kemang", "code": "BKM"},
               "kk": {"name": "Kopi Kemang", "code": "KKM"}, "l": {"name": "The Lounge", "code": "LNG"}}
    assert named_outlets(ket, outlets) == toko
    # kata yang dipakai semua toko (nama grup) tidak menunjuk toko mana pun
    assert named_outlets("QRIS AURORA", {"1": {"name": "Aurora Satu"}, "2": {"name": "Aurora Dua"}}) is None


# ───────────────────────────── payment run satu transfer & selisih nominal ─────────────────────────────

async def _posted_run(ctx) -> dict:
    """Run dua PAY: 6.000.000 + 1.000.000 dipotong PPh 23 2% → bank mentransfer 6.980.000 sekaligus."""
    from services._finance import payment_runs as pr
    pays = [await f2._approved_pay(ctx, 6_000_000, outlet_id="o-1"),
            await f2._approved_pay(ctx, 1_000_000, outlet_id="o-1", wh_type="pph23", wh_subtype="jasa", wh_rate=2)]
    r = await pr.create_payment_run({"payment_date": _d(0), "bank_account_id": ctx["bank"]["id"],
                                     "pay_ids": [p["id"] for p in pays]}, user=A)
    await pr.confirm_payment_run(r["id"], user=A)
    return await pr.post_payment_run(r["id"], {}, user=B)


async def _mutasi(ctx, *amounts) -> dict:
    from services._bank_recon.session import create_session_from_rows
    return await create_session_from_rows(bank_account_id=ctx["bank"]["id"], filename="mutasi.csv", user=A, rows=[
        {"id": f"r{i}", "date": _d(0), "description": f"TRF {i} {a}", "amount": a} for i, a in enumerate(amounts, 1)])


def test_payment_run_satu_transfer_menutup_semua_pay(db, frozen):
    from core.exceptions import ConflictError
    from services._bank_recon.session import (auto_match, commit_session, get_match_candidates, reverse_commit, set_manual_match,
                                              unmatch_row)

    async def go():
        ctx = await _world(db)
        r = await _posted_run(ctx)
        big, small = r["pay_ids"]

        async def marked():
            return [bool((await db.payment_requests.find_one({"id": p})).get("reconciled_at")) for p in (big, small)]
        s = await _mutasi(ctx, -6_980_000, -6_000_000)
        row = s["rows"][0]
        assert (row["match_target_type"], row["match_target_doc_no"]) == ("payment_run", r["doc_no"])
        assert not s["rows"][1]["matched"]                                  # PAY di dalam run tidak menutup baris kedua
        with pytest.raises(ConflictError, match="sudah dipasangkan ke baris"):
            await set_manual_match(s["id"], "r2", "payment_request", big, user=A)
        await unmatch_row(s["id"], "r1", user=A)
        cands = await get_match_candidates(s["id"], "r1")
        assert len({c["target_id"] for c in cands}) == len(cands)
        run_c = next(c for c in cands if c["target_type"] == "payment_run")
        assert run_c["amount"] == -6_980_000 and run_c["score"] and "2 pembayaran" in run_c["description"]
        await set_manual_match(s["id"], "r2", "payment_request", big, user=A)
        with pytest.raises(ConflictError, match="PAY di dalamnya sudah dipasangkan"):
            await set_manual_match(s["id"], "r1", "payment_run", r["id"], user=A)
        assert not (await auto_match(s["id"], user=A))["rows"][0]["matched"]   # pasangan manual PAY dipertahankan
        await unmatch_row(s["id"], "r2", user=A)
        await set_manual_match(s["id"], "r1", "payment_run", r["id"], user=A)
        await commit_session(s["id"], user=A, reason="Baris uji")
        after = await marked()
        # sesi lain: PAY satuan maupun run-nya sudah terpakai
        s2 = await _mutasi(ctx, -6_000_000.5, -6_980_000.5)
        assert not any(x["matched"] for x in s2["rows"])
        for row_id, kind, tid in (("r1", "payment_request", big), ("r2", "payment_run", r["id"])):
            with pytest.raises(ConflictError, match="sudah direkonsiliasi di sesi lain"):
                await set_manual_match(s2["id"], row_id, kind, tid, user=A)
        await reverse_commit(s["id"], user=A)
        return after, await marked()

    assert run(go()) == ([True, True], [False, False])


def test_pay_sudah_direkonsiliasi_membuat_run_tidak_bisa_dipakai(db, frozen):
    """Kebalikannya: satu PAY di dalam run sudah di-commit → run utuh ditolak & tidak ada PAY lain yang ikut tertanda."""
    from core.exceptions import ConflictError
    from services._bank_recon.session import commit_session, get_match_candidates, set_manual_match

    async def go():
        ctx = await _world(db)
        r = await _posted_run(ctx)
        s2 = await _mutasi(ctx, -6_980_000)                                   # sesi kedua sudah memasangkan run-nya
        s1 = await _mutasi(ctx, -6_000_000)
        await set_manual_match(s1["id"], "r1", "payment_request", r["pay_ids"][0], user=A)
        await commit_session(s1["id"], user=A)
        with pytest.raises(ConflictError) as e:
            await commit_session(s2["id"], user=A)
        assert e.value.code == "RECON_TARGET_USED"
        assert next(c for c in await get_match_candidates(s2["id"], "r1") if c["target_type"] == "payment_run")["reconciled"]
        return [(await db.payment_requests.find_one({"id": p})).get("reconciled_session_id") == s1["id"] for p in r["pay_ids"]], (
            await db.bank_recon_sessions.find_one({"id": s2["id"]}))["status"]

    assert run(go()) == ([True, False], "pending")


def test_pencocokan_manual_beda_nominal_harus_dikonfirmasi(db, frozen):
    from core.exceptions import ValidationError
    from models.cash_in import ReconMatchIn
    from routers import bank_recon as rt
    from services._bank_recon.session_extras import get_session_history

    async def go():
        ctx = await _world(db)
        r = await _posted_run(ctx)
        s = await _mutasi(ctx, -6_200_000)

        async def cocokkan(**kw):
            return (await rt.manual_match(s["id"], "r1", ReconMatchIn(
                **{"target_type": "payment_request", "target_id": r["pay_ids"][0], **kw}), user=A))["data"]["rows"][0]
        for alasan in ({}, {"difference_reason": "   "}):
            with pytest.raises(ValidationError) as e:
                await cocokkan(**alasan)
            assert e.value.code == "RECON_AMOUNT_DIFFERS"
            assert "Rp 6.200.000" in str(e.value) and "Rp 6.000.000" in str(e.value) and "selisih Rp 200.000" in str(e.value)
        row = await cocokkan(difference_reason="Bank memotong biaya")
        assert row["matched"] and row["match_reason"] == "Selisih Rp 200.000: Bank memotong biaya"
        last = [h for h in await get_session_history(s["id"]) if h["action"] == "manual_match"][-1]["after"]
        assert last["difference"] == 200_000 and last["reason"] == "Bank memotong biaya" and last["doc_no"].startswith("PAY-")
        # dalam toleransi yang dipilih saat unggah (bawaan Rp 1.000) tidak perlu alasan; uang masuk ≠ uang keluar
        near = await _mutasi(ctx, -5_999_500.25, 6_000_000)
        await rt.manual_match(near["id"], "r1", ReconMatchIn(target_type="payment_request", target_id=r["pay_ids"][0]), user=A)
        await rt.unmatch(near["id"], "r1", user=A)
        with pytest.raises(ValidationError, match="Rp 6.000.000 masuk.*Rp 6.000.000 keluar"):
            await rt.manual_match(near["id"], "r2", ReconMatchIn(target_type="payment_request", target_id=r["pay_ids"][0]), user=A)
    run(go())


# ───────────────────────────── satu akun GL untuk dua rekening ─────────────────────────────

def test_dua_rekening_bank_tidak_boleh_satu_akun_gl(db, frozen):
    """Dulu tersimpan tanpa peringatan dan total saldo buku menghitung akun itu dua kali."""
    from core.exceptions import ValidationError
    from routers import master
    from services import cash_bank_service as cb
    super_a = {**A, "permissions": ["*"]}

    async def go():
        ctx = await _world(db)
        coa, bank = ctx["coa"], ctx["bank"]
        baru = {"code": "BCA-2", "name": "BCA Kedua", "type": "bank", "bank": "BCA", "account_number": "456"}
        for simpan in (cb.save_account({**baru, "gl_account_id": coa["1110"]}, user=A),
                       cb.save_account({"code": "KAS-X", "name": "Kas Pusat", "type": "cash", "gl_account_id": coa["1110"]}, user=A),
                       master.create_entity("bank-accounts", {k: v for k, v in {**baru, "gl_account_id": coa["1110"]}.items()
                                                              if k != "type"}, user=super_a)):
            with pytest.raises(ValidationError) as e:
                await simpan
            assert e.value.code == "ACCOUNT_GL_SHARED" and f"{bank['name']} ({bank['code']})" in str(e.value)
        dua = await cb.save_account({**baru, "gl_account_id": coa["1111"]}, user=A)
        with pytest.raises(ValidationError):
            await cb.save_account({"gl_account_id": coa["1110"]}, user=A, account_id=dua["id"])
        # data lama yang sudah kembar: field lain tetap bisa diubah, dinonaktifkan pun bisa; diaktifkan lagi = dicek
        await db.bank_accounts.update_one({"id": dua["id"]}, {"$set": {"gl_account_id": coa["1110"]}})
        assert (await cb.save_account({"name": "BCA Lama", "gl_account_id": coa["1110"]}, user=A, account_id=dua["id"]))["name"] == "BCA Lama"
        await cb.save_account({"active": False}, user=A, account_id=dua["id"])
        with pytest.raises(ValidationError):
            await cb.save_account({"active": True}, user=A, account_id=dua["id"])
        # rekening pengganti boleh memakai akun rekening yang sudah nonaktif
        await cb.save_account({"active": False}, user=A, account_id=bank["id"])
        assert (await cb.save_account({"active": True}, user=A, account_id=dua["id"]))["active"]
        return {r["code"]: r["has_journal"] for r in await cb.list_accounts(include_inactive=True)}

    assert run(go()) == {"BCA-1": False, "BCA-2": False}


def test_kas_kecil_per_toko_boleh_berbagi_akun(db, frozen):
    """Bagan akun bawaan hanya punya satu akun Petty Cash untuk semua toko (`seed_phase11_demo`): pola itu tetap sah."""
    from core.exceptions import ValidationError
    from services import cash_bank_service as cb

    async def go():
        ctx = await _settle_world(db)
        kas = {"type": "petty_cash", "gl_account_id": ctx["coa"]["1102"]}
        await cb.save_account({**kas, "code": "PC-1", "name": "Kas Kecil Satu", "outlet_id": "o-1"}, user=A)
        await cb.save_account({**kas, "code": "PC-2", "name": "Kas Kecil Kemang", "outlet_id": ctx["o2"]}, user=A)
        with pytest.raises(ValidationError, match="PC-1"):
            await cb.save_account({**kas, "code": "PC-3", "name": "Kas Kecil Satu B", "outlet_id": "o-1"}, user=A)
        await _je(ctx, 250_000)
        return {r["code"]: r["has_journal"] for r in await cb.list_accounts()}
    assert run(go()) == {"BCA-1": True, "PC-1": False, "PC-2": False}


# ───────────────────────────── Payment: sisa tagihan & bulan berjalan ─────────────────────────────

def test_tagihan_yang_sudah_diajukan_tidak_ditawarkan_penuh_lagi(db, frozen):
    """Dulu pilihan Payment tetap menampilkan sisa penuh, lalu simpan ditolak "melebihi sisa hutang (Rp 0)"."""
    from core.exceptions import ValidationError
    from services import gl_mapping, payment_service as ps

    async def go():
        ctx = await _world(db)
        gr = await _gr("v-1", days_ago=5, terms=7, price=1_100_000, inv="INV-1")
        ap = {"payee_type": "vendor", "payee_id": "v-1", "gr_id": gr["id"], "description": "Bayar beras",
              "gl_debit_id": await gl_mapping.resolve("accounts_payable"), "bank_account_id": ctx["bank"]["id"]}

        async def sisa():
            return [g["outstanding"] for g in await ps.list_unpaid_grs() if g["gr_id"] == gr["id"]]
        lihat = [await sisa()]
        await ps.create_payment({**ap, "amount": 400_000}, user=A)
        lihat.append(await sisa())
        with pytest.raises(ValidationError) as e:
            await ps.create_payment({**ap, "amount": 1_100_000}, user=A)
        assert "(Rp 700.000)" in str(e.value)                       # sama dengan sisa di layar, dan menyebut Payment penahannya
        dua = await ps.create_payment({**ap, "amount": 700_000}, user=A)
        lihat.append(await sisa())
        await ps.cancel_payment(dua["id"], user=A, reason="salah vendor")
        return lihat + [await sisa()]
    assert run(go()) == [[1_100_000], [700_000], [], [700_000]]


def test_kartu_payment_run_ikut_bulan_wib(db, monkeypatch):
    """1 Des 00:30 WIB = 30 Nov 17:30 UTC: run hari itu harus masuk "bulan ini" (Desember)."""
    from datetime import datetime
    from core import clock
    from services._finance import payment_runs as pr
    monkeypatch.setattr(clock, "now_local", lambda: datetime(2026, 12, 1, 0, 30, tzinfo=clock.TZ))

    async def go():
        ctx = await f2._base(db)
        pays = [await f2._approved_pay(ctx, 400_000), await f2._approved_pay(ctx, 600_000)]
        r = await pr.create_payment_run({"payment_date": "2026-12-01", "bank_account_id": ctx["bank"]["id"],
                                         "pay_ids": [p["id"] for p in pays]}, user=A)
        await pr.confirm_payment_run(r["id"], user=A)
        await pr.post_payment_run(r["id"], {}, user=B)
        return await pr.kpi()
    k = run(go())
    assert k["period"] == "2026-12" and k["posted_this_month"] == {"count": 1, "amount": 1_000_000}


# ───────────────────────────── pembelian: pajak, satuan, pesan baris ─────────────────────────────

def _err(model, body) -> str:
    from pydantic import ValidationError as Pyd
    from core.exceptions import pydantic_errors
    with pytest.raises(Pyd) as e:
        model.model_validate(body)
    return pydantic_errors(e.value.errors())[0]["message"]


def test_galat_isian_menyebut_baris_dan_nama_kolom():
    """Dulu hanya "Harus lebih besar dari 0.0" / "Maksimal 1.0"."""
    from models.money_in import GoodsReceiptIn
    from models.procurement_in import PurchaseOrderIn
    ln = {"item_name": "Gula", "qty": 1, "unit_cost": 1000}
    assert _err(PurchaseOrderIn, {"lines": [ln, {**ln, "qty": 0}]}) == "Baris 2, jumlah: Harus lebih besar dari 0"
    assert _err(PurchaseOrderIn, {"lines": [{**ln, "tax_rate": 1100}]}) == "Baris 1, pajak (%): Maksimal 100"
    assert _err(GoodsReceiptIn, {"vendor_id": "v", "outlet_id": "o", "tax_rate": 1100,
                                 "lines": [{"qty_received": 1}]}) == "Pajak (%): Maksimal 100"


@pytest.mark.parametrize("rate", [11, 0.11])
def test_pajak_gr_tanpa_po_menerima_persen_dan_pecahan(db, frozen, rate):
    from core.exceptions import ValidationError
    from models.money_in import GoodsReceiptIn
    from services import procurement_service as ps

    async def go():
        await _world(db)
        body = {"vendor_id": "v-1", "outlet_id": "o-1", "receive_date": _d(1), "invoice_no": "INV-T", "tax_rate": rate,
                "lines": [{"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty_received": 10, "unit_cost": 100_000}]}
        gr = await ps.post_gr(GoodsReceiptIn.model_validate(body).model_dump(exclude_unset=True), user=A)
        with pytest.raises(ValidationError, match="mis. 11 untuk 11%"):
            await ps.post_gr({**body, "invoice_no": "INV-U", "tax_rate": 90}, user=A)
        return gr
    gr = run(go())
    assert (gr["lines"][0]["tax_rate"], gr["tax_total"], gr["grand_total"]) == (0.11, 110_000, 1_110_000)


def test_total_gr_mengikuti_diskon_dan_pajak_tiap_baris_po(db, frozen):
    """Contoh penguji: dua baris, hanya baris pertama kena pajak & diskon. Angka ini juga dipakai tes layar
    (`procurement/__tests__/docTax.test.jsx`) supaya total di form = yang dibukukan."""
    from services import procurement_service as ps

    async def go():
        await _world(db)
        po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty": 3, "unit_cost": 33_333.33, "discount": 10_000, "tax_rate": 11},
            {"item_name": "Serbet", "unit": "pcs", "qty": 2, "unit_cost": 100_000}]}, user=A)
        await db.purchase_orders.update_one({"id": po["id"]}, {"$set": {"status": "sent"}})
        return await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "receive_date": _d(0), "invoice_no": "INV-D",
                                 "lines": [{"po_line_index": 0, "qty_received": 2}, {"po_line_index": 1, "qty_received": 2}]}, user=A)
    gr = run(go())
    assert (gr["subtotal"], gr["tax_total"], gr["grand_total"]) == (259_999.99, 6_600, 266_599.99)


async def _po(user, qty=1, **kw) -> dict:
    from services import procurement_service as ps
    return await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty": qty, "unit_cost": 100_000}], **kw}, user=user)


def test_layar_menerima_nomor_dokumen_dan_tab_kedua_diberi_tahu_po_nya(db, frozen):
    from core.exceptions import ValidationError
    from services import approval_service, gl_mapping, payment_service as pay, procurement_service as ps

    async def go():
        ctx = await _world(db)
        pr = await ps.create_pr({"outlet_id": "o-1", "lines": [{"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty": 1,
                                                                "est_cost": 100_000}]}, user=A)
        with pytest.raises(ValidationError, match=f"{pr['doc_no']} belum disetujui"):
            await _po(A, pr_ids=[pr["id"]])
        await db.purchase_requests.update_one({"id": pr["id"]}, {"$set": {"status": "approved"}})
        po = await _po(A, pr_ids=[pr["id"]])
        with pytest.raises(ValidationError) as e:                         # tab kedua
            await _po(A, pr_ids=[pr["id"]])
        assert e.value.code == "PR_ALREADY_ORDERED" and pr["doc_no"] in str(e.value) and po["doc_no"] in str(e.value)
        assert (await ps.pr_detail(pr["id"]))["po_docs"] == {po["id"]: po["doc_no"]}
        assert (await ps.po_detail(po["id"]))["pr_docs"] == {pr["id"]: pr["doc_no"]}
        await db.purchase_orders.update_one({"id": po["id"]}, {"$set": {"status": "sent"}})
        gr = await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "receive_date": _d(0), "invoice_no": "INV-N",
                               "lines": [{"po_line_index": 0, "qty_received": 1}]}, user=A)
        assert (await ps.list_grs())[0][0]["po_doc_no"] == po["doc_no"]
        p = await pay.create_payment({"payee_type": "vendor", "payee_id": "v-1", "gr_id": gr["id"], "description": "Bayar", "amount": 100_000,
                                      "gl_debit_id": await gl_mapping.resolve("accounts_payable"), "bank_account_id": ctx["bank"]["id"]}, user=A)
        assert (await pay.get_payment(p["id"]))["gr_doc_no"] == gr["doc_no"]
    run(go())


def test_pembuat_po_bisa_membatalkan_draft_sendiri_tanpa_izin_cancel(db, frozen):
    from core.exceptions import ForbiddenError
    from models.procurement_in import ReasonIn
    from routers.procurement import cancel_po
    from services import procurement_service as ps

    async def go():
        await _world(db)
        await db.roles.insert_many([{"id": "r-staf", "code": "STAF", "permissions": ["procurement.po.create"], "deleted_at": None},
                                    {"id": "r-mgr", "code": "MGR", "permissions": ["procurement.po.cancel"], "deleted_at": None}])
        staf = {**A, "role_ids": ["r-staf"], "outlet_ids": ["*"]}
        mgr = {**B, "role_ids": ["r-mgr"], "outlet_ids": ["*"]}
        sendiri, orang_lain, terkirim = await _po(staf), await _po(mgr), await _po(staf)
        await db.purchase_orders.update_one({"id": terkirim["id"]}, {"$set": {"status": "sent"}})
        assert (await cancel_po(sendiri["id"], ReasonIn(reason="salah ketik"), user=staf))["data"]["status"] == "cancelled"
        for po in (orang_lain, terkirim):
            with pytest.raises(ForbiddenError, match="draft buatan sendiri"):
                await cancel_po(po["id"], ReasonIn(reason="x"), user=staf)
        assert (await cancel_po(terkirim["id"], ReasonIn(reason="x"), user=mgr))["data"]["status"] == "cancelled"
        assert (await ps.get_po_by_id(orang_lain["id"]))["status"] == "draft"
    run(go())


def test_ppn_po_dari_rfq_sama_dengan_po_biasa(db, frozen):
    """Dulu 12% dari harga penuh, juga untuk vendor yang status PKP-nya belum diisi."""
    from services import procurement_service as ps, rfq_service as rs, tax_rules_id as rules

    async def terima(pkp):
        await db.vendors.update_one({"id": "v-1"}, {"$set": {"pkp": pkp}})
        rfq = await rs.create_rfq({"outlet_id": "o-1", "vendor_ids": ["v-1"],
                                   "items": [{"item_id": "beras", "item_name": "Beras", "qty": 10, "uom": "kg"}]}, A)
        await rs.upsert_quote(rfq["id"], "v-1", {"lines": [{"line_id": rfq["items"][0]["line_id"], "unit_price": 109_000}]})
        assert (await rs.get_rfq(rfq["id"]))["vendor_pkp"] == {"v-1": pkp}      # layar menyebutnya sebelum "Terima"
        return (await rs.accept_quote(rfq["id"], "v-1", A))["po"]

    async def go():
        await _world(db)
        pkp, kosong, non = await terima("pkp"), await terima(None), await terima("non_pkp")
        biasa = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty": 10, "unit_cost": 109_000, "tax_rate": 11}]}, user=A)
        return pkp, kosong, non, biasa
    pkp, kosong, non, biasa = run(go())
    resmi = rules.compute_ppn_document([1_090_000], rules.ppn_terms(_d(0)))["ppn"]
    assert pkp["tax_total"] == biasa["tax_total"] == int(resmi) == 119_900
    assert pkp["lines"][0]["tax_rate"] == 0.11
    assert kosong["tax_total"] == non["tax_total"] == 0
    assert "status PKP vendor ini belum diisi" in kosong["notes"] and "PKP" not in non["notes"] + pkp["notes"]


@pytest.mark.parametrize("setelan,hasil", [("0.12", 0.11), ("0.11", 0.11), ("12", 0.11), ("0.1", 0.1)])
def test_tarif_ppn_pembelian_setelan_admin(db, monkeypatch, setelan, hasil):
    from services import rfq_service as rs, tax_service

    async def nilai(_key):
        return setelan
    monkeypatch.setattr(tax_service, "get_value", nilai)
    assert run(rs.purchase_ppn_rate("2026-12-13")) == hasil


def test_pesan_kuota_cuti_memakai_bahasa_biasa(db):
    from core.exceptions import ValidationError
    from services import leave_service as ls

    async def go():
        with pytest.raises(ValidationError) as e:
            await ls._assert_within_quota(db, employee_id="e1", leave_type="personal", start_date="2026-12-01", days_count=5)
        assert "sisa jatah Keperluan Pribadi tahun 2026: sisa 3 dari 3 hari" in str(e.value)
        assert "allow_over_quota" not in str(e.value) and "hubungi HR" in str(e.value)
    run(go())
