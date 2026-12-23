"""/api/ai/agent — Asisten AI agentic (chat, run, sesi, usulan aksi & persetujuan, file hasil).

Semua butuh `ai.agent.use`. Aksi yang dijalankan agen tetap dicek izinnya oleh route domain masing-masing.
Rencana: docs/ai/AGENTIC_AI_PLAN_2026-11-25.md.
"""
from typing import Optional, Union

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

from core.exceptions import ok_envelope
from core.security import require_perm
from models.ai_in import (ActionApproveIn, ActionBatchIn, ActionRejectIn, AgentChatIn, AgentFeedbackIn, AgentPrefsIn,
                          PinCreateIn, VoiceSpeakIn)
from services.ai import library, pins, prefs, voice
from services.ai.agent import actions, catalog, live, runtime

router = APIRouter(prefix="/api/ai/agent", tags=["ai-agent"])
USE = "ai.agent.use"


@router.post("/chat")
async def chat(payload: AgentChatIn, user: dict = Depends(require_perm(USE))):
    """{message, session_id?, attachments?: [attachment_id], context?: {path, title, agent, voice}, scope?: {brand_id,
    outlet_id, brand_name, outlet_name}} → {session_id, run_id}. Ikuti GET /runs/{run_id}/stream (SSE: langkah + teks
    mengalir) atau poll GET /runs/{run_id} untuk langkah & jawaban.
    `context.voice: true` = pesan dari dikte/Mode suara (agen menjawab ringkas dulu; persetujuan tetap lewat tombol)."""
    return ok_envelope(await runtime.start_run(
        user, message=payload.message or "", session_id=payload.session_id or None,
        attachments=list(payload.attachments or [])[:10],
        context=(payload.context.model_dump(exclude_none=True) if payload.context else None) or None,
        scope=(payload.scope.model_dump(exclude_none=True) if payload.scope else None) or None))


# ---------------- suara: dikte & Mode suara (audio tidak disimpan) ----------------

@router.get("/voice/config", summary="Konfigurasi suara Asisten AI (engine STT/TTS server atau browser, batas)")
async def voice_config(user: dict = Depends(require_perm(USE))):
    return ok_envelope(await voice.config(user))


@router.post("/voice/transcribe", summary="Ucapan → teks lewat server STT (audio tidak disimpan)")
async def voice_transcribe(file: Union[UploadFile, str, None] = File(None), user: dict = Depends(require_perm(USE))):
    """Multipart field `file` (audio/webm, ogg, mp4, mpeg, wav, x-wav, aac; maks. 10 MB) → {text}. Galat: 409
    VOICE_STT_NOT_CONFIGURED · 413 VOICE_AUDIO_TOO_LARGE · 422 VOICE_AUDIO_INVALID (juga tanpa field / field teks) ·
    502 VOICE_STT_FAILED."""
    return ok_envelope(await voice.transcribe(file, user))


@router.post("/voice/speak", summary="Teks → audio lewat server TTS (tidak disimpan)")
async def voice_speak(payload: VoiceSpeakIn, user: dict = Depends(require_perm(USE))):
    """{text} (1–1500 karakter) → audio biner. Galat: 409 VOICE_TTS_NOT_CONFIGURED · 502 VOICE_TTS_FAILED."""
    audio, media_type = await voice.speak(payload.text, user)
    return Response(content=audio, media_type=media_type, headers={"Cache-Control": "no-store"})


@router.get("/personas", summary="Agen domain yang bisa dipilih pengguna (sesuai izin) + saran pertanyaan")
async def personas(user: dict = Depends(require_perm(USE))):
    from services.ai.agent import personas as ps
    return ok_envelope(ps.visible(set(user.get("permissions") or [])))


@router.get("/runs/{run_id}")
async def get_run(run_id: str, user: dict = Depends(require_perm(USE))):
    """Status run: events (langkah), `draft.text` (jawaban yang sedang ditulis, selama `running`), answer saat selesai."""
    return ok_envelope(await runtime.get_run(run_id, user))


@router.get("/runs/{run_id}/stream", summary="Aliran langsung run agen (SSE): langkah, teks mengalir, selesai")
async def stream_run(run_id: str, request: Request, user: dict = Depends(require_perm(USE))):
    """`text/event-stream` — event `step` {i, label}, `text` {at, delta} (draf = draf[:at] + delta), `done` {status,
    error} lalu ditutup, `error` {message}; komentar `: ping` tiap ±15 dtk. Hanya pemilik run (selain itu 404, juga
    run tak dikenal). Protokol & batas: services/ai/agent/live.py. Proxy wajib tanpa buffering/kompresi untuk path ini."""
    run = await runtime.get_run(run_id, user)
    return StreamingResponse(live.sse(run, is_disconnected=request.is_disconnected), media_type="text/event-stream",
                             headers=dict(live.SSE_HEADERS))


@router.get("/sessions")
async def list_sessions(limit: int = Query(30, ge=1, le=100), user: dict = Depends(require_perm(USE))):
    return ok_envelope(await runtime.list_sessions(user, limit))


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, user: dict = Depends(require_perm(USE))):
    return ok_envelope(await runtime.session_view(session_id, user))


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, user: dict = Depends(require_perm(USE))):
    await runtime.delete_session(session_id, user)
    return ok_envelope({"deleted": True})


@router.get("/actions")
async def list_actions(status: Optional[str] = Query(None), limit: int = Query(50, ge=1, le=200),
                       user: dict = Depends(require_perm(USE))):
    return ok_envelope(await actions.list_for_user(user, status=status, limit=limit))


@router.get("/actions/{action_id}")
async def get_action(action_id: str, user: dict = Depends(require_perm(USE))):
    return ok_envelope(await actions.get_for_user(action_id, user))


