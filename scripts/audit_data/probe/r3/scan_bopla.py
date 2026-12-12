"""R3 — pindai BOPLA/lingkup pada semua GET tanpa path-param (in-process, mongomock, DB `audit_keamanan`).

Untuk setiap pengguna uji (anonim, OUTLET_STAFF@CFS kustom, cfs.manager, hr.officer):
  1. GET tanpa parameter → status, kunci sensitif di respons (rahasia / identitas / bank / gaji / kontak),
     baris ber-`outlet_id` di luar lingkup pengguna.
  2. (pengguna ber-lingkup toko) GET ulang dengan ?outlet_id=<RST> dan ?outlet_ids=<RST> → apakah parameter
     query bisa memperlebar lingkup (harus 403 atau tetap hanya CFS).
Tidak ada nilai yang dicetak — hanya nama kunci, jumlah, dan status.

Jalankan: <venv>/bin/python scan_bopla.py   → scan_bopla.json + scan_bopla.txt di folder ini.
Bentuk regresi: `luar_lingkup == 0` dan `rahasia == []` untuk semua rute.
"""
import asyncio
import io
import json
import re
import secrets
import string
import sys
import time

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from auditpaths import work, WORK  # noqa: E402
HERE = work("r3")
from boot import App  # noqa: E402

CFS = RST = None   # id outlet acak per seed: diisi setelah boot lewat app.bind_outlets

ENV = {"RATE_LIMIT_LOGIN": "1000"}
SKIP = ("/api/ai/agent/me/export",)  # unduhan data pribadi pemanggil (by design)

CLS = {
    "rahasia": re.compile(r"^(password(_hash)?|hashed_password|pin_hash|pin|.*_hash|token|access_token|refresh_token|api_key|"
                          r".*secret.*|private_key|storage_path|otp|link_code)$", re.I),
    "identitas": re.compile(r"^(nik|no_nik|ktp|no_ktp|id_number|npwp|no_npwp|bpjs.*|passport.*|kk_number)$", re.I),
    "bank": re.compile(r"^(bank_account.*|account_number|account_no|rekening|no_rekening|iban|bank_acc.*)$", re.I),
    "gaji": re.compile(r"^(salary|base_salary|basic_salary|gross.*|net_pay|net_salary|take_home.*|thp|gaji.*|allowances?)$", re.I),
    "kontak": re.compile(r"^(phone|customer_phone|mobile|whatsapp|wa_number|email|customer_email|address|alamat|"
                         r"date_of_birth|birth_date|dob|tanggal_lahir)$", re.I),
}


def rnd_pw() -> str:
    return "Aa1#" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))


def walk(obj, scope, acc, depth=0):
    if depth > 12:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if v not in (None, "", [], {}):
                for c, rx in CLS.items():
                    if not rx.match(str(k)) or isinstance(v, bool):
                        continue
                    if c == "rahasia" or not isinstance(v, (dict, list)):
                        acc[c].add(k)
            if k == "outlet_id" and isinstance(v, str) and v and scope is not None and v not in scope:
                acc["luar"] += 1
                acc["luar_id"].add(v[:8])
            walk(v, scope, acc, depth + 1)
    elif isinstance(obj, list):
        for x in obj[:2000]:
            walk(x, scope, acc, depth + 1)


def analyse(resp, scope, outlet_names_out):
    acc = {c: set() for c in CLS} | {"luar": 0, "luar_id": set()}
    ct = resp.headers.get("content-type", "")
    if "json" in ct:
        try:
            walk(resp.json(), scope, acc)
        except Exception:  # noqa: BLE001
            pass
    elif "spreadsheet" in ct:
        import openpyxl
        try:
            wb = openpyxl.load_workbook(io.BytesIO(resp.content), read_only=True)
            for ws in wb.worksheets:
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    if i > 3000:
                        break
                    for v in row:
                        if not isinstance(v, str):
                            continue
                        if i < 6:
                            key = re.sub(r"[^a-z0-9]+", "_", v.lower()).strip("_")
                            for c, rx in CLS.items():
                                if rx.match(key):
                                    acc[c].add(f"xlsx:{key}")
                        if v in outlet_names_out:
                            acc["luar"] += 1
                            acc["luar_id"].add("nama:" + v[:12])
        except Exception:  # noqa: BLE001
            pass
    return {k: (sorted(v) if isinstance(v, set) else v) for k, v in acc.items()}


