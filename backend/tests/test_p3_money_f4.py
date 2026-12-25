"""P3 / F4 (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §6 F4): persediaan & pengadaan → integer sen.

- Golden: buku kecil dibuat lewat produsen asli (`procurement_service` PO/GR/batal GR, `inventory_service` transfer kirim/
  terima/batal, penyesuaian, opname, `valuation.record_movements` saldo awal & pemakaian), lalu semua pembaca nilai
  persediaan/pengadaan (saldo stok, valuasi, Usage Log, stock_rows per tanggal, rincian per jenis mutasi, HPP resep,
  biaya rata-rata, matrix, rekonsiliasi stok vs GL, kontrol GL persediaan, top vendor AI, Excel vendor performance,
  dokumen PO/GR/transfer/penyesuaian/opname, jurnal per sumber) dibandingkan dengan angka yang diambil dari kode SEBELUM
  konversi (dibulatkan ke sen untuk membuang derau float lama). Field `_sen`/`_money_v` tidak bocor ke respons.
- Valuasi sen: nilai keluar = `prorate(value_sen, qty_keluar, qty)`; stok habis → nilai 0 persis; GL persediaan = Σ
  `value_sen` mutasi (kontrol tanpa toleransi — dulu Rp 1.000).
- Migrasi: dokumen lama tanpa `_sen` → backfill `money_sen.<koleksi>` → pembaca sama; cermin cocok (`money_mirror`).
Tanpa jaringan.
"""
import asyncio
import json
import secrets
from datetime import date, timedelta

import mongomock_motor
import pytest

from core import db as core_db

A = {"id": "u-f4", "email": "f4@contoh.com", "full_name": "F4", "outlet_ids": ["*"], "role_ids": [],
     "permissions": ["*", "finance.sod.override"], "status": "active"}
B = {**A, "id": "u-f4b", "email": "f4b@contoh.com", "full_name": "F4B"}      # penerima kiriman (M-196: bukan pengirimnya)


def run(c):
    return asyncio.run(c)


