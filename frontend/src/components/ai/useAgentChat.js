/** useAgentChat — state percakapan Asisten AI: muat sesi, kirim pesan (+lampiran), ikuti run, keputusan aksi.
 *
 * Backend: /api/ai/agent (routers/ai_agent.py). Agen berjalan di latar; hook ini mengikuti run lewat SSE
 * GET /runs/{id}/stream (fetch + ReadableStream, cookie ikut): langkah ("Membaca data: …") dan teks jawaban yang
 * sedang ditulis (`draft`) tampil mengalir, lalu sesi dimuat ulang saat `done` (jawaban final). Cadangan otomatis:
 * stream gagal / terputus / tertahan proxy (tanpa byte awal) → polling GET /runs/{id} (perilaku lama, `draft.text`
 * ikut tampil). Setelah semua usulan dalam satu batch diputuskan, backend otomatis melanjutkan agen (followup run) dan
 * hook ini mengikuti run lanjutan itu.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import api, { API_BASE, authFetch, unwrap, unwrapError } from "@/lib/api";

const POLL_MS = 1200;
const NO_SCOPE = { scope: false };
const FIRST_BYTE_MS = 8000;   // tanpa byte awal (proxy menahan aliran) → polling
const STALL_MS = 45000;       // server mengirim detak tiap ±15 dtk; lebih lama tanpa data = aliran macet
const DRAFT_MS = 60;          // batasi render teks mengalir (±16 fps)
let streamBroken = 0;         // kegagalan aliran berturut-turut (per muat halaman); ≥ 2 → langsung polling

function canStream() {
  return streamBroken < 2 && typeof window !== "undefined" && typeof window.fetch === "function"
    && typeof window.TextDecoder === "function" && typeof window.AbortController === "function";
}

/** Baca aliran SSE run (protokol: backend services/ai/agent/live.py). Resolve true bila `done` diterima; false bila
 *  aliran berakhir tanpa `done`. `onChunk` dipanggil untuk tiap potongan byte (termasuk komentar detak). */
async function readRunStream(rid, { signal, onChunk, onStep, onText }) {
  const res = await authFetch(`${API_BASE}/ai/agent/runs/${rid}/stream`, { signal, headers: { Accept: "text/event-stream" } });
  const ctype = res.headers?.get?.("content-type") || "";
  if (!res.ok || !res.body || !ctype.includes("text/event-stream")) {
    throw Object.assign(new Error(`stream ${res.status}`), { status: res.status });
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return false;
    onChunk();
    buf += dec.decode(value, { stream: true });
    let m;
    while ((m = /\r?\n\r?\n/.exec(buf))) {
      const raw = buf.slice(0, m.index);
      buf = buf.slice(m.index + m[0].length);
      let name = "message";
      let data = "";
      for (const line of raw.split(/\r?\n/)) {
        if (line.startsWith("event:")) name = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).replace(/^ /, "");
      }
      if (!data) continue; // komentar (": ping") — cukup menandai aliran hidup
      let d;
      try { d = JSON.parse(data); } catch { continue; }
      if (name === "step") onStep(d);
      else if (name === "text") onText(d);
      else if (name === "done") { try { reader.cancel(); } catch { /* abaikan */ } return true; }
      else if (name === "error") throw new Error(d?.message || "stream error");
    }
  }
}

export async function uploadAttachment(file) {
  const fd = new FormData();
  fd.append("file", file);
  fd.append("category", "ai_chat");
  fd.append("source_type", "ai_session");
  const res = await api.post("/uploads", fd, { headers: { "Content-Type": "multipart/form-data" }, timeout: 120000 });
  return unwrap(res);
}

