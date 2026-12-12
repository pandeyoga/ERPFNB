"""Verifikator adversarial V2 — variasi C (in-process, mongomock, DB audit_verifikasi_2).

V9  E-28   admin mengonfigurasi workflow kasbon bertier (<5jt: 1 langkah; >=5jt: 2 langkah), kasbon principal 20jt
           dibuat lewat API asli → approval-state memilih tier mana? satu kali approve sudah final?
V10 R6-01  nilai `amount` yang benar-benar terbaca pengguna tanpa peran pada approval-state kasbon (vs principal),
           dengan dan tanpa workflow; PR RST: amount > 0?
Tidak mencetak nilai rahasia apa pun.
"""
import asyncio
import json
import secrets
import string
import sys

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from boot import App  # noqa: E402

RST = None   # id outlet acak per seed: diisi setelah boot lewat app.bind_outlets

from auditpaths import REPO, BACKEND, WORK, work  # noqa: E402
OUT = work("verifikasi_v2") + "/v2_variasi_c.json"


def pw() -> str:
    return "Aa1#" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))


async def main():
    out = {}
    async with App(db_name="audit_verifikasi_2", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        app.bind_outlets(globals(), "RST")
        db = app.db
        admin = await app.client("admin@fnbgroup.id")
        hro = await app.client("hr.officer@fnbgroup.id")
        hrm = await app.client("hr.manager@fnbgroup.id")
        p = pw()
        r = await admin.post("/api/admin/users", json={"email": "v2c.noperm@fnbgroup.id", "full_name": "v2c",
                                                       "password": p, "role_ids": [], "outlet_ids": []})
        noperm = await app.client("v2c.noperm@fnbgroup.id", p)
        emp = await db.employees.find_one({"deleted_at": None, "status": "active", "outlet_id": RST})
        wfs = await db.business_rules.distinct("rule_data.entity_type", {"rule_type": "approval_workflow", "active": True})
        res = {"workflow_aktif_di_snapshot": sorted(x for x in wfs if x)}

        async def mk_adv(who, principal):
            c = await who.post("/api/hr/advances", json={"employee_id": emp["id"], "principal": principal,
                                                          "terms_months": 4, "reason": "v2 uji tier"})
            if c.status_code != 200:
                return None, c.status_code, c.text[:160]
            aid = c.json()["data"]["id"]
            s = await who.post(f"/api/hr/advances/{aid}/submit")
            return aid, c.status_code, s.status_code

        creator = hro
        aid0, cs, ss = await mk_adv(creator, 20_000_000)
        if aid0 is None:
            creator = admin
            aid0, cs, ss = await mk_adv(creator, 20_000_000)
        res["pembuat"] = "hr.officer" if creator is hro else "admin"
        res["tanpa_wf_create_submit"] = [cs, ss]
        st0 = await noperm.get(f"/api/hr/advances/{aid0}/approval-state")
        d0 = st0.json().get("data") or {}
        res["R6_01_tanpa_wf_noperm"] = {"status": st0.status_code, "has_workflow": d0.get("has_workflow"),
                                       "amount_terbaca": d0.get("amount"), "principal_sebenarnya": 20_000_000}

        wf = {"entity_type": "employee_advance", "name": "Kasbon bertier v2", "tiers": [
            {"min_amount": 0, "max_amount": 5_000_000, "label": "Tier kecil (<5jt)",
             "steps": [{"label": "HR", "match_mode": "permission", "any_of_perms": ["hr.advance.approve"]}]},
            {"min_amount": 5_000_000, "max_amount": None, "label": "Tier besar (>=5jt)",
             "steps": [{"label": "HR", "match_mode": "permission", "any_of_perms": ["hr.advance.approve"]},
                       {"label": "Direktur", "match_mode": "permission", "any_of_perms": ["executive.dashboard.read"]}]}]}
        w = await admin.post("/api/admin/approval-matrix/workflows", json=wf)
        res["wf_create"] = [w.status_code, w.text[:160] if w.status_code != 200 else ""]
        aid, cs, ss = await mk_adv(creator, 20_000_000)
        res["dengan_wf_create_submit"] = [cs, ss]
        st = await noperm.get(f"/api/hr/advances/{aid}/approval-state")
        d = st.json().get("data") or {}
        res["E28_state"] = {"status": st.status_code, "has_workflow": d.get("has_workflow"),
                            "amount_dihitung": d.get("amount"), "tier_terpilih": (d.get("tier") or {}).get("label"),
                            "jumlah_langkah": len(d.get("steps") or [])}
        ap = await hrm.post(f"/api/hr/advances/{aid}/approve", json={"note": "v2"})
        doc = await db.employee_advances.find_one({"id": aid})
        res["E28_setelah_1_approve"] = {"http": ap.status_code, "status": doc.get("status"),
                                        "jurnal": bool(doc.get("journal_entry_id")), "principal": doc.get("principal")}

        pr = await db.purchase_requests.find_one({"outlet_id": RST, "deleted_at": None, "lines.0": {"$exists": True}})
        if pr:
            s2 = await noperm.get(f"/api/procurement/prs/{pr['id']}/approval-state")
            dd = s2.json().get("data") or {}
            res["R6_01_pr_rst_noperm"] = {"status": s2.status_code, "amount_lebih_dari_0": (dd.get("amount") or 0) > 0,
                                          "tier": (dd.get("tier") or {}).get("label")}
        out["V9_V10"] = res
    json.dump(out, open(OUT, "w"), indent=1, default=str, ensure_ascii=False)
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))


asyncio.run(main())
