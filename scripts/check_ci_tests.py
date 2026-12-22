#!/usr/bin/env python3
"""Penjaga daftar tes backend CI: setiap `backend/tests/**/test_*.py` harus ikut CI atau sengaja ditandai `live`.

Daftar tes offline CI ditulis manual di `.github/workflows/ci.yml` (job backend, langkah "Tes offline"); berkas tes
baru yang lupa ditambahkan dulu tidak pernah dijalankan siapa pun. Skrip ini GAGAL (exit 1) bila ada berkas tes yang:
  - tidak tercakup daftar itu (nama berkas, atau folder seperti `tests/audit_regression`), dan
  - tidak bermarker live di tingkat modul (`pytestmark = pytest.mark.live` atau daftar yang memuatnya) — tes terhadap
    stack hidup, lihat backend/tests/LIVE_TESTS.md.
Juga gagal bila daftar CI menyebut berkas/folder yang tidak ada, atau berkas bermarker live justru ada di daftar CI
(akan selalu dilewati → cakupan semu).

    python3 scripts/check_ci_tests.py          # dari root repo (tanpa dependensi)
"""
from __future__ import annotations

import ast
import re
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
BACKEND = ROOT / "backend"
STEP_NAME = "Tes offline"


def ci_test_paths(text: str) -> list[str]:
    """Token `tests/...` di blok `run:` langkah "Tes offline" (sampai langkah/job berikutnya)."""
    lines = text.splitlines()
    try:
        start = next(i for i, ln in enumerate(lines) if re.match(rf"\s*-?\s*name:\s*{re.escape(STEP_NAME)}\s*$", ln))
    except StopIteration:
        raise SystemExit(f"::error::langkah '{STEP_NAME}' tidak ditemukan di {CI.relative_to(ROOT)}")
    indent = len(lines[start]) - len(lines[start].lstrip(" -"))
    block = []
    for ln in lines[start + 1:]:
        stripped = ln.strip()
        if stripped and (len(ln) - len(ln.lstrip(" ")) < indent or re.match(r"\s*-\s", ln)):
            break   # langkah berikutnya (- ...) atau kunci job/tingkat lebih luar
        block.append(ln)
    paths = re.findall(r"(?<![\w/.-])(tests/[\w./-]+)", "\n".join(block))
    if not paths:
        raise SystemExit(f"::error::tidak ada path tests/ di langkah '{STEP_NAME}'")
    return [p.rstrip("/") for p in paths]


def is_live(path: Path) -> bool:
    """`pytestmark` tingkat modul memuat `pytest.mark.live` (atau `mark.live`)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)   # escape lama di docstring tes, bukan urusan penjaga ini
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as e:
        raise SystemExit(f"::error file={path.relative_to(ROOT)}::{e}")
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets) and node.value is not None:
            for sub in ast.walk(node.value):
                if isinstance(sub, ast.Attribute) and sub.attr == "live" and (
                        (isinstance(sub.value, ast.Attribute) and sub.value.attr == "mark")       # pytest.mark.live
                        or (isinstance(sub.value, ast.Name) and sub.value.id == "mark")):        # mark.live
                    return True
    return False


def main() -> int:
    listed = ci_test_paths(CI.read_text(encoding="utf-8"))
    errors: list[str] = []
    for p in listed:
        if not (BACKEND / p).exists():
            errors.append(f"{CI.relative_to(ROOT)}: '{p}' tidak ada di backend/")

    def covered(rel: str) -> bool:
        return any(rel == p or rel.startswith(p + "/") for p in listed)

    files = sorted(BACKEND.joinpath("tests").rglob("test_*.py"))
    n_ci = n_live = 0
    for f in files:
        rel = f.relative_to(BACKEND).as_posix()
        live = is_live(f)
        if covered(rel):
            n_ci += 1
            if live:
                errors.append(f"backend/{rel}: bermarker live tetapi ada di daftar CI (selalu dilewati di CI)")
        elif live:
            n_live += 1
        else:
            errors.append(f"backend/{rel}: tidak ada di daftar '{STEP_NAME}' ({CI.relative_to(ROOT)}) dan tidak "
                          "bermarker live — tambahkan ke daftar CI (tes offline) atau `pytestmark = pytest.mark.live`")
    for e in errors:
        print(f"::error::{e}")
    print(f"check_ci_tests: {len(files)} berkas tes — {n_ci} di CI, {n_live} live, {len(errors)} masalah")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
