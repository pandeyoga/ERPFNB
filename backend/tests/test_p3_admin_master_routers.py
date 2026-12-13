"""P3 / U4 (G8 + G9): router admin & master tipis — akses DB di service domain, body tulis = model Pydantic.

Router: admin.py, admin_menu.py, menu_master.py, master.py, data_management.py, approval_matrix.py, system_settings.py,
user_preferences.py, report_schedules.py. Dua jenis tes:
- REGRESI (gagal di kode lama): gerbang G8/G9 nol untuk router ini; body yang dulu diterima mentah sekarang ditolak
  di batas sistem (mass assignment PATCH workflow, kunci `$`/`.`, nilai objek di field teks, kredensial env sembarang
  pada tes WhatsApp, format jam jadwal laporan);
- PELESTARIAN: alur nyata lewat API (produsen asli → konsumen) tetap memberi respons & efek yang sama setelah logika
  dipindah ke service (pengguna/peran, aturan bisnis, matriks persetujuan, e-menu, menu, jadwal, preferensi).
Tanpa jaringan: aplikasi in-process di atas mongomock.
"""
import importlib.util
import secrets
import os

import pytest

from tests.inprocess_api import client, fresh_db, make_user, run

U4_ROUTERS = ("admin", "admin_menu", "menu_master", "master", "data_management", "approval_matrix",
              "system_settings", "user_preferences", "report_schedules")


