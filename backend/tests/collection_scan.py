"""Pemindai statis pemakaian koleksi MongoDB di kode backend (dipakai tes registri koleksi).

Menangkap `db.<koleksi>.<operasi>`, `get_db().<koleksi>.`, `db["koleksi"]`, `db[KONSTANTA]` (konstanta string di
file yang sama), `get_collection("koleksi")`, loop `for col in ("a", "b"): db[col]`, dan nilai `"col"/"collection": "koleksi"` di peta entitas. Akses dinamis
lain (nama dari variabel) ditangkap saat runtime oleh mode ketat `core.db` di tes.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_DIRS = ("core", "services", "routers", "utils", "seed", "scripts", "repositories", "models")

_RECV = r"(?:\bdb|\b_db|\bself\.db|\bdatabase|\bmdb|\bdb_ref|get_db\(\))"
_OPS = (r"find_one_and_update|find_one_and_delete|find_one_and_replace|find_one|find|insert_one|insert_many|"
        r"update_one|update_many|replace_one|delete_one|delete_many|count_documents|estimated_document_count|"
        r"aggregate|distinct|create_index|bulk_write|index_information|drop_index|drop|watch|with_options")
_WRITE_OPS = {"find_one_and_update", "find_one_and_delete", "find_one_and_replace", "insert_one", "insert_many",
              "update_one", "update_many", "replace_one", "delete_one", "delete_many", "bulk_write"}
_ATTR = re.compile(_RECV + r"\.([a-z_][a-z0-9_]*)\.(" + _OPS + r")\b")
_ITEM = re.compile(_RECV + r"\[\s*[\"']([a-z_][a-z0-9_]*)[\"']\s*\]")
_ITEM_CONST = re.compile(_RECV + r"\[\s*([A-Z_][A-Z0-9_]*)\s*\]")
_CONST = re.compile(r"^([A-Z_][A-Z0-9_]*)\s*=\s*[\"']([a-z_][a-z0-9_]*)[\"']", re.M)
_GETC = re.compile(r"get_collection\(\s*[\"']([a-z_][a-z0-9_]*)[\"']")
_MAPCOL = re.compile(r"[\"'](?:col|collection|coll)[\"']\s*:\s*[\"']([a-z_][a-z0-9_]*)[\"']")
# Dataset AI: Dataset("id", "label", "koleksi", [...]) — koleksi = argumen posisi ke-3 (services/ai/agent/datasets.py)
_DATASET = re.compile(r"\bDataset\(\s*[\"'][^\"']*[\"']\s*,\s*[\"'][^\"']*[\"']\s*,\s*[\"']([a-z_][a-z0-9_]*)[\"']")
# Loop nama koleksi: `for col in ("a", "b"): ... db[col]` — semua literal di tuple/list dihitung bila
# variabel loop dipakai sebagai `db[var]` dalam 15 baris berikutnya (mis. job publish terjadwal CMS).
_LOOP = re.compile(r"^[ \t]*(?:async\s+)?for\s+([a-z_][a-z0-9_]*)\s+in\s+[\(\[]([^\)\]]+)[\)\]]\s*:", re.M)
_STR = re.compile(r"[\"']([a-z_][a-z0-9_]*)[\"']")
# Varian: `DAFTAR = [("koleksi", ...), ...]` / `daftar = ["a", "b"]` di file yang sama, lalu `for x in DAFTAR:` atau
# `for x, spec, opts in DAFTAR:` dengan `db[x]` di badan loop → literal pertama tiap elemen/baris dihitung.
_TUPLE_HEAD = re.compile(r"\(\s*[\"']([a-z_][a-z0-9_]*)[\"']")
_LIST_ASSIGN = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]+)?=\s*[\[\(]", re.M)
_LOOP_VAR = re.compile(r"^[ \t]*(?:async\s+)?for\s+\(?([a-z_][a-z0-9_]*)[^\n]*?\s+in\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", re.M)
# Atribut database yang bukan koleksi.
_NOT_COLL = {"command", "client", "name", "list_collection_names", "get_collection", "create_collection",
             "drop_collection", "aggregate", "watch", "with_options", "codec_options"}


def _files():
    for d in SCAN_DIRS:
        root = os.path.join(BACKEND, d)
        for dp, _dn, fn in os.walk(root):
            if "__pycache__" in dp:
                continue
            for f in fn:
                if f.endswith(".py"):
                    p = os.path.join(dp, f)
                    yield os.path.relpath(p, BACKEND).replace(os.sep, "/"), p


def scan() -> dict[str, dict[str, set[str]]]:
    """→ {koleksi: {"read": {file,...}, "write": {file,...}}} (akses tak dikenal jenisnya dihitung read)."""
    out: dict[str, dict[str, set[str]]] = defaultdict(lambda: {"read": set(), "write": set()})
    for rel, path in _files():
        with open(path, encoding="utf-8", errors="ignore") as fh:
            src = fh.read()
        consts = dict(_CONST.findall(src))
        for m in _ATTR.finditer(src):
            name, op = m.group(1), m.group(2)
            if name in _NOT_COLL:
                continue
            out[name]["write" if op in _WRITE_OPS else "read"].add(rel)
        for rx in (_ITEM, _GETC, _MAPCOL, _DATASET):
            for m in rx.finditer(src):
                out[m.group(1)]["read"].add(rel)
        for m in _ITEM_CONST.finditer(src):
            if m.group(1) in consts:
                out[consts[m.group(1)]]["read"].add(rel)
        for m in _LOOP.finditer(src):
            var, items = m.group(1), m.group(2)
            body = "\n".join(src[m.end():].split("\n")[:15])
            if re.search(_RECV + r"\[\s*" + re.escape(var) + r"\s*\]", body):
                for name in _STR.findall(items):
                    out[name]["read"].add(rel)
        lists = {m.group(1): _bracket_body(src, m.end() - 1) for m in _LIST_ASSIGN.finditer(src)}
        for m in _LOOP_VAR.finditer(src):
            var, lst = m.group(1), m.group(2)
            if lst not in lists:
                continue
            body = "\n".join(src[m.end():].split("\n")[:15])
            if re.search(_RECV + r"\[\s*" + re.escape(var) + r"\s*\]", body):
                for name in _first_literals(lists[lst]):
                    out[name]["read"].add(rel)
    return dict(out)


def _bracket_body(src: str, i: int) -> str:
    """Isi kurung yang dibuka di src[i] (seimbang), tanpa kurung terluar."""
    depth = 0
    for j in range(i, len(src)):
        if src[j] in "([{":
            depth += 1
        elif src[j] in ")]}":
            depth -= 1
            if depth == 0:
                return src[i + 1:j]
    return ""


def _first_literals(body: str) -> list[str]:
    """Literal string level-atas, atau literal pertama tiap tuple (`("koleksi", [...], {})`)."""
    out, depth, i = [], 0, 0
    while i < len(body):
        c = body[i]
        if c in "([{":
            if depth == 0 and c == "(":
                m = _TUPLE_HEAD.match(body, i)
                if m:
                    out.append(m.group(1))
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and c in "\"'":
            m = _STR.match(body, i)
            if m:
                out.append(m.group(1))
                i = m.end()
                continue
        elif c == "#":
            nl = body.find("\n", i)
            i = len(body) if nl < 0 else nl
            continue
        i += 1
    return out


def accessors(usage: dict[str, set[str]]) -> set[str]:
    return usage["read"] | usage["write"]
