"""collections.json — semua koleksi yang disebut kode + registri + model + index (deklarasi vs aktual) + isi seed."""
import ast, json, os, re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import *
sys.path.insert(0, BACKEND)
sys.path.insert(0, f"{BACKEND}/tests")
from core import collections as reg
import collection_scan as cs

OUT = INV_OUT
P = Project()
T = Tracer(P)
WS = json.load(open(f"{OUT}/_work/write_sites_enriched.json"))
ALL = json.load(open(f"{OUT}/_work/sites_all.json"))
LIVE = json.load(open(f"{OUT}/live.json"))
DECL = json.load(open(f"{OUT}/_work/declared_core.json"))
ST = json.load(open(f"{OUT}/status_literals.json"))
DOM = json.load(open(f"{OUT}/domain_split.json"))

UANG_LEGAL = set("""journal_entries accounting_periods ap_ledgers payment_requests payment_runs payment_run_templates ar_customers ar_invoices ar_receipts credit_notes
cash_vouchers fund_transfers recurring_journals bank_recon_sessions bank_recon_rules cash_accounts cash_balance_snapshots budgets fixed_assets depreciation_entries asset_events
withholding_transactions efaktur_export_jobs ebupot_export_jobs payroll_cycles salary_masters service_charge_periods incentive_runs employee_advances reimbursements overtime_requests leave_requests
daily_sales daily_close_records petty_cash_transactions urgent_purchases goods_receipts purchase_orders purchase_requests inventory_movements adjustments transfers opname_sessions
loyalty_transactions vouchers redemptions foc_entries lb_fund_ledger outlet_budgets budget_increase_requests number_series audit_log chart_of_accounts tax_codes bank_accounts payment_methods
reservations sales_transactions sales_lines users roles refresh_tokens""".split())
UANG_LEGAL_CAT = {"keuangan/GL/AR/AP/kas/pajak/aset": "journal_entries accounting_periods ap_ledgers payment_requests payment_runs ar_invoices ar_receipts credit_notes cash_vouchers fund_transfers recurring_journals bank_recon_sessions budgets fixed_assets depreciation_entries withholding_transactions efaktur_export_jobs ebupot_export_jobs cash_accounts cash_balance_snapshots".split(),
                  "uang karyawan": "payroll_cycles salary_masters service_charge_periods incentive_runs employee_advances reimbursements overtime_requests".split(),
                  "pendapatan/kas outlet & pembelian": "daily_sales daily_close_records petty_cash_transactions urgent_purchases goods_receipts purchase_orders inventory_movements".split(),
                  "jejak legal/penomoran/identitas": "audit_log number_series users roles".split()}

# ------------------------------------------------------------------ himpunan nama koleksi
names = set(reg.COLLECTIONS)
by_scope = collections.defaultdict(lambda: collections.defaultdict(lambda: {"baca": set(), "tulis": set(), "ddl": set()}))
for r in ALL:
    for c in r["colls"]:
        if c.startswith("<"):
            continue
        kind = "tulis" if r["op"] in WRITE_OPS else "ddl" if r["op"] in DDL_OPS else "baca"
        by_scope[c][r["scope"]][kind].add(r["file"])
scan = cs.scan()
VALID = re.compile(r"^[a-z_][a-z0-9_]*$")
scan_noise = sorted(n for n in scan if not VALID.match(n))
scan = {k: v for k, v in scan.items() if VALID.match(k)}
scan_names = set(scan)
for c in list(by_scope):
    names.add(c)
names |= {n for n in LIVE["collections"]}
names |= {n for n in scan_names}
names = {n for n in names if n and VALID.match(n)}
# nama hanya dari tes?
only_test = sorted(n for n in names if n in by_scope and set(by_scope[n]) <= {"test"} and n not in reg.COLLECTIONS and n not in LIVE["collections"] and not any(f for f in scan.get(n, {"read": set(), "write": set()})["read"] | scan.get(n, {"read": set(), "write": set()})["write"] if not f.startswith("tests/")))

