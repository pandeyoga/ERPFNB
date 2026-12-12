"""R3 eksplorasi: peran, izin, pengguna demo & outlet_ids (tanpa mencetak rahasia)."""
import asyncio, sys, json
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from boot import App

async def main():
    async with App(db_name="audit_keamanan", seed="snapshot") as app:
        db = app.db
        roles = {r["id"]: r async for r in db.roles.find({"deleted_at": None})}
        out = {"roles": {}, "users": []}
        for r in roles.values():
            out["roles"][r["code"]] = {"n": len(r.get("permissions", [])), "perms": sorted(r.get("permissions", [])),
                                       "is_system": r.get("is_system")}
        async for u in db.users.find({"deleted_at": None}):
            out["users"].append({"email": u["email"], "roles": [roles[x]["code"] for x in u.get("role_ids", []) if x in roles],
                                 "outlet_ids": u.get("outlet_ids"), "brand_ids": u.get("brand_ids"), "status": u.get("status"),
                                 "keys": sorted(k for k in u.keys() if k != "_id")})
        outlets = [{"id": o["id"], "code": o.get("code"), "name": o.get("name"), "brand_id": o.get("brand_id")} async for o in db.outlets.find({})]
        out["outlets"] = outlets
        out["brands"] = [{"id": b["id"], "code": b.get("code"), "name": b.get("name")} async for b in db.brands.find({})]
        json.dump(out, open(os.path.join(__import__("auditpaths").work("r3"), "explore_roles.json"), "w"), indent=1, default=str)
        for code, r in out["roles"].items():
            print(code, r["n"], "*" in r["perms"])
        for u in out["users"]:
            print(u["email"], u["roles"], u["outlet_ids"], u["status"])
asyncio.run(main())
