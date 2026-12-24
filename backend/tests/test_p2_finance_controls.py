"""P2-5 (audit data 2026-12-12): SoD dokumen keuangan (L-42 bagian SoD), rekonsiliasi bank idempoten (L-43), settlement
PPN setelah periode dibuka ulang (L-44).

- L-42 / A1-15 / E-32: dulu SoD hanya di mesin persetujuan (Payment). Pembuat voucher kas/bank, pemindahan dana, nota
  kredit, payment run, invoice AR (terbit/write-off) dan invoice vendor (selisih three-way match) bisa memposting /
  menyetujui dokumennya sendiri. Sekarang 403 `APPROVAL_SOD_VIOLATION`, kecuali izin EKSPLISIT `finance.sod.override`
  (`*` tidak termasuk) yang tercatat di audit log; antrean persetujuan tidak menampilkan dokumen buatan sendiri.
- L-43 / A1-12 / A1-13 / E-30: satu BARIS mutasi fisik (rekening koran tumpang tindih diunggah dua kali) dulu bisa
  direkonsiliasi di dua sesi, jurnal aturan/AI diposting dua kali, dan Payment + jurnalnya menutup dua mutasi.
- L-44 / A1-17 / E-34: tutup → buka ulang → posting PPN → tutup lagi dulu memakai settlement LAMA diam-diam.

Data dibuat lewat produsen asli (installer produksi, cash_bank_service, credit_note_service, _ar, payment_service,
payment_runs, procurement_service, _bank_recon, ai_finance.recon, _post_journal, close/reopen/lock periode). Konkurensi
lewat `tests/race.py`. Tanpa jaringan (mongomock).
"""
import asyncio
import uuid

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError, ForbiddenError
from tests.race import race, yield_db_ops

SOD = "finance.sod.override"


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_finance_controls"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str, role: str = "r-uji") -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": [role], "permissions": ["*"]}


A, B = _user("a"), _user("b")                 # A = pembuat, B = pemeriksa; keduanya `*` TANPA pengecualian SoD
SOLO = _user("solo", role="r-solo")           # satu orang keuangan: `*` + izin eksplisit finance.sod.override


def _sod(e) -> bool:
    return isinstance(e, ForbiddenError) and e.status_code == 403 and e.code == "APPROVAL_SOD_VIOLATION"


