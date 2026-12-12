"""jobs.json — scheduler, task latar, webhook/rute publik, startup/migrasi, CLI/seed/skrip, proses runtime."""
import ast, json, os, re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import *

OUT = INV_OUT
P = Project()
EDGES = json.load(open(f"{OUT}/_work/callgraph.json"))
WS = json.load(open(f"{OUT}/_work/write_sites_enriched.json"))
ROUTES = json.load(open(f"{OUT}/routes.json"))["routes"]
WS_BY_FUNC = collections.defaultdict(list)
for i, s in enumerate(WS):
    WS_BY_FUNC[f"{s['file']}::{s['func']}"].append(i)


def key(m, q): return f"{m.rel}::{q}"


def reach(start, maxd=8):
    seen = {start: (0, False)}
    fr = [start]
    d = 0
    while fr and d < maxd:
        d += 1
        nx = []
        for u in fr:
            for v, how in EDGES.get(u, {}).items():
                ap = seen[u][1] or how == "nama-unik"
                if v not in seen:
                    seen[v] = (d, ap)
                    nx.append(v)
        fr = nx
    return seen


EXT_MODS = {"services/telegram_service.py": "telegram", "services/whatsapp_service.py": "whatsapp", "services/email_service.py": "email",
            "services/ai/client.py": "claude-api", "services/ai/inbox.py": "imap", "core/object_storage.py": "object-storage/disk",
            "services/notification_service.py": "notifikasi-in-app"}


def effect(start):
    rs = reach(start)
    colls_p, colls_a, sites, ext = set(), set(), 0, set()
    wsl = []
    for k, (d, ap) in rs.items():
        rel = k.split("::")[0]
        if rel in EXT_MODS:
            ext.add(EXT_MODS[rel])
        for si in WS_BY_FUNC.get(k, []):
            s = WS[si]
            if s["scope"] != "app":
                continue
            sites += 1
            wsl.append(f"{s['file']}:{s['line']}")
            for c in s["colls"]:
                (colls_a if ap else colls_p).add(c)
    return {"koleksi_ditulis_presisi": sorted(colls_p), "koleksi_ditulis_tambahan_perkiraan": sorted(colls_a - colls_p),
            "jumlah_situs_tulis_terjangkau": sites, "efek_luar": sorted(ext), "fungsi_terjangkau": len(rs)}


# ------------------------------------------------------------------ 1. scheduler
reg = P.mods["services/_scheduler/registry.py"]
jobs_mod = P.mods["services/_scheduler/jobs.py"]
sched = []
for n in ast.walk(reg.tree):
    if isinstance(n, ast.Call) and call_name(n) == "_register" and len(n.args) >= 4:
        jid, name, cron = const_str(n.args[0]), const_str(n.args[1]), const_str(n.args[2])
        fn = n.args[3].id if isinstance(n.args[3], ast.Name) else None
        desc = next((const_str(k.value) for k in n.keywords if k.arg == "description"), "")
        enabled = next((k.value.value for k in n.keywords if k.arg == "enabled" and isinstance(k.value, ast.Constant)), True)
        node = jobs_mod.funcs.get(fn)
        rec = {"id": jid, "nama": name, "cron": cron, "zona_waktu": "WIB (Asia/Jakarta; lihat _TZ di _state.py)", "fungsi": f"services/_scheduler/jobs.py:{node.lineno}:{fn}" if node else fn,
               "deskripsi": desc, "aktif_default": enabled, "didaftarkan": f"services/_scheduler/registry.py:{n.lineno}"}
        if node:
            rec.update(effect(key(jobs_mod, fn)))
        sched.append(rec)
st = P.mods["services/_scheduler/_state.py"]
claim = st.funcs.get("_claim_tick")
SCHED_META = {"mekanisme": "APScheduler AsyncIOScheduler in-process (services/_scheduler/api.py:start_scheduler), CronTrigger.from_crontab, timezone _TZ",
              "aktif_bila": "env SCHEDULER_ENABLED (default 'true') — server.py:120 dalam lifespan",
              "kunci_tick": f"koleksi scheduler_locks, _id=job@menit UTC, insert_one + DuplicateKeyError (services/_scheduler/_state.py:{claim.lineno if claim else '?'}); bila DB error tetap menjalankan job",
              "riwayat": "scheduler_runs (job_id, status, detail, duration_ms, ran_at) lewat _record_run",
              "trigger_manual": "services/_scheduler/api.py run_now → asyncio.create_task(_wrap_job(...)) TANPA kunci tick",
              "opsi_apscheduler": "tidak ada misfire_grace_time/coalesce/max_instances eksplisit (default APScheduler: grace 1 dtk, coalesce on, max_instances 1 per job id dalam satu proses)"}

