"""P0-1 (audit data 2026-12-12): berkas privat hanya lewat API ber-login + cek akses; `/uploads` hanya aset publik yang
tipenya diverifikasi dari isi berkas dan disajikan aman. Temuan: S-01 / E-01 / R3-05 (lampiran privat, lampiran terhapus
& ekspor AI tersaji anonim lewat mount statis `/uploads`), S-05 / R3-03 (unggahan "gambar" `.html`/`.svg` tersaji
`text/html` same-origin → stored XSS). Tanpa jaringan: aplikasi asli in-process di atas mongomock, storage lokal di tmp.
"""
import io

import pytest

from tests.inprocess_api import app, client, fresh_db, make_user, run

PDF = b"%PDF-1.4\n% rekening koran uji\n%%EOF\n"
HTML = b"<!doctype html><title>x</title><script>document.title='XSS:'+document.domain</script>"
SVG = b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>"


def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _jpeg() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (30, 200, 30)).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture()
def env(monkeypatch, tmp_path):
    db = fresh_db(monkeypatch, "filesec")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    application = app()
    # Produksi: UPLOAD_DIR yang sama dipakai penyimpanan DAN (dulu) mount statis `/uploads`. Bila mount lama masih ada,
    # arahkan ke root uji supaya tes ini membuktikan kebocoran di kode lama (no-op setelah perbaikan: mount tidak ada).
    for r in application.routes:
        if getattr(r, "path", None) == "/uploads" and hasattr(getattr(r, "app", None), "all_directories"):
            monkeypatch.setattr(r.app, "directory", str(tmp_path))
            monkeypatch.setattr(r.app, "all_directories", [str(tmp_path)])
    return db, application


def test_private_attachment_never_served_statically_and_deleted_is_gone(env):
    """S-01 / E-01 / R3-05: anonim tidak bisa mengunduh lampiran privat, juga setelah dihapus, maupun ekspor AI."""
    db, application = env

    async def go():
        cfs = await make_user(db, ["outlet.petty_cash.read"], outlet_ids=["o-cfs"])
        rst = await make_user(db, ["outlet.petty_cash.read", "finance.journal_entry.read"], outlet_ids=["o-rst"])
        out = {}
        async with client(application) as c:
            r = await c.post("/api/uploads", headers=cfs, data={"category": "bank_statement"},
                             files={"file": ("rekening.pdf", PDF, "application/pdf")})
            assert r.status_code == 200, r.text
            att = r.json()["data"]
            out["upload_has_storage_path"] = "storage_path" in att
            sp = (await db.attachments.find_one({"id": att["id"]}))["storage_path"]
            assert sp.startswith("aurora-erpfnb/private/")

            out["anon_static"] = (await c.get(f"/uploads/{sp}")).status_code
            out["anon_api"] = (await c.get(f"/api/uploads/{att['id']}")).status_code
            out["anon_public_api"] = (await c.get(f"/api/files/{sp}")).status_code
            lst = (await c.get("/api/uploads/list", headers=rst, params={"per_page": 200})).json()["data"]
            out["other_store_sees_it"] = any(x["id"] == att["id"] for x in lst)
            out["list_has_storage_path"] = any("storage_path" in x for x in lst)
            out["other_store_get"] = (await c.get(f"/api/uploads/{att['id']}", headers=rst)).status_code
            mine = (await c.get("/api/uploads/list", headers=cfs)).json()["data"]
            out["owner_list"] = [x["id"] for x in mine]
            out["owner_list_has_storage_path"] = any("storage_path" in x for x in mine)
            meta = (await c.get(f"/api/uploads/{att['id']}/meta", headers=cfs)).json()["data"]
            out["meta_has_storage_path"] = "storage_path" in meta
            own = await c.get(f"/api/uploads/{att['id']}", headers=cfs)
            out["owner_get"] = (own.status_code, own.content == PDF, own.headers.get("x-content-type-options"))

            out["delete"] = (await c.delete(f"/api/uploads/{att['id']}", headers=cfs)).status_code
            out["anon_static_after_delete"] = (await c.get(f"/uploads/{sp}")).status_code
            out["owner_get_after_delete"] = (await c.get(f"/api/uploads/{att['id']}", headers=cfs)).status_code

            from services.ai.agent.executor import save_file
            f = await save_file(b"nama,gaji\nA,10000000\n", filename="gaji.csv", content_type="text/csv",
                                user={"id": cfs["X-Test-User"]}, source="uji")
            ap = (await db.ai_files.find_one({"id": f["file_id"]}))["storage_path"]
            out["anon_ai_file"] = (await c.get(f"/uploads/{ap}")).status_code
            trav = {}
            for p in ("/uploads/../server.py", "/uploads/%2e%2e/server.py", "/uploads/..%2fserver.py",
                      "/uploads/aurora-erpfnb/../../server.py", "/uploads/", "/uploads/aurora-erpfnb/private/",
                      "/uploads/aurora-erpfnb/public/../private/" + sp.split("/private/", 1)[1]):
                trav[p] = (await c.get(p)).status_code
        return out, trav

    out, trav = run(go())
    assert out["anon_static"] == 404, out              # kode lama: 200 (isi PDF privat)
    assert out["anon_api"] == 401 and out["anon_public_api"] == 404
    assert out["other_store_sees_it"] is False and out["other_store_get"] == 403
    assert not (out["upload_has_storage_path"] or out["list_has_storage_path"] or out["owner_list_has_storage_path"]
                or out["meta_has_storage_path"]), out
    assert out["owner_get"] == (200, True, "nosniff")
    assert out["delete"] == 200 and out["anon_static_after_delete"] == 404 and out["owner_get_after_delete"] == 404
    assert out["anon_ai_file"] == 404                  # kode lama: 200 (CSV gaji)
    assert all(code in (400, 404) for code in trav.values()), trav


