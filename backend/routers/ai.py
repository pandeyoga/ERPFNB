"""/api/ai router — autocomplete + categorization (Phase 3 integration)."""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import ConflictError, ok_envelope
from core.security import current_user, require_perm
from models.ai_in import (AiPolicyIn, CategorizeIn, CategorizeLearnIn, ExecQaIn, ExplainVarianceIn, GenerateJournalIn,
                          OcrReceiptIn, ReceiptImageIn, VendorRecommendIn, dump_set)
from services import ai_service, ai_journal_generator_service

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/items/suggest")
async def items_suggest(q: str = Query(..., min_length=1),
                         limit: int = Query(8, ge=1, le=20),
                         outlet_id: Optional[str] = Query(None),
                         user: dict = Depends(require_perm("ai.autocomplete.use"))):
    """Item autocomplete with last-vendor/price hint (Phase 9C).

    `outlet_id` (optional) scopes the last-GR lookup to a specific outlet
    so e.g. KDO/BDO requests for outlet A see vendor history for outlet A.
    """
    return ok_envelope(await ai_service.suggest_items(q, limit=limit, outlet_id=outlet_id))


@router.get("/vendors/suggest")
async def vendors_suggest(q: str = Query(..., min_length=1),
                           limit: int = Query(8, ge=1, le=20),
                           user: dict = Depends(require_perm("ai.autocomplete.use"))):
    return ok_envelope(await ai_service.suggest_vendors(q, limit=limit))


@router.post("/categorize")
async def categorize(payload: CategorizeIn,
                      user: dict = Depends(require_perm("ai.categorize.use"))):
    desc = payload.description or ""
    # money-ok: konteks prompt kategorisasi AI (tidak dijumlah/dibukukan)
    amount = float(payload.amount or 0)
    outlet_id = payload.outlet_id
    suggestion = await ai_service.categorize_expense(desc, amount, outlet_id, user_id=user["id"])
    return ok_envelope(suggestion)


@router.post("/categorize/learn")
async def categorize_learn(payload: CategorizeLearnIn,
                            user: dict = Depends(require_perm("ai.categorize.use"))):
    """Learn a categorization rule.

    Body (either form is accepted):
      {"pattern": "...", "gl_account_id": "..."}             # explicit pattern (preferred)
      {"description": "...", "gl_account_id": "..."}         # derived from keywords (legacy)
    """
    await ai_service.learn_categorization(
        payload.description or "",
        payload.gl_account_id or "",
        user_id=user["id"],
        pattern=payload.pattern,
    )
    return ok_envelope({"message": "Learned"})


# =================== OCR (Phase 5 + Phase 8C) ===================
@router.post("/extract-receipt", deprecated=True)
async def extract_receipt(payload: ReceiptImageIn,
                           user: dict = Depends(require_perm("ai.ocr.use"))):
    """[DEPRECATED] Extract structured fields from a receipt image (base64).

    DEPRECATED: use POST /api/ai/ocr/receipt instead (Phase 8C) — it integrates
    with Phase 8B uploads (`file_id`) and benefits from server-side caching.
    Kept for backward compatibility; not used by the current frontend.

    Body:
      {
        "image_base64": "<base64 string, NO data: prefix>",
        "mime_type":    "image/jpeg" | "image/png" | "image/webp",
        "use_cache":    true (default) — short-circuits on prior identical image
      }

    Returns parsed receipt dict (or {error: ...} on failure).
    Non-blocking: caller should always allow manual override.

    NOTE: Prefer the new POST /api/ai/ocr/receipt endpoint with `file_id` —
    it integrates with Phase 8B uploads and benefits from server-side caching.
    """
    from services import ai_ocr_service
    image_b64 = payload.image_base64 or ""
    if not image_b64:
        return ok_envelope({"error": "image_base64 required"})
    # Strip data URL prefix if user accidentally included it
    if image_b64.startswith("data:"):
        comma = image_b64.find(",")
        if comma > 0:
            image_b64 = image_b64[comma + 1:]
    mime_type = (payload.mime_type or "image/jpeg").lower()
    result = await ai_ocr_service.extract_receipt(
        image_base64=image_b64,
        mime_type=mime_type,
        use_cache=payload.use_cache,
        user_id=user["id"],
    )
    return ok_envelope(result)