def _is409(e, code: str | None = None) -> bool:
    return isinstance(e, ConflictError) and e.status_code == 409 and (code is None or e.code == code)


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_many([{"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None},
                                {"id": "r-solo", "code": "UJI_SOLO", "permissions": ["*", SOD], "deleted_at": None}])
    for u in (A, B, SOLO):
        await db.users.insert_one({**u, "permissions": None, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_many([
        {"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True, "deleted_at": None},
        {"id": "v-2", "code": "V2", "name": "CV Jasa Kebersihan", "active": True, "deleted_at": None}])
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=B)
    kas = await cb.save_account({"code": "KAS-1", "name": "Kas Toko", "type": "cash", "gl_account_id": coa["1101"]},
                                user=B)
    return {"coa": coa, "bank": bank, "kas": kas}


def _today() -> str:
    from core.clock import today_str
    return today_str()


def _voucher(ctx: dict, desc: str, amount: float = 150_000, **extra) -> dict:
    return {"direction": "out", "account_id": ctx["kas"]["id"], "date": _today(), "description": desc,
            "lines": [{"coa_id": ctx["coa"]["5101"], "amount": amount}], **extra}


async def _invoice(maker: dict, issuer: dict, amount: float = 1_000_000) -> dict:
    """Invoice AR terbit: `maker` membuat draft, `issuer` menerbitkan (berjurnal)."""
    from services._ar.invoice import create_invoice, mark_sent
    draft = await create_invoice({"customer_name": "PT Katering", "invoice_date": _today(),
                                  "lines": [{"description": "Katering", "qty": 1, "unit_price": amount,
                                             "include_ppn": False}]}, user_id=maker["id"])
    return await mark_sent(draft["id"], user_id=issuer["id"])


async def _raises(coro):
    try:
        await coro
    except Exception as e:  # noqa: BLE001
        return e
    return None


# ───────────────────────────── L-42 SoD ─────────────────────────────

def test_l42_cash_voucher_and_transfer_maker_cannot_post_or_approve_own(db):
    """L-42 / A1-15: pembuat voucher / pemindahan dana dulu bisa `post_now` atau menyetujui dokumennya sendiri.
    Sekarang 403 (tanpa dokumen yatim untuk post_now); pengguna lain menyetujui → terposting."""
    from services import cash_bank_service as cb

    async def go():
        ctx = await _base(db)
        e_now = await _raises(cb.create_voucher(_voucher(ctx, "Langsung", post_now=True), user=A))
        orphan = await db.cash_vouchers.count_documents({"description": "Langsung"})
        v = await cb.create_voucher(_voucher(ctx, "Biasa"), user=A)
        e_own = await _raises(cb.approve_voucher(v["id"], user=A))
        still = (await db.cash_vouchers.find_one({"id": v["id"]}))["status"]
        ok = await cb.approve_voucher(v["id"], user=B)
        body = {"from_account_id": ctx["bank"]["id"], "to_account_id": ctx["kas"]["id"], "amount": 500_000,
                "date": _today()}
        t_now = await _raises(cb.create_transfer({**body, "post_now": True}, user=A))
        t_orphan = await db.fund_transfers.count_documents({})
        t = await cb.create_transfer(dict(body), user=A)
        t_own = await _raises(cb.approve_transfer(t["id"], user=A))
        t_ok = await cb.approve_transfer(t["id"], user=B)
        return e_now, orphan, e_own, still, ok, t_now, t_orphan, t_own, t_ok

    e_now, orphan, e_own, still, ok, t_now, t_orphan, t_own, t_ok = run(go())
    assert _sod(e_now) and orphan == 0, e_now
    assert _sod(e_own) and still == "submitted", e_own
    assert ok["status"] == "posted" and ok["approved_by"] == B["id"]
    assert _sod(t_now) and t_orphan == 0, t_now
    assert _sod(t_own) and t_ok["status"] == "posted", t_own


def test_l42_override_is_explicit_and_every_use_is_audited(db):
    """L-42: `*` (Super Admin) TIDAK otomatis mengecualikan SoD; izin eksplisit `finance.sod.override` boleh posting
    dokumen sendiri dan setiap pemakaiannya tercatat (`audit_log.action = sod_override`)."""
    from services import cash_bank_service as cb
    from services.approval_service import enforce_sod
    from services._approval.permissions import has_sod_override

    async def go():
        ctx = await _base(db)
        v = await cb.create_voucher(_voucher(ctx, "Solo", post_now=True), user=SOLO)
        v2 = await cb.create_voucher(_voucher(ctx, "Solo 2"), user=SOLO)
        v2 = await cb.approve_voucher(v2["id"], user=SOLO)
        logs = [x async for x in db.audit_log.find({"action": "sod_override"}, {"_id": 0})]
        non_finance = await _raises(enforce_sod("purchase_order", {"created_by": SOLO["id"]}, SOLO))
        return v, v2, logs, await has_sod_override(A), await has_sod_override(SOLO), non_finance

    v, v2, logs, a_override, solo_override, non_finance = run(go())
    assert v["status"] == "posted" and v2["status"] == "posted"
    assert {(x["entity_type"], x["entity_id"], x["after"]["action"], x["user_id"]) for x in logs} == {
        ("cash_voucher", v["id"], "post_now", SOLO["id"]), ("cash_voucher", v2["id"], "approve", SOLO["id"])}
    assert a_override is False and solo_override is True
    assert _sod(non_finance)                     # pengecualian hanya untuk dokumen keuangan


def test_l42_credit_note_payment_run_ar_send_and_write_off(db):
    """L-42 / A1-15 / E-32: nota kredit, eksekusi payment run, terbit invoice AR (termasuk `auto_post`) dan write-off
    piutang oleh pembuatnya sendiri → 403; oleh pengguna lain → berhasil."""
    from services import approval_service, credit_note_service as cn, payment_service as ps
    from services._ar.invoice import create_invoice, mark_sent
    from services._ar.write_off import write_off_invoice
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base(db)
        out = {}
        inv = await _invoice(A, B)
        note = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 100_000,
                                     "reason": "Porsi kurang", "date": _today()}, user=A)
        out["cn_own"] = await _raises(cn.approve_note(note["id"], user=A))
        out["cn_ok"] = (await cn.approve_note(note["id"], user=B))["status"]
        out["cn_now"] = await _raises(cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"],
                                                      "amount": 10_000, "reason": "x", "date": _today(),
                                                      "post_now": True}, user=A))
        n_inv = await db.ar_invoices.count_documents({})
        out["ar_auto"] = await _raises(create_invoice({"customer_name": "PT Auto", "invoice_date": _today(),
                                                       "auto_post": True, "lines": [{"description": "x", "qty": 1,
                                                                                     "unit_price": 1000}]},
                                                      user_id=A["id"], user=A))
        out["ar_auto_orphan"] = await db.ar_invoices.count_documents({}) - n_inv
        draft = await create_invoice({"customer_name": "PT Draft", "invoice_date": _today(),
                                      "lines": [{"description": "x", "qty": 1, "unit_price": 5000}]}, user_id=A["id"])
        out["ar_send_own"] = await _raises(mark_sent(draft["id"], user_id=A["id"]))
        out["ar_draft"] = (await db.ar_invoices.find_one({"id": draft["id"]}))["status"]
        out["ar_je"] = await db.journal_entries.count_documents({"source_id": draft["id"]})
        out["wo_own"] = await _raises(write_off_invoice(inv["id"], reason="Pailit", user_id=A["id"], user=A))
        out["wo_ok"] = (await write_off_invoice(inv["id"], reason="Pailit", user_id=B["id"], user=B))["status"]

        pay = await ps.create_payment({"payee_type": "vendor", "payee_id": "v-2", "amount": 1_000_000,
                                       "description": "Servis AC", "gl_debit_id": ctx["coa"]["5304"],
                                       "bank_account_id": ctx["bank"]["id"]}, user=B)
        pay = await ps.submit_payment(pay["id"], user=B)
        if pay["status"] != "approved":
            await approval_service.approve("payment_request", pay["id"], user=A)
        run_doc = await pr.create_payment_run({"payment_date": _today(), "bank_account_id": ctx["bank"]["id"],
                                               "pay_ids": [pay["id"]]}, user=A)
        await pr.confirm_payment_run(run_doc["id"], user=B)
        out["run_own"] = await _raises(pr.post_payment_run(run_doc["id"], {}, user=A))
        out["run_status"] = (await db.payment_runs.find_one({"id": run_doc["id"]}))["status"]
        out["run_ok"] = (await pr.post_payment_run(run_doc["id"], {}, user=B))["status"]
        return out

    o = run(go())
    assert _sod(o["cn_own"]) and o["cn_ok"] == "posted", o["cn_own"]
    assert _sod(o["cn_now"]), o["cn_now"]
    assert _sod(o["ar_auto"]) and o["ar_auto_orphan"] == 0, o["ar_auto"]
    assert _sod(o["ar_send_own"]) and o["ar_draft"] == "draft" and o["ar_je"] == 0, o["ar_send_own"]
    assert _sod(o["wo_own"]) and o["wo_ok"] == "written_off", o["wo_own"]
    assert _sod(o["run_own"]) and o["run_status"] == "confirmed" and o["run_ok"] == "posted", o["run_own"]