# ------------------------------------------------------------------ model Pydantic kandidat
def snake(n):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", n).lower()
model_by_snake = collections.defaultdict(list)
for cname, infos in P.models.items():
    for i in infos:
        model_by_snake[snake(cname)].append((cname, i["file"], i["line"]))
SUFFIX = ("", "_create", "_update", "_base", "_in", "_out", "_response", "_request", "_patch", "_input", "_model", "_doc", "_item", "_line", "_summary", "_filter", "_payload")
def sing(c):
    parts = c.split("_")
    last = parts[-1]
    if last.endswith("ies"): last = last[:-3] + "y"
    elif last.endswith("ses") or last.endswith("xes"): last = last[:-2]
    elif last.endswith("s") and not last.endswith("ss"): last = last[:-1]
    parts[-1] = last
    return "_".join(parts)
def model_candidates(c):
    base = sing(c)
    out = []
    for sn, lst in model_by_snake.items():
        if any(sn == base + s for s in SUFFIX) or sn == c:
            out += lst
    return out

# ------------------------------------------------------------------ index
def key_t(k): return tuple((a, int(b)) if isinstance(b, (int, float)) else (a, b) for a, b in k)
decl = {}
for c, d in DECL["indexes"].items():
    decl[c] = [{"name": r["name"], "key": key_t(r["key"]), "unique": r["unique"], "partial": r["partial"], "ttl": r["ttl"], "sumber": r["sumber"], "asal": "core/db.py:ensure_indexes (dieksekusi pada DB perekam)"} for r in d.values()]
# index di luar core/db.py: statis
static_decl = collections.defaultdict(list)
for rel, m in P.mods.items():
    if rel == "core/db.py" or m.scope == "test":
        continue
    for call in [n for n in ast.walk(m.tree) if isinstance(n, ast.Call)]:
        if isinstance(call.func, ast.Name) and call.func.id == "_unique_or_warn" and len(call.args) >= 2:
            fn = m.enclosing_func(call)
            T._cur_mod = m
            colls, ok, note = T.coll_of(call.args[0], fn, m)
            try:
                kk = [tuple(ast.literal_eval(x)) for x in call.args[1].elts]
            except Exception:
                kk = None
            for c in colls:
                static_decl[c].append({"name": const_str(call.args[2]) if len(call.args) > 2 else None, "key": tuple(kk) if kk else None, "key_expr": None, "unique": True,
                                       "partial": m.src_of(call.args[3], 80) if len(call.args) > 3 else None, "ttl": None,
                                       "sumber": f"{rel}:{call.lineno}", "asal": f"statis ({m.scope}) via _unique_or_warn", "koleksi_pasti": ok})
        if isinstance(call.func, ast.Attribute) and call.func.attr == "create_index":
            fn = m.enclosing_func(call)
            T._cur_mod = m
            colls, ok, note = T.coll_of(call.func.value, fn, m)
            if not colls or not call.args:
                continue
            k0 = call.args[0]
            keys = None
            if const_str(k0):
                keys = [(const_str(k0), 1)]
            elif isinstance(k0, (ast.List, ast.Tuple)):
                keys = []
                for e in k0.elts:
                    dirv = None
                    try:
                        dirv = ast.literal_eval(e.elts[1]) if isinstance(e, ast.Tuple) and len(e.elts) == 2 else None
                    except Exception:
                        dirv = None
                    if isinstance(e, ast.Tuple) and len(e.elts) == 2 and const_str(e.elts[0]) and dirv is not None:
                        keys.append((const_str(e.elts[0]), dirv))
                    else:
                        keys = None
                        break
            kw = {k.arg: k.value for k in call.keywords if k.arg}
            for c in colls:
                static_decl[c].append({"name": const_str(kw.get("name")) if "name" in kw else None, "key": tuple(keys) if keys else None, "key_expr": None if keys else m.src_of(k0, 60),
                                       "unique": isinstance(kw.get("unique"), ast.Constant) and kw["unique"].value is True,
                                       "partial": m.src_of(kw["partialFilterExpression"], 80) if "partialFilterExpression" in kw else None,
                                       "ttl": m.src_of(kw["expireAfterSeconds"], 30) if "expireAfterSeconds" in kw else None,
                                       "sumber": f"{rel}:{call.lineno}", "asal": f"statis ({m.scope})", "koleksi_pasti": ok})