def _d(days: int = 0) -> str:
    from core.clock import today_str
    return (date.fromisoformat(today_str()) + timedelta(days=days)).isoformat()


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f4"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        for c in ("PO", "GR", "OPN", "PR", "TRF", "ADJ", "DN"):
            if not await mdb.number_series.find_one({"code": c}):
                await mdb.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                                    "current_value": 0, "reset": "never", "deleted_at": None})
        for o in ("o1", "o2"):
            await mdb.outlets.insert_one({"id": o, "code": o.upper(), "name": f"Toko {o}", "active": True,
                                          "deleted_at": None})
        await mdb.vendors.insert_many([
            {"id": "v1", "code": "V1", "name": "PT Pemasok", "active": True, "deleted_at": None},
            {"id": "v2", "code": "V2", "name": "CV Sayur", "active": True, "deleted_at": None}])
        await mdb.items.insert_many([
            {"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "minyak", "code": "MYK", "name": "Minyak", "unit_default": "l", "active": True, "deleted_at": None},
            {"id": "susu", "code": "SSU", "name": "Susu UHT", "unit_default": "l", "active": True, "deleted_at": None,
             "track_batch": True, "track_expiry": True},
        ])
        await core_db.ensure_indexes()
    run(seed())
    return mdb


async def _build(db) -> dict:
    """Buku kecil lewat produsen asli; harga ganjil & qty desimal supaya pembulatan teruji."""
    from services import inventory_service as inv, procurement_service as ps
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements
    po = await ps.create_po({"vendor_id": "v1", "outlet_id": "o1", "lines": [
        {"item_id": "beras", "item_name": "Beras", "qty": 12.5, "unit": "kg", "unit_cost": 13_333.33,
         "discount": 1_234.56, "tax_rate": 11},
        {"item_id": "minyak", "item_name": "Minyak", "qty": 7, "unit": "l", "unit_cost": 21_999.99, "tax_rate": 0.11}]},
        user=A)
    await ps.send_po(po["id"], user=A)
    gr1 = await ps.post_gr({"vendor_id": "v1", "outlet_id": "o1", "po_id": po["id"], "invoice_no": "INV-F4-1",
                            "lines": [{"po_line_index": 0, "qty_received": 10, "invoice_unit_cost": 13_400},
                                      {"po_line_index": 1, "qty_received": 7}]}, user=A)
    gr2 = await ps.post_gr({"vendor_id": "v2", "outlet_id": "o1", "invoice_no": "INV-F4-2", "tax_rate": 0.11, "lines": [
        {"item_id": "susu", "item_name": "Susu UHT", "qty_received": 20, "unit": "l", "unit_cost": 18_765.43,
         "batch_no": "B1", "expiry_date": _d(60)},
        {"item_id": "beras", "item_name": "Beras", "qty_received": 3.3, "unit": "kg", "unit_cost": 14_100.07}]},
        user=A)
    gr3 = await ps.post_gr({"vendor_id": "v1", "outlet_id": "o2", "invoice_no": "INV-F4-3", "lines": [
        {"item_id": "beras", "item_name": "Beras", "qty_received": 5, "unit": "kg", "unit_cost": 12_999.99}]}, user=A)
    await record_movements([{"outlet_id": "o2", "item_id": "minyak", "movement_type": MT.OPENING,
                             "movement_date": _d(), "qty": 4.25, "total_cost": 93_500.55, "ref_type": "test",
                             "ref_id": "opening"}])
    t1 = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "lines": [
        {"item_id": "beras", "qty": 4.7}, {"item_id": "minyak", "qty": 2.2}]}, user=A)
    await inv.send_transfer(t1["id"], user=A)
    await inv.receive_transfer(t1["id"], user=B, lines=[{"line_index": 0, "qty_received": 4.5}], reason="tercecer")
    t2 = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "lines": [
        {"item_id": "susu", "qty": 3}]}, user=A)
    await inv.send_transfer(t2["id"], user=A)
    await inv.cancel_transfer(t2["id"], user=A, reason="batal kirim")
    adj = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "lines": [
        {"item_id": "beras", "qty_delta": -1.37}, {"item_id": "minyak", "qty_delta": 0.4}]}, user=A, auto_approve=True)
    # data lama: alasan waste dulu boleh memuat baris tambah (kini ditolak, M-193) — pembaca tetap harus sama
    await core_db.get_db().inventory_movements.update_many({"ref_id": adj["id"]}, {"$set": {"reason": "waste"}})
    opn = await inv.start_opname({"outlet_id": "o2"}, user=A)
    await inv.update_opname_lines(opn["id"], [{"item_id": "beras", "counted_qty": 9.15},
                                              {"item_id": "minyak", "counted_qty": 6.5}], user=A)
    await inv.submit_opname(opn["id"], user=A)
    await ps.reverse_gr(gr3["id"], user=A, reason="salah kirim")
    await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": MT.ISSUE, "movement_date": _d(),
                             "qty": -2.123, "ref_type": "test", "ref_id": "pakai"}])
    # stok habis: seluruh nilai sisa ikut keluar
    rows = await inv.stock_balance(outlet_id="o1", item_id="minyak")
    left = rows[0][0]["qty"]
    await record_movements([{"outlet_id": "o1", "item_id": "minyak", "movement_type": MT.ISSUE, "movement_date": _d(),
                             "qty": -left, "ref_type": "test", "ref_id": "habis"}])
    return {"po": po["id"], "gr": [gr1["id"], gr2["id"], gr3["id"]], "transfer": [t1["id"], t2["id"]],
            "adjustment": adj["id"], "opname": opn["id"]}


_DOC_FIELDS = {
    "purchase_orders": (("subtotal", "tax_total", "discount_total", "grand_total"), ("discount", "total")),
    "goods_receipts": (("subtotal", "tax_total", "discount_total", "grand_total"), ("discount", "tax_amount",
                                                                                     "total_cost")),
    "transfers": (("total_value", "shortage_value"), ("total_cost", "received_value", "short_value")),
    "adjustments": (("total_value", "net_value", "gain_value", "loss_value", "posted_value"), ("total_cost",)),
    "opname_sessions": (("total_variance_value", "variance_gain_value", "variance_loss_value"), ("variance_value",)),
}


def _norm(v):
    if isinstance(v, float):
        return round(v + 0.0, 2) + 0.0
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return v