def test_l42_ap_invoice_variance_maker_cannot_approve_own(db):
    """L-42: pencatat GR/invoice vendor dulu bisa menyetujui selisih three-way match invoicenya sendiri (hutang lalu bisa
    dibayar tanpa pemeriksa). Sekarang 403; pengguna lain menyetujui."""
    from services import procurement_service as ps

    async def go():
        await _base(db)
        po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000,
             "tax_rate": 0.11}]}, user=A)
        await ps.send_po(po["id"], user=A)
        gr = await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-B",
                               "receive_date": _today(), "lines": [{"po_line_index": 0, "item_id": "i-1",
                                                                     "qty_received": 10, "unit_cost": 13_000}]},
                              user=A)
        assert gr["match_status"] == "variance"
        own = await _raises(ps.approve_match_variance(gr["id"], user=A, note="harga baru"))
        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
        ok = await ps.approve_match_variance(gr["id"], user=B, note="Vendor konfirmasi harga PO")
        return own, ap, ok

    own, ap, ok = run(go())
    assert _sod(own) and ap["match_status"] == "variance", own
    assert ok["match_status"] == "variance_approved" and ok["match_approved_by"] == B["id"]


def test_l42_queue_hides_own_finance_docs_and_engine_honours_override(db):
    """L-42: Pusat Persetujuan dulu menampilkan voucher buatan sendiri kepada pembuatnya (Super Admin = antrean global).
    Sekarang disaring kecuali izin pengecualian; mesin persetujuan Payment memakai aturan & audit yang sama."""
    from routers.approvals import _build_queue_for_user
    from services import approval_service, cash_bank_service as cb, payment_service as ps

    async def go():
        ctx = await _base(db)
        va = await cb.create_voucher(_voucher(ctx, "Antrean A"), user=A)
        vs = await cb.create_voucher(_voucher(ctx, "Antrean Solo"), user=SOLO)

        async def ids(u):
            q = await _build_queue_for_user(u, entity_types=["cash_voucher"])
            return {x["entity_id"] for x in (q[0] if isinstance(q, tuple) else q)}
        queues = (await ids(A), await ids(B), await ids(SOLO))
        body = {"payee_type": "vendor", "payee_id": "v-2", "amount": 75_000_000, "description": "Renovasi",
                "gl_debit_id": ctx["coa"]["5304"], "bank_account_id": ctx["bank"]["id"]}
        pa = await ps.create_payment(dict(body), user=A)
        pa = await ps.submit_payment(pa["id"], user=A)
        pay = await ps.create_payment(dict(body), user=SOLO)
        pay = await ps.submit_payment(pay["id"], user=SOLO)
        assert pa["status"] != "approved" and pay["status"] != "approved"
        own_a = await _raises(approval_service.approve("payment_request", pa["id"], user=A))
        await approval_service.approve("payment_request", pay["id"], user=SOLO)
        logs = await db.audit_log.count_documents({"action": "sod_override", "entity_type": "payment_request",
                                                   "entity_id": pay["id"]})
        return va, vs, queues, own_a, logs

    va, vs, (qa, qb, qs), own_a, logs = run(go())
    assert va["id"] not in qa and vs["id"] in qa
    assert {va["id"], vs["id"]} <= qb
    assert vs["id"] in qs and va["id"] in qs                  # pengecualian: dokumen sendiri tetap tampil
    assert _sod(own_a), own_a                                  # pembuat tanpa izin pengecualian → ditolak
    assert logs >= 1


