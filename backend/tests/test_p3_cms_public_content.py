"""P3 / U3 (audit data 2026-12-12: G8 De3, G9 L-39/R1-16, G6 L-24/R1-03) — router CMS & konten publik lewat
`services/cms/`. Tanpa jaringan: aplikasi asli in-process di atas mongomock.

Data dibuat lewat produsen asli (endpoint admin CMS), lalu konsumen (endpoint publik, job terjadwal) diperiksa.
Tes yang menyebut "dulu ..." GAGAL di kode lama:
- endpoint publik hanya menampilkan konten TERBIT: `?status=draft` dulu membocorkan draft;
- `$or` filter brand menimpa `$or` filter jadwal: detail brand dulu mengembalikan brand terbit PERTAMA apa pun id-nya,
  daftar outlet per brand dulu menampilkan outlet yang jadwal terbitnya belum tiba;
- body dict mentah (G9): `ids`/`slug` berisi operator Mongo dulu ikut ke filter (aksi massal mengenai item acak);
- `?db=...` di E-Menu publik dulu 500;
- respons publik dulu menyajikan dokumen utuh: email admin (`submitted_by`/`reviewed_by`/`published_by`/`created_by`),
  `review_comment`, `workflow_status`, `erp_outlet_id`, `created_by`/`updated_by` E-Menu & lowongan.
"""
from datetime import datetime, timedelta, timezone

import pytest

from tests.inprocess_api import app, client, fresh_db, make_user, run

BRAND = {"tagline": "t", "short_desc": "s", "story": "x", "hero_image": "/h.jpg", "card_image": "/c.jpg",
         "established": "2020"}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    return fresh_db(monkeypatch, "p3cms"), app()


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).isoformat()


async def _brand(c, hdr, code, **kw):
    r = await c.post("/api/admin/cms/brands", headers=hdr, json={"code": code, "name": code.title(), **BRAND, **kw})
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def test_public_endpoints_serve_published_content_only(env):
    """Dulu `?status=draft` diteruskan ke filter publik → draft brand/news/menu/outlet terbaca tanpa login."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            pub = await _brand(c, hdr, "kopi")
            draft = await _brand(c, hdr, "rahasia", status="draft")
            r = await c.post("/api/admin/cms/news", headers=hdr, json={
                "title": "Draf", "excerpt": "e", "date": "2026-12-01", "category": "x", "image": "/i.jpg",
                "status": "draft"})
            assert r.status_code == 200
            r = await c.post("/api/admin/cms/menu", headers=hdr, json={
                "brand_id": pub, "code": "m1", "category": "Kopi", "name": "Menu draf", "description": "d",
                "price": 1000, "status": "draft"})
            assert r.status_code == 200
            r = await c.post("/api/admin/cms/outlets", headers=hdr, json={
                "brand_id": pub, "code": "o-draf", "name": "Outlet draf", "address": "Jl", "area": "A",
                "phone": "1", "email": "e@x.id", "lat": 0, "lng": 0, "status": "draft"})
            assert r.status_code == 200
            out = {}
            for path in ("/api/public/brands", "/api/public/news", "/api/public/menu", "/api/public/outlets"):
                r = await c.get(path, params={"status": "draft"})
                out[path] = (r.status_code, [x.get("name") or x.get("title") for x in r.json()["data"]])
            out["detail"] = (await c.get(f"/api/public/brands/{draft}")).status_code
            out["published"] = [b["id"] for b in (await c.get("/api/public/brands")).json()["data"]]
            return pub, out

    pub, out = run(go())
    assert out["/api/public/brands"] == (200, [])
    assert out["/api/public/news"] == (200, [])
    assert out["/api/public/menu"] == (200, [])
    assert out["/api/public/outlets"] == (200, [])          # tanpa outlet CMS terbit & tanpa outlet ERP → kosong
    assert out["detail"] == 404
    assert out["published"] == [pub]


def test_public_brand_detail_returns_requested_brand(env):
    """Dulu `{"$or": id/kode, **_schedule_filter()}` — `$or` jadwal menimpa `$or` id/kode → detail brand mana pun
    mengembalikan brand terbit pertama (halaman BrandDetail menampilkan brand yang salah)."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            await _brand(c, hdr, "alfa")
            beta = await _brand(c, hdr, "beta")
            by_id = (await c.get(f"/api/public/brands/{beta}")).json()["data"]["code"]
            by_code = (await c.get("/api/public/brands/beta")).json()["data"]["code"]
            missing = (await c.get("/api/public/brands/tidak-ada")).status_code
            return by_id, by_code, missing

    assert run(go()) == ("beta", "beta", 404)


