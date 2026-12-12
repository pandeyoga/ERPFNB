"""R4 kelompok 2 — retry / redelivery: webhook WA & Telegram dikirim ulang, POST uang diulang setelah "timeout",
dan apakah header Idempotency-Key dihormati.

Semua pengiriman keluar di-stub (whatsapp_service.send_message/send_media, telegram_service.send_message,
owner_digest_service.send_digest_to_user) → tidak ada panggilan jaringan. AI tidak dipanggil
(runtime.continue_after_decisions di-stub).
Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_r python nh2_retry.py   (hasil → out/nh2_retry.json)
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_r"))
from nhlib import *  # noqa

R = Rec("nh2_retry")
TODAY = "2026-12-11"
WA_SECRET = "r4-uji-" + uuid.uuid4().hex[:8]   # nilai uji acak, tidak dicetak
SENT = {"wa": [], "wa_media": 0, "tg": [], "digest": 0}


def install_stubs():
    from services import whatsapp_service, telegram_service, owner_digest_service

    async def wa_send(to, text, *a, **k):
        SENT["wa"].append(text[:60])
        return {"sent": True, "status": "stub"}

    async def wa_media(*a, **k):
        SENT["wa_media"] += 1
        return {"sent": True}

    async def tg_send(chat_id, text, *a, **k):
        SENT["tg"].append(text[:40])
        return {"ok": True}

    async def digest(user, *a, **k):
        SENT["digest"] += 1
        return {"sent": True}
    whatsapp_service.send_message = wa_send
    whatsapp_service.send_media = wa_media
    telegram_service.send_message = tg_send
    owner_digest_service.send_digest_to_user = digest
    from services.ai.agent import runtime
    async def no_follow(*a, **k):
        return None
    runtime.continue_after_decisions = no_follow


def wa_payload(msg_id, text, phone="6281100099001"):
    return {"event": "messages.upsert", "data": {"key": {"id": msg_id, "remoteJid": f"{phone}@s.whatsapp.net", "fromMe": False},
                                                  "message": {"conversation": text}}}


async def settle(n=30):
    await asyncio.sleep(1.5)   # send_text tidur 0.4 dtk per potongan


async def w01_wa_replay(C, X):
    db = X["db"]
    from services.wa_bot import service as wa
    admin = await db.users.find_one({"email": ROLES["admin"]})
    link = {"id": str(uuid.uuid4()), "user_id": admin["id"], "status": "active", "jid": "6281100099001@s.whatsapp.net",
            "phone": "6281100099001", "notify": True, "created_at": datetime.now(timezone.utc).isoformat()}
    await db.wa_links.insert_one(dict(link))
    X["wa_link"] = link
    calls = {"process": 0}
    orig = wa._process

    async def counted(*a, **k):
        calls["process"] += 1
        return await orig(*a, **k)
    wa._process = counted
    anon = C["anon"]
    url = f"/api/wa/webhook?token={WA_SECRET}"
    out = {"hipotesis": "Dedup pesan WA (wa_bot/service.py:147-155) = find_one lalu insert_one; index unik id (core/db.py) "
                        "menjadi jaring pengaman. Kirim ulang berurutan → diabaikan; kirim ulang bersamaan → satu "
                        "DuplicateKeyError (non-2xx → gateway mengulang lagi) tetapi diproses sekali."}
    n0 = len(SENT["wa"])
    seq = [await call(anon, "POST", url, json=wa_payload("MSG-SEQ-1", "bantuan")) for _ in range(3)]
    await settle()
    out["berurutan_3x"] = {"kode": brief(seq), "handled": [(data(j) or {}).get("handled") for s, j, ok in seq],
                           "_process": calls["process"], "balasan_terkirim": len(SENT["wa"]) - n0}
    calls["process"] = 0
    n0 = len(SENT["wa"])
    con = await gather_n(5, lambda i: call(anon, "POST", url, json=wa_payload("MSG-CON-1", "bantuan")))
    await settle()
    out["bersamaan_5x"] = {"kode": counts(con), "contoh_err": [err(j) for s, j, ok in con if not ok][:1],
                           "handled": [(data(j) or {}).get("handled") for s, j, ok in con],
                           "_process": calls["process"], "balasan_terkirim": len(SENT["wa"]) - n0,
                           "wa_messages_in": await db.wa_messages.count_documents({"id": "MSG-CON-1"})}
    # token salah → 403 (kontrol)
    s, j, ok = await call(anon, "POST", "/api/wa/webhook?token=salah", json=wa_payload("MSG-X", "bantuan"))
    out["token_salah"] = s
    wa._process = orig
    return out


async def w02_wa_ai_action_double(C, X):
    """Usulan AI 'buat voucher kas' menunggu; pengguna mengetik SETUJUI 1 dua kali (dua pesan berbeda) bersamaan,
    plus gateway mengirim ulang pesan pertama."""
    db = X["db"]
    from services.ai.agent import actions, catalog
    from services.wa_bot import service as wa
    admin = await user_with_perms(db, "admin")
    link = X["wa_link"]
    op = next((o for o in catalog.catalog() if o.method == "POST" and o.path == "/api/finance/cash-bank/vouchers"), None)
    if not op:
        return {"setup_gagal": "op voucher tidak ada di katalog"}
    sid = str(uuid.uuid4())
    await db.ai_sessions.insert_one({"id": sid, "user_id": admin["id"], "title": "R4 W02", "created_at": datetime.now(timezone.utc).isoformat()})
    body = {"direction": "out", "account_id": X["banks"][0]["id"], "date": TODAY, "description": "R4 W02 AI",
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 77000}], "submit": False}
    prop = await actions.propose(user=admin, session_id=sid, run_id=None, summary="R4 W02",
                                 items=[{"op_id": op.id, "path_params": {}, "body": body, "title": "Voucher R4 W02"}])
    aid = (prop.get("actions") or [{}])[0].get("id")
    if not aid:
        return {"setup_gagal": str(prop)[:200]}
    await db.wa_links.update_one({"id": link["id"]}, {"$set": {"session_id": sid, "pin_hash": "x",
                                                               "pin_verified_at": datetime.now(timezone.utc).isoformat()}})
    url = f"/api/wa/webhook?token={WA_SECRET}"
    anon = C["anon"]
    v0 = await db.cash_vouchers.count_documents({"description": "R4 W02 AI"})
    rr = await asyncio.gather(call(anon, "POST", url, json=wa_payload("MSG-AP-1", "setujui 1")),
                              call(anon, "POST", url, json=wa_payload("MSG-AP-2", "SETUJUI 1")),
                              call(anon, "POST", url, json=wa_payload("MSG-AP-1", "setujui 1")))
    await settle(80)
    a = await db.ai_actions.find_one({"id": aid})
    return {"hipotesis": "actions.approve memakai klaim pending→executing (agent/actions.py:116) → hanya satu eksekusi.",
            "kode": brief(rr), "status_aksi": a.get("status"), "error_aksi": (a.get("error") or "")[:120],
            "voucher_terbentuk": await db.cash_vouchers.count_documents({"description": "R4 W02 AI"}) - v0,
            "idempotency_key_tersimpan": bool(a.get("idempotency_key")),
            "balasan_terakhir": SENT["wa"][-2:]}


async def w03_telegram_replay(C, X):
    db = X["db"]
    admin = await db.users.find_one({"email": ROLES["admin"]})
    await db.digest_subscriptions.insert_one({"id": str(uuid.uuid4()), "user_id": admin["id"], "channel": "telegram",
                                              "target": "990001", "enabled": True, "deleted_at": None})
    upd = {"update_id": 777001, "message": {"message_id": 5, "chat": {"id": 990001}, "text": "/digest"}}
    anon = C["anon"]
    d0 = SENT["digest"]
    seq = [await call(anon, "POST", "/api/telegram/webhook", json=upd) for _ in range(3)]
    d1 = SENT["digest"]
    con = await gather_n(3, lambda i: call(anon, "POST", "/api/telegram/webhook", json=upd))
    return {"hipotesis": "routers/telegram.py tidak menyimpan update_id → update yang sama dikirim ulang Telegram "
                         "(retry saat non-2xx/timeout) memicu digest berulang; tanpa TELEGRAM_WEBHOOK_SECRET siapa pun bisa memicu.",
            "secret_env_terpasang": bool(os.environ.get("TELEGRAM_WEBHOOK_SECRET")),
            "berurutan_3x": {"kode": brief(seq), "digest_terkirim": d1 - d0},
            "bersamaan_3x": {"kode": counts(con), "digest_terkirim": SENT["digest"] - d1}}


async def w04_idempotency_key(C, X):
    db = X["db"]
    ba = X["banks"][0]
    out = {"hipotesis": "Tidak ada middleware yang membaca Idempotency-Key (grep: hanya dikirim oleh ai/agent/executor.py:73-74) "
                        "→ POST uang yang diulang klien setelah timeout membuat dokumen/JE ganda walau kuncinya sama."}
    key = str(uuid.uuid4())
    hdr = {"Idempotency-Key": key}
    # 1) voucher kas keluar diposting langsung (post_now) — diulang 2x dengan kunci sama
    body = {"direction": "out", "account_id": ba["id"], "date": TODAY, "description": "R4 W04 retry",
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 155000}], "post_now": True}
    rr = [await call(C["admin"], "POST", "/api/finance/cash-bank/vouchers", json=body, headers=hdr) for _ in range(2)]
    vids = [(data(j) or {}).get("id") for s, j, ok in rr if ok]
    out["voucher_post_now_2x"] = {"kode": brief(rr), "voucher": await db.cash_vouchers.count_documents({"description": "R4 W04 retry"}),
                                  "je": await db.journal_entries.count_documents({"source_id": {"$in": vids}, "deleted_at": None}),
                                  "status": [(await db.cash_vouchers.find_one({"id": v}) or {}).get("status") for v in vids]}
    # 2) AR receipt parsial diulang (timeout di HP) dengan kunci sama
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": "PT R4 Retry", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": "R4 W04", "qty": 1, "unit_price": 900000}]})
    inv = data(j) or {}
    if ok:
        await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
        k2 = {"Idempotency-Key": str(uuid.uuid4())}
        rr = [await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                         json={"amount": 300000, "receipt_date": TODAY, "bank_account_id": ba["id"]}, headers=k2) for _ in range(2)]
        d = await db.ar_invoices.find_one({"id": inv["id"]})
        out["ar_receipt_parsial_2x"] = {"kode": brief(rr), "receipts": await db.ar_receipts.count_documents({"invoice_id": inv["id"]}),
                                        "paid_amount": d.get("paid_amount"), "outstanding": d.get("outstanding")}
    else:
        out["ar_receipt_parsial_2x"] = {"setup_gagal": err(j)}
    # 3) kas kecil outlet diulang
    k3 = {"Idempotency-Key": str(uuid.uuid4())}
    pc = {"outlet_id": X["rst"], "type": "purchase", "txn_date": TODAY, "amount": 45000, "description": "R4 W04 bensin",
          "gl_account_id": X["coa_exp"]["id"]}
    rr = [await call(C["rst"], "POST", "/api/outlet/petty-cash", json=pc, headers=k3) for _ in range(2)]
    out["kas_kecil_2x"] = {"kode": brief(rr), "baris": await db.petty_cash_transactions.count_documents({"description": "R4 W04 bensin"})}
    # 4) GR diulang: dengan invoice_no sama (kontrol) vs tanpa invoice_no
    it = X["items"][1]
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 20, "unit": it.get("unit_default") or "pcs", "unit_cost": 5000, "tax_rate": 0}]})
    po = data(j) or {}
    if ok:
        await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
        await approve_all(C, "/api/procurement/pos", po["id"], ["admin", "finance", "exec"])

        def gr(inv_no):
            b = {"po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0,
                 "lines": [{"item_id": it["id"], "qty_ordered": 20, "qty_received": 5, "unit_cost": 5000}]}
            if inv_no:
                b["invoice_no"] = inv_no
            return b
        a = [await call(C["procurement"], "POST", "/api/procurement/grs", json=gr("INV-R4-W04")) for _ in range(2)]
        b = [await call(C["procurement"], "POST", "/api/procurement/grs", json=gr(None)) for _ in range(2)]
        out["gr_retry"] = {"dgn_invoice_no_2x": brief(a), "tanpa_invoice_no_2x": brief(b),
                           "gr_po": await db.goods_receipts.count_documents({"po_id": po["id"], "deleted_at": None}),
                           "ap_po": await db.ap_ledgers.count_documents({"po_id": po["id"]}) if True else None}
    else:
        out["gr_retry"] = {"setup_gagal": err(j)}
    # 5) urgent purchase diulang
    k5 = {"Idempotency-Key": str(uuid.uuid4())}
    up = {"outlet_id": X["cfs"], "purchase_date": TODAY, "payment_method_id": (X.get("petty") or {}).get("id") or X["pms"][0]["id"],
          "items": [{"name": "R4 W04 es batu", "qty": 1, "total": 30000, "gl_account_id": X["coa_exp"]["id"]}]}
    rr = [await call(C["cfs"], "POST", "/api/outlet/urgent-purchases", json=up, headers=k5) for _ in range(2)]
    out["urgent_purchase_2x"] = {"kode": brief(rr), "dokumen": await db.urgent_purchases.count_documents({"items.name": "R4 W04 es batu"})}
    # 6) reservasi publik nomor sama diulang berurutan (kontrol dup check)
    rb = {"outlet_id": X["cfs"], "reservation_date": "2026-12-26", "reservation_time": "18:00", "pax": 2,
          "customer_name": "Tamu Retry", "customer_phone": "081233344455"}
    rr = [await call(C["anon"], "POST", "/api/public/reservations", json=rb) for _ in range(2)]
    out["reservasi_retry_berurutan"] = brief(rr)
    out["middleware_idempotency"] = "tidak ada (grep 'Idempotency-Key|idempotency_key' di backend: hanya executor AI & ai_actions)"
    return out


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot",
                        env={**ENV, "RATE_LIMIT_PUBLIC_FORM": "100000", "WHATSAPP_WEBHOOK_SECRET": WA_SECRET}) as app:
        quiet()
        install_stubs()
        C = await clients(app)
        C["anon"] = await app.client()
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn in (("W01_wa_kirim_ulang", w01_wa_replay), ("W02_wa_setujui_ganda", w02_wa_ai_action_double),
                        ("W03_telegram_kirim_ulang", w03_telegram_replay), ("W04_idempotency_key", w04_idempotency_key)):
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, C, X)
        R.add("_stub_terkirim", wa=len(SENT["wa"]), tg=len(SENT["tg"]), digest=SENT["digest"])
    R.dump()

asyncio.run(main())
