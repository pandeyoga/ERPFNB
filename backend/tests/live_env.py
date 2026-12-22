"""Alamat stack hidup untuk tes bermarker `live` (cara menjalankan: tests/LIVE_TESTS.md).

Dibaca saat modul tes diimpor — TIDAK boleh gagal bila stack/berkas .env tidak ada (pengumpulan tes offline & CI
tetap jalan; tes `live` dilewati oleh conftest kecuali RUN_LIVE_TESTS=1 / --run-live).
"""
from __future__ import annotations

import os
from pathlib import Path

_FRONTEND_ENV = Path(__file__).resolve().parents[2] / "frontend" / ".env"


def base_url() -> str:
    """URL backend tanpa `/api` & tanpa "/" akhir: TEST_BACKEND_URL > REACT_APP_BACKEND_URL > frontend/.env >
    http://localhost:8001 (uvicorn lokal, docs/LOCAL_SETUP.md)."""
    for key in ("TEST_BACKEND_URL", "REACT_APP_BACKEND_URL"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val.rstrip("/")
    if _FRONTEND_ENV.exists():
        for line in _FRONTEND_ENV.read_text().splitlines():
            if line.startswith("REACT_APP_BACKEND_URL="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val.rstrip("/")
    return "http://localhost:8001"
