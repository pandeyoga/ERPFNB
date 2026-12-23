#!/usr/bin/env python3
"""Gerbang audit dependensi di CI (audit data 2026-12-12 P1-19 / S-25).

    pip-audit -r backend/requirements.lock --require-hashes --disable-pip -f json -o pip-audit.json
    python3 scripts/deps_audit.py pip pip-audit.json

    (cd frontend && yarn audit --json > ../yarn-audit.json)
    python3 scripts/deps_audit.py yarn yarn-audit.json

Ambang (realistis, bukan "nol advisori"):
- pip  : GAGAL bila ada advisori yang SUDAH punya versi perbaikan dan tidak ada di PIP_EXCEPTIONS.
         Advisori tanpa perbaikan → peringatan (dilaporkan, tidak memblokir).
- yarn : GAGAL bila ada advisori high/critical yang tidak dikecualikan. moderate/low → peringatan.
         Pengecualian yarn berlaku per GHSA + modul + awalan jalur dependensi: advisori yang sama lewat jalur lain
         (mis. masuk bundel produksi) tetap menggagalkan.
- Masukan rusak/kosong (audit gagal menghubungi server) → GAGAL, bukan lolos diam-diam.
Pengecualian yang tidak muncul lagi dilaporkan agar dibersihkan. Setiap pengecualian wajib punya alasan.

Kode keluar: 0 lolos, 1 gerbang gagal, 2 masukan tidak valid.
"""
from __future__ import annotations

import json
import os
import sys

# Pengecualian pip-audit: id advisori (PYSEC/GHSA) → (paket, alasan). Saat ini kosong: requirements.lock bersih.
PIP_EXCEPTIONS: dict[str, tuple[str, str]] = {}

# Alasan bersama rantai build react-scripts 5 (CRA, tidak dirawat lagi). Perbaikan tuntasnya: migrasi build ke Vite
# (di luar cakupan P1-19). Versi aman paket-paket ini tidak masuk rentang semver induknya — memaksanya lewat
# `resolutions` merusak paket induk (API svgo 2 / nth-check 2 / postcss 8 / webpack-dev-middleware 7 berbeda).
_SVGO = ("rantai @svgr/webpack 5 → svgo 1 (→ css-select 2 → nth-check 1): CRA 5 memanggil @svgr/webpack dengan "
         "`svgo: false` dan src/ tidak mengimpor .svg sebagai komponen, jadi svgo tidak pernah dijalankan; hanya "
         "memproses SVG milik repo saat build, tidak masuk bundel produksi")
_RUL = ("postcss 7 hanya dipakai resolve-url-loader 4, yang di CRA 5 hanya aktif untuk berkas .scss/.sass; repo tidak "
        "punya berkas Sass (paket `sass` pun tidak terpasang). CSS aplikasi diproses postcss 8 terbaru")
_WDS = ("webpack-dev-server 4 / webpack-dev-middleware 5 hanya untuk `yarn start` di mesin pengembang (lokal); build "
        "produksi & image Docker tidak memakainya. Perbaikan butuh webpack-dev-server 5 yang tidak didukung CRA 5")

_DOMUTILS = ("domutils 2 hanya dipakai alat build react-scripts 5 — css-select di svgo (@svgr, `svgo: false`), "
             "cssnano/postcss-svgo (minifikasi CSS milik repo) dan pretty-error (tampilan galat build); semuanya "
             "memproses berkas repo saat build, tidak masuk bundel produksi. Advisori = DoS CPU pada dokumen "
             "bersarang dari penyerang. Versi aman (domutils 4) tidak cocok dengan css-select 2/4")

YARN_EXCEPTIONS: dict[str, dict] = {
    "GHSA-rp65-9cf3-cjxr": {"module": "nth-check", "path": "react-scripts>@svgr/webpack>", "reason": _SVGO},
    "GHSA-2p49-hgcm-8545": {"module": "svgo", "path": "react-scripts>@svgr/webpack>", "reason": _SVGO},
    "GHSA-w27v-7q3p-w38r": {"module": "svgo", "path": "react-scripts>@svgr/webpack>", "reason": _SVGO},
    "GHSA-42h4-gpjh-8xhf": {"module": "domutils", "path": "react-scripts>", "reason": _DOMUTILS},
    "GHSA-67qx-9g9r-35qr": {"module": "domutils", "path": "react-scripts>", "reason": _DOMUTILS},
    "GHSA-6g55-p6wh-862q": {"module": "postcss", "path": "react-scripts>resolve-url-loader>", "reason": _RUL},
    "GHSA-r28c-9q8g-f849": {"module": "postcss", "path": "react-scripts>resolve-url-loader>", "reason": _RUL},
    "GHSA-g84c-rxfj-3j2c": {"module": "webpack-dev-middleware", "path": "react-scripts>webpack-dev-server>",
                            "reason": _WDS},
}

YARN_BLOCKING = {"high", "critical"}


class BadInput(Exception):
    pass