actual = {}
for c, d in LIVE["collections"].items():
    lst = []
    for n, info in d["indexes"].items():
        if n == "_id_":
            continue
        key = key_t(info.get("key", []))
        lst.append({"name": n, "key": key, "unique": bool(info.get("unique")), "partial": info.get("partialFilterExpression"), "ttl": info.get("expireAfterSeconds")})
    actual[c] = lst

def sig(r):
    return (r["key"], bool(r["unique"]))

def classify_unique(lst):
    out = {"id": False, "doc_no": False, "lain": []}
    for r in lst:
        if not r["unique"]:
            continue
        ks = [a for a, b in r["key"]]
        if ks == ["id"]:
            out["id"] = True
        elif ks == ["doc_no"]:
            out["doc_no"] = True
        else:
            out["lain"].append({"kunci": ks, "partial": bool(r["partial"]), "ttl": r["ttl"] is not None})
    return out

# ------------------------------------------------------------------ penulis / tulis
wr = collections.defaultdict(list)
for s in WS:
    for c in s["colls"]:
        wr[c].append(s)

# ------------------------------------------------------------------ owners check
def owner_ok(file, owners):
    for o in owners:
        if o.endswith("/"):
            if file.startswith(o):
                return True
        elif file == o:
            return True
    return False

res_colls = {}
for c in sorted(names):
    meta = reg.COLLECTIONS.get(c)
    entry = {"nama": c}
    if meta:
        entry["registri"] = {"domain": meta.domain, "kategori_data_management": meta.backup, "status": meta.status, "protected": meta.protected, "shared": meta.shared,
                             "owners": list(meta.owners), "catatan": meta.note,
                             "retensi": ({"age_field": meta.retention.age_field, "hari": meta.retention.days, "aksi": meta.retention.action, "days_from": meta.retention.days_from} if meta.retention else None)}
    else:
        base = c[:-8] if c.endswith("_archive") else None
        entry["registri"] = "TIDAK TERDAFTAR" if not (base and base in reg.COLLECTIONS) else f"turunan terdaftar: arsip retensi dari {base} (is_registered=True lewat ARCHIVE_SUFFIX)"
    # akses per scope
    acc = {}
    for sc, d in by_scope.get(c, {}).items():
        acc[sc] = {"baca_berkas": sorted(d["baca"]), "tulis_berkas": sorted(d["tulis"]), "ddl_berkas": sorted(d["ddl"])}
    entry["akses_ast"] = acc
    sc_ = scan.get(c)
    entry["pemindai_collection_scan"] = {"read": sorted(sc_["read"]) if sc_ else [], "write": sorted(sc_["write"]) if sc_ else []} if sc_ else None
    ws_app = [s for s in wr.get(c, []) if s["scope"] == "app"]
    entry["situs_tulis"] = {sc: len([s for s in wr.get(c, []) if s["scope"] == sc]) for sc in ("app", "seed", "script", "test") if any(s["scope"] == sc for s in wr.get(c, []))}
    app_files = sorted({s["file"] for s in ws_app})
    entry["penulis_app_berkas"] = app_files
    entry["jumlah_penulis_app_berkas"] = len(app_files)
    entry["operasi_tulis_app"] = dict(collections.Counter(s["op"] for s in ws_app))
    entry["hapus_keras_app"] = sum(1 for s in ws_app if s["op"] in ("delete_one", "delete_many", "find_one_and_delete"))
    entry["upsert_app"] = sum(1 for s in ws_app if s["upsert"])
    entry["inc_counter_app"] = sorted({f for s in ws_app for f in (s.get("tulis_keys", {}).get("$inc") or [])})
    keys_w = set()
    keys_ins = set()
    for s in wr.get(c, []):
        if s["scope"] == "test":
            continue
        for op, ks in (s.get("tulis_keys") or {}).items():
            keys_w |= set(ks)
            if op == "_dokumen":
                keys_ins |= set(ks)
    entry["field_tertulis_terlihat"] = sorted(keys_w)
    entry["field_dokumen_insert_terlihat"] = sorted(keys_ins)
    entry["soft_delete_ditulis"] = "deleted_at" in keys_w
    entry["punya_field_lingkup_outlet_brand"] = sorted(keys_ins & SCOPE_KEYS)
    entry["punya_field_pemilik"] = sorted(keys_ins & OWNER_KEYS)
    entry["penulis_di_luar_owners"] = sorted({s["file"] for s in ws_app if meta and not meta.shared and meta.owners and not owner_ok(s["file"], meta.owners)
                                              and not any(s["file"].startswith(t) or s["file"] == t for t in ("seed/", "scripts/", "core/db.py", "routers/data_management.py", "services/data_migrations.py", "services/archival_service.py", "services/metrics_service.py", "services/backup_service.py"))})
    entry["model_pydantic_dari_penulis"] = sorted({m for s in wr.get(c, []) if s["scope"] != "test" for m in (s.get("model") or [])})
    mc = model_candidates(c)
    entry["model_pydantic_kandidat_nama"] = [{"kelas": a, "berkas": f"{b}:{l}"} for a, b, l in mc[:10]]
    entry["jumlah_situs_tulis_dari_model_app"] = sum(1 for s in ws_app if s.get("dari_model"))
    entry["jumlah_situs_tulis_dict_tangan_app"] = sum(1 for s in ws_app if not s.get("dari_model"))
    # index
    d_core = decl.get(c, [])
    d_stat = static_decl.get(c, [])
    act = actual.get(c, [])
    entry["index_deklarasi"] = [{**{k: v for k, v in r.items() if k != "key"}, "key": [list(x) for x in r["key"]]} for r in d_core] + [{**{k: v for k, v in r.items() if k != "key"}, "key": [list(x) for x in r["key"]] if r["key"] else None} for r in d_stat]
    entry["index_aktual_setelah_boot"] = [{**{k: v for k, v in r.items() if k != "key"}, "key": [list(x) for x in r["key"]]} for r in act]
    dsigs = {sig(r) for r in d_core} | {sig(r) for r in d_stat if r["key"]}
    asigs = {sig(r) for r in act}
    entry["index_deklarasi_tak_ada_aktual"] = [[list(x) for x in k] + [{"unique": u}] for k, u in sorted(dsigs - asigs, key=str)]
    entry["index_aktual_tak_dideklarasikan"] = [[list(x) for x in k] + [{"unique": u}] for k, u in sorted(asigs - dsigs, key=str)]
    uq = classify_unique(act)
    entry["unik_aktual"] = uq
    entry["punya_unik_bisnis_selain_id"] = bool(uq["doc_no"] or uq["lain"])
    entry["punya_unik_selain_id_dan_doc_no"] = bool(uq["lain"])
    entry["validator"] = {"aktual": "tidak teramati (mongomock tidak mengimplementasikan list_collections)", "deklarasi_kode": "0 — tidak ada create_collection/collMod/$jsonSchema di backend/ (grep)"}
    live_c = LIVE["collections"].get(c)
    entry["boot"] = {"ada_di_db_boot": live_c is not None, "jumlah_dokumen_seed_demo": live_c["count"] if live_c else None}
    entry["status_field"] = {f: [e["nilai"] for e in d["nilai"]] for f, d in ST["per_koleksi"].get(c, {}).items()}
    g = DOM["koleksi"].get(c)
    entry["kelompok_audit"] = g["kelompok"] if g else None
    entry["kelompok_alasan"] = g["alasan"] if g else None
    entry["uang_legal"] = c in UANG_LEGAL
    entry["hanya_disebut_di_tes"] = c in only_test
    res_colls[c] = entry

