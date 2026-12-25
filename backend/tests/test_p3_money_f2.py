"""P3 / F2 (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §2–§6): AR/AP/payment + nota → integer sen.

- Golden: buku kecil lewat produsen asli (invoice AR + terbit, receipt tunai/transfer, credit note, write-off, hutang GR
  lama → migrasi boot, debit note, Payment ber-GR/ber-AP, payment run, template ber-PPh), lalu pembaca (aging AR/AP,
  rekonsiliasi AR, saldo buku pembantu, Payment/run KPI, sumber nota, kontrol GL, respons API) dibandingkan dengan sidik
  angka dari kode SEBELUM konversi (commit A `6a136d2`) — respons rupiah identik; `*_sen`/`_money_v` tidak bocor.
- R6-06: "bayar ≤ sisa" dalam sen TANPA toleransi 0,01 — receipt AR, Payment ber-hutang, pelunasan hutang (AP/GR),
  credit note.
- Buku pembantu AR/AP = akun kontrol GL PERSIS (invarian `ar_control`/`ap_control` tanpa toleransi Rp 1).
- Migrasi `money_sen.<koleksi F2>`: dokumen lama (tanpa `*_sen`) diisi persis, cermin tidak berubah, idempoten.
Tanpa jaringan (mongomock).
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import mongomock_motor
import pytest

from core import db as core_db

DATE = "2026-12-05"
_SEN_KEY = re.compile(r'"[A-Za-z0-9_.]+_sen"\s*:')   # kunci `<field>_sen` (bukan mis. "reminders_sent")


def run(c):
    return asyncio.run(c)


def _user(code: str) -> dict:
    return {"id": f"u-mf2-{code}", "email": f"mf2-{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-mf2"], "permissions": ["*"]}


A, B = _user("a"), _user("b")   # A = pembuat, B = penyetuju/penerbit (SoD)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f2"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


@pytest.fixture()
def frozen(monkeypatch):
    from core import clock
    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    return FROZEN


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-mf2", "code": "UJI_MF2", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                 "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    return {"coa": coa, "bank": bank}


async def _invoice(amount_lines: list, *, sent: bool = True, date: str = "2026-12-01") -> dict:
    from services._ar.invoice import create_invoice, mark_sent
    inv = await create_invoice({"customer_name": "PT Katering", "invoice_date": date, "outlet_id": "o-1",
                                "lines": amount_lines}, user_id=A["id"])
    return await mark_sent(inv["id"], user_id=B["id"]) if sent else inv


async def _legacy_ap(db) -> None:
    """Hutang berbentuk lama (sebelum F2: rupiah float tanpa `*_sen`) — GR + AP-nya, dan saldo awal hutang tanpa GR."""
    lines = [{"item_id": "it-1", "item_name": "Tomat", "unit": "kg", "qty_received": 10, "unit_cost": 20_000,
              "total_cost": 200_000, "tax_rate": 0.11, "tax_amount": 22_000},
             {"item_id": "it-2", "item_name": "Cabai", "unit": "kg", "qty_received": 3, "unit_cost": 33_333.33,
              "total_cost": 99_999.99, "tax_rate": 0.11, "tax_amount": 11_000}]
    await db.goods_receipts.insert_one({"id": "gr-1", "doc_no": "GR-2612-0001", "vendor_id": "v-1", "outlet_id": "o-1",
                                        "receive_date": "2026-12-02", "lines": lines, "subtotal": 299_999.99,
                                        "tax_total": 33_000, "grand_total": 332_999.99, "status": "posted",
                                        "paid_amount": 0, "deleted_at": None})
    await db.ap_ledgers.insert_many([
        {"id": "ap-1", "vendor_id": "v-1", "gr_id": "gr-1", "outlet_id": "o-1", "invoice_no": "INV-SS-77",
         "invoice_date": "2026-12-02", "due_date": "2026-12-20", "amount": 332_999.99, "ppn_amount": 33_000,
         "dpp_amount": 299_999.99, "balance": 332_999.99, "status": "open", "payments": [], "deleted_at": None},
        {"id": "ap-2", "vendor_id": "v-1", "gr_id": None, "outlet_id": "o-1", "invoice_no": "OB-1",
         "invoice_date": "2026-11-01", "due_date": "2026-11-15", "amount": 120_000.55, "balance": 120_000.55,
         "status": "open", "payments": [], "opening": True, "deleted_at": None}])
    await db.inventory_movements.insert_many([
        {"id": f"m-{ln['item_id']}", "item_id": ln["item_id"], "outlet_id": "o-1", "movement_date": "2026-12-02",
         "movement_type": "receipt", "qty": ln["qty_received"], "unit_cost": ln["unit_cost"], "deleted_at": None}
        for ln in lines])


async def _approved_pay(ctx: dict, amount, **kw) -> dict:
    from services import approval_service, payment_service as ps
    body = {"payee_type": "vendor", "payee_id": "v-1", "amount": amount, "description": "Biaya Desember",
            "gl_debit_id": ctx["coa"]["5304"], "bank_account_id": ctx["bank"]["id"], **kw}
    p = await ps.create_payment(body, user=A)
    p = await ps.submit_payment(p["id"], user=A)
    if p["status"] != "approved":
        await approval_service.approve("payment_request", p["id"], user=B)
    return await ps.get_payment(p["id"])


async def _build(db) -> dict:
    """Buku kecil AR/AP/payment lewat produsen asli (angka ber-sen & pecahan yang dulu rawan float)."""
    from services import credit_note_service as cn, gl_mapping, payment_service as ps
    from services._ar.receipt import record_receipt
    from services._ar.write_off import write_off_invoice
    from services._finance import payment_run_templates as prt, payment_runs as pr
    from services._money.migrate import migrate_all
    ctx = await _base(db)
    ap_acc = await gl_mapping.resolve("accounts_payable")
    # AR: diskon & qty × harga pecahan, receipt tunai sebagian + transfer pas, credit note, write-off, draft
    i1 = await _invoice([{"description": "Nasi kotak", "qty": 3, "unit_price": 33_333.33, "discount": 0.01},
                         {"description": "Snack", "qty": 7, "unit_price": 1_234.57}])
    await record_receipt(i1["id"], "2026-12-03", 50_000.01, "cash", None, None, user_id=B["id"])
    i2 = await _invoice([{"description": "Tumpeng", "qty": 1, "unit_price": 224_000}])
    await record_receipt(i2["id"], "2026-12-04", 224_000, "transfer", "TRF-1", ctx["bank"]["id"], user_id=B["id"])
    i3 = await _invoice([{"description": "Prasmanan", "qty": 2, "unit_price": 75_000.25}], date="2026-09-01")
    await write_off_invoice(i3["id"], reason="Pelanggan tutup", write_off_date="2026-12-06", user_id=B["id"])
    await _invoice([{"description": "Draft", "qty": 1, "unit_price": 99.99}], sent=False)
    note = await cn.create_note({"kind": "ar_credit_note", "invoice_id": i1["id"], "reason": "Kurang kirim",
                                 "date": "2026-12-05", "amount": 10_000.01}, user=A)
    await cn.approve_note(note["id"], user=B)
    # AP: hutang lama → migrasi boot (produksi), debit note retur, Payment ber-GR & ber-AP, payment run, template PPh
    await _legacy_ap(db)
    await migrate_all()
    dn = await cn.create_note({"kind": "ap_debit_note", "ap_id": "ap-1", "reason": "Tomat busuk", "date": "2026-12-05",
                               "lines": [{"line_index": 0, "qty": 3}, {"line_index": 1, "qty": 1}]}, user=A)
    await cn.approve_note(dn["id"], user=B)
    for amount, link in ((100_000.25, {"gr_id": "gr-1"}), (20_000.05, {"ap_ledger_id": "ap-2"})):
        p = await _approved_pay(ctx, amount, gl_debit_id=ap_acc, **link)
        await ps.mark_paid(p["id"], {"payment_date": DATE, "payment_ref": f"REF-{amount}"}, user=B)
    pays = [await _approved_pay(ctx, 400_000.33), await _approved_pay(ctx, 600_000.67)]
    run_ = await pr.create_payment_run({"payment_date": DATE, "bank_account_id": ctx["bank"]["id"],
                                        "pay_ids": [p["id"] for p in pays]}, user=A)
    await pr.confirm_payment_run(run_["id"], user=A)
    await pr.post_payment_run(run_["id"], {}, user=B)
    tmpl = await prt.create_template({"name": "Sewa bulanan", "bank_account_id": ctx["bank"]["id"], "schedule_day": 5,
                                      "items": [{"payee_type": "vendor", "payee_id": "v-1", "amount": 250_000.1,
                                                 "description": "Sewa ruko", "gl_debit_id": ctx["coa"]["5304"],
                                                 "wh_type": "pph23", "wh_rate": 2},
                                                {"payee_type": "other", "payee_name": "PLN", "amount": 1_234_567.89,
                                                 "description": "Listrik", "gl_debit_id": ctx["coa"]["5304"]}]},
                                     user=A)
    applied = await prt.apply_template(tmpl["id"], {"payment_date": DATE}, user=A)
    return {**ctx, "i1": i1, "i2": i2, "i3": i3, "note": note, "dn": dn, "run": run_, "tmpl": tmpl,
            "applied": applied}


_SKIP_KEYS = {"ms", "duration_ms", "generated_at", "as_of", "ran_at", "days_overdue", "page", "per_page",
              "reminders_sent", "schedule_day", "apply_count", "count", "pay_count", "documents"}


def _numbers(x, out: list) -> list:
    if isinstance(x, bool) or x is None:
        return out
    if isinstance(x, (int, float)):
        out.append(round(float(x), 2) + 0.0)
    elif isinstance(x, dict):
        for k, v in x.items():
            if k not in _SKIP_KEYS:
                _numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _numbers(v, out)
    return out


def _fingerprint(x) -> str:
    nums = sorted(_numbers(x, []))
    return f"{len(nums)}:{round(sum(nums), 2)}:" + hashlib.sha256(json.dumps(nums).encode()).hexdigest()[:16]


async def _readers(ctx) -> dict:
    from services import credit_note_service as cn, data_invariants as di, gl_mapping, payment_service as ps
    from services._ar import aging, invoice
    from services._finance import ap, payment_run_templates as prt, payment_runs as pr
    from services._finance.balances import gl_net
    invs = [await invoice.get_invoice(ctx[k]["id"]) for k in ("i1", "i2", "i3")]
    ar_acc, ap_acc = await gl_mapping.resolve("ar_receivable"), await gl_mapping.resolve("accounts_payable")
    return {
        "ar_aging": await aging.ar_aging(),
        "ar_aging_report": await aging.aging_report(as_of="2026-12-13"),
        "ar_recon": await aging.reconciliation_report("2026-12"),
        "ar_sub": {"balance": (await aging.ar_subledger_balance())["balance"]},
        "ar_invoices": [{k: v for k, v in i.items() if k in ("subtotal", "tax_amount", "total_amount", "paid_amount",
                                                            "outstanding", "credited_amount", "credited_offset",
                                                            "written_off_amount", "lines")} for i in invs],
        "ar_list": [{k: v for k, v in i.items() if k != "draft_version"}      # nomor versi draf, bukan uang (M-473)
                    for i in (await invoice.list_invoices())[0]],
        "ap_aging": await ap.ap_aging(as_of="2026-12-13"),
        "ap_sub": {"balance": (await ap.ap_subledger_balance())["balance"]},
        "ap_list": (await ap.list_ap_ledgers())[0],
        "unpaid": await ps.list_unpaid_grs(),
        "pay_kpi": await ps.payments_kpi(),
        "pays": (await ps.list_payments())[0],
        "run": await pr.get_payment_run(ctx["run"]["id"]),
        "run_kpi": await pr.kpi(),
        "tmpl": await prt.get_template(ctx["tmpl"]["id"]),
        "notes": [await cn.get_note(ctx["note"]["id"]), await cn.get_note(ctx["dn"]["id"])],
        "src_ar": await cn.sources("ar_credit_note"),
        "src_ap": await cn.sources("ap_debit_note"),
        "gl": {"ar": await gl_net([ar_acc]), "ap": await gl_net([ap_acc])},
        "ctl": [await di._check_ar(), await di._check_ap()],
    }


GOLDEN = {   # diambil dari kode SEBELUM konversi (commit A 6a136d2, jam beku) dengan P3_GOLDEN_PRINT=1
    "ap_aging": "15:1147002.2:a201726b6e964227",
    "ap_list": "9:1239001.07:34125311d45f55a4",
    "ap_sub": "1:229400.24:01258a6a553f5d9d",
    # Diubah sengaja (2026-12-23): aging & rekonsiliasi memakai aturan buku pembantu piutang (`_ar.aging._subledger`) —
    # draft Rp 99,99 di dunia uji ini belum dijurnal, jadi bukan piutang. Selisih sidik angka = kelipatan 99,99 saja:
    # total aging 48.741,94 → 48.641,95 = `ar_sub`. Lama: ar_aging "8:146225.82:ade5e0c2c176780d", ar_aging_report
    # "16:292451.64:539c7a016de72c89", ar_recon "4:665483.92:d833728fc850eb09".
    "ar_aging": "7:145925.85:43aedf0d34108b0d",
    "ar_aging_report": "14:291851.7:e378e7d2ca30a96f",
    "ar_invoices": "42:2274151.05:8e7948be3ea793ec",
    "ar_list": "53:2274652.0:97b157402fb125bc",
    "ar_recon": "4:665283.94:1b88288ee965ee3d",
    "ar_sub": "1:48641.95:a2ee8811818891a3",
    "ctl": "9:-349914.7:4319bbe673452495",
    "gl": "2:272242.25:60fe66bafe9e2ce5",
    "notes": "16:384138.35:74e0d841e5ef22ea",
    "pay_kpi": "4:1120003.3:2ac5994b72ce9812",
    "pays": "26:2609573.31:a2b92ada7419040a",
    "run": "13:3000005.0:32374ff3893cb8c5",
    "run_kpi": "3:1000001.0:1b2655b2c506c28c",
    "src_ap": "16:1085157.87:428bae7f812466f7",
    "src_ar": "8:977925.89:0a1e3b65fd09a636",
    "tmpl": "6:2969139.98:2c2a5cbb4bf7323e",
    "unpaid": "8:802431.08:5b4e156bc29237c3",
}


def test_f2_golden_readers_identical_after_conversion(db, frozen):
    """§6 F2: pembaca AR/AP/payment kini dari `*_sen` → angka rupiah identik dengan kode lama (commit A)."""
    got = run(_golden(db))
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN = " + json.dumps(got, indent=1, sort_keys=True))
    assert got == GOLDEN


async def _golden(db) -> dict:
    ctx = await _build(db)
    return {k: _fingerprint(v) for k, v in (await _readers(ctx)).items()}


def test_ar_readers_share_one_subledger_rule(db, frozen):
    """Piutang di Finance Home = AR Aging (ringkas & per customer) = rekonsiliasi = buku pembantu = metrik Asisten AI.
    Dulu draft ikut di aging/rekonsiliasi (belum dijurnal) → dua angka "piutang" berbeda. Draft/write-off yang lewat
    jatuh tempo juga tidak lagi tampil `overdue` (draft kehilangan tombol Edit/Kirim)."""
    from services._ar import aging, invoice as inv
    from services._ar.customer import create_customer
    from services._finance.home import finance_home
    from services.ai.agent import datasets

    async def ai_outstanding() -> float:
        """Metrik resmi Asisten AI `ar_outstanding` dijalankan persis seperti definisinya di kamus metrik."""
        m = next(m for m in datasets.describe({"finance.ar.read"})["kamus_metrik"] if m["id"] == "ar_outstanding")
        res = await datasets.run({"id": A["id"], "permissions": ["finance.ar.read"], "outlet_ids": ["*"]}, {
            "dataset": m["dataset"], "filters": m.get("filters"), "metrics": [{"fn": "sum", "field": "outstanding", "as": "x"}]})
        return res["rows"][0]["x"]

    async def go():
        await _build(db)
        cust_id = (await create_customer({"name": "PT Pemesan"}, user_id=A["id"]))["id"]
        lines = [{"description": "Belum terbit", "qty": 1, "unit_price": 7_000_000}]
        draft = await inv.create_invoice({"customer_id": cust_id, "invoice_date": "2026-12-01",
                                          "due_date": "2026-12-05", "lines": lines}, user_id=A["id"])
        batal = await inv.create_invoice({"customer_id": cust_id, "invoice_date": "2026-12-01",
                                          "due_date": "2026-12-05", "lines": lines}, user_id=A["id"])
        await db.ar_invoices.update_one({"id": batal["id"]}, {"$set": {"status": "cancelled"}})   # data lama (tanpa jalur batal)

        sub = (await aging.ar_subledger_balance())["balance"]
        a, rep = await aging.ar_aging(), await aging.aging_report()
        home = await finance_home()
        cust = await aging.aging_report(customer_id=cust_id)
        assert sub > 0 and [a["total_outstanding"], rep["total_outstanding"], home["ar_outstanding"],
                            await ai_outstanding()] == [sub] * 4
        assert cust["total_outstanding"] == 0 and not cust["by_customer"]
        ids = {i["id"] for rows in a["items"].values() for i in rows}
        assert not ids & {draft["id"], batal["id"]}

        r = await aging.reconciliation_report("2026-12")
        terbit = await db.ar_invoices.find({"period": "2026-12", "status": {"$nin": ["draft", "cancelled"]}}).to_list(None)
        assert round(r["invoices_issued"] * 100) == sum(i["total_amount_sen"] for i in terbit)

        listed = {i["id"]: i["status"] for i in (await inv.list_invoices())[0]}
        assert (listed[draft["id"]], listed[batal["id"]]) == ("draft", "cancelled")
        assert (await inv.get_invoice(draft["id"]))["status"] == "draft"
        sent = await inv.mark_sent(draft["id"], user_id=B["id"])       # terbit → kini piutang & lewat jatuh tempo
        assert (await inv.get_invoice(sent["id"]))["status"] == "overdue"
        assert (await aging.ar_aging())["total_outstanding"] == (await aging.ar_subledger_balance())["balance"] == sub + 7_000_000
        assert await ai_outstanding() == sub + 7_000_000
        # yang dibaca model: aturan statusnya ada di rumus metrik & catatan dataset (ikut di tiap hasil query)
        cat = datasets.describe({"finance.ar.read"}, "ar_invoices")
        assert all(s in cat["catatan"] and s in cat["metrik_resmi"][0]["rumus"] for s in ("draft", "cancelled"))
        assert (await aging.aging_report(customer_id=cust_id))["total_outstanding"] == 7_000_000
    run(go())


F2 = ("ar_invoices", "ar_receipts", "ap_ledgers", "credit_notes", "payment_requests", "payment_runs",
      "payment_run_templates")


def test_f2_writers_keep_sen_and_mirror_consistent(db, frozen):
    """Semua penulis F2 (buat/terbit/receipt/nota/write-off/Payment/run/template) menulis `*_sen` + cermin + tanda
    versi: invarian `money_mirror` bersih untuk koleksi F2 (0 dokumen tanpa tanda, 0 sen ≠ cermin)."""
    from services._money.migrate import mirror_report

    async def go():
        await _build(db)
        rep = await mirror_report()
        assert {c: rep[c] for c in F2} == {c: {} for c in F2}, rep
        inv = await db.ar_invoices.find_one({"total_amount": 224_000})
        assert (inv["total_amount_sen"], inv["paid_amount_sen"], inv["outstanding_sen"]) == (22_400_000, 22_400_000, 0)
        assert inv["paid_amount"] == 224_000 and inv["outstanding"] == 0 and inv["status"] == "paid"
    run(go())


async def call(app, method: str, path: str, body=None, *, user=B, key=None):
    from core import idempotency
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}",
         idempotency.HEADER: key or secrets.token_hex(8)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def test_f2_api_responses_stay_rupiah_without_sen_fields(db, app, frozen):
    """API tetap rupiah, `*_sen`/`_money_v` tidak bocor (core/db.serialize) — termasuk daftar AP ledger yang dulu
    mengirim dokumen mentah. Receipt lewat HTTP: nominal rupiah masuk, sen tersimpan persis."""
    async def go():
        ctx = await _build(db)
        i1, run_, tmpl = ctx["i1"]["id"], ctx["run"]["id"], ctx["tmpl"]["id"]
        pay = await db.payment_requests.find_one({"gr_id": "gr-1"})
        for path in ("/api/ar/invoices", f"/api/ar/invoices/{i1}", "/api/ar/aging", "/api/ar/reconciliation?period=2026-12",
                     "/api/finance/payments", f"/api/finance/payments/{pay['id']}", "/api/finance/payments/kpi",
                     "/api/finance/payments/unpaid-grs", "/api/finance/payment-runs", f"/api/finance/payment-runs/{run_}",
                     "/api/finance/payment-runs/kpi", "/api/finance/payment-run-templates",
                     f"/api/finance/payment-run-templates/{tmpl}", "/api/finance/credit-notes",
                     f"/api/finance/credit-notes/{ctx['dn']['id']}", "/api/finance/credit-notes/sources?kind=ar_credit_note",
                     "/api/finance/credit-notes/sources?kind=ap_debit_note", "/api/finance/ap-ledger",
                     "/api/finance/ap-invoices", "/api/finance/ap-aging"):
            r = await call(app, "GET", path)
            assert r.status_code == 200, (path, r.text[:300])
            assert not _SEN_KEY.search(r.text) and "_money_v" not in r.text, path
        i5 = await _invoice([{"description": "Katering", "qty": 1, "unit_price": 1_000_000}])
        r = await call(app, "POST", f"/api/ar/invoices/{i5['id']}/receipt",
                       {"amount": 333_333.33, "payment_method": "cash", "receipt_date": DATE})
        assert r.status_code == 200 and not _SEN_KEY.search(r.text) and r.json()["data"]["amount"] == 333_333.33, r.text[:300]
        raw = await db.ar_invoices.find_one({"id": i5["id"]})
        assert (raw["paid_amount_sen"], raw["outstanding_sen"]) == (33_333_333, 66_666_667)
        assert (raw["paid_amount"], raw["outstanding"], raw["status"]) == (333_333.33, 666_666.67, "partial")
        d = (await call(app, "GET", f"/api/ar/invoices/{i5['id']}")).json()["data"]
        assert (d["paid_amount"], d["outstanding"]) == (333_333.33, 666_666.67)
    run(go())


def test_r6_06_pay_above_remaining_by_one_sen_is_rejected(db, app, frozen):
    """R6-06: bayar 224.000,01 atas sisa 224.000 DITOLAK (dulu toleransi 0,01 → terbayar > total, sisa −0,01) — receipt
    AR (service & HTTP 400), Payment ber-hutang GR/AP, pelunasan hutang langsung, credit note. Nominal pas diterima,
    sisa tepat 0. Kode lama: semua kelebihan 1 sen lolos."""
    from core.exceptions import AuroraException
    from services import credit_note_service as cn, gl_mapping, payment_service as ps
    from services._ar.receipt import record_receipt
    from services._finance.ap_settlement import apply_ap_payment

    async def go():
        ctx = await _base(db)
        inv = await _invoice([{"description": "Tumpeng", "qty": 1, "unit_price": 224_000}])
        with pytest.raises(AuroraException) as e:
            await record_receipt(inv["id"], DATE, 224_000.01, "cash", None, None, user_id=B["id"])
        assert e.value.status_code == 400
        r = await call(app, "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                       {"amount": 224_000.01, "payment_method": "cash", "receipt_date": DATE})
        assert r.status_code in (400, 422), r.text[:300]
        with pytest.raises(AuroraException):   # > 2 desimal tidak dibulatkan diam-diam
            await record_receipt(inv["id"], DATE, 0.001, "cash", None, None, user_id=B["id"])
        with pytest.raises(AuroraException):   # credit note 1 sen di atas nilai invoice
            await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "reason": "x",
                                  "amount": 224_000.01}, user=A)
        await record_receipt(inv["id"], DATE, 224_000, "cash", None, None, user_id=B["id"])
        raw = await db.ar_invoices.find_one({"id": inv["id"]})
        assert (raw["paid_amount_sen"], raw["outstanding_sen"], raw["status"]) == (22_400_000, 0, "paid")
        assert raw["outstanding"] == 0 and raw["paid_amount"] == 224_000

        await _legacy_ap(db)
        from services._money.migrate import migrate_all
        await migrate_all()
        ap_acc = await gl_mapping.resolve("accounts_payable")
        base = {"payee_type": "vendor", "payee_id": "v-1", "description": "Pelunasan", "gl_debit_id": ap_acc,
                "bank_account_id": ctx["bank"]["id"]}
        for link, over in (({"ap_ledger_id": "ap-2"}, 120_000.56), ({"gr_id": "gr-1"}, 333_000.00)):
            with pytest.raises(AuroraException) as e:
                await ps.create_payment({**base, **link, "amount": over}, user=A)
            assert e.value.status_code == 400, link
        with pytest.raises(AuroraException) as e:
            await apply_ap_payment(db, ap_ledger_id="ap-2", amount=120_000.56, payment_ref="X", payment_id="p-over")
        assert e.value.message == "Pembayaran Rp 120.000,56 melebihi sisa hutangnya, Rp 120.000,55"
        await apply_ap_payment(db, ap_ledger_id="ap-2", amount=120_000.55, payment_ref="X", payment_id="p-ok")
        ap = await db.ap_ledgers.find_one({"id": "ap-2"})
        assert (ap["balance_sen"], ap["balance"], ap["status"]) == (0, 0, "paid")
        assert [p["amount_sen"] for p in ap["payments"]] == [12_000_055]
    run(go())


def test_f2_subledgers_equal_gl_control_exactly(db, frozen):
    """Buku pembantu AR/AP = akun kontrol GL PERSIS (sen): setelah invoice, receipt, credit note, write-off, debit note,
    Payment ber-hutang & pelunasan → `ar_control`/`ap_control` ok dengan selisih 0; selisih 1 sen kini TERDETEKSI (dulu
    toleransi Rp 1 menutupinya)."""
    from services import credit_note_service as cn, data_invariants as di, gl_mapping, journal_service, payment_service as ps
    from services._ar.receipt import record_receipt
    from services._ar.write_off import write_off_invoice
    from services._money.migrate import migrate_all

    async def go():
        ctx = await _base(db)
        i1 = await _invoice([{"description": "Nasi kotak", "qty": 3, "unit_price": 33_333.33, "discount": 0.01}])
        await record_receipt(i1["id"], DATE, 33_333.33, "qris", None, None, user_id=B["id"])
        note = await cn.create_note({"kind": "ar_credit_note", "invoice_id": i1["id"], "reason": "Kurang",
                                     "date": DATE, "amount": 1_000.01}, user=A)
        await cn.approve_note(note["id"], user=B)
        i2 = await _invoice([{"description": "Prasmanan", "qty": 2, "unit_price": 75_000.25}])
        await write_off_invoice(i2["id"], reason="Tutup", write_off_date=DATE, user_id=B["id"])
        await _invoice([{"description": "Snack", "qty": 7, "unit_price": 1_234.57}])
        await _legacy_ap(db)
        await migrate_all()
        ap_acc, re_acc = await gl_mapping.resolve("accounts_payable"), await gl_mapping.resolve("retained_earnings")
        await journal_service._post_journal(entry_date="2026-12-02", description="Saldo awal hutang", source_type="manual",
                                            source_id="ob-ap", user_id=A["id"], lines=[
                                                {"coa_id": re_acc, "dr": 453_000.54, "cr": 0},
                                                {"coa_id": ap_acc, "dr": 0, "cr": 453_000.54}])
        dn = await cn.create_note({"kind": "ap_debit_note", "ap_id": "ap-1", "reason": "Retur", "date": DATE,
                                   "lines": [{"line_index": 1, "qty": 1}]}, user=A)
        await cn.approve_note(dn["id"], user=B)
        p = await _approved_pay(ctx, 20_000.05, gl_debit_id=ap_acc, ap_ledger_id="ap-2")
        await ps.mark_paid(p["id"], {"payment_date": DATE, "payment_ref": "R-1"}, user=B)
        ar, ap = await di._check_ar(), await di._check_ap()
        assert (ar["status"], ar["values"]["diff"]) == ("ok", 0) and (ap["status"], ap["values"]["diff"]) == ("ok", 0), (ar, ap)
        # 1 sen menyimpang (mis. tulis di luar aplikasi) → gagal; dulu |selisih| ≤ Rp 1 = ok
        await db.ar_invoices.update_one({"id": i1["id"]}, {"$inc": {"outstanding_sen": 1, "outstanding": 0.01}})
        await db.ap_ledgers.update_one({"id": "ap-2"}, {"$inc": {"balance_sen": -1, "balance": -0.01}})
        ar, ap = await di._check_ar(), await di._check_ap()
        assert (ar["status"], ar["values"]["diff"]) == ("fail", -0.01) and (ap["status"], ap["values"]["diff"]) == ("fail", 0.01)
    run(go())


def _legacy(x):
    """Bentuk dokumen sebelum F2: tanpa `*_sen` & tanda versi (rekursif)."""
    if isinstance(x, dict):
        return {k: _legacy(v) for k, v in x.items() if not (k.endswith("_sen") or k == "_money_v")}
    return [_legacy(v) for v in x] if isinstance(x, list) else x


def test_f2_migration_backfills_legacy_docs_exactly_and_idempotently(db, frozen):
    """§3: dokumen F2 hasil produsen yang dibuang `*_sen`-nya → `money_sen.<koleksi>` (backfill yang dijalankan
    `migrate_all` saat boot) mengisi ulang PERSIS nilai yang ditulis produsen, cermin tidak berubah, pembaca = golden;
    jalan kedua tidak mengubah apa pun. Boot menjalankan migrasi F2 (kunci MONEY_SPEC)."""
    from services._money.migrate import backfill, verify
    from services._money.spec import MONEY_SPEC

    async def go():
        ctx = await _build(db)
        assert set(F2) <= set(MONEY_SPEC)
        before = {}
        for coll in F2:
            async for d in db[coll].find({}):
                before[(coll, d["_id"])] = d
                await db[coll].replace_one({"_id": d["_id"]}, _legacy(d))
        for coll in F2:
            out = await backfill(coll, MONEY_SPEC[coll])
            assert out["changed"] == sum(1 for c, _ in before if c == coll), (coll, out)
        for (coll, _id), d in before.items():
            assert await db[coll].find_one({"_id": _id}) == d, (coll, d.get("id"))
        for coll in F2:
            r = await verify(coll, MONEY_SPEC[coll])
            assert not (r["unmarked"] or r["mismatch"]), (coll, r)
            assert (await backfill(coll, MONEY_SPEC[coll]))["changed"] == 0
        assert {k: _fingerprint(v) for k, v in (await _readers(ctx)).items()} == GOLDEN
    run(go())