async def main():
    routes = json.load(open(str(WORK / "inventaris" / "routes.json")))["routes"]
    gets = [r for r in routes if "GET" in r["metode"]]
    targets = [r for r in gets if not r["path_params"] and r["path"].startswith("/api/") and r["path"] not in SKIP]
    out = {"_meta": {"get_total": len(gets), "get_tanpa_path_param": len(targets)}, "pengguna": {}}
    async with App(db_name="audit_keamanan", seed="snapshot", env=ENV) as app:
        app.bind_outlets(globals(), "CFS", "RST")
        from core.rate_limiter import limiter
        limiter.configure("api", limit=10**6, window_sec=60)
        outlets = {o["id"]: o.get("name", "") async for o in app.db.outlets.find({}, {"id": 1, "name": 1})}
        admin = await app.client("admin@fnbgroup.id")
        role = await app.db.roles.find_one({"code": "OUTLET_STAFF"}, {"id": 1})
        em = "r3.staff.cfs@example.com"
        pw = rnd_pw()
        r = await admin.post("/api/admin/users", json={"email": em, "full_name": "R3 Staff CFS", "password": pw,
                                                       "role_ids": [role["id"]], "outlet_ids": [CFS]})
        assert r.status_code == 200, r.text[:300]
        users = {
            "anonim": (await app.client(), None),
            "outlet_staff_cfs": (await app.client(em, pw), {CFS}),
            "cfs.manager": (await app.client("cfs.manager@fnbgroup.id"), {CFS}),
            "hr.officer": (await app.client("hr.officer@fnbgroup.id"), None),
        }
        for uname, (c, scope) in users.items():
            names_out = {n for i, n in outlets.items() if n and scope is not None and i not in scope}
            rows = []
            t0 = time.perf_counter()
            for rt in targets:
                if uname == "anonim" and rt["auth"] not in ("publik", "pelanggan-loyalty"):
                    continue
                path = rt["path"]
                try:
                    resp = await asyncio.wait_for(c.get(path), timeout=40)
                except Exception as e:  # noqa: BLE001
                    rows.append({"path": path, "status": f"ERR {type(e).__name__}"})
                    continue
                row = {"path": path, "status": resp.status_code, "auth": rt["auth"], "izin": rt["izin"]}
                if resp.status_code == 200:
                    row.update(analyse(resp, scope, names_out))
                    if scope is not None:
                        esc = {}
                        for qp in ("outlet_id", "outlet_ids"):
                            try:
                                r2 = await asyncio.wait_for(c.get(path, params={qp: RST}), timeout=40)
                            except Exception as e:  # noqa: BLE001
                                esc[qp] = f"ERR {type(e).__name__}"
                                continue
                            a2 = analyse(r2, scope, names_out) if r2.status_code == 200 else {"luar": 0}
                            esc[qp] = {"status": r2.status_code, "luar": a2["luar"]}
                        row["eskalasi_query"] = esc
                rows.append(row)
            out["pengguna"][uname] = {"lingkup": sorted(scope) if scope else "grup/semua", "detik": round(time.perf_counter() - t0, 1),
                                      "rute": rows}
            print(uname, len(rows), "rute", round(time.perf_counter() - t0, 1), "s", flush=True)
    json.dump(out, open(f"{HERE}/scan_bopla.json", "w"), indent=1, ensure_ascii=False)

    # ringkasan
    lines = [f"# Pindai BOPLA/lingkup — {out['_meta']}"]
    for uname, d in out["pengguna"].items():
        rows = d["rute"]
        ok = [r for r in rows if r["status"] == 200]
        lines.append(f"\n## {uname} (lingkup {d['lingkup']}) — {len(rows)} rute dicoba, {len(ok)}×200, "
                     f"{sum(1 for r in rows if r['status'] == 403)}×403, {sum(1 for r in rows if r['status'] == 401)}×401, "
                     f"lainnya {sum(1 for r in rows if r['status'] not in (200, 401, 403))}")
        for r in ok:
            flags = []
            if r.get("rahasia"):
                flags.append(f"RAHASIA={r['rahasia']}")
            if r.get("luar"):
                flags.append(f"LUAR_LINGKUP={r['luar']} {r['luar_id'][:4]}")
            esc = r.get("eskalasi_query") or {}
            for qp, v in esc.items():
                if isinstance(v, dict) and v.get("luar"):
                    flags.append(f"ESKALASI?{qp}=RST → {v['luar']} baris luar")
            pii = {c: r.get(c) for c in ("identitas", "bank", "gaji", "kontak") if r.get(c)}
            if pii:
                flags.append(f"PII={pii}")
            if flags:
                lines.append(f"- {r['path']}: " + "; ".join(flags))
    open(f"{HERE}/scan_bopla.txt", "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