@router.post("/actions/{action_id}/approve")
async def approve(action_id: str, payload: Optional[ActionApproveIn] = None, user: dict = Depends(require_perm(USE))):
    """Setujui & jalankan. Body opsional: {body: <isi yang diedit pengguna>, continue: true}."""
    payload = payload or ActionApproveIn()
    a = await actions.approve(action_id, user, body=payload.body)
    follow = await runtime.continue_after_decisions(a, user) if payload.continue_ else None
    return ok_envelope({"action": a, "followup": follow})


@router.post("/actions/{action_id}/reject")
async def reject(action_id: str, payload: Optional[ActionRejectIn] = None, user: dict = Depends(require_perm(USE))):
    payload = payload or ActionRejectIn()
    a = await actions.reject(action_id, user, reason=payload.reason or "")
    follow = await runtime.continue_after_decisions(a, user) if payload.continue_ else None
    return ok_envelope({"action": a, "followup": follow})


@router.post("/actions/batch")
async def decide_batch(payload: ActionBatchIn, user: dict = Depends(require_perm(USE))):
    """{ids: [...], decision: "approve"|"reject", reason?} — keputusan massal (mis. 15 jurnal dari foto struk)."""
    ids = list(payload.ids)[:100]
    out = []
    last = None
    for i in ids:
        a = (await actions.approve(i, user) if payload.decision == "approve"
             else await actions.reject(i, user, reason=payload.reason or ""))
        out.append(a)
        last = a
    follow = await runtime.continue_after_decisions(last, user) if last and payload.continue_ else None
    return ok_envelope({"actions": out, "followup": follow})


# ---------------- preferensi, umpan balik, data saya ----------------

@router.get("/prefs", summary="Preferensi Asisten AI saya (mode latihan)")
async def get_prefs(user: dict = Depends(require_perm(USE))):
    return ok_envelope(await prefs.get_prefs(user))


@router.put("/prefs", summary="Ubah preferensi Asisten AI saya")
async def put_prefs(payload: AgentPrefsIn, user: dict = Depends(require_perm(USE))):
    sent = payload.model_dump(exclude_unset=True)
    qh = sent.get("quiet_hours")
    return ok_envelope(await prefs.set_prefs(user, practice=sent.get("practice"), quiet_hours=qh))


@router.post("/feedback", summary="Umpan balik jawaban Asisten AI (👍/👎)")
async def feedback(payload: AgentFeedbackIn, user: dict = Depends(require_perm(USE))):
    """{run_id, rating: up|down, comment?}"""
    return ok_envelope(await prefs.save_feedback(user, run_id=payload.run_id, rating=payload.rating,
                                                 comment=payload.comment or ""))


@router.get("/me/export", summary="Unduh semua data Asisten AI milik saya (hak akses subjek data)")
async def export_me(user: dict = Depends(require_perm(USE))):
    import json
    from services.ai import privacy
    data = await privacy.export_my_data(user)
    return Response(content=json.dumps(data, ensure_ascii=False, default=str, indent=1).encode("utf8"), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="data-asisten-ai-saya.json"'})


@router.delete("/me/data", summary="Hapus data Asisten AI milik saya (percakapan, memori pribadi, file, umpan balik)")
async def delete_me(user: dict = Depends(require_perm(USE))):
    from services.ai import privacy
    return ok_envelope(await privacy.delete_my_data(user))


@router.get("/files", summary="Pustaka laporan: file yang dibuat Asisten AI untuk saya")
async def list_files(user: dict = Depends(require_perm("ai.agent.use"))):
    return ok_envelope(await library.list_files(user))


@router.delete("/files/{file_id}", summary="Hapus file dari pustaka laporan")
async def delete_file(file_id: str, user: dict = Depends(require_perm("ai.agent.use"))):
    await library.delete_file(user, file_id)
    return ok_envelope({"deleted": True})


@router.get("/files/{file_id}")
async def download_file(file_id: str, user: dict = Depends(require_perm(USE))):
    data, content_type, filename = await library.download_file(user, file_id)   # R3-05: yang dihapus = 404
    return Response(content=data, media_type=content_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---------------- Dashboard AI (grafik yang disematkan) ----------------

@router.get("/pins")
async def list_pins(user: dict = Depends(require_perm(USE))):
    return ok_envelope(await pins.list_pins(user))


@router.post("/pins")
async def create_pin(payload: PinCreateIn, user: dict = Depends(require_perm(USE))):
    """{spec: <spesifikasi grafik dari jawaban AI, boleh berisi source_query>, title?, session_id?}"""
    return ok_envelope(await pins.create_pin(user, spec=payload.spec, title=payload.title, session_id=payload.session_id))


@router.post("/pins/{pin_id}/refresh")
async def refresh_pin(pin_id: str, user: dict = Depends(require_perm(USE))):
    """Jalankan ulang source_query (periode relatif → data terbaru) sebagai pengguna ini."""
    return ok_envelope(await pins.refresh_pin(user, pin_id))


@router.delete("/pins/{pin_id}")
async def delete_pin(pin_id: str, user: dict = Depends(require_perm(USE))):
    await pins.delete_pin(user, pin_id)
    return ok_envelope({"deleted": True})


@router.get("/capabilities")
async def capabilities(user: dict = Depends(require_perm(USE))):
    """Ringkasan domain & jumlah aksi yang bisa dipakai AI untuk pengguna ini (untuk UI & diagnosa)."""
    perms = set(user.get("permissions") or [])
    ops = [o for o in catalog.catalog() if o.allowed_for(perms)]
    return ok_envelope({"domains": catalog.domains(perms), "total": len(ops),
                        "read": sum(o.kind == "read" for o in ops), "write": sum(o.kind == "write" for o in ops)})