# ------------------------------------------------------------------ 2. task latar belakang / sweeper
bg = []
for rel, m in sorted(P.mods.items()):
    if m.scope != "app":
        continue
    for n in ast.walk(m.tree):
        if isinstance(n, ast.Call):
            nm = call_name(n)
            if nm in ("create_task", "ensure_future", "add_task", "run_in_executor", "to_thread", "Thread", "start_soon"):
                fn = m.enclosing_func(n)
                tgt = None
                if n.args:
                    a0 = n.args[0]
                    if isinstance(a0, ast.Call):
                        tgt = m.src_of(a0.func, 60)
                        if call_name(a0) in ("_safe", "_wrap_job") and a0.args and isinstance(a0.args[0], ast.Call):
                            tgt = m.src_of(a0.args[0].func, 60)
                    else:
                        tgt = m.src_of(a0, 60)
                bg.append({"situs": f"{rel}:{n.lineno}", "fungsi": m.qualname(fn) if fn else "<module>", "jenis": nm, "target": tgt})
bg_task = [b for b in bg if b["jenis"] in ("create_task", "ensure_future", "add_task", "start_soon", "Thread")]
bg_thread = [b for b in bg if b["jenis"] in ("to_thread", "run_in_executor")]
# sweeper/otomasi AI: automations.py
auto = P.mods.get("services/ai/automations.py")
auto_info = None
if auto:
    tick = [q for q in auto.funcs if re.search(r"tick|run_due|due", q)]
    auto_info = {"berkas": "services/ai/automations.py", "fungsi_tick": tick, "dijadwalkan_oleh": "job scheduler ai_automations (tiap menit) — jalan dengan izin pembuat (CLAUDE.md)",
                 **{k: v for k, v in (effect(key(auto, tick[0])).items() if tick else [])}}

# ------------------------------------------------------------------ 3. rute publik / webhook
def pubkind(r):
    p = r["path"]
    if p.startswith("/api/auth"):
        return "auth(login/refresh/logout)"
    if r["tag_webhook"] or p.startswith(("/api/telegram", "/api/wa")):
        return "webhook"
    if p.startswith("/api/public"):
        return "portal-publik (CMS/menu/lamaran/reservasi)"
    if "health" in p or p in ("/", "/api"):
        return "health"
    if p.startswith("/api/loyalty"):
        return "portal-loyalty (pelanggan)"
    return "lain-publik"
pub = []
for r in ROUTES:
    if r["auth"] == "publik":
        e = {"metode": r["metode"], "path": r["path"], "handler": r["handler"], "jenis": pubkind(r), "verifikasi_manual_kata": r.get("verifikasi_manual_kata"),
             "auth_manual_di_handler": r.get("auth_manual_di_handler"), "menulis_koleksi_terjangkau": r.get("menulis_koleksi_terjangkau"),
             "jumlah_situs_tulis_terjangkau": r.get("jumlah_situs_tulis_terjangkau"), "path_params": r["path_params"]}
        pub.append(e)
wh = [e for e in pub if e["jenis"] == "webhook"]
# pelanggan-loyalty (token pelanggan)
cust = [{"metode": r["metode"], "path": r["path"], "handler": r["handler"], "menulis_koleksi_terjangkau": r.get("menulis_koleksi_terjangkau")} for r in ROUTES if r["auth"] == "pelanggan-loyalty"]

# ------------------------------------------------------------------ 4. startup / migrasi
srv = P.mods["server.py"]
life = srv.funcs.get("lifespan")
startup = []
if life:
    for n in ast.walk(life):
        if isinstance(n, ast.ImportFrom) and n.module and (n.module.startswith(("services", "utils", "core"))):
            for a in n.names:
                startup.append((n.lineno, n.module, a.name))
mig = []
seen = set()
for ln, mod, nm in startup:
    tm = P.by_modname.get(mod)
    if tm and nm in tm.funcs:
        k = key(tm, nm)
        if k in seen:
            continue
        seen.add(k)
        e = effect(k)
        mig.append({"dipanggil_di": f"server.py:{ln}", "fungsi": f"{tm.rel}:{tm.funcs[nm].lineno}:{nm}", **e})
# fungsi bernama migrate/ensure/backfill di app
mig_names = []
for rel, m in sorted(P.mods.items()):
    if m.scope != "app":
        continue
    for q, f in m.funcs.items():
        if re.match(r"^_?(migrate|ensure|backfill|unify|legacy|normalize_legacy)", f.name):
            mig_names.append(f"{rel}:{f.lineno}:{q}")