export async function downloadAgentFile(file) {
  const res = await api.get(`/ai/agent/files/${file.file_id || file.id}`, { responseType: "blob", scope: false, timeout: 120000 });
  const url = URL.createObjectURL(res.data);
  const a = document.createElement("a");
  a.href = url;
  a.download = file.filename || "hasil";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export function useAgentChat(initialSessionId = null) {
  const [sessionId, setSessionId] = useState(initialSessionId);
  const [session, setSession] = useState(null);
  const [runId, setRunId] = useState(null);
  const [steps, setSteps] = useState([]);
  const [draft, setDraftState] = useState(""); // teks jawaban yang sedang ditulis AI (streaming)
  const [pending, setPending] = useState(null); // pesan user yang sedang diproses (optimistik)
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const timer = useRef(null);
  const alive = useRef(true);
  const follow = useRef(null); // { rid, ctrl } run yang sedang diikuti
  const draftRef = useRef("");
  const draftTimer = useRef(null);

  // Render teks mengalir dibatasi per DRAFT_MS (delta datang puluhan kali per detik)
  const setDraft = useCallback((t, now = false) => {
    draftRef.current = t;
    if (now) { clearTimeout(draftTimer.current); draftTimer.current = null; setDraftState(t); return; }
    if (draftTimer.current) return;
    draftTimer.current = setTimeout(() => {
      draftTimer.current = null;
      if (alive.current) setDraftState(draftRef.current);
    }, DRAFT_MS);
  }, []);

  const stopFollow = useCallback(() => {
    clearTimeout(timer.current);
    try { follow.current?.ctrl?.abort(); } catch { /* abaikan */ }
    follow.current = null;
  }, []);

  useEffect(() => () => { alive.current = false; clearTimeout(timer.current); clearTimeout(draftTimer.current); stopFollow(); }, [stopFollow]);

  // Hanya hasil muat TERBARU yang dipakai: run cepat bisa selesai (SSE `done`) sebelum muat sesi milik `send` kembali
  const loadSeq = useRef(0);
  const loadSession = useCallback(async (id) => {
    const my = ++loadSeq.current;
    if (!id) { setSession(null); return null; }
    const res = await api.get(`/ai/agent/sessions/${id}`, NO_SCOPE);
    const s = unwrap(res);
    if (alive.current && my === loadSeq.current) setSession(s);
    return s;
  }, []);

  // Run selesai → muat sesi (jawaban final), bersihkan langkah & draf
  const finishRun = useCallback(async (rid, sid) => {
    await loadSession(sid);
    if (!alive.current || follow.current?.rid !== rid) return;
    follow.current = null;
    setRunId(null); setSteps([]); setPending(null); setDraft("", true);
    window.dispatchEvent(new CustomEvent("aurora-ai-results", { detail: { refresh: true } }));
  }, [loadSession, setDraft]);

  const poll = useCallback((rid, sid) => {
    clearTimeout(timer.current);
    follow.current = { rid, ctrl: null };
    const started = Date.now();
    let failures = 0;
    // 1,2 dtk di 20 dtk pertama, lalu 2,5 dtk (agen panjang: riset/laporan) — hemat request
    const delay = () => (Date.now() - started < 20000 ? POLL_MS : 2500);
    const tick = async () => {
      if (follow.current?.rid !== rid) return;
      try {
        const r = unwrap(await api.get(`/ai/agent/runs/${rid}`, NO_SCOPE));
        if (!alive.current || follow.current?.rid !== rid) return;
        failures = 0;
        setSteps((r.events || []).filter((e) => e.type === "step").map((e) => e.label));
        if (r.status === "running") {
          if (typeof r.draft?.text === "string") setDraft(r.draft.text);
          timer.current = setTimeout(tick, delay());
          return;
        }
        await finishRun(rid, sid);
      } catch (e) {
        if (!alive.current || follow.current?.rid !== rid) return;
        const st = e?.response?.status;
        // galat sementara (rate limit, jaringan, 5xx) → coba lagi; agen tetap berjalan di server
        if ((!st || st === 429 || st >= 500) && failures < 8) {
          failures += 1;
          timer.current = setTimeout(tick, 3000 * failures);
          return;
        }
        follow.current = null;
        setError(unwrapError(e)); setRunId(null); setPending(null); setDraft("", true);
      }
    };
    setRunId(rid);
    timer.current = setTimeout(tick, POLL_MS);
  }, [finishRun, setDraft]);

  // Ikuti run: SSE bila bisa, selain itu (atau bila aliran gagal/terputus) polling
  const track = useCallback((rid, sid) => {
    stopFollow();
    setRunId(rid); setSteps([]); setDraft("", true);
    if (!canStream()) { poll(rid, sid); return; }
    const ctrl = new AbortController();
    follow.current = { rid, ctrl };
    const mine = () => alive.current && follow.current?.rid === rid && follow.current?.ctrl === ctrl;
    let gotBytes = false;
    let watchdog = null;
    const arm = (ms) => { clearTimeout(watchdog); watchdog = setTimeout(() => { try { ctrl.abort(); } catch { /* abaikan */ } }, ms); };
    const alivePing = () => { if (!gotBytes) { gotBytes = true; streamBroken = 0; } arm(STALL_MS); };
    arm(FIRST_BYTE_MS);
    let stepList = [];
    let text = "";
    readRunStream(rid, {
      signal: ctrl.signal,
      onChunk: alivePing,
      onStep: (d) => {
        if (!mine()) return;
        stepList = [...stepList.slice(0, d.i ?? stepList.length), d.label];
        setSteps(stepList);
      },
      onText: (d) => {
        if (!mine()) return;
        const at = Math.max(0, Math.min(Number(d.at) || 0, text.length));
        text = text.slice(0, at) + (d.delta || "");
        setDraft(text);
      },
    }).then((done) => {
      clearTimeout(watchdog);
      if (!mine()) return;
      if (done) { finishRun(rid, sid); return; }
      poll(rid, sid); // aliran berakhir tanpa `done` (proxy/timeout/30 menit) → lanjutkan dengan polling
    }).catch(() => {
      clearTimeout(watchdog);
      if (!mine()) return;
      if (!gotBytes) streamBroken += 1; // endpoint/proxy tidak mendukung aliran → lain kali langsung polling
      poll(rid, sid);
    });
  }, [stopFollow, poll, finishRun, setDraft]);

  // Buka sesi (dari daftar / localStorage) → ikuti lagi bila masih berjalan
  const open = useCallback(async (id) => {
    stopFollow();
    setSessionId(id); setRunId(null); setSteps([]); setPending(null); setError(""); setDraft("", true);
    if (!id) { setSession(null); return; }
    setLoading(true);
    try {
      const s = await loadSession(id);
      if (s?.running_run_id) track(s.running_run_id, id);
    } catch (e) {
      setError(unwrapError(e)); setSession(null); setSessionId(null);
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [loadSession, track, stopFollow, setDraft]);

  // eslint-disable-next-line react-hooks/exhaustive-deps -- buka sesi awal sekali saat mount
  useEffect(() => { if (initialSessionId) open(initialSessionId); }, []);

  // fresh: true → selalu percakapan baru (mis. tombol "Tanya AI" dari halaman lain)
  // voice: true → pesan dari Mode suara; context.voice = true (agen menjawab singkat untuk dibacakan)
  const send = useCallback(async ({ message, files = [], attachmentIds = [], context, scope, fresh = false, voice = false }) => {
    setError("");
    setPending({ text: message, files: files.map((f) => f.name) });
    try {
      const attachments = [...attachmentIds];
      for (const f of files) attachments.push((await uploadAttachment(f)).id);
      const sid = fresh ? null : sessionId;
      const ctx = voice ? { ...(context || {}), voice: true } : context;
      const res = unwrap(await api.post("/ai/agent/chat", { message, session_id: sid, attachments, context: ctx, scope }, { timeout: 60000 }));
      if (res.session_id !== sessionId) setSessionId(res.session_id);
      track(res.run_id, res.session_id);
      await loadSession(res.session_id);
      setPending(null); // pesan user sudah ada di riwayat sesi
      return res.session_id;
    } catch (e) {
      setError(unwrapError(e)); setPending(null);
      return null;
    }
  }, [sessionId, loadSession, track]);

  const decide = useCallback(async (actionId, decision, { body, reason } = {}) => {
    setError("");
    try {
      const url = `/ai/agent/actions/${actionId}/${decision === "approve" ? "approve" : "reject"}`;
      const payload = decision === "approve" ? (body !== undefined ? { body } : {}) : { reason: reason || "" };
      const res = unwrap(await api.post(url, payload, { timeout: 200000 }));
      const sid = res.action?.session_id || sessionId;
      await loadSession(sid);
      if (res.followup?.run_id) track(res.followup.run_id, sid);
      return res.action;
    } catch (e) {
      setError(unwrapError(e));
      await loadSession(sessionId).catch(() => {});
      return null;
    }
  }, [sessionId, loadSession, track]);

  const decideBatch = useCallback(async (ids, decision) => {
    setError("");
    try {
      const res = unwrap(await api.post("/ai/agent/actions/batch", { ids, decision }, { timeout: 300000 }));
      await loadSession(sessionId);
      if (res.followup?.run_id) track(res.followup.run_id, sessionId);
    } catch (e) {
      setError(unwrapError(e));
      await loadSession(sessionId).catch(() => {});
    }
  }, [sessionId, loadSession, track]);

  return { sessionId, session, busy: !!runId || !!pending, steps, draft, pending, error, setError, loading, open, send, decide, decideBatch };
}