def test_public_outlets_by_brand_respect_publish_schedule(env):
    """Dulu `query["$or"] = brand` menimpa `$or` jadwal → outlet yang `publish_at`-nya besok sudah tampil saat daftar
    outlet difilter per brand (halaman detail brand)."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            b = await _brand(c, hdr, "kopi")
            ids = {}
            for code, publish_at in (("now", None), ("later", _iso(timedelta(days=1)))):
                r = await c.post("/api/admin/cms/outlets", headers=hdr, json={
                    "brand_id": b, "code": code, "name": code, "address": "Jl", "area": "A", "phone": "1",
                    "email": "e@x.id", "lat": 0, "lng": 0})
                ids[code] = r.json()["data"]["id"]
                if publish_at:
                    r = await c.put(f"/api/admin/cms/outlets/{ids[code]}", headers=hdr, json={"publish_at": publish_at})
                    assert r.status_code == 200, r.text
            all_ = [o["code"] for o in (await c.get("/api/public/outlets")).json()["data"]]
            by_id = [o["code"] for o in (await c.get("/api/public/outlets", params={"brand_id": b})).json()["data"]]
            return all_, by_id

    all_, by_id = run(go())
    assert all_ == ["now"] and by_id == ["now"]


def test_bulk_action_rejects_operator_ids_and_keeps_contract(env):
    """G9: dulu `ids: [{"$ne": null}]` diteruskan ke `update_one({"id": ...})` → item ACAK ditarik/dihapus dan
    respons 200. Sekarang 422 tanpa efek; kontrak lama (validasi & hasil per id) tetap."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            b = await _brand(c, hdr, "kopi")
            res = {}
            r = await c.post("/api/admin/cms/brand/bulk-action", headers=hdr,
                             json={"action": "unpublish", "ids": [{"$ne": None}]})
            res["operator"] = r.status_code
            res["status_after_operator"] = (await db.public_brands.find_one({"id": b}))["status"]
            for body in ({}, {"action": "archive", "ids": [b]}):
                r = await c.post("/api/admin/cms/brand/bulk-action", headers=hdr, json=body)
                res[str(body)] = (r.status_code, r.json()["errors"][0]["message"])
            r = await c.post("/api/admin/cms/bogus/bulk-action", headers=hdr, json={"action": "publish", "ids": [b]})
            res["bogus"] = r.status_code
            r = await c.post("/api/admin/cms/brand/bulk-action", headers=hdr,
                             json={"action": "unpublish", "ids": [b, "tidak-ada"], "extra": 1})
            res["ok"] = r.json()["data"]
            res["status_after"] = (await db.public_brands.find_one({"id": b}))["status"]
            return b, res

    b, res = run(go())
    assert res["operator"] == 422 and res["status_after_operator"] == "published"
    assert res["{}"] == (400, "action and ids required")
    assert res[str({"action": "archive", "ids": [b]})] == (400, "action must be publish/unpublish/delete")
    assert res["bogus"] == 400
    assert res["ok"] == {"success": [b], "failed": [{"id": "tidak-ada", "error": "Item tidak ditemukan"}]}
    assert res["status_after"] == "draft"