# ------------------------------------------------------------------ 5. CLI / seed / skrip
def script_info(rel, m):
    ws = [s for s in WS if s["file"] == rel]
    collsw = sorted({c for s in ws for c in s["colls"]})
    ops = collections.Counter(s["op"] for s in ws)
    doc = ast.get_docstring(m.tree) or ""
    main = any(isinstance(n, ast.If) and "__main__" in ast.unparse(n.test) for n in m.tree.body)
    destr = sorted({s["op"] for s in ws if s["op"] in ("delete_many", "delete_one")})
    drops = []
    for n in ast.walk(m.tree):
        if isinstance(n, ast.Call) and call_name(n) in ("drop_collection", "drop_database", "drop"):
            drops.append(n.lineno)
    return {"berkas": rel, "ringkas": doc.strip().splitlines()[0][:160] if doc.strip() else "", "dapat_dijalankan_langsung": main, "koleksi_ditulis": collsw,
            "jumlah_situs_tulis": len(ws), "operasi": dict(ops), "ada_hapus_massal_atau_drop": bool(destr or drops), "baris_drop": drops,
            "membaca_env_atau_argumen": bool(re.search(r"argparse|sys\.argv|os\.environ", m.src))}
seeds = [script_info(rel, m) for rel, m in sorted(P.mods.items()) if m.scope == "seed"]
bscripts = [script_info(rel, m) for rel, m in sorted(P.mods.items()) if rel.startswith("scripts/")]
rscripts = [script_info(rel, m) for rel, m in sorted(P.mods.items()) if rel.startswith("REPO:scripts/")]
shell = []
for f in sorted(os.listdir(f"{REPO}/scripts")):
    if f.endswith(".sh"):
        txt = open(f"{REPO}/scripts/{f}", encoding="utf-8", errors="ignore").read()
        shell.append({"berkas": f"scripts/{f}", "memakai_mongo_atau_seed": bool(re.search(r"mongo|seed|MONGO|DB_NAME", txt)), "baris": len(txt.splitlines()),
                      "baris_pertama_komentar": next((l.strip("# ").strip() for l in txt.splitlines()[1:6] if l.startswith("#")), "")[:140]})

# ------------------------------------------------------------------ 6. proses runtime (statis dari deploy/)
proses = {
    "sumber": ["docker-compose.yml", "deploy/backend.Dockerfile", "deploy/install.sh", "backend/server.py"],
    "mongo": {"image": "mongo:7 (docker-compose.yml:12)", "mode": "standalone — tanpa --replSet/command di compose → tanpa transaksi multi-dokumen & change streams", "port": "tidak dipublikasikan ke host"},
    "backend": {"perintah": "uvicorn server:app --host 0.0.0.0 --port 8001 (deploy/backend.Dockerfile:39) — TANPA --workers → 1 proses, 1 event loop",
                "scheduler": "in-process (APScheduler) bila SCHEDULER_ENABLED != false (server.py:120); kunci tick scheduler_locks hanya relevan bila >1 proses",
                "task_latar": "asyncio.create_task di proses yang sama (agen AI runtime.py, WA bot, automations, run_now) — hilang bila proses restart",
                "startup": "lifespan server.py: init_db (ensure_indexes) → migrasi idempoten → seed approval → rbac sync → scheduler"},
    "web": "Caddy (HTTPS, proxy /api ke backend:8001)",
    "backup_host": "cron VPS: /etc/cron.d/fnb-erp-backup '30 2 * * *' memanggil mongodump (deploy/install.sh:483-497); backup lewat UI: services/backup_service.py (BSON ke volume backups)",
    "ci": ".github/workflows/ci.yml (audit statis, tes offline, build, deploy-e2e)",
}
res = {"_meta": {"HEAD": "e89753d", "metode": "AST (registry scheduler, call graph tools/build_routes.py), grep deploy/. 'koleksi_ditulis_*' = situs tulis app yang terjangkau call graph dari fungsi job; 'presisi' = hanya edge terselesaikan pasti/metode, 'tambahan_perkiraan' = lewat edge nama-unik (bisa false positive); fungsi yang dipanggil lewat referensi (callback) tidak terlihat.",
                 "jumlah_job_scheduler": len(sched)},
       "scheduler": {"meta": SCHED_META, "jobs": sched}, "otomasi_ai": auto_info,
       "task_latar_belakang": {"create_task_dll": bg_task, "to_thread_dll_ringkas": [{"situs": b["situs"], "fungsi": b["fungsi"]} for b in bg_thread]},
       "rute_publik_tanpa_login": pub, "webhook": wh, "rute_token_pelanggan_loyalty": cust,
       "startup_migrasi": {"dipanggil_dari_lifespan": mig, "semua_fungsi_ensure_migrate_backfill_app": mig_names},
       "seed": seeds, "skrip_backend": bscripts, "skrip_akar_repo": rscripts, "skrip_shell": shell, "proses_runtime": proses}
json.dump(res, open(f"{OUT}/jobs.json", "w"), ensure_ascii=False, indent=1, default=repr)
print("jobs", len(sched), "bg", len(bg_task), "thread", len(bg_thread), "pub", len(pub), "wh", len(wh), "mig", len(mig), "seed", len(seeds), "scripts", len(bscripts), len(rscripts))
for j in sched: print(j["id"], j["cron"], j["koleksi_ditulis_presisi"][:6], j["efek_luar"])
