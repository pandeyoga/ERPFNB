/** VoiceModeBar — bilah Mode suara di atas kotak tulis Asisten AI (variant page & panel).
 *
 * Menampilkan status percakapan suara (Mendengarkan… / Mengenali ucapan… / AI sedang bekerja… / Membacakan
 * jawaban… / Dijeda), teks sementara/terakhir yang terdengar, kontrol (Kirim saat mendengar, Lewati bacaan,
 * Jeda/Lanjut, Bacakan jawaban, Selesai) dan catatan privasi sesuai mesin pengenal suara.
 * Bukan kartu (berada di kolom chat): div bergaris tipis. Usulan aksi tetap disetujui lewat kartu usulan.
 */
import { Mic, Loader2, Volume2, VolumeX, Pause, Play, SkipForward, X, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const LABELS = {
  listening: "Mendengarkan…",
  processing: "Mengenali ucapan…",
  thinking: "AI sedang bekerja…",
  speaking: "Membacakan jawaban…",
  paused: "Dijeda",
};

const PRIVACY = {
  browser: "Ucapan diproses oleh layanan pengenal suara browser (Google/Apple).",
  server: "Audio tidak disimpan.",
};

export default function VoiceModeBar({ vm }) {
  if (!vm?.active) return null;
  const { phase } = vm;
  const paused = phase === "paused";
  const listening = phase === "listening";
  const busyIcon = phase === "processing" || phase === "thinking";
  const Icon = listening ? Mic : phase === "speaking" ? Volume2 : paused ? Pause : Loader2;
  const said = listening && vm.interim ? vm.interim : vm.heard;
  const hint = listening && !vm.interim ? "Silakan bicara — terkirim otomatis saat Anda berhenti." : "";

  return (
    <div role="region" aria-label="Mode suara" className="rounded-xl border border-border bg-muted/40 p-3 space-y-2" data-testid="ai-voice-bar">
      <div className="flex items-start gap-2.5 min-w-0">
        <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-border bg-background" aria-hidden>
          <Icon className={cn("h-4 w-4", listening && "text-rose-700 dark:text-rose-400 animate-pulse", busyIcon && "animate-spin")} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium" aria-live="polite" data-testid="ai-voice-status">{LABELS[phase] || LABELS.paused}</p>
          {said ? (
            <p className="text-sm text-muted-foreground line-clamp-2 break-words" data-testid="ai-voice-heard">“{said}”</p>
          ) : hint ? (
            <p className="text-xs text-muted-foreground">{hint}</p>
          ) : null}
        </div>
      </div>
      {vm.error && <p className="text-xs text-rose-700 dark:text-rose-400" role="alert" data-testid="ai-voice-error">{vm.error}</p>}
      <div className="flex flex-wrap items-center gap-2">
        {listening ? (
          <Button size="sm" variant="outline" onClick={vm.sendNow} title="Selesai bicara — kirim sekarang" data-testid="ai-voice-send-now">
            <Send className="h-3.5 w-3.5" /> Kirim
          </Button>
        ) : (
          <Button size="sm" variant="outline" onClick={vm.skip} disabled={phase !== "speaking"} title="Hentikan bacaan & mulai mendengar" data-testid="ai-voice-skip">
            <SkipForward className="h-3.5 w-3.5" /> Lewati
          </Button>
        )}
        <Button size="sm" variant="outline" onClick={paused ? vm.resume : vm.pause} data-testid="ai-voice-pause">
          {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />} {paused ? "Lanjut" : "Jeda"}
        </Button>
        {vm.ttsAvailable && (
          <Button size="sm" variant="outline" aria-pressed={vm.tts} onClick={() => vm.setTts(!vm.tts)}
            title={vm.tts ? "Jawaban dibacakan — klik untuk mematikan" : "Jawaban tidak dibacakan — klik untuk menyalakan"} data-testid="ai-voice-tts-toggle">
            {vm.tts ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />} Bacakan jawaban
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={vm.exit} className="ml-auto" data-testid="ai-voice-exit">
          <X className="h-3.5 w-3.5" /> Selesai
        </Button>
      </div>
      {PRIVACY[vm.engine] && <p className="text-xs text-muted-foreground">{PRIVACY[vm.engine]}</p>}
    </div>
  );
}