def test_l42_override_permission_registered_and_granted_only_to_owner():
    """L-42: izin baru ada di katalog (layar Peran, sensitif) dan bawaan hanya untuk OWNER."""
    from core.perms_catalog import PERMISSIONS_CATALOG as PERMISSIONS
    from core import perms_registry
    from services.rbac_sync import GRANTS
    assert SOD in {p["code"] for p in PERMISSIONS}
    assert SOD in perms_registry.SENSITIVE
    assert [r for r, perms in GRANTS.items() if SOD in perms] == ["OWNER"]


# ───────────────────────────── L-43 rekonsiliasi bank ─────────────────────────────

async def _je(ctx: dict, amount: float) -> dict:
    from services._finance.journals import post_manual_journal
    return await post_manual_journal({"entry_date": _today(), "description": "Bayar servis",
                                      "lines": [{"coa_id": ctx["coa"]["5304"], "dr": amount},
                                                {"coa_id": ctx["coa"]["1110"], "cr": amount}]}, user=A, sod_exempt="data uji")


async def _stmt(ctx: dict, rows: list[tuple[str, float]]) -> dict:
    """Satu unggahan rekening koran. Unggahan berbeda dengan baris sama = rekening koran tumpang tindih."""
    from services._bank_recon.session import create_session_from_rows
    return await create_session_from_rows(
        bank_account_id=ctx["bank"]["id"], filename="mutasi.csv", user=A,
        rows=[{"id": f"r{i}", "date": _today(), "description": d, "amount": a} for i, (d, a) in enumerate(rows, 1)])