def test_personal_ai_chat_attachment_not_readable_by_other_ai_users(env):
    """S-01: lampiran chat Asisten AI (source_type ai_session) hanya untuk pengunggahnya — kode lama: siapa pun yang
    punya izin `ai.*` lolos heuristik domain dan bisa membaca/menautkan lampiran percakapan orang lain."""
    db, application = env

    async def go():
        a = await make_user(db, ["ai.agent.use"])
        b = await make_user(db, ["ai.agent.use"])
        async with client(application) as c:
            r = await c.post("/api/uploads", headers=a, data={"source_type": "ai_session"},
                             files={"file": ("rekening.pdf", PDF, "application/pdf")})
            att = r.json()["data"]
            other = (await c.get(f"/api/uploads/{att['id']}", headers=b)).status_code
            other_meta = (await c.get(f"/api/uploads/{att['id']}/meta", headers=b)).status_code
            own = (await c.get(f"/api/uploads/{att['id']}", headers=a)).status_code
        return other, other_meta, own

    assert run(go()) == (403, 403, 200)


def test_ai_file_download_respects_soft_delete(env):
    """R3-05: berkas ekspor AI yang sudah dihapus dari pustaka tidak bisa diunduh lagi."""
    db, application = env

    async def go():
        u = await make_user(db, ["ai.agent.use"])
        from services.ai.agent.executor import save_file
        f = await save_file(b"a,b\n1,2\n", filename="lap.csv", content_type="text/csv", user={"id": u["X-Test-User"]},
                            source="uji")
        async with client(application) as c:
            ok = (await c.get(f"/api/ai/agent/files/{f['file_id']}", headers=u)).status_code
            d = (await c.delete(f"/api/ai/agent/files/{f['file_id']}", headers=u)).status_code
            gone = (await c.get(f"/api/ai/agent/files/{f['file_id']}", headers=u)).status_code
        return ok, d, gone

    assert run(go()) == (200, 200, 404)


UPLOAD_ENDPOINTS = [
    ("/api/admin/cms/menu/upload-image", "file", False),
    ("/api/admin/loyalty/rewards/upload-image", "file", False),
    ("/api/admin/cms/media", "file", False),
    ("/api/admin/cms/media/bulk", "files", True),
    ("/api/admin/cms/upload-image", "file", False),
]


