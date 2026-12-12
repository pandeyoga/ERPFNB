#!/usr/bin/env python3
"""Buat frontend/src/lib/moneyRoutes.generated.js dari backend/core/money_routes.py (audit P1-15 / L-09).

lib/api.js memakai daftar ini untuk otomatis mengirim `Idempotency-Key` (satu kunci per aksi pengguna) pada mutasi uang.
Sumber kebenaran tunggal = daftar backend; jalankan ulang setelah mengubahnya (tes backend
`tests/test_p1_idempotency_middleware.py` gagal bila berkas frontend basi).

usage: python3 scripts/gen_money_routes.py          # tulis berkas
       python3 scripts/gen_money_routes.py --check  # exit 1 bila berkas basi
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "backend" / "core" / "money_routes.py"
OUT = ROOT / "frontend" / "src" / "lib" / "moneyRoutes.generated.js"


def _module():
    spec = importlib.util.spec_from_file_location("money_routes", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    text = _module().js_module()
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT.relative_to(ROOT)} basi — jalankan: python3 scripts/gen_money_routes.py")
            return 1
        print("moneyRoutes.generated.js OK")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"ditulis {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
