/** Backend agen palsu untuk E2E Asisten AI: POST /chat → run → sesi berisi jawaban (+ opsional satu usulan aksi tulis
 * berstatus pending) → approve menandai aksi selesai. Bentuk = routers/ai_agent.py.
 *
 * Mengikuti run (frontend components/ai/useAgentChat.js):
 *  - bawaan (`stream` kosong): GET /runs/{id}/stream tidak dipalsukan → mockApi menjawab JSON biasa → klien menganggap
 *    aliran tak didukung → polling GET /runs/{id} (running lalu done). Jawaban sudah ada di sesi sejak pesan dikirim.
 *  - `stream: { events }`: aliran SSE (text/event-stream) dengan body lengkap lewat route.fulfill.
 *  - `stream: { events, live: true }`: aliran SSE bertahap sungguhan — permintaan diteruskan ke e2e/serve.mjs
 *    (`/__e2e/sse`) yang menulis tiap potongan setelah jeda `[ms, event]`.
 *  - `stream: { fail: <respons mockApi> }`: aliran gagal (mis. 503 dari proxy) → klien kembali ke polling.
 *  Dengan `stream`, run baru dianggap selesai saat aliran terkirim (atau polling menjawab done) — sebelum itu sesi
 *  hanya berisi pesan pengguna, sehingga jawaban yang tampil pasti datang dari jalur yang diuji.
 *  `sessionDelayMs`: jeda muat sesi setelah run selesai (draf aliran sempat terlihat sebelum jawaban final).
 */
import { ok } from "./mockApi.mjs";

/** Satu event SSE persis seperti backend services/ai/agent/live.py (`event:` + satu baris `data:` JSON). Nama ":"
 *  = komentar (detak `: ping`). */
export function sseEvent(name, data) {
  if (name === ":") return `: ${data}\n\n`;
  return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
}

export function sseBody(events) {
  return [": stream\n\n", ...events.map(([name, data]) => sseEvent(name, data))].join("");
}

export function agentBackend({
  answer = "Saya siapkan PO berikut. Mohon periksa lalu setujui.", withAction = true, stream = null, sessionDelayMs = 0,
} = {}) {
  const st = { runPolls: 0, approved: 0, message: null, streams: 0, done: false };
  const strict = !!stream;
  const action = {
    id: "act-1", session_id: "s-e2e", status: "pending", risk: "sedang", method: "POST", path: "/procurement/pos",
    title: "Buat PO ke CV Sumber Segar (ayam 20 kg)", reason: "Stok ayam di bawah minimum",
    body: { vendor_id: "v-1", lines: [{ item_id: "it-ayam", qty: 20, unit: "kg" }] },
  };
  const answered = () => st.message && (!strict || st.done);
  const session = () => ({
    id: "s-e2e", title: "PO ayam", running_run_id: null,
    display: st.message ? [
      { role: "user", text: st.message },
      ...(answered() ? [{ role: "assistant", text: answer, run_id: "run-1", ui: withAction ? [{ type: "action", action_id: action.id }] : [] }] : []),
    ] : [],
    actions: withAction && answered() ? { [action.id]: { ...action } } : {},
  });
  const routes = [
    ["POST", "/ai/agent/chat", ({ body }) => { st.message = body.message; return ok({ session_id: "s-e2e", run_id: "run-1" }); }],
    ["GET", "/ai/agent/runs/{id}", () => {
      st.runPolls += 1;
      if (st.runPolls >= 2) st.done = true;
      return ok(st.runPolls < 2
        ? { status: "running", events: [{ type: "step", label: "Membaca data: stok & vendor" }] }
        : { status: "done", events: [] });
    }],
    ["GET", "/ai/agent/sessions/{id}", async () => {
      if (sessionDelayMs && st.done) await new Promise((r) => setTimeout(r, sessionDelayMs));
      return ok(session());
    }],
    ["POST", "/ai/agent/actions/{id}/approve", ({ params }) => {
      st.approved += 1;
      Object.assign(action, { status: "done", result: { doc_no: "PO-2612-0007", status: "draft" } });
      return ok({ action: { ...action, id: params.id }, followup: null });
    }],
  ];
  if (stream) {
    routes.push(["GET", "/ai/agent/runs/{id}/stream", () => {
      st.streams += 1;
      if (stream.fail) return stream.fail;
      const ended = stream.events.some((ev) => ev[stream.live ? 1 : 0] === "done"); // live: [ms, event, data]
      if (stream.live) {
        // Run selesai di sisi server setelah potongan terakhir terkirim (jeda total), bukan saat permintaan masuk
        const total = stream.events.reduce((a, [ms]) => a + ms, 0);
        if (ended) setTimeout(() => { st.done = true; }, total);
        const script = [[0, ": stream\n\n"], ...stream.events.map(([ms, name, data]) => [ms, sseEvent(name, data)])];
        return { continueTo: `/__e2e/sse?s=${Buffer.from(JSON.stringify(script)).toString("base64url")}` };
      }
      if (ended) st.done = true;
      return { contentType: "text/event-stream", headers: { "cache-control": "no-cache" }, body: sseBody(stream.events) };
    }]);
  }
  return { st, routes, action };
}