def _no_sen(obj, where: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert not (str(k).endswith("_sen") or k == "_money_v"), f"{where}: {k} bocor ke respons"
            _no_sen(v, where)
    elif isinstance(obj, list):
        for v in obj:
            _no_sen(v, where)


async def _fingerprint(db, ids: dict) -> dict:
    from services import data_invariants, inventory_service as inv, procurement_service as ps
    from services._inventory import valuation as val
    from services.ai_executive_qa_service import _tool_get_top_vendors
    from services.ai_finance.reconcile import inventory_vs_gl
    from services.inventory_matrix_service import stock_balance_matrix
    out: dict = {}
    rows, _ = await inv.stock_balance(per_page=10 ** 6)
    _no_sen(rows, "stock_balance")
    out["balance"] = sorted([r["item_id"], r["outlet_id"], r["qty"], r["total_value"], r["avg_cost"]] for r in rows)
    v = await inv.valuation()
    out["valuation"] = {k: v[k] for k in ("total_value", "item_count", "by_outlet")}
    movs, meta = await inv.list_movements(usage_only=True, per_page=1000)
    _no_sen(movs, "list_movements")
    out["usage_summary"] = meta["summary"]
    allm, _ = await inv.list_movements(per_page=1000)
    out["movements"] = sorted([m["movement_type"], m["item_id"], m["outlet_id"], round(m["qty"], 6),
                               m.get("total_cost"), m.get("total_value")] for m in allm)
    out["stock_rows"] = sorted([r["item_id"], r["outlet_id"], r["qty"], r["value"], r["avg_cost"]]
                               for r in await val.stock_rows(as_of=_d()))
    out["by_type"] = await val.value_by_outlet_type(until=_d())
    out["avg_costs"] = await val.item_avg_costs(["beras", "minyak", "susu"])
    out["unit_cost"] = {f"{o}:{i}": await val.unit_cost(o, i) for o in ("o1", "o2") for i in ("beras", "minyak", "susu")}
    bals = await db.inventory_cost_balances.find({}, {"_id": 0, "id": 1, "qty": 1, "value": 1}).to_list(None)
    out["cost_balances"] = sorted([b["id"], round(b["qty"], 6), b["value"]] for b in bals)
    docs: dict = {}
    getters = {"purchase_orders": ps.get_po_by_id, "transfers": inv.get_transfer, "opname_sessions": inv.get_opname}
    for coll, (scalars, line_fields) in _DOC_FIELDS.items():
        for d in await db[coll].find({}, {"_id": 0, "id": 1}).sort("created_at", 1).to_list(None):
            full = await getters[coll](d["id"]) if coll in getters else \
                core_db.serialize(await db[coll].find_one({"id": d["id"]}))
            _no_sen(full, coll)
            docs.setdefault(coll, []).append({
                **{f: full.get(f) for f in scalars},
                "lines": [{f: ln.get(f) for f in line_fields} for ln in full.get("lines") or []]})
    out["docs"] = docs
    je: dict = {}
    async for j in db.journal_entries.find({"status": "posted"}, {"_id": 0}):
        k = j.get("source_type")
        for ln in j.get("lines") or []:
            key = f"{k}:{ln.get('coa_code') or ln.get('coa_id')}"
            je[key] = round(je.get(key, 0.0) + float(ln.get("dr") or 0) - float(ln.get("cr") or 0), 2)
    out["je"] = {k: v for k, v in je.items() if v}
    m = await stock_balance_matrix()
    out["matrix"] = m["totals"]
    rec = await inventory_vs_gl(A)
    out["recon"] = sorted([r.get("outlet_id"), r["status"], r["nilai_kartu_stok"], r["saldo_gl"], r["selisih"]]
                          for r in rec["rows"])
    chk = await data_invariants._check_inventory()
    out["inv_control"] = {k: chk["values"].get(k) for k in ("gl", "subledger", "diff")}
    out["top_vendors"] = (await _tool_get_top_vendors({}, user=A))["vendors"]
    out["vendor_perf"] = await _vendor_perf_values()
    return _norm(out)


async def _vendor_perf_values() -> list:
    """Kolom "Total Purchase Value" Excel vendor performance ($sum grand_total PO)."""
    from services.reports_excel_procurement_service import generate_vendor_performance_excel
    res = await generate_vendor_performance_excel()
    ws = (res[0] if isinstance(res, tuple) else res).active
    vals = []
    for row in ws.iter_rows(values_only=True):
        if row and isinstance(row[3] if len(row) > 3 else None, (int, float)) and not isinstance(row[3], bool):
            vals.append([row[0], row[3]])
    return vals


# Sidik angka kode SEBELUM konversi F4 (dijalankan pada p3-f1 9234643, lalu ditempel apa adanya).
GOLDEN: dict = json.loads(r"""
{
 "avg_costs": {"beras": {"cost": 13458.26, "qty": 9.26, "unit": "kg"}, "minyak": {"cost": 22000.08, "qty": 6.5, "unit": "l"}, "susu": {"cost": 18765.43, "qty": 20.0, "unit": "l"}},
 "balance": [["beras", "o1", 5.11, 68685.65, 13449.31], ["beras", "o2", 4.15, 55897.43, 13469.26], ["minyak", "o1", 0.0, 0.0, 21999.99], ["minyak", "o2", 6.5, 143000.53, 22000.08], ["susu", "o1", 20.0, 375308.6, 18765.43]],
 "by_type": {"o1": {"adjustment": -9625.56, "issue": -142952.84, "receipt": 708184.41, "transfer_in": 56296.29, "transfer_out": -167908.05}, "o2": {"opening": 93500.55, "opname_diff": -3524.49, "transfer_in": 108921.9}},
 "cost_balances": [["o1:beras", 5.11, 68685.65], ["o1:minyak", 0.0, 0.0], ["o1:susu", 20.0, 375308.6], ["o2:beras", 4.15, 55897.43], ["o2:minyak", 6.5, 143000.53], ["o2:susu", 0.0, 0.0]],
 "docs": {"adjustments": [{"gain_value": 8800.0, "lines": [{"total_cost": -18425.56}, {"total_cost": 8800.0}], "loss_value": 18425.56, "net_value": -9625.56, "posted_value": 27225.56, "total_value": 27225.56}], "goods_receipts": [{"discount_total": 987.65, "grand_total": 317843.6, "lines": [{"discount": 987.65, "tax_amount": 14558.02, "total_cost": 132345.65}, {"discount": 0.0, "tax_amount": 16939.99, "total_cost": 153999.93}], "subtotal": 286345.58, "tax_total": 31498.01}, {"discount_total": 0.0, "grand_total": 468241.1, "lines": [{"discount": 0.0, "tax_amount": 41283.95, "total_cost": 375308.6}, {"discount": 0.0, "tax_amount": 5118.33, "total_cost": 46530.23}], "subtotal": 421838.83, "tax_total": 46402.27}, {"discount_total": 0.0, "grand_total": 64999.95, "lines": [{"discount": 0.0, "tax_amount": 0.0, "total_cost": 64999.95}], "subtotal": 64999.95, "tax_total": 0.0}], "opname_sessions": [{"lines": [{"variance_value": -4624.49}, {"variance_value": 1100.0}], "total_variance_value": -3524.49, "variance_gain_value": 1100.0, "variance_loss_value": 4624.49}], "purchase_orders": [{"discount_total": 1234.56, "grand_total": 354569.51, "lines": [{"discount": 1234.56, "total": 183629.59}, {"discount": 0.0, "total": 170939.92}], "subtotal": 319431.99, "tax_total": 35137.52}], "transfers": [{"lines": [{"received_value": 60521.92, "short_value": 2689.86, "total_cost": 63211.78}, {"received_value": 48399.98, "short_value": 0.0, "total_cost": 48399.98}], "shortage_value": 2689.86, "total_value": 111611.76}, {"lines": [{"received_value": null, "short_value": null, "total_cost": 56296.29}], "shortage_value": null, "total_value": 56296.29}]},
 "inv_control": {"diff": 49452.3, "gl": 692344.51, "subledger": 642892.21},
 "je": {"adjustment:1301": -9625.56, "adjustment:5001": -8800.0, "adjustment:5420": 18425.56, "goods_receipt:1301": 773184.37, "goods_receipt:1401": 77900.28, "goods_receipt:2101": -851084.65, "opname:1301": -3524.49, "opname:5001": 3524.49, "reversal:1301": -64999.95, "reversal:2101": 64999.95, "transfer:1301": -2689.86, "transfer:5420": 2689.86},
 "matrix": {"by_outlet": {"o1": {"qty": 25.11, "value": 443994.25}, "o2": {"qty": 10.65, "value": 198897.96}}, "grand_total_value": 642892.21},
 "movements": [["adjustment", "beras", "o1", -1.37, -18425.56, 18425.56], ["adjustment", "minyak", "o1", 0.4, 8800.0, 8800.0], ["issue", "beras", "o1", -2.12, -28552.89, 28552.89], ["issue", "minyak", "o1", -5.2, -114399.95, 114399.95], ["opening", "minyak", "o2", 4.25, 93500.55, 93500.55], ["opname_diff", "beras", "o2", -0.35, -4624.49, 4624.49], ["opname_diff", "minyak", "o2", 0.05, 1100.0, 1100.0], ["receipt", "beras", "o1", 3.3, 46530.23, 46530.23], ["receipt", "beras", "o1", 10.0, 132345.65, 132345.65], ["receipt", "minyak", "o1", 7.0, 153999.93, 153999.93], ["receipt", "susu", "o1", 20.0, 375308.6, 375308.6], ["transfer_in", "beras", "o2", 4.5, 60521.92, 60521.92], ["transfer_in", "minyak", "o2", 2.2, 48399.98, 48399.98], ["transfer_in", "susu", "o1", 3.0, 56296.29, 56296.29], ["transfer_out", "beras", "o1", -4.7, -63211.78, 63211.78], ["transfer_out", "minyak", "o1", -2.2, -48399.98, 48399.98], ["transfer_out", "susu", "o1", -3.0, -56296.29, 56296.29]],
 "recon": [["o1", "selisih", 443994.25, 586947.1, -142952.85], ["o2", "selisih", 198897.96, 105397.41, 93500.55]],
 "stock_rows": [["beras", "o1", 5.11, 68685.65, 13449.31], ["beras", "o2", 4.15, 55897.43, 13469.26], ["minyak", "o1", 0.0, 0.0, 21999.99], ["minyak", "o2", 6.5, 143000.53, 22000.08], ["susu", "o1", 20.0, 375308.6, 18765.43]],
 "top_vendors": [{"gr_count": 1, "spend": 468241.1, "vendor_id": "v2", "vendor_name": "CV Sayur"}, {"gr_count": 1, "spend": 317843.6, "vendor_id": "v1", "vendor_name": "PT Pemasok"}],
 "unit_cost": {"o1:beras": 13449.31, "o1:minyak": 21999.99, "o1:susu": 18765.43, "o2:beras": 13469.26, "o2:minyak": 22000.08, "o2:susu": 0.0},
 "usage_summary": {"count": 7, "type_counts": {"adjustment": 1, "issue": 2, "opname_diff": 1, "transfer_out": 3}, "usage_value": 333910.94, "waste_value": 18425.56},
 "valuation": {"by_outlet": {"o1": 443994.25, "o2": 198897.96}, "item_count": 4, "total_value": 642892.21},
 "vendor_perf": [["PT Pemasok", 354569.51], ["TOTAL", 354569.51]]
}
""")


# Perubahan SAH (dinyatakan; selain ini angka wajib identik). Semuanya berasal dari dua aturan ADR-0012 §3:
#  (a) nominal baris = qty × harga dibulatkan SEKALI ke sen, total dokumen = Σ baris (dulu Σ float tak dibulatkan);
#  (b) PPN dokumen pembelian dihitung per tarif di tingkat dokumen lalu dibagi ke baris (`allocate`) — Σ PPN baris =
#      PPN header = PPN jurnal/hutang (dulu header ≠ Σ baris).
# Akibatnya grand_total GR = subtotal + PPN persis; dulu GR1 317.843,60 ≠ 286.345,58 + 31.498,01 dan `_post_journal`
# menyerap selisih 1 sen ke debit persediaan → GL persediaan 1 sen di atas kartu stok (kontrol persediaan selisih).
_SESUDAH = {
    "docs.goods_receipts.0.grand_total": 317843.59,          # = subtotal + PPN (dulu +1 sen)
    "docs.goods_receipts.1.lines.0.tax_amount": 41283.94,    # (b): Σ baris 46.402,27 = header (dulu Σ baris ,28)
    "docs.purchase_orders.0.lines.0.total": 183629.6,        # (a): 183.629,5899… dibulatkan sekali
    "docs.purchase_orders.0.subtotal": 319432.0,             # (a): Σ baris
    "docs.purchase_orders.0.grand_total": 354569.52,
    "je.goods_receipt:1301": 773184.36,                      # debit persediaan GR = Σ nilai mutasi terima persis
    "je.goods_receipt:2101": -851084.64,                     # hutang GR1 = grand_total baru
    "inv_control.gl": 692344.5,
    "inv_control.diff": 49452.29,                            # selisih sisa = mutasi tanpa jurnal di skenario ini
    "recon.0.3": 586947.09,
    "recon.0.4": -142952.84,
    "top_vendors.1.spend": 317843.59,
    "vendor_perf.0.1": 354569.52,
    "vendor_perf.1.1": 354569.52,
}


def _expected() -> dict:
    exp = json.loads(json.dumps(GOLDEN))
    for path, val in _SESUDAH.items():
        *head, last = path.split(".")
        node = exp
        for k in head:
            node = node[int(k)] if isinstance(node, list) else node[k]
        if isinstance(node, list):
            node[int(last)] = val
        else:
            node[last] = val
    return exp


def test_golden_pembaca_f4_sama_dengan_sebelum_konversi(db):
    """Angka respons rupiah (dibulatkan ke sen) = sidik angka kode SEBELUM konversi F4 (data lewat produsen asli),
    kecuali perubahan sah `_SESUDAH` yang dinyatakan."""
    async def go():
        ids = await _build(db)
        return await _fingerprint(db, ids)
    fp = run(go())
    exp = _expected()
    for key in sorted(set(exp) | set(fp)):
        assert fp.get(key) == exp.get(key), key


_F4_COLLS = ("inventory_movements", "inventory_cost_balances", "goods_receipts", "purchase_orders", "transfers",
             "adjustments", "opname_sessions")


def _strip_sen(d):
    if isinstance(d, dict):
        return {k: _strip_sen(v) for k, v in d.items() if not (str(k).endswith("_sen") or k == "_money_v")}
    if isinstance(d, list):
        return [_strip_sen(x) for x in d]
    return d


def test_migrasi_dokumen_lama_tanpa_sen_pembaca_sama(db):
    """Dokumen lama (hanya rupiah, tanpa `_sen`/tanda versi) → migrasi boot (`inventory_ledger` lalu `money_sen.*`)
    → semua pembaca sama persis dengan sebelum dilucuti; cermin `money_mirror` bersih untuk koleksi F4."""
    from services._inventory.valuation import migrate_inventory_ledger
    from services._money.migrate import migrate_all, mirror_report

    async def go():
        ids = await _build(db)
        before = await _fingerprint(db, ids)
        for coll in _F4_COLLS:
            async for d in db[coll].find({}):
                await db[coll].replace_one({"_id": d["_id"]}, _strip_sen(d))
        assert not await db.inventory_movements.find_one({"total_cost_sen": {"$exists": True}})
        await migrate_inventory_ledger()          # urutan server.lifespan: ledger persediaan dulu, lalu money_sen.*
        await migrate_all()
        rep = await mirror_report()
        assert {c: rep[c] for c in _F4_COLLS} == {c: {} for c in _F4_COLLS}
        return before, await _fingerprint(db, ids)
    before, after = run(go())
    for key in sorted(set(before) | set(after)):
        assert after.get(key) == before.get(key), key


def test_stok_habis_nilai_nol_dan_keluar_prorata(db):
    """Nilai keluar = prorate(value_sen, qty keluar, qty) — sisa sen tidak hilang; stok habis → nilai 0 persis."""
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements

    async def go():
        base = {"outlet_id": "o1", "item_id": "beras", "movement_date": _d(), "ref_type": "test"}
        await record_movements([{**base, "movement_type": MT.OPENING, "qty": 3, "total_cost": 100, "ref_id": "a"}])
        m1 = (await record_movements([{**base, "movement_type": MT.ISSUE, "qty": -1, "ref_id": "b"}]))[0]
        bal = await db.inventory_cost_balances.find_one({"outlet_id": "o1", "item_id": "beras"})
        assert (m1["total_cost_sen"], bal["value_sen"]) == (-3333, 6667)
        m2 = (await record_movements([{**base, "movement_type": MT.ISSUE, "qty": -2, "ref_id": "c"}]))[0]
        bal = await db.inventory_cost_balances.find_one({"outlet_id": "o1", "item_id": "beras"})
        assert m2["total_cost_sen"] == -6667 and bal["value_sen"] == 0 and bal["value"] == 0.0 and bal["qty"] == 0
    run(go())


def test_gr_total_ppn_dan_jurnal_persediaan_sama_mutasi(db):
    """GR: grand_total = subtotal + PPN persis (PPN tingkat dokumen dibagi ke baris), debit persediaan jurnal = Σ nilai
    mutasi terima — dulu GR 317.843,60 ≠ 286.345,58 + 31.498,01 dan 1 sen terserap ke debit persediaan."""
    from services import gl_mapping, procurement_service as ps

    async def go():
        gr = await ps.post_gr({"vendor_id": "v1", "outlet_id": "o1", "invoice_no": "INV-T1", "tax_rate": 0.11, "lines": [
            {"item_id": "beras", "qty_received": 10, "unit": "kg", "unit_cost": 13_400, "discount": 1_234.56},
            {"item_id": "minyak", "qty_received": 7, "unit": "l", "unit_cost": 21_999.99}]}, user=A)
        doc = await db.goods_receipts.find_one({"id": gr["id"]})
        assert doc["grand_total_sen"] == doc["subtotal_sen"] + doc["tax_total_sen"]
        assert sum(ln["tax_amount_sen"] for ln in doc["lines"]) == doc["tax_total_sen"]
        movs = await db.inventory_movements.find({"ref_id": gr["id"]}).to_list(None)
        je = await db.journal_entries.find_one({"source_type": "goods_receipt", "source_id": gr["id"]})
        inv = await gl_mapping.resolve("inventory", scope_outlet_id="o1")
        assert sum(ln["dr_sen"] for ln in je["lines"] if ln["coa_id"] == inv) == \
            sum(m["total_cost_sen"] for m in movs) == doc["subtotal_sen"]
    run(go())


def test_kontrol_persediaan_tanpa_toleransi(db):
    """Kontrol GL persediaan vs Σ nilai mutasi: selisih 1 sen = gagal (dulu lolos sampai Rp 1.000)."""
    from services import data_invariants, gl_mapping, procurement_service as ps
    from services._journal._common import _post_journal

    async def go():
        await ps.post_gr({"vendor_id": "v1", "outlet_id": "o1", "invoice_no": "INV-T2", "lines": [
            {"item_id": "beras", "qty_received": 3.3, "unit": "kg", "unit_cost": 14_100.07}]}, user=A)
        ok = await data_invariants._check_inventory()
        assert ok["status"] == "ok" and ok["values"]["diff"] == 0
        inv = await gl_mapping.resolve("inventory", scope_outlet_id="o1")
        other = await gl_mapping.resolve_or("inventory_variance", "cogs")
        await _post_journal(entry_date=_d(), description="uji 1 sen", source_type="test", source_id="sen-1",
                            lines=[{"coa_id": inv, "dr_sen": 1, "cr_sen": 0}, {"coa_id": other, "dr_sen": 0, "cr_sen": 1}])
        bad = await data_invariants._check_inventory()
        assert bad["status"] == "fail" and bad["values"]["diff"] == 0.01
    run(go())


def test_c_po_dari_penawaran_vendor_non_pkp_tanpa_ppn(db):
    """F4-C: PO dari penawaran RFQ vendor non-PKP tanpa PPN (dulu selalu tarif PPN berlaku → PPN masukan fiktif);
    vendor PKP → PPN; status belum diisi → tanpa PPN + catatan (`test_uat_p`)."""
    from services import rfq_service as rs

    async def go():
        await db.vendors.update_one({"id": "v2"}, {"$set": {"pkp": "non_pkp"}})
        await db.vendors.update_one({"id": "v1"}, {"$set": {"pkp": "pkp"}})
        out = {}
        for vid in ("v1", "v2"):
            rfq = await rs.create_rfq({"outlet_id": "o1", "vendor_ids": ["v1", "v2"],
                                       "items": [{"item_id": "beras", "item_name": "Beras", "qty": 10, "uom": "kg"}]}, A)
            for v in ("v1", "v2"):
                await rs.upsert_quote(rfq["id"], v, {"lines": [{"item_id": "beras", "unit_price": 13_000}]})
            out[vid] = (await rs.accept_quote(rfq["id"], vid, A))["po"]
        assert out["v2"]["tax_total"] == 0 and out["v2"]["grand_total"] == 130_000
        assert [ln["tax_rate"] for ln in out["v2"]["lines"]] == [0]
        assert out["v1"]["tax_total"] > 0
    run(go())
    # isian form (`pkp`) diutamakan atas `is_pkp` lama; kosong/tidak ada = belum diketahui
    assert [rs.vendor_non_pkp(v) for v in ({"is_pkp": False}, {"pkp": "Non-PKP"}, {"pkp": "pkp", "is_pkp": False},
                                           {"is_pkp": True}, {}, None, {"pkp": ""})] == \
        [True, True, False, False, False, False, False]


def test_b_opname_per_batch_selisih_ke_batch_itu_vs_qty_saat_submit(db):
    """F4-B (ADR-0013): selisih per batch dibukukan ke batch yang dihitung, terhadap qty sisa batch SAAT submit (mutasi
    selama hitung sudah di stok); +/− pada item yang sama → dua mutasi & dua arah jurnal; validasi batch."""
    from core.exceptions import ValidationError
    from services import inventory_service as inv, procurement_service as ps
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements

    async def go():
        for bno, days in (("A", 10), ("B", 90)):
            await ps.post_gr({"vendor_id": "v1", "outlet_id": "o1", "invoice_no": "INV-B" + bno, "lines": [
                {"item_id": "susu", "qty_received": 10, "unit": "l", "unit_cost": 18_000, "batch_no": bno,
                 "expiry_date": _d(days)}]}, user=A)
        await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": MT.OPENING, "qty": 5,
                                 "total_cost": 60_000, "movement_date": _d(), "ref_type": "test", "ref_id": "o"}])
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        rows = {b["batch_no"]: b for b in next(ln for ln in s["lines"] if ln["item_id"] == "susu")["batches"]}
        assert {k: r["system_qty"] for k, r in rows.items()} == {"A": 10, "B": 10}
        with pytest.raises(ValidationError):      # item tidak terlacak tidak punya batch
            await inv.update_opname_lines(s["id"], [{"item_id": "beras", "batch_no": "X", "counted_qty": 1}], user=A)
        with pytest.raises(ValidationError):      # batch baru item track_expiry wajib bertanggal
            await inv.update_opname_lines(s["id"], [{"item_id": "susu", "batch_no": "C", "counted_qty": 1}], user=A)
        await inv.update_opname_lines(s["id"], [
            {"item_id": "susu", "batch_id": rows["A"]["batch_id"], "counted_qty": 12},
            {"item_id": "susu", "batch_id": rows["B"]["batch_id"], "counted_qty": 7}], user=A)
        # selama hitung: 2 l keluar dari batch B (menunjuk batch) → qty sistem B saat submit 8, selisih B = −1
        await record_movements([{"outlet_id": "o1", "item_id": "susu", "movement_type": MT.ISSUE, "qty": -2,
                                 "batch_id": rows["B"]["batch_id"], "movement_date": _d(), "ref_type": "test",
                                 "ref_id": "pakai"}])
        done = await inv.submit_opname(s["id"], user=A)
        got = {b["batch_no"]: b["qty_remaining"] async for b in db.inventory_batches.find({"item_id": "susu"})}
        assert got == {"A": 12, "B": 7}
        movs = await db.inventory_movements.find({"ref_id": s["id"]}).to_list(None)
        assert sorted((m["batches"][0]["batch_no"], m["qty"]) for m in movs) == [("A", 2), ("B", -1)]
        assert (done["variance_gain_value"], done["variance_loss_value"]) == (36_000, 18_000)
        ln = next(x for x in done["lines"] if x["item_id"] == "susu")
        assert ln["variance"] == 1 and ln["variance_value"] == 18_000
    run(go())