@router.post("/ocr/receipt")
async def ocr_receipt(payload: OcrReceiptIn,
                      user: dict = Depends(require_perm("ai.ocr.use"))):
    """Phase 8C — preferred OCR endpoint.

    Body (one of these is required):
      { "file_id": "<attachment id from Phase 8B uploads>", "use_cache": true }
      { "image_base64": "...", "mime_type": "image/jpeg", "use_cache": true }

    Behavior:
      - If `file_id` is provided, the file is loaded server-side from disk and
        SHA-256-hashed for cache lookup. This is the preferred path because:
        (1) avoids round-tripping the bytes through the request body;
        (2) ties the OCR result to a persisted attachment for audit;
        (3) cache hit is automatic when the same file is re-processed.
      - On low confidence or error the caller should preserve manual entry.

    Response shape:
      { vendor_name, vendor_npwp, receipt_no, receipt_date, subtotal, tax,
        service, total, items[], currency, confidence_overall,
        confidence_per_field, _cache_hit, _image_hash }
    """
    from services import ai_ocr_service

    file_id = (payload.file_id or "").strip()
    use_cache = payload.use_cache

    if file_id:
        result = await ai_ocr_service.extract_from_file_id(
            file_id, use_cache=use_cache, user=user,
        )
        return ok_envelope(result)

    image_b64 = payload.image_base64 or ""
    if not image_b64:
        return ok_envelope({"error": "file_id atau image_base64 wajib"})
    if image_b64.startswith("data:"):
        comma = image_b64.find(",")
        if comma > 0:
            image_b64 = image_b64[comma + 1:]
    mime_type = (payload.mime_type or "image/jpeg").lower()
    result = await ai_ocr_service.extract_receipt(
        image_base64=image_b64,
        mime_type=mime_type,
        use_cache=use_cache,
        user_id=user["id"],
    )
    return ok_envelope(result)


@router.get("/ocr/cache-stats")
async def ocr_cache_stats(user: dict = Depends(require_perm("ai.ocr.use"))):
    """Diagnostic — returns cache size + hit count for the OCR cache."""
    from services import ai_ocr_service
    return ok_envelope(await ai_ocr_service.cache_stats())


# =================== PHASE 9C+ — AI VARIANCE EXPLAINER (Opname) ===================
@router.post("/opname/{session_id}/explain-variance")
async def explain_opname_variance(
    session_id: str,
    payload: Optional[ExplainVarianceIn] = None,
    user: dict = Depends(require_perm("outlet.opname.execute")),
):
    """Generate AI-powered explanation for opname variance.

    Loads the opname session by id (lewat `inventory_service`; toko di luar lingkup = tidak ditemukan), extracts
    variance lines, calls the LLM (Claude — services/ai/client.py), and returns:
      { summary, top_drivers[], recommended_actions[], confidence }

    Non-blocking: failures return { error: "..." } and UI shows manual variance.
    """
    from services import ai_variance_service
    return ok_envelope(await ai_variance_service.explain_for_session(
        session_id, user, top_n=(payload.top_n if payload else None)))


# =================== PHASE 9D — EXECUTIVE Q&A (TOOL-CALLING) ===================
@router.post("/exec-qa")
async def exec_qa(
    payload: ExecQaIn,
    user: dict = Depends(require_perm("ai.exec_qa.use")),
):
    """Tool-calling Executive Q&A.

    Body: {"question": "...", "session_id": "..." (optional)}
    Returns: {answer, tool_calls[], session_id, history[]}
    """
    from services import ai_executive_qa_service
    question = (payload.question or "").strip()
    session_id = payload.session_id
    return ok_envelope(await ai_executive_qa_service.ask(
        question, user=user, session_id=session_id,
    ))


