import yaml
R=[]
def rule(id,sev,msg,cat,body,paths=None):
    r={"id":id,"languages":["python"],"severity":sev,"message":msg,"metadata":{"category":cat}}
    r.update(body)
    if paths: r["paths"]={"include":paths}
    R.append(r)
rule("r6-a-router-direct-db","INFO","router mengakses DB langsung (get_db()/db.<coll>) tanpa service","layering",
 {"patterns":[{"pattern":"$DB.$COLL.$OP(...)"},{"metavariable-regex":{"metavariable":"$OP","regex":"^(find|find_one|insert_one|insert_many|update_one|update_many|delete_one|delete_many|replace_one|aggregate|count_documents|distinct|find_one_and_update|find_one_and_delete|bulk_write|create_index)$"}},{"metavariable-regex":{"metavariable":"$DB","regex":"^(db|_db|database|self\\.db|self\\._db)$"}}]},["routers/"])
rule("r6-b-random-for-secret","WARNING","modul random (bukan secrets) di fungsi bernama otp/pin/token/kode/secret","crypto",
 {"patterns":[{"pattern-either":[{"pattern":"random.$F(...)"}]},{"pattern-inside":"def $FN(...):\n    ...\n"},
  {"metavariable-regex":{"metavariable":"$FN","regex":"(?i).*(otp|pin|token|code|kode|secret|password|passcode|voucher|referral|reset|verif|api_?key|session|invite|nonce).*"}}]})
rule("r6-c-body-to-set","WARNING","dict dari body klien langsung ke $set/insert tanpa whitelist","mass-assignment",
 {"patterns":[{"pattern-either":[{"pattern":'$C.$OP(..., {"$set": $BODY.model_dump(...)}, ...)'},
  {"pattern":'$C.$OP(..., {"$set": $BODY.dict(...)}, ...)'},
  {"pattern":'$C.$OP(..., {"$set": $BODY}, ...)'},
  {"pattern":'$C.insert_one($BODY.model_dump(...))'},
  {"pattern":'$C.insert_one({**$BODY.model_dump(...), ...})'},
  {"pattern":'$C.insert_one({**$BODY, ...})'}]},{"metavariable-regex":{"metavariable":"$BODY","regex":"^(payload|body|data|req|request|dto|patch|fields|updates?|input|item|obj|p|b|d)$"}}]})
rule("r6-d-regex-no-escape","WARNING","$regex dengan nilai non-literal (cek re.escape)","injection",
 {"patterns":[{"pattern":'{"$regex": $X, ...}'},{"pattern-not":'{"$regex": re.escape(...), ...}'},{"pattern-not":'{"$regex": "...", ...}'},
  {"pattern-not":'{"$regex": f"...{re.escape(...)}...", ...}'}]})
rule("r6-e-status-transition-no-cas","INFO","update status tanpa status asal pada filter (transisi tanpa CAS)","concurrency",
 {"patterns":[{"pattern-either":[{"pattern":'await $C.update_one({"id": $ID}, {"$set": {"status": ..., ...}, ...})'},
  {"pattern":'await $C.update_one({"id": $ID}, {"$set": {..., "status": ..., ...}, ...})'}]}]})
tryp=lambda call,exc: f"try:\n    ...\n    {call}\n    ...\nexcept Exception{exc}:\n    {'pass' if exc=='' else 'logger.$L(...)'}\n"
alts=[]
for call in ["$X = await $POST(...)","await $POST(...)","$X = await $F.$POST(...)","await $F.$POST(...)"]:
    alts.append({"pattern":tryp(call,"")})
    alts.append({"pattern":tryp(call," as $E")})
rule("r6-f-swallow-post-error","WARNING","except menelan galat sekitar fungsi posting jurnal","error-handling",
 {"patterns":[{"pattern-either":alts},{"metavariable-regex":{"metavariable":"$POST","regex":"(?i).*(journal|post_gl|auto_post|_post).*"}}]})
rule("r6-g-env-secret-default","WARNING","os.environ.get/os.getenv rahasia dengan default literal","secrets",
 {"patterns":[{"pattern-either":[{"pattern":'os.environ.get("$K", "$D")'},{"pattern":'os.getenv("$K", "$D")'}]},
  {"metavariable-regex":{"metavariable":"$K","regex":"(?i).*(secret|password|passwd|token|api_?key|private|salt|pin).*"}},
  {"metavariable-regex":{"metavariable":"$D","regex":".+"}}]})
yaml.safe_dump({"rules":R},open(__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)),"custom.yml"),"w"),sort_keys=False,allow_unicode=True)
