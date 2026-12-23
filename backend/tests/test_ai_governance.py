"""Tata kelola Asisten AI (rencana §6.9, §8, §9, §11): batas anggaran KERAS per pengguna & per fitur, override per peran,
kebijakan berversi, peringatan admin di ambang, jam tenang notifikasi otomasi, kanal cadangan (WA → Telegram → email →
aplikasi), kartu kesehatan AI/WA. Tanpa jaringan & tanpa API berbayar (mongomock, model/gateway tiruan).

Data dibuat lewat produsen asli: pemakaian lewat `client.record_usage`, kebijakan lewat `client.update_policy`/PUT
/api/ai/policy, otomasi lewat `automations.create`, langganan Telegram lewat `owner_digest_service.upsert_subscription`,
run agen lewat `runtime.start_run`.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from core.config import settings
from tests.inprocess_api import client, fresh_db, make_user, run

OPUS = "claude-opus-5-5"
PERMS_OWNER = ["ai.agent.use", "ai.agent.automate", "outlet.daily_sales.read", "ai.wa.use"]


def usd_usage(usd: float) -> dict:
    """Pemakaian token Opus senilai `usd` ($20 / 1 jt token output)."""
    return {"output_tokens": int(round(usd / 20 * 1_000_000))}


@pytest.fixture()
def env(monkeypatch):
    db = fresh_db(monkeypatch, "ai_gov_test")
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from core import runtime_config
    runtime_config.invalidate()

    async def seed():
        for rid, name in (("r-kasir", "Kasir"), ("r-mgr", "Outlet Manager"), ("r-staf", "Staf"), ("r-boss", "Owner")):
            await db.roles.insert_one({"id": rid, "code": rid.upper().replace("-", "_"), "name": name,
                                       "permissions": PERMS_OWNER, "deleted_at": None})
        await db.roles.insert_one({"id": "r-admin", "code": "AI_ADMIN", "name": "Admin AI",
                                   "permissions": ["ai.agent.admin", "ai.agent.use"], "deleted_at": None})
        for uid, roles in (("u-kasir", ["r-kasir"]), ("u-mgr", ["r-mgr"]), ("u-dua", ["r-kasir", "r-staf"]),
                           ("u-boss", ["r-boss"]), ("u-admin", ["r-admin"])):
            await db.users.insert_one({"id": uid, "email": f"{uid}@contoh.test", "full_name": uid.upper(), "status": "active",
                                       "role_ids": roles, "outlet_ids": ["*"], "deleted_at": None})
    run(seed())
    return db


def U(uid, roles):
    return {"id": uid, "email": f"{uid}@contoh.test", "full_name": uid.upper(), "role_ids": roles,
            "permissions": PERMS_OWNER, "outlet_ids": ["*"]}


ADMIN = {"id": "u-admin", "full_name": "Admin AI", "role_ids": ["r-admin"]}


class FakeResp:
    def __init__(self):
        self.stop_reason, self.model, self.content = "end_turn", OPUS, []
        self.usage = {"input_tokens": 10, "output_tokens": 10}


def fake_model(monkeypatch):
    from services.ai import client as ai
    calls = []

    class Msgs:
        async def create(self, **kw):
            calls.append(kw)
            return FakeResp()

    class Fake:
        messages = Msgs()

        class beta:  # noqa: N801
            messages = Msgs()

    async def get_client(key=None):
        return Fake()
    monkeypatch.setattr(ai, "get_client", get_client)
    return calls


# ───────────────────────────── batas keras per pengguna & per fitur ─────────────────────────────

def test_user_budget_hard_limit_rejects_with_code(env, monkeypatch):
    from services.ai import client as ai
    calls = fake_model(monkeypatch)
    boss, staf = U("u-boss", ["r-boss"]), U("u-mgr", ["r-mgr"])

    async def go():
        await ai.update_policy({"user_monthly_budget_usd": 5}, user=ADMIN)
        assert (await ai.check_allowed(feature="agent", user=boss))["user_monthly_budget_usd"] == 5
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, usage=usd_usage(5))
        assert await ai.user_month_cost("u-boss") == pytest.approx(5)
        with pytest.raises(ai.AIPolicyDenied) as e:
            await ai.check_allowed(feature="agent", user=boss)
        assert e.value.code == "AI_BUDGET_USER_EXCEEDED" and e.value.status_code == 403
        assert e.value.reason == "budget_user_exceeded" and "$5.00 dari $5.00" in e.value.message
        assert isinstance(e.value, ai.AIUnavailable)              # pemanggil lama yang menangkap AIUnavailable tetap aman
        await ai.check_allowed(feature="agent", user=staf)         # pengguna lain tidak terpengaruh
        # semua fitur lewat create() ditolak SEBELUM model dipanggil
        n = len(calls)
        with pytest.raises(ai.AIPolicyDenied):
            await ai.create(feature="gl_categorize", user_id="u-boss", messages=[{"role": "user", "content": "x"}])
        assert len(calls) == n
        assert await ai.ask(system="s", user="u", feature="ocr_receipt", user_id="u-mgr") == ""   # pengguna lain jalan
        assert len(calls) == n + 1
        st = await ai.status_for(boss)
        assert st["available"] is False and st["reason"] == "budget_user_exceeded" and st["code"] == "AI_BUDGET_USER_EXCEEDED"
        # chat agen menolak di depan (bukan run yang gagal di tengah)
        from services.ai.agent import runtime
        with pytest.raises(ai.AIPolicyDenied):
            await runtime.start_run(boss, message="halo")
    run(go())


def test_feature_budget_rejects_only_that_feature(env, monkeypatch):
    from services.ai import client as ai
    fake_model(monkeypatch)
    boss = U("u-boss", ["r-boss"])

    async def go():
        out = await ai.update_policy({"feature_budgets_usd": {"ocr_receipt": 1, "seo": 0}}, user=ADMIN)
        assert out["feature_budgets_usd"] == {"ocr_receipt": 1.0}          # 0 = tanpa batas (dibuang)
        await ai.record_usage(feature="ocr_receipt", user_id=None, model=OPUS, usage=usd_usage(1.2))
        with pytest.raises(ai.AIPolicyDenied) as e:
            await ai.check_allowed(feature="ocr_receipt", user=boss)
        assert e.value.code == "AI_BUDGET_FEATURE_EXCEEDED" and "OCR struk" in e.value.message
        with pytest.raises(ai.AIPolicyDenied):                                 # juga fitur tanpa pengguna (sistem)
            await ai.check_allowed(feature="ocr_receipt")
        await ai.check_allowed(feature="agent", user=boss)
        with pytest.raises(Exception):
            await ai.update_policy({"feature_budgets_usd": {"Bukan Fitur!": 1}}, user=ADMIN)
    run(go())


def test_agent_run_stops_with_clear_message_when_budget_hit_mid_run(env, monkeypatch):
    """Batas tercapai di tengah run → jawaban berisi pesan batas (bukan "terjadi galat")."""
    from services.ai import client as ai
    from services.ai.agent import runtime
    boss = U("u-boss", ["r-boss"])

    async def call_model(*a, **kw):
        raise ai.AIPolicyDenied("budget_user_exceeded", "AI_BUDGET_USER_EXCEEDED", "Batas pemakaian AI Anda tercapai.")
    monkeypatch.setattr(runtime, "_call_model", call_model)

    async def go():
        st = await runtime.start_run(boss, message="analisis sales")
        for _ in range(100):
            r = await runtime.get_run(st["run_id"], boss)
            if r["status"] != "running":
                break
            await asyncio.sleep(0.02)
        assert r["status"] == "failed" and r["answer"]["text"] == "Batas pemakaian AI Anda tercapai."
        assert r["error"].startswith("AI_BUDGET_USER_EXCEEDED")
    run(go())


# ───────────────────────────── override per peran ─────────────────────────────

def test_role_overrides_disable_ai_writes_and_budget(env, monkeypatch):
    from core.exceptions import ValidationError
    from services.ai import client as ai
    from services.ai.agent import actions

    async def go():
        pol = await ai.update_policy({"role_overrides": [
            {"role_id": "r-kasir", "enabled": False},
            {"role_id": "r-mgr", "write_actions_enabled": False, "budget_mode": "limit", "user_monthly_budget_usd": 2},
            {"role_id": "r-boss", "budget_mode": "unlimited"},
            {"role_id": "r-staf"},                                              # sama dengan bawaan → dibuang
        ], "user_monthly_budget_usd": 1}, user=ADMIN)
        assert [o["role_id"] for o in pol["role_overrides"]] == ["r-kasir", "r-mgr", "r-boss"]
        assert pol["role_overrides"][0]["role_name"] == "Kasir"
        # peran dinonaktifkan
        with pytest.raises(ai.AIPolicyDenied) as e:
            await ai.check_allowed(feature="agent", user=U("u-kasir", ["r-kasir"]))
        assert e.value.code == "AI_DISABLED_FOR_ROLE"
        assert (await ai.status_for(U("u-kasir", ["r-kasir"])))["reason"] == "ai_disabled_role"
        # beberapa peran → nilai paling longgar (r-staf tanpa override = kebijakan umum → AI aktif)
        await ai.check_allowed(feature="agent", user=U("u-dua", ["r-kasir", "r-staf"]))
        # role_ids dibaca dari DB bila tidak ada di dict pengguna
        with pytest.raises(ai.AIPolicyDenied):
            await ai.check_allowed(feature="agent", user_id="u-kasir")
        # aksi tulis AI dimatikan untuk peran → usulan ditolak berkode
        mgr = U("u-mgr", ["r-mgr"])
        eff = await ai.effective_policy(mgr)
        assert eff["write_actions_enabled"] is False and eff["write_role_disabled"] and eff["user_monthly_budget_usd"] == 2
        with pytest.raises(ValidationError) as ve:
            await actions.propose(user=mgr, session_id="s1", run_id="r1", summary="x", items=[{"op_id": "x"}])
        assert ve.value.code == "AI_WRITES_DISABLED_FOR_ROLE"
        # batas khusus peran (2) menggantikan bawaan (1); peran tanpa batas → tidak dibatasi
        await ai.record_usage(feature="agent", user_id="u-mgr", model=OPUS, usage=usd_usage(1.5))
        await ai.check_allowed(feature="agent", user=mgr)
        await ai.record_usage(feature="agent", user_id="u-mgr", model=OPUS, usage=usd_usage(0.6))
        with pytest.raises(ai.AIPolicyDenied):
            await ai.check_allowed(feature="agent", user=mgr)
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, usage=usd_usage(50))
        assert (await ai.check_allowed(feature="agent", user=U("u-boss", ["r-boss"])))["user_monthly_budget_usd"] is None
        # tombol darurat global tetap menang atas override
        await ai.update_policy({"enabled": False}, user=ADMIN)
        assert (await ai.status_for(U("u-boss", ["r-boss"])))["reason"] == "ai_disabled_policy"
        # validasi
        with pytest.raises(ValidationError):
            await ai.update_policy({"role_overrides": [{"role_id": "r-hantu", "enabled": False}]}, user=ADMIN)
        with pytest.raises(ValidationError):
            await ai.update_policy({"role_overrides": [{"role_id": "r-mgr", "budget_mode": "limit"}]}, user=ADMIN)
        with pytest.raises(ValidationError):
            await ai.update_policy({"role_overrides": [{"role_id": "r-mgr", "enabled": False},
                                                       {"role_id": "r-mgr", "enabled": False}]}, user=ADMIN)
    run(go())


def test_apply_role_overrides_most_permissive():
    from services.ai.client import apply_role_overrides
    pol = {"enabled": True, "write_actions_enabled": True, "user_monthly_budget_usd": 3, "role_overrides": [
        {"role_id": "a", "enabled": False, "write_actions_enabled": False, "budget_mode": "inherit"},
        {"role_id": "b", "enabled": True, "write_actions_enabled": False, "budget_mode": "limit", "user_monthly_budget_usd": 9}]}
    assert apply_role_overrides(pol, [])["user_monthly_budget_usd"] == 3                       # tanpa peran = umum
    e = apply_role_overrides(pol, ["a", "b"])
    assert e["enabled"] and not e["write_actions_enabled"] and e["user_monthly_budget_usd"] == 9
    e = apply_role_overrides(pol, ["a"])
    assert not e["enabled"] and e["role_disabled"] and e["user_monthly_budget_usd"] == 3
    assert apply_role_overrides({**pol, "user_monthly_budget_usd": None}, ["b", "a"])["user_monthly_budget_usd"] is None


# ───────────────────────────── kebijakan berversi + API ─────────────────────────────

def test_policy_versions_saved_and_listed(env):
    from services.ai import client as ai

    async def go():
        assert (await ai.get_policy())["version"] == 0
        v1 = await ai.update_policy({"user_monthly_budget_usd": 10}, user=ADMIN)
        v2 = await ai.update_policy({"quiet_hours": {"enabled": True, "start": "21:00", "end": "07:00"},
                                     "alert_pct": 70}, user=ADMIN)
        assert (v1["version"], v2["version"]) == (1, 2)
        same = await ai.update_policy({"alert_pct": 70}, user=ADMIN)               # tanpa perubahan → tanpa versi baru
        assert same["version"] == 2
        rows = await ai.policy_versions()
        assert [r["version"] for r in rows] == [2, 1]
        assert rows[0]["changed"] == ["alert_pct", "quiet_hours"] and rows[1]["changed"] == ["user_monthly_budget_usd"]
        assert rows[0]["created_by"] == "u-admin" and rows[0]["created_by_name"] == "Admin AI"
        assert rows[1]["policy"]["user_monthly_budget_usd"] == 10 and rows[0]["policy"]["quiet_hours"]["enabled"] is True
        assert isinstance(rows[0]["created_at"], str) and rows[0]["created_at"].endswith("+00:00")
        p = await ai.get_policy()
        assert p["version"] == 2 and p["user_monthly_budget_usd"] == 10
        p["role_overrides"].append({"x": 1})                                       # salinan — default tidak tercemar
        assert (await ai.get_policy())["role_overrides"] == []
        audit = await env.audit_log.count_documents({"entity_type": "ai_policy", "action": "update"})
        assert audit == 2
    run(go())


def test_policy_api_roles_versions_and_validation(env, monkeypatch):
    async def go():
        hdr = await make_user(env, ["ai.agent.admin", "ai.agent.use"], uid="u-api")
        user_hdr = await make_user(env, ["ai.agent.use"], uid="u-biasa")
        async with client() as c:
            r = await c.get("/api/ai/policy", headers=hdr)
            assert r.status_code == 200
            d = r.json()["data"]
            assert {"id": "r-kasir", "name": "Kasir"}.items() <= next(x for x in d["roles"] if x["id"] == "r-kasir").items()
            assert any(f["id"] == "agent" for f in d["features"]) and d["version"] == 0
            body = {"user_monthly_budget_usd": 4, "feature_budgets_usd": {"agent": 50},
                    "role_overrides": [{"role_id": "r-kasir", "enabled": False, "write_actions_enabled": True,
                                        "budget_mode": "inherit", "user_monthly_budget_usd": None}],
                    "quiet_hours": {"enabled": True, "start": "22:00", "end": "06:30"}, "expected_version": 0}
            r = await c.put("/api/ai/policy", json=body, headers=hdr)
            assert r.status_code == 200, r.text
            assert r.json()["data"]["version"] == 1 and r.json()["data"]["quiet_hours"]["end"] == "06:30"
            assert (await c.put("/api/ai/policy", json={"budget_per_user": 4, "expected_version": 1}, headers=hdr)).status_code == 422
            r = await c.put("/api/ai/policy", json={"quiet_hours": {"start": "25:00"}, "expected_version": 1}, headers=hdr)
            assert r.status_code == 400 and r.json()["errors"][0]["field"] == "quiet_hours.start"
            r = await c.get("/api/ai/policy/versions", headers=hdr)
            assert r.status_code == 200 and r.json()["data"][0]["version"] == 1
            assert (await c.get("/api/ai/policy/versions", headers=user_hdr)).status_code == 403
            st = (await c.get("/api/ai/status", headers=user_hdr)).json()["data"]
            assert st["available"] is True
    run(go())


def test_chat_endpoint_returns_403_code_when_role_disabled(env, monkeypatch):
    from services.ai import client as ai

    async def go():
        hdr = await make_user(env, ["ai.agent.use"], uid="u-chat")
        await ai.update_policy({"role_overrides": [{"role_id": "r-u-chat", "enabled": False}]}, user=ADMIN)
        async with client() as c:
            r = await c.post("/api/ai/agent/chat", json={"message": "halo"}, headers=hdr)
            assert r.status_code == 403
            err = r.json()["errors"][0]
            assert err["code"] == "AI_DISABLED_FOR_ROLE" and "peran Anda" in err["message"]
            st = (await c.get("/api/ai/status", headers=hdr)).json()["data"]
            assert st["available"] is False and st["reason"] == "ai_disabled_role" and st["message"]
    run(go())


# ───────────────────────────── peringatan admin di ambang ─────────────────────────────

def test_user_budget_alerts_admin_once_then_user_at_100(env):
    from services.ai import client as ai

    async def go():
        await ai.update_policy({"user_monthly_budget_usd": 10, "alert_pct": 80}, user=ADMIN)
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, usage=usd_usage(8.2))
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, usage=usd_usage(0.1))
        admin = await env.notifications.find({"user_id": "u-admin", "source_type": "ai_budget"}).to_list(10)
        assert len(admin) == 1 and "U-BOSS 80% dari batas per pengguna" in admin[0]["title"]
        assert not await env.notifications.find_one({"user_id": "u-boss"})
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, usage=usd_usage(2))
        titles = [n["title"] for n in await env.notifications.find({"user_id": "u-admin"}).to_list(10)]
        assert any("100%" in t for t in titles) and len(titles) == 2
        mine = await env.notifications.find_one({"user_id": "u-boss"})
        assert mine and "Batas pemakaian AI Anda" in mine["title"]
        # fitur: peringatan sekali di ambang
        await ai.update_policy({"feature_budgets_usd": {"seo": 1}}, user=ADMIN)
        await ai.record_usage(feature="seo", user_id=None, model=OPUS, usage=usd_usage(0.85))
        await ai.record_usage(feature="seo", user_id=None, model=OPUS, usage=usd_usage(0.01))
        seo = await env.notifications.find({"user_id": "u-admin", "title": {"$regex": "SEO konten"}}).to_list(10)
        assert len(seo) == 1 and "80%" in seo[0]["title"]
    run(go())


# ───────────────────────────── jam tenang ─────────────────────────────

WIB_2230 = datetime(2026, 12, 22, 15, 30, tzinfo=timezone.utc)     # 22:30 WIB
WIB_1230 = datetime(2026, 12, 22, 5, 30, tzinfo=timezone.utc)      # 12:30 WIB


def test_quiet_hours_window_math():
    from core.clock import TZ
    from services.ai import quiet_hours as qh
    at = lambda h, m: datetime(2026, 12, 22, h, m, tzinfo=TZ)        # noqa: E731
    assert qh.in_window(at(22, 0), "21:00", "07:00") and qh.in_window(at(6, 59), "21:00", "07:00")
    assert not qh.in_window(at(7, 0), "21:00", "07:00") and not qh.in_window(at(12, 0), "21:00", "07:00")
    assert qh.in_window(at(13, 30), "13:00", "15:00") and not qh.in_window(at(15, 0), "13:00", "15:00")
    assert qh.window_end(at(22, 0), "21:00", "07:00") == at(7, 0).replace(day=23)
    assert qh.window_end(at(1, 0), "21:00", "07:00") == at(7, 0)
    with pytest.raises(Exception):
        qh.normalize({"start": "07:00", "end": "07:00"})
    assert qh.normalize({"start": "7:05", "end": "21:00", "enabled": True})["start"] == "07:05"


def test_quiet_hours_global_and_user_pref(env):
    from services.ai import client as ai, prefs, quiet_hours as qh

    async def go():
        assert await qh.defer_until("u-boss", WIB_2230) is None                      # bawaan mati
        await ai.update_policy({"quiet_hours": {"enabled": True, "start": "21:00", "end": "07:00"}}, user=ADMIN)
        until = await qh.defer_until("u-boss", WIB_2230)
        assert until == datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)            # 07:00 WIB besok
        assert await qh.defer_until("u-boss", WIB_1230) is None
        boss = U("u-boss", ["r-boss"])
        p = await prefs.set_prefs(boss, quiet_hours={"mode": "mati"})
        assert p["quiet_hours"]["mode"] == "mati" and p["quiet_hours_effective"] is None
        assert await qh.defer_until("u-boss", WIB_2230) is None
        p = await prefs.set_prefs(boss, quiet_hours={"mode": "atur", "start": "12:00", "end": "13:00"})
        assert p["quiet_hours_effective"] == {"start": "12:00", "end": "13:00", "sumber": "pengguna"}
        assert p["practice"] is False                                               # field lain tidak tersentuh
        assert await qh.defer_until("u-boss", WIB_1230) == datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
        await prefs.set_prefs(boss, practice=True)
        assert (await prefs.get_prefs(boss))["quiet_hours"]["mode"] == "atur"         # practice saja → jam tenang tetap
    run(go())


@pytest.fixture()
def owner(env):
    async def seed():
        await env.roles.insert_one({"id": "r-own", "code": "OWN", "name": "Pemilik", "permissions": PERMS_OWNER,
                                    "deleted_at": None})
        await env.users.insert_one({"id": "u-own", "email": "own@contoh.test", "full_name": "Pemilik", "status": "active",
                                    "role_ids": ["r-own"], "outlet_ids": ["*"], "deleted_at": None})
        await env.outlets.insert_one({"id": "o1", "name": "Lounge", "brand_id": "b1", "deleted_at": None})
        from services.ai.agent.datasets import resolve_period
        await env.daily_sales.insert_one({"id": "d1", "outlet_id": "o1", "sales_date": resolve_period("yesterday")[0],
                                          "status": "validated", "grand_total": 3_200_000, "deleted_at": None})
    run(seed())
    from core.security import load_active_user
    return run(load_active_user("u-own"))


def _cond(**kw):
    return {"name": "Sales rendah", "kind": "kondisi", "schedule": {"freq": "daily", "time": "08:00"},
            "condition": {"template": "sales_low", "threshold": 5_000_000}, **kw}


def test_quiet_hours_defers_normal_but_not_critical(env, owner, monkeypatch):
    from services.ai import automations as auto, client as ai, notify, quiet_hours as qh
    clock = {"now": WIB_2230}
    monkeypatch.setattr(qh, "now_utc", lambda: clock["now"])
    monkeypatch.setattr(notify, "now_utc", lambda: clock["now"])

    async def go():
        await ai.update_policy({"quiet_hours": {"enabled": True, "start": "21:00", "end": "07:00"}}, user=ADMIN)
        a = await auto.create(_cond(channels=["app"]), owner)
        assert a["priority"] == "normal" and a["fallback"] == []
        r = await auto.run_now(a["id"], owner)
        assert r["status"] == "terpenuhi" and r["terkirim"] == [] and r["ditunda_sampai"] == "2026-12-23T00:00:00+00:00"
        assert not await env.notifications.find_one({"user_id": "u-own"})
        q = await env.ai_notify_queue.find_one({})
        assert q["status"] == "queued" and q["automation_run_id"] == r["id"]
        assert await notify.flush_due() == 0                                     # belum waktunya
        clock["now"] = datetime(2026, 12, 23, 0, 1, tzinfo=timezone.utc)        # 07:01 WIB
        await auto.tick()
        n = await env.notifications.find_one({"user_id": "u-own", "type": "ai_automation"})
        assert n and "3.200.000" in n["body"]
        assert (await env.ai_notify_queue.find_one({}))["status"] == "sent"
        rec = await env.ai_automation_runs.find_one({"id": r["id"]})
        assert rec["terkirim"] == ["app"] and rec["dikirim_at"]
        assert await notify.flush_due() == 0                                     # tidak dikirim dua kali
        # prioritas kritis: langsung walau jam tenang
        clock["now"] = WIB_2230
        k = await auto.create(_cond(name="Kritis", priority="kritis"), owner)
        r = await auto.run_now(k["id"], owner)
        assert r["terkirim"] == ["app"] and r["ditunda_sampai"] is None
    run(go())


# ───────────────────────────── kanal cadangan ─────────────────────────────

def test_channel_fallback_order(env, owner, monkeypatch):
    from services import email_service, owner_digest_service, telegram_service
    from services.ai import automations as auto, notify
    tg, mails = [], []
    tg_ok = {"v": True}

    async def tg_send(chat, text, **kw):
        tg.append((chat, text, kw.get("parse_mode")))
        return {"sent": tg_ok["v"], "status": "ok" if tg_ok["v"] else "telegram_error"}

    async def mail(to, subject, html, **kw):
        mails.append((to, subject))
        return {"status": "sent"}
    monkeypatch.setattr(telegram_service, "send_message", tg_send)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    from core import runtime_config
    runtime_config.invalidate()

    async def go():
        await owner_digest_service.upsert_subscription("u-own", channel="telegram", target="99887766")
        a = await auto.create(_cond(channels=["whatsapp"], fallback=["telegram", "email"]), owner)
        r = await auto.run_now(a["id"], owner)
        assert r["terkirim"] == ["telegram"] and r["cadangan"] == ["telegram"]
        assert r["gagal_kanal"] == {"whatsapp": "WhatsApp belum ditautkan"}
        assert tg[-1][0] == "99887766" and tg[-1][2] == "HTML" and "<b>Otomasi: Sales rendah</b>" in tg[-1][1]
        assert not mails
        # Telegram gagal → email (berikutnya di urutan)
        tg_ok["v"] = False
        monkeypatch.setattr(email_service, "send_email", mail)
        r = await auto.run_now(a["id"], owner)
        assert r["terkirim"] == ["email"] and r["cadangan"] == ["email"] and mails[-1][0] == ["own@contoh.test"]
        assert set(r["gagal_kanal"]) == {"whatsapp", "telegram"}
        # semua gagal → notifikasi aplikasi sebagai jaring pengaman
        async def mail_mocked(*a, **k):
            return {"status": "mocked"}
        monkeypatch.setattr(email_service, "send_email", mail_mocked)
        r = await auto.run_now(a["id"], owner)
        assert r["terkirim"] == ["app"] and r["gagal_kanal"]["email"] == "Layanan email belum dikonfigurasi"
        # kanal utama app + WA: WA gagal → cadangan tetap dicoba
        tg_ok["v"] = True
        b = await auto.create(_cond(name="Dua kanal", channels=["app", "whatsapp"], fallback=["telegram"]), owner)
        r = await auto.run_now(b["id"], owner)
        assert r["terkirim"] == ["app", "telegram"]
        # validasi kanal
        with pytest.raises(Exception):
            await auto.create(_cond(channels=["sms"]), owner)
        with pytest.raises(Exception):
            await auto.create(_cond(priority="darurat"), owner)
        # send_now langsung: kanal cadangan yang juga kanal utama tidak diulang
        res = await notify.send_now(owner, {"title": "t", "text": "x"}, ["telegram"], ["telegram", "app"])
        assert res["terkirim"] == ["telegram"] and res["cadangan"] == []
    run(go())


def test_whatsapp_channel_uses_linked_number(env, owner, monkeypatch):
    from services import whatsapp_service
    from services.ai import automations as auto
    sent = []

    async def fake_send(to, text, **kw):
        sent.append((to, text))
        return {"sent": True}
    monkeypatch.setattr(whatsapp_service, "send_message", fake_send)

    async def go():
        await env.wa_links.insert_one({"id": "l1", "user_id": "u-own", "status": "active", "jid": "62811@s.whatsapp.net"})
        a = await auto.create(_cond(channels=["whatsapp"], fallback=["email"]), owner)
        r = await auto.run_now(a["id"], owner)
        assert r["terkirim"] == ["whatsapp"] and r["cadangan"] == [] and sent[-1][0] == "62811@s.whatsapp.net"
        assert "*Otomasi: Sales rendah*" in sent[-1][1]
    run(go())


# ───────────────────────────── kesehatan AI/WA ─────────────────────────────

def test_health_report_counts(env, monkeypatch):
    from services.ai import client as ai, stats
    from services.ai.agent import runtime
    boss = U("u-boss", ["r-boss"])

    async def call_model(*a, **kw):
        raise RuntimeError("model mati")
    monkeypatch.setattr(runtime, "_call_model", call_model)

    async def go():
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, usage=usd_usage(0.1), latency_ms=1000)
        await ai.record_usage(feature="agent", user_id="u-boss", model=OPUS, latency_ms=3000, status_="error", error="x")
        st = await runtime.start_run(boss, message="halo")
        for _ in range(100):
            if (await runtime.get_run(st["run_id"], boss))["status"] != "running":
                break
            await asyncio.sleep(0.02)
        h = await stats.health_report()
        assert h["ai"]["available"] and not h["ai"]["kill_switch"]
        assert h["run_24j"]["gagal"] == 1 and h["run_24j"]["total"] == 1
        assert h["model_24j"] == {"panggilan": 2, "galat": 1, "latensi_rata2_ms": 2000, "latensi_maks_ms": 3000}
        assert h["otomasi"]["notifikasi_tertunda"] == 0 and h["whatsapp"]["state"] == "not_checked"
        assert h["whatsapp"]["tertaut"] == 0
        await ai.update_policy({"enabled": False}, user=ADMIN)
        h = await stats.health_report()
        assert h["ai"]["kill_switch"] and h["ai"]["reason"] == "ai_disabled_policy"
    run(go())


def test_health_endpoint_admin_only(env):
    async def go():
        adm = await make_user(env, ["ai.agent.admin"], uid="u-h1")
        usr = await make_user(env, ["ai.agent.use"], uid="u-h2")
        async with client() as c:
            r = await c.get("/api/ai/health", headers=adm)
            assert r.status_code == 200 and "run_24j" in r.json()["data"]
            assert (await c.get("/api/ai/health", headers=usr)).status_code == 403
    run(go())


def test_queued_notifications_in_my_data_export_and_delete(env, owner, monkeypatch):
    """UU PDP (data saya): notifikasi tertunda berisi hasil AI pengguna → ikut diekspor & dihapus."""
    from services.ai import client as ai, notify, privacy, quiet_hours as qh
    monkeypatch.setattr(qh, "now_utc", lambda: WIB_2230)

    async def go():
        await ai.update_policy({"quiet_hours": {"enabled": True, "start": "21:00", "end": "07:00"}}, user=ADMIN)
        res = await notify.deliver(owner, {"title": "Otomasi: x", "text": "rahasia"}, channels=["app"])
        assert res["ditunda_sampai"] and res["terkirim"] == []
        exp = await privacy.export_my_data(owner)
        assert len(exp["notifikasi_tertunda"]) == 1 and exp["notifikasi_tertunda"][0]["msg"]["text"] == "rahasia"
        out = await privacy.delete_my_data(owner)
        assert out["notifikasi_tertunda"] == 1 and await env.ai_notify_queue.count_documents({}) == 0
    run(go())