def test_page_builder_body_model(env):
    """G9 Page Builder: field halaman ketat + `blocks` = dict terbatas. Simpan ulang seluruh dokumen (toggle status
    di PageBuilderAdmin) tetap lolos — field asing diabaikan; operator di `slug` / properti `$` di blok → 422."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            res = {}
            blocks = [{"id": "b1", "type": "hero", "title": "Hai", "overlay_opacity": 60},
                      {"id": "b2", "type": "gallery", "images": [{"url": "/a.jpg", "caption": "a"}], "columns": 3}]
            r = await c.post("/api/admin/cms/pages", headers=hdr, json={"title": "Tentang", "slug": "tentang",
                                                                        "blocks": blocks, "seo_slug": "diabaikan"})
            assert r.status_code == 200, r.text
            page = r.json()["data"]
            res["defaults"] = {k: page[k] for k in ("status", "description", "seo_title", "publish_at")}
            res["no_seo_slug"] = "seo_slug" not in page
            r = await c.put(f"/api/admin/cms/pages/{page['id']}", headers=hdr, json={**page, "status": "published"})
            res["toggle"] = (r.status_code, r.json()["data"]["status"], r.json()["data"]["blocks"] == blocks)
            res["public"] = (await c.get("/api/public/pages/tentang")).status_code
            for name, body in (("slug_op", {"title": "X", "slug": {"$ne": None}}),
                               ("block_dollar", {"title": "X", "slug": "x", "blocks": [{"type": "hero", "$set": 1}]}),
                               ("block_no_type", {"title": "X", "slug": "x", "blocks": [{"title": "tanpa type"}]}),
                               ("title_obj", {"title": {"a": 1}, "slug": "x"})):
                res[name] = (await c.post("/api/admin/cms/pages", headers=hdr, json=body)).status_code
            r = await c.post("/api/admin/cms/pages", headers=hdr, json={"title": "", "slug": ""})
            res["required"] = (r.status_code, r.json()["errors"][0]["message"])
            r = await c.put(f"/api/admin/cms/pages/{page['id']}", headers=hdr, json={"publish_at": "besok"})
            res["bad_date"] = (r.status_code, r.json()["errors"][0]["message"])
            res["count"] = await db.custom_pages.count_documents({})
            return res

    res = run(go())
    assert res["defaults"] == {"status": "draft", "description": "", "seo_title": "", "publish_at": None}
    assert res["no_seo_slug"] and res["toggle"] == (200, "published", True) and res["public"] == 200
    assert res["slug_op"] == res["block_dollar"] == res["block_no_type"] == res["title_obj"] == 422
    assert res["required"] == (400, "title and slug required")
    assert res["bad_date"] == (400, "Format tanggal tidak valid: 'besok'")
    assert res["count"] == 1


def test_review_decision_and_media_bodies(env):
    """G9 approve/reject (`{comment}` opsional, tanpa body tetap boleh) dan metadata media (hanya judul/alt/tag)."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"], email="admin@contoh.test")
        async with client(application) as c:
            b1 = await _brand(c, hdr, "satu")
            b2 = await _brand(c, hdr, "dua")
            for b in (b1, b2):
                assert (await c.post(f"/api/admin/cms/brand/{b}/submit-for-review", headers=hdr)).status_code == 200
            r1 = await c.post(f"/api/admin/cms/brand/{b1}/approve", headers=hdr)                 # tanpa body
            r2 = await c.post(f"/api/admin/cms/brand/{b2}/reject", headers=hdr, json={"comment": {"$ne": 1}})
            r3 = await c.post(f"/api/admin/cms/brand/{b2}/reject", headers=hdr, json={"comment": "Foto buram"})
            hist = (await c.get(f"/api/admin/cms/brand/{b1}/workflow-history", headers=hdr)).json()["data"]
            docs = {b: await db.public_brands.find_one({"id": b}) for b in (b1, b2)}
            from PIL import Image
            import io
            buf = io.BytesIO()
            Image.new("RGB", (4, 4), (1, 2, 3)).save(buf, "PNG")
            r = await c.post("/api/admin/cms/media", headers=hdr, files={"file": ("foto.png", buf.getvalue(), "image/png")})
            mid = r.json()["data"]["id"]
            m1 = await c.put(f"/api/admin/cms/media/{mid}", headers=hdr,
                             json={"title": "Judul", "tags": ["promo"], "url": "https://jahat.example/x.png"})
            m2 = await c.put(f"/api/admin/cms/media/{mid}", headers=hdr, json={"title": {"$gt": ""}})
            media = await db.media_library.find_one({"id": mid})
            return r1, r2, r3, hist, docs, m1, m2, media

    r1, r2, r3, hist, docs, m1, m2, media = run(go())
    assert r1.status_code == 200 and r1.json()["data"]["workflow_status"] == "published"
    assert r2.status_code == 422 and r3.status_code == 200
    b1, b2 = list(docs.values())
    assert b1["review_comment"] == "Approved" and b1["status"] == "published"
    assert hist[0]["to_status"] == "published" and hist[0]["comment"] == "Approved"
    assert b2["workflow_status"] == "rejected" and b2["review_comment"] == "Foto buram"
    assert m1.status_code == 200 and m2.status_code == 422
    assert media["title"] == "Judul" and media["tags"] == ["promo"] and media["url"].startswith("/api/files/")


