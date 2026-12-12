#!/usr/bin/env python3
"""G14 — batas ukuran PR jalur uang, plus peringatan G13 (modul inti uang diubah tanpa menyebut ADR-nya).

Audit data 2026-12-12 P1-18 (L-23, R1-19; KP-13: "PR jalur uang dibatasi ukuran"). PR raksasa (ratusan berkas, puluhan
ribu baris) tidak bisa ditinjau manusia; pola lintas berkas (transisi tanpa CAS, posting yang ditelan) lolos.

Pemakaian:
    python3 scripts/audit_data/pr_size.py --base origin/main             # lokal: branch ini vs main (merge-base)
    python3 scripts/audit_data/pr_size.py --base "$GITHUB_SHA^1" --head "$GITHUB_SHA"   # CI pull_request (merge commit)

Aturan (konfigurasi di scripts/audit_data/gates.py: PR_UANG_PATHS, PR_BATAS_BERKAS, PR_BATAS_BARIS, MODUL_INTI_UANG):
1. Dihitung hanya berkas di PR_UANG_PATHS (layanan/route uang, pajak, payroll, persediaan, transaksi); tes & dokumen
   tidak dihitung. Baris = tambah + hapus; rename dihitung sebagai perubahan isinya saja.
2. > PR_BATAS_BERKAS berkas ATAU > PR_BATAS_BARIS baris → GAGAL (exit 1): pecah PR per alur/temuan.
3. Pengecualian (hanya PERINGATAN): label PR `ukuran-pr-disetujui` (env PR_LABELS, dipasang peninjau manusia; jalankan
   ulang job setelah memberi label), ATAU ADR di docs/adr/ yang diubah PR ini memuat baris
   "Pengecualian ukuran PR: <alasan>" (mis. migrasi mekanis yang memang besar).
4. G13: berkas MODUL_INTI_UANG yang berubah → PERINGATAN bila deskripsi PR (env PR_BODY) tidak menyebut ADR yang
   mengaturnya (mis. "ADR-0002") dan PR tidak mengubah ADR apa pun. Tidak menggagalkan job.
Exit: 0 lulus / peringatan · 1 melebihi batas tanpa pengecualian · 2 diff tidak bisa dihitung.
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import os
import re
import subprocess
import sys


def _gates():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location("_audit_gates_pr", os.path.join(here, "gates.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


G = _gates()


def matches(path: str, patterns) -> bool:
    for pat in patterns:
        if pat.endswith("/"):
            if path.startswith(pat):
                return True
        elif path == pat or fnmatch.fnmatchcase(path, pat):
            return True
    return False


def numstat(base: str, head: str, cwd: str) -> list[tuple[int, int, str]]:
    """[(baris tambah, baris hapus, path)] perubahan merge-base(base, head)..head. Berkas biner = 0 baris."""
    out = subprocess.run(["git", "diff", "--numstat", "-z", "-M", f"{base}...{head}"], cwd=cwd, capture_output=True,
                         check=True).stdout.decode("utf-8", "replace")
    rows, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        rec = parts[i]
        if not rec:
            i += 1
            continue
        added, deleted, path = (rec.split("\t", 2) + ["", ""])[:3]
        if path == "":  # rename/copy: "a\td\t" lalu path lama, path baru
            path = parts[i + 2] if i + 2 < len(parts) else ""
            i += 3
        else:
            i += 1
        a = int(added) if added.isdigit() else 0
        d = int(deleted) if deleted.isdigit() else 0
        rows.append((a, d, path))
    return rows


def evaluate(rows, *, labels=(), body: str = "", adr_texts: dict | None = None, adr_index: dict | None = None,
             max_files: int | None = None, max_lines: int | None = None) -> dict:
    """Logika murni (diuji tanpa git). `adr_texts` = {path ADR yang diubah PR: isi}; `adr_index` = {berkas: [ADR-…]}."""
    max_files = G.PR_BATAS_BERKAS if max_files is None else max_files
    max_lines = G.PR_BATAS_BARIS if max_lines is None else max_lines
    adr_texts = adr_texts or {}
    adr_index = adr_index or {}
    money = [(a, d, p) for a, d, p in rows if matches(p, G.PR_UANG_PATHS) and "/tests/" not in f"/{p}"]
    n_files, n_lines = len(money), sum(a + d for a, d, _ in money)
    errors, warnings = [], []
    over = []
    if n_files > max_files:
        over.append(f"{n_files} berkas jalur uang (batas {max_files})")
    if n_lines > max_lines:
        over.append(f"{n_lines} baris jalur uang berubah (batas {max_lines})")
    if over:
        exempt = []
        if G.PR_LABEL_PENGECUALIAN in [x.strip() for x in labels if x.strip()]:
            exempt.append(f"label `{G.PR_LABEL_PENGECUALIAN}`")
        exempt += [f"ADR {p}" for p, t in sorted(adr_texts.items()) if G.PR_PENANDA_ADR in t]
        msg = "PR jalur uang terlalu besar: " + "; ".join(over)
        if exempt:
            warnings.append(f"{msg} — diizinkan oleh {', '.join(exempt)}.")
        else:
            errors.append(f"{msg}. Pecah PR per alur/temuan (KP-13), atau minta peninjau memberi label "
                          f"`{G.PR_LABEL_PENGECUALIAN}` / tulis ADR berisi '{G.PR_PENANDA_ADR} <alasan>'.")
    adr_changed = bool(adr_texts)
    mentioned = {f"ADR-{m.zfill(4)}" for m in re.findall(r"ADR[-\s]?(\d{1,4})", body or "", re.I)}
    for _a, _d, p in rows:
        if not matches(p, G.MODUL_INTI_UANG):
            continue
        govern = adr_index.get(p, [])
        if not govern:
            warnings.append(f"{p}: modul inti uang tanpa ADR (G13) — tambahkan ke baris Kode ADR yang mengaturnya.")
        elif not adr_changed and not (set(govern) & mentioned):
            warnings.append(f"{p}: modul inti uang berubah — sebut {' / '.join(govern)} di deskripsi PR (atau perbarui "
                            "ADR bila keputusannya berubah).")
    return {"files": n_files, "lines": n_lines, "errors": errors, "warnings": warnings,
            "money_paths": [p for _a, _d, p in money]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", required=True, help="ref dasar (mis. origin/main, atau $GITHUB_SHA^1 di CI)")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--labels", default=os.environ.get("PR_LABELS", ""), help="label PR dipisah koma (env PR_LABELS)")
    ap.add_argument("--body-file", help="berkas deskripsi PR (default env PR_BODY)")
    a = ap.parse_args(argv)
    repo = G.REPO
    try:
        rows = numstat(a.base, a.head, repo)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        err = getattr(e, "stderr", b"") or b""
        print(f"::error::pr_size: diff {a.base}...{a.head} tidak bisa dihitung: {err.decode(errors='replace')[:300]}")
        return 2
    body = open(a.body_file, encoding="utf-8").read() if a.body_file else os.environ.get("PR_BODY", "")
    adr_texts = {}
    for _x, _y, p in rows:
        if p.startswith("/".join(G.ADR_DIR) + "/") and p.endswith(".md") and os.path.exists(os.path.join(repo, p)):
            with open(os.path.join(repo, p), encoding="utf-8") as fh:
                adr_texts[p] = fh.read()
    res = evaluate(rows, labels=a.labels.split(","), body=body, adr_texts=adr_texts, adr_index=G.adr_index())
    print(f"G14 jalur uang: {res['files']} berkas, {res['lines']} baris berubah "
          f"(batas {G.PR_BATAS_BERKAS} berkas / {G.PR_BATAS_BARIS} baris)")
    for p in res["money_paths"][:60]:
        print(f"  - {p}")
    for w in res["warnings"]:
        print(f"::warning::{w}")
    for e in res["errors"]:
        print(f"::error::{e}")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
