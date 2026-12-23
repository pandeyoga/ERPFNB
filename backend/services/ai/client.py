"""Satu pintu ke Claude (Anthropic API) untuk semua fitur AI ERP.

Menggantikan `emergentintegrations` + `EMERGENT_LLM_KEY` (Emergent). Semua fitur AI — fitur lama (OCR, kategori GL,
generator jurnal, briefing, dll.) dan agen — memanggil `create()` / `ask()` di sini, sehingga:

- kunci & model diatur di satu tempat: `ANTHROPIC_API_KEY`, `AI_MODEL` (Admin → Integrations; DB > env);
- kebijakan AI (`system_settings.key = "ai_policy"`): tombol darurat `enabled`, anggaran bulanan global (peringatan, bukan
  batas keras — keputusan D6), ambang peringatan; batas keras per pengguna & per fitur, override per peran
  (`effective_policy`/`check_allowed`); setiap simpan = versi baru di `ai_policy_versions` (§8 "tersimpan berversi");
- pemakaian & biaya dicatat per fitur/pengguna di `ai_usage`;
- penolakan model (stop_reason `refusal`) memakai *server-side fallback* Anthropic (beta);
- `stream_create()` = versi streaming `create()` (teks mengalir ke `on_text`) dengan gerbang & pencatatan yang sama.

Rencana: docs/ai/AGENTIC_AI_PLAN_2026-11-25.md §6.2.
"""
from __future__ import annotations

import base64
import copy
import inspect
import logging
import re
import time
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional, Union

from pymongo import ReturnDocument

from core.clock import as_utc, now_utc, period_now
from core.config import settings
from core.db import get_db
from core.exceptions import AuroraException, ConflictError, ValidationError
from core.runtime_config import get_setting
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.ai")

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Harga per 1 juta token (USD): input, output. Cache read ±0,05× input, cache write ±1,25× input.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}

POLICY_KEY = "ai_policy"
# Pemanggil tanpa pengguna (job terjadwal, tes koneksi admin) WAJIB menyatakannya: `user_id=SYSTEM_USER`. Dulu `user_id`
# opsional dan yang lupa mengirimnya diam-diam melewati batas per pengguna & override peran.
# `tests/test_ai_review_fixes.py` memindai semua pemanggil.
SYSTEM_USER = "system"
# Jam tenang notifikasi otomasi AI (WIB, `core.clock`): bawaan MATI — admin menyalakan di Pengaturan AI; pengguna boleh
# mengatur sendiri (Monitor & Otomasi → Jam tenang saya, `ai_user_prefs.quiet_hours`). Lihat services/ai/quiet_hours.py.
DEFAULT_QUIET_HOURS: dict[str, Any] = {"enabled": False, "start": "21:00", "end": "07:00"}
DEFAULT_POLICY: dict[str, Any] = {
    "enabled": True,               # tombol darurat: False = semua fitur AI berhenti
    "write_actions_enabled": True,  # False = agen hanya boleh membaca/mengusulkan, tidak mengeksekusi
    "monthly_budget_usd": None,     # None = tanpa anggaran
    "alert_pct": 80,                # peringatan ke admin AI saat pemakaian ≥ x% anggaran
    "agent_effort": "high",         # effort Claude untuk agen (low|medium|high|xhigh|max)
    "agent_max_steps": 15,          # batas langkah alat per permintaan
    "practice_mode": False,         # mode latihan untuk semua: usulan aksi disetujui → disimulasikan, tidak dijalankan
    "mask_pii": True,               # samarkan data pribadi (telepon, email, NIK, NPWP, rekening, alamat) sebelum ke model
                                    # (S-20 / E-56 / KP-05: aktif bawaan; admin AI boleh mematikan)
    "retention_days": None,         # hapus percakapan/run/file AI & log WA lebih tua dari N hari (None = simpan)
    # Tata kelola per pengguna / fitur / peran (§8–§9). Dua batas di bawah = batas KERAS: permintaan baru ditolak dengan
    # kode galat khusus (AIPolicyDenied). `monthly_budget_usd` di atas tetap peringatan saja (D6).
    "user_monthly_budget_usd": None,  # batas bawaan per pengguna per bulan (None = tanpa batas)
    "feature_budgets_usd": {},        # {fitur: batas USD per bulan untuk semua pengguna}; fitur tanpa entri = tanpa batas
    "role_overrides": [],             # [{role_id, role_name, enabled, write_actions_enabled, budget_mode, user_monthly_budget_usd}]
    "quiet_hours": DEFAULT_QUIET_HOURS,
}
BUDGET_MODES = ("inherit", "unlimited", "limit")   # batas per pengguna untuk peran: ikut bawaan | tanpa batas | batas khusus
MAX_ROLE_OVERRIDES = 100

