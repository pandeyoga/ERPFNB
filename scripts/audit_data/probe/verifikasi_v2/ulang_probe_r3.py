"""R3 — probe keamanan lapisan data (in-process, mongomock, DB `audit_verifikasi_2`).

Setiap eksperimen mengembalikan {"id", "judul", "harapan_aman", "teramati", "rentan": bool, "bukti": {...}}.
Bentuknya sengaja mudah dibalik menjadi tes regresi: `rentan` harus False setelah perbaikan
(ekspektasi 401/403/404/429 atau data ditolak). Tidak ada nilai rahasia yang dicetak.

Jalankan:  <venv>/bin/python probe_r3.py [E1 E2 ...]   (tanpa argumen = semua)
Keluaran: ulang_probe_r3.json + ulang_probe_r3.txt di folder ini.
"""
import asyncio
import io
import json
import logging
import os
import re
import secrets
import string
import sys
import time
import traceback

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from auditpaths import work  # noqa: E402
HERE = work("verifikasi_v2")
from boot import App  # noqa: E402

CFS = RST = BST = None   # id outlet acak per seed: diisi setelah boot lewat app.bind_outlets

OUT_JSON = f"{HERE}/ulang_probe_r3.json"
OUT_TXT = f"{HERE}/ulang_probe_r3.txt"

# Nilai uji (BUKAN rahasia produksi): rahasia webhook WA hanya untuk DB in-memory ini.
ENV = {"RATE_LIMIT_LOGIN": "1000", "WHATSAPP_WEBHOOK_SECRET": "uji-audit-webhook", "WHATSAPP_PROVIDER": "mock"}

LOGS: list[logging.LogRecord] = []


class _Cap(logging.Handler):
    def emit(self, record):
        LOGS.append(record)


def rnd_pw() -> str:
    core = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))
    return "Aa1#" + core   # tidak pernah dicetak


async def user_doc(app, email):
    from core.security import get_user_permissions
    u = await app.db.users.find_one({"email": email})
    u["permissions"] = sorted(await get_user_permissions(u))
    return u


async def mk_user(app, admin, email, perms, outlet_ids=None, role_code=None):
    """Buat peran kustom + pengguna lewat API admin (jalur resmi). Return (client, user_id, pw)."""
    code = role_code or ("R3_" + re.sub(r"[^A-Z0-9]", "_", email.split("@")[0].upper()))[:30]
    r = await admin.post("/api/admin/roles", json={"code": code, "name": code, "permissions": perms})
    assert r.status_code == 200, r.text[:300]
    rid = r.json()["data"]["id"]
    pw = rnd_pw()
    r = await admin.post("/api/admin/users", json={"email": email, "full_name": email.split("@")[0], "password": pw,
                                                   "role_ids": [rid], "outlet_ids": outlet_ids or []})
    assert r.status_code == 200, r.text[:300]
    uid = r.json()["data"]["id"]
    c = await app.client(email, pw)
    return c, uid, pw


def res(id_, judul, harapan, teramati, rentan, **bukti):
    return {"id": id_, "judul": judul, "harapan_aman": harapan, "teramati": teramati, "rentan": rentan, "bukti": bukti}


# ----------------------------------------------------------------------------------------------- E1
async def e1_uploads(app, S):
    anon = await app.client()
    cfs, rst, fin = S["cfs"], S["rst"], S["fin"]
    pdf = b"%PDF-1.4\n% R3 uji rekening koran\n"
    r = await cfs.post("/api/uploads", files={"file": ("rekening.pdf", pdf, "application/pdf")},
                       data={"category": "bank_statement"})
    att = r.json()["data"]
    sp = att["storage_path"]
    a1 = await anon.get(f"/uploads/{sp}")
    lst = await rst.get("/api/uploads/list", params={"per_page": 200})
    seen = [x for x in lst.json()["data"] if x["id"] == att["id"]]
    leak_path = bool(seen and seen[0].get("storage_path"))
    d = await cfs.delete(f"/api/uploads/{att['id']}")
    a2 = await anon.get(f"/uploads/{sp}")
    # file hasil Asisten AI (ekspor) — disimpan di root yang sama
    from services.ai.agent.executor import save_file
    fu = await user_doc(app, "finance@fnbgroup.id")
    f = await save_file(b"nama,gaji\nA,10000000\n", filename="gaji.csv", content_type="text/csv", user=fu, source="r3")
    ap = (await app.db.ai_files.find_one({"id": f["file_id"]}))["storage_path"]
    a3 = await anon.get(f"/uploads/{ap}")
    trav = {}
    for p in ("/uploads/../server.py", "/uploads/%2e%2e/server.py", "/uploads/..%2fserver.py",
              "/uploads/aurora-erpfnb/../../server.py", "/uploads/", "/uploads/aurora-erpfnb/private/"):
        rr = await anon.get(p)
        trav[p] = rr.status_code
    api_priv = (await anon.get(f"/api/files/{sp}")).status_code
    return res("E1", "Berkas privat & file AI tersaji tanpa login lewat /uploads; hapus lampiran tidak menutup akses",
               "anonim GET /uploads/<private> → 401/403/404", f"lampiran {a1.status_code}, setelah dihapus {a2.status_code}, "
               f"file AI {a3.status_code}; daftar lampiran pengguna lain memuat storage_path={leak_path}",
               a1.status_code == 200 or a3.status_code == 200,
               upload=r.status_code, anon_private=a1.status_code, identik=a1.content == pdf, delete=d.status_code,
               anon_setelah_hapus=a2.status_code, anon_file_ai=a3.status_code, ai_csv_identik=a3.content.startswith(b"nama,gaji"),
               list_oleh_rst_memuat_path=leak_path, traversal=trav, api_files_private=api_priv)


