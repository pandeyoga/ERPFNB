"""Utilitas bersama audit B (profil empiris): dump state DB harness ke pickle + penangkap log WARNING/ERROR."""
import logging
import os
import pickle
import sys
import time

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from auditpaths import work  # noqa: E402
HERE = work("verifikasi_v1", "b")      # keluaran JSON di AUDIT_WORK_DIR


class LogCatcher(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.records = []

    def emit(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            msg = str(record.msg)
        self.records.append({"t": time.time(), "level": record.levelname, "logger": record.name, "msg": msg[:600]})


def install_log_catcher() -> LogCatcher:
    h = LogCatcher()
    logging.getLogger().addHandler(h)
    return h


async def dump_state(app, path: str, extra: dict | None = None) -> dict:
    """Simpan semua dokumen + index_information() per koleksi + INDEX_FAILURES ke pickle."""
    from core import db as core_db
    sync = app.sync
    names = sorted(sync.list_collection_names())
    data, idx = {}, {}
    for n in names:
        data[n] = list(sync[n].find({}))
        try:
            idx[n] = sync[n].index_information()
        except Exception as e:  # noqa: BLE001
            idx[n] = {"__error__": str(e)}
    st = {"colls": data, "indexes": idx, "index_failures": list(core_db.INDEX_FAILURES),
          "seed_log": list(getattr(app, "seed_log", [])), "ts": time.time(), **(extra or {})}
    with open(path, "wb") as f:
        pickle.dump(st, f)
    return st


def load_state(path: str) -> dict:
    with open(path, "rb") as f:
        return pickle.load(f)