# Label fitur (`ai_usage.feature`) untuk layar anggaran per fitur. Fitur baru tetap bisa dibatasi (nama apa pun yang
# cocok `_FEATURE_RE`); label ini hanya untuk tampilan.
FEATURE_LABELS: dict[str, str] = {
    "agent": "Asisten AI (agen)", "gl_categorize": "Kategori GL otomatis", "ocr_receipt": "OCR struk / invoice",
    "journal_generator": "Generator jurnal", "exec_qa": "Executive Q&A", "exec_qa_legacy": "Insights (lama)",
    "opname_variance": "Analisis selisih opname", "vendor_recommend": "Rekomendasi vendor",
    "daily_briefing": "Daily briefing", "seo": "SEO konten", "ai_recon": "Rekonsiliasi bank AI",
    "close_assistant": "Asisten tutup buku", "knowledge_ocr": "Baca dokumen pengetahuan",
    "pricelist_read": "Baca price list supplier", "settlement_read": "Baca settlement EDC/QRIS",
    "smart_import_map": "Impor Cerdas (pemetaan kolom)", "vendor_statement_read": "Baca statement supplier",
}
_FEATURE_RE = re.compile(r"^[a-z][a-z0-9_]{1,49}$")


class AIUnavailable(Exception):
    """AI dimatikan (kebijakan/env) atau kunci belum diisi. `reason` dipakai UI."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


class AIPolicyDenied(AIUnavailable, AuroraException):
    """Ditolak kebijakan per peran atau batas anggaran KERAS (per pengguna / per fitur).

    Turunan `AIUnavailable` (pemanggil lama yang menangkapnya tetap aman) sekaligus `AuroraException`: bila tidak
    ditangkap, menjadi amplop galat standar `{code, message}` (HTTP 403) — bukan 500. Kode:
    `AI_DISABLED_FOR_ROLE`, `AI_BUDGET_USER_EXCEEDED`, `AI_BUDGET_FEATURE_EXCEEDED`."""

    def __init__(self, reason: str, code: str, message: str, status_code: int = 403):
        super().__init__(reason, message)
        self.code, self.status_code, self.message, self.field = code, status_code, message, None


# ---------------- konfigurasi ----------------

async def _policy_doc() -> Optional[dict]:
    try:
        return await get_db().system_settings.find_one({"key": POLICY_KEY}, {"_id": 0})
    except Exception:  # noqa: BLE001
        return None


async def get_policy() -> dict:
    """Kebijakan global (salinan — aman diubah pemanggil) + `version` (naik setiap simpan; 0 = belum pernah disimpan)."""
    doc = await _policy_doc()
    out = copy.deepcopy({**DEFAULT_POLICY, **((doc or {}).get("value") or {})})
    out["version"] = int((doc or {}).get("version") or 0)
    return out


def _usd_or_none(v: Any, field: str) -> Optional[float]:
    if v in (None, "", 0):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValidationError("Harus berupa angka USD", field=field)
    if f < 0 or f != f or f in (float("inf"), float("-inf")):
        raise ValidationError("Harus angka USD ≥ 0", field=field)
    return round(f, 2) or None


async def _normalize_role_overrides(rows: list, roles: dict[str, dict], known: set[str]) -> list[dict]:
    """Validasi override per peran: peran harus ada (layar Peran), tanpa duplikat; baris yang sama dengan bawaan
    (AI aktif, aksi tulis aktif, batas ikut bawaan) dibuang. `known` = peran yang sudah punya override: bila perannya
    kini terhapus, barisnya dibuang (yatim) — dulu ditolak, sehingga satu peran terhapus mengunci seluruh pengaturan AI."""
    if len(rows) > MAX_ROLE_OVERRIDES:
        raise ValidationError(f"Maks. {MAX_ROLE_OVERRIDES} override peran", field="role_overrides")
    out, seen = [], set()
    for i, r in enumerate(rows):
        r = dict(r or {})
        rid = str(r.get("role_id") or "").strip()
        if rid not in roles and rid in known:
            continue
        if rid not in roles:
            raise ValidationError(f"Peran tidak dikenal: {rid or '(kosong)'}", field=f"role_overrides.{i}.role_id")
        if rid in seen:
            raise ValidationError("Satu peran hanya boleh punya satu override", field=f"role_overrides.{i}.role_id")
        seen.add(rid)
        mode = r.get("budget_mode") or "inherit"
        if mode not in BUDGET_MODES:
            raise ValidationError("budget_mode harus inherit | unlimited | limit", field=f"role_overrides.{i}.budget_mode")
        limit = _usd_or_none(r.get("user_monthly_budget_usd"), f"role_overrides.{i}.user_monthly_budget_usd")
        if mode == "limit" and not limit:
            raise ValidationError("Isi batas USD per pengguna untuk peran ini (> 0)",
                                  field=f"role_overrides.{i}.user_monthly_budget_usd")
        row = {"role_id": rid, "role_name": roles[rid].get("name") or roles[rid].get("code") or rid,
               "enabled": r.get("enabled") is not False, "write_actions_enabled": r.get("write_actions_enabled") is not False,
               "budget_mode": mode, "user_monthly_budget_usd": limit if mode == "limit" else None}
        if row["enabled"] and row["write_actions_enabled"] and mode == "inherit":
            continue
        out.append(row)
    return out


async def _merge_policy(cur: dict, patch: dict) -> tuple[dict, list[dict]]:
    """Kebijakan `cur` + `patch` yang sudah dinormalkan → (kebijakan baru tanpa `version`, override peran yatim yang dibuang)."""
    from services import user_admin_service
    from services.ai import quiet_hours
    out = {k: v for k, v in cur.items() if k != "version"}
    if "enabled" in patch:
        out["enabled"] = bool(patch["enabled"])
    if "write_actions_enabled" in patch:
        out["write_actions_enabled"] = bool(patch["write_actions_enabled"])
    if "monthly_budget_usd" in patch:
        v = patch["monthly_budget_usd"]
        out["monthly_budget_usd"] = None if v in (None, "", 0) else max(0.0, float(v))
    if "alert_pct" in patch:
        out["alert_pct"] = min(100, max(1, int(patch["alert_pct"] or 80)))
    if patch.get("agent_effort") in ("low", "medium", "high", "xhigh", "max"):
        out["agent_effort"] = patch["agent_effort"]
    for k in ("practice_mode", "mask_pii"):
        if k in patch:
            out[k] = bool(patch[k])
    if "retention_days" in patch:
        v = patch["retention_days"]
        out["retention_days"] = None if v in (None, "", 0) else min(3650, max(30, int(v)))
    if "agent_max_steps" in patch:
        out["agent_max_steps"] = min(40, max(3, int(patch["agent_max_steps"] or 15)))
    if "user_monthly_budget_usd" in patch:
        out["user_monthly_budget_usd"] = _usd_or_none(patch["user_monthly_budget_usd"], "user_monthly_budget_usd")
    if "feature_budgets_usd" in patch:
        fb = {}
        for k, v in (patch["feature_budgets_usd"] or {}).items():
            k = str(k).strip()
            if not _FEATURE_RE.match(k):
                raise ValidationError(f"Nama fitur tidak valid: {k}", field="feature_budgets_usd")
            lim = _usd_or_none(v, f"feature_budgets_usd.{k}")
            if lim:
                fb[k] = lim
        out["feature_budgets_usd"] = fb
    dropped: list[dict] = []
    before = cur.get("role_overrides") or []
    if before or patch.get("role_overrides"):
        roles = {r["id"]: r for r in await user_admin_service.list_roles()}
        dropped = [{"role_id": o.get("role_id"), "role_name": o.get("role_name")} for o in before
                   if o.get("role_id") not in roles]
        rows = patch["role_overrides"] if "role_overrides" in patch else [o for o in before if o.get("role_id") in roles]
        out["role_overrides"] = await _normalize_role_overrides(list(rows or []), roles, {o.get("role_id") for o in before})
    elif "role_overrides" in patch:
        out["role_overrides"] = []
    if "quiet_hours" in patch:
        out["quiet_hours"] = quiet_hours.normalize(patch["quiet_hours"], base=cur.get("quiet_hours"),
                                                   field="quiet_hours")
    return out, dropped


async def update_policy(patch: dict, *, user: dict, expected_version: Optional[int] = None) -> dict:
    """Simpan kebijakan → versi baru (`ai_policy_versions`, berisi salinan lengkap + field yang berubah) & jejak audit.
    Simpan tanpa perubahan tidak membuat versi baru.

    - `expected_version` = versi yang dilihat pengirim; sudah berganti → 409 `AI_POLICY_STALE` (dulu simpanan tab lama
      menimpa seluruh kebijakan, termasuk menyalakan lagi AI yang baru dimatikan). Hanya field yang berubah yang ditulis,
      dengan syarat versi, dalam satu operasi atomik.
    - Tombol darurat (`enabled: false`) selalu berhasil: bila versi basi atau field lain ditolak, hanya `enabled` yang
      diterapkan dan field lain dilaporkan di `ignored_fields`.
    - Override milik peran yang sudah dihapus dibuang saat simpan apa pun; tercatat di versi (`dropped_roles`)."""
    kill = patch.get("enabled") is False
    ignored: list[str] = []
    for _ in range(5):
        cur = await get_policy()
        stale = expected_version is not None and expected_version != cur["version"]
        if stale and not kill:
            raise ConflictError(f"Pengaturan AI sudah diubah admin lain (versi {cur['version']}, Anda membuka versi "
                                f"{expected_version}). Muat ulang pengaturan, lalu ulangi perubahan Anda.",
                                code="AI_POLICY_STALE")
        try:
            if stale:
                raise ValidationError("versi basi")
            out, dropped = await _merge_policy(cur, patch)
        except ValidationError:
            if not kill or (set(patch) == {"enabled"} and not stale):
                raise
            ignored = sorted(set(patch) - {"enabled"})
            out, dropped = {**{k: v for k, v in cur.items() if k != "version"}, "enabled": False}, []
        changed = sorted(k for k in out if out[k] != cur.get(k))
        if not changed:
            return {**cur, "ignored_fields": ignored} if ignored else cur
        # Tombol darurat saja → tanpa syarat versi (satu field, tidak menimpa apa pun); selain itu CAS versi.
        saved = await _write_policy({k: out[k] for k in changed}, None if changed == ["enabled"] and kill else cur["version"],
                                    user)
        if saved:
            break
    else:
        raise ConflictError("Pengaturan AI sedang diubah pengguna lain — coba simpan lagi", code="AI_POLICY_STALE")
    out = {**copy.deepcopy(DEFAULT_POLICY), **(saved.get("value") or {})}
    version = int(saved.get("version") or 1)
    await get_db().ai_policy_versions.insert_one({
        "id": str(uuid.uuid4()), "version": version, "policy": out, "changed": changed, "created_at": now_utc(),
        "created_by": user.get("id"), "created_by_name": user.get("full_name") or user.get("email"),
        **({"dropped_roles": dropped} if dropped else {})})
    from core.audit import log as audit_log
    await audit_log(user_id=user.get("id"), entity_type="ai_policy", entity_id=POLICY_KEY, action="update",
                    before=cur, after={**out, "version": version, **({"dropped_roles": dropped} if dropped else {})})
    return {**out, "version": version, **({"ignored_fields": ignored} if ignored else {})}


async def _write_policy(fields: dict, version: Optional[int], user: dict) -> Optional[dict]:
    """Tulis field kebijakan yang berubah & naikkan versi secara atomik; None bila `version` sudah berganti."""
    coll = get_db().system_settings
    await coll.update_one({"key": POLICY_KEY}, {"$setOnInsert": {"key": POLICY_KEY, "version": 0}}, upsert=True)
    return await coll.find_one_and_update(
        {"key": POLICY_KEY, **({} if version is None else {"version": version if version else {"$in": [0, None]}})},
        {"$set": {**{f"value.{k}": v for k, v in fields.items()}, "updated_at": _now(), "updated_by": user.get("id")},
         "$inc": {"version": 1}},
        return_document=ReturnDocument.AFTER)


async def policy_versions(limit: int = 50) -> list[dict]:
    """Riwayat versi kebijakan (terbaru dulu): nomor versi, waktu, oleh siapa, field yang berubah, salinan lengkap."""
    rows = await get_db().ai_policy_versions.find({}, {"_id": 0}).sort("version", -1).to_list(max(1, min(limit, 200)))
    for r in rows:
        ts = r.get("created_at")
        r["created_at"] = as_utc(ts).isoformat() if isinstance(ts, datetime) else ts
    return rows


async def _role_ids_of(user: dict) -> list[str]:
    if "role_ids" in user:
        return list(user.get("role_ids") or [])
    u = await get_db().users.find_one({"id": user.get("id")}, {"_id": 0, "role_ids": 1}) if user.get("id") else None
    return list((u or {}).get("role_ids") or [])


def apply_role_overrides(policy: dict, role_ids: list[str]) -> dict:
    """Kebijakan efektif untuk pengguna dengan peran `role_ids`.

    Pengguna dengan beberapa peran mendapat nilai PALING LONGGAR (sama dengan izin = gabungan peran); peran tanpa
    override mengikuti kebijakan umum. Tombol darurat global (`enabled`/`write_actions_enabled` = False) tetap menang."""
    ovr = {o.get("role_id"): o for o in policy.get("role_overrides") or []}
    rows = [ovr.get(r) for r in role_ids] or [None]
    role_ai = any(o is None or o.get("enabled", True) for o in rows)
    role_write = any(o is None or o.get("write_actions_enabled", True) for o in rows)
    limits: list[Optional[float]] = []
    for o in rows:
        mode = (o or {}).get("budget_mode") or "inherit"
        limits.append(None if mode == "unlimited" else
                      (o or {}).get("user_monthly_budget_usd") if mode == "limit" else policy.get("user_monthly_budget_usd"))
    return {**policy,
            "enabled": bool(policy.get("enabled")) and role_ai, "role_disabled": not role_ai,
            "write_actions_enabled": bool(policy.get("write_actions_enabled")) and role_write,
            "write_role_disabled": bool(policy.get("write_actions_enabled")) and not role_write,
            "user_monthly_budget_usd": None if any(v is None for v in limits) else max(limits)}


async def effective_policy(user: Optional[dict]) -> dict:
    """Kebijakan yang berlaku untuk `user` (override peran diterapkan). Tanpa pengguna = kebijakan umum."""
    policy = await get_policy()
    if not user:
        return {**policy, "role_disabled": False, "write_role_disabled": False}
    return apply_role_overrides(policy, await _role_ids_of(user))


async def api_key() -> Optional[str]:
    return (await get_setting("ANTHROPIC_API_KEY")) or None


async def model_name() -> str:
    return (await get_setting("AI_MODEL")) or DEFAULT_MODEL


async def status() -> dict:
    """Ringkas untuk UI/Admin: aktif? kenapa tidak?"""
    policy = await get_policy()
    key = await api_key()
    reason = None
    if not settings.feature_ai_enabled:
        reason = "ai_disabled_env"
    elif not policy["enabled"]:
        reason = "ai_disabled_policy"
    elif not key:
        reason = "no_api_key"
    return {"available": reason is None, "reason": reason, "model": await model_name(), "policy": policy}


async def is_available() -> bool:
    return (await status())["available"]


async def status_for(user: dict, *, feature: str = "agent") -> dict:
    """`status()` untuk pengguna tertentu: + override peran & batas anggaran keras (alasan `ai_disabled_role` /
    `budget_user_exceeded` / `budget_feature_exceeded`, `message` siap tampil)."""
    st = await status()
    if not st["available"]:
        return st
    try:
        eff = await check_allowed(feature=feature, user=user)
    except AIPolicyDenied as e:
        return {**st, "available": False, "reason": e.reason, "code": e.code, "message": e.message}
    return {**st, "effective": {k: eff.get(k) for k in ("write_actions_enabled", "user_monthly_budget_usd")}}


# ---------------- batas keras per pengguna / fitur & override peran ----------------

async def _month_cost(month: str, **match: Any) -> float:
    rows = await get_db().ai_usage.aggregate([
        {"$match": {"month": month, **match}},
        {"$group": {"_id": None, "cost": {"$sum": "$cost_usd"}}},
    ]).to_list(1)
    # money-ok: biaya API Claude dalam USD (telemetri pemakaian ai_usage), bukan nominal rupiah/ledger
    return round(float((rows[0] if rows else {}).get("cost") or 0), 6)


async def user_month_cost(user_id: str, month: Optional[str] = None) -> float:
    return await _month_cost(month or period_now(), user_id=user_id)


async def feature_month_cost(feature: str, month: Optional[str] = None) -> float:
    return await _month_cost(month or period_now(), feature=feature)


def _needs_role_lookup(policy: dict) -> bool:
    return bool(policy.get("role_overrides") or policy.get("user_monthly_budget_usd"))


async def check_allowed(*, feature: str, user: Optional[dict] = None, user_id: Optional[str] = None) -> dict:
    """Pintu kebijakan per permintaan model (dipanggil `create()`; fungsi model lain — mis. streaming — WAJIB memanggil
    ini juga sebelum memanggil Claude). Melempar `AIPolicyDenied` bila peran pengguna dinonaktifkan atau batas
    bulanan per pengguna / per fitur sudah tercapai. Mengembalikan kebijakan efektif.

    Batas dicek SEBELUM permintaan: permintaan yang sedang berjalan boleh melewati sedikit (biaya baru diketahui setelah
    model menjawab); permintaan berikutnya ditolak."""
    policy = await get_policy()
    uid = (user or {}).get("id") or user_id
    eff: dict = {**policy, "role_disabled": False, "write_role_disabled": False}
    month = period_now()
    if uid and _needs_role_lookup(policy):
        eff = apply_role_overrides(policy, await _role_ids_of(user or {"id": uid}))
        if eff["role_disabled"]:
            raise AIPolicyDenied("ai_disabled_role", "AI_DISABLED_FOR_ROLE",
                                 "Asisten AI dinonaktifkan untuk peran Anda oleh admin AI.")
        limit = eff.get("user_monthly_budget_usd")
        if limit:
            used = await user_month_cost(uid, month)
            if used >= limit:
                raise AIPolicyDenied(
                    "budget_user_exceeded", "AI_BUDGET_USER_EXCEEDED",
                    f"Batas pemakaian AI Anda bulan ini sudah tercapai (${used:,.2f} dari ${limit:,.2f}). "
                    "Hubungi admin AI untuk menaikkan batas — batas berlaku lagi awal bulan depan.")
    fb = (policy.get("feature_budgets_usd") or {}).get(feature)
    if fb:
        used = await feature_month_cost(feature, month)
        if used >= fb:
            raise AIPolicyDenied(
                "budget_feature_exceeded", "AI_BUDGET_FEATURE_EXCEEDED",
                f"Anggaran fitur AI «{FEATURE_LABELS.get(feature, feature)}» bulan ini sudah habis "
                f"(${used:,.2f} dari ${fb:,.2f}). Hubungi admin AI.")
    return eff


_clients: dict[str, Any] = {}


async def get_client(key: Optional[str] = None):
    key = key or await api_key()
    if not key:
        raise AIUnavailable("no_api_key", "ANTHROPIC_API_KEY belum diisi (Admin → Integrations)")
    if key not in _clients:
        import anthropic
        _clients.clear()  # kunci berganti → buang klien lama
        _clients[key] = anthropic.AsyncAnthropic(api_key=key, max_retries=2, timeout=600.0)
    return _clients[key]


# ---------------- biaya ----------------

def cost_usd(model: str, usage: Any) -> float:
    pin, pout = PRICES.get(model, PRICES[DEFAULT_MODEL])
    g = (lambda k: float(getattr(usage, k, None) or (usage.get(k) if isinstance(usage, dict) else 0) or 0))
    inp, out = g("input_tokens"), g("output_tokens")
    cr, cw = g("cache_read_input_tokens"), g("cache_creation_input_tokens")
    return round((inp * pin + out * pout + cr * pin * 0.05 + cw * pin * 1.25) / 1_000_000, 6)


async def record_usage(*, feature: str, user_id: Optional[str], model: str, usage: Any = None, latency_ms: int = 0,
                       status_: str = "ok", error: Optional[str] = None, extra: Optional[dict] = None) -> None:
    def g(k):
        if usage is None:
            return 0
        return int(getattr(usage, k, None) or (usage.get(k) if isinstance(usage, dict) else 0) or 0)
    doc = {
        "id": str(uuid.uuid4()), "ts": _now(), "month": period_now(), "feature": feature, "user_id": user_id,
        "model": model, "input_tokens": g("input_tokens"), "output_tokens": g("output_tokens"),
        "cache_read_input_tokens": g("cache_read_input_tokens"),
        "cache_creation_input_tokens": g("cache_creation_input_tokens"),
        "cost_usd": cost_usd(model, usage) if usage is not None else 0.0,
        "latency_ms": latency_ms, "status": status_, "error": (error or "")[:300] or None, **(extra or {}),
    }
    try:
        await get_db().ai_usage.insert_one(doc)
        await _maybe_alert_budget(doc["month"], feature=feature, user_id=user_id)
    except Exception:  # noqa: BLE001 — pencatatan tidak boleh menggagalkan fitur
        logger.warning("ai_usage insert failed", exc_info=True)


async def month_usage(month: Optional[str] = None) -> dict:
    month = month or period_now()
    rows = await get_db().ai_usage.aggregate([
        {"$match": {"month": month}},
        {"$group": {"_id": None, "cost": {"$sum": "$cost_usd"}, "calls": {"$sum": 1},
                    "input": {"$sum": {"$add": [{"$ifNull": ["$input_tokens", 0]},
                                                {"$ifNull": ["$cache_read_input_tokens", 0]},
                                                {"$ifNull": ["$cache_creation_input_tokens", 0]}]}},
                    "cached": {"$sum": {"$ifNull": ["$cache_read_input_tokens", 0]}},
                    "output": {"$sum": "$output_tokens"}}},
    ]).to_list(1)
    r = rows[0] if rows else {}
    return {"month": month, "cost_usd": round(r.get("cost", 0.0), 4), "calls": r.get("calls", 0),
            "input_tokens": r.get("input", 0), "cached_input_tokens": r.get("cached", 0),
            "output_tokens": r.get("output", 0)}


async def _claim_alert(flag: str) -> bool:
    """Tanda "peringatan ini sudah dikirim" (sekali per bulan per tingkat) — upsert atomik, True bila baru."""
    res = await get_db().system_settings.update_one(
        {"key": flag}, {"$setOnInsert": {"key": flag, "value": True, "created_at": _now()}}, upsert=True)
    return res.upserted_id is not None


async def _alert_levels(flag_prefix: str, used: float, limit: float, pct: int, *, title: str, body: str,
                        source_id: str, also_user: Optional[str] = None) -> None:
    """Pola peringatan anggaran: tingkat tertinggi yang tercapai (100% lalu ambang %) dikirim sekali ke admin AI."""
    from services import notification_service
    for level in (100, pct):
        if used < limit * level / 100:
            continue
        if not await _claim_alert(f"{flag_prefix}:{level}"):
            return
        for uid in await _ai_admin_user_ids():
            await notification_service.push(
                user_id=uid, type="warn" if level < 100 else "urgent", title=title.format(level=level),
                body=body, link="/ai/settings", source_type="ai_budget", source_id=source_id)
        if also_user and level >= 100:
            await notification_service.push(
                user_id=also_user, type="warn", title="Batas pemakaian AI Anda bulan ini tercapai",
                body="Permintaan AI baru ditolak sampai awal bulan depan atau sampai admin AI menaikkan batas.",
                link="/erp", source_type="ai_budget", source_id=source_id)
        return


async def _maybe_alert_budget(month: str, *, feature: Optional[str] = None, user_id: Optional[str] = None) -> None:
    policy = await get_policy()
    pct = int(policy.get("alert_pct") or 80)
    budget = policy.get("monthly_budget_usd")
    if budget:
        used = (await month_usage(month))["cost_usd"]
        await _alert_levels(f"ai_budget_alert:{month}", used, budget, pct,
                            title="Pemakaian AI {level}% dari anggaran bulan ini",
                            body=f"Terpakai ${used:,.2f} dari ${budget:,.2f} ({month}).", source_id=month)
    fb = (policy.get("feature_budgets_usd") or {}).get(feature) if feature else None
    if fb:
        used = await feature_month_cost(feature, month)
        label = FEATURE_LABELS.get(feature, feature)
        await _alert_levels(f"ai_budget_alert:{month}:feature:{feature}", used, fb, pct,
                            title=f"Fitur AI «{label}» {{level}}% dari anggarannya",
                            body=f"Terpakai ${used:,.2f} dari ${fb:,.2f} ({month}). Di 100% fitur ini berhenti.",
                            source_id=f"{month}:{feature}")
    if user_id and _needs_role_lookup(policy):
        limit = apply_role_overrides(policy, await _role_ids_of({"id": user_id}))["user_monthly_budget_usd"]
        if limit:
            used = await user_month_cost(user_id, month)
            u = await get_db().users.find_one({"id": user_id}, {"_id": 0, "full_name": 1, "email": 1})
            name = (u or {}).get("full_name") or (u or {}).get("email") or user_id
            await _alert_levels(f"ai_budget_alert:{month}:user:{user_id}", used, limit, pct,
                                title=f"Pemakaian AI {name} {{level}}% dari batas per pengguna",
                                body=f"Terpakai ${used:,.2f} dari ${limit:,.2f} ({month}). Di 100% permintaannya ditolak.",
                                source_id=f"{month}:{user_id}", also_user=user_id)


async def _ai_admin_user_ids() -> list[str]:
    from core.security import users_with_any_perm
    return [u["id"] for u in await users_with_any_perm(["ai.agent.admin"], projection={"_id": 0, "id": 1})]


# ---------------- panggilan model ----------------

def _caller(user_id: Optional[str]) -> Optional[str]:
    """id pengguna untuk gerbang & pencatatan; None hanya bila pemanggil menyatakan `SYSTEM_USER`."""
    if user_id == SYSTEM_USER:
        return None
    if not user_id or not isinstance(user_id, str):
        raise ValueError("user_id wajib untuk panggilan AI (pakai SYSTEM_USER bila memang tanpa pengguna)")
    return user_id


async def create(*, feature: str, user_id: str, api_key_override: Optional[str] = None,
                 model: Optional[str] = None, fallback: bool = True, betas: Optional[list[str]] = None, **params: Any):
    """`messages.create` dengan kebijakan, model default, fallback penolakan, dan pencatatan biaya.

    `params` diteruskan apa adanya (system, messages, tools, max_tokens, output_config, ...).
    Melempar `AIUnavailable` bila AI dimatikan/kunci kosong, `AIPolicyDenied` (turunannya) bila peran dinonaktifkan /
    batas anggaran per pengguna atau per fitur tercapai; error API diteruskan setelah dicatat.
    `user_id` wajib: id pengguna, atau `SYSTEM_USER` untuk panggilan sistem (tanpa batas per pengguna).
    """
    user_id = _caller(user_id)
    st = await status()
    if not api_key_override and not st["available"]:
        raise AIUnavailable(st["reason"])
    if not api_key_override:
        await check_allowed(feature=feature, user_id=user_id)       # override peran & batas keras → AIPolicyDenied
    client = await get_client(api_key_override)
    mdl = model or st["model"]
    params.setdefault("max_tokens", 8000)
    t0 = time.perf_counter()
    try:
        if fallback or betas:
            extra = {"fallbacks": "default"} if fallback else {}
            resp = await client.beta.messages.create(
                model=mdl, betas=[*([FALLBACK_BETA] if fallback else []), *(betas or [])], **extra, **params)
        else:
            resp = await client.messages.create(model=mdl, **params)
    except Exception as e:  # noqa: BLE001
        await record_usage(feature=feature, user_id=user_id, model=mdl, latency_ms=int((time.perf_counter() - t0) * 1000),
                           status_="error", error=f"{type(e).__name__}: {e}")
        raise
    await record_usage(feature=feature, user_id=user_id, model=getattr(resp, "model", mdl) or mdl, usage=resp.usage,
                       latency_ms=int((time.perf_counter() - t0) * 1000),
                       status_="refusal" if resp.stop_reason == "refusal" else "ok")
    return resp


# ---------------- panggilan model: streaming ----------------

TextCallback = Callable[[str], Union[None, Awaitable[None]]]


async def stream_create(*, feature: str, user_id: str, on_text: Optional[TextCallback] = None,
                        api_key_override: Optional[str] = None, model: Optional[str] = None, fallback: bool = True,
                        betas: Optional[list[str]] = None, **params: Any):
    """Seperti `create()`, tetapi lewat streaming Anthropic: `on_text(delta)` (fungsi biasa atau `async`) dipanggil
    untuk tiap potongan TEKS jawaban saat model menulis (bukan thinking/input alat). Mengembalikan pesan final dari
    `get_final_message()` — bentuknya sama dengan hasil `create()` (content, stop_reason, usage, model).

    Gerbang & pencatatan sama dengan `create()` dan memakai helper yang sama: `status()` (tombol darurat/env/kunci),
    `get_client()`, model default `AI_MODEL`, fallback penolakan server-side (`FALLBACK_BETA`), `record_usage()`
    (biaya + peringatan anggaran). Gerbang baru di `create()` WAJIB ikut dipanggil di sini —
    `tests/test_ai_stream.py::test_stream_create_memanggil_gerbang_yang_sama_dengan_create` menjaganya.

    Beda streaming: fallback penolakan di tengah jawaban mempertahankan potongan model pertama + blok `fallback` lalu
    lanjut dengan model pengganti (non-streaming membuang potongan itu) — pemanggil yang mengirim ulang riwayat harus
    membuang blok non-teks sebelum blok `fallback` terakhir (lihat `agent.runtime._echo_safe`). Galat/batal di tengah
    stream dicatat dengan pemakaian token sebagian (bila sudah ada) agar biaya tidak hilang. Galat `on_text` dicatat
    di log dan tidak memutus jawaban.
    """
    user_id = _caller(user_id)
    st = await status()
    if not api_key_override and not st["available"]:
        raise AIUnavailable(st["reason"])
    if not api_key_override:
        await check_allowed(feature=feature, user_id=user_id)       # override peran & batas keras → AIPolicyDenied
    client = await get_client(api_key_override)
    mdl = model or st["model"]
    params.setdefault("max_tokens", 8000)
    t0 = time.perf_counter()
    stream = None
    cb_failed = False
    try:
        if fallback or betas:
            extra = {"fallbacks": "default"} if fallback else {}
            manager = client.beta.messages.stream(
                model=mdl, betas=[*([FALLBACK_BETA] if fallback else []), *(betas or [])], **extra, **params)
        else:
            manager = client.messages.stream(model=mdl, **params)
        async with manager as stream:
            async for event in stream:
                if on_text is None or getattr(event, "type", "") != "text" or not getattr(event, "text", ""):
                    continue
                try:
                    out = on_text(event.text)
                    if inspect.isawaitable(out):
                        await out
                except Exception:  # noqa: BLE001 — tampilan langsung opsional, jawaban tetap jalan
                    if not cb_failed:
                        logger.warning("stream_create on_text gagal (%s)", feature, exc_info=True)
                    cb_failed = True
            resp = await stream.get_final_message()
    except BaseException as e:  # noqa: BLE001 — termasuk batal (CancelledError): token yang sudah keluar tetap dibayar
        partial = _stream_snapshot(stream)
        await record_usage(feature=feature, user_id=user_id, model=getattr(partial, "model", None) or mdl,
                           usage=getattr(partial, "usage", None), latency_ms=int((time.perf_counter() - t0) * 1000),
                           status_="error", error=f"{type(e).__name__}: {e}", extra={"stream": True})
        raise
    await record_usage(feature=feature, user_id=user_id, model=getattr(resp, "model", mdl) or mdl, usage=resp.usage,
                       latency_ms=int((time.perf_counter() - t0) * 1000),
                       status_="refusal" if resp.stop_reason == "refusal" else "ok", extra={"stream": True})
    return resp


def _stream_snapshot(stream: Any) -> Any:
    """Pesan sebagian dari stream yang terputus (None bila `message_start` belum diterima)."""
    if stream is None:
        return None
    try:
        return stream.current_message_snapshot
    except Exception:  # noqa: BLE001 — SDK: assert bila belum ada snapshot
        return None


def text_of(resp: Any) -> str:
    return "".join(getattr(b, "text", "") for b in (resp.content or []) if getattr(b, "type", "") == "text").strip()


def media_type_of(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return "application/octet-stream"


def file_block(data: bytes, media_type: Optional[str] = None) -> dict:
    """Blok konten untuk gambar (image/*) atau PDF (document)."""
    mt = media_type or media_type_of(data)
    b64 = base64.standard_b64encode(data).decode("ascii")
    if mt == "application/pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": mt, "data": b64}}
    if not mt.startswith("image/"):
        raise ValueError(f"Jenis file tidak didukung untuk dibaca AI: {mt}")
    return {"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}}


async def ask(*, system: str, user: str, feature: str, user_id: str,
              files: Optional[list[bytes]] = None, max_tokens: int = 4000, effort: str = "low",
              json_schema: Optional[dict] = None, api_key_override: Optional[str] = None) -> str:
    """Satu permintaan → teks. `files`: gambar/PDF (dibaca model). `json_schema`: keluaran JSON terjamin."""
    content: list[dict] = [file_block(f) for f in (files or [])]
    content.append({"type": "text", "text": user})
    output_config: dict = {"effort": effort}
    if json_schema:
        output_config["format"] = {"type": "json_schema", "schema": json_schema}
    resp = await create(feature=feature, user_id=user_id, api_key_override=api_key_override, system=system,
                        max_tokens=max_tokens, output_config=output_config,
                        messages=[{"role": "user", "content": content}])
    if resp.stop_reason == "refusal":
        return ""
    return text_of(resp)


async def quick_test(prompt: str = "Balas satu kata: OK", *, api_key_override: Optional[str] = None,
                     model: Optional[str] = None) -> dict:
    """Tombol "Test LLM" di Admin → Integrations. Panggilan sistem: menguji kunci, bukan memakai jatah admin yang menekan."""
    st = await status()
    if not api_key_override and not st["available"]:
        return {"ok": False, "reason": st["reason"]}
    t0 = time.perf_counter()
    try:
        resp = await create(feature="admin_test", user_id=SYSTEM_USER, api_key_override=api_key_override, model=model, max_tokens=64,
                            output_config={"effort": "low"}, messages=[{"role": "user", "content": prompt}])
        return {"ok": True, "provider": "anthropic", "model": resp.model, "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                "response": text_of(resp)[:300]}
    except AIUnavailable as e:
        return {"ok": False, "reason": e.reason}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": "llm_error", "error": f"{type(e).__name__}: {str(e)[:300]}"}