def test_l43_overlapping_statements_same_row_reconciled_once(db):
    """L-43 / A1-12 / E-30: baris mutasi yang sama di dua unggahan dulu bisa ditutup dua target berbeda (dua sesi
    commit). Sekarang 409 `RECON_ROW_USED`, auto-match melewatinya; setelah commit pertama dibatalkan baris bebas lagi."""
    from services._bank_recon.session import auto_match, commit_session, reverse_commit, set_manual_match

    async def go():
        ctx = await _base(db)
        je1, je2 = await _je(ctx, 991_000), await _je(ctx, 250_000)
        s1 = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000)])
        s2 = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000), ("SETOR TUNAI", 1_000)])
        await set_manual_match(s1["id"], "r1", "journal_entry", je1["id"], user=A)
        await commit_session(s1["id"], user=A)
        manual = await _raises(set_manual_match(s2["id"], "r1", "journal_entry", je2["id"], user=A))
        auto = await auto_match(s2["id"], user=A)
        row = next(r for r in (await db.bank_recon_sessions.find_one({"id": s2["id"]}))["rows"] if r["id"] == "r1")
        je2_doc = await db.journal_entries.find_one({"id": je2["id"]})
        await reverse_commit(s1["id"], user=A)
        await set_manual_match(s2["id"], "r1", "journal_entry", je2["id"], user=A)
        await commit_session(s2["id"], user=A, reason="Setoran menunggu slip")   # M-486: "SETOR TUNAI" belum cocok
        claims = [c async for c in db.bank_recon_row_claims.find({}, {"_id": 0})]
        return manual, auto, row, je2_doc, claims, s2

    manual, auto, row, je2_doc, claims, s2 = run(go())
    assert _is409(manual, "RECON_ROW_USED"), manual
    assert not row.get("matched") and row.get("reconciled_elsewhere") and not je2_doc.get("reconciled_at")
    assert len(claims) == 1 and claims[0]["session_id"] == s2["id"]


def test_l43_concurrent_commits_of_overlapping_statements_claim_row_once(db, monkeypatch):
    """L-43: dua sesi tumpang tindih di-commit bersamaan (baris sama, target berbeda) → tepat satu menang, sisanya 409
    `RECON_ROW_USED`; target sesi yang kalah tidak tertandai terekonsiliasi."""
    from services._bank_recon.session import commit_session, set_manual_match

    async def go():
        ctx = await _base(db)
        je1, je2 = await _je(ctx, 991_000), await _je(ctx, 992_000)
        s1 = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000)])
        s2 = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000)])
        await set_manual_match(s1["id"], "r1", "journal_entry", je1["id"], user=A)
        await set_manual_match(s2["id"], "r1", "journal_entry", je2["id"], user=A)   # belum di-commit → boleh
        yield_db_ops(monkeypatch)
        ok, errs = await race(commit_session(s1["id"], user=A), commit_session(s2["id"], user=A))
        jes = [await db.journal_entries.find_one({"id": j["id"]}) for j in (je1, je2)]
        sess = [await db.bank_recon_sessions.find_one({"id": s["id"]}) for s in (s1, s2)]
        return ok, errs, jes, sess, await db.bank_recon_row_claims.count_documents({})

    ok, errs, jes, sess, n_claims = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0], "RECON_ROW_USED"), errs
    assert sorted(s["status"] for s in sess) == ["committed", "pending"]
    assert sum(bool(j.get("reconciled_at")) for j in jes) == 1 and n_claims == 1