def _gh(kind: str, msg: str) -> None:
    """Anotasi GitHub Actions (juga terbaca di terminal biasa)."""
    print(f"::{kind}::{msg}")


def check_pip(report: dict) -> tuple[list[str], list[str]]:
    """→ (galat, peringatan) dari keluaran `pip-audit -f json`."""
    deps = report.get("dependencies") if isinstance(report, dict) else None
    if not isinstance(deps, list) or not deps:
        raise BadInput("keluaran pip-audit kosong/tidak dikenal (audit gagal berjalan?)")
    errors: list[str] = []
    warns: list[str] = []
    seen: set[str] = set()
    for d in deps:
        name, ver = d.get("name"), d.get("version")
        if d.get("skip_reason"):
            warns.append(f"{name}: tidak diaudit — {d['skip_reason']}")
        for v in d.get("vulns") or []:
            vid = v.get("id", "?")
            ids = {vid, *(v.get("aliases") or [])}
            exc = next((PIP_EXCEPTIONS[i] for i in ids if i in PIP_EXCEPTIONS and PIP_EXCEPTIONS[i][0] == name), None)
            seen.update(i for i in ids if i in PIP_EXCEPTIONS)
            fixes = v.get("fix_versions") or []
            line = f"{name} {ver}: {vid} (perbaikan: {', '.join(fixes) or 'belum ada'})"
            if exc:
                warns.append(f"{line} — DIKECUALIKAN: {exc[1]}")
            elif fixes:
                errors.append(line)
            else:
                warns.append(line)
    for gone in sorted(set(PIP_EXCEPTIONS) - seen):
        warns.append(f"pengecualian pip {gone} tidak muncul lagi — hapus dari PIP_EXCEPTIONS")
    return errors, warns


def check_yarn(lines: list[str]) -> tuple[list[str], list[str]]:
    """→ (galat, peringatan) dari keluaran `yarn audit --json` (NDJSON, satu baris per jalur dependensi)."""
    summary = None
    advisories: dict[str, dict] = {}
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            raise BadInput(f"baris yarn audit bukan JSON: {raw[:120]}") from e
        if obj.get("type") == "auditSummary":
            summary = obj.get("data") or {}
        elif obj.get("type") == "auditAdvisory":
            adv = obj["data"]["advisory"]
            key = adv.get("github_advisory_id") or str(adv.get("id"))
            ent = advisories.setdefault(key, {"module": adv.get("module_name"), "severity": adv.get("severity"),
                                              "patched": adv.get("patched_versions"), "title": adv.get("title", ""),
                                              "paths": set()})
            ent["paths"].add(obj["data"].get("resolution", {}).get("path", ""))
    if summary is None:
        raise BadInput("keluaran yarn audit tanpa auditSummary (audit gagal menghubungi registry?)")
    errors: list[str] = []
    warns: list[str] = []
    for gid, a in sorted(advisories.items()):
        exc = YARN_EXCEPTIONS.get(gid)
        line = (f"{a['severity']} {a['module']} {gid} (aman: {a['patched']}) — {a['title'][:90]}; "
                f"jalur mis. {sorted(a['paths'])[0]}")
        covered = bool(exc) and exc["module"] == a["module"] and all(p.startswith(exc["path"]) for p in a["paths"])
        if covered:
            warns.append(f"{line} — DIKECUALIKAN: {exc['reason']}")
        elif a["severity"] in YARN_BLOCKING:
            outside = sorted(p for p in a["paths"] if not (exc and p.startswith(exc["path"])))
            errors.append(line + (f" — jalur di luar pengecualian: {outside[:3]}" if exc else ""))
        else:
            warns.append(line)
    for gone in sorted(set(YARN_EXCEPTIONS) - set(advisories)):
        warns.append(f"pengecualian yarn {gone} tidak muncul lagi — hapus dari YARN_EXCEPTIONS")
    vul = summary.get("vulnerabilities") or {}
    print("Ringkasan yarn audit:", ", ".join(f"{k} {vul[k]}" for k in ("critical", "high", "moderate", "low") if k in vul))
    return errors, warns


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("pip", "yarn"):
        print(__doc__)
        return 2
    kind, path = argv[1], argv[2]
    try:
        with open(path, encoding="utf-8") as fh:
            if kind == "pip":
                errors, warns = check_pip(json.load(fh))
            else:
                errors, warns = check_yarn(fh.readlines())
    except (OSError, ValueError, BadInput) as e:
        _gh("error", f"audit {kind}: masukan tidak valid — {e}")
        return 2
    for w in warns:
        _gh("warning", f"audit {kind}: {w}")
    for e in errors:
        _gh("error", f"audit {kind}: {e}")
    verdict = "GAGAL" if errors else "lolos"
    msg = f"audit {kind}: {verdict} — {len(errors)} memblokir, {len(warns)} dilaporkan"
    print(msg)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(f"### {msg}\n" + "".join(f"- ❌ {e}\n" for e in errors) + "".join(f"- {w}\n" for w in warns))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