@router.get("/exec-qa/sessions")
async def exec_qa_sessions(
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("ai.exec_qa.use")),
):
    """List recent Q&A sessions for the current user."""
    from services import ai_executive_qa_service
    return ok_envelope(await ai_executive_qa_service.list_sessions(user, limit=limit))


@router.delete("/exec-qa/sessions/{session_id}")
async def exec_qa_delete(
    session_id: str,
    user: dict = Depends(require_perm("ai.exec_qa.use")),
):
    """Delete a Q&A session (only if owned by current user)."""
    from services import ai_executive_qa_service
    deleted = await ai_executive_qa_service.delete_session(session_id, user)
    return ok_envelope({"deleted": deleted})


async def ai_client_status() -> dict:
    from services.ai import client as ai_client
    return await ai_client.status()


@router.get("/exec-qa/tools")
async def exec_qa_tools(
    user: dict = Depends(require_perm("ai.exec_qa.use")),
):
    """Diagnostic — returns the read-only tool catalog used by exec-qa."""
    from services import ai_executive_qa_service
    return ok_envelope({
        "tools": [
            {"name": k, "params": v["params"], "desc": v["desc"]}
            for k, v in ai_executive_qa_service.TOOL_REGISTRY.items()
        ],
        "model": (await ai_client_status())["model"],
        "provider": "anthropic",
    })


# =================== PHASE 9D — VENDOR RECOMMENDATION ===================
@router.post("/vendor-recommend")
async def vendor_recommend(
    payload: VendorRecommendIn,
    user: dict = Depends(require_perm("ai.vendor_recommend.use")),
):
    """Recommend top vendors for an item (or for a PR's items).

    Body: one of
      {"item_id": "...", "top_k": 3 (optional, default 3)}
      {"pr_id":   "...", "top_k": 3 (optional, default 3)}
    """
    from services import ai_vendor_service
    top_k = int(payload.top_k or 3)
    top_k = max(1, min(top_k, 5))

    item_id = (payload.item_id or "").strip()
    pr_id = (payload.pr_id or "").strip()

    if item_id:
        return ok_envelope(await ai_vendor_service.recommend_for_item(item_id, top_k=top_k, user_id=user["id"]))
    if pr_id:
        return ok_envelope(await ai_vendor_service.recommend_for_pr(pr_id, top_k=top_k))
    return ok_envelope({"error": "item_id atau pr_id wajib"})



# =================== AI JOURNAL GENERATOR (Fase 1 - Excel Migration) ===================
@router.post("/generate-journal-entry")
async def generate_journal_entry(
    payload: GenerateJournalIn,
    user: dict = Depends(require_perm("finance.journal_entry.create")),
):
    """Generate journal entry dari natural language description.
    
    Body:
    {
        "user_input": "Bayar sewa gedung The Bistro bulan Mei 2026 Rp 50 juta",
        "context": {
            "outlet_id": "optional",
            "brand_id": "optional",
            "date": "optional YYYY-MM-DD"
        }
    }
    
    Response:
    {
        "entry_date": "YYYY-MM-DD",
        "description": "Generated description",
        "lines": [...],
        "confidence": 0.0-1.0,
        "warnings": []
    }
    """
    user_input = (payload.user_input or "").strip()
    context = payload.context.model_dump(exclude_none=True) if payload.context else {}
    
    if not user_input:
        return ok_envelope({"error": "user_input wajib diisi"})
    
    result = await ai_journal_generator_service.generate_journal_entry(
        user_input=user_input,
        context=context,
        user=user,
    )
    
    return ok_envelope(result)


# =================== STATUS, KEBIJAKAN & PEMAKAIAN (Claude) ===================

