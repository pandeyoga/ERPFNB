"""R5-08 / R5-05: perilaku mongomock (versi di venv harness) terhadap $jsonSchema validator, unique partial index & TTL."""
import json, datetime
import mongomock
c = mongomock.MongoClient()
db = c["audit_verifikasi_2"]
out = {"mongomock": mongomock.__version__}
try:
    db.create_collection("v", validator={"$jsonSchema": {"bsonType": "object", "required": ["amount"],
                                                         "properties": {"amount": {"bsonType": "int"}}}},
                         validationLevel="strict", validationAction="error")
    out["create_with_validator"] = "ok"
except Exception as e:
    out["create_with_validator"] = f"{type(e).__name__}: {e}"[:200]
try:
    db.v.insert_one({"amount": "bukan-angka"})
    out["insert_invalid"] = "DITERIMA (validator tidak ditegakkan)"
except Exception as e:
    out["insert_invalid"] = f"DITOLAK {type(e).__name__}"
try:
    db.command("collMod", "v", validator={"$jsonSchema": {"required": ["x"]}})
    out["collMod"] = "ok"
except Exception as e:
    out["collMod"] = f"{type(e).__name__}: {str(e)[:120]}"
# partial unique index dengan $in
db.p.create_index([("period", 1), ("outlet_id", 1)], unique=True,
                  partialFilterExpression={"status": {"$in": ["draft"]}, "deleted_at": None}, name="u")
db.p.insert_one({"period": "x", "outlet_id": "a", "status": "draft", "deleted_at": None})
try:
    db.p.insert_one({"period": "x", "outlet_id": "a", "status": "draft", "deleted_at": None})
    out["partial_unique_dup"] = "DITERIMA"
except Exception as e:
    out["partial_unique_dup"] = f"DITOLAK {type(e).__name__}"
db.p.insert_one({"period": "x", "outlet_id": "a", "status": "calculated", "deleted_at": None})
out["partial_unique_status_luar_filter"] = "DITERIMA (di luar filter, sesuai MongoDB)"
print(json.dumps(out, indent=1, ensure_ascii=False))
json.dump(out, open(os.path.join(__import__("tempfile").gettempdir() if not os.environ.get("AUDIT_WORK_DIR") else os.environ["AUDIT_WORK_DIR"], "v2_mongomock_schema.json"), "w"), indent=1, ensure_ascii=False)
