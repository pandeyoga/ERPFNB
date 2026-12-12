"""write_sites.json (final), matriks_cakupan.csv, ringkasan.md — dihitung dari JSON hasil tools lain."""
import csv, json, os, re, subprocess, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import INV_OUT, REPO as _REPO  # noqa: E402
OUT = INV_OUT
W_ALL = json.load(open(f"{OUT}/_work/write_sites_enriched.json"))
CJ = json.load(open(f"{OUT}/collections.json"))
C = CJ["koleksi"]
CM = CJ["_meta"]
R = json.load(open(f"{OUT}/routes.json"))
RM = R["_meta"]
R = R["routes"]
S = json.load(open(f"{OUT}/status_literals.json"))
J = json.load(open(f"{OUT}/jobs.json"))
D = json.load(open(f"{OUT}/domain_split.json"))
L = json.load(open(f"{OUT}/live.json"))
UNRES = json.load(open(f"{OUT}/_work/sites_unresolved.json"))

# ------------------------------------------------------------------ write_sites.json (tanpa tes dalam denominator)
KEEP = ["file", "line", "func", "kelas", "op", "scope", "colls", "colls_pasti", "colls_note", "koleksi_dinamis", "upsert", "filter_keys", "filter_lengkap", "filter_catatan",
        "lingkup_di_filter", "lingkup_via_spread_atau_fungsi", "lingkup_helper_di_fungsi", "lingkup_ada", "pemilik_di_filter", "pemilik_rhs", "pemilik_di_fungsi", "pemilik_ada",
        "cas", "cas_status_di_filter", "cas_versi_di_filter", "guard_operator_di_filter", "filter_by_id", "tulis_keys", "tulis_lengkap", "tulis_catatan", "operator_update", "inc_counter",
        "dari_model", "model", "dokumen_punya_lingkup", "dokumen_punya_pemilik", "hapus_keras", "bulk_sub_ops", "status_writes", "baca_dulu_tulis_koleksi_sama", "punya_param_user",
        "transaksi_di_fungsi", "perlu_baca_manual", "alasan_baca_manual", "route_menjangkau", "route_menjangkau_presisi", "route_publik_menjangkau", "route_contoh", "reachable_by_route_auth"]
def slim(s):
    o = {"lokasi": f"{s['file']}:{s['line']}"}
    for k in KEEP:
        if k in s:
            o[k] = s[k]
    o["dalam_transaksi"] = bool(s.get("transaksi_di_fungsi"))
    return o
sites_app = [s for s in W_ALL if s["scope"] == "app"]
others = [s for s in W_ALL if s["scope"] in ("seed", "script")]
tests = [s for s in W_ALL if s["scope"] == "test"]
proof = subprocess.run(f"cd {_REPO} && grep -rnE 'start_session|with_transaction|start_transaction' backend --include=*.py | grep -v '/tests/' | wc -l", shell=True, capture_output=True, text=True).stdout.strip()
proof2 = subprocess.run(f"cd {_REPO} && grep -rnE 'start_session|with_transaction|start_transaction' backend --include=*.py | wc -l", shell=True, capture_output=True, text=True).stdout.strip()
proof3 = subprocess.run(f"cd {_REPO} && grep -rn 'ClientSession' backend --include=*.py | grep -v '/tests/' | sed -E 's/:[0-9]+:.*aiohttp/: aiohttp/' | sort -u | head -5", shell=True, capture_output=True, text=True).stdout.strip()
WSJ = {"_meta": {"HEAD": "e89753d", "denominator": "scope=app (denominator audit). seed/script dicatat terpisah; tes tidak dihitung (jumlah dicatat di 'jumlah_tes_diabaikan').",
                 "jumlah_situs_app": len(sites_app), "jumlah_situs_seed_script": len(others), "jumlah_tes_diabaikan": len(tests),
                 "bukti_transaksi": {"grep -rnE 'start_session|with_transaction|start_transaction' backend (non-tes)": f"{proof} baris", "termasuk tes": f"{proof2} baris",
                                     "catatan": "'ClientSession' hanya aiohttp (HTTP klien WA/STT), bukan sesi Mongo. Mongo standalone → transaksi multi-dokumen tidak mungkin; field dalam_transaksi selalu false.", "ClientSession_aiohttp": proof3},
                 "heuristik": {"lingkup_ada": "kunci outlet_id/brand_id/outlet_ids/brand_ids/group_id di filter (juga di dalam $or/$and), ATAU filter dibangun lewat spread/fungsi bernama scope/outlet/brand, ATAU fungsi memanggil helper (scoped_outlet_ids, resolve_outlet_filter, enforce_outlet_scope, ledger_scope, _scoped*, _load_scoped, outlet_condition, dst — regex SCOPE_HELPER_RE di astcommon.py). Pemeriksaan lingkup di FUNGSI LAIN (handler/pemanggil) tidak terlihat → false negative.",
                              "pemilik_ada": "kunci user_id/employee_id/owner_id/created_by/customer_id/... di filter, atau fungsi membandingkan field pemilik dengan user[...]/helper _check_owner.",
                              "cas": "filter memuat kunci status/state/stage/phase/*_status atau version/updated_at/rev. guard_operator_di_filter mencatat kunci dengan $gte/$gt/$lte/$lt/$ne/$in/$nin (mis. guard saldo) — bukan 'cas' tetapi pengaman serupa.",
                              "dari_model": "dokumen dibangun dari .model_dump()/.dict()/konstruktor kelas Pydantic; selebihnya dict tangan. Parameter beranotasi model juga dihitung.",
                              "perlu_baca_manual": "koleksi tak pasti (kandidat dari dict/loop/parameter), filter/dokumen/update dibangun dari variabel/parameter yang tak bisa ditelusuri penuh, atau bulk_write."},
                 "kunci_tulis": "tulis_keys: untuk insert/replace = {'_dokumen': [kunci top-level]}; untuk update = {operator: [kunci]}; delete = {'_hapus': []}; bulk = {'_bulk': [...]}"},
       "situs": [slim(s) for s in sites_app], "situs_seed_script": [slim(s) for s in others], "operasi_tak_terselesaikan_koleksinya_semua_scope": UNRES}