@router.get("/status")
async def ai_status(user: dict = Depends(current_user)):
    """Apakah AI aktif untuk dipakai UI oleh pengguna INI (tombol darurat, override peran, batas anggaran keras) —
    tanpa membocorkan kunci. `reason`: ai_disabled_env | ai_disabled_policy | no_api_key | ai_disabled_role |
    budget_user_exceeded | budget_feature_exceeded; `message` = kalimat siap tampil untuk tiga alasan terakhir."""
    from services.ai import client as ai_client
    st = await ai_client.status_for(user)
    eff = await ai_client.effective_policy(user)
    return ok_envelope({"available": st["available"], "reason": st["reason"], "message": st.get("message"),
                        "model": st["model"], "write_actions_enabled": bool(eff.get("write_actions_enabled"))})


@router.get("/policy")
async def get_ai_policy(user: dict = Depends(require_perm("ai.agent.admin"))):
    """Kebijakan + pemakaian bulan ini + daftar peran (untuk override) + label fitur (untuk batas per fitur)."""
    from services.ai import stats
    return ok_envelope(await stats.policy_view())


@router.put("/policy")
async def update_ai_policy(payload: AiPolicyIn, user: dict = Depends(require_perm("ai.agent.admin"))):
    """Tombol darurat (`enabled`, `write_actions_enabled`), anggaran bulanan global (USD, peringatan saja), ambang %,
    batas KERAS per pengguna (`user_monthly_budget_usd`) & per fitur (`feature_budgets_usd`), override per peran
    (`role_overrides`), jam tenang notifikasi otomasi (`quiet_hours`). Setiap simpan yang mengubah sesuatu = versi baru.
    Kirim field yang berubah + `expected_version`; versi basi → 409 `AI_POLICY_STALE` (mematikan AI selalu diterima)."""
    from services.ai import client as ai_client
    patch = dump_set(payload)
    version = patch.pop("expected_version", None)
    if version is None:      # tab lama (bundel sebelum versi dikirim) mengirim seluruh form → hanya tombol darurat diterima
        if patch.get("enabled") is not False:
            raise ConflictError("Halaman Pengaturan AI ini versi lama — muat ulang halaman, lalu simpan lagi",
                                code="AI_POLICY_STALE")
        patch = {"enabled": False}
    return ok_envelope(await ai_client.update_policy(patch, user=user, expected_version=version))


@router.get("/policy/versions", summary="Riwayat versi kebijakan AI (terbaru dulu)")
async def ai_policy_versions(limit: int = Query(50, ge=1, le=200), user: dict = Depends(require_perm("ai.agent.admin"))):
    from services.ai import client as ai_client
    return ok_envelope(await ai_client.policy_versions(limit))


@router.get("/health", summary="Kesehatan Asisten AI & WhatsApp: tombol darurat, run gagal & latensi 24 jam, antrean")
async def ai_health(probe_wa: bool = Query(False, description="true = cek koneksi gateway WhatsApp sekarang"),
                    user: dict = Depends(require_perm("ai.agent.admin"))):
    from services.ai import stats
    return ok_envelope(await stats.health_report(probe_wa=probe_wa))


@router.get("/usage")
async def ai_usage(month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"),
                   user: dict = Depends(require_perm("ai.agent.admin"))):
    """Pemakaian & biaya per bulan: total, per fitur, per pengguna, per hari."""
    from services.ai import stats
    return ok_envelope(await stats.usage_report(month))


@router.get("/quality", summary="Kualitas Asisten AI: keberhasilan run, persetujuan aksi, umpan balik, otomasi")
async def ai_quality(days: int = Query(30, ge=1, le=365), user: dict = Depends(require_perm("ai.agent.admin"))):
    from services.ai import stats
    return ok_envelope(await stats.quality_report(days))


@router.post("/retention/run", summary="Jalankan retensi data AI sekarang (sesuai kebijakan retention_days)")
async def ai_retention_run(user: dict = Depends(require_perm("ai.agent.admin"))):
    from services.ai import privacy
    return ok_envelope(await privacy.apply_retention())