# ----------------------------------------------------------------------------------------------- E2
async def e2_xss_upload(app, S):
    from core.perms_registry import known_codes
    kc = known_codes()
    admin, anon = S["admin"], await app.client()
    cms, uid, _ = await mk_user(app, admin, "r3.cms@fnbgroup.id", ["admin.cms.write"])
    html = b"<!doctype html><title>x</title><script>document.title='XSS:'+document.domain</script>"
    out = {"perm_admin_dikenal": "admin" in kc, "perm_cms_dikenal": "cms" in kc,
           "perm_admin.cms.write_dikenal": "admin.cms.write" in kc,
           "perm_admin.loyalty.manage_rewards_dikenal": "admin.loyalty.manage_rewards" in kc}
    vuln = False
    for fname, ct, body in (("menu.html", "image/png", html),
                            ("logo.svg", "image/png", b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>")):
        r = await cms.post("/api/admin/cms/menu/upload-image", files={"file": (fname, body, ct)})
        url = (r.json().get("data") or {}).get("url", "")
        path = url.replace("/api/files/", "")
        s = await anon.get(f"/uploads/{path}")
        a = await anon.get(url) if url else None
        out[fname] = {"upload": r.status_code, "url": url, "static_status": s.status_code,
                      "static_content_type": s.headers.get("content-type"),
                      "csp": s.headers.get("content-security-policy", "")[:80],
                      "csp_unsafe_inline": "'unsafe-inline'" in s.headers.get("content-security-policy", ""),
                      "nosniff": s.headers.get("x-content-type-options"),
                      "api_files_content_type": a.headers.get("content-type") if a else None}
        if s.status_code == 200 and ("text/html" in (s.headers.get("content-type") or "") or "svg" in (s.headers.get("content-type") or "")):
            vuln = True
    return res("E2", "Unggahan gambar publik menerima ekstensi .html/.svg → tersaji same-origin sebagai text/html (stored XSS)",
               "ekstensi dari MIME tervalidasi + magic bytes; /uploads tidak menyajikan text/html",
               f"html static ct={out['menu.html']['static_content_type']}, svg ct={out['logo.svg']['static_content_type']}", vuln, **out)


# ----------------------------------------------------------------------------------------------- E3
async def e3_ai_scope(app, S):
    cfs = S["cfs"]
    base = {"type": "bar", "title": "r3", "x_key": "outlet_id", "series": [{"key": "grand_total"}]}

    async def pin(filters=None, dataset="sales_daily", fields=("outlet_id", "sales_date", "grand_total")):
        sq = {"dataset": dataset, "fields": list(fields), "limit": 200}
        if filters:
            sq["filters"] = filters
        spec = dict(base, source_query=sq)
        if dataset != "sales_daily":
            spec["series"] = [{"key": fields[-1]}]
        r = await cfs.post("/api/ai/agent/pins", json={"spec": spec})
        rows = ((r.json().get("data") or {}).get("spec") or {}).get("data") or []
        return r.status_code, sorted({x.get("outlet_id") for x in rows}), len(rows), r.text[:200] if r.status_code != 200 else ""

    ctrl = await pin()
    eq = await pin([{"field": "outlet_id", "op": "eq", "value": RST}])
    inn = await pin([{"field": "outlet_id", "op": "in", "value": [RST, BST]}])
    ne = await pin([{"field": "outlet_id", "op": "ne", "value": "x"}])
    # HR: lembur lintas toko (dataset 'overtime')
    ot_ctrl = await pin(dataset="overtime", fields=("outlet_id", "employee_id", "hours"))
    ot = await pin([{"field": "outlet_id", "op": "ne", "value": "x"}], dataset="overtime", fields=("outlet_id", "employee_id", "hours"))
    # otomasi kondisi dengan spec lintas lingkup (tersimpan & berjalan terjadwal)
    au = await cfs.post("/api/ai/automations", json={
        "name": "r3 monitor RST", "kind": "kondisi", "schedule": {"freq": "daily", "time": "07:00"}, "channels": ["app"],
        "condition": {"spec": {"dataset": "sales_daily", "metrics": [{"field": "grand_total", "agg": "sum", "as": "nilai"}],
                               "filters": [{"field": "outlet_id", "op": "eq", "value": RST}]}, "op": ">", "threshold": 0}})
    run = None
    if au.status_code == 200:
        aid = au.json()["data"]["id"]
        rr = await cfs.post(f"/api/ai/automations/{aid}/run")
        run = {"status": rr.status_code, "hasil": (rr.json().get("data") or {}).get("status"),
               "nilai_ada": (rr.json().get("data") or {}).get("nilai") not in (None, 0)}
    foreign = [o for o in eq[1] + inn[1] + ne[1] if o and o != CFS]
    return res("E3", "Filter outlet_id di query dataset AI menimpa lingkup toko (pins, otomasi, query_data)",
               "manajer CFS hanya melihat baris outlet CFS walau mengirim filter outlet_id lain",
               f"kontrol={ctrl[1]}; eq RST={eq[1]}; in RST,BST={inn[1]}; ne={len(ne[1])} toko; lembur kontrol={ot_ctrl[1]} → {ot[1]}",
               bool(foreign), kontrol=ctrl, filter_eq=eq, filter_in=inn, filter_ne=ne, lembur_kontrol=ot_ctrl,
               lembur_ne=ot, otomasi_buat=au.status_code, otomasi_run=run)


# ----------------------------------------------------------------------------------------------- E4
async def e4_disabled_user(app, S):
    admin = S["admin"]
    email = "cfs.area@fnbgroup.id"
    c = await app.client(email)
    u = await app.db.users.find_one({"email": email})
    anon = await app.client()
    # tautkan WA (jalur resmi: kode di aplikasi → pesan "LINK <kode>" lewat webhook gateway)
    lk = await c.post("/api/wa/link")
    code = lk.json()["data"]["code"]
    jid = "628111222333@s.whatsapp.net"

    async def wa_in(text, mid):
        body = {"event": "messages.upsert", "data": {"key": {"remoteJid": jid, "id": mid, "fromMe": False},
                                                       "message": {"conversation": text}}}
        r = await anon.post("/api/wa/webhook", params={"token": ENV["WHATSAPP_WEBHOOK_SECRET"]}, json=body)
        await asyncio.sleep(1.2)
        return r.status_code

    s_link = await wa_in(f"LINK {code}", "m1")
    link = await app.db.wa_links.find_one({"user_id": u["id"], "status": "active"})
    au = await c.post("/api/ai/automations", json={
        "name": "r3 omzet harian", "kind": "kondisi", "schedule": {"freq": "daily", "time": "07:00"},
        "channels": ["app", "whatsapp"],
        "condition": {"spec": {"dataset": "sales_daily", "metrics": [{"field": "grand_total", "agg": "sum", "as": "nilai"}]},
                      "op": ">", "threshold": 0}})
    aid = au.json()["data"]["id"] if au.status_code == 200 else None
    # admin menonaktifkan lewat dialog Edit (PATCH status=disabled) — jalur UI "Status Akun: Nonaktif"
    p = await admin.patch(f"/api/admin/users/{u['id']}", json={"status": "disabled"})
    me = await c.get("/api/auth/me")
    n_out_before = await app.db.wa_messages.count_documents({"jid": jid, "direction": "out"})
    s_help = await wa_in("bantuan", "m2")
    out_after = await app.db.wa_messages.find({"jid": jid, "direction": "out"}).sort("created_at", -1).to_list(5)
    reply = (out_after[0]["text"] if out_after else "")[:60]
    from services.ai import automations as A
    a = await app.db.ai_automations.find_one({"id": aid}, {"_id": 0}) if aid else None
    run = await A.run_one(a) if a else {}
    wa_sent = await app.db.wa_messages.count_documents({"jid": jid, "direction": "out", "text": {"$regex": "omzet"}})
    rentan = ("tidak punya akses" not in reply and "belum terhubung" not in reply and len(out_after) > 0) or \
             run.get("status") not in ("error", None)
    return res("E4", "Pengguna dinonaktifkan via PATCH status tetap dilayani bot WA & otomasi AI (membaca data + kirim ke WA)",
               "setelah status=disabled: /auth/me 401, bot menolak, otomasi error & nonaktif",
               f"/auth/me={me.status_code}; balasan bot='{reply}'; otomasi status={run.get('status')}, terkirim={run.get('terkirim')}",
               rentan, link=lk.status_code, webhook_link=s_link, link_aktif=bool(link), patch=p.status_code,
               me_setelah_nonaktif=me.status_code, webhook_bantuan=s_help, pesan_keluar_sebelum=n_out_before,
               pesan_keluar_sesudah=len(out_after), otomasi=run.get("status"), otomasi_terkirim=run.get("terkirim"),
               wa_otomasi_terkirim=wa_sent)


# ----------------------------------------------------------------------------------------------- E5
async def e5_lockout_race(app, S):
    admin = S["admin"]
    c, uid, pw = await mk_user(app, admin, "r3.lock@fnbgroup.id", ["search.global.use"])
    anon = await app.client()
    N = 20
    t0 = time.perf_counter()
    rs = await asyncio.gather(*[anon.post("/api/auth/login", json={"email": "r3.lock@fnbgroup.id", "password": f"Salah#{i}xx1A"})
                                for i in range(N)])
    dt = time.perf_counter() - t0
    u = await app.db.users.find_one({"id": uid})
    codes = {}
    for r in rs:
        k = (r.json().get("errors") or [{}])[0].get("code")
        codes[k] = codes.get(k, 0) + 1
    # urutan: setelah serangan paralel, password benar masih bisa masuk?
    ok = await anon.post("/api/auth/login", json={"email": "r3.lock@fnbgroup.id", "password": pw})
    # pembanding berurutan: 6 percobaan salah → terkunci
    c2, uid2, pw2 = await mk_user(app, admin, "r3.lock2@fnbgroup.id", ["search.global.use"], role_code="R3_LOCK2")
    seq = [(await anon.post("/api/auth/login", json={"email": "r3.lock2@fnbgroup.id", "password": f"Salah#{i}xx1A"})).json()
           .get("errors", [{}])[0].get("code") for i in range(6)]
    return res("E5", "Penguncian 5× gagal bisa dilewati dengan percobaan paralel (baca-ubah-tulis counter)",
               "≥5 gagal (paralel/berurutan) → akun terkunci; percobaan ke-6 ACCOUNT_LOCKED",
               f"{N} percobaan paralel → failed_login_count={u.get('failed_login_count')}, locked={bool(u.get('locked_until'))}; "
               f"login benar sesudahnya={ok.status_code}; berurutan={seq}",
               (u.get("failed_login_count") or 0) < 5 and not u.get("locked_until"),
               paralel=N, durasi_detik=round(dt, 2), kode=codes, failed_login_count=u.get("failed_login_count"),
               terkunci=bool(u.get("locked_until")), login_benar_setelahnya=ok.status_code, berurutan=seq)


async def e5b_loop_block(app, S):
    """bcrypt sinkron di event loop: login pelanggan (tanpa lockout) memblok semua request lain."""
    anon = await app.client()
    em = f"r3cust{secrets.randbelow(10**6)}@example.com"
    reg = await anon.post("/api/loyalty/register", json={"email": em, "full_name": "R3 Uji", "phone": "081299990001",
                                                         "password": rnd_pw()})

    async def health():
        t = time.perf_counter()
        await anon.get("/api/health")
        return time.perf_counter() - t
    base = await health()
    N = 10
    gaps = []
    stop = {"v": False}

    async def ticker():
        # pengukur "event-loop lag": jeda antar-tik idealnya ~10 ms; bila loop diblok bcrypt, jeda melonjak
        last = time.perf_counter()
        while not stop["v"]:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    tk = asyncio.create_task(ticker())
    await asyncio.sleep(0.05)
    t0 = time.perf_counter()
    res_ = await asyncio.gather(*[anon.post("/api/loyalty/login", json={"email": em, "password": f"Salah{i}#Aa1"})
                                  for i in range(N)])
    total = time.perf_counter() - t0
    stop["v"] = True
    await tk
    h_during = max(gaps) if gaps else 0.0
    res_ = [None, *res_, None]
    codes = sorted({r.status_code for r in res_[1:-1]})
    # ganti password oleh pengguna login: tanpa lockout, setiap percobaan bcrypt
    c = S["bst"]
    cp = [(await c.post("/api/auth/change-password", json={"old_password": f"Salah{i}#Aa1", "new_password": "Baru#Aa12345"}))
          .status_code for i in range(12)]
    still = await c.get("/api/auth/me")
    return res("E5b", "bcrypt sinkron memblok event loop tunggal; login pelanggan & ganti password tanpa lockout",
               "verifikasi hash di thread pool / batas per akun; request lain tidak tertahan",
               f"health dasar {base*1000:.0f} ms; jeda event-loop maks {h_during*1000:.0f} ms (ideal ~10 ms) & {N} login salah paralel selesai {total:.2f} s (serial); "
               f"ganti-password salah ×12 → {sorted(set(cp))}, sesi tetap {still.status_code}",
               h_during > 0.1, register=reg.status_code, health_dasar_ms=round(base * 1000, 1),
               jeda_loop_maks_ms=round(h_during * 1000, 1), total_detik=round(total, 2), kode_login=codes,
               change_password_kode=cp, sesi_setelahnya=still.status_code)


# ----------------------------------------------------------------------------------------------- E6
async def e6_ratelimit(app, S):
    from core.rate_limiter import limiter
    limiter.configure("login", limit=30, window_sec=60)
    await limiter.reset()
    anon = await app.client()
    same = [(await anon.post("/api/auth/login", json={"email": "tidak.ada@contoh.invalid", "password": "x"})).status_code
            for _ in range(32)]
    await limiter.reset()
    spoof = [(await anon.post("/api/auth/login", json={"email": "tidak.ada@contoh.invalid", "password": "x"},
                              headers={"X-Forwarded-For": f"203.0.113.{i}"})).status_code for i in range(32)]
    await limiter.reset()
    limiter.configure("login", limit=1000, window_sec=60)
    return res("E6", "Rate limit login per IP bekerja; IP diambil dari X-Forwarded-For paling kanan (bergantung proxy)",
               "32 percobaan satu IP → 429 setelah 30; XFF palsu tidak boleh memberi kuota baru (bila backend terjangkau langsung)",
               f"tanpa XFF: {same.count(429)}×429; XFF berganti: {spoof.count(429)}×429",
               spoof.count(429) == 0, tanpa_xff_429=same.count(429), xff_ganti_429=spoof.count(429),
               catatan="Di compose backend tidak dipublikasikan; Caddy menimpa XFF untuk klien publik — bypass hanya bila "
                       "backend terjangkau tanpa proxy atau proxy privat (private_ranges) meneruskan XFF klien.")


# ----------------------------------------------------------------------------------------------- E7
async def e7_public_reservation(app, S):
    anon = await app.client()
    cust = await app.db.customers.find_one({"deleted_at": None}, {"id": 1})
    base = {"reservation_date": "2027-01-15", "reservation_time": "19:00", "pax": 2,
            "customer_name": "R3 Tamu", "customer_phone": "081277770001"}
    r1 = await anon.post("/api/public/reservations", json={**base, "outlet_id": CFS, "deposit_status": "paid",
                                                           "deposit_amount": 5_000_000, "dp_reference": "TRF-PALSU",
                                                           "member_id": (cust or {}).get("id"), "source": "pos",
                                                           "brand_id": "brand-lain"})
    rid = (r1.json().get("data") or {}).get("reservation_id")
    d1 = await app.db.reservations.find_one({"id": rid}, {"_id": 0}) if rid else {}
    r2 = await anon.post("/api/public/reservations", json={**base, "customer_phone": "081277770002",
                                                           "reservation_time": "12:00", "outlet_id": {"$ne": None}})
    rid2 = (r2.json().get("data") or {}).get("reservation_id")
    d2 = await app.db.reservations.find_one({"id": rid2}, {"_id": 0}) if rid2 else {}
    # staf membatalkan → deposit "refunded" otomatis (padahal tidak pernah ada uang)
    st = await S["cfs"].post(f"/api/reservations/{rid}/status", json={"status": "cancelled", "reason": "r3"}) if rid else None
    d1b = await app.db.reservations.find_one({"id": rid}, {"_id": 0, "deposit_status": 1, "status": 1}) if rid else {}
    vis = await S["cfs"].get("/api/reservations", params={"per_page": 100})
    items = (vis.json().get("data") or {}).get("items") or []
    return res("E7", "Form reservasi publik: mass assignment (deposit 'paid', nominal, member_id, brand_id, source) & injeksi operator outlet_id",
               "field internal diabaikan/ditolak; outlet_id wajib string; 422 untuk tipe salah",
               f"r1={r1.status_code} deposit={d1.get('deposit_status')}/{d1.get('deposit_amount')} member={bool(d1.get('member_id'))} "
               f"brand={d1.get('brand_id')} source={d1.get('source')}; r2(operator)={r2.status_code} outlet_id tersimpan={d2.get('outlet_id')!r}; "
               f"batal → deposit={d1b.get('deposit_status')}",
               d1.get("deposit_status") == "paid" or isinstance(d2.get("outlet_id"), dict),
               r1=r1.status_code, deposit_status=d1.get("deposit_status"), deposit_amount=d1.get("deposit_amount"),
               dp_reference=d1.get("dp_reference"), member_id_dari_publik=bool(d1.get("member_id")),
               brand_id=d1.get("brand_id"), source=d1.get("source"), r2=r2.status_code,
               r2_outlet_id=repr(d2.get("outlet_id")), r2_brand=d2.get("brand_id"), batal=getattr(st, "status_code", None),
               setelah_batal=d1b, tampil_di_daftar_cfs=any(i.get("id") == rid for i in items))


# ----------------------------------------------------------------------------------------------- E8
async def e8_analytics_flood(app, S):
    anon = await app.client()
    big = 200_000
    codes = []
    t0 = time.perf_counter()
    for i in range(30):
        r = await anon.post("/api/admin/cms/analytics/track",
                            json={"content_type": "page", "content_id": f"{i}-" + "A" * big})
        codes.append(r.status_code)
    n = await app.db.content_analytics_daily.count_documents({"content_type": "page"})
    import bson
    _docs = [d async for d in app.db.content_analytics_daily.find({"content_type": "page"})]
    size = sum(len(bson.encode(d)) for d in _docs)
    pub = [(await anon.post("/api/public/analytics/track", json={"content_type": "page", "content_id": f"p{i}"})).status_code
           for i in range(7)]
    inj = await anon.post("/api/admin/cms/analytics/track", json={"content_type": {"$gt": ""}, "content_id": {"$gt": ""}})
    return res("E8", "Endpoint pelacakan analitik CMS tanpa login & tanpa kuota formulir: dokumen besar tak terbatas",
               "body dibatasi (≤1 KB), id divalidasi, bucket public_form 5/menit",
               f"30 request ×200 KB → {codes.count(200)}×200, {n} dokumen, {size/1e6:.1f} MB tersimpan; "
               f"/api/public/analytics/track 7× → {pub}", codes.count(200) >= 30,
               kode=sorted(set(codes)), dokumen=n, ukuran_mb=round(size / 1e6, 2), detik=round(time.perf_counter() - t0, 2),
               public_track=pub, injeksi_operator=inj.status_code)


# ----------------------------------------------------------------------------------------------- E10
async def e10_formula(app, S):
    anon = await app.client()
    name = '=HYPERLINK("https://contoh.invalid/x","Klik")'
    r = await anon.post("/api/public/reservations", json={"outlet_id": RST, "reservation_date": "2027-02-01",
                                                          "reservation_time": "18:00", "pax": 2, "customer_name": name,
                                                          "customer_phone": "081277770009"})
    from services.ai.agent import datasets
    u = await user_doc(app, "rst.manager@fnbgroup.id")
    rr = await datasets.run(u, {"dataset": "reservations", "fields": ["customer_name", "reservation_date"]}, for_export=True)
    out = {}
    for fmt in ("xlsx", "csv"):
        data, fname, ct = datasets.to_file(rr, fmt, "r3")
        if fmt == "xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data))
            cells = [(c.value, c.data_type) for ws in wb.worksheets for row in ws.iter_rows() for c in row
                     if isinstance(c.value, str) and c.value.startswith("=")]
            out["xlsx_sel_formula"] = [{"awal": v[:12], "data_type": t} for v, t in cells][:3]
        else:
            out["csv_baris_diawali_="] = sum(1 for ln in data.decode("utf-8-sig", "ignore").splitlines()
                                             if ln.startswith("=") or ",=" in ln)
    # ekspor Data Management (xlsx) oleh admin
    dm = await S["admin"].post("/api/admin/data/export", json={"collections": ["reservations"], "format": "xlsx"})
    dmf = None
    if dm.status_code == 200 and dm.headers.get("content-type", "").startswith("application/vnd"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(dm.content))
        dmf = [c.data_type for ws in wb.worksheets for row in ws.iter_rows() for c in row
               if isinstance(c.value, str) and c.value.startswith("=")][:3]
    vuln = any(x["data_type"] == "f" for x in out.get("xlsx_sel_formula", [])) or (dmf and "f" in dmf) or out.get("csv_baris_diawali_=", 0) > 0
    return res("E10", "Formula/CSV injection: nama tamu dari form publik menjadi formula di ekspor XLSX/CSV",
               "sel teks yang diawali = + - @ di-escape (prefiks ')", f"{out}; DM xlsx={dmf} (status {dm.status_code})",
               bool(vuln), reservasi_publik=r.status_code, **out, dm_export=dm.status_code, dm_formula=dmf)


# ----------------------------------------------------------------------------------------------- E12
async def e12_escalation(app, S):
    admin = S["admin"]
    it, uid, _ = await mk_user(app, admin, "r3.itsupport@fnbgroup.id", ["admin.user.read", "admin.user.reset_password"])
    lst = await it.get("/api/admin/users", params={"q": "admin@fnbgroup.id"})
    tgt = [u for u in lst.json()["data"] if u["email"] == "admin@fnbgroup.id"][0]
    newpw = rnd_pw()
    rp = await it.post(f"/api/admin/users/{tgt['id']}/reset-password", json={"new_password": newpw})
    anon = await app.client()
    lg = await anon.post("/api/auth/login", json={"email": "admin@fnbgroup.id", "password": newpw})
    dm = await anon.get("/api/admin/data/collections") if lg.status_code == 200 else None
    # izin update: menonaktifkan Super Admin
    up, uid2, _ = await mk_user(app, admin, "r3.helpdesk@fnbgroup.id", ["admin.user.read", "admin.user.update"])
    fin = await app.db.users.find_one({"email": "owner@fnbgroup.id"})
    pt = await up.patch(f"/api/admin/users/{tgt['id']}", json={"status": "disabled"})
    st = (await app.db.users.find_one({"id": tgt["id"]}))["status"]
    await app.db.users.update_one({"id": tgt["id"]}, {"$set": {"status": "active"}})
    return res("E12", "Peran kustom ber-izin reset password / ubah pengguna bisa mengambil alih / menonaktifkan Super Admin",
               "aksi atas akun yang hak-nya melebihi aktor → 403", f"reset={rp.status_code}, login admin={lg.status_code}, "
               f"Data Management={getattr(dm, 'status_code', None)}; nonaktifkan admin oleh helpdesk={pt.status_code} → status {st}",
               rp.status_code == 200 and lg.status_code == 200, reset=rp.status_code, login_admin=lg.status_code,
               data_management=getattr(dm, "status_code", None), patch_status_admin=pt.status_code, status_admin=st)


# ----------------------------------------------------------------------------------------------- E14
async def e14_tokens(app, S):
    anon = await app.client()
    from boot import _demo_pw
    lg = await anon.post("/api/auth/login", json={"email": "bky.manager@fnbgroup.id", "password": _demo_pw()})
    at, rt = lg.json()["data"]["access_token"], lg.json()["data"]["refresh_token"]
    from core.config import settings
    h = {"Authorization": f"Bearer {at}"}
    lo = await anon.post("/api/auth/logout", headers=h, json={"refresh_token": rt})
    after_logout = (await anon.get("/api/auth/me", headers=h)).status_code
    re_old = (await anon.post("/api/auth/refresh", json={"refresh_token": rt})).status_code
    lg2 = await anon.post("/api/auth/login", json={"email": "bky.manager@fnbgroup.id", "password": _demo_pw()})
    rt2 = lg2.json()["data"]["refresh_token"]
    rot = await anon.post("/api/auth/refresh", json={"refresh_token": rt2})
    rt3 = rot.json()["data"]["refresh_token"]
    reuse = (await anon.post("/api/auth/refresh", json={"refresh_token": rt2})).status_code
    fam = (await anon.post("/api/auth/refresh", json={"refresh_token": rt3})).status_code
    # reset password oleh admin: access token lama tetap berlaku
    at2 = lg2.json()["data"]["access_token"]
    u = await app.db.users.find_one({"email": "bky.manager@fnbgroup.id"})
    rp = await S["admin"].post(f"/api/admin/users/{u['id']}/reset-password", json={"new_password": rnd_pw()})
    after_reset = (await anon.get("/api/auth/me", headers={"Authorization": f"Bearer {at2}"})).status_code
    return res("E14", "Access token 24 jam tidak dicabut saat logout/reset password; refresh reuse tidak mencabut keluarga token",
               "logout & reset → token lama 401; reuse refresh → seluruh rantai dicabut",
               f"TTL={settings.access_token_minutes} mnt; /me setelah logout={after_logout}; setelah reset admin={after_reset}; "
               f"refresh lama setelah logout={re_old}; reuse refresh={reuse}, token penerus tetap={fam}",
               after_logout == 200 or after_reset == 200, ttl_menit=settings.access_token_minutes, logout=lo.status_code,
               me_setelah_logout=after_logout, refresh_setelah_logout=re_old, reuse_refresh=reuse, refresh_penerus_setelah_reuse=fam,
               reset=rp.status_code, me_setelah_reset_password=after_reset)


# ----------------------------------------------------------------------------------------------- E15/E16
async def e15_cors_csrf(app, S):
    anon = await app.client()
    pre = await anon.request("OPTIONS", "/api/auth/me", headers={"Origin": "https://penyerang.contoh",
                                                                  "Access-Control-Request-Method": "GET"})
    simple = await anon.get("/api/", headers={"Origin": "https://penyerang.contoh", "Cookie": "x=1"})
    c = S["cfs"]
    csrf = await c.post("/api/wa/pin", json={"pin": "482913"}, headers={"Origin": "https://penyerang.contoh"})
    no_origin = await c.post("/api/user/preferences", json={}) if False else None
    return res("E15", "CORS memantulkan origin apa pun + kredensial bila CORS_ORIGINS kosong (bawaan kode '*'); CSRF dicegah cek Origin",
               "origin asing tidak dipantulkan; POST cookie lintas origin 403",
               f"ACAO={pre.headers.get('access-control-allow-origin')}, ACAC={pre.headers.get('access-control-allow-credentials')}; "
               f"POST cookie Origin asing={csrf.status_code}",
               pre.headers.get("access-control-allow-origin") == "https://penyerang.contoh",
               preflight_acao=pre.headers.get("access-control-allow-origin"),
               preflight_acac=pre.headers.get("access-control-allow-credentials"),
               simple_acao=simple.headers.get("access-control-allow-origin"), csrf_post_origin_asing=csrf.status_code,
               catatan="harness memakai CORS_ORIGINS='*' (sama dengan bawaan kode bila env kosong); compose produksi mewajibkan CORS_ORIGINS")


# ----------------------------------------------------------------------------------------------- E17
async def e17_job_apply(app, S):
    anon = await app.client()
    r = await anon.post("/api/public/jobs/apply", json={"name": "R3 Pelamar", "email": "bukan-email",
                                                        "cv_url": "javascript:alert(document.domain)",
                                                        "job_id": {"$ne": None}, "phone": "x" * 5000})
    d = await app.db.job_applications.find_one({"name": "R3 Pelamar"}, {"_id": 0})
    return res("E17", "Lamaran publik tanpa validasi: cv_url bebas (javascript:/tautan luar), email tak divalidasi, job_id operator",
               "cv_url hanya id unggahan internal; email valid; 422 untuk tipe salah",
               f"status={r.status_code}; cv_url tersimpan={str((d or {}).get('cv_url'))[:20]}; job_title={(d or {}).get('job_title')}",
               bool(d and str(d.get("cv_url", "")).startswith("javascript:")), status=r.status_code,
               cv_url_awal=str((d or {}).get("cv_url"))[:11], job_id_tersimpan=repr((d or {}).get("job_id"))[:30],
               job_title=(d or {}).get("job_title"), panjang_phone=len((d or {}).get("phone") or ""))


# ----------------------------------------------------------------------------------------------- E18
async def e18_telegram(app, S):
    anon = await app.client()
    import services.owner_digest_service as od
    calls = {"n": 0}
    orig = od.send_digest_to_user

    async def fake(user, *a, **k):
        calls["n"] += 1
        return {"ok": True}
    od.send_digest_to_user = fake
    owner = await app.db.users.find_one({"email": "owner@fnbgroup.id"})
    await app.db.digest_subscriptions.insert_one({"id": "r3-sub", "user_id": owner["id"], "channel": "telegram",
                                                  "target": "424242", "enabled": True, "deleted_at": None})
    codes = []
    for i in range(40):
        r = await anon.post("/api/telegram/webhook", json={"update_id": i, "message": {"message_id": i, "chat": {"id": 424242},
                                                                                       "text": "/digest", "from": {"id": 1}}})
        codes.append(r.status_code)
    od.send_digest_to_user = orig
    await app.db.digest_subscriptions.delete_one({"id": "r3-sub"})
    return res("E18", "Webhook Telegram tanpa rahasia (bawaan) & dikecualikan dari rate limit: /digest palsu memicu digest berulang",
               "tanpa TELEGRAM_WEBHOOK_SECRET → webhook ditolak; dikenai rate limit",
               f"40 update palsu → {codes.count(200)}×200, digest dipicu {calls['n']}×", calls["n"] > 0,
               kode=sorted(set(codes)), digest_dipicu=calls["n"])


# ----------------------------------------------------------------------------------------------- E9 (jalan terakhir)
SECRET_KEY = re.compile(r"(password|passwd|_hash$|hash$|secret|token|api_key|apikey|^pin$|pin_)", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE = re.compile(r"(?<!\d)(?:\+?62|0)8\d{7,11}(?!\d)")


def _walk(o, path="", hits=None):
    hits = hits if hits is not None else []
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{path}.{k}" if path else str(k)
            if isinstance(k, str) and SECRET_KEY.search(k) and v not in (None, "", False, [], {}) and not isinstance(v, (dict, list, bool)):
                hits.append((p, ("bcrypt" if str(v).startswith("$2") else type(v).__name__)))
            _walk(v, p, hits)
    elif isinstance(o, list):
        for x in o:
            _walk(x, path + "[]", hits)
    return hits


async def e9_secrets_scan(app, S):
    out = {}
    agg = {}
    async for d in app.db.audit_log.find({}, {"_id": 0}):
        for p, kind in _walk({"before": d.get("before"), "after": d.get("after"), "meta": d.get("meta"), "changes": d.get("changes")}):
            key = f"{d.get('entity_type')}/{d.get('action')}: {p} ({kind})"
            agg[key] = agg.get(key, 0) + 1
    out["audit_log_kunci_rahasia"] = agg
    # log aplikasi (stdout/log_entries) — PII di teks pesan
    pii = {}
    for rec in LOGS:
        try:
            msg = rec.getMessage()
        except Exception:  # noqa: BLE001
            continue
        e, p = len(EMAIL.findall(msg)), len(PHONE.findall(msg))
        if e or p:
            k = rec.name
            pii.setdefault(k, {"email": 0, "telepon": 0, "contoh_pola": re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>",
                                                                                   PHONE.sub("<telp>", msg))[:90]})
            pii[k]["email"] += e
            pii[k]["telepon"] += p
    out["log_pii_per_logger"] = pii
    # kolom rahasia di koleksi lain yang ikut ekspor DM (hanya nama kunci)
    other = {}
    for coll in ("users", "wa_links", "refresh_tokens", "system_settings", "customers"):
        d = await app.db[coll].find_one({}, {"_id": 0})
        other[coll] = sorted({p for p, _ in _walk(d or {})})
    out["kunci_rahasia_per_koleksi"] = other
    vuln = any("password_hash" in k for k in agg)
    return res("E9", "Pindai rahasia di audit_log & PII di log aplikasi setelah alur uji",
               "audit_log tanpa hash/token; log tanpa email/telepon",
               f"{len(agg)} pola kunci rahasia di audit_log; logger ber-PII: {sorted(pii)}", vuln, **out)


EXPS = {"E1": e1_uploads, "E2": e2_xss_upload, "E3": e3_ai_scope, "E4": e4_disabled_user, "E5": e5_lockout_race,
        "E5b": e5b_loop_block, "E6": e6_ratelimit, "E7": e7_public_reservation, "E8": e8_analytics_flood,
        "E10": e10_formula, "E14": e14_tokens, "E15": e15_cors_csrf, "E17": e17_job_apply, "E18": e18_telegram,
        "E12": e12_escalation, "E9": e9_secrets_scan}


async def main(sel):
    logging.getLogger().addHandler(_Cap())
    results = []
    async with App(db_name="audit_verifikasi_2", seed="snapshot", env=ENV) as app:
        app.bind_outlets(globals(), "CFS", "RST", "BST")
        S = {"admin": await app.client("admin@fnbgroup.id"), "cfs": await app.client("cfs.manager@fnbgroup.id"),
             "rst": await app.client("rst.manager@fnbgroup.id"), "bst": await app.client("bst.manager@fnbgroup.id"),
             "fin": await app.client("finance@fnbgroup.id")}
        for k, fn in EXPS.items():
            if sel and k not in sel:
                continue
            t = time.perf_counter()
            try:
                from core.rate_limiter import limiter as _lim
                await _lim.reset()  # tiap eksperimen mulai dengan kuota bersih (kecuali yang menguji limiter)
                r = await fn(app, S)
            except Exception as e:  # noqa: BLE001
                r = {"id": k, "error": f"{type(e).__name__}: {e}"[:400], "trace": traceback.format_exc()[-1500:]}
            r["detik"] = round(time.perf_counter() - t, 1)
            results.append(r)
            print(json.dumps({x: r.get(x) for x in ("id", "rentan", "teramati", "error")}, ensure_ascii=False, default=str)[:600],
                  flush=True)
    json.dump(results, open(OUT_JSON, "w"), indent=1, ensure_ascii=False, default=str)
    with open(OUT_TXT, "w") as f:
        for r in results:
            f.write(f"## {r['id']} — {r.get('judul', '')}\n- rentan: {r.get('rentan')}\n- harapan aman: {r.get('harapan_aman')}\n"
                    f"- teramati: {r.get('teramati') or r.get('error')}\n- bukti: {json.dumps(r.get('bukti'), ensure_ascii=False, default=str)[:3000]}\n\n")


if __name__ == "__main__":
    asyncio.run(main(set(sys.argv[1:])))