def test_l43_payment_and_its_journal_cannot_close_two_rows(db):
    """L-43 (FIN-15): jurnal pembayaran milik Payment dulu bisa dicocokkan sebagai target tersendiri (Payment menutup
    baris A, jurnalnya baris B → satu pengeluaran menutup dua mutasi). Sekarang 409 `RECON_TARGET_USED`."""
    from services import approval_service, payment_service as ps
    from services._bank_recon.session import set_manual_match

    async def go():
        ctx = await _base(db)
        pay = await ps.create_payment({"payee_type": "vendor", "payee_id": "v-2", "amount": 1_000_000,
                                       "description": "Servis AC", "gl_debit_id": ctx["coa"]["5304"],
                                       "bank_account_id": ctx["bank"]["id"]}, user=A)
        pay = await ps.submit_payment(pay["id"], user=A)
        if pay["status"] != "approved":
            await approval_service.approve("payment_request", pay["id"], user=B)
        pay = await ps.mark_paid(pay["id"], {"payment_date": _today(), "payment_ref": "TRF"}, user=B)
        s = await _stmt(ctx, [("TRF CV JASA", -1_000_000), ("TRF CV JASA 2", -1_000_000)])
        je_direct = await _raises(set_manual_match(s["id"], "r1", "journal_entry", pay["journal_entry_id"], user=A))
        await set_manual_match(s["id"], "r1", "payment_request", pay["id"], user=A)
        return je_direct

    assert _is409(run(go()), "RECON_TARGET_USED")


def test_l43_rule_journal_for_overlapping_rows_posted_once(db):
    """L-43 / A1-12: aturan rekonsiliasi dulu memposting jurnal per `{sesi}:{baris}` → baris biaya admin yang sama di
    dua unggahan dibukukan dua kali. Sekarang kunci = baris fisik: satu jurnal; melepas pasangan di sesi kedua tidak
    membalik jurnal yang masih dipakai sesi pertama; setelah sesi pertama commit, sesi kedua tidak memakai baris itu."""
    from services._bank_recon.rules import apply_rules, save_rule
    from services._bank_recon.session import commit_session, unmatch_row

    async def go():
        ctx = await _base(db)
        await save_rule({"name": "Biaya admin bank", "keywords": "biaya adm", "direction": "out",
                         "coa_id": ctx["coa"]["5304"]}, user=B)
        s1 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        s2 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        await apply_rules(s1["id"], user=A)
        await apply_rules(s2["id"], user=A)
        await unmatch_row(s2["id"], "r1", user=A)
        await commit_session(s1["id"], user=A)
        again = await apply_rules(s2["id"], user=A)
        jes = [j async for j in db.journal_entries.find({"source_type": "bank_rule", "deleted_at": None})]
        return jes, again

    jes, again = run(go())
    assert len(jes) == 1 and not jes[0].get("reversed"), jes
    assert again["applied"] == 0