def test_scheduled_publish_job_via_cms_service(env):
    """G6: job `cms_schedule_publish` menerbitkan/menarik lewat pemilik koleksi (`services/cms/schedule.py`).
    Produsen: endpoint admin (draft ber-publish_at lewat / konten ber-unpublish_at lewat) → job → endpoint publik."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            soon = await _brand(c, hdr, "segera", status="draft")
            gone = await _brand(c, hdr, "lama")
            await db.public_brands.update_one({"id": soon}, {"$set": {"publish_at": datetime.now(timezone.utc)
                                                                      - timedelta(minutes=1)}})
            r = await c.put(f"/api/admin/cms/brands/{gone}", headers=hdr,
                            json={"unpublish_at": _iso(timedelta(minutes=-1))})
            assert r.status_code == 200, r.text
            before = sorted(b["code"] for b in (await c.get("/api/public/brands")).json()["data"])
            r = await c.post("/api/admin/cms/schedule/trigger", headers=hdr)
            out = r.json()["data"]
            after = sorted(b["code"] for b in (await c.get("/api/public/brands")).json()["data"])
            statuses = {b["code"]: b["status"] for b in (await c.get("/api/admin/cms/brands", headers=hdr)).json()["data"]}
            return before, out, after, statuses

    before, out, after, statuses = run(go())
    assert before == []        # draft belum terbit; "lama" sudah lewat jadwal tarik
    assert out["public_brands"] == {"published": 1, "unpublished": 1}
    assert set(out) == {"public_brands", "public_news", "public_menu_items", "public_outlets", "custom_pages"}
    assert after == ["segera"] and statuses == {"segera": "published", "lama": "draft"}


def test_public_emenu_ignores_db_query_param(env):
    """Dulu parameter `db=None` (tanpa anotasi) dibaca FastAPI sebagai query string → `?db=x` = 500."""
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"])
        async with client(application) as c:
            b = await _brand(c, hdr, "kopi")
            for name, available in (("Espresso", True), ("Habis", False)):     # produsen: admin E-Menu
                r = await c.post("/api/admin/cms/menu/items", headers=hdr, json={
                    "brand_id": b, "name": name, "price": 25000, "category": "Kopi", "is_available": available})
                assert r.status_code == 200, r.text
            out = []
            for path in ("items", "categories", "pdf"):
                r = await c.get(f"/api/public/menu/brands/kopi/{path}", params={"db": "x"})
                out.append(r.status_code)
            items = (await c.get("/api/public/menu/brands/KOPI/items")).json()["data"]
            return out, [i["name"] for i in items]

    assert run(go()) == ([200, 200, 200], ["Espresso"])


ADMIN_EMAIL = "penyunting.cms@contoh.test"
REVIEW_NOTE = "Catatan internal peninjau"


def _keys(data) -> set:
    """Semua kunci tingkat atas di respons publik (objek tunggal atau daftar objek)."""
    rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    return {k for row in rows for k in row}


def test_public_responses_hide_internal_workflow_fields(env):
    """Dulu projection publik `{"_id": 0}` → email admin peninjau/pembuat, komentar review, `workflow_status`,
    `erp_outlet_id` dan `created_by`/`updated_by` E-Menu & lowongan ikut tersaji tanpa login."""
    from services.cms.public_fields import INTERNAL_FIELDS
    db, application = env

    async def go():
        hdr = await make_user(db, ["*"], uid="u-cms-admin", email=ADMIN_EMAIL)
        async with client(application) as c:
            async def approve(ct, item_id):
                r = await c.post(f"/api/admin/cms/{ct}/{item_id}/submit-for-review", headers=hdr)
                assert r.status_code == 200, r.text
                r = await c.post(f"/api/admin/cms/{ct}/{item_id}/approve", headers=hdr, json={"comment": REVIEW_NOTE})
                assert r.status_code == 200, r.text

            brand = await _brand(c, hdr, "kopi", status="draft")
            await approve("brand", brand)
            r = await c.post("/api/admin/cms/news", headers=hdr, json={
                "title": "Buka", "excerpt": "e", "date": "2026-12-01", "category": "x", "image": "/i.jpg",
                "status": "draft"})
            news = r.json()["data"]["id"]
            await approve("news", news)
            r = await c.post("/api/admin/cms/menu", headers=hdr, json={
                "brand_id": brand, "code": "m1", "category": "Kopi", "name": "Latte", "description": "d",
                "price": 1000, "status": "draft"})
            await approve("menu", r.json()["data"]["id"])
            b = await c.post("/api/master/brands", headers=hdr, json={"code": "KOP", "name": "Kopi"})
            o = await c.post("/api/master/outlets", headers=hdr, json={
                "code": "KOP-1", "name": "Kopi Satu", "brand_id": b.json()["data"]["id"]})
            erp_outlet = o.json()["data"]["id"]
            r = await c.post("/api/admin/cms/outlets", headers=hdr, json={
                "brand_id": brand, "code": "o1", "name": "Outlet", "address": "Jl", "area": "A", "phone": "1",
                "email": "outlet@kopi.test", "lat": 0, "lng": 0, "status": "draft", "erp_outlet_id": erp_outlet})
            outlet = r.json()["data"]["id"]
            r = await c.put(f"/api/admin/cms/outlets/{outlet}", headers=hdr, json={"erp_outlet_id": erp_outlet})
            assert r.status_code == 200, r.text
            await approve("outlet", outlet)
            r = await c.post("/api/admin/cms/pages", headers=hdr, json={
                "title": "Tentang", "slug": "tentang", "status": "published", "blocks": [{"type": "hero"}]})
            assert r.status_code == 200, r.text
            r = await c.post("/api/admin/cms/menu/categories", headers=hdr, json={"brand_id": brand, "name": "Kopi"})
            r = await c.put(f"/api/admin/cms/menu/categories/{r.json()['data']['id']}", headers=hdr,
                            json={"sort_order": 1})
            r = await c.post("/api/admin/cms/menu/items", headers=hdr, json={
                "brand_id": brand, "name": "Espresso", "price": 25000, "category": "Kopi"})
            r = await c.put(f"/api/admin/cms/menu/items/{r.json()['data']['id']}", headers=hdr,
                            json={"sort_order": 2})
            assert r.status_code == 200, r.text
            r = await c.post("/api/admin/cms/jobs", headers=hdr, json={
                "title": "Barista", "department": "Ops", "location": "Bandung", "description": "d"})
            job = r.json()["data"]["id"]
            r = await c.put(f"/api/admin/cms/jobs/{job}", headers=hdr, json={"title": "Barista Senior"})
            assert r.status_code == 200, r.text

            seen, counts = {}, {}
            for path in ("/api/public/brands", f"/api/public/brands/{brand}", "/api/public/brands/kopi",
                         "/api/public/outlets", f"/api/public/outlets?brand_id={brand}", "/api/public/news",
                         f"/api/public/news/{news}", "/api/public/menu", "/api/public/pages",
                         "/api/public/pages/tentang", "/api/public/menu/brands/kopi/items",
                         "/api/public/menu/brands/kopi/categories", "/api/public/jobs"):
                r = await c.get(path)
                assert r.status_code == 200, (path, r.text)
                data = r.json()["data"]
                counts[path] = len(data) if isinstance(data, list) else 1
                seen[path] = (ADMIN_EMAIL in r.text, REVIEW_NOTE in r.text, "u-cms-admin" in r.text,
                              erp_outlet in r.text, sorted(_keys(data) & INTERNAL_FIELDS))
            admin_brand = next(x for x in (await c.get("/api/admin/cms/brands", headers=hdr)).json()["data"]
                               if x["id"] == brand)
            admin_page = (await c.get("/api/admin/cms/pages", headers=hdr)).json()["data"]["items"][0]
            return seen, counts, admin_brand, admin_page

    seen, counts, admin_brand, admin_page = run(go())
    assert all(n >= 1 for n in counts.values()), counts      # konten benar-benar tersaji (bukan lulus karena kosong)
    assert {p: v for p, v in seen.items() if v != (False, False, False, False, [])} == {}
    # admin CMS tetap melihat jejak alur kerja
    assert (admin_brand["submitted_by"], admin_brand["reviewed_by"], admin_brand["published_by"],
            admin_brand["review_comment"]) == (ADMIN_EMAIL, ADMIN_EMAIL, ADMIN_EMAIL, REVIEW_NOTE)
    assert admin_page["created_by"] == ADMIN_EMAIL


def test_public_allowlist_covers_admin_write_models():
    """Setiap field yang bisa ditulis admin CMS/E-Menu ada di allowlist publik ATAU sengaja internal — field baru di
    model tulis tanpa keputusan di `services/cms/public_fields.py` membuat tes ini gagal (tidak diam-diam hilang)."""
    from models import menu, public_content
    from models.cms_in import CmsPageIn
    from services.cms.public_fields import INTERNAL_FIELDS, PUBLIC_FIELDS

    models = {
        "public_brands": (public_content.CreateBrandRequest, public_content.UpdateBrandRequest),
        "public_outlets": (public_content.CreateOutletRequest, public_content.UpdateOutletRequest),
        "public_news": (public_content.CreateNewsRequest, public_content.UpdateNewsRequest),
        "public_menu_items": (public_content.CreateMenuItemRequest, public_content.UpdateMenuItemRequest),
        "custom_pages": (CmsPageIn,),
        "brand_menu_items": (menu.CreateMenuItemRequest, menu.UpdateMenuItemRequest),
        "brand_menu_categories": (menu.CreateMenuCategoryRequest, menu.UpdateMenuCategoryRequest),
        "brand_menu_pdfs": (menu.UploadMenuPDFRequest, menu.UpdateMenuPDFRequest),
    }
    missing = {coll: sorted(f for m in ms for f in m.model_fields
                            if f not in PUBLIC_FIELDS[coll] and f not in INTERNAL_FIELDS)
               for coll, ms in models.items()}
    assert {k: v for k, v in missing.items() if v} == {}
    assert not INTERNAL_FIELDS & {f for fields in PUBLIC_FIELDS.values() for f in fields}