# registri vs aktual
reg_missing_live = sorted(n for n in reg.COLLECTIONS if n not in LIVE["collections"])
live_unreg = sorted(n for n in LIVE["collections"] if not reg.is_registered(n))
not_reg_code = sorted(c for c, e in res_colls.items() if e["registri"] == "TIDAK TERDAFTAR" and not e["hanya_disebut_di_tes"])
unreg_written = sorted(c for c in not_reg_code if any(s["scope"] == "app" for s in wr.get(c, [])))
active = sorted(n for n in reg.COLLECTIONS if reg.COLLECTIONS[n].status != "deprecated")
scan_vs_mine = {"hanya_di_collection_scan": sorted(n for n in scan_names if n not in {c for c in by_scope} and n not in LIVE["collections"] and n not in reg.COLLECTIONS)[:60],
                "hanya_di_ast_nonregistri": sorted(c for c in by_scope if c not in scan_names and not c.startswith("<") and any(sc != "test" for sc in by_scope[c]))[:60]}
meta = {"HEAD": "e89753d", "sumber": ["core/collections.py (registri)", "tools/scan_sites.py (AST: semua operasi koleksi)", "tests/collection_scan.py (validasi silang)", "core/db.py ensure_indexes dieksekusi pada DB perekam (tools/declared_indexes.py)", "boot harness audit_inventaris seed=snapshot (live.json)"],
        "jumlah_nama_koleksi_total": len(res_colls), "jumlah_terdaftar_registri": len(reg.COLLECTIONS), "jumlah_registri_aktif_non_deprecated": len(active),
        "jumlah_registri_deprecated": len(reg.COLLECTIONS) - len(active), "tidak_terdaftar_disebut_kode_non_tes": not_reg_code, "tidak_terdaftar_ditulis_app": unreg_written,
        "koleksi_ada_di_db_boot": len(LIVE["collections"]), "ada_di_db_boot_tapi_tak_terdaftar": live_unreg, "terdaftar_tapi_tak_ada_di_db_boot": reg_missing_live,
        "index_failures_setelah_boot": LIVE["index_failures"], "validator_catatan": LIVE["options_source"],
        "koleksi_arsip_turunan_dinamis": {"nama": [n + "_archive" for n in reg.RETENTION], "catatan": "ditulis services/archival_service.py lewat nama dinamis db[name+'_archive']; sah menurut core.collections.is_registered (ARCHIVE_SUFFIX) tetapi TIDAK ada di registri/ensure_indexes (tanpa index id unik) dan tidak ada di DB boot (belum ada retensi berjalan)."}, "hanya_disebut_di_tes": only_test, "noise_collection_scan_dibuang": {"jumlah": len(scan_noise), "catatan": "tests/collection_scan.py menghasilkan 'nama koleksi' dari pola regex/teks di skrip/seed (bukan nama koleksi valid); dibuang dengan filter ^[a-z_][a-z0-9_]*$"}, "perbandingan_dengan_collection_scan": scan_vs_mine,
        "uang_legal_definisi": "daftar eksplisit di tools/build_collections.py (UANG_LEGAL) — penilaian inventaris, bukan severity", "kategori_uang_legal": UANG_LEGAL_CAT,
        "catatan_index_aktual": "index aktual = mongomock index_information() setelah lifespan nyata (init_db→ensure_indexes→migrasi); perilaku mongomock bisa berbeda dari MongoDB 7 (mis. penamaan index, partialFilterExpression ditegakkan)."}
json.dump({"_meta": meta, "koleksi": res_colls}, open(f"{OUT}/collections.json", "w"), ensure_ascii=False, indent=1, default=repr)
print("koleksi", len(res_colls), "registri", len(reg.COLLECTIONS), "tidak terdaftar (non-tes)", not_reg_code, "ditulis app", unreg_written)
print("live", len(LIVE["collections"]), "live-unreg", live_unreg, "reg-not-live", len(reg_missing_live))
print("decl-vs-actual mismatches:", sum(1 for e in res_colls.values() if e["index_deklarasi_tak_ada_aktual"] or e["index_aktual_tak_dideklarasikan"]))