def test_l43_ai_recon_apply_skips_row_reconciled_in_other_session(db):
    """L-43 / A1-13: rekon AI dulu idempoten hanya per sesi — unggahan kedua yang memuat baris yang sama memposting
    jurnal penyesuaian lagi. Sekarang baris yang sudah direkonsiliasi di sesi lain gagal diterapkan, tanpa jurnal."""
    from services._bank_recon.session import commit_session
    from services.ai_finance import recon

    async def go():
        ctx = await _base(db)
        s1 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        await recon.analyze(s1["id"], A, use_ai=False)
        first = await recon.apply(s1["id"], A, row_ids=["r1"])
        await commit_session(s1["id"], user=A)
        s2 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        await recon.analyze(s2["id"], A, use_ai=False)
        second = await recon.apply(s2["id"], A, row_ids=["r1"])
        jes = await db.journal_entries.count_documents({"description": {"$regex": "^Rekonsiliasi bank"},
                                                        "deleted_at": None, "reversed": {"$ne": True},
                                                        "reversal_of": None})
        return first, second, jes

    first, second, jes = run(go())
    assert len(first["posted"]) == 1
    assert not second["posted"] and [f["row_id"] for f in second["failed"]] == ["r1"], second
    assert jes == 1


def test_l43_void_reconciled_voucher_rejected(db):
    """R4-29 / L-43 (sudah beres oleh P1-7, `reverse_journal` → `JE_RECONCILED`): voucher yang jurnalnya sudah
    direkonsiliasi bank tidak bisa dibatalkan (rekon berikutnya akan selisih). Regresi untuk jalur void voucher."""
    from services import cash_bank_service as cb
    from services._bank_recon.session import commit_session, set_manual_match

    async def go():
        ctx = await _base(db)
        acc = await cb.save_account({"code": "BCA-2", "name": "BCA Belanja", "type": "bank", "bank": "BCA",
                                     "account_number": "456", "gl_account_id": ctx["coa"]["1111"]}, user=B)
        v = await cb.create_voucher({**_voucher(ctx, "Belanja"), "account_id": acc["id"]}, user=A)
        v = await cb.approve_voucher(v["id"], user=B)
        s = await _stmt(ctx, [("DEBIT BELANJA", -150_000)])
        await set_manual_match(s["id"], "r1", "journal_entry", v["journal_entry_id"], user=A)
        await commit_session(s["id"], user=A)
        err = await _raises(cb.void_voucher(v["id"], user=B, reason="salah akun"))
        return err, await db.cash_vouchers.find_one({"id": v["id"]})

    err, doc = run(go())
    assert _is409(err, "JE_RECONCILED") and doc["status"] == "posted", err


# ───────────────────────────── L-44 settlement PPN ─────────────────────────────

def _period(months_back: int) -> str:
    from core.clock import today_local
    t = today_local()
    y, m = t.year, t.month - months_back
    while m <= 0:
        y, m = y - 1, m + 12
    return f"{y}-{m:02d}"


async def _vat(period: str, src: str, *, out: float = 0, in_: float = 0) -> None:
    """Penjualan ber-PPN (`out`) / pembelian ber-PPN (`in_`) langsung ke GL lewat `_post_journal`."""
    from services import gl_mapping
    from services._journal._common import _post_journal
    cash, rev, exp = (await gl_mapping.resolve("cash_on_hand"), await gl_mapping.resolve("revenue_food"),
                      await gl_mapping.resolve("cogs"))
    o_vat, i_vat = await gl_mapping.resolve("output_vat"), await gl_mapping.resolve("input_vat")
    lines = []
    if out:
        lines += [{"coa_id": cash, "dr": out * 10 + out}, {"coa_id": rev, "cr": out * 10}, {"coa_id": o_vat, "cr": out}]
    if in_:
        lines += [{"coa_id": exp, "dr": in_ * 10}, {"coa_id": i_vat, "dr": in_}, {"coa_id": cash, "cr": in_ * 10 + in_}]
    await _post_journal(entry_date=f"{period}-10", description="uji PPN", source_type="test_p2", source_id=src,
                        lines=lines, user_id=B["id"])