@pytest.mark.parametrize("path,field,bulk", UPLOAD_ENDPOINTS)
def test_public_image_upload_type_comes_from_content(env, path, field, bulk):
    """S-05 / R3-03: kelima endpoint unggah publik menolak HTML/SVG (apa pun nama & Content-Type klien), ekstensi
    diturunkan dari MIME hasil deteksi isi, dan berkas tersaji dengan tipe gambar + nosniff."""
    db, application = env

    async def go():
        cms = await make_user(db, ["admin", "cms", "admin.cms.write", "admin.loyalty.manage_rewards"])
        res = {}
        async with client(application) as c:
            for name, body, ct in (("menu.html", HTML, "image/png"), ("logo.svg", SVG, "image/png"),
                                   ("logo.svg", SVG, "image/svg+xml"), ("x.png", b"\x89PNG\r\n\x1a\n" + HTML, "image/png")):
                r = await c.post(path, headers=cms, files={field: (name, body, ct)})
                if bulk and r.status_code == 200:
                    item = r.json()["data"]["results"][0] if "results" in (r.json()["data"] or {}) else r.json()["data"][0]
                    res[(name, ct, len(body))] = "error" if item.get("error") else item.get("url")
                else:
                    res[(name, ct, len(body))] = r.status_code
            png = _png()
            r = await c.post(path, headers=cms, files={field: ("foto.html", png, "image/png")})
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            url = (data["results"][0] if bulk and "results" in data else (data[0] if bulk else data))["url"]
            jpg = await c.post(path, headers=cms, files={field: ("foto.png", _jpeg(), "image/png")})
            jd = jpg.json()["data"]
            jurl = (jd["results"][0] if bulk and "results" in jd else (jd[0] if bulk else jd))["url"]
            served = await c.get(url)
            legacy = await c.get("/uploads/" + url.replace("/api/files/", "", 1))
        return res, url, jurl, served, legacy, png

    res, url, jurl, served, legacy, png = run(go())
    assert all(v in (400, 422, "error") for v in res.values()), res          # kode lama: 200 + berkas .html/.svg
    assert url.startswith("/api/files/aurora-erpfnb/public/") and url.endswith(".png"), url
    assert jurl.endswith(".jpg"), jurl                                         # MIME dari isi, bukan klaim klien
    assert served.status_code == 200 and served.content == png
    assert served.headers["content-type"] == "image/png"
    assert served.headers.get("x-content-type-options") == "nosniff"
    assert "sandbox" in served.headers.get("content-security-policy", "")
    assert legacy.status_code == 200 and legacy.headers["content-type"] == "image/png"


def test_legacy_unsafe_public_file_is_served_as_download(env):
    """S-05: berkas publik lama yang isinya bukan gambar (diunggah sebelum perbaikan) tidak pernah tersaji sebagai
    text/html/svg — diunduh sebagai octet-stream (Content-Disposition: attachment) dengan CSP sandbox."""
    db, application = env

    async def go():
        from core.object_storage import PUBLIC_PREFIX, put_object
        out = {}
        for ext, body in ((".html", HTML), (".svg", SVG)):
            path = f"{PUBLIC_PREFIX}cms/lama{ext}"
            await put_object(path, body, "image/png")               # bentuk yang ditulis store_public versi lama
            await db.files.insert_one({"id": f"f{ext}", "storage_path": path, "original_filename": f"x{ext}",
                                       "content_type": "image/png", "size": len(body), "is_deleted": False})
            async with client(application) as c:
                for url in (f"/api/files/{path}", f"/uploads/{path}"):
                    r = await c.get(url)
                    out[url] = (r.status_code, r.headers.get("content-type"), r.headers.get("content-disposition", ""),
                                r.headers.get("content-security-policy", ""), r.headers.get("x-content-type-options"))
        return out

    for url, (code, ct, disp, csp, nosniff) in run(go()).items():
        assert code == 200, url
        assert ct == "application/octet-stream" and disp.startswith("attachment"), (url, ct, disp)
        assert "sandbox" in csp and nosniff == "nosniff", (url, csp)


def test_public_files_requires_active_record_and_public_prefix(env):
    """S-01: `/api/files` & `/uploads` hanya menyajikan prefix publik yang punya catatan `files` aktif."""
    db, application = env

    async def go():
        from core.object_storage import store_public
        png = _png()
        url = await store_public(png, folder="cms", ext=".png", content_type="image/png")
        path = url.replace("/api/files/", "", 1)
        async with client(application) as c:
            a = (await c.get(url)).status_code
            await db.files.update_one({"storage_path": path}, {"$set": {"is_deleted": True}})
            b = (await c.get(url)).status_code
            d = (await c.get(f"/uploads/{path}")).status_code
        return a, b, d

    assert run(go()) == (200, 404, 404)


def test_store_public_refuses_unsafe_extension(env):
    """S-05: penyimpanan publik menolak ekstensi/tipe yang bisa dieksekusi peramban (pertahanan berlapis)."""
    async def go():
        from core.object_storage import store_public
        for ext, ct in ((".html", "image/png"), (".svg", "image/svg+xml"), (".png", "text/html")):
            with pytest.raises(ValueError):
                await store_public(HTML, folder="cms", ext=ext, content_type=ct)
    run(go())
