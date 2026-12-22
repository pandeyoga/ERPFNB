/** Backend agen palsu untuk E2E Asisten AI: POST /chat → run (polling: running lalu done) → sesi berisi jawaban
 * (+ opsional satu usulan aksi tulis berstatus pending) → approve menandai aksi selesai. Bentuk = routers/ai_agent.py. */
import { ok } from "./mockApi.mjs";

export function agentBackend({ answer = "Saya siapkan PO berikut. Mohon periksa lalu setujui.", withAction = true } = {}) {
  const st = { runPolls: 0, approved: 0, message: null };
  const action = {
    id: "act-1", session_id: "s-e2e", status: "pending", risk: "sedang", method: "POST", path: "/procurement/pos",
    title: "Buat PO ke CV Sumber Segar (ayam 20 kg)", reason: "Stok ayam di bawah minimum",
    body: { vendor_id: "v-1", lines: [{ item_id: "it-ayam", qty: 20, unit: "kg" }] },
  };
  const session = () => ({
    id: "s-e2e", title: "PO ayam", running_run_id: null,
    display: st.message ? [
      { role: "user", text: st.message },
      { role: "assistant", text: answer, run_id: "run-1", ui: withAction ? [{ type: "action", action_id: action.id }] : [] },
    ] : [],
    actions: withAction ? { [action.id]: { ...action } } : {},
  });
  const routes = [
    ["POST", "/ai/agent/chat", ({ body }) => { st.message = body.message; return ok({ session_id: "s-e2e", run_id: "run-1" }); }],
    ["GET", "/ai/agent/runs/{id}", () => {
      st.runPolls += 1;
      return ok(st.runPolls < 2
        ? { status: "running", events: [{ type: "step", label: "Membaca data: stok & vendor" }] }
        : { status: "done", events: [] });
    }],
    ["GET", "/ai/agent/sessions/{id}", () => ok(session())],
    ["POST", "/ai/agent/actions/{id}/approve", ({ params }) => {
      st.approved += 1;
      Object.assign(action, { status: "done", result: { doc_no: "PO-2612-0007", status: "draft" } });
      return ok({ action: { ...action, id: params.id }, followup: null });
    }],
  ];
  return { st, routes, action };
}
