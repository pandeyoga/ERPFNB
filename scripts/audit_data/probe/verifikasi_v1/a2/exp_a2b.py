"""Eksperimen A2 tambahan: adjustment dengan unit_cost default UI (0) dan baris campuran +/-."""
import asyncio, sys
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App
async def main():
    async with App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db = app.db
        CFS = (await db.outlets.find_one({"code": "CFS"}))["id"]
        a = await db.items.find_one({"code": "ITM-003"}); b = await db.items.find_one({"code": "ITM-005"})
        adm = await app.client("admin@fnbgroup.id"); fin = await app.client("finance@fnbgroup.id")
        async def val(item):
            r = await adm.get("/api/inventory/balance", params={"outlet_id": CFS, "item_id": item["id"]})
            row = next((x for x in r.json().get("data") or [] if x["item_id"] == item["id"]), {})
            return row.get("qty"), row.get("total_value")
        print("E8 sebelum", a["code"], await val(a))
        r = await adm.post("/api/inventory/adjustments", json={"outlet_id": CFS, "reason": "koreksi", "lines": [
            {"item_id": a["id"], "item_name": a["name"], "qty_delta": 1, "unit": "pcs", "unit_cost": 0}]})
        adj = r.json()["data"]
        st = await adm.get(f"/api/inventory/adjustments/{adj['id']}/approval-state")
        sd = st.json().get("data") or {}
        ra = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
        d = await db.adjustments.find_one({"id": adj["id"]})
        print("E8 unit_cost=0: tier", (sd.get("tier") or {}).get("label"), "| approve", ra.status_code, ra.text[:120] if ra.status_code != 200 else "",
              "| status", d.get("status"), "| JE", d.get("journal_entry_id") is not None,
              "| movements", await db.inventory_movements.count_documents({"ref_id": adj["id"]}), "| sesudah", await val(a))
        # baris campuran: hapus 20 unit A (rugi) + tambah 20 unit B fiktif, harga sama → total_value 0
        qa, _ = await val(a); qb, _ = await val(b)
        r = await adm.post("/api/inventory/adjustments", json={"outlet_id": CFS, "reason": "campuran", "lines": [
            {"item_id": a["id"], "item_name": a["name"], "qty_delta": -5, "unit": "kg", "unit_cost": 200000},
            {"item_id": b["id"], "item_name": b["name"], "qty_delta": 5, "unit": "kg", "unit_cost": 200000}]})
        adj = r.json()["data"]
        st = (await adm.get(f"/api/inventory/adjustments/{adj['id']}/approval-state")).json().get("data") or {}
        ra = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
        d = await db.adjustments.find_one({"id": adj["id"]})
        je = await db.journal_entries.find_one({"id": d.get("journal_entry_id")}) if d.get("journal_entry_id") else None
        amt = sum(float(l.get("dr", 0) or 0) for l in (je or {}).get("lines", []))
        print("E9 campuran -1jt/+1jt: total_value", adj.get("total_value"), "| tier", (st.get("tier") or {}).get("label"),
              "| langkah", len(st.get("steps") or []), "| approve", ra.status_code, "| status", d.get("status"), "| nilai JE (Σdr)", amt)
asyncio.run(main())