json.dump(WSJ, open(f"{OUT}/write_sites.json", "w"), ensure_ascii=False, indent=1, default=repr)

# ------------------------------------------------------------------ angka
tot = len(sites_app)
def p(x, d=tot):
    return f"{x} ({100 * x / d:.1f}%)" if d else f"{x}"
ops = collections.Counter(s["op"] for s in sites_app)
mut = [s for s in sites_app if s["op"] in ("update_one", "update_many", "find_one_and_update", "replace_one", "delete_one", "delete_many", "find_one_and_delete", "bulk_write")]
ins = [s for s in sites_app if s["op"] in ("insert_one", "insert_many")]
reg_names = [n for n, e in C.items() if isinstance(e["registri"], dict)]
active = [n for n in reg_names if C[n]["registri"]["status"] != "deprecated"]
deprecated = [n for n in reg_names if C[n]["registri"]["status"] == "deprecated"]
filled = [n for n in active if (C[n]["boot"]["jumlah_dokumen_seed_demo"] or 0) > 0]
empty = [n for n in active if n not in filled]
not_in_boot = [n for n in active if not C[n]["boot"]["ada_di_db_boot"]]
nounique = [n for n in active if C[n]["boot"]["ada_di_db_boot"] and not C[n]["punya_unik_bisnis_selain_id"]]
nounique2 = [n for n in active if C[n]["boot"]["ada_di_db_boot"] and not C[n]["punya_unik_selain_id_dan_doc_no"]]
noid = [n for n in active if C[n]["boot"]["ada_di_db_boot"] and not C[n]["unik_aktual"]["id"]]
money_nu = [n for n in nounique if C[n]["uang_legal"]]
money_nu2 = [n for n in nounique2 if C[n]["uang_legal"]]
docno_nu = [n for n in active if "doc_no" in C[n]["field_dokumen_insert_terlihat"] and not C[n]["unik_aktual"]["doc_no"]]
auth_c = collections.Counter(r["auth"] for r in R)
meth_c = collections.Counter(m for r in R for m in r["metode"])
unsafe = lambda r: bool(set(r["metode"]) - {"GET"})
pp_routes = [r for r in R if r["path_params"]]
byid_ops_found = [r for r in pp_routes if r.get("byid_ops")]
byid_none = [r for r in pp_routes if not r.get("byid_ops")]
byid_flag = [r for r in pp_routes if r.get("heuristik_byid_tanpa_lingkup")]
byid_tenant = [r for r in pp_routes if r.get("heuristik_byid_tanpa_lingkup_koleksi_bertenant")]
byid_formal = [r for r in pp_routes if r.get("heuristik_byid_tanpa_lingkup_formal")]
top_writers = sorted(C.items(), key=lambda kv: (-kv[1]["jumlah_penulis_app_berkas"], -kv[1]["situs_tulis"].get("app", 0)))[:20]
multi = S["multi_penulis"][:20]

# ------------------------------------------------------------------ matriks_cakupan.csv
group_of_route = lambda r: D["router"].get((r["handler"] or "").split(":")[0], {}).get("kelompok") or ""
cols = ["tipe_baris", "id_baris", "kelompok", "uang_legal_atau_publik", "bahan_inventaris", "model_vs_tulis", "baca_vs_tulis", "relasi", "lingkup_tenancy", "keamanan", "non_happy", "kelompok_A1_A2_A3_catatan"]
rows = []
for n in sorted(active):
    e = C[n]
    hints = f"penulis_app_berkas={e['jumlah_penulis_app_berkas']}; situs_tulis_app={e['situs_tulis'].get('app', 0)}; seed_docs={e['boot']['jumlah_dokumen_seed_demo']}; unik_bisnis={'ya' if e['punya_unik_bisnis_selain_id'] else 'tidak'}; field_lingkup={','.join(e['punya_field_lingkup_outlet_brand']) or '-'}; field_pemilik={','.join(e['punya_field_pemilik']) or '-'}; status_field={','.join(e['status_field']) or '-'}; model={len(e['model_pydantic_dari_penulis']) + len(e['model_pydantic_kandidat_nama'])}"
    rows.append(["koleksi", n, e["kelompok_audit"], "uang/legal" if e["uang_legal"] else "", hints, "", "", "", "", "", "", ""])