async def _gl_net(db, code: str, period: str) -> float:
    from services import gl_mapping
    coa_id = await gl_mapping.resolve(code)
    tot = 0.0
    async for je in db.journal_entries.find({"period": period, "status": "posted", "deleted_at": None}):
        tot += sum(float(ln.get("cr") or 0) - float(ln.get("dr") or 0) for ln in je["lines"] if ln["coa_id"] == coa_id)
    return round(tot, 2)


async def _vat_setup(db) -> None:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()


def test_l44_reopen_post_vat_reclose_resettles(db):
    """L-44 / A1-17 / E-34: tutup → buka ulang → PPN baru → tutup lagi dulu memakai settlement lama (PPN baru tetap di
    akun PPN Keluaran, Utang PPN kurang). Sekarang settlement lama dibalik di periodenya dan diganti versi 2; pratinjau
    menandai `stale`; deteksi drift bersih; akun PPN periode itu bersih (0)."""
    from services._period import close_period, reopen_period
    from services._period.tax_settlement import preview_tax_settlement, settlement_drift

    p = _period(1)

    async def go():
        await _vat_setup(db)
        await _vat(p, "s1", out=11_000, in_=2_200)
        await close_period(p, user=B, reason="tutup")
        v1 = await db.journal_entries.find_one({"source_type": "tax_settlement", "period": p})
        await reopen_period(p, user=B, reason="koreksi penjualan")
        fresh = await preview_tax_settlement(p)
        await _vat(p, "s2", out=5_500)
        stale = await preview_tax_settlement(p)
        await close_period(p, user=B, reason="tutup lagi")
        sett = [j async for j in db.journal_entries.find({"source_type": "tax_settlement", "period": p}, {"_id": 0})]
        nets = {c: await _gl_net(db, c, p) for c in ("output_vat", "input_vat", "vat_payable")}
        resettle = await db.audit_log.count_documents({"action": "resettle", "entity_id": v1["id"]})
        return v1, fresh, stale, sett, nets, await settlement_drift(), resettle

    v1, fresh, stale, sett, nets, drift, resettle = run(go())
    assert fresh["already_exists"] and fresh["stale"] is False and fresh["will_create"] is False
    assert stale["stale"] is True and stale["will_create"] is True and stale["ppn_out"] == 16_500
    old = next(j for j in sett if j["id"] == v1["id"])
    rev = next(j for j in sett if j.get("is_reversal"))
    new = next(j for j in sett if j.get("settlement_version") == 2)
    assert old["reversed"] is True and old["reversal_je_id"] == rev["id"] and rev["reversal_of"] == old["id"]
    assert new["supersedes"] == old["id"] and new["reference_key"] == f"tax_settlement_{p}" and len(sett) == 3
    assert nets == {"output_vat": 0, "input_vat": 0, "vat_payable": 14_300}
    assert drift["stale"] == [] and drift["checked"] == 1 and resettle == 1


def test_l44_reclose_unchanged_is_idempotent_and_lock_from_open_settles(db):
    """L-44: tutup ulang tanpa perubahan PPN memakai settlement yang sama (tanpa pembalik); kunci langsung dari `open`
    dulu melewati settlement sama sekali → sekarang settlement dibuat."""
    from services._period import close_period, lock_period, reopen_period

    p1, p2 = _period(2), _period(1)

    async def go():
        await _vat_setup(db)
        await _vat(p1, "a1", out=11_000)
        await _vat(p2, "a2", out=3_300, in_=1_100)
        await close_period(p1, user=B)
        await reopen_period(p1, user=B, reason="cek ulang")
        await close_period(p1, user=B)
        n1 = await db.journal_entries.count_documents({"source_type": "tax_settlement", "period": p1})
        await lock_period(p2, user=B, reason="kunci langsung")
        s2 = await db.journal_entries.find_one({"source_type": "tax_settlement", "period": p2})
        return n1, s2, await _gl_net(db, "output_vat", p2), await _gl_net(db, "vat_payable", p2)

    n1, s2, out_net, payable = run(go())
    assert n1 == 1
    assert s2 is not None and out_net == 0 and payable == 2_200