@pytest.fixture(scope="module")
def gates_mod():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data", "gates.py")
    spec = importlib.util.spec_from_file_location("audit_gates_p3_u4", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mine(rows):
    return [r for r in rows if any(r.startswith(f"routers/{n}.py:") for n in U4_ROUTERS)]


def test_u4_routers_have_no_direct_db_access(gates_mod):
    """G8: dulu 113 situs akses DB langsung di 9 router ini."""
    assert _mine(gates_mod.g8()) == []


def test_u4_routers_have_no_raw_dict_body(gates_mod):
    """G9: dulu 23 route tulis menerima `dict` mentah."""
    assert _mine(gates_mod.g9()) == []


# ───────────────────────────── aturan bisnis & matriks persetujuan ─────────────────────────────

def _entity_and_perm():
    from core.perms_catalog import PERMISSIONS_CATALOG
    from services._approval.constants import ENTITY_COLLECTIONS, ENTITY_LABELS
    et = sorted(set(ENTITY_COLLECTIONS) & set(ENTITY_LABELS))[0]
    return et, next(p["code"] for p in PERMISSIONS_CATALOG if p["code"] != "*")


def _tiers(perm):
    return [{"label": "Semua", "min_amount": 0, "max_amount": None, "condition_outlet_ids": [],
             "condition_brand_ids": [],
             "steps": [{"label": "Manager", "match_mode": "permission", "any_of_perms": [perm],
                        "any_of_role_ids": [], "any_of_user_ids": [], "deadline_hours": 24}]}]


def test_business_rule_patch_cannot_overwrite_system_fields(monkeypatch):
    """S-21: PATCH workflow persetujuan dulu meneruskan body utuh ke `$set` (created_by/deleted_at/id tertimpa)."""
    db = fresh_db(monkeypatch, "p3u4_rules")
    et, perm = _entity_and_perm()

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            r = await c.post("/api/admin/business-rules", headers=admin, json={
                "rule_type": "approval_workflow", "rule_data": {"entity_type": et, "tiers": _tiers(perm)}})
            assert r.status_code == 200, r.text
            rid = r.json()["data"]["id"]
            bad = await c.patch(f"/api/admin/business-rules/{rid}", headers=admin,
                                json={"created_by": "penyusup", "deleted_at": "2026-01-01"})
            ok = await c.patch(f"/api/admin/business-rules/{rid}", headers=admin, json={"description": "Revisi"})
            got = await c.get(f"/api/admin/business-rules/{rid}", headers=admin)
            dollar = await c.post("/api/admin/business-rules", headers=admin, json={
                "rule_type": "approval_workflow", "rule_data": {"entity_type": et, "$where": "1"}})
        return rid, bad, ok, got, dollar, await db.business_rules.find_one({"id": rid}, {"_id": 0})

    rid, bad, ok, got, dollar, stored = run(go())
    assert bad.status_code == 422, bad.text
    assert ok.status_code == 200 and ok.json()["data"]["description"] == "Revisi"
    assert got.status_code == 200 and got.json()["data"]["id"] == rid
    assert dollar.status_code == 422, dollar.text
    assert stored["created_by"] != "penyusup" and stored["deleted_at"] is None
    assert stored["version"] == 2   # PATCH sah tetap menaikkan versi (approval_service.update_workflow)


def test_business_rule_duplicate_and_seed_accept_missing_body(monkeypatch):
    """Kompatibel: duplicate (`{}` dari RuleListPage / tanpa body) & seed-defaults tanpa body tetap 200."""
    db = fresh_db(monkeypatch, "p3u4_rules_dup")

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            seeded = await c.post("/api/admin/business-rules/seed-defaults", headers=admin, json={"rule_type": "config"})
            seeded_wf = await c.post("/api/admin/business-rules/seed-defaults", headers=admin)
            src = await db.business_rules.find_one({"rule_type": {"$ne": "approval_workflow"}, "deleted_at": None})
            d1 = await c.post(f"/api/admin/business-rules/{src['id']}/duplicate", headers=admin, json={})
            d2 = await c.post(f"/api/admin/business-rules/{src['id']}/duplicate", headers=admin)
            lst = await c.get("/api/admin/business-rules", headers=admin, params={"rule_type": src["rule_type"]})
            missing = await c.patch("/api/admin/business-rules/tidak-ada", headers=admin, json={"active": True})
        return seeded, seeded_wf, d1, d2, lst, missing

    seeded, seeded_wf, d1, d2, lst, missing = run(go())
    assert seeded.status_code == 200 and seeded.json()["data"]["kind"] == "config"
    assert seeded_wf.status_code == 200 and seeded_wf.json()["data"]["kind"] == "approval_workflow"
    assert d1.status_code == 200 and d1.json()["data"]["active"] is False
    assert d2.status_code == 200 and d2.json()["data"]["name"].endswith("(Salinan)")
    assert lst.status_code == 200 and len(lst.json()["data"]) >= 3
    assert missing.status_code == 404


def test_approval_matrix_version_is_read_by_engine(monkeypatch):
    """Kontrak: versi dari builder (produsen) dibaca mesin persetujuan (`approval_service.get_workflow`) & preview."""
    db = fresh_db(monkeypatch, "p3u4_matrix")
    et, perm = _entity_and_perm()

    async def go():
        from services import approval_service
        admin = await make_user(db, ["*"])
        async with client() as c:
            body = {"entity_type": et, "name": "WF uji", "description": "", "tiers": _tiers(perm)}
            v1 = await c.post("/api/admin/approval-matrix/workflows", headers=admin, json=body)
            v2 = await c.post("/api/admin/approval-matrix/workflows", headers=admin, json=body)
            neg = await c.post("/api/admin/approval-matrix/workflows", headers=admin, json={
                **body, "tiers": [{**_tiers(perm)[0], "steps": [{**_tiers(perm)[0]["steps"][0], "deadline_hours": -1}]}]})
            extra = await c.post("/api/admin/approval-matrix/workflows", headers=admin, json={**body, "active": False})
            no_min = await c.post("/api/admin/approval-matrix/workflows", headers=admin, json={
                **body, "tiers": [{k: v for k, v in _tiers(perm)[0].items() if k != "min_amount"}]})
            prev = await c.post("/api/admin/approval-matrix/preview", headers=admin,
                                json={"entity_type": et, "sample": {"amount": 1000, "outlet_id": None}})
            users = await c.get("/api/admin/approval-matrix/users", headers=admin)
            roles = await c.get("/api/admin/approval-matrix/roles", headers=admin)
            deact = await c.delete(f"/api/admin/approval-matrix/workflows/{v2.json()['data']['id']}", headers=admin)
            gone = await c.delete("/api/admin/approval-matrix/workflows/tidak-ada", headers=admin)
        return v1, v2, neg, extra, no_min, prev, users, roles, deact, gone, await approval_service.get_workflow(et)

    v1, v2, neg, extra, no_min, prev, users, roles, deact, gone, active = run(go())
    assert v1.status_code == 200 and v2.status_code == 200, (v1.text, v2.text)
    assert v2.json()["data"]["version"] == v1.json()["data"]["version"] + 1
    assert neg.status_code == 422 and extra.status_code == 422
    assert no_min.status_code == 400 and "min_amount" in no_min.text      # validasi lama tetap (urutan & pesan)
    assert prev.status_code == 200 and prev.json()["data"]["tier"]["label"] == "Semua"
    assert prev.json()["data"]["steps_resolved"][0]["deadline_hours"] == 24
    assert users.json()["data"]["total"] >= 1 and roles.json()["data"]["total"] >= 1
    assert deact.json()["data"] == {"id": v2.json()["data"]["id"], "active": False}
    assert gone.status_code == 404
    assert active is None    # v1 dinonaktifkan oleh v2, v2 dinonaktifkan DELETE


# ───────────────────────────── pengguna & peran ─────────────────────────────

def test_users_and_roles_flow_unchanged(monkeypatch):
    db = fresh_db(monkeypatch, "p3u4_users")

    async def go():
        from core.perms_catalog import PERMISSIONS_CATALOG
        code = next(p["code"] for p in PERMISSIONS_CATALOG if p["code"] != "*")
        admin = await make_user(db, ["*"])
        async with client() as c:
            role = await c.post("/api/admin/roles", headers=admin,
                                json={"code": "area_uji", "name": " Area Uji ", "permissions": [code, code]})
            rid = role.json()["data"]["id"]
            upd = await c.patch(f"/api/admin/roles/{rid}", headers=admin, json={"name": "Area Uji 2"})
            bad_code = await c.post("/api/admin/roles", headers=admin, json={"code": "1x", "name": "x"})
            dup = await c.post(f"/api/admin/roles/{rid}/duplicate", headers=admin, json={"code": "AREA_UJI_B",
                                                                                        "name": "Salinan"})
            u = await c.post("/api/admin/users", headers=admin, json={
                "email": "Staf.Uji@Contoh.com", "full_name": "Staf", "password": "Aa1#" + secrets.token_urlsafe(12),
                "role_ids": [rid], "default_portal": "outlet"})
            uid = u.json()["data"]["id"]
            cleared = await c.patch(f"/api/admin/users/{uid}", headers=admin, json={"default_portal": None})
            eff = await c.get(f"/api/admin/users/{uid}/effective-permissions", headers=admin)
            members = await c.get(f"/api/admin/roles/{rid}/users", headers=admin)
            in_use = await c.delete(f"/api/admin/roles/{rid}", headers=admin)
            hist = await c.get(f"/api/admin/roles/{rid}/history", headers=admin)
            lst = await c.get("/api/admin/users", headers=admin, params={"q": "staf.uji"})
            roles = await c.get("/api/admin/roles", headers=admin)
        return locals()

    o = run(go())
    assert o["role"].status_code == 200 and o["role"].json()["data"]["code"] == "AREA_UJI"
    assert o["role"].json()["data"]["permissions"] == [o["code"]] and o["role"].json()["data"]["name"] == "Area Uji"
    assert o["upd"].status_code == 200, o["upd"].text
    assert o["upd"].json()["data"]["name"] == "Area Uji 2"
    assert o["bad_code"].status_code == 400
    assert o["dup"].status_code == 200 and o["dup"].json()["data"]["permissions"] == [o["code"]]
    assert o["u"].status_code == 200 and o["u"].json()["data"]["email"] == "staf.uji@contoh.com"
    assert "password_hash" not in o["u"].json()["data"]
    assert o["cleared"].json()["data"]["default_portal"] is None
    assert o["eff"].json()["data"]["permissions"] == [{"code": o["code"], "roles": ["Area Uji 2"]}]
    assert [m["id"] for m in o["members"].json()["data"]] == [o["uid"]]
    assert o["in_use"].status_code == 400 and "dipakai" in o["in_use"].text
    assert [h["action"] for h in o["hist"].json()["data"]] == ["update", "create"]
    assert o["lst"].json()["meta"]["total"] == 1
    by_id = {r["id"]: r for r in o["roles"].json()["data"]}
    assert by_id[o["rid"]]["user_count"] == 1 and by_id[o["rid"]]["locked"] is False


# ───────────────────────────── master & menu ─────────────────────────────

def test_master_body_bounds_and_whitelist(monkeypatch):
    """Body master bebas bentuk tetap dibatasi `_FIELDS` (400) + kini bentuknya (kunci `$`, nilai operator → 422)."""
    db = fresh_db(monkeypatch, "p3u4_master")

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            ok = await c.post("/api/master/brands", headers=admin, json={"code": "BR1", "name": "Brand Satu"})
            unknown = await c.post("/api/master/brands", headers=admin, json={"code": "BR2", "name": "x", "foo": 1})
            op = await c.post("/api/master/brands", headers=admin, json={"code": "BR3", "name": {"$gt": ""}})
            dup = await c.post("/api/master/brands", headers=admin, json={"code": "BR1", "name": "Lagi"})
            bid = ok.json()["data"]["id"]
            echo = await c.patch(f"/api/master/brands/{bid}", headers=admin,
                                 json={**ok.json()["data"], "name": "Brand Satu Baru"})
            lst = await c.get("/api/master/brands", headers=admin)
        return ok, unknown, op, dup, echo, lst, await db.brands.count_documents({})

    ok, unknown, op, dup, echo, lst, n = run(go())
    assert ok.status_code == 200
    assert unknown.status_code == 400 and "foo" in unknown.text
    assert op.status_code == 422, op.text
    assert dup.status_code == 409
    assert echo.status_code == 200 and echo.json()["data"]["name"] == "Brand Satu Baru"   # gema form edit tetap boleh
    assert lst.json()["meta"]["total"] == 1 and n == 1


def test_menu_item_patch_rejects_object_and_negative_price(monkeypatch):
    """Dulu `price`/`active` disalin apa adanya ke `$set` (objek, angka negatif, teks bebas tersimpan)."""
    db = fresh_db(monkeypatch, "p3u4_menu")

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            m = await c.post("/api/menu/items", headers=admin, json={"brand_id": "b1", "name": "Es Teh", "price": 8000,
                                                                     "bucket": "beverage"})
            mid = m.json()["data"]["id"]
            obj = await c.patch(f"/api/menu/items/{mid}", headers=admin, json={"price": {"$inc": 1}})
            neg = await c.patch(f"/api/menu/items/{mid}", headers=admin, json={"price": -5})
            ok = await c.patch(f"/api/menu/items/{mid}", headers=admin, json={"price": "9000", "add_aliases": ["Teh Es"]})
            sim = await c.post("/api/menu/recipe/simulate", headers=admin,
                               json={"yield_qty": "1", "price": 9000, "lines": []})
        return m, obj, neg, ok, sim, await db.menu_items.find_one({"id": mid}, {"_id": 0})

    m, obj, neg, ok, sim, stored = run(go())
    assert m.status_code == 200 and m.json()["data"]["bucket"] == "beverage"
    assert obj.status_code == 422 and neg.status_code == 422
    assert ok.status_code == 200 and stored["price"] == 9000
    assert "teh es" in {a["name_norm"] for a in stored["aliases"]}
    assert sim.status_code == 200


# ───────────────────────────── e-menu (Admin › CMS › Menu) ─────────────────────────────

def test_emenu_admin_crud_unchanged(monkeypatch):
    db = fresh_db(monkeypatch, "p3u4_emenu")

    async def go():
        admin = await make_user(db, ["admin.cms.read", "admin.cms.write"])
        base = "/api/admin/cms/menu"
        async with client() as c:
            cat = await c.post(f"{base}/categories", headers=admin, json={"brand_id": "b1", "name": "Minuman"})
            cid = cat.json()["data"]["id"]
            cupd = await c.put(f"{base}/categories/{cid}", headers=admin, json={"sort_order": 3})
            item = await c.post(f"{base}/items", headers=admin, json={"brand_id": "b1", "name": "Kopi Susu",
                                                                     "price": 18000, "category": "Minuman"})
            iid = item.json()["data"]["id"]
            iupd = await c.put(f"{base}/items/{iid}", headers=admin, json={"is_featured": True})
            lst = await c.get(f"{base}/items", headers=admin, params={"brand_id": "b1", "q": "kopi"})
            got = await c.get(f"{base}/items/{iid}", headers=admin)
            dele = await c.delete(f"{base}/items/{iid}", headers=admin)
            gone = await c.get(f"{base}/items/{iid}", headers=admin)
            cats = await c.get(f"{base}/categories", headers=admin, params={"brand_id": "b1"})
            pdf404 = await c.delete(f"{base}/pdfs/tidak-ada", headers=admin)
        return cat, cupd, item, iupd, lst, got, dele, gone, cats, pdf404

    cat, cupd, item, iupd, lst, got, dele, gone, cats, pdf404 = run(go())
    assert cat.status_code == 200 and cat.json()["data"]["sort_order"] == 0
    assert cupd.json()["data"]["sort_order"] == 3 and "updated_at" in cupd.json()["data"]
    assert item.json()["data"]["dietary_tags"] == [] and item.json()["data"]["is_available"] is True
    assert iupd.json()["data"]["is_featured"] is True
    assert lst.json()["meta"] == {"page": 1, "per_page": 50, "total": 1}
    assert got.json()["data"]["name"] == "Kopi Susu" and isinstance(got.json()["data"]["created_at"], str)
    assert dele.json()["data"] == {"deleted": True, "id": item.json()["data"]["id"]}
    assert gone.status_code == 404 and pdf404.status_code == 404
    assert [x["name"] for x in cats.json()["data"]] == ["Minuman"]


# ───────────────────────────── setelan, preferensi, jadwal laporan ─────────────────────────────

def test_whatsapp_test_rejects_non_wa_env_override(monkeypatch):
    """Dulu `ephemeral_creds` boleh menimpa env APA PUN (mis. JWT_SECRET) selama tes kirim WA."""
    db = fresh_db(monkeypatch, "p3u4_wa")
    seen = []

    async def fake_send(*, to, text):
        seen.append({"to": to, "jwt": os.environ.get("JWT_SECRET"), "fonnte": os.environ.get("FONNTE_API_TOKEN")})
        return {"sent": False, "status": "uji"}

    from services import whatsapp_service
    monkeypatch.setattr(whatsapp_service, "send_message", fake_send)
    monkeypatch.delenv("FONNTE_API_TOKEN", raising=False)
    jwt_before = os.environ.get("JWT_SECRET")

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            bad = await c.post("/api/system-settings/test/whatsapp", headers=admin,
                               json={"to": "62811", "ephemeral_creds": {"JWT_SECRET": "uji-dummy"}})
            ok = await c.post("/api/system-settings/test/whatsapp", headers=admin,
                              json={"to": "62811", "ephemeral_provider": "fonnte",
                                    "ephemeral_creds": {"FONNTE_API_TOKEN": "uji-dummy"}})
            no_to = await c.post("/api/system-settings/test/whatsapp", headers=admin)
        return bad, ok, no_to

    bad, ok, no_to = run(go())
    assert bad.status_code == 422, bad.text
    assert ok.status_code == 200 and len(seen) == 1
    assert seen[0]["fonnte"] == "uji-dummy" and seen[0]["jwt"] == jwt_before
    assert os.environ.get("FONNTE_API_TOKEN") is None                # dipulihkan sesudah tes
    assert no_to.status_code == 400 and "to" in no_to.text            # tanpa body = validasi lama


def test_system_setting_value_must_be_scalar(monkeypatch):
    db = fresh_db(monkeypatch, "p3u4_settings")

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            obj = await c.post("/api/system-settings/set", headers=admin, json={"key": "APP_NAME", "value": {"a": 1}})
            ok = await c.post("/api/system-settings/set", headers=admin, json={"key": "APP_NAME", "value": "ERP Uji"})
            num = await c.post("/api/system-settings/set", headers=admin, json={"key": "TAX_PPN_RATE", "value": 12})
            nokey = await c.post("/api/system-settings/set", headers=admin, json={"value": "x"})
        return obj, ok, num, nokey, await db.system_settings.find_one({"key": "TAX_PPN_RATE"}, {"_id": 0})

    obj, ok, num, nokey, stored = run(go())
    assert obj.status_code == 422
    assert ok.status_code == 200 and num.status_code == 200 and stored["value"] == "12"
    assert nokey.status_code == 400


def test_preferences_reject_path_keys(monkeypatch):
    """Kunci preferensi = path `$set preferences.<kunci>`: `a.b` dulu menulis path bersarang, `$x` → galat Mongo."""
    db = fresh_db(monkeypatch, "p3u4_prefs")

    async def go():
        hdr = await make_user(db, [])
        uid = hdr["X-Test-User"]
        async with client() as c:
            dotted = await c.put("/api/preferences/me", headers=hdr, json={"a.b": 1})
            dollar = await c.put("/api/preferences/me", headers=hdr, json={"$x": 1})
            ok = await c.put("/api/preferences/me", headers=hdr, json={"collapsed_widgets": ["w1", None, 2],
                                                                     "work_scope": {"level": "group"}})
            bad_scope = await c.put("/api/preferences/me", headers=hdr, json={"work_scope": {"level": "planet"}})
            preset = await c.post("/api/preferences/dashboard-preset", headers=hdr, json={"portal": "owner"})
        return dotted, dollar, ok, bad_scope, preset, await db.user_preferences.find_one({"user_id": uid}, {"_id": 0})

    dotted, dollar, ok, bad_scope, preset, stored = run(go())
    assert dotted.status_code == 422 and dollar.status_code == 422
    assert ok.status_code == 200
    assert stored["preferences"]["collapsed_widgets"] == ["w1", "2"]        # sanitasi service tetap
    assert stored["preferences"]["work_scope"]["level"] == "group" and "a" not in stored["preferences"]
    assert bad_scope.status_code == 400 and "INVALID_PREFERENCE" in bad_scope.text
    assert preset.status_code == 400 and "MISSING_FIELDS" in preset.text


def test_report_schedule_model(monkeypatch):
    """Form edit menggemakan seluruh dokumen (id, created_by, last_*) → dibuang; jam kirim wajib HH:MM (scheduler
    membandingkan teks — '7:00' dulu tersimpan dan tidak pernah terkirim)."""
    db = fresh_db(monkeypatch, "p3u4_sched")

    async def go():
        from services import report_schedule_service as rs
        admin = await make_user(db, ["*"])
        rtype = sorted(rs.REPORT_TYPE_IDS)[0]
        async with client() as c:
            bad_time = await c.post("/api/report-schedules", headers=admin,
                                    json={"report_type": rtype, "run_time": "7:00", "recipients": ["a@contoh.com"]})
            bad_type = await c.post("/api/report-schedules", headers=admin, json={"report_type": "tidak-ada"})
            ok = await c.post("/api/report-schedules", headers=admin,
                              json={"report_type": rtype, "run_time": "06:30", "recipients": ["a@contoh.com"]})
            doc = ok.json()["data"]
            echo = await c.put(f"/api/report-schedules/{doc['id']}", headers=admin,
                               json={**doc, "created_by": "penyusup", "name": "Digest Pagi"})
            toggle = await c.put(f"/api/report-schedules/{doc['id']}", headers=admin, json={"enabled": False})
        return bad_time, bad_type, ok, echo, toggle, await db.report_schedules.find_one({"id": doc["id"]}, {"_id": 0})

    bad_time, bad_type, ok, echo, toggle, stored = run(go())
    assert bad_time.status_code == 422
    assert bad_type.status_code == 400 and "INVALID_REPORT_TYPE" in bad_type.text
    assert ok.status_code == 200 and ok.json()["data"]["frequency"] == "daily"
    assert echo.status_code == 200 and toggle.status_code == 200
    assert stored["name"] == "Digest Pagi" and stored["enabled"] is False and stored["created_by"] != "penyusup"


# ───────────────────────────── data management ─────────────────────────────

def test_data_management_role_gate_and_preview(monkeypatch):
    """Gerbang peran (kode peran SUPER_ADMIN tanpa izin '*') & contoh dokumen lewat service — perilaku tetap."""
    db = fresh_db(monkeypatch, "p3u4_dm")

    async def go():
        boss = await make_user(db, ["admin.user.read"])
        await db.roles.update_one({"id": f"r-{boss['X-Test-User']}"}, {"$set": {"code": "SUPER_ADMIN"}})
        other = await make_user(db, ["admin.user.read"])
        async with client() as c:
            prev = await c.get("/api/admin/data/preview/users", headers=boss, params={"limit": 1})
            cols = await c.get("/api/admin/data/collections", headers=boss)
            denied = await c.get("/api/admin/data/preview/users", headers=other)
        return prev, cols, denied

    prev, cols, denied = run(go())
    assert prev.status_code == 200 and prev.json()["data"]["total"] == 2 and prev.json()["data"]["preview_count"] == 1
    assert "_id" not in prev.json()["data"]["records"][0]
    users_row = next(r for r in cols.json()["data"]["all_collections"] if r["name"] == "users")
    assert users_row["count"] == 2
    assert denied.status_code == 403