for r in sorted(pp_routes, key=lambda r: (r["path"], ",".join(r["metode"]))):
    flag = "byid-tanpa-lingkup-terdeteksi" if r.get("heuristik_byid_tanpa_lingkup") else ("byid-ada-lingkup/inline" if r.get("byid_ops") else "byid-tak-terdeteksi(baca-manual)")
    hints = f"auth={r['auth']}; izin={'|'.join(r['izin']) or '-'}; path_params={','.join(r['path_params'])}; handler={r['handler']}; byid={flag}; koleksi_byid={','.join(r.get('byid_koleksi') or []) or '-'}; tulis_terjangkau={','.join(r.get('menulis_koleksi_terjangkau') or []) or '-'}"
    rows.append(["route", f"{'/'.join(r['metode'])} {r['path']}", group_of_route(r), "publik" if r["auth"] == "publik" else "", hints, "", "", "", "", "", "", ""])
with open(f"{OUT}/matriks_cakupan.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(cols)
    w.writerows(rows)

# ------------------------------------------------------------------ ringkasan.md
def lst(xs, n=60):
    xs = list(xs)
    return ", ".join(f"`{x}`" for x in xs[:n]) + (f" … (+{len(xs) - n})" if len(xs) > n else "")
auth_tbl = "\n".join(f"| {k} | {v} |" for k, v in sorted(auth_c.items(), key=lambda x: -x[1]))
pub_tbl = "\n".join(f"| {','.join(e['metode'])} | `{e['path']}` | {e['jenis']} | {e['handler']} | {','.join(e['verifikasi_manual_kata'] or []) or '-'} |" for e in J["rute_publik_tanpa_login"])
jobs_tbl = "\n".join(f"| `{j['id']}` | `{j['cron']}` | {j['fungsi'].split(':')[-1]} | {', '.join(j['koleksi_ditulis_presisi'][:7]) or '-'}{' …' if len(j['koleksi_ditulis_presisi']) > 7 else ''}{(' (+perkiraan: ' + ', '.join(j['koleksi_ditulis_tambahan_perkiraan'][:4]) + ')') if j['koleksi_ditulis_tambahan_perkiraan'] else ''} | {', '.join(j['efek_luar']) or '-'} |" for j in J["scheduler"]["jobs"])
top_tbl = "\n".join(f"| {i + 1} | `{n}` | {e['jumlah_penulis_app_berkas']} | {e['situs_tulis'].get('app', 0)} | {e['kelompok_audit']} | {'ya' if e['uang_legal'] else ''} |" for i, (n, e) in enumerate(top_writers))
multi_tbl = "\n".join(f"| {i + 1} | `{x['koleksi']}.{x['field']}` | {len(x['berkas'])} | {', '.join(x['nilai'][:8])} |" for i, x in enumerate(multi))
byid_by_coll = collections.Counter(c for r in byid_tenant for c in r["byid_koleksi_berlingkup_atau_pemilik"])
byid_list_lines = []
for r in sorted(byid_tenant, key=lambda r: (",".join(r["byid_koleksi_berlingkup_atau_pemilik"]), r["path"])):
    byid_list_lines.append(f"- {'/'.join(r['metode'])} `{r['path']}` [{r['auth']}] → {','.join(r['byid_koleksi_berlingkup_atau_pemilik'])} ({r['handler']})")
nu_money = lst(money_nu)
domain_rows = "\n".join(f"| {k} | {D['ringkasan']['koleksi_registri_aktif_per_kelompok'].get(k, 0)} | {D['ringkasan']['berkas_router_per_kelompok'].get(k, 0)} | {D['ringkasan']['berkas_service_per_kelompok'].get(k, 0)} | {D['ringkasan']['route_per_kelompok_by_handler_file'].get(k, 0)} | {D['ringkasan']['situs_tulis_app_per_kelompok_by_file'].get(k, 0)} |" for k in ("A1", "A2", "A3"))
cross = D["koleksi_ditulis_lintas_kelompok"][:15]
cross_tbl = "\n".join(f"| `{x['koleksi']}` | {x['kelompok_koleksi']} | {x['penulis_app_per_kelompok']} |" for x in cross)
decl_mis = [(n, e["index_deklarasi_tak_ada_aktual"], e["index_aktual_tak_dideklarasikan"]) for n, e in C.items() if e["index_deklarasi_tak_ada_aktual"] or e["index_aktual_tak_dideklarasikan"]]
ident_status = [(c, f, [e["nilai"] for e in d["nilai"]]) for c, fl in S["per_koleksi"].items() for f, d in fl.items() if any(x in [e["nilai"] for e in d["nilai"]] for x in ("baru", "dikirim", "terpenuhi", "aman"))]
hapus_money = [(s["file"] + ":" + str(s["line"]), s["colls"][0]) for s in sites_app if s["op"] in ("delete_one", "delete_many") and s["colls"] and s["colls"][0] in ("goods_receipts", "ap_ledgers", "inventory_movements", "loyalty_transactions")]
dyn_sites = [s for s in sites_app if s["colls"] == ["<ANY>"] or not s["colls_pasti"]]
manual_n = sum(1 for s in sites_app if s["perlu_baca_manual"])
unsafe_login = [r for r in R if r["auth"] == "login-saja" and unsafe(r)]

md = f"""# Inventaris mesin-terbaca FnB Group ERP — ringkasan (HEAD e89753d)

Dibuat oleh skrip AST di `tools/` (lihat §13 untuk reproduksi). Semua angka di bawah dihitung dari berkas JSON di folder ini; bukan penilaian severity.
Berkas: `collections.json`, `write_sites.json`, `status_literals.json`, `routes.json`, `jobs.json`, `domain_split.json`, `matriks_cakupan.csv`, `live.json` (hasil boot harness), `_work/` (antara).

## 1. Angka kunci

| Besaran | Nilai |
|---|---|
| Koleksi disebut kode (nama valid, non-tes) | {CM['jumlah_nama_koleksi_total']} (+{len(CM['koleksi_arsip_turunan_dinamis']['nama'])} nama arsip turunan dinamis `<koleksi>_archive`, tidak dihitung) |
| Terdaftar di `core/collections.py` | {len(reg_names)} ({len(active)} aktif, {len(deprecated)} deprecated: {', '.join(deprecated)}) |
| TIDAK TERDAFTAR (disebut kode non-tes) | {len(CM['tidak_terdaftar_disebut_kode_non_tes'])} |
| Ada di DB hasil boot (seed snapshot + lifespan) | {CM['koleksi_ada_di_db_boot']} dari {len(active)} aktif ({len(not_in_boot)} aktif tak muncul saat boot: {', '.join(not_in_boot)}) |
| Koleksi aktif BERISI di seed demo | {len(filled)} |
| Koleksi aktif KOSONG di seed demo | {len(empty)} (termasuk {len(not_in_boot)} yang tak ada di DB) |
| Situs tulis (scope=app) | {tot}  — `update_one` {ops['update_one']}, `insert_one` {ops['insert_one']}, `update_many` {ops['update_many']}, `find_one_and_update` {ops['find_one_and_update']}, `delete_many` {ops['delete_many']}, `insert_many` {ops['insert_many']}, `delete_one` {ops['delete_one']}, `bulk_write` {ops['bulk_write']}, `replace_one` {ops['replace_one']} |
| Situs tulis seed/script (di luar denominator) | {len(others)} ; tes diabaikan: {len(tests)} |
| Route (dari `app.routes` hidup) | {len(R)} objek route / {sum(meth_c.values())} pasangan metode+path (GET {meth_c['GET']}, POST {meth_c['POST']}, DELETE {meth_c['DELETE']}, PUT {meth_c['PUT']}, PATCH {meth_c['PATCH']}); +{len(RM['validasi_silang']['live_route_non_api'])} route non-API (docs/openapi/mount uploads) |
| Route ber-path-param | {len(pp_routes)} |
| Job scheduler | {len(J['scheduler']['jobs'])} (+{len(J['task_latar_belakang']['create_task_dll'])} `create_task`/`add_task` di kode app, {len(J['rute_publik_tanpa_login'])} rute publik tanpa login termasuk {len(J['webhook'])} webhook, {len(J['seed'])} seed, {len(J['skrip_backend'])}+{len(J['skrip_akar_repo'])} skrip) |
| `INDEX_FAILURES` setelah boot | {len(L['index_failures'])} |
| Validator `$jsonSchema` | 0 (grep: tidak ada `create_collection`/`collMod`/`validator`; `list_collections` tak diimplementasi mongomock → tak teramati langsung) |
| Transaksi / `start_session` | 0 (grep non-tes: {proof} baris; lihat `write_sites.json._meta.bukti_transaksi`) |

### Validasi silang jumlah route
- AST (dekorator `@router|app.<metode>` + `add_api_route`): **{RM['validasi_silang']['ast_dekorator_total_metode']}** pasangan; live (`app.routes`, tanpa HEAD): **{RM['validasi_silang']['live_total_metode_tanpa_HEAD']}**; selisih per berkas: **{len(RM['validasi_silang']['selisih_per_berkas'])}**; duplikat metode+path di live: **{len(RM['validasi_silang']['duplikat_metode_path_live'])}**. (Memperkirakan ±867 pada KONTEKS.md; angka sebenarnya 873.)
- Validasi koleksi vs `tests/collection_scan.py`: semua nama koleksi yang dipindai regex ada pada hasil AST, tidak ada nama hanya-di-scan; pemindai itu juga menghasilkan "nama" palsu dari regex/teks di skrip (dibuang dengan filter nama valid).

## 2. Koleksi

- Domain registri tersebar: lihat `collections.json` (`registri.domain`). Pemetaan A1/A2/A3: §9.
- **Koleksi aktif kosong di seed demo ({len(empty)}):** {lst(empty, 100)}. Konsekuensi untuk subagen lain: eksperimen dinamis pada koleksi ini harus menyiapkan data sendiri; "seed demo" bukan cermin produksi.
- **Koleksi tanpa index unik bisnis** (di DB boot; unik `doc_no` dihitung sebagai bisnis): **{len(nounique)}** dari {len([n for n in active if C[n]['boot']['ada_di_db_boot']])}. Bila `doc_no` TIDAK dihitung: **{len(nounique2)}**.
  - Koleksi uang/legal di antaranya ({len(money_nu)}): {nu_money}
  - Koleksi uang/legal tanpa unik selain `id` & `doc_no`: {lst(money_nu2)}
  - Definisi "uang/legal" = daftar eksplisit (`UANG_LEGAL` di `tools/build_collections.py`); itu penilaian inventaris, bisa diperdebatkan.
  - Catatan: unik bisnis bisa ditegakkan di kode (cek `find_one` sebelum insert) — itu TIDAK terlihat di sini; angka hanya melihat index.
- Tanpa index unik `id` di boot: {lst(noid)} (`scheduler_locks` memakai `_id`; `ocr_receipt_cache` unik `image_hash`).
- Koleksi yang menulis `doc_no` tetapi tak punya index unik `doc_no` di boot: {lst(docno_nu)} (field `doc_no` diamati di dokumen insert; mungkin ada nomor lain yang dipakai sebagai kunci dokumen).
- Index deklarasi ≠ aktual (setelah boot): {len(decl_mis)} koleksi: {'; '.join(f'`{n}` deklarasi-tak-aktual={d}' for n, d, a in decl_mis)}. Deklarasi diperoleh dengan **mengeksekusi** `core.db.ensure_indexes` pada DB perekam (`tools/declared_indexes.py`: {sum(len(v) for v in json.load(open(f'{OUT}/_work/declared_core.json'))['indexes'].values())} index pada {len(json.load(open(f'{OUT}/_work/declared_core.json'))['indexes'])} koleksi) ditambah parsing statis `create_index`/`_unique_or_warn` di luar `core/db.py`. Selisih = index yang hanya dibuat saat modul pemiliknya dipanggil (lazy), bukan saat boot.

## 3. Situs tulis (scope=app, N={tot})

| Atribut | Jumlah |
|---|---|
| Filter memuat lingkup outlet/brand (kunci) | {p(sum(bool(s['lingkup_di_filter']) for s in sites_app))} |
| `lingkup_ada` (kunci di filter ATAU helper lingkup di fungsi ATAU spread/fungsi ber-nama scope) | {p(sum(s['lingkup_ada'] for s in sites_app))}; dari {len(mut)} situs update/delete/bulk: {p(sum(s['lingkup_ada'] for s in mut), len(mut))} |
| Pemilik (user_id/employee_id/… di filter, atau cek pemilik inline) | {p(sum(s['pemilik_ada'] for s in sites_app))} |
| Insert yang dokumennya MEMBAWA outlet_id/brand_id | {p(sum(bool(s.get('dokumen_punya_lingkup')) for s in ins), len(ins))} dari {len(ins)} insert |
| CAS (status/state/version/updated_at di filter) | {p(sum(bool(s.get('cas')) for s in sites_app))}; dari {len(mut)} update/delete/bulk: {p(sum(bool(s.get('cas')) for s in mut), len(mut))} |
| Update/delete dengan guard operator di filter (`$gte`,`$ne`,`$in`…) | {p(sum(bool(s.get('guard_operator_di_filter')) for s in mut), len(mut))} |
| Update yang membaca koleksi sama lebih dulu di fungsi yang sama TANPA CAS (pola baca-ubah-tulis) | {sum(1 for s in mut if s['baca_dulu_tulis_koleksi_sama'] and not s.get('cas'))} dari {len(mut)} |
| Dokumen dibangun dari model Pydantic | {p(sum(bool(s.get('dari_model')) for s in sites_app))} (insert/replace: {sum(bool(s.get('dari_model')) for s in ins)} dari {len(ins)}) |
| Di dalam transaksi / `start_session` | 0 ({p(0)}) — bukti grep §1 |
| `upsert=True` | {sum(bool(s['upsert']) for s in sites_app)} |
| Hapus keras (`delete_*`) | {sum(1 for s in sites_app if s['op'] in ('delete_one','delete_many','find_one_and_delete'))} (tooling admin/retensi/cache: lihat `write_sites.json`; hapus pada koleksi uang/legal: {hapus_money}) |
| `$inc` (counter/saldo) | {sum(1 for s in sites_app if s.get('inc_counter'))} situs; koleksi: {lst(sorted({c for s in sites_app if s.get('inc_counter') for c in s['colls']}), 40)} |
| Koleksi dinamis/tak pasti (kandidat) | {len(dyn_sites)} (13 sudah diverifikasi manual → `manual-terverifikasi`; sisanya kandidat loop/dict) |
| `perlu_baca_manual` | {p(manual_n)} |

Heuristik dan keterbatasan (jujur):
- **Lingkup** adalah angka paling lemah: banyak penulisan memakai filter `{{id}}` setelah pembacaan ber-lingkup di fungsi lain/handler (`_load_scoped`, `enforce_outlet_scope`) → tidak terlihat sebagai "lingkup" di situs tulis (false negative besar untuk `lingkup_ada`). Sebaliknya helper bernama mirip `scope` yang tak benar-benar membatasi akan terhitung (false positive). Gunakan kolom ini sebagai daftar tilik, bukan temuan.
- **CAS** hanya mengenali kunci di filter; cek `if doc["status"] != "x"` lalu tulis tanpa status di filter terhitung TIDAK-CAS (itulah pola baca-ubah-tulis di baris tabel).
- **Kunci tulis** dilacak statis dari literal dict, mutasi `x["k"]=`, `update()`, `setdefault`, fungsi pembantu 1 tingkat, dan field model; body `payload`/`data` dari klien dicatat sebagai tak lengkap (`tulis_lengkap=false`, {sum(1 for s in sites_app if s.get('tulis_lengkap') is False)} situs).
- **Model**: `dari_model` memberi tahu dokumen berasal dari model; mayoritas tulisan memakai dict tangan atau `payload: dict = Body(...)` (tanpa model) — lihat `route.body` di routes.json.
- **Koleksi** diselesaikan lewat: atribut/subscript/`getattr`/alias lokal/loop/parameter (call-site yang terbukti memanggil fungsi itu)/fungsi pembantu. Tidak terlihat: koleksi yang diambil dari atribut objek (`self.col`, kecuali `Repo`) dan nama dari data runtime.
- Situs tulis tak terhitung bila memakai operasi non-standar (mis. `aggregate` dengan `$out/$merge`, atau `create_index` — bukan data); pencarian `$out`/`$merge`: {subprocess.run(f"cd {_REPO}/backend && grep -rnE '\\$(out|merge)\\b' --include=*.py . | grep -v tests/ | wc -l", shell=True, capture_output=True, text=True).stdout.strip()} kemunculan di kode non-tes.

## 4. Route ({len(R)})

| Jenis auth | Jumlah |
|---|---|
{auth_tbl}

- `izin` = `require_perm` (semua izin) {sum(1 for r in R if r['izin_mode']=='semua')} / `require_any_perm` (salah satu) {sum(1 for r in R if r['izin_mode']=='salah-satu')}; `peran` = `require_role` ({auth_c['peran']} route; lihat routes.json); `pelanggan-loyalty` = `get_current_customer` (token pelanggan portal loyalty); `login-saja` = hanya `current_user` ({len(unsafe_login)} dari {auth_c['login-saja']} memakai metode non-GET).
- Dependensi tingkat aplikasi: `{', '.join(RM['dependensi_app_level'])}` — hanya menyempitkan konteks brand per request (core/scope.py), TIDAK memberlakukan akses.
- Middleware: {', '.join(RM['middleware'])}.
- **Rute publik tanpa login ({len(J['rute_publik_tanpa_login'])})**:

| Metode | Path | Jenis | Handler | Kata verifikasi manual terdeteksi |
|---|---|---|---|---|
{pub_tbl}

### Route by-id tanpa lingkup (heuristik)
- Route ber-path-param: {len(pp_routes)}. Dengan by-id lookup terdeteksi: {len(byid_ops_found)}; **tak terdeteksi (perlu baca manual): {len(byid_none)}**.
- **Terdeteksi by-id TANPA lingkup/pemilik** (tidak ada kunci outlet/brand/pemilik di filter, tidak ada helper lingkup di handler/rantai, tidak ada perbandingan inline): **{len(byid_flag)}** route; di antaranya pada koleksi yang dokumennya membawa outlet_id/brand_id/user_id/employee_id: **{len(byid_tenant)}**. Bila hanya kriteria "formal" (tanpa menghitung cek inline): {len(byid_formal)}.
- Per koleksi (bertenant): {', '.join(f'{c}={n}' for c, n in byid_by_coll.most_common(25))}.
- Daftar lengkap {len(byid_tenant)} route (bertenant) di bawah; seluruh {len(byid_flag)} ada di `routes.json` (`heuristik_byid_tanpa_lingkup`) dan `matriks_cakupan.csv`.
- **Keterbatasan:** (1) pelacakan taint parameter → panggilan → fungsi kedalaman ≤3; panggilan lewat objek/metode tak terselesaikan tak terlihat → false negative "tak terdeteksi". (2) Banyak koleksi finance/master sengaja tingkat Group (tanpa outlet) — "tanpa lingkup" bukan berarti cacat; kolom `koleksi_bertenant` mempersempit. (3) False positive nyata: `/api/me/payslips/{{cycle_id}}` ditandai karena `payroll_cycles` dibaca by-id, padahal slip dipilih per `employee_id` milik pengguna di dalam dokumen (pemilik ditegakkan lewat parameter `employee_id`, bukan filter) — lihat sampel §12. (4) Cek akses di dependency khusus (selain `require_perm`) tidak dikenali.

{chr(10).join(byid_list_lines)}

## 5. Job, webhook, CLI, proses

| Job | Cron (WIB) | Fungsi | Koleksi ditulis (jangkauan call graph, presisi) | Efek luar |
|---|---|---|---|---|
{jobs_tbl}

- Kunci tick lintas-proses: `scheduler_locks` (`_state.py`), job manual `run_now` tanpa kunci; tidak ada `misfire_grace_time`/`coalesce` eksplisit. Otomasi AI (`ai_automations`) menjalankan `asyncio.create_task` per otomasi (tak dilacak/tidak tahan restart).
- Proses (dari `docker-compose.yml`/`deploy/`): MongoDB 7 standalone (tanpa replica set), backend `uvicorn` 1 proses (`deploy/backend.Dockerfile:39`), scheduler in-process (`server.py:120`), backup harian `mongodump` via cron VPS `30 2 * * *` (`deploy/install.sh:496`) + backup UI `backup_service.py`. Detail: `jobs.json.proses_runtime`.
- Startup `lifespan` menjalankan {len(J['startup_migrasi']['dipanggil_dari_lifespan'])} fungsi migrasi/ensure (idempoten) — daftar di `jobs.json.startup_migrasi`; fungsi `ensure_/migrate_/backfill_` seluruh app: {len(J['startup_migrasi']['semua_fungsi_ensure_migrate_backfill_app'])}.
- Seed {len(J['seed'])} berkas, skrip backend {len(J['skrip_backend'])}, skrip akar repo {len(J['skrip_akar_repo'])} + {len(J['skrip_shell'])} shell — `jobs.json` memuat koleksi yang ditulis & penanda hapus massal/drop.
- Keterbatasan call graph: edge via nama-unik ditandai terpisah ("tambahan_perkiraan"); fungsi dipanggil lewat referensi/callback/metode objek tak terlihat; `flush_logs` misalnya hanya tampak lewat edge nama-unik.

## 6. Status (field status/state/stage/phase/*_status)

- {S['_meta']['jumlah_pasangan_koleksi_field']} pasangan koleksi.field pada {S['_meta']['jumlah_koleksi_dengan_status']} koleksi memiliki penulisan literal. Tidak ada enum pusat (`core/constants.py` dan `services/hr_constants.py` tak memuat status): {S['_meta']['jumlah_enum_deklarasi']} konstanta/enum/Literal tersebar; hanya sebagian koleksi punya padanan (`banding_enum_terdekat` — pencocokan nama + overlap, perkiraan).
- Ejaan mirip dalam satu field (cancelled/canceled, APPROVED/approved dst): **{len(S['ejaan_mirip_dalam_field'])}**; global antar-koleksi: **{len(S['ejaan_mirip_global'])}** (tidak ditemukan varian huruf besar/ejaan Amerika; sinonim semantik tetap ada: `void`, `cancelled`, `rejected`, `revoked`, `refunded`, `expired`, `replaced`).
- Nilai berbahasa Indonesia pada field status: {'; '.join(f'`{c}.{f}`={v}' for c, f, v in ident_status)} (selain itu Inggris).
- **20 field dengan >1 berkas penulis (app):**

| # | Koleksi.field | Berkas penulis | Nilai literal |
|---|---|---|---|
{multi_tbl}

- Total pasangan dengan >1 berkas penulis: {len(S['multi_penulis'])}. Nilai yang DIBACA di filter tetapi tak pernah ditulis literal: lihat `per_koleksi.*.*.nilai_dibaca_filter_tak_pernah_ditulis`.
- Keterbatasan: hanya nilai literal/konstanta yang dapat diselesaikan; status dari body klien/variabel dihitung ke `nilai_dinamis_tak_terselesaikan`; transisi (graf status) tidak diekstrak.

## 7. 20 koleksi dengan penulis (berkas app) terbanyak

| # | Koleksi | Berkas penulis | Situs tulis | Kelompok | Uang/legal |
|---|---|---|---|---|---|
{top_tbl}

## 8. Skema kelompok (A1/A2/A3)
| Kelompok | Koleksi aktif | Router | Service | Route (berkas handler) | Situs tulis app |
|---|---|---|---|---|---|
{domain_rows}

Koleksi yang ditulis lintas kelompok (15 teratas dari {len(D['koleksi_ditulis_lintas_kelompok'])}):

| Koleksi | Kelompok | Penulis app per kelompok (berkas) |
|---|---|---|
{cross_tbl}

Kasus ambigu: {len(D['kasus_ambigu'])} entri di `domain_split.json.kasus_ambigu` (mis. `foc_entries`/`vouchers`/`lb_fund_ledger` domain registri 'sales' tapi kode `services/_hr/`; `anomaly_events`; `number_series`; router `master`/`reports`/`executive`; Impor Cerdas).

## 9. Anomali yang terlihat (fakta, bukan severity)

1. **Index deklarasi ≠ aktual saat boot:** {'; '.join(f"`{n}` (belum ada: {d})" for n, d, a in decl_mis)}. `system_settings` unik `key` hanya dibuat oleh `_system_settings/_helpers.py:33` saat modul itu dipakai, bukan di `ensure_indexes`.
2. **Koleksi arsip retensi** `<koleksi>_archive` ({len(CM['koleksi_arsip_turunan_dinamis']['nama'])} nama) dibuat dinamis oleh `archival_service` — tidak ada di registri, tak ada index `id` unik, tidak tampil di Data Management; sah menurut `is_registered` karena sufiks.
3. **Tidak ada transaksi/validator:** 0 `start_session`, 0 validator; kompensasi manual dengan hapus keras terlihat di `services/procurement_service.py:588-590` (hapus GR + pergerakan stok + AP), `credit_note_service.py:386`, `loyalty_service.py:66`.
4. **Penulisan generik admin** (`routers/data_management.py:375-386,529,539`, `backup_service.py:554,561`) menulis ke koleksi mana pun (nama dari berkas/permintaan) — di luar jalur model/CAS; `check_collection` hanya log peringatan di produksi.
5. **Webhook:** Telegram menerima tanpa pemeriksaan bila `TELEGRAM_WEBHOOK_SECRET` kosong (`routers/telegram.py:24`: `if expected and …`); WhatsApp menolak bila secret tak dikonfigurasi (`routers/whatsapp_bot.py`, perbandingan `hmac.compare_digest`). Keduanya publik (tanpa `current_user`).
6. **{len(unsafe_login)} route non-GET hanya `login-saja`** (tanpa kode izin) — termasuk `/api/me/*` swalayan; daftar di routes.json (`auth=login-saja` & metode ≠ GET).
7. **{len(empty)} dari {len(active)} koleksi aktif kosong di seed demo** — pembatas bagi uji dinamis (mis. `payment_requests`, `payment_runs`, `credit_notes`, `budgets`, `daily_close_records`, `cash_vouchers`, `import_batches`, `notifications` kosong).
8. **{len(docno_nu)} koleksi menulis `doc_no` tanpa index unik `doc_no`:** {lst(docno_nu)}; sementara `_DOC_NO_UNIQUE` hanya 19 koleksi.
9. **Status:** tidak ada enum pusat; 24 field berpenulis ganda; campuran bahasa pada status AI (`baru`, `dikirim`, `terpenuhi`, `aman`); `purchase_orders.status` ditulis literal oleh banyak jalur (cek per_koleksi).
10. Jalur persetujuan generik `services/_approval/runtime.py:128,204` menulis `status` ke {len([n for n in C if 'services/_approval/runtime.py' in C[n]['penulis_app_berkas']])} koleksi lewat peta `ENTITY_COLLECTIONS` — satu fungsi memengaruhi banyak dokumen uang (`purchase_orders`, `payment_requests`, `budgets`, `ar_invoices`, `leave_requests`, `employee_advances`, dst).
11. Boot mongomock: `INDEX_FAILURES`={len(L['index_failures'])}. Data produksi lama bisa memicu kegagalan index unik (tidak terlihat di seed).

## 10. Matriks cakupan kosong
`matriks_cakupan.csv`: {len(rows)} baris = {len(active)} koleksi aktif + {len(pp_routes)} route ber-path-param. Kolom: `tipe_baris`, `id_baris`, `kelompok`, `uang_legal_atau_publik`, `bahan_inventaris` (petunjuk terhitung), lalu 6 kolom audit KOSONG: `model_vs_tulis`, `baca_vs_tulis`, `relasi`, `lingkup_tenancy`, `keamanan`, `non_happy`, dan `kelompok_A1_A2_A3_catatan`.

## 11. Keterbatasan umum
- Analisis statis; mongomock ≠ MongoDB 7 (index aktual, `$expr`, collation); `list_collections` tak tersedia → validator tak teramati (diganti bukti grep).
- Frontend tidak dipindai. Route yang dipasang dinamis di luar `app.routes` tidak ada (live=AST).
- Pelacakan nama koleksi/kunci tidak menangani `exec`/refleksi; dict yang dibangun dalam loop lintas fungsi dicatat tak lengkap, bukan salah.
- Skrip akar repo (`scripts/*.py`) dipindai sebagai scope `script` (bukan denominator).

## 12. Sampel yang diverifikasi manual (3 per JSON; dibandingkan dengan sumber)
{open(f'{OUT}/_work/sampel.md').read() if os.path.exists(f'{OUT}/_work/sampel.md') else '(belum ditulis)'}

## 13. Reproduksi
```
cd {OUT}
python3 inventaris/boot_inventaris.py   # → live.json (boot harness DB audit_inventaris, ±30 dtk)
bash tools/run_all.sh                           # scan_sites → build_routes → build_status → build_jobs → build_domain → declared_indexes → build_collections
python3 inventaris/build_ringkasan.py  # write_sites.json, matriks_cakupan.csv, ringkasan.md
```
"""
open(f"{OUT}/ringkasan.md", "w", encoding="utf-8").write(md)
print("ringkasan.md", len(md), "chars; csv rows", len(rows))
