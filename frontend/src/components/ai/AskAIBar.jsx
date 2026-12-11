/** AskAIBar — baris "Tanya AI" kontekstual di halaman modul: saran pertanyaan membuka panel Asisten AI (TopNav)
 *  dengan percakapan baru. Menggantikan chat lama ConversationalQA (satu mesin chat — audit 30 Nov F1). */
import { Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";

export const openAI = (prompt) => window.dispatchEvent(new CustomEvent("aurora-open-ai", { detail: prompt ? { prompt } : {} }));

export default function AskAIBar({ title = "Tanya Asisten AI", suggestions = [], testId = "ask-ai-bar" }) {
  return (
    <section className="glass-card p-3 flex flex-col md:flex-row md:items-center gap-2" data-testid={testId}>
      <h3 className="flex items-center gap-2 text-sm font-semibold shrink-0">
        <Sparkles className="h-4 w-4 text-muted-foreground" aria-hidden /> {title}
      </h3>
      <div className="flex flex-wrap gap-1.5 md:ml-2">
        {suggestions.map((s) => (
          <Button key={s} size="sm" variant="outline" onClick={() => openAI(s)} data-testid={`${testId}-suggestion`}>{s}</Button>
        ))}
        <Button size="sm" variant="ghost" onClick={() => openAI()} data-testid={`${testId}-open`}>Pertanyaan lain…</Button>
      </div>
    </section>
  );
}
